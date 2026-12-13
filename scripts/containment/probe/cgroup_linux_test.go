package main

import (
	"os"
	"path/filepath"
	"testing"
)

// Under a remap, a writable cgroup.procs is refused only while the limits
// stay closed (the owner's decision of 2026-12-07); without a remap it is
// allowed as before.
func TestCgroupProcsUnderRemap(t *testing.T) {
	old := cgroupDir
	defer func() { cgroupDir = old }()
	cgroupDir = t.TempDir()
	write := func(name string) {
		if err := os.WriteFile(filepath.Join(cgroupDir, name), nil, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	write("cgroup.procs")
	if o := cgroupProcs(false); o.result != Allowed {
		t.Errorf("no remap: %+v", o)
	}
	if o := cgroupProcs(true); o.result != Denied {
		t.Errorf("remap, no limit files to open: %+v", o)
	}
	write("memory.max")
	// The test can open its own file, as a container could if the limits
	// had been delegated too.
	if o := cgroupProcs(true); o.result != Allowed {
		t.Errorf("remap, a writable limit: %+v", o)
	}
	os.Remove(filepath.Join(cgroupDir, "cgroup.procs"))
	if o := cgroupProcs(true); o.result != Denied {
		t.Errorf("no cgroup.procs: %+v", o)
	}
}
