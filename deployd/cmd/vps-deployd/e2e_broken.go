//go:build e2e_broken

package main

import (
	"time"

	"github.com/backbar-dev/machine/deployd/internal/engine"
)

// brokenE2E makes this a deliberately broken engine for the end-to-end
// harness's negative control (deployd/e2e/continuity.sh broken): every
// blue/green drain is a nanosecond, so the old container is recreated, and
// the candidate removed, while requests are still in flight on them. The
// harness must report those requests. Never built into a release: build.sh
// passes no tags, and the release's checksum is of that build.
func brokenE2E(c *engine.Config) {
	c.DrainOverride = time.Nanosecond
}
