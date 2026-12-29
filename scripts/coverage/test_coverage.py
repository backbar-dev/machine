#!/usr/bin/env python3
"""Tests for the coverage extractor and check (scripts/coverage/).

    python3 scripts/coverage/test_coverage.py

The extractor runs on a copy of this Machine tree and on a small Interlock
module written here, so the test needs Go and no network.

PlantTest is the regression test for the check itself: each plant is a form of mechanism an earlier version missed or let through,
and each must make the check fail with its own message. GapTest holds the
forms the check cannot see, and fails when one of them starts to be caught.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"coverage_{name}", HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


extract = load("extract")
check = load("check")

INTERLOCK = {
    "go.mod": "module example.com/il\n\ngo 1.22\n",
    "internal/config/parse.go": '''
        package config

        import "os"

        func getenv(key, def string) string {
        	if v, ok := os.LookupEnv(key); ok {
        		return v
        	}
        	return def
        }

        func getbool(key string, def bool) bool { return getenv(key, "") == "true" || def }
        ''',
    "internal/config/config.go": '''
        package config

        import (
        	"os"
        	"strings"
        )

        type rate struct {
        	key string
        	def int
        }

        var RetiredSettings = []struct{ Name, Why string }{
        	{"OLD_THING", "OLD_THING is no longer read, so remove it."},
        }

        func rateLimits() []rate {
        	return []rate{{"RATELIMIT_PER_IP", 60}, {"", 0}}
        }

        func Load() {
        	_ = getenv("SESSION_TTL", "1h")
        	_ = getbool("TOTP_ENABLED", false)
        	for _, r := range rateLimits() {
        		if r.key != "" {
        			_ = getenv(r.key, "")
        		}
        	}
        	for _, r := range RetiredSettings {
        		if os.Getenv(r.Name) != "" {
        			panic(r.Why)
        		}
        	}
        	_ = os.Getenv(FeedTokenEnv("x"))
        }

        func FeedTokenEnv(group string) string {
        	return "GROUP_FEED_TOKEN_" + strings.ToUpper(group)
        }
        ''',
    "internal/config/config_test.go": '''
        package config

        func init() { _ = getenv("TEST_ONLY", "") }
        ''',
    "internal/email/email.go": "package email\n",
    "internal/server/server.go": '''
        package server

        import "net/http"

        const signedInPath = "/signed-in"

        const (
        	headerApp   = "X-Auth-App"
        	headerRoles = "Remote-Roles"
        )

        type Server struct{ secure bool }

        func (s *Server) routes(mux *http.ServeMux) {
        	mux.HandleFunc("GET /verify", s.handleVerify)
        	mux.HandleFunc("GET "+signedInPath, s.handleVerify)
        	mux.HandleFunc("GET /admin/one", s.handleVerify)
        	mux.HandleFunc("POST /admin/two", s.handleVerify)
        }

        func (s *Server) handleVerify(w http.ResponseWriter, r *http.Request) {
        	_ = r.Header.Get(headerApp)
        	h := w.Header()
        	h["Remote-User"] = []string{"x"}
        	h[headerRoles] = []string{"y"}
        	blankIdentity(w, "Remote-Assertion")
        	for _, k := range []string{"X-Real-Ip", "Forwarded"} {
        		r.Header.Del(k)
        	}
        	SetHostCookie(w, s.secure, "vps_auth_device", "v")
        }

        func blankIdentity(w http.ResponseWriter, names ...string) {
        	for _, n := range names {
        		w.Header()[n] = []string{""}
        	}
        }

        func HostCookie(secure bool, base string) string {
        	if secure {
        		return "__Host-" + base
        	}
        	return base
        }

        func SetHostCookie(w http.ResponseWriter, secure bool, name, value string) {
        	http.SetCookie(w, &http.Cookie{Name: HostCookie(secure, name), Value: value})
        }
        ''',
    "internal/roles/manifest.go": '''
        package roles

        const (
        	lineLabel = "@label"
        	linePath  = "@path"
        )
        ''',
    "deploy/auth.caddy": '''
        # guard-contract: 3
        (role) {
        	forward_auth auth:8080 {
        		header_up X-Auth-App "{args[0]}"
        		copy_headers Remote-User Remote-Email
        	}
        }

        (strip_public) {
        	request_header -Remote-Groups
        	request_header -*_*
        }
        ''',
    "main.go": '''
        package main

        import "os"

        func main() {
        	_ = os.Getenv("LISTEN_ADDR")
        	runSeed(os.Getenv)
        }

        func runSeed(getenv func(string) string) {
        	_ = getenv("SEED_ALLOW")
        }
        ''',
}

# The homes of the small Interlock above. home_*.go files are homes that the
# plants below create, to test what the check demands inside a home.
INTERLOCK_HOMES = {
    "setting": ["internal/config/", "main.go"],
    "route": ["internal/server/server.go", "internal/server/home_b3.go", "internal/server/home_b4.go",
              "internal/server/home_b7.go", "internal/server/home_r5.go", "internal/server/home_r7.go",
              "internal/server/home_r10.go"],
    "header": ["internal/server/server.go"],
    "cookie": ["internal/server/server.go"],
}

# The marker prefix, joined so that this file does not itself carry an
# unregistered marker name.
SC = "scaff" + "old-"

GO_HTTP = 'package server\n\nimport "net/http"\n\n'


def go(pkg: str, imports: str, body: str) -> str:
    return f"package {pkg}\n\nimport ({imports})\n\n{body}\n"


# Each plant: (label, edits, the text a failure must hold). An edit is
# (path, text) to write a file, ("+" + path, text) to append to one, or
# ("^" + path, (anchor, text)) to insert text after an anchor. Paths under
# il/ are in the small Interlock, paths under m/ in the copy of Machine.
# Each has a file name or a name of its own so that its failure can be told apart.
PLANTS = [
    # Settings.
    ("A1 os.Getenv in internal/email", [("il/internal/email/plant_a1.go",
        go("email", '"os"', 'var planted = os.Getenv("PLANTED_EMAIL")'))], "internal/email/plant_a1.go:"),
    ("A2 os.Getenv in internal/server", [("il/internal/server/plant_a2.go",
        go("server", '"os"', 'var planted = os.Getenv("PLANTED_SRV")'))], "internal/server/plant_a2.go:"),
    ("A3 os.Getenv in cmd/", [("il/cmd/x/plant_a3.go",
        go("main", '"os"', 'var planted = os.Getenv("PLANTED_CMD")\n\nfunc main() {}'))], "cmd/x/plant_a3.go:"),
    ("A4 a setting name built at run time, in the home", [("il/internal/config/plant_a4.go",
        go("config", '"os"', 'var k = "PLANTED_"\n\nvar planted = os.Getenv(k + string(rune(65)))'))],
     "internal/config/plant_a4.go#-"),
    ("A5 a joined constant, in the home", [("il/internal/config/plant_a5.go",
        go("config", '"os"', 'var planted = os.Getenv("PLANTED_" + "CFG")'))], '"PLANTED_CFG"'),
    ("N1 g := os.Getenv on a func line", [("il/internal/server/plant_n1.go",
        go("server", '"os"', 'func pl() string { g := os.Getenv\n\treturn g("PLANTED_ALIAS") }'))],
     "internal/server/plant_n1.go:"),
    ("N2 var get = os.LookupEnv", [("il/internal/server/plant_n2.go",
        go("server", '"os"', 'var get = os.LookupEnv\n\nfunc pl() bool { _, ok := get("PLANTED_LOOK"); return ok }'))],
     "internal/server/plant_n2.go:"),
    ("N3 a method value that reads the environment", [("il/internal/server/plant_n3.go",
        go("server", '"os"', 'type envr struct{}\n\nfunc (envr) Get(k string) string { return os.Getenv(k) }\n\n'
                             'func pl() string { f := envr{}.Get\n\treturn f("PLANTED_METHVAL") }'))],
     "internal/server/plant_n3.go:"),
    ("N4 syscall.Getenv", [("il/internal/server/plant_n4.go",
        go("server", '"syscall"', 'func pl() string { v, _ := syscall.Getenv("PLANTED_SYS"); return v }'))],
     "internal/server/plant_n4.go:"),
    ("N5 os.Environ", [("il/internal/server/plant_n5.go",
        go("server", '"os"; "strings"', 'func pl() string {\n\tfor _, e := range os.Environ() {\n'
                                        '\t\tif strings.HasPrefix(e, "PLANTED_ENV=") {\n\t\t\treturn e\n\t\t}\n\t}\n'
                                        '\treturn ""\n}'))], "internal/server/plant_n5.go:"),
    ("P1 a new top-level package", [("il/tools/pl/pl.go",
        go("pl", '"os"', 'var P = os.Getenv("PLANTED_TOOLS")'))], "tools/pl/pl.go:"),
    ("P2 a package under testdata, which only the tripwire reads", [("il/internal/server/testdata/pl/pl.go",
        'package pl\n\nimport "os"\n\nvar P = os.Getenv("PLANTED_TD")\n')], "internal/server/testdata/pl/pl.go:5"),
    ("P3 a nested module", [("il/sub/go.mod", "module example.com/sub\n\ngo 1.22\n"),
                            ("il/sub/s.go", go("sub", '"os"', 'var P = os.Getenv("PLANTED_SUBMOD")'))], "sub/s.go:"),
    ("P4 a file behind a build tag", [("il/internal/server/plant_p4.go",
        '//go:build demo\n\npackage server\n\nimport "os"\n\nvar plantedTag = os.Getenv("PLANTED_TAG")\n')],
     "internal/server/plant_p4.go:"),
    # Routes.
    ("B1 a route on the mux", [("^il/internal/server/server.go",
        ('mux.HandleFunc("GET /verify", s.handleVerify)', '\n\tmux.HandleFunc("GET /planted", s.handleVerify)'))],
     '"GET /planted"'),
    ("B2 two /admin/ routes on an admin mux, behind the wildcard", [("+il/internal/server/server.go",
        '\nfunc (s *Server) plantB2() {\n\tadmin := http.NewServeMux()\n\tadmin.HandleFunc("GET /admin/planted", nil)\n'
        '\tadmin.HandleFunc("GET /admin/zz-planted", nil)\n}\n')], "stands for 2 routes, and 4 routes under /admin/"),
    ("B3 fmt.Sprintf route, in a home", [("il/internal/server/home_b3.go",
        go("server", '"fmt"; "net/http"', 'func (s *Server) plantB3(mux *http.ServeMux) {\n'
                                          '\tmux.HandleFunc(fmt.Sprintf("GET /p%d", 1), nil)\n}'))],
     "internal/server/home_b3.go#Server.plantB3"),
    ("B4 a route through a local variable, in a home", [("il/internal/server/home_b4.go",
        go("server", '"net/http"; "strings"', 'func (s *Server) plantB4(mux *http.ServeMux) {\n'
                                              '\tpp := "GET /pv" + strings.ToLower("X")\n\tmux.HandleFunc(pp, nil)\n}'))],
     "internal/server/home_b4.go#Server.plantB4"),
    ("B5 a route in internal/demo", [("il/internal/demo/plant_b5.go",
        go("demo", '"net/http"', 'func R(m *http.ServeMux) { m.HandleFunc("GET /planted-demo", nil) }'))],
     "internal/demo/plant_b5.go:"),
    ("B6 http.HandleFunc on the default mux", [("il/internal/server/plant_b6.go",
        go("server", '"net/http"', 'func init() { http.HandleFunc("GET /planted-dflt", nil) }'))],
     "internal/server/plant_b6.go:"),
    ("B7 a HandleFunc call over several lines, in a home", [("il/internal/server/home_b7.go",
        go("server", '"net/http"', 'func (s *Server) plantB7(mux *http.ServeMux) {\n\tmux.HandleFunc(\n'
                                   '\t\t"GET /planted-ml", nil)\n}'))], '"GET /planted-ml"'),
    ("R1 HandleFunc through an interface", [("il/internal/server/plant_r1.go",
        go("server", '"net/http"', 'type reg interface {\n\tHandleFunc(string, func(http.ResponseWriter, *http.Request))\n}\n\n'
                                   'func pl(r reg) { r.HandleFunc("GET /planted-iface", nil) }'))],
     "internal/server/plant_r1.go:"),
    ("R2 a wrapper function", [("il/internal/server/plant_r2.go",
        go("server", '"net/http"', 'func add(m *http.ServeMux, p string, h http.HandlerFunc) { m.HandleFunc(p, h) }\n\n'
                                   'func pl(m *http.ServeMux) { add(m, "GET /planted-wrap", nil) }'))],
     "internal/server/plant_r2.go:"),
    ("R3 a route table in a loop", [("il/internal/server/plant_r3.go",
        go("server", '"net/http"', 'var tbl = map[string]http.HandlerFunc{"GET /planted-map": nil}\n\n'
                                   'func pl(m *http.ServeMux) {\n\tfor p, h := range tbl {\n\t\tm.HandleFunc(p, h)\n\t}\n}'))],
     "internal/server/plant_r3.go:"),
    ("R4 a route in a struct field", [("il/internal/server/plant_r4.go",
        go("server", '"net/http"', 'type rt struct{ p string }\n\n'
                                   'func pl(m *http.ServeMux) { r := rt{p: "GET /planted-field"}; m.HandleFunc(r.p, nil) }'))],
     "internal/server/plant_r4.go:"),
    ("R5 a method value h := m.Handle", [("il/internal/server/plant_r5.go",
        go("server", '"net/http"', 'func pl(m *http.ServeMux) { h := m.Handle\n\th("GET /planted-mv", nil) }'))],
     "internal/server/plant_r5.go:"),
    ("R5b a method value, in a home", [("il/internal/server/home_r5.go",
        go("server", '"net/http"', 'func (s *Server) plantR5(m *http.ServeMux) {\n\th := m.Handle\n'
                                   '\th("GET /planted-mv", nil)\n}'))], "internal/server/home_r5.go#Server.plantR5"),
    ("R7 an uncalled helper that takes the route, in a home", [("il/internal/server/home_r7.go",
        go("server", '"net/http"', 'func plantR7(m *http.ServeMux, p string) { m.HandleFunc(p, nil) }'))],
     "internal/server/home_r7.go#plantR7"),
    ("R10 a route through an interface method, in a home", [("il/internal/server/home_r10.go",
        go("server", '"net/http"', 'type plantReg interface {\n\tHandleFunc(string, func(http.ResponseWriter, *http.Request))\n}\n\n'
                                   'func plantR10(r plantReg) { r.HandleFunc("GET /planted-iface", nil) }'))],
     "internal/server/home_r10.go#plantR10"),
    # Headers.
    ("C1 w.Header().Set", [("il/internal/server/plant_c1.go",
        GO_HTTP + 'func pl(w http.ResponseWriter) { w.Header().Set("X-Planted", "1") }\n')], "internal/server/plant_c1.go:"),
    ("C2 hdr := w.Header(); hdr.Set", [("il/internal/server/plant_c2.go",
        GO_HTTP + 'func pl(w http.ResponseWriter) {\n\thdr := w.Header()\n\thdr.Set("X-Planted-Two", "1")\n}\n')],
     "internal/server/plant_c2.go:"),
    ("C3 a header name that is not a constant", [("il/internal/server/plant_c3.go",
        GO_HTTP + 'func pl(w http.ResponseWriter, r *http.Request) { w.Header().Set(r.URL.Path, "1") }\n')],
     "internal/server/plant_c3.go:"),
    ("C4 a header in a root file", [("il/plant_c4.go",
        'package main\n\nimport "net/http"\n\nfunc pl(w http.ResponseWriter) { w.Header().Set("X-Planted-Root", "1") }\n')],
     "plant_c4.go:"),
    ("C6 an http.Header literal", [("il/internal/server/plant_c6.go",
        GO_HTTP + 'var pl = http.Header{"X-Planted-Lit": {"1"}}\n')], "internal/server/plant_c6.go:"),
    ("HH1 maps.Copy into the response's header", [("il/internal/server/plant_hh1.go",
        go("server", '"maps"; "net/http"', 'var extra = http.Header{"X-Planted-Maps": {"1"}}\n\n'
                                           'func pl(w http.ResponseWriter) { maps.Copy(w.Header(), extra) }'))],
     "internal/server/plant_hh1.go:"),
    ("HH2 headers from a map, in a loop", [("il/internal/server/plant_hh2.go",
        GO_HTTP + 'var extra = map[string]string{"X-Planted-Loop": "1"}\n\n'
                  'func pl(w http.ResponseWriter) {\n\tfor k, v := range extra {\n\t\tw.Header().Set(k, v)\n\t}\n}\n')],
     "internal/server/plant_hh2.go:"),
    ("HH3 a textproto.MIMEHeader", [("il/internal/server/plant_hh3.go",
        go("server", '"net/textproto"', 'func pl(h textproto.MIMEHeader) { h.Set("X-Planted-Tp", "1") }'))],
     "internal/server/plant_hh3.go:"),
    ("HH5 r.Header assigned and indexed", [("il/internal/server/plant_hh5.go",
        GO_HTTP + 'func pl(r *http.Request) {\n\tr.Header = http.Header{}\n\tr.Header["X-Planted-Idx"] = []string{"1"}\n}\n')],
     "internal/server/plant_hh5.go:"),
    # Cookies.
    ("H1 an http.Cookie literal", [("il/internal/server/plant_h1.go",
        GO_HTTP + 'func pl(w http.ResponseWriter) { http.SetCookie(w, &http.Cookie{Name: "planted_ck"}) }\n')],
     "internal/server/plant_h1.go:"),
    ("H2 a cookie set through the home's helper", [("il/internal/server/plant_h2.go",
        GO_HTTP + 'func pl(w http.ResponseWriter) { SetHostCookie(w, true, "planted_ck2", "") }\n')],
     '"__Host-planted_ck2"'),
    ("H4 a header line written as raw bytes", [("il/internal/server/plant_h4.go",
        go("server", '"fmt"; "io"', 'func pl(w io.Writer) { fmt.Fprintf(w, "X-Planted-Raw: 1\\r\\n") }'))],
     '"X-Planted-Raw"'),
    ("MH a mail header in an API's Headers map", [("il/internal/email/plant_mh.go",
        'package email\n\ntype req struct{ Headers map[string]string }\n\n'
        'func pl(r *req) { r.Headers = map[string]string{"X-Planted-Mail": "1"} }\n')], '"X-Planted-Mail"'),
    ("Z10 Hijack and a raw write, in a home file", [("+il/internal/server/server.go",
        '\nfunc plHJ(w http.ResponseWriter) {\n\tc, b, _ := w.(http.Hijacker).Hijack()\n'
        '\tb.WriteString("X-Planted-HJ: 1")\n\tc.Close()\n}\n')], "outside the hijack home"),
    # Manifest keywords and the catalogue.
    ("D1 a keyword in manifest.go", [("^il/internal/roles/manifest.go",
        ('linePath  = "@path"', '\n\tlinePlanted = "@planted"'))], '"@planted"'),
    ("D2 a keyword in another roles file", [("il/internal/roles/plant_d2.go",
        'package roles\n\nconst linePlantedTwo = "@plantedtwo"\n')], '"@plantedtwo"'),
    ("D3 a keyword followed by a space", [("il/internal/roles/plant_d3.go",
        go("roles", '"strings"', 'func pl(s string) bool { return strings.HasPrefix(s, "@plantsp ") }'))], '"@plantsp"'),
    ("F1 a snippet in the catalogue", [("+il/deploy/auth.caddy", "\n(planted_snip) {\n\theader -X-Foo\n}\n")],
     '"planted_snip"'),
    ("F2 a header in a block of the catalogue", [("+il/deploy/auth.caddy",
        "\n(role) {\n\theader @all { # b\n\t\tmatch { # c\n\t\t\theader X-Other *\n\t\t} # end\n\t\tX-Planted-Block yes\n\t\tdefer\n\t}\n}\n")], '"X-Planted-Block"'),
    # Machine markers.
    ("E1 a marker in an awk test", [("^m/docker/render-caddy-routes.sh",
        (f"{SC}framable[[:space:]]*$/) {{ framable = 1 }}",
         f"\n            if (trimmed ~ /^#[[:space:]]*{SC}planted[[:space:]]*$/) {{ planted = 1 }}"))],
     f'"{SC}planted" is not in the marker registry'),
    ("E2 a marker in an unlisted checker", [("m/scripts/server/check-planted.sh",
        f'#!/bin/bash\ngrep -q "^#[[:space:]]*{SC}plantedb" "$1"\n')], f'"{SC}plantedb" is not'),
    ("E4 a marker in ansible/", [("m/ansible/roles/x/check.sh", f"grep {SC}plantedd\n")], f'"{SC}plantedd" is not'),
    ("K3 a marker built by an f-string", [("+m/docker/stacklib.py", f'\nK = "plantedf"\nMK = f"{SC}{{K}}"\n')],
     "docker/stacklib.py:"),
    ("K4 a marker in Go, in deployd/", [("m/deployd/planted.go", f'package x\n\nconst M = "# {SC}plantedgo"\n')],
     f'"{SC}plantedgo" is not'),
    ("K5 a marker in an Ansible template", [("m/ansible/roles/x/templates/p.j2", f'{{{{ "# {SC}plantedj2" }}}}\n')],
     f'"{SC}plantedj2" is not'),
    # Machine generated files.
    ("G1 a shell output", [("^m/docker/render-caddy-routes.sh",
        ('members_file="$out_dir/member-readers.tsv"', '\nplanted_file="$out_dir/planted.tsv"'))],
     '".generated/caddy/planted.tsv"'),
    ("G2 a .json output", [("^m/docker/render-caddy-routes.sh",
        ('members_file="$out_dir/member-readers.tsv"', '\nplanted_json="$out_dir/planted.json"'))],
     '".generated/caddy/planted.json"'),
    ("G4 os.path.join", [("+m/docker/render-app-links.py",
        '\n\ndef plant_g4(out_dir):\n    open(os.path.join(out_dir, "plantedfive.yml"), "w")\n')],
     '".generated/caddy/plantedfive.yml"'),
    ("G5 pathlib", [("+m/docker/render-app-uids.py",
        '\n\ndef plant_g5(out_dir):\n    (out_dir / "plantedsix.yml").write_text("")\n')],
     '".generated/caddy/plantedsix.yml"'),
    ("F1 an f-string output with a variable", [("+m/docker/render-app-links.py",
        '\n\ndef plant_f1(out_dir, n):\n    open(f"{out_dir}/planted-{n}.yml", "w")\n')], '".generated/caddy/planted-/"'),
    ("F2 an f-string output", [("+m/docker/render-app-links.py",
        '\n\ndef plant_f2(out_dir):\n    open(f"{out_dir}/plantedfs.yml", "w")\n')], '".generated/caddy/plantedfs.yml"'),
    ("F3 Path.joinpath", [("+m/docker/render-app-links.py",
        '\n\ndef plant_f3(out_dir):\n    out_dir.joinpath("plantedjp.yml").write_text("")\n')],
     '".generated/caddy/plantedjp.yml"'),
    ("F4 an unlisted renderer", [("m/scripts/server/render-planted.py",
        'import os\n\n\ndef w(root):\n    open(os.path.join(root, ".generated", "caddy", "plantedun.yml"), "w")\n')],
     "scripts/server/render-planted.py:5"),
    ("F5 a shell redirect", [("+m/docker/render-caddy-routes.sh", '\necho x > "${out_dir}/plantedredir.conf"\n')],
     '".generated/caddy/plantedredir.conf"'),
    ("F6 a shell output named by a variable, seen in the render", [("+m/docker/render-caddy-routes.sh",
        '\nf=plantedv; echo x > "$out_dir/$f.yml"\n')], '".generated/caddy/plantedv.yml"'),
    # Machine snippets, manifest lines and networks.
    ("S1 a snippet in an awk regex", [("^m/docker/render-caddy-routes.sh",
        ("imported ~ /^protected/", " || imported ~ /^plantedsnip$/"))], '"plantedsnip"'),
    ("S3 a snippet in a shell printf", [("+m/docker/render-caddy-routes.sh",
        '\nplant_s3() { printf "\\timport plantedsnipthree\\n"; }\n')], '"plantedsnipthree"'),
    ("S5 a snippet with a digit", [("+m/docker/render-caddy-routes.sh", '\nplant_s5() { echo "    import role_v2 x"; }\n')],
     '"role_v2"'),
    ("M3 a manifest keyword followed by a space", [("+m/scripts/server/backbarproxy.py",
        '\n\ndef plant_m3(copy):\n    return "@plantedthree " + copy\n')], '"@plantedthree"'),
    ("M4 a manifest line from another writer", [("+m/scripts/server/render-backbar-compose.py",
        '\n\ndef plant_m4(copy):\n    return f"@plantedfour\\t{copy}"\n')], '"@plantedfour"'),
    ("M6 a manifest keyword with a digit", [("+m/docker/render-app-roles.sh",
        "\nplant_m6() { printf '@planted9\\t%s\\n' x; }\n")], '"@planted9"'),
    ("NW1 a network in render-backbar-compose.py", [("+m/scripts/server/render-backbar-compose.py",
        '\n\ndef plant_nw1(app):\n    return f"{app}_plantednet"\n')], '"<app>_plantednet"'),
    ("NW2 a network in shell, without printf", [("+m/docker/render-caddy-routes.sh",
        '\nplant_nw2() { net="${app}_plantednetsh"; }\n')], '"<app>_plantednetsh"'),
    ("NW3 a second network list built at run time", [("+m/scripts/server/backbarlib.py",
        '\nNETWORK_SUFFIXES = tuple(NETWORK_SUFFIXES)\n')], "NETWORK_SUFFIXES must be one literal tuple of names"),
    # The table.
    ("X3 an outside row whose place does not exist", [("+m/spec/backbar-yaml/v1/coverage.tsv",
        "CV-998\tinterlock\tbehaviour\tteleporting\tinternal/nowhere.go\tyes\tcovered\t\tundecided\toutside\t\t\n")],
     "internal/nowhere.go does not exist"),
    ("X7 a wildcard setting row", [("+m/spec/backbar-yaml/v1/coverage.tsv",
        "CV-999\tinterlock\tsetting\t*\tx\tno\tcovered\t\tundecided\tcode\t\t\n")], 'no interlock setting "*"'),
]

# What the check cannot see. The PR and check.py's documentation say so;
# this test keeps that list honest, because it fails as soon as the check
# starts to catch one of them.
GAPS = [
    ("K1 a marker joined in shell", [("+m/docker/render-caddy-routes.sh",
        '\nplant_k1() { m="scaffold"; m="$m-plantedcat"; grep -q "# $m" "$1"; }\n')]),
    ("K2 a marker joined in Python", [("+m/docker/stacklib.py", '\nMK = "scaff" + "old-plantedpy"\n')]),
    ("E1 an embedded file", [("il/internal/server/plant_gap_e1.go",
        'package server\n\nimport _ "embed"\n\n//go:embed plant_gap_e1.txt\nvar plantedTxt string\n'),
        ("il/internal/server/plant_gap_e1.txt", "PLANTED_EMBED\n")]),
    ("E2 go:generate", [("il/internal/server/plant_gap_e2.go",
        'package server\n\n//go:generate sh -c "echo x > zz_generated.go"\n')]),
    ("P5 a _test.go file", [("il/internal/server/plant_gap_test.go",
        go("server", '"os"', 'var plantedT = os.Getenv("PLANTED_TESTFILE")'))]),
    ("P6 an assembly file", [("il/internal/server/plant_gap_amd64.s", '#include "textflag.h"\n// PLANTED\n')]),
]


def apply(base: Path, edits) -> None:
    for path, text in edits:
        op = path[0] if path[0] in "+^" else ""
        rel = path[len(op):]
        tree, rel = rel.split("/", 1)
        p = base / {"il": "interlock", "m": "machine"}[tree] / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if op == "^":
            anchor, new = text
            t = p.read_text()
            assert anchor in t, f"anchor missing in {path}: {anchor}"
            p.write_text(t.replace(anchor, anchor + new, 1))
        elif op == "+":
            p.write_text(p.read_text() + text)
        else:
            p.write_text(text)


def write_tree(base: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(text).lstrip("\n"))


def names(found, component, kind):
    return {n for (c, k, n) in found.items if c == component and k == kind}


class Fixture:
    """A copy of Machine and the small Interlock, with homes and a table that
    agree. Built once; each test that plants copies it."""

    _base = None

    @classmethod
    def base(cls) -> "Fixture":
        if cls._base is None:
            cls._base = Fixture()
        return cls._base

    def __init__(self, source: "Fixture | None" = None) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root = base
        self.machine = base / "machine"
        self.il = base / "interlock"
        if source is not None:
            shutil.copytree(source.machine, self.machine, symlinks=True)
            shutil.copytree(source.il, self.il, symlinks=True)
            self.found = source.found
            return
        shutil.copytree(ROOT, self.machine, symlinks=True,
                        ignore=shutil.ignore_patterns(".git", "__pycache__", ".coverage-interlock"))
        write_tree(self.il, INTERLOCK)
        self.write_homes()
        self.found = extract.extract(self.machine, self.il)
        self.write_table()

    def write_homes(self) -> None:
        path = self.machine / extract.HOMES
        keep = [l for l in path.read_text().splitlines()
                if l.split("\t")[0] not in INTERLOCK_HOMES or l.startswith("#")]
        keep += [f"{s}\t{p}\t" for s, ps in INTERLOCK_HOMES.items() for p in ps]
        path.write_text("\n".join(keep) + "\n")

    def write_table(self) -> None:
        rows, n = [], 1
        admin = 0
        for (c, k, name) in sorted(self.found.items):
            if k == "route" and " /admin/" in name:
                admin += 1
                continue
            rows.append([c, k, name, "x", "code"])
        if admin:
            rows.append(["interlock", "route", f"* /admin/* [{admin}]", "x", "code"])
        # Several expressions in one function share a dynamic row for their kind.
        dynamic = {(p["component"], p["kind"], p["where"]) for p in self.found.problems}
        for component, kind, where in sorted(dynamic):
            rows.append([component, kind, "built at run time", where, "dynamic"])
        out = ["\t".join(check.COLUMNS)]
        for c, k, name, where, chk in rows:
            out.append("\t".join([f"CV-{n:03d}", c, k, name, where, "yes", "covered", "", "undecided", chk, "", ""]))
            n += 1
        (self.machine / check.TABLE).write_text("\n".join(out) + "\n")

    def run(self) -> tuple[int, str]:
        r = subprocess.run([sys.executable, str(self.machine / "scripts/coverage/check.py"),
                            "--machine", str(self.machine), "--interlock", str(self.il)],
                           capture_output=True, text=True)
        return r.returncode, r.stderr

    def cleanup(self) -> None:
        self.tmp.cleanup()


class ExtractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = Fixture.base()
        cls.found = cls.fx.found

    def test_settings(self):
        got = names(self.found, "interlock", "setting")
        self.assertEqual(got, {"SESSION_TTL", "TOTP_ENABLED", "RATELIMIT_PER_IP", "LISTEN_ADDR", "SEED_ALLOW"})
        self.assertEqual(names(self.found, "interlock", "setting-retired"), {"OLD_THING"})

    def test_a_name_built_at_run_time_is_a_problem_keyed_by_function(self):
        where = {p["where"] for p in self.found.problems if p["component"] == "interlock"}
        self.assertEqual(where, {"internal/config/config.go#Load"})

    def test_routes(self):
        self.assertEqual(names(self.found, "interlock", "route"),
                         {"GET /verify", "GET /signed-in", "GET /admin/one", "POST /admin/two"})

    def test_manifest_keywords(self):
        self.assertEqual(names(self.found, "interlock", "manifest-line"), {"@label", "@path"})

    def test_headers(self):
        got = names(self.found, "interlock", "header")
        self.assertEqual(got, {"X-Auth-App", "Remote-User", "Remote-Roles", "Remote-Assertion", "X-Real-Ip",
                               "Forwarded", "Remote-Email", "Remote-Groups", "*_*"})

    def test_snippets_and_cookies(self):
        self.assertEqual(names(self.found, "interlock", "snippet"), {"role", "strip_public"})
        self.assertEqual(names(self.found, "interlock", "cookie"), {"__Host-vps_auth_device"})

    def test_machine_surfaces(self):
        markers = names(self.found, "machine", "marker")
        for want in ("members", "roles", "egress-open", "app-uid-shared", "lint: public", "lint: open-path"):
            self.assertIn(SC + want, markers)
        self.assertNotIn(SC + "drift", markers, "the registry lists it as other")
        self.assertIn("@contract", names(self.found, "machine", "manifest-line"))
        self.assertIn(".generated/caddy/route-access.tsv", names(self.found, "machine", "generated-file"))
        self.assertIn("<app>_members", names(self.found, "machine", "network"))
        snippets = names(self.found, "machine", "snippet")
        self.assertIn("role_redir", snippets)
        self.assertNotIn("sys", snippets, "a Python import is not a Caddy import")

    def test_network_suffixes_come_from_the_shared_literal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_tree(root, {"docker/render-app-links.py": 'SCAFFOLD_NETS = ("edge",)\n'})
            for source in ("", "NETWORK_SUFFIXES = tuple(names)", 'NETWORK_SUFFIXES = ("_new", dynamic)'):
                with self.subTest(source=source):
                    write_tree(root, {"scripts/server/backbarlib.py": source})
                    found = extract.Found()
                    extract.machine_networks(root, found, {})
                    self.assertTrue(any("NETWORK_SUFFIXES" in str(p) for p in found.problems))
            write_tree(root, {"scripts/server/backbarlib.py": 'A, B = NETWORK_SUFFIXES = ("_new", "_old")'})
            found = extract.Found()
            extract.machine_networks(root, found, {})
            self.assertFalse(found.problems)
            self.assertEqual(names(found, "machine", "network"), {"edge", "<app>_new", "<app>_old"})

    def test_the_render_is_read(self):
        wheres = {w for ws in self.found.items.values() for w in ws}
        self.assertTrue(any(w.startswith("fixture:coverage/.generated/caddy/egress.yml") for w in wheres))
        self.assertIn(".generated/caddy/app-links.yml", names(self.found, "machine", "generated-file"))
        self.assertIn("link_<a>_<b>", names(self.found, "machine", "network"))

    def test_the_fixture_table_agrees(self):
        rc, err = self.fx.run()
        self.assertEqual(rc, 0, err)


class PlantTest(unittest.TestCase):
    """Every plant must fail the check."""

    @classmethod
    def setUpClass(cls):
        cls.fx = Fixture(Fixture.base())
        for _, edits, _ in PLANTS:
            apply(cls.fx.root, edits)
        cls.rc, cls.err = cls.fx.run()
        cls.fails = [l for l in cls.err.splitlines() if l.startswith("FAIL: ")]

    @classmethod
    def tearDownClass(cls):
        cls.fx.cleanup()

    def test_the_check_exits_non_zero(self):
        self.assertEqual(self.rc, 1, self.err)

    def test_each_plant_fails(self):
        for label, _, want in PLANTS:
            with self.subTest(label):
                self.assertTrue(any(want in f for f in self.fails), f"{label}: no failure holds {want!r}\n{self.err}")


class GapTest(unittest.TestCase):
    """The forms the check cannot see still pass, as the PR records."""

    def test_the_known_gaps_pass(self):
        fx = Fixture(Fixture.base())
        try:
            for _, edits in GAPS:
                apply(fx.root, edits)
            rc, err = fx.run()
            self.assertEqual(rc, 0, "a known gap is now caught; take it off GAPS and out of the PR's list\n" + err)
        finally:
            fx.cleanup()


HEADER = "\t".join(check.COLUMNS)


def table(*rows: str) -> list[dict[str, str]]:
    with tempfile.NamedTemporaryFile("w", suffix=".tsv", delete=False) as f:
        f.write("# comment\n" + HEADER + "\n" + "".join(r + "\n" for r in rows))
    out, problems = check.read_table(Path(f.name))
    Path(f.name).unlink()
    assert not problems, problems
    return out


def row(id_, comp, kind, name, status="covered", spec="A3", outcome="undecided", chk="code", audit="", where="x"):
    return "\t".join([id_, comp, kind, name, where, "yes", status, spec, outcome, chk, audit, ""])


SECTIONS = {"A3", "A10.2"}


class CheckTest(unittest.TestCase):
    def found(self, *keys):
        return {k: {"f:1"} for k in keys}

    def test_agreement(self):
        rows = table(row("CV-001", "interlock", "setting", "A"),
                     row("CV-002", "interlock", "route", "* /admin* [1]"))
        found = self.found(("interlock", "setting", "A"), ("interlock", "route", "GET /admin/x"))
        self.assertEqual(check.validate(rows, SECTIONS, False), [])
        self.assertEqual(check.compare(rows, found), [])

    def test_code_without_row_fails(self):
        rows = table(row("CV-001", "interlock", "setting", "A"))
        problems = check.compare(rows, self.found(("interlock", "setting", "A"), ("interlock", "setting", "B")))
        self.assertEqual(len(problems), 1)
        self.assertIn('"B"', problems[0])

    def test_row_without_code_fails_unless_spec_only(self):
        rows = table(row("CV-001", "interlock", "setting", "A"),
                     row("CV-002", "interlock", "setting", "GONE"),
                     row("CV-003", "interlock", "setting", "SPEC", chk="spec-only"),
                     row("CV-004", "machine", "label", "x.y", chk="outside"))
        problems = check.compare(rows, self.found(("interlock", "setting", "A")))
        self.assertEqual(len(problems), 1)
        self.assertIn("CV-002", problems[0])

    def test_spec_only_row_the_code_has_fails(self):
        rows = table(row("CV-001", "interlock", "setting", "A", chk="spec-only"))
        problems = check.compare(rows, self.found(("interlock", "setting", "A")))
        self.assertTrue(any("set check to code" in p for p in problems))

    def test_route_wildcard_count_must_match(self):
        rows = table(row("CV-001", "interlock", "route", "* /admin/* [2]"))
        found = self.found(("interlock", "route", "GET /admin/a"), ("interlock", "route", "GET /admin/b"),
                           ("interlock", "route", "GET /admin/c"))
        self.assertTrue(any("stands for 2 routes, and 3" in p for p in check.compare(rows, found)))
        self.assertTrue(any("stands for 2 routes, and 0" in p for p in check.compare(rows, {})))

    def test_route_wildcard_needs_a_count(self):
        rows = table(row("CV-001", "interlock", "route", "* /admin*"),
                     row("CV-002", "interlock", "route", "* /admin* [0]"))
        problems = check.validate(rows, SECTIONS, False)
        self.assertTrue(any("CV-001" in p and "[N]" in p for p in problems))
        self.assertTrue(any("CV-002" in p and "one route or more" in p for p in problems))

    def test_a_star_outside_routes_is_part_of_the_name(self):
        rows = table(row("CV-001", "interlock", "header", "X-*"))
        problems = check.compare(rows, self.found(("interlock", "header", "X-Foo")))
        self.assertTrue(any('"X-Foo"' in p for p in problems), "X-* hides nothing")
        self.assertTrue(any("CV-001" in p for p in problems), "and X-* itself is not in the code")

    def test_longest_wildcard_wins(self):
        rows = table(row("CV-001", "interlock", "route", "* /admin* [1]"),
                     row("CV-002", "interlock", "route", "* /admin/break* [1]"))
        found = self.found(("interlock", "route", "GET /admin/x"), ("interlock", "route", "GET /admin/break/1"))
        self.assertEqual(check.compare(rows, found), [])

    def test_unresolved_items_fail_without_a_dynamic_row(self):
        unresolved = [{"component": "interlock", "kind": "setting", "where": "a.go#Load", "what": "x"},
                      {"component": "interlock", "kind": "header", "where": "b.go#serve", "what": "y"},
                      {"component": "interlock", "kind": "outside-home", "where": "d.go:4", "what": "z"}]
        rows = table(row("CV-001", "interlock", "setting", "built", chk="dynamic", where="a.go#Load"),
                     row("CV-002", "interlock", "cookie", "stale", chk="dynamic", where="c.go#f"),
                     row("CV-003", "interlock", "outside-home", "excuse", chk="dynamic", where="d.go#f"))
        problems = check.compare(rows, {}, unresolved)
        self.assertEqual(len(problems), 4, problems)
        self.assertTrue(any("b.go#serve" in p for p in problems))
        self.assertTrue(any("d.go:4" in p and "no dynamic row can excuse it" in p for p in problems))
        self.assertTrue(any("CV-002" in p and "reports nothing" in p for p in problems))

    def test_a_dynamic_row_must_name_a_function(self):
        rows = table(row("CV-001", "interlock", "setting", "built", chk="dynamic", where="a.go:3"))
        self.assertTrue(any("path#function" in p for p in check.validate(rows, SECTIONS, False)))

    def test_outside_and_external_rows(self):
        rows = table(row("CV-001", "machine", "label", "a", chk="outside", where="scripts/server/no-such-script"),
                     row("CV-002", "machine", "label", "b", chk="outside", where="scripts/coverage"),
                     row("CV-003", "machine", "label", "c", chk="external", where="server repository"),
                     row("CV-004", "machine", "label", "d", chk="external", where="backbar-dev/interlock:deploy/auth.caddy"))
        problems = check.validate(rows, SECTIONS, False, {"machine": ROOT})
        self.assertEqual(len(problems), 2, problems)
        self.assertTrue(any("CV-001" in p and "does not exist" in p for p in problems))
        self.assertTrue(any("CV-003" in p and "owner/repo:path" in p for p in problems))

    def test_missing_section_fails(self):
        rows = table(row("CV-001", "interlock", "setting", "A", spec="A99"))
        self.assertTrue(any("A99" in p for p in check.validate(rows, SECTIONS, False)))

    def test_malformed_rows_fail(self):
        rows = table(row("CV-001", "interlock", "setting", "A", status="maybe"),
                     row("CV-001", "interlock", "setting", "B"),
                     row("X-3", "interlock", "setting", "C"),
                     row("CV-004", "machine", "label", "D"),
                     row("CV-005", "interlock", "setting", "E", audit="item 3"))
        problems = check.validate(rows, SECTIONS, False)
        self.assertTrue(any("status" in p for p in problems))
        self.assertTrue(any("also used" in p for p in problems))
        self.assertTrue(any("CV- and three" in p for p in problems))
        self.assertTrue(any("must be outside" in p for p in problems))
        self.assertTrue(any("audit must" in p for p in problems))

    def test_require_outcomes(self):
        rows = table(row("CV-001", "interlock", "setting", "A"),
                     row("CV-002", "interlock", "setting", "B", outcome="describe"))
        self.assertEqual(check.validate(rows, SECTIONS, False), [])
        problems = check.validate(rows, SECTIONS, True)
        self.assertEqual(len(problems), 1)
        self.assertIn("CV-001", problems[0])

    def test_outcomes_that_change_or_wait_need_a_note(self):
        rows = table(row("CV-001", "interlock", "setting", "A", outcome="secure"),
                     row("CV-002", "interlock", "setting", "B", outcome="owner"),
                     row("CV-003", "interlock", "setting", "C", outcome="out"),
                     row("CV-004", "interlock", "setting", "D", outcome="describe"),
                     row("CV-005", "interlock", "setting", "E", outcome="done"))
        problems = check.validate(rows, SECTIONS, True)
        self.assertEqual(len(problems), 3)
        for i in ("CV-001", "CV-002", "CV-003"):
            self.assertTrue(any(i in p and "needs a note" in p for p in problems))

    def test_retired_outcomes_are_refused(self):
        rows = table(row("CV-001", "interlock", "setting", "A", outcome="change"),
                     row("CV-002", "interlock", "setting", "B", outcome="leave-out"))
        problems = check.validate(rows, SECTIONS, False)
        self.assertEqual(sum("outcome" in p for p in problems), 2)

    def test_real_table_is_well_formed(self):
        rows, problems = check.read_table(ROOT / check.TABLE)
        self.assertEqual(problems, [])
        machine_rows = [r for r in rows if r["component"] == "machine"]
        self.assertEqual(check.validate(machine_rows, check.spec_sections(ROOT / check.SPEC), False,
                                        {"machine": ROOT}), [])
        self.assertEqual(check.validate(rows, check.spec_sections(ROOT / check.SPEC), False), [])

    def test_a_single_interlock_input_cannot_move_alone(self):
        files = ("pins/interlock.json", "server-files/.scaffold-server.yml",
                 "scripts/containment/sources.tsv", "scripts/containment/fixture/apps/auth/docker-compose.yml",
                 "scripts/security-lab/labctl/go.mod")
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for name in files:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / name, root / name)
            pin = check.pinned_interlock(root)
            meta = json.loads((root / files[0]).read_text())
            for name, old in ((files[1], pin), (files[1], "backbar-dev/interlock"), (files[2], pin),
                              (files[3], pin), (files[3], meta["image_digest"]), (files[4], pin[:12])):
                with self.subTest(file=name, field=old):
                    p = root / name
                    original = p.read_text()
                    p.write_text(original.replace(old, "0" * len(old)))
                    with self.assertRaises(SystemExit):
                        check.pinned_interlock(root)
                    p.write_text(original)

            catalogue = root / "deploy/auth.caddy"
            catalogue.parent.mkdir()
            catalogue.write_text(f"# guard-contract: {meta['guard_contract']}\n")
            src = root / files[2]
            lines = src.read_text().splitlines()
            digest = hashlib.sha256(catalogue.read_bytes()).hexdigest()
            src.write_text("\n".join(line.rsplit("\t", 1)[0] + "\t" + digest
                                     if line.startswith("apps/auth/auth.caddy\t") else line for line in lines))
            self.assertEqual(check.pinned_interlock(root, root), pin)
            catalogue.write_text(catalogue.read_text() + "# different catalogue\n")
            with self.assertRaisesRegex(SystemExit, "digest"):
                check.pinned_interlock(root, root)
            meta["guard_contract"] += 1
            (root / files[0]).write_text(json.dumps(meta))
            with self.assertRaisesRegex(SystemExit, "contract"):
                check.pinned_interlock(root, root)

    def test_pin_is_one_commit_everywhere(self):
        pin = check.pinned_interlock(ROOT)
        self.assertRegex(pin, r"^[0-9a-f]{40}$")
        fixture = (ROOT / "scripts/containment/fixture/apps/auth/docker-compose.yml").read_text()
        self.assertIn(f"interlock:sha-{pin}@sha256:", fixture)


if __name__ == "__main__":
    unittest.main(verbosity=1)
