//go:build linux

package main

import (
	"slices"
	"strings"
	"testing"
)

func TestWithoutNamesACommitAndServices(t *testing.T) {
	c := strings.Repeat("a", 40)
	if commit, services := without(c + ":files,my-notes_2"); commit != c || !slices.Equal(services, []string{"files", "my-notes_2"}) {
		t.Fatalf("%q %q", commit, services)
	}
	for _, bad := range []string{"", c, c + ":", c + ":,", c + ":files,", c + ":files other", c + ":-x", c + ":*", c + ":files\n", c[1:] + ":files", ":files"} {
		if commit, services := without(bad); commit != "" || services != nil {
			t.Errorf("%q was read as %q %q", bad, commit, services)
		}
	}
}
