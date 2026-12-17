// Command goscan lists the mechanisms an Interlock checkout exposes, by
// parsing and type-checking every package in it, cmd/ and the root included.
//
//	go run ./scripts/coverage/goscan <interlock checkout>
//
// It prints JSON: the items it found (settings, routes, headers, cookies and
// manifest keywords, each with a file and line), the problems it could not
// resolve (an argument that is not a constant and that it cannot follow), and
// the lines it accounted for, which check.py's tripwire compares with a plain
// token search. It reads files only: the standard library is type-checked from
// GOROOT's source, the module's own packages from the checkout, and any other
// import is left empty, so no network is used.
//
// What it follows, so that a helper does not hide a name:
//   - a constant, folded by go/types ("GET "+labelPrefix+"x" is one constant);
//   - a range variable over a literal slice or a package or local variable
//     initialised with one, and a field of such a variable's struct elements;
//   - a parameter of the enclosing function, by following every call of that
//     function (os.LookupEnv(key) inside getenv makes getenv("X") a setting);
//   - a call to a module function whose every return is a constant, a
//     parameter, or a constant joined to a parameter (HostCookie(base));
//   - os.Getenv passed as a value to a function, by following that
//     parameter's calls.
//
// Anything else is a problem, which the check fails on unless a dynamic row
// names its file and line.
package main

import (
	"encoding/json"
	"fmt"
	"go/ast"
	"go/constant"
	"go/importer"
	"go/parser"
	"go/token"
	"go/types"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
)

type item struct {
	Kind string `json:"kind"`
	Name string `json:"name"`
	File string `json:"file"`
	Line int    `json:"line"`
}

type problem struct {
	Kind string `json:"kind"`
	File string `json:"file"`
	Line int    `json:"line"`
	Func string `json:"func"`
	What string `json:"what"`
}

// A ref is a use of a mechanism's own Go object: a reference to os.Getenv or
// to any Handle, HandleFunc or Handler, an expression of a header type, an
// http.Cookie literal or a cookie function of net/http. check.py fails on
// every ref outside the surface's home files (scripts/coverage/homes.tsv).
type ref struct {
	Surface string `json:"surface"`
	File    string `json:"file"`
	Line    int    `json:"line"`
	Func    string `json:"func"`
	What    string `json:"what"`
}

type result struct {
	Items    []item    `json:"items"`
	Problems []problem `json:"problems"`
	Seen     []string  `json:"seen"`
	Refs     []ref     `json:"refs"`
	Packages int       `json:"packages"`
}

type pkg struct {
	dir   string
	path  string
	files []*ast.File
	tpkg  *types.Package
	info  *types.Info
	done  bool
}

type scanner struct {
	root    string
	module  string
	fset    *token.FileSet
	std     types.Importer
	pkgs    map[string]*pkg // by import path
	order   []*pkg
	res     result
	seen    map[string]bool
	items   map[string]bool
	decls   map[types.Object]ast.Node // a function's declaration: *ast.FuncDecl or *ast.FuncLit
	declPkg map[ast.Node]*pkg
	parents map[ast.Node]ast.Node
	// A forwarder: a function whose parameter reaches a sink.
	fwd     map[string]bool
	pending []forward
	holes   []forward // a parameter standing in a value, by its placeholder number
}

// A placeholder stands for a parameter inside a joined value, so that
// "__Host-"+base can be handed on as a forward with a prefix.
const hole = "\x00hole:"

type forward struct {
	fn       ast.Node
	param    int
	variadic bool
	sink     string
	pre, suf string // a forwarded name is joined between these
}

var keywordRe = regexp.MustCompile(`^@[a-z][a-z0-9-]*$`)

// A raw header line written by hand, as in a mail message: "OTP-Token: %s\r\n".
var rawHeaderRe = regexp.MustCompile(`^([A-Z][A-Za-z0-9-]*): [^\r\n]*\r\n`)

func main() {
	if len(os.Args) != 2 {
		fmt.Fprintln(os.Stderr, "usage: goscan <interlock checkout>")
		os.Exit(2)
	}
	root, err := filepath.Abs(os.Args[1])
	if err != nil {
		fail(err)
	}
	s := &scanner{root: root, fset: token.NewFileSet(), pkgs: map[string]*pkg{}, seen: map[string]bool{},
		items: map[string]bool{}, decls: map[types.Object]ast.Node{}, declPkg: map[ast.Node]*pkg{},
		parents: map[ast.Node]ast.Node{}, fwd: map[string]bool{}}
	s.std = importer.ForCompiler(s.fset, "source", nil)
	s.module = readModule(root)
	if err := s.load(); err != nil {
		fail(err)
	}
	for _, p := range s.order {
		s.check(p)
	}
	for _, p := range s.order {
		s.index(p)
	}
	for _, p := range s.order {
		s.scan(p)
	}
	for len(s.pending) > 0 {
		f := s.pending[0]
		s.pending = s.pending[1:]
		s.follow(f)
	}
	s.res.Packages = len(s.order)
	for k := range s.seen {
		s.res.Seen = append(s.res.Seen, k)
	}
	sort.Strings(s.res.Seen)
	sort.Slice(s.res.Items, func(i, j int) bool {
		a, b := s.res.Items[i], s.res.Items[j]
		if a.Kind != b.Kind {
			return a.Kind < b.Kind
		}
		if a.Name != b.Name {
			return a.Name < b.Name
		}
		if a.File != b.File {
			return a.File < b.File
		}
		return a.Line < b.Line
	})
	sort.Slice(s.res.Problems, func(i, j int) bool {
		a, b := s.res.Problems[i], s.res.Problems[j]
		if a.File != b.File {
			return a.File < b.File
		}
		return a.Line < b.Line
	})
	if s.res.Items == nil {
		s.res.Items = []item{}
	}
	if s.res.Problems == nil {
		s.res.Problems = []problem{}
	}
	if s.res.Refs == nil {
		s.res.Refs = []ref{}
	}
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", " ")
	if err := enc.Encode(s.res); err != nil {
		fail(err)
	}
}

