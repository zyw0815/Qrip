package main

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

func command(t *testing.T, program string, args ...string) {
	t.Helper()
	if out, err := exec.Command(program, args...).CombinedOutput(); err != nil {
		t.Fatalf("%s: %v %s", program, err, out)
	}
}

func fixtureBundle(t *testing.T, dir, version string) string {
	t.Helper()
	root := filepath.Join(dir, "Qrip.app")
	if err := os.MkdirAll(filepath.Join(root, "Contents/MacOS"), 0700); err != nil {
		t.Fatal(err)
	}
	info := fmt.Sprintf(`<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
<key>CFBundleExecutable</key><string>Qrip</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleIdentifier</key><string>com.qrip.app</string>
<key>CFBundleShortVersionString</key><string>%s</string>
<key>CFBundleVersion</key><string>%s</string>
</dict></plist>`, version, version)
	if err := os.WriteFile(filepath.Join(root, "Contents/Info.plist"), []byte(info), 0600); err != nil {
		t.Fatal(err)
	}
	command(t, "/bin/cp", "/usr/bin/true", filepath.Join(root, "Contents/MacOS/Qrip"))
	command(t, "/usr/bin/codesign", "--force", "--sign", "-", root)
	return root
}

func TestMacImageInstallAndRestore(t *testing.T) {
	dir := t.TempDir()
	root := fixtureBundle(t, filepath.Join(dir, "中文 Applications"), "1.0.0")
	source := filepath.Join(dir, "payload")
	fixtureBundle(t, source, "1.1.0")
	image := filepath.Join(dir, assetName("1.1.0"))
	command(t, "/usr/bin/hdiutil", "create", "-srcfolder", source, "-volname", "Qrip Update Fixture", "-format", "UDZO", image)
	r := request{File: image, Executable: filepath.Join(root, "Contents/MacOS/Qrip"), Current: "1.0.0", Version: "1.1.0"}
	tx, err := stage(r)
	if err != nil {
		t.Fatal(err)
	}
	if err = checkBundle(root, "1.0.0"); err != nil {
		t.Fatal("staging modified current app", err)
	}
	if err = tx.apply(); err != nil {
		t.Fatal(err)
	}
	if err = checkBundle(root, "1.1.0"); err != nil {
		t.Fatal(err)
	}
	if err = tx.rollback(); err != nil {
		t.Fatal(err)
	}
	tx.discard()
	if err = checkBundle(root, "1.0.0"); err != nil {
		t.Fatal("could not restore", err)
	}
	r.Version = "9.9.9"
	if _, err = stage(r); err == nil {
		t.Fatal("accepted wrong bundle version")
	}
	if err = checkBundle(root, "1.0.0"); err != nil {
		t.Fatal("original lost", err)
	}
}
