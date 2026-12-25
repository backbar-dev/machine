package snapshot

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"syscall"
)

// helperUID runs the helper. It owns nothing but the scratch folder, which no
// other account can reach, and it sees no other process.
const helperUID = 65534

const helperName = "backbar-data-helper"

// confined prepares a command that sees the system's programs, read-only, and
// scratch, and nothing else: no other file, process or network. The program
// reads files that an app wrote, and SQLite can be made to delete whatever
// file a database's journal names.
//
// It starts this same binary under another name, which enter turns into that
// view before it becomes the program.
func confined(ctx context.Context, root, scratch string, argv ...string) *exec.Cmd {
	if os.Geteuid() != 0 { // only the tests, which have no privilege to lose
		cmd := exec.CommandContext(ctx, argv[0], argv[1:]...)
		cmd.Dir = scratch
		return cmd
	}
	cmd := exec.CommandContext(ctx, "/proc/self/exe")
	cmd.Args = append([]string{helperName, root, scratch}, argv...)
	cmd.Dir = "/"
	cmd.SysProcAttr = &syscall.SysProcAttr{Cloneflags: syscall.CLONE_NEWNS | syscall.CLONE_NEWPID | syscall.CLONE_NEWNET | syscall.CLONE_NEWIPC | syscall.CLONE_NEWUTS}
	return cmd
}

func init() {
	if len(os.Args) > 3 && os.Args[0] == helperName {
		runtime.LockOSThread() // no_new_privs belongs to the thread that execs
		fmt.Fprintln(os.Stderr, "confine:", enter(os.Args[1], os.Args[2], os.Args[3:]))
		os.Exit(1)
	}
}

// enter does not return unless something failed.
func enter(root, scratch string, argv []string) error {
	const locked = syscall.MS_NOSUID | syscall.MS_NODEV
	if err := syscall.Mount("", "/", "", syscall.MS_REC|syscall.MS_PRIVATE, ""); err != nil {
		return fmt.Errorf("mounts: %w", err)
	}
	if err := syscall.Mount("tmpfs", root, "tmpfs", locked, "size=1m,mode=755"); err != nil {
		return fmt.Errorf("root: %w", err)
	}
	bind := func(from, name string, flags uintptr) error {
		to := filepath.Join(root, name)
		if err := os.Mkdir(to, 0o755); err != nil {
			return err
		}
		if err := syscall.Mount(from, to, "", syscall.MS_BIND, ""); err != nil {
			return fmt.Errorf("bind %s: %w", name, err)
		}
		if err := syscall.Mount("", to, "", syscall.MS_BIND|syscall.MS_REMOUNT|locked|flags, ""); err != nil {
			return fmt.Errorf("remount %s: %w", name, err)
		}
		return nil
	}
	for _, d := range []string{"/usr", "/lib", "/lib64"} {
		fi, err := os.Lstat(d)
		if errors.Is(err, fs.ErrNotExist) {
			continue
		}
		if err != nil {
			return err
		}
		if fi.Mode()&fs.ModeSymlink != 0 { // Ubuntu's /lib is a link into /usr
			l, err := os.Readlink(d)
			if err != nil {
				return err
			}
			if err := os.Symlink(l, filepath.Join(root, d)); err != nil {
				return err
			}
			continue
		}
		if err := bind(d, d, syscall.MS_RDONLY); err != nil {
			return err
		}
	}
	if err := bind(scratch, "scratch", syscall.MS_NOEXEC); err != nil {
		return err
	}
	if err := syscall.Mount("", root, "", syscall.MS_REMOUNT|syscall.MS_RDONLY|locked, ""); err != nil {
		return fmt.Errorf("read-only root: %w", err)
	}
	if err := syscall.Chroot(root); err != nil {
		return fmt.Errorf("chroot: %w", err)
	}
	if err := os.Chdir("/scratch"); err != nil {
		return err
	}
	if err := syscall.Setgroups(nil); err != nil {
		return fmt.Errorf("groups: %w", err)
	}
	if err := syscall.Setresgid(helperUID, helperUID, helperUID); err != nil {
		return fmt.Errorf("group: %w", err)
	}
	// This takes every capability away as well.
	if err := syscall.Setresuid(helperUID, helperUID, helperUID); err != nil {
		return fmt.Errorf("user: %w", err)
	}
	const setNoNewPrivs = 38 // PR_SET_NO_NEW_PRIVS
	if _, _, e := syscall.RawSyscall6(syscall.SYS_PRCTL, setNoNewPrivs, 1, 0, 0, 0, 0); e != 0 {
		return fmt.Errorf("no_new_privs: %w", e)
	}
	return syscall.Exec(argv[0], argv, os.Environ())
}