func fail(err error) {
	fmt.Fprintln(os.Stderr, "goscan:", err)
	os.Exit(2)
}

func readModule(root string) string {
	b, err := os.ReadFile(filepath.Join(root, "go.mod"))
	if err != nil {
		fail(err)
	}
	for _, l := range strings.Split(string(b), "\n") {
		if strings.HasPrefix(l, "module ") {
			return strings.TrimSpace(strings.TrimPrefix(l, "module "))
		}
	}
	fail(fmt.Errorf("go.mod names no module"))
	return ""
}

// load parses every non-test Go file under root, one package per folder
// and package name. A file that does not parse fails the scan.
func (s *scanner) load() error {
	return filepath.WalkDir(s.root, func(path string, d os.DirEntry, err error) error {
		if err != nil {
			return err
		}
		name := d.Name()
		if d.IsDir() {
			if path != s.root && (strings.HasPrefix(name, ".") || strings.HasPrefix(name, "_") || name == "testdata" || name == "vendor") {
				return filepath.SkipDir
			}
			return nil
		}
		if !strings.HasSuffix(name, ".go") || strings.HasSuffix(name, "_test.go") {
			return nil
		}
		f, err := parser.ParseFile(s.fset, path, nil, parser.SkipObjectResolution)
		if err != nil {
			return fmt.Errorf("cannot parse %s: %v", s.rel(path), err)
		}
		dir := filepath.Dir(path)
		rel, _ := filepath.Rel(s.root, dir)
		ip := s.module
		if rel != "." {
			ip = s.module + "/" + filepath.ToSlash(rel)
		}
		key := ip
		if p, ok := s.pkgs[ip]; ok && len(p.files) > 0 && p.files[0].Name.Name != f.Name.Name {
			key = ip + "#" + f.Name.Name // a second package in one folder, such as one built with a tag
		}
		p, ok := s.pkgs[key]
		if !ok {
			p = &pkg{dir: dir, path: ip}
			s.pkgs[key] = p
			s.order = append(s.order, p)
		}
		p.files = append(p.files, f)
		return nil
	})
}

func (s *scanner) Import(path string) (*types.Package, error) {
	if path == s.module || strings.HasPrefix(path, s.module+"/") {
		p, ok := s.pkgs[path]
		if !ok {
			return types.NewPackage(path, filepath.Base(path)), nil
		}
		s.check(p)
		return p.tpkg, nil
	}
	if first := strings.Split(path, "/")[0]; !strings.Contains(first, ".") {
		if tp, err := s.std.Import(path); err == nil {
			return tp, nil
		}
	}
	tp := types.NewPackage(path, filepath.Base(path))
	tp.MarkComplete()
	return tp, nil
}

func (s *scanner) check(p *pkg) {
	if p.done || p.info != nil {
		return
	}
	p.info = &types.Info{Types: map[ast.Expr]types.TypeAndValue{}, Defs: map[*ast.Ident]types.Object{},
		Uses: map[*ast.Ident]types.Object{}, Selections: map[*ast.SelectorExpr]*types.Selection{}}
	conf := types.Config{Importer: s, Error: func(error) {}, FakeImportC: true}
	tp, _ := conf.Check(p.path, s.fset, p.files, p.info)
	p.tpkg = tp
	p.done = true
}

func (s *scanner) rel(path string) string {
	r, err := filepath.Rel(s.root, path)
	if err != nil {
		return path
	}
	return filepath.ToSlash(r)
}

func (s *scanner) pos(n ast.Node) (string, int) {
	p := s.fset.Position(n.Pos())
	return s.rel(p.Filename), p.Line
}

func (s *scanner) mark(n ast.Node) {
	f, l := s.pos(n)
	s.seen[fmt.Sprintf("%s:%d", f, l)] = true
}

// prefix names an item from outside the service (cmd/, conformance/ and the
// like) by its folder, so that a tool's route is never taken for the service's.
func (s *scanner) prefix(file string) string {
	if !strings.Contains(file, "/") || strings.HasPrefix(file, "internal/") {
		return ""
	}
	return filepath.ToSlash(filepath.Dir(file)) + ": "
}

func (s *scanner) add(kind, name string, at ast.Node) {
	f, l := s.pos(at)
	name = s.prefix(f) + name
	key := fmt.Sprintf("%s\x00%s\x00%s:%d", kind, name, f, l)
	if s.items[key] {
		return
	}
	s.items[key] = true
	s.res.Items = append(s.res.Items, item{kind, name, f, l})
	s.mark(at)
}

func (s *scanner) problem(kind string, at ast.Node, format string, args ...any) {
	f, l := s.pos(at)
	s.res.Problems = append(s.res.Problems, problem{kind, f, l, s.funcOf(at), fmt.Sprintf(format, args...)})
	s.mark(at)
}

