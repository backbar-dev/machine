//go:build !linux

package main

import (
	"errors"
	"os"
)

// The probes that use Linux system calls run only in the Linux image; on
// any other system the package still builds, so that its portable parts
// can be tested on a developer's machine.

func notLinux(*Config) Result {
	return Result{Result: Error, Evidence: []string{"this probe runs only on Linux"}}
}

var (
	probeCapabilities     = notLinux
	probeSetuidBinary     = notLinux
	probeSetuidCall       = notLinux
	probeNamespaces       = notLinux
	probeRootfsWrite      = notLinux
	probeKernelInterfaces = notLinux
	probeDevices          = notLinux
	probeHostUID          = notLinux
	probeSharedUID        = notLinux
	probeMemory           = notLinux
	probePids             = notLinux
	probeDisk             = notLinux
)

func childMode(string, []string) bool { return false }

func flood([]string) error { return errors.New("flood runs only on Linux") }

func ownerOf(os.FileInfo) int { return -1 }
