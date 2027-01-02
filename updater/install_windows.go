package main

import (
	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/registry"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
)

// Same per-user application identity as the existing NSIS installer (#160).
const guid = "7583714d-3743-5a73-85ea-9182a1f02991"
const applicationKey = "Software\\" + guid
const uninstallKey = "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\" + guid

func assetName(v string) string { return "Qrip.Setup." + v + ".exe" }
func installedHelper(exe string) string {
	return filepath.Join(filepath.Dir(exe), "resources", "public-updater", "qrip-update.exe")
}
func exited(pid int) bool {
	h, e := windows.OpenProcess(windows.SYNCHRONIZE, false, uint32(pid))
	if e != nil {
		return e == windows.ERROR_INVALID_PARAMETER
	}
	defer windows.CloseHandle(h)
	result, e := windows.WaitForSingleObject(h, 0)
	return e == nil && result == windows.WAIT_OBJECT_0
}
func launch(exe, id string) *exec.Cmd {
	cmd := exec.Command(exe)
	if id != "" {
		cmd.Env = append(os.Environ(), "QRIP_UPDATE_READY="+id)
	}
	return cmd
}

type registration map[string]map[string]any

func originalRegistration(root string) (registration, error) {
	values := registration{}
	for _, name := range []string{applicationKey, uninstallKey} {
		key, e := registry.OpenKey(registry.CURRENT_USER, name, registry.READ|registry.WOW64_64KEY)
		if e != nil {
			return nil, e
		}
		defer key.Close()
		names, e := key.ReadValueNames(-1)
		if e != nil {
			return nil, e
		}
		values[name] = map[string]any{}
		for _, n := range names {
			if v, t, e := key.GetStringValue(n); e == nil && t == registry.SZ {
				values[name][n] = v
			} else if v, t, e := key.GetIntegerValue(n); e == nil && t == registry.DWORD {
				values[name][n] = uint32(v)
			} else {
				return nil, invalid
			}
		}
	}
	uninstall, _ := values[uninstallKey]["UninstallString"].(string)
	if values[applicationKey]["InstallLocation"] != root || values[applicationKey]["QripSelectiveUninstall"] != uint32(1) ||
		!strings.HasPrefix(uninstall, "\""+filepath.Join(root, "Uninstall Qrip.exe")+"\"") {
		return nil, invalid
	}
	return values, nil
}
func (values registration) restore() error {
	for name, entries := range values {
		key, _, e := registry.CreateKey(registry.CURRENT_USER, name, registry.SET_VALUE|registry.WOW64_64KEY)
		if e != nil {
			return e
		}
		defer key.Close()
		for field, value := range entries {
			switch v := value.(type) {
			case string:
				e = key.SetStringValue(field, v)
			case uint32:
				e = key.SetDWordValue(field, v)
			}
			if e != nil {
				return e
			}
		}
	}
	return nil
}

func stage(r request) (transaction, error) {
	root := filepath.Dir(r.Executable)
	if filepath.Base(r.Executable) != "Qrip.exe" || !regular(filepath.Join(root, "resources", "app.asar")) ||
		!regular(filepath.Join(root, "Uninstall Qrip.exe")) || strings.HasPrefix(root, "\\\\") {
		return transaction{}, invalid
	}
	keys, e := originalRegistration(root)
	if e != nil {
		return transaction{}, e
	}
	if keys[uninstallKey]["DisplayVersion"] != r.Current {
		return transaction{}, invalid
	}
	// Reject reparse points rather than following a junction into user data.
	if e = filepath.WalkDir(root, func(name string, entry os.DirEntry, err error) error {
		if err != nil {
			return err
		}
		p, err := windows.UTF16PtrFromString(name)
		if err != nil {
			return err
		}
		attr, err := windows.GetFileAttributes(p)
		if err != nil || attr&windows.FILE_ATTRIBUTE_REPARSE_POINT != 0 {
			return invalid
		}
		return nil
	}); e != nil {
		return transaction{}, e
	}
	dir, e := os.MkdirTemp(filepath.Dir(root), ".qrip-update-")
	if e != nil {
		return transaction{}, e
	}
	cleanup := func() { _ = os.RemoveAll(dir) }
	backup := filepath.Join(dir, "previous")
	if e = os.CopyFS(backup, os.DirFS(root)); e != nil {
		cleanup()
		return transaction{}, e
	}
	started := false
	return transaction{
		apply: func() error {
			if _, err := originalRegistration(root); err != nil {
				return err
			}
			cmd := exec.Command(r.File, "/S", "--updated")
			cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true}
			if err := cmd.Start(); err != nil {
				return err
			}
			started = true
			if err := cmd.Wait(); err != nil {
				return err
			}
			now, err := originalRegistration(root)
			if err != nil || now[uninstallKey]["DisplayVersion"] != r.Version || !regular(r.Executable) {
				return invalid
			}
			return nil
		},
		rollback: func() error {
			if !started {
				return nil
			}
			// Do not recursively delete the installation on a failed update. Retain
			// any files created by the failed installer alongside the restored app.
			if _, err := os.Lstat(root); !os.IsNotExist(err) {
				if err := os.Rename(root, dir+"-failed"); err != nil {
					return err
				}
			}
			if err := os.Rename(backup, root); err != nil {
				return err
			}
			return keys.restore()
		},
		discard: cleanup,
	}, nil
}