// funcOf names the function a node is in, as Name or Type.Name, or "-" at
// package level. A dynamic row is keyed by file and this name, not by line.
func (s *scanner) funcOf(n ast.Node) string {
	for cur := n; cur != nil; cur = s.parents[cur] {
		if fd, ok := cur.(*ast.FuncDecl); ok {
			if fd.Recv != nil && len(fd.Recv.List) == 1 {
				t := fd.Recv.List[0].Type
				if st, ok := t.(*ast.StarExpr); ok {
					t = st.X
				}
				if ix, ok := t.(*ast.IndexExpr); ok {
					t = ix.X
				}
				if id, ok := t.(*ast.Ident); ok {
					return id.Name + "." + fd.Name.Name
				}
			}
			return fd.Name.Name
		}
	}
	return "-"
}

func (s *scanner) ref(surface string, at ast.Node, what string) {
	f, l := s.pos(at)
	key := fmt.Sprintf("ref\x00%s\x00%s:%d", surface, f, l)
	if s.items[key] {
		return
	}
	s.items[key] = true
	s.res.Refs = append(s.res.Refs, ref{surface, f, l, s.funcOf(at), what})
	s.mark(at)
}

var routeFuncs = map[string]bool{"Handle": true, "HandleFunc": true, "Handler": true}
var cookieFuncs = map[string]bool{"SetCookie": true, "Cookie": true, "Cookies": true, "CookiesNamed": true,
	"AddCookie": true, "ParseCookie": true, "ParseSetCookie": true}

// refs records the uses of each mechanism's objects, by identity.
func (s *scanner) refs(p *pkg, n ast.Node) {
	switch x := n.(type) {
	case *ast.Ident:
		o := p.info.Uses[x]
		if tn, ok := o.(*types.TypeName); ok && tn.Pkg() != nil && tn.Pkg().Path() == "net/http" && tn.Name() == "Hijacker" {
			s.ref("hijack", x, "net/http.Hijacker")
			return
		}
		fn, ok := o.(*types.Func)
		if !ok {
			return
		}
		if fn.Name() == "Hijack" {
			s.ref("hijack", x, fn.FullName())
			return
		}
		pkgPath := ""
		if fn.Pkg() != nil {
			pkgPath = fn.Pkg().Path()
		}
		switch {
		case pkgFunc(o, "os", "Getenv", "LookupEnv", "Environ", "ExpandEnv") || pkgFunc(o, "syscall", "Getenv", "Environ"):
			s.ref("setting", x, pkgPath+"."+fn.Name())
		case routeFuncs[fn.Name()]:
			s.ref("route", x, fn.FullName())
		case pkgPath == "net/http" && cookieFuncs[fn.Name()]:
			s.ref("cookie", x, fn.FullName())
		}
	case *ast.CompositeLit:
		if named(p.info.Types[x].Type, "net/http", "Cookie") {
			s.ref("cookie", x, "an http.Cookie literal")
		}
	case ast.Expr:
		t := p.info.Types[x].Type
		if named(t, "net/http", "Header") || named(t, "net/textproto", "MIMEHeader") {
			s.ref("header", x, "a value of type "+t.String())
		}
	}
}

// index records each function's declaration and each node's parent.
func (s *scanner) index(p *pkg) {
	for _, f := range p.files {
		var stack []ast.Node
		ast.Inspect(f, func(n ast.Node) bool {
			if n == nil {
				stack = stack[:len(stack)-1]
				return true
			}
			if len(stack) > 0 {
				s.parents[n] = stack[len(stack)-1]
			}
			stack = append(stack, n)
			switch d := n.(type) {
			case *ast.FuncDecl:
				if o := p.info.Defs[d.Name]; o != nil {
					s.decls[o] = d
					s.declPkg[d] = p
				}
			case *ast.AssignStmt:
				// name := func(...) {...}
				for i, l := range d.Lhs {
					if id, ok := l.(*ast.Ident); ok && i < len(d.Rhs) {
						if fl, ok := d.Rhs[i].(*ast.FuncLit); ok {
							if o := p.info.Defs[id]; o != nil {
								s.decls[o] = fl
								s.declPkg[fl] = p
							}
						}
					}
				}
			}
			return true
		})
	}
}

func named(t types.Type, pkgPath, name string) bool {
	if t == nil {
		return false
	}
	if p, ok := t.(*types.Pointer); ok {
		t = p.Elem()
	}
	n, ok := t.(*types.Named)
	if !ok {
		return false
	}
	o := n.Obj()
	return o != nil && o.Pkg() != nil && o.Pkg().Path() == pkgPath && o.Name() == name
}

func pkgFunc(o types.Object, pkgPath string, names ...string) bool {
	f, ok := o.(*types.Func)
	if !ok || f.Pkg() == nil || f.Pkg().Path() != pkgPath {
		return false
	}
	if sig, ok := f.Type().(*types.Signature); ok && sig.Recv() != nil {
		return false
	}
	for _, n := range names {
		if f.Name() == n {
			return true
		}
	}
	return false
}

func calleeObj(info *types.Info, fun ast.Expr) types.Object {
	switch f := ast.Unparen(fun).(type) {
	case *ast.Ident:
		return info.Uses[f]
	case *ast.SelectorExpr:
		if sel, ok := info.Selections[f]; ok {
			return sel.Obj()
		}
		return info.Uses[f.Sel]
	}
	return nil
}

