package main

import (
	"os"
	"syscall"
)

// ownerOf returns the uid that owns a file, or -1.
func ownerOf(fi os.FileInfo) int {
	if st, ok := fi.Sys().(*syscall.Stat_t); ok {
		return int(st.Uid)
	}
	return -1
}
