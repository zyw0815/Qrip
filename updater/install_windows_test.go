package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// The existing hosted-runner smoke test owns this disposable NSIS installation.
// Never discover an installation on a developer's Windows machine.
func TestWindowsInstalledUpdate(t *testing.T) {
	root, setup := os.Getenv("QRIP_TEST_INSTALL_ROOT"), os.Getenv("QRIP_TEST_INSTALLER")
	if root == "" || setup == "" || os.Getenv("GITHUB_ACTIONS") != "true" || os.Getenv("QRIP_TEST_RUNNER") != "github-hosted" {
		t.Skip("requires the isolated Windows packaging runner")
	}
	rel, err := filepath.Rel(os.Getenv("RUNNER_TEMP"), root)
	if err != nil || !filepath.IsLocal(rel) || !strings.HasPrefix(rel, "qrip-setup-") {
		t.Fatal("not a temporary installation")
	}
	original, err := originalRegistration(root)
	if err != nil {
		t.Fatal(err)
	}
	version := original[uninstallKey]["DisplayVersion"].(string)
	r := request{Executable: filepath.Join(root, "Qrip.exe"), Current: version, Version: version, File: setup}
	tx, err := stage(r)
	if err != nil {
		t.Fatal(err)
	}
	if err = tx.apply(); err != nil {
		t.Fatal(err)
	}
	if err = tx.rollback(); err != nil {
		t.Fatal(err)
	}
	tx.discard()
	if _, err = originalRegistration(root); err != nil {
		t.Fatal(err)
	}
	if !regular(r.Executable) || !regular(filepath.Join(root, "resources", "public-updater", "qrip-update.exe")) {
		t.Fatal("missing restored executable")
	}
}