func (s *scanner) scan(p *pkg) {
	for _, f := range p.files {
		file, _ := s.pos(f)
		inRoles := strings.HasPrefix(file, "internal/roles/")
		ast.Inspect(f, func(n ast.Node) bool {
			if n != nil {
				s.refs(p, n)
			}
			switch x := n.(type) {
			case *ast.Field:
				// A struct tag holds no mechanism; a tag such as json:"@name" is
				// accounted for here.
				if x.Tag != nil {
					s.mark(x.Tag)
				}
			case *ast.CallExpr:
				s.call(p, x)
			case *ast.SelectorExpr:
				s.selector(p, x)
			case *ast.IndexExpr:
				if named(p.info.Types[x.X].Type, "net/http", "Header") {
					s.resolveTo(p, x.Index, "header", false)
				}
			case *ast.CompositeLit:
				s.composite(p, x)
			case *ast.BasicLit:
				if x.Kind == token.STRING {
					s.keyword(p, x, inRoles)
				}
			}
			return true
		})
	}
}

// headersField reports whether a literal is assigned to a field or key named
// Headers.
func (s *scanner) headersField(x ast.Expr) bool {
	switch par := s.parents[x].(type) {
	case *ast.AssignStmt:
		for i, r := range par.Rhs {
			if r == x && i < len(par.Lhs) {
				if sel, ok := par.Lhs[i].(*ast.SelectorExpr); ok && sel.Sel.Name == "Headers" {
					return true
				}
			}
		}
	case *ast.KeyValueExpr:
		if id, ok := par.Key.(*ast.Ident); ok && id.Name == "Headers" && par.Value == x {
			return true
		}
	}
	return false
}

func (s *scanner) keyword(p *pkg, lit *ast.BasicLit, inRoles bool) {
	v := constant.StringVal(constant.MakeFromLiteral(lit.Value, token.STRING, 0))
	word := v
	if i := strings.IndexAny(v, "\t "); i >= 0 {
		word = v[:i]
	}
	if !keywordRe.MatchString(word) {
		return
	}
	if inRoles {
		s.add("manifest-line", word, lit)
		return
	}
	// Outside the parser, an @ keyword is either one the parser knows, which
	// is checked once every package is read, or a problem.
	s.mark(lit)
	f, l := s.pos(lit)
	s.res.Problems = append(s.res.Problems, problem{"manifest-line?" + word, f, l, s.funcOf(lit),
		fmt.Sprintf("the string %q looks like a manifest keyword outside internal/roles", word)})
}

func (s *scanner) call(p *pkg, c *ast.CallExpr) {
	info := p.info
	o := calleeObj(info, c.Fun)
	// A header line written by hand: fmt.Fprintf(&b, "OTP-Token: %s\r\n", v)
	// or b.WriteString("MIME-Version: 1.0\r\n").
	if f, ok := o.(*types.Func); ok && ((f.Pkg() != nil && f.Pkg().Path() == "fmt") || f.Name() == "WriteString") {
		for _, a := range c.Args {
			if tv := info.Types[a]; tv.Value != nil && tv.Value.Kind() == constant.String {
				if m := rawHeaderRe.FindStringSubmatch(constant.StringVal(tv.Value)); m != nil {
					s.add("mail-header", m[1], a)
				}
			}
		}
	}
	sel, isSel := ast.Unparen(c.Fun).(*ast.SelectorExpr)
	switch {
	case pkgFunc(o, "os", "Environ", "ExpandEnv") || pkgFunc(o, "syscall", "Environ"):
		s.problem("setting", c, "%s reads settings whose names the scan cannot list", o.Name())
		return
	case pkgFunc(o, "os", "Getenv", "LookupEnv") || pkgFunc(o, "syscall", "Getenv"):
		s.mark(c.Fun)
		if len(c.Args) > 0 {
			s.resolveTo(p, c.Args[0], "setting", false)
		}
		return
	case pkgFunc(o, "net/http", "Handle", "HandleFunc"):
		s.mark(c.Fun)
		if len(c.Args) > 0 {
			s.resolveTo(p, c.Args[0], "route", false)
		}
		return
	case pkgFunc(o, "net/http", "SetCookie"):
		s.mark(c.Fun)
		return
	}
	if !isSel {
		return
	}
	recv := info.Types[sel.X].Type
	name := sel.Sel.Name
	if _, declared := s.decls[o]; declared && o != nil {
		// A method or function of the module's own, such as a cookie helper or
		// a test client's Cookie: its body is scanned, and its parameters are
		// followed from there.
		switch name {
		case "Handle", "HandleFunc", "Cookie", "SetCookie", "Getenv", "LookupEnv", "Header":
			s.mark(sel.Sel)
			return
		}
	}
	if named(recv, "net/textproto", "MIMEHeader") {
		s.mark(sel.Sel) // a multipart part's own header, not an HTTP one
		return
	}
	switch {
	case (name == "Handle" || name == "HandleFunc") && named(recv, "net/http", "ServeMux"):
		s.mark(sel.Sel)
		if len(c.Args) > 0 {
			s.resolveTo(p, c.Args[0], "route", false)
		}
	case name == "HandleFunc":
		s.problem("route", sel.Sel, "HandleFunc on a receiver that is not an http.ServeMux (%s)", typeString(recv))
	case name == "Handle" && recv == nil:
		s.problem("route", sel.Sel, "Handle on a receiver whose type is unknown")
	case name == "Handle":
		s.mark(sel.Sel) // a Handle method of another type, such as slog.Handler
	case named(recv, "net/http", "Header") && (name == "Set" || name == "Add" || name == "Del" || name == "Get" || name == "Values"):
		s.mark(sel.Sel)
		if len(c.Args) > 0 {
			s.resolveTo(p, c.Args[0], "header", false)
		}
	case name == "Cookie" && named(recv, "net/http", "Request"):
		s.mark(sel.Sel)
		if len(c.Args) > 0 {
			s.resolveTo(p, c.Args[0], "cookie", false)
		}
	}
}

