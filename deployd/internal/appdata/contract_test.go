package appdata

import (
	"strings"
	"testing"
)

func TestValues(t *testing.T) {
	good := "sha256:" + strings.Repeat("a", 64)
	for _, bad := range []string{" ", "sha256:", good + "a", good[:70], strings.ToUpper(good), " " + good, good + "\n", strings.Repeat("a", 64)} {
		v := Read(map[string]string{LabelData: bad})
		if v.State != Malformed || v.Same(v) || v.String() != "unknown" {
			t.Errorf("%q read as %+v", bad, v)
		}
	}
	if v := Read(map[string]string{LabelData: ""}); v.State != Absent || v.Same(v) {
		t.Errorf("an empty label read as %+v", v)
	}
	absent, valid := Read(nil), Read(map[string]string{LabelData: good})
	if absent.State != Absent || absent.Same(absent) || !valid.Same(valid) || valid.Same(absent) || valid.String() != good {
		t.Fatalf("%+v %+v", absent, valid)
	}
}

func TestDeclarations(t *testing.T) {
	d := strings.Repeat("a", 64)
	one := func(targets string) string {
		return `[{"migration":"0002_a.sql","sha256":"` + d + `","targets":[` + targets + `]}]`
	}
	for _, bad := range []string{" ", "null", "{}", "notes:changed", "[1]", "[null]", one(""), one(`"*"`), one(`"*.*"`), one(`"*.status"`), one(`"orders"`), one(`"orders."`),
		one(`"orders.a.b"`), one(`"orders.*x"`), one(`"or ders.a"`), one(`"kit_migrations.*"`), one(`"KIT_MIGRATIONS.sha256"`), one(`"a.b"`) + "x", one(`"a.b"`) + one(`"a.b"`),
		strings.Replace(one(`"a.b"`), d, d[1:], 1), strings.Replace(one(`"a.b"`), d, strings.ToUpper(d), 1), strings.Replace(one(`"a.b"`), "0002_a.sql", "../a.sql", 1),
		strings.Replace(one(`"a.b"`), `"targets"`, `"more":1,"targets"`, 1), strings.Replace(one(`"a.b"`), `"migration"`, `"name"`, 1),
		"[" + strings.Trim(one(`"a.b"`), "[]") + "," + strings.Trim(one(`"a.b"`), "[]") + "]", strings.Repeat(" ", maxChangesLabel) + "[]"} {
		if got, err := ReadChanges(map[string]string{LabelChanges: bad}); err == nil || got != nil {
			t.Errorf("%.80q read as %v", bad, got)
		}
	}
	for _, none := range []map[string]string{nil, {LabelChanges: ""}, {LabelChanges: "[]"}} {
		if got, err := ReadChanges(none); err != nil || len(got) != 0 {
			t.Errorf("%v: %v %v", none, got, err)
		}
	}
	decl, err := ReadChanges(map[string]string{LabelChanges: one(`"Orders.Status"`)})
	if err != nil {
		t.Fatal(err)
	}
	ran := []Applied{{Database: "v/app.db", Migration: Migration{"0002_a.sql", d}}}
	status := TableChange{Database: "v/app.db", Table: "orders", Before: 9, After: 9, Columns: map[string]int64{"status": 4}}
	if left := decl.Undeclared(Comparison{Changes: []TableChange{status}, Applied: ran}); len(left) != 0 {
		t.Fatalf("left %+v", left)
	}
	elsewhere := []Applied{{Database: "v/other.db", Migration: ran[0].Migration}}
	for _, a := range [][]Applied{nil, elsewhere} {
		if left := decl.Undeclared(Comparison{Changes: []TableChange{status}, Applied: a}); len(left) != 1 {
			t.Fatalf("%v granted it", a)
		}
	}
	both := status
	both.Columns = map[string]int64{"status": 4, "total": 2}
	both.Removed, both.After = 1, 8
	left := decl.Undeclared(Comparison{Changes: []TableChange{both}, Applied: ran})
	if len(left) != 1 || left[0].Describe() != "change total in 2 of 9 existing rows of orders and remove 1 of 9 existing rows of orders" {
		t.Fatalf("left %+v", left)
	}
	if left := decl.Undeclared(Comparison{Changes: []TableChange{{Table: Files, Before: 3, Removed: 1}}, Applied: ran}); len(left) != 1 {
		t.Fatal("a file's removal was let through")
	}
}

func TestNamesInAlerts(t *testing.T) {
	for _, n := range []string{"orders", "Order_items-2", "0002_a.sql", strings.Repeat("a", 64)} {
		if got := Printable("table", n); got != n {
			t.Errorf("%q shown as %q", n, got)
		}
	}
	for _, n := range []string{"", "two words", "a\nb", "a`b", "-a", "é", strings.Repeat("a", 65)} {
		if got := Printable("column", n); got != "a column with an unusual name" {
			t.Errorf("%q shown as %q", n, got)
		}
	}
	var many []TableChange
	for i := 0; i < 50; i++ {
		many = append(many, TableChange{Table: strings.Repeat("t", 64), Before: 9, After: 8, Removed: 1, Columns: map[string]int64{strings.Repeat("c", 64): 2}})
	}
	if got := DescribeAll(many); len(got) > 1300 || !strings.Contains(got, "make 94 more changes like these") {
		t.Fatalf("%d characters: %s", len(got), got)
	}
}

