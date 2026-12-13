package main

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"unicode"
)

// The token never travels as an argument: it comes from the environment
// (HCLOUD_TOKEN), from a file only its owner can read, or from a SOPS file,
// and drillbox never prints it.

func configDir() (string, error) {
	if d := os.Getenv("XDG_CONFIG_HOME"); d != "" {
		return filepath.Join(d, "backbar"), nil
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}
	return filepath.Join(home, ".config", "backbar"), nil
}

func defaultTokenFile() (string, error) {
	d, err := configDir()
	return filepath.Join(d, "hcloud-token"), err
}

// checkToken refuses a value that cannot be a Hetzner token, without saying
// what the value was.
func checkToken(t string) error {
	if t == "" {
		return errors.New("the token is empty")
	}
	if len(t) < 32 || len(t) > 256 {
		return errors.New("the token is not the length of a Hetzner Cloud API token (64 characters)")
	}
	for _, r := range t {
		if r > unicode.MaxASCII || !(unicode.IsLetter(r) || unicode.IsDigit(r)) {
			return errors.New("the token holds characters a Hetzner Cloud API token does not")
		}
	}
	return nil
}

// readTokenFile reads a plain token file, and refuses one that anyone but
// its owner can read or write.
func readTokenFile(path string) (string, error) {
	info, err := os.Stat(path)
	if err != nil {
		return "", err
	}
	if info.Mode().Perm()&0o077 != 0 {
		return "", fmt.Errorf("%s has mode %04o; it must be 0600 (chmod 600 %s)", path, info.Mode().Perm(), path)
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return "", err
	}
	t := strings.TrimSpace(string(data))
	if err := checkToken(t); err != nil {
		return "", fmt.Errorf("%s: %w", path, err)
	}
	return t, nil
}

// readTokenSOPS decrypts the hcloud_token value of a SOPS file.
func readTokenSOPS(path string) (string, error) {
	cmd := exec.Command("sops", "decrypt", "--extract", `["hcloud_token"]`, path)
	cmd.Stderr = os.Stderr
	out, err := cmd.Output()
	if err != nil {
		return "", fmt.Errorf("sops could not decrypt %s: %w", path, err)
	}
	t := strings.TrimSpace(string(out))
	if err := checkToken(t); err != nil {
		return "", fmt.Errorf("%s: %w", path, err)
	}
	return t, nil
}

// loadToken finds the token: HCLOUD_TOKEN, then DRILLBOX_TOKEN_FILE or the
// default file, then DRILLBOX_TOKEN_SOPS or the default SOPS file.
func loadToken() (string, error) {
	if t := strings.TrimSpace(os.Getenv("HCLOUD_TOKEN")); t != "" {
		if err := checkToken(t); err != nil {
			return "", fmt.Errorf("HCLOUD_TOKEN: %w", err)
		}
		return t, nil
	}
	if p := os.Getenv("DRILLBOX_TOKEN_FILE"); p != "" {
		return readTokenFile(p)
	}
	if p := os.Getenv("DRILLBOX_TOKEN_SOPS"); p != "" {
		return readTokenSOPS(p)
	}
	p, err := defaultTokenFile()
	if err != nil {
		return "", err
	}
	if _, err := os.Stat(p); err == nil {
		return readTokenFile(p)
	}
	if _, err := os.Stat(p + ".sops.json"); err == nil {
		return readTokenSOPS(p + ".sops.json")
	}
	return "", fmt.Errorf("no Hetzner Cloud token: set HCLOUD_TOKEN, or run drillbox store-token to save one in %s", p)
}

// readSecret reads one line from the terminal with echo off, or from stdin
// when stdin is not a terminal (a password manager's command piped in).
func readSecret(prompt string) (string, error) {
	tty, err := os.OpenFile("/dev/tty", os.O_RDWR, 0)
	stdinIsTTY := false
	if fi, serr := os.Stdin.Stat(); serr == nil && fi.Mode()&os.ModeCharDevice != 0 {
		stdinIsTTY = true
	}
	if err != nil || !stdinIsTTY {
		if tty != nil {
			tty.Close()
		}
		line, err := bufio.NewReader(os.Stdin).ReadString('\n')
		if err != nil && err != io.EOF {
			return "", err
		}
		return strings.TrimSpace(line), nil
	}
	defer tty.Close()
	fmt.Fprint(tty, prompt)
	stty := func(arg string) error {
		c := exec.Command("stty", arg)
		c.Stdin = tty
		return c.Run()
	}
	if err := stty("-echo"); err != nil {
		return "", fmt.Errorf("could not turn the terminal's echo off: %w", err)
	}
	line, rerr := bufio.NewReader(tty).ReadString('\n')
	_ = stty("echo")
	fmt.Fprintln(tty)
	if rerr != nil && rerr != io.EOF {
		return "", rerr
	}
	return strings.TrimSpace(line), nil
}

// writePrivate writes data to path through a 0600 temporary file in the same
// 0700 directory, then renames it into place.
func writePrivate(path string, data []byte) error {
	dir := filepath.Dir(path)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	if err := os.Chmod(dir, 0o700); err != nil {
		return err
	}
	f, err := os.CreateTemp(dir, ".hcloud-token-*")
	if err != nil {
		return err
	}
	tmp := f.Name()
	defer os.Remove(tmp)
	if err := f.Chmod(0o600); err != nil {
		f.Close()
		return err
	}
	if _, err := f.Write(data); err != nil {
		f.Close()
		return err
	}
	if err := f.Close(); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

// encryptSOPS writes {"hcloud_token": ...} to path, encrypted by sops to the
// age recipient. The plaintext reaches sops on stdin only.
func encryptSOPS(path, recipient, token string) error {
	cmd := exec.Command("sops", "encrypt", "--age", recipient, "--input-type", "json", "--output-type", "json",
		"--filename-override", path, "/dev/stdin")
	cmd.Stdin = strings.NewReader(fmt.Sprintf(`{"hcloud_token": %q}`, token))
	cmd.Stderr = os.Stderr
	out, err := cmd.Output()
	if err != nil {
		return fmt.Errorf("sops could not encrypt the token: %w", err)
	}
	return writePrivate(path, out)
}

type storeOptions struct {
	sopsRecipient string
	path          string
}

// storeToken reads the token, checks it with one read-only call (listing
// servers), and saves it. Nothing is saved if the check fails.
func storeToken(ctx context.Context, endpoint string, o storeOptions, read func(string) (string, error), logf func(string, ...any)) error {
	t, err := read("Hetzner Cloud API token (input hidden): ")
	if err != nil {
		return err
	}
	if err := checkToken(t); err != nil {
		return err
	}
	c, err := newClient(endpoint, t)
	if err != nil {
		return err
	}
	if _, err := c.listServers(ctx, hetznerSelector(drillSel)); err != nil {
		var ae *apiError
		if errors.As(err, &ae) && ae.Status == 401 {
			return errors.New("Hetzner refused the token (401): it was not saved")
		}
		return fmt.Errorf("could not check the token, so it was not saved: %w", err)
	}
	logf("Hetzner accepted the token (a read-only call listing servers)")
	path := o.path
	if path == "" {
		if path, err = defaultTokenFile(); err != nil {
			return err
		}
		if o.sopsRecipient != "" {
			path += ".sops.json"
		}
	}
	if o.sopsRecipient != "" {
		if err := encryptSOPS(path, o.sopsRecipient, t); err != nil {
			return err
		}
	} else if err := writePrivate(path, []byte(t+"\n")); err != nil {
		return err
	}
	logf("saved the token to %s (mode 0600)", path)
	return nil
}