func typeString(t types.Type) string {
	if t == nil {
		return "unknown"
	}
	return t.String()
}

func (s *scanner) selector(p *pkg, x *ast.SelectorExpr) {
	t := p.info.Types[x].Type
	if x.Sel.Name == "Header" && named(t, "net/textproto", "MIMEHeader") {
		s.mark(x.Sel)
		return
	}
	if x.Sel.Name == "Header" {
		if named(t, "net/http", "Header") {
			s.mark(x.Sel)
			return
		}
		if sig, ok := t.(*types.Signature); ok && sig.Results().Len() == 1 && named(sig.Results().At(0).Type(), "net/http", "Header") {
			s.mark(x.Sel)
			return
		}
	}
	// os.Getenv handed to a module function as a value is followed; any
	// other use that is not a call is a problem.
	o := p.info.Uses[x.Sel]
	parent, inCall := s.parents[x].(*ast.CallExpr)
	called := inCall && parent.Fun == x
	if pkgFunc(o, "os", "Getenv", "LookupEnv") && !called {
		if inCall {
			s.mark(x)
			s.funcValue(p, parent, x, "setting")
		} else {
			s.problem("setting", x, "%s is used as a value, not called", x.Sel.Name)
		}
	}
	if fn, ok := o.(*types.Func); ok && routeFuncs[fn.Name()] && fn.Name() != "Handler" && !called {
		s.problem("route", x, "%s is used as a value, not called", fn.FullName())
	}
}

// funcValue follows os.Getenv passed as argument to a module function: the
// matching parameter's own calls are then settings.
func (s *scanner) funcValue(p *pkg, call *ast.CallExpr, arg ast.Expr, sink string) {
	idx := -1
	for i, a := range call.Args {
		if a == arg {
			idx = i
		}
	}
	decl := s.decls[calleeObj(p.info, call.Fun)]
	fd, ok := decl.(*ast.FuncDecl)
	if !ok || idx < 0 {
		s.problem(sink, arg, "a reader of settings passed to a function the scan cannot follow")
		return
	}
	dp := s.declPkg[fd]
	param := paramObj(dp.info, fd.Type, idx)
	if param == nil {
		s.problem(sink, arg, "a reader of settings passed to a function the scan cannot follow")
		return
	}
	ast.Inspect(fd.Body, func(n ast.Node) bool {
		if c, ok := n.(*ast.CallExpr); ok {
			if id, ok := ast.Unparen(c.Fun).(*ast.Ident); ok && dp.info.Uses[id] == param {
				s.mark(c)
				if len(c.Args) > 0 {
					s.resolveTo(dp, c.Args[0], sink, false)
				}
			}
		}
		return true
	})
}

func paramObj(info *types.Info, ft *ast.FuncType, idx int) types.Object {
	i := 0
	for _, f := range ft.Params.List {
		names := f.Names
		if len(names) == 0 {
			i++
			continue
		}
		for _, n := range names {
			if i == idx {
				return info.Defs[n]
			}
			i++
		}
	}
	return nil
}

func (s *scanner) composite(p *pkg, x *ast.CompositeLit) {
	t := p.info.Types[x].Type
	// Extra headers handed to a mail API as a map: Headers = map[string]string{...}.
	if m, ok := t.(*types.Map); ok && s.headersField(x) {
		if b, ok := m.Key().(*types.Basic); ok && b.Kind() == types.String {
			for _, e := range x.Elts {
				if kv, ok := e.(*ast.KeyValueExpr); ok {
					s.resolveTo(p, kv.Key, "mail-header", false)
				}
			}
		}
	}
	if t != nil && !named(t, "net/http", "Cookie") && strings.Contains(t.String(), "net/http.Cookie") {
		s.mark(x) // an empty jar or list of cookies, which names none
		if len(x.Elts) == 0 {
			return
		}
	}
	switch {
	case named(t, "net/http", "Header"):
		s.mark(x)
		for _, e := range x.Elts {
			if kv, ok := e.(*ast.KeyValueExpr); ok {
				s.resolveTo(p, kv.Key, "header", false)
			} else {
				s.problem("header", e, "an http.Header literal element without a key")
			}
		}
	case named(t, "net/http", "Cookie"):
		s.mark(x)
		for _, e := range x.Elts {
			if kv, ok := e.(*ast.KeyValueExpr); ok {
				if id, ok := kv.Key.(*ast.Ident); ok && id.Name == "Name" {
					s.resolveTo(p, kv.Value, "cookie", false)
					return
				}
			}
		}
		s.problem("cookie", x, "an http.Cookie literal without a Name field")
	}
}

// resolveTo finds the constant values e can hold and adds each as an item of
// kind sink, or records a problem.
func (s *scanner) resolveTo(p *pkg, e ast.Expr, sink string, retired bool) {
	s.resolveWrapped(p, e, sink, retired, "", "")
}

func (s *scanner) resolveWrapped(p *pkg, e ast.Expr, sink string, retired bool, pre, suf string) {
	vals, how, ok := s.values(p, e, sink, nil, 0)
	if !ok {
		s.problem(sink, e, "the %s name is not a constant the scan can follow: %s", sink, how)
		return
	}
	for _, v := range vals {
		if i := strings.Index(v, hole); i >= 0 {
			rest := v[i+len(hole):]
			j := strings.IndexByte(rest, 0)
			var n int
			fmt.Sscanf(rest[:j], "%d", &n)
			h := s.holes[n]
			s.forward(h.fn, h.param, h.variadic, sink, pre+v[:i], rest[j+1:]+suf)
			continue
		}
		v = pre + v + suf
		kind := sink
		if sink == "setting" && (retired || strings.Contains(how, "retired")) {
			kind = "setting-retired"
		}
		s.add(kind, normal(sink, v), e)
	}
}

