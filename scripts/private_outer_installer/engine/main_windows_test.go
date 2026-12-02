package main

import (
	"errors"
	"os"
	"path/filepath"
	"syscall"
	"testing"
)

func TestPublishedObjectIsHeldAndDoesNotReplaceExisting(t *testing.T) {
	work := t.TempDir()
	source, existing, target := filepath.Join(work, "来源"), filepath.Join(work, "existing"), filepath.Join(work, "installed")
	if err := os.Mkdir(source, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(existing, 0700); err != nil {
		t.Fatal(err)
	}
	keep := filepath.Join(existing, "keep")
	if err := os.WriteFile(keep, []byte("keep"), 0600); err != nil {
		t.Fatal(err)
	}
	owner, err := open(source, true, 0x81|0x10000, syscall.OPEN_EXISTING)
	if err != nil {
		t.Fatal(err)
	}
	defer owner.Close()
	if err := os.Rename(source, filepath.Join(work, "stranger")); err == nil {
		t.Fatal("unpinned source")
	}
	if err := publish(owner, existing); err == nil {
		t.Fatal("existing directory replaced")
	}
	if raw, err := os.ReadFile(keep); err != nil || string(raw) != "keep" {
		t.Fatalf("lost original file: %v", err)
	}
	if err := publish(owner, target); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Lstat(source); !os.IsNotExist(err) {
		t.Fatal("source still present", err)
	}
	if err := os.Rename(target, source); err == nil {
		t.Fatal("published directory lost its held identity")
	}
}

func TestExistingRegularFileStateParentIsNotMissing(t *testing.T) {
	local := t.TempDir()
	parent := filepath.Join(local, "MapleVision")
	if err := os.WriteFile(parent, []byte("player data"), 0600); err != nil {
		t.Fatal(err)
	}
	var held pins
	defer held.close()
	if err := stateFree(local, &held); !errors.Is(err, collision) {
		t.Fatalf("expected collision, got %v", err)
	}
	if raw, err := os.ReadFile(parent); err != nil || string(raw) != "player data" {
		t.Fatal(err)
	}
}

func TestNewFileAndAncestorOwnership(t *testing.T) {
	work := t.TempDir()
	folder := filepath.Join(work, "folder")
	if err := os.Mkdir(folder, 0700); err != nil {
		t.Fatal(err)
	}
	var held pins
	defer held.close()
	if err := held.dirs(folder); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(folder, folder+"-other"); err == nil {
		t.Fatal("owned ancestor can be replaced")
	}
	path := filepath.Join(folder, "existing")
	if err := os.WriteFile(path, []byte("previous"), 0600); err != nil {
		t.Fatal(err)
	}
	if f, err := open(path, false, syscall.GENERIC_READ|syscall.GENERIC_WRITE, syscall.CREATE_NEW); err == nil {
		f.Close()
		t.Fatal("existing path reopened for extraction")
	}
	if raw, err := os.ReadFile(path); err != nil || string(raw) != "previous" {
		t.Fatal(err)
	}
}
