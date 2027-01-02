package main

import (
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"testing"
)

func TestSignedArchive(t *testing.T) {
	pub, priv, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	key := base64.StdEncoding.EncodeToString(pub)
	data := []byte("fixture release bytes")
	name := assetName("1.10.0")
	file := filepath.Join(t.TempDir(), name)
	if err := os.WriteFile(file, data, 0600); err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256(data)
	payload, _ := json.Marshal(map[string]any{"schema": 1, "product": "com.qrip.app", "version": "1.10.0", "files": map[string]asset{name: {int64(len(data)), hex.EncodeToString(sum[:])}}})
	env, _ := json.Marshal(map[string][]byte{"payload": payload, "signature": ed25519.Sign(priv, payload)})
	r := request{Current: "1.9.5", Version: "1.10.0", Envelope: string(env), File: file}
	if err := verify(r, key); err != nil {
		t.Fatal(err)
	}
	for _, v := range []string{"1.10.0", "1.11.0", "junk", "1.0.0-test.1", "1.00.0"} {
		bad := r
		bad.Current = v
		if verify(bad, key) == nil {
			t.Fatalf("accepted current version %s", v)
		}
	}
	if verify(r, "wrong") == nil {
		t.Fatal("wrong key")
	}
	if err := os.WriteFile(file, make([]byte, len(data)), 0600); err != nil {
		t.Fatal(err)
	}
	if verify(r, key) == nil {
		t.Fatal("accepted corrupt bytes")
	}
}

func TestTransaction(t *testing.T) {
	for _, tc := range []struct {
		name                                 string
		applyErr, ready, stopped, restoreErr bool
		want                                 []string
	}{
		{"success", false, true, false, false, []string{"apply", "start", "discard"}},
		{"install error", true, false, false, false, []string{"apply", "rollback", "discard", "fallback"}},
		{"new app failed", false, false, true, false, []string{"apply", "start", "rollback", "discard", "fallback"}},
		{"blocked restore keeps backup", false, false, true, true, []string{"apply", "start", "rollback"}},
		{"new app still running keeps backup", false, false, false, false, []string{"apply", "start"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			calls := []string{}
			record := func(tag string) { calls = append(calls, tag) }
			tx := transaction{apply: func() error {
				record("apply")
				if tc.applyErr {
					return invalid
				}
				return nil
			},
				rollback: func() error {
					record("rollback")
					if tc.restoreErr {
						return invalid
					}
					return nil
				},
				discard: func() { record("discard") }}
			ok := activate(tx, func() (bool, bool) { record("start"); return tc.ready, tc.stopped }, func() { record("fallback") })
			if ok != tc.ready || !reflect.DeepEqual(calls, tc.want) {
				t.Fatalf("%v %v", ok, calls)
			}
		})
	}
}
