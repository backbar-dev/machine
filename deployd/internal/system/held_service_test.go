//go:build linux

package system

import (
	"strings"
	"testing"
)

func TestLocalRelayHold(t *testing.T) {
	copy := strings.Repeat("a", 63)
	relay := "egress-" + copy
	if !heldService(copy, copy) || !heldService(copy, relay) || !heldService(copy, copy+"--"+strings.Repeat("w", 32)) {
		t.Fatal("a held web service must be able to keep its own relay")
	}
	for _, s := range []string{copy + "--" + strings.Repeat("w", 33), copy + "--_oops", "-option", "egress-" + copy + "b", "another-" + copy, "egress-" + copy + " xyz"} {
		if heldService(copy, s) {
			t.Errorf("accepted %q", s)
		}
	}
}
