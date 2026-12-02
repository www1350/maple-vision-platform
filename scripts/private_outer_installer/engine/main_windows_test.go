package main

import (
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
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

func TestRealShellReadsPublishedChineseShortcut(t *testing.T) {
	folder := filepath.Join(t.TempDir(), "离线程序")
	if err := os.Mkdir(folder, 0700); err != nil {
		t.Fatal(err)
	}
	target := filepath.Join(folder, entryName)
	payload := "@echo off\r\nif not \"%~1\"==\"\" exit /b 7\r\n>shell-open-witness.txt echo owned-shortcut-fixture\r\nexit /b 0\r\n"
	if err := os.WriteFile(target, []byte(payload), 0600); err != nil {
		t.Fatal(err)
	}
	raw, err := shortcutBytes(target, folder)
	if err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(t.TempDir(), "打开 Maple Vision.lnk")
	if err := os.WriteFile(link, raw, 0600); err != nil {
		t.Fatal(err)
	}
	_, source, _, ok := runtime.Caller(0)
	if !ok {
		t.Fatal("test source not available")
	}
	reader := filepath.Join(filepath.Dir(source), "..", "read_shortcut.py")
	check := exec.Command("python", "-I", "-B", "-X", "utf8", reader, link, target, folder)
	out, err := check.CombinedOutput()
	t.Log(string(out))
	if err != nil {
		t.Fatal(err)
	}
	// This fixture is the only link executed: the target is an authored, finite
	// CMD that writes a unique witness using its actual working directory.
	script := `$ErrorActionPreference='Stop'
$p=Start-Process -FilePath $env:MAPLE_AUTHORED_LINK -PassThru
if ($null -eq $p -or -not $p.WaitForExit(15000) -or $p.ExitCode -ne 0) { throw 'authored shortcut did not exit normally' }`
	ps := filepath.Join(os.Getenv("SystemRoot"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
	command := exec.Command(ps, "-NoProfile", "-NonInteractive", "-Command", script)
	command.Env = append(os.Environ(), "MAPLE_AUTHORED_LINK="+link)
	out, err = command.CombinedOutput()
	if err != nil {
		t.Fatalf("%v: %s", err, out)
	}
	witness, err := os.ReadFile(filepath.Join(folder, "shell-open-witness.txt"))
	if err != nil || strings.TrimSpace(string(witness)) != "owned-shortcut-fixture" {
		t.Fatalf("shortcut witness: %q %v", witness, err)
	}
}
