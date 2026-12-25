//go:build !linux

package snapshot

import (
	"context"
	"os/exec"
)

const helperUID = 65534

// confined only runs the program: this engine serves no other system, and its
// tests run without privileges there.
func confined(ctx context.Context, _, scratch string, argv ...string) *exec.Cmd {
	cmd := exec.CommandContext(ctx, argv[0], argv[1:]...)
	cmd.Dir = scratch
	return cmd
}
