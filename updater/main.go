// Qrip's unprivileged, one-shot installer. Only the installed desktop may
// prepare an update; losing its pipe before explicit consent is a cancellation.
package main

import (
	"bufio"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
)

var publicKey string // supplied from config/update-public.pem at build time
var invalid = errors.New("invalid update")
var digits = regexp.MustCompile("^(0|[1-9][0-9]{0,4})[.](0|[1-9][0-9]{0,4})[.](0|[1-9][0-9]{0,4})$")
var nonce = regexp.MustCompile("^[a-f0-9]{32}$")

type request struct {
	Executable, Current, Version, File, Envelope, Cache, Nonce string
	Parent, Backend                                            int
}
type asset struct {
	Bytes  int64
	SHA256 string
}
type transaction struct {
	apply    func() error
	rollback func() error
	discard  func()
}

func newer(a, b string) bool {
	if !digits.MatchString(a) || !digits.MatchString(b) {
		return false
	}
	before := strings.Split(b, ".")
	for i, part := range strings.Split(a, ".") {
		if part != before[i] {
			x, _ := strconv.Atoi(part)
			y, _ := strconv.Atoi(before[i])
			return x > y
		}
	}
	return false
}

func regular(file string) bool {
	i, e := os.Lstat(file)
	return e == nil && i.Mode().IsRegular()
}
func hashFile(file string) (string, error) {
	if !regular(file) {
		return "", invalid
	}
	f, e := os.Open(file)
	if e != nil {
		return "", e
	}
	defer f.Close()
	h := sha256.New()
	if _, e = io.Copy(h, f); e != nil {
		return "", e
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}
func verify(r request, key string) error {
	var env struct{ Payload, Signature []byte }
	var manifest struct {
		Schema           int
		Product, Version string
		Files            map[string]asset
	}
	k, e := base64.StdEncoding.DecodeString(key)
	if e != nil || len(k) != ed25519.PublicKeySize || !newer(r.Version, r.Current) ||
		json.Unmarshal([]byte(r.Envelope), &env) != nil || !ed25519.Verify(k, env.Payload, env.Signature) ||
		json.Unmarshal(env.Payload, &manifest) != nil || manifest.Schema != 1 ||
		manifest.Product != "com.qrip.app" || manifest.Version != r.Version {
		return invalid
	}
	name := assetName(r.Version)
	a, ok := manifest.Files[name]
	if !ok || filepath.Base(r.File) != name || a.Bytes < 1 || a.Bytes > 1<<30 {
		return invalid
	}
	info, e := os.Lstat(r.File)
	if e != nil || !info.Mode().IsRegular() || info.Size() != a.Bytes {
		return invalid
	}
	sum, e := hashFile(r.File)
	if e != nil || sum != a.SHA256 {
		return invalid
	}
	return nil
}

func validPaths(r request) bool {
	self, e := os.Executable()
	if e != nil || !nonce.MatchString(r.Nonce) || r.Parent <= 1 || r.Backend <= 1 {
		return false
	}
	job := filepath.Dir(self)
	if !strings.HasPrefix(filepath.Base(job), "job-") || filepath.Base(r.Cache) != "public-updates" ||
		filepath.Dir(job) != r.Cache || filepath.Dir(r.File) != job || !regular(r.Executable) {
		return false
	}
	for _, p := range []string{r.Executable, job} {
		if !filepath.IsAbs(p) || filepath.Clean(p) != p {
			return false
		}
		actual, e := filepath.EvalSymlinks(p)
		if e != nil || actual != p {
			return false
		}
	}
	a, e := hashFile(self)
	if e != nil {
		return false
	}
	b, e := hashFile(installedHelper(r.Executable))
	return e == nil && a == b
}

func waitExit(pids ...int) bool {
	deadline := time.Now().Add(45 * time.Second)
	for time.Now().Before(deadline) {
		gone := true
		for _, pid := range pids {
			if !exited(pid) {
				gone = false
			}
		}
		if gone {
			return true
		}
		time.Sleep(200 * time.Millisecond)
	}
	return false
}

func boot(r request) (ready, stopped bool) {
	ack := filepath.Join(r.Cache, "ready-"+r.Nonce)
	if _, e := os.Lstat(ack); !os.IsNotExist(e) {
		return false, true
	}
	cmd := launch(r.Executable, r.Nonce)
	if e := cmd.Start(); e != nil {
		return false, true
	}
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	timeout := time.NewTimer(200 * time.Second)
	defer timeout.Stop()
	tick := time.NewTicker(250 * time.Millisecond)
	defer tick.Stop()
	for {
		select {
		case <-done:
			return false, true
		case <-timeout.C:
			return false, false // never replace a bundle still in use
		case <-tick.C:
			if regular(ack) {
				data, e := os.ReadFile(ack)
				if e == nil && string(data) == r.Version {
					os.Remove(ack)
					return true, false
				}
			}
		}
	}
}

// A backup must outlive every failed rollback. Only discard it after both
// the new UI and its own backend have confirmed startup, or a clean restore.
func activate(tx transaction, start func() (bool, bool), fallback func()) bool {
	if tx.apply() == nil {
		ready, stopped := start()
		if ready {
			tx.discard()
			return true
		}
		if !stopped {
			return false
		}
	}
	if tx.rollback() == nil {
		tx.discard()
		fallback()
	}
	return false
}

func run(input io.Reader, output io.Writer) error {
	reader := bufio.NewReader(io.LimitReader(input, 128*1024))
	line, e := reader.ReadBytes('\n')
	if e != nil {
		return e
	}
	var r request
	if json.Unmarshal(line, &r) != nil || !validPaths(r) || verify(r, publicKey) != nil {
		return invalid
	}
	tx, e := stage(r)
	if e != nil {
		return e
	}
	if _, e = fmt.Fprintln(output, "ready"); e != nil {
		tx.discard()
		return e
	}
	reply := make(chan bool, 1)
	go func() { s, e := reader.ReadString('\n'); reply <- e == nil && s == "commit\n" }()
	select {
	case ok := <-reply:
		if !ok {
			tx.discard()
			return nil
		}
	case <-time.After(30 * time.Second):
		tx.discard()
		return invalid
	}
	if _, e = fmt.Fprintln(output, "committed"); e != nil {
		tx.discard()
		return e
	}
	defer os.Remove(r.File)
	if !waitExit(r.Parent, r.Backend) {
		tx.discard()
		return invalid
	}
	rollbackNotice := func() {
		f, e := os.OpenFile(filepath.Join(r.Cache, "rollback"), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
		if e == nil {
			f.Close()
		}
	}
	if verify(r, publicKey) != nil {
		tx.discard()
		rollbackNotice()
		return launch(r.Executable, "").Start()
	}
	if !activate(tx, func() (bool, bool) { return boot(r) }, func() { rollbackNotice(); _ = launch(r.Executable, "").Start() }) {
		return invalid
	}
	return nil
}

func main() {
	if run(os.Stdin, os.Stdout) != nil {
		os.Exit(1)
	}
}
