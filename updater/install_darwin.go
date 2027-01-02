package main

import (
	"context"
	"golang.org/x/sys/unix"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
)

func assetName(v string) string { return "Qrip-" + v + "-arm64.dmg" }
func bundle(exe string) string  { return filepath.Dir(filepath.Dir(filepath.Dir(exe))) }
func installedHelper(exe string) string {
	return filepath.Join(bundle(exe), "Contents/Resources/public-updater/qrip-update")
}
func exited(pid int) bool { return unix.Kill(pid, 0) == unix.ESRCH }
func launch(exe, id string) *exec.Cmd {
	args := []string{"-n", "-W", bundle(exe)}
	if id != "" {
		args = append(args, "--args", "--qrip-update-ready="+id)
	}
	return exec.Command("/usr/bin/open", args...)
}

func checkBundle(root, version string) error {
	if !regular(filepath.Join(root, "Contents/MacOS/Qrip")) {
		return invalid
	}
	plist := filepath.Join(root, "Contents/Info.plist")
	for key, want := range map[string]string{"CFBundleIdentifier": "com.qrip.app", "CFBundleShortVersionString": version, "CFBundleExecutable": "Qrip"} {
		data, e := exec.Command("/usr/bin/plutil", "-extract", key, "raw", "-o", "-", plist).Output()
		if e != nil || strings.TrimSpace(string(data)) != want {
			return invalid
		}
	}
	return exec.Command("/usr/bin/codesign", "--verify", "--deep", "--strict", root).Run()
}

func stage(r request) (transaction, error) {
	root := bundle(r.Executable)
	if filepath.Base(root) != "Qrip.app" || strings.HasPrefix(root, "/Volumes/") ||
		strings.Contains(root, "/AppTranslocation/") || r.Executable != filepath.Join(root, "Contents/MacOS/Qrip") ||
		checkBundle(root, r.Current) != nil {
		return transaction{}, invalid
	}
	dir, e := os.MkdirTemp(filepath.Dir(root), ".qrip-update-")
	if e != nil {
		return transaction{}, e
	}
	prepared := false
	cleanup := func() { _ = os.RemoveAll(dir) }
	defer func() {
		if !prepared {
			cleanup()
		}
	}()
	mount, e := os.MkdirTemp(filepath.Dir(r.File), "mount-")
	if e != nil {
		return transaction{}, e
	}
	defer os.Remove(mount)
	ctx, stop := context.WithTimeout(context.Background(), 135*time.Second)
	defer stop()
	if e = exec.CommandContext(ctx, "/usr/bin/hdiutil", "attach", "-readonly", "-nobrowse", "-noautoopen", "-mountpoint", mount, r.File).Run(); e != nil {
		return transaction{}, e
	}
	defer exec.Command("/usr/bin/hdiutil", "detach", mount).Run()
	src := filepath.Join(mount, "Qrip.app")
	dst := filepath.Join(dir, "Qrip.app")
	info, e := os.Lstat(src)
	if e != nil || !info.IsDir() {
		return transaction{}, invalid
	}
	if e = exec.CommandContext(ctx, "/usr/bin/ditto", src, dst).Run(); e != nil {
		return transaction{}, e
	}
	if e = checkBundle(dst, r.Version); e != nil {
		return transaction{}, e
	}
	prepared = true
	swapped := false
	return transaction{
		apply: func() error {
			if checkBundle(root, r.Current) != nil || checkBundle(dst, r.Version) != nil {
				return invalid
			}
			err := unix.RenamexNp(root, dst, unix.RENAME_SWAP)
			swapped = err == nil
			return err
		},
		rollback: func() error {
			if !swapped {
				return nil
			}
			return unix.RenamexNp(root, dst, unix.RENAME_SWAP)
		},
		discard: cleanup,
	}, nil
}