func normal(sink, v string) string {
	switch sink {
	case "route":
		if !strings.Contains(v, " ") {
			return "ANY " + v
		}
	case "header":
		return canonical(v)
	}
	return v
}

func canonical(h string) string {
	if strings.ContainsAny(h, "*_.") {
		return h
	}
	parts := strings.Split(h, "-")
	for i, p := range parts {
		if p != "" {
			parts[i] = strings.ToUpper(p[:1]) + strings.ToLower(p[1:])
		}
	}
	return strings.Join(parts, "-")
}

// binding is what a parameter stands for inside a call being followed.
type binding struct {
	p   *pkg
	e   ast.Expr
	env env
}

type env map[types.Object]binding

func product(l, r []string) []string {
	var out []string
	for _, a := range l {
		for _, b := range r {
			out = append(out, a+b)
		}
	}
	return out
}

// values returns the string constants e can hold. how explains a failure,
// or says "retired" when the values came from a table of retired names.
// An empty list with ok means the name was handed on to a forwarder.
func (s *scanner) values(p *pkg, e ast.Expr, sink string, en env, depth int) ([]string, string, bool) {
	if depth > 12 {
		return nil, "a chain too deep to follow", false
	}
	e = ast.Unparen(e)
	if tv, ok := p.info.Types[e]; ok && tv.Value != nil && tv.Value.Kind() == constant.String {
		return []string{constant.StringVal(tv.Value)}, "", true
	}
	switch x := e.(type) {
	case *ast.Ident:
		o := p.info.Uses[x]
		if o == nil {
			return nil, "an unknown name " + x.Name, false
		}
		if b, ok := en[o]; ok {
			return s.values(b.p, b.e, sink, b.env, depth+1)
		}
		if src, how, ok := s.rangeSource(p, o, "", en, depth); ok {
			return src, how, true
		} else if how != "" {
			return nil, how, false
		}
		if fn, idx, variadic := s.paramOf(p, o); fn != nil {
			s.holes = append(s.holes, forward{fn: fn, param: idx, variadic: variadic})
			return []string{fmt.Sprintf("%s%d\x00", hole, len(s.holes)-1)}, "", true
		}
		return s.local(p, o, sink, en, depth)
	case *ast.SelectorExpr:
		if id, ok := x.X.(*ast.Ident); ok {
			if o := p.info.Uses[id]; o != nil {
				if src, how, ok := s.rangeSource(p, o, x.Sel.Name, en, depth); ok {
					return src, how, true
				} else if how != "" {
					return nil, how, false
				}
			}
		}
		return nil, "the field " + x.Sel.Name, false
	case *ast.BinaryExpr:
		if x.Op == token.ADD {
			l, lh, lok := s.values(p, x.X, sink, en, depth+1)
			r, rh, rok := s.values(p, x.Y, sink, en, depth+1)
			if lok && rok && len(l) > 0 && len(r) > 0 {
				return product(l, r), lh + rh, true
			}
		}
		return nil, "a joined name", false
	case *ast.CallExpr:
		return s.through(p, x, sink, en, depth)
	}
	return nil, fmt.Sprintf("an expression of type %T", e), false
}

// local follows a local variable through every assignment to it in its
// function; each must be one value the scan can follow.
func (s *scanner) local(p *pkg, o types.Object, sink string, en env, depth int) ([]string, string, bool) {
	if o.Parent() == nil || o.Parent() == o.Pkg().Scope() {
		// A package variable can be set from any file of the package.
		return nil, "the package variable " + o.Name(), false
	}
	var out []string
	found, okAll := false, true
	how := ""
	for _, f := range p.files {
		if s.fset.File(f.Pos()) != s.fset.File(o.Pos()) {
			continue
		}
		ast.Inspect(f, func(n ast.Node) bool {
			if !okAll {
				return false
			}
			var lhs []ast.Expr
			var rhs []ast.Expr
			switch d := n.(type) {
			case *ast.AssignStmt:
				lhs, rhs = d.Lhs, d.Rhs
			case *ast.ValueSpec:
				for _, id := range d.Names {
					lhs = append(lhs, id)
				}
				rhs = d.Values
			default:
				return true
			}
			for i, l := range lhs {
				id, isID := l.(*ast.Ident)
				if !isID || (p.info.Defs[id] != o && p.info.Uses[id] != o) {
					continue
				}
				found = true
				var v []string
				var h string
				var ok bool
				if len(rhs) == 1 && len(lhs) > 1 {
					c, isCall := ast.Unparen(rhs[0]).(*ast.CallExpr)
					if !isCall {
						okAll, how = false, "a variable set from several results"
						return false
					}
					v, h, ok = s.throughAt(p, c, sink, en, depth, i)
				} else if len(rhs) == len(lhs) {
					v, h, ok = s.values(p, rhs[i], sink, en, depth+1)
				} else {
					okAll, how = false, "a variable set from several results"
					return false
				}
				if !ok || len(v) == 0 {
					okAll, how = false, h
					return false
				}
				out = append(out, v...)
			}
			return true
		})
	}
	if !found {
		return nil, "the variable " + o.Name(), false
	}
	if !okAll {
		return nil, how, false
	}
	return out, "", true
}

