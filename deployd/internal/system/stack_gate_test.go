//go:build linux

package system

import (
	"os"
	"path/filepath"
	"testing"
)

// Gates.Stack reads the shared gate's answer: 0 passes, 1 is a refusal with
// "TITLE<TAB>WHY" first, anything else (or no gate at all) could not run.
func TestGatesStackReadsTheGate(t *testing.T) {
	dir := t.TempDir()
	gate := filepath.Join(dir, "gate")
	g := &Gates{R: &Runner{}, StackGateBin: gate}
	write := func(body string) {
		if err := os.WriteFile(gate, []byte("#!/bin/sh\n"+body+"\n"), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := g.Stack(dir); err == nil {
		t.Fatal("a missing gate did not fail closed")
	}
	write("exit 0")
	if ref, err := g.Stack(dir); ref != nil || err != nil {
		t.Fatalf("a passing gate: %v %v", ref, err)
	}
	write(`printf 'outbound access\tthe stack breaks the separation\nnotes: on board_proxy\n'; exit 1`)
	ref, err := g.Stack(dir)
	if err != nil || ref == nil || ref.Title != "outbound access" || ref.Why != "the stack breaks the separation" || ref.Detail != "notes: on board_proxy" {
		t.Fatalf("a refusal: %+v %v", ref, err)
	}
	write(`echo 'no tab here'; exit 1`)
	if _, err := g.Stack(dir); err == nil {
		t.Fatal("a refusal without a reason was not treated as a failure to run")
	}
	write("exit 2")
	if _, err := g.Stack(dir); err == nil {
		t.Fatal("exit 2 was not treated as a failure to run")
	}
}
