package main

import (
	"archive/zip"
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func fixtureDigest(raw []byte) string {
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:])
}

func TestEveryEmbeddedCarrierFieldControlsAdmission(t *testing.T) {
	var buffer bytes.Buffer
	archive := zip.NewWriter(&buffer)
	manifest := []byte("authored fixture")
	member, err := archive.Create(prefix + "carrier-manifest.json")
	if err != nil {
		t.Fatal(err)
	}
	if _, err = member.Write(manifest); err != nil {
		t.Fatal(err)
	}
	if err = archive.Close(); err != nil {
		t.Fatal(err)
	}
	raw := buffer.Bytes()
	correct := carrierIdentity{ZIPHash: fixtureDigest(raw), ManifestHash: fixtureDigest(manifest), ZIPBytes: int64(len(raw)), Members: 1, Expanded: uint64(len(manifest))}
	if _, err = correct.archive(raw); err != nil {
		t.Fatal(err)
	}
	for name, change := range map[string]func(*carrierIdentity){
		"ZIP hash":       func(c *carrierIdentity) { c.ZIPHash = strings.Repeat("0", 64) },
		"manifest hash":  func(c *carrierIdentity) { c.ManifestHash = strings.Repeat("0", 64) },
		"ZIP size":       func(c *carrierIdentity) { c.ZIPBytes++ },
		"member count":   func(c *carrierIdentity) { c.Members++ },
		"expanded bytes": func(c *carrierIdentity) { c.Expanded++ },
	} {
		t.Run(name, func(t *testing.T) {
			modified := correct
			change(&modified)
			if _, err := modified.archive(raw); err == nil {
				t.Fatal("accepted a mismatched carrier")
			}
		})
	}
	if _, err = approved.archive(raw); err == nil {
		t.Fatal("authored ZIP replaced the release carrier")
	}
}

func TestWorkingDirectoryLockCannotReplaceEmbeddedIdentity(t *testing.T) {
	const key = "MVP_TEST_EXPECT_EMBEDDED_DIGEST"
	if want := os.Getenv(key); want != "" {
		if approved.ZIPHash != want || !bytes.Contains(materialBytes, []byte(want)) {
			t.Fatal("the process did not start with the approved embedded carrier")
		}
		return
	}
	dir := t.TempDir()
	replacement := bytes.ReplaceAll(materialBytes, []byte(approved.ZIPHash), []byte(strings.Repeat("0", 64)))
	if err := os.WriteFile(filepath.Join(dir, "material-v1.json"), replacement, 0600); err != nil {
		t.Fatal(err)
	}
	executable, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	child := exec.Command(executable, "-test.run=^TestWorkingDirectoryLockCannotReplaceEmbeddedIdentity$")
	child.Dir = dir
	child.Env = append(os.Environ(), key+"="+approved.ZIPHash)
	if output, err := child.CombinedOutput(); err != nil {
		t.Fatalf("restarting with a different approval beside the working directory: %v: %s", err, output)
	}
}