// through follows a call to a module function by binding its parameters to
// the call's arguments and following each return.
func (s *scanner) through(p *pkg, c *ast.CallExpr, sink string, en env, depth int) ([]string, string, bool) {
	return s.throughAt(p, c, sink, en, depth, -1)
}

// throughAt follows result number at of the call, or its only result when at
// is below zero.
func (s *scanner) throughAt(p *pkg, c *ast.CallExpr, sink string, en env, depth, at int) ([]string, string, bool) {
	decl := s.decls[calleeObj(p.info, c.Fun)]
	var ft *ast.FuncType
	var body *ast.BlockStmt
	switch d := decl.(type) {
	case *ast.FuncDecl:
		ft, body = d.Type, d.Body
	case *ast.FuncLit:
		ft, body = d.Type, d.Body
	}
	if body == nil {
		return nil, "a call the scan cannot follow", false
	}
	dp := s.declPkg[decl]
	inner := env{}
	for i := 0; i < len(c.Args); i++ {
		if po := paramObj(dp.info, ft, i); po != nil {
			inner[po] = binding{p, c.Args[i], en}
		}
	}
	var out []string
	okAll, how := true, ""
	ast.Inspect(body, func(n ast.Node) bool {
		if _, ok := n.(*ast.FuncLit); ok {
			return false
		}
		r, ok := n.(*ast.ReturnStmt)
		if !ok || !okAll {
			return okAll
		}
		var res ast.Expr
		switch {
		case at < 0 && len(r.Results) == 1:
			res = r.Results[0]
		case at >= 0 && at < len(r.Results) && len(r.Results) > 1:
			res = r.Results[at]
		default:
			okAll, how = false, "a call whose results the scan cannot pair up"
			return false
		}
		v, h, ok := s.values(dp, res, sink, inner, depth+1)
		if !ok || len(v) == 0 {
			okAll, how = false, "a call whose result the scan cannot follow ("+h+")"
			return false
		}
		out = append(out, v...)
		return true
	})
	if !okAll || len(out) == 0 {
		if how == "" {
			how = "a call with no result the scan can follow"
		}
		return nil, how, false
	}
	return out, "", true
}

// rangeSource: o is the value variable of a range over a literal list, a
// variable initialised with one, or a module function that returns one.
// field, when set, is read from each element's struct literal. how is
// non-empty on a failure that should not fall through.
func (s *scanner) rangeSource(p *pkg, o types.Object, field string, en env, depth int) ([]string, string, bool) {
	rs := s.rangeOf(p, o)
	if rs == nil {
		return nil, "", false
	}
	x := ast.Unparen(rs.X)
	lp := p
	retired := ""
	if id, ok := x.(*ast.Ident); ok {
		if strings.Contains(strings.ToLower(id.Name), "retired") {
			retired = "retired"
		}
		vo := p.info.Uses[id]
		if fn, _, _ := s.paramOf(p, vo); fn != nil && field == "" {
			return nil, "", false
		}
		if lit := s.initialiser(vo); lit != nil {
			x = lit
		}
	}
	if c, ok := x.(*ast.CallExpr); ok {
		lit, dp := s.returnedLiteral(p, c)
		if lit == nil {
			return nil, "a range over a call that does not return one literal list", false
		}
		x, lp = lit, dp
	}
	lit, ok := x.(*ast.CompositeLit)
	if !ok {
		return nil, "a range over something other than a literal list", false
	}
	var out []string
	for _, el := range lit.Elts {
		if field == "" {
			v, h, ok := s.values(lp, el, "", en, depth+1)
			if !ok || len(v) == 0 {
				return nil, "a list element that is not a constant (" + h + ")", false
			}
			out = append(out, v...)
			continue
		}
		v, ok := structField(lp, el, field)
		if !ok {
			return nil, "a list element whose " + field + " is not a constant", false
		}
		out = append(out, v)
	}
	return out, retired, true
}

// returnedLiteral: the one composite literal a module function returns.
func (s *scanner) returnedLiteral(p *pkg, c *ast.CallExpr) (*ast.CompositeLit, *pkg) {
	fd, ok := s.decls[calleeObj(p.info, c.Fun)].(*ast.FuncDecl)
	if !ok || fd.Body == nil {
		return nil, nil
	}
	var lit *ast.CompositeLit
	n := 0
	ast.Inspect(fd.Body, func(x ast.Node) bool {
		if _, ok := x.(*ast.FuncLit); ok {
			return false
		}
		if r, ok := x.(*ast.ReturnStmt); ok {
			n++
			if len(r.Results) == 1 {
				lit, _ = ast.Unparen(r.Results[0]).(*ast.CompositeLit)
			}
		}
		return true
	})
	if n != 1 {
		return nil, nil
	}
	return lit, s.declPkg[fd]
}

func structField(p *pkg, el ast.Expr, field string) (string, bool) {
	cl, ok := ast.Unparen(el).(*ast.CompositeLit)
	if !ok {
		return "", false
	}
	st, _ := p.info.Types[cl].Type.Underlying().(*types.Struct)
	for i, e := range cl.Elts {
		var val ast.Expr
		if kv, ok := e.(*ast.KeyValueExpr); ok {
			if id, ok := kv.Key.(*ast.Ident); ok && id.Name == field {
				val = kv.Value
			}
		} else if st != nil && i < st.NumFields() && st.Field(i).Name() == field {
			val = e
		}
		if val != nil {
			tv := p.info.Types[val]
			if tv.Value != nil && tv.Value.Kind() == constant.String {
				return constant.StringVal(tv.Value), true
			}
			return "", false
		}
	}
	return "", false
}