func TestLedger(t *testing.T) {
	l := &Ledgers{Dir: t.TempDir()}
	x, err := l.Load("notes")
	if err != nil {
		t.Fatal(err)
	}
	x.Pending, x.Attempts = &Opening{Data: "b"}, 2
	if err := l.Save(x); err != nil {
		t.Fatal(err)
	}
	if got := l.Pending(); len(got) != 1 || got[0] != "notes" {
		t.Fatalf("pending %v", got)
	}
	for _, d := range []string{"b", "b", "c", "b"} {
		x.Settle(Opening{Data: d})
	}
	if x.Pending != nil || x.Attempts != 0 || len(x.Opened) != 3 {
		t.Fatalf("%+v", x)
	}
	if _, err := l.Load("../x"); err == nil {
		t.Fatal("a path was accepted")
	}
}

func TestLost(t *testing.T) {
	gone := TableChange{Table: "topics", Before: 7, Removed: 7, Gone: true}
	empty := TableChange{Table: "messages", Before: 40, Removed: 40}
	damaged := TableChange{Database: "v/app.db", Table: Damaged, Before: 1, Removed: 1}
	all := Comparison{Changes: []TableChange{gone, empty, damaged,
		{Table: "expired", Before: 40, After: 2, Removed: 38},
		{Table: "rekeyed", Before: 5, After: 5, Removed: 5},
		{Table: Files, Before: 3, Removed: 3}}}
	want := "remove the table topics, which holds 7 rows, and empty the table messages, which holds 40 rows, and leave the database app.db damaged"
	if got := DescribeAll(Lost(all)); got != want {
		t.Fatalf("%q", got)
	}
	anything := Declarations{Migration{"0002_a.sql", "d"}: {{Table: Damaged, Column: "*"}}}
	if left := anything.Undeclared(Comparison{Changes: []TableChange{damaged}, Applied: []Applied{{Database: "v/app.db", Migration: Migration{"0002_a.sql", "d"}}}}); len(left) != 1 {
		t.Fatal("damage was declared away")
	}
}

func TestBeyond(t *testing.T) {
	col := func(db, table string, n int64, cols ...string) TableChange {
		c := TableChange{Database: db, Table: table, Before: 9, Columns: map[string]int64{}}
		for _, x := range cols {
			c.Columns[x] = n
		}
		return c
	}
	gone := func(db, table string, n int64) TableChange {
		return TableChange{Database: db, Table: table, Before: 9, Removed: n}
	}
	seen := []TableChange{col("v/a.db", "notes", 2, "state"), gone("v/a.db", "saves", 1)}
	for name, c := range map[string]struct {
		now  TableChange
		left int
	}{
		"more rows":          {col("v/a.db", "Notes", 7, "state"), 0},
		"more rows gone":     {gone("v/a.db", "saves", 5), 0},
		"another column":     {col("v/a.db", "notes", 1, "state", "body"), 1},
		"rows gone instead":  {gone("v/a.db", "notes", 1), 1},
		"values instead":     {col("v/a.db", "saves", 1, "what"), 1},
		"another database":   {col("v/b.db", "notes", 1, "state"), 1},
		"another table":      {gone("v/a.db", "people", 1), 1},
		"files, not in seen": {gone("", Files, 1), 1},
		"the whole table":    {TableChange{Database: "v/a.db", Table: "saves", Before: 9, Removed: 9, Gone: true}, 1},
	} {
		if got := Beyond([]TableChange{c.now}, seen); len(got) != c.left {
			t.Errorf("%s: %+v", name, got)
		}
	}
	if got := Beyond([]TableChange{col("v/a.db", "notes", 1, "state", "body")}, seen); len(got[0].Columns) != 1 || got[0].Columns["body"] != 1 {
		t.Errorf("an accepted column is named again: %+v", got)
	}
}

func TestAgainst(t *testing.T) {
	seen := []TableChange{{Database: "a", Table: "notes", Before: 85, Columns: map[string]int64{"state": 1, "body": 5}, Removed: 2}}
	now := []TableChange{{Database: "a", Table: "Notes", Before: 404, After: 400, Columns: map[string]int64{"state": 41, "body": 5}, Removed: 4}}
	all, more := Against(now, seen)
	if want := "change body in 5 of 404 existing rows of Notes (5 of 85 in the trial), and change state in 41 of 404 existing rows of Notes (1 of 85 in the trial), and remove 4 of 404 existing rows of Notes (2 of 85 in the trial)"; all != want {
		t.Errorf("all: %s", all)
	}
	if want := "change state in 41 of 404 existing rows of Notes (1 of 85 in the trial), and remove 4 of 404 existing rows of Notes (2 of 85 in the trial)"; more != want {
		t.Errorf("more: %s", more)
	}
	now[0] = TableChange{Database: "a", Table: "notes", Before: 404, Removed: 404}
	if _, more = Against(now, seen); more != "empty the table notes, which holds 404 rows (2 of 85 in the trial)" {
		t.Errorf("emptied: %s", more)
	}
}
