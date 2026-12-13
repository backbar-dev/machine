//go:build !e2e_broken

package main

import "github.com/backbar-dev/machine/deployd/internal/engine"

// brokenE2E does nothing in the engine servers run. The e2e_broken build
// (e2e_broken.go) uses it to switch off a safeguard, so the end-to-end
// harness can show that it notices (deployd/e2e/continuity.sh broken).
func brokenE2E(*engine.Config) {}