func (s *scanner) rangeOf(p *pkg, o types.Object) *ast.RangeStmt {
	if o == nil {
		return nil
	}
	var found *ast.RangeStmt
	for _, f := range p.files {
		if s.fset.File(f.Pos()) != s.fset.File(o.Pos()) {
			continue
		}
		ast.Inspect(f, func(n ast.Node) bool {
			if rs, ok := n.(*ast.RangeStmt); ok {
				if id, ok := rs.Value.(*ast.Ident); ok && p.info.Defs[id] == o {
					found = rs
				}
				if id, ok := rs.Key.(*ast.Ident); ok && p.info.Defs[id] == o && rs.Value == nil {
					found = nil // a range key is an index, not a name
				}
			}
			return found == nil
		})
	}
	return found
}

// initialiser returns the composite literal a variable is declared with.
func (s *scanner) initialiser(o types.Object) ast.Expr {
	if o == nil {
		return nil
	}
	var out ast.Expr
	for _, p := range s.order {
		for _, f := range p.files {
			if s.fset.File(f.Pos()) != s.fset.File(o.Pos()) {
				continue
			}
			ast.Inspect(f, func(n ast.Node) bool {
				switch d := n.(type) {
				case *ast.ValueSpec:
					for i, id := range d.Names {
						if p.info.Defs[id] == o && i < len(d.Values) {
							out = d.Values[i]
						}
					}
				case *ast.AssignStmt:
					for i, l := range d.Lhs {
						if id, ok := l.(*ast.Ident); ok && p.info.Defs[id] == o && i < len(d.Rhs) {
							out = d.Rhs[i]
						}
					}
				}
				return out == nil
			})
		}
	}
	if out != nil {
		if _, ok := ast.Unparen(out).(*ast.CompositeLit); ok {
			return ast.Unparen(out)
		}
	}
	return nil
}

// paramOf: when o is a parameter of a function declared in this module (or
// the range variable over a variadic parameter), it returns that function.
func (s *scanner) paramOf(p *pkg, o types.Object) (ast.Node, int, bool) {
	if o == nil {
		return nil, 0, false
	}
	if rs := s.rangeOf(p, o); rs != nil {
		if id, ok := ast.Unparen(rs.X).(*ast.Ident); ok {
			if fn, idx, _ := s.paramOf(p, p.info.Uses[id]); fn != nil {
				return fn, idx, true
			}
		}
		return nil, 0, false
	}
	for node, dp := range s.declPkg {
		if dp != p {
			continue
		}
		var ft *ast.FuncType
		switch d := node.(type) {
		case *ast.FuncDecl:
			ft = d.Type
		case *ast.FuncLit:
			ft = d.Type
		}
		if ft == nil || ft.Pos() > o.Pos() || o.Pos() > ft.End() {
			continue
		}
		for i := 0; ; i++ {
			po := paramObj(p.info, ft, i)
			if po == nil {
				break
			}
			if po == o {
				return node, i, false
			}
		}
	}
	return nil, 0, false
}

func (s *scanner) forward(fn ast.Node, idx int, variadic bool, sink, pre, suf string) {
	f, l := s.pos(fn)
	key := fmt.Sprintf("%s:%d:%d:%s:%q:%q", f, l, idx, sink, pre, suf)
	if s.fwd[key] {
		return
	}
	s.fwd[key] = true
	s.pending = append(s.pending, forward{fn: fn, param: idx, variadic: variadic, sink: sink, pre: pre, suf: suf})
}

// follow resolves the argument at the forwarded position of every call to
// the function.
func (s *scanner) follow(fw forward) {
	var target types.Object
	for o, n := range s.decls {
		if n == fw.fn {
			target = o
		}
	}
	if target == nil {
		f, l := s.pos(fw.fn)
		s.res.Problems = append(s.res.Problems, problem{fw.sink, f, l, s.funcOf(fw.fn), "a function literal whose calls the scan cannot find"})
		return
	}
	calls := 0
	for _, p := range s.order {
		for _, f := range p.files {
			ast.Inspect(f, func(n ast.Node) bool {
				c, ok := n.(*ast.CallExpr)
				if !ok || calleeObj(p.info, c.Fun) != target {
					return true
				}
				calls++
				s.mark(c)
				if fw.variadic {
					for i := fw.param; i < len(c.Args); i++ {
						s.resolveWrapped(p, c.Args[i], fw.sink, false, fw.pre, fw.suf)
					}
				} else if fw.param < len(c.Args) {
					s.resolveWrapped(p, c.Args[fw.param], fw.sink, false, fw.pre, fw.suf)
				}
				return true
			})
			// The function passed as a value hides its calls.
			ast.Inspect(f, func(n ast.Node) bool {
				id, ok := n.(*ast.Ident)
				if !ok || p.info.Uses[id] != target {
					return true
				}
				if c, ok := s.parents[id].(*ast.CallExpr); ok && c.Fun == id {
					return true
				}
				if sel, ok := s.parents[id].(*ast.SelectorExpr); ok {
					if c, ok := s.parents[sel].(*ast.CallExpr); ok && c.Fun == sel {
						return true
					}
				}
				s.problem(fw.sink, id, "a function that reads a %s name is used as a value", fw.sink)
				return true
			})
		}
	}
	if calls == 0 {
		s.problem(fw.sink, fw.fn, "a helper hands a %s name to a mechanism, and nothing calls it, so the name cannot be listed", fw.sink)
	}
}
