package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// Go-specific behaviour the shared conformance cases cannot reach: how the TOML decoder types values.

func write(t *testing.T, dir, name, text string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(dir, name), []byte(text), 0o644); err != nil {
		t.Fatal(err)
	}
}

func runValidator(t *testing.T, proofs string) (int, string) {
	t.Helper()
	dir := t.TempDir()
	write(t, dir, "proofs.toml", proofs)
	write(t, dir, "hook.sh", "sh check.sh\n")
	write(t, dir, "check.sh", "true\n")
	write(t, dir, "good.txt", "good\n")
	var stdout, stderr bytes.Buffer
	code := execute([]string{"--root", dir, "--structure-only"}, &stdout, &stderr)
	return code, stdout.String() + stderr.String()
}

const claimTable = `schema = 1
[scope]
mode = "whole"
[hooks]
check = ["true"]
expect = "x"
[[claim]]
id = "check"
rules = ["A.*"]
control = ["check.sh"]
[[claim.enforced_by]]
point = "hook"
file = "hook.sh"
ref = "check.sh"
[[claim.canary]]
command = ["sh", "check.sh", "{fixture}"]
passing = "good.txt"
violating = "good.txt"
expect = "A.rule"
`

func TestArraysOfTablesDecodeAsLists(t *testing.T) {
	code, output := runValidator(t, claimTable)
	if code != 0 || !strings.Contains(output, "proofs STRUCTURE_ONLY: 1 claims, 0 exclusions") {
		t.Fatalf("exit %d: %s", code, output)
	}
}

func TestAFloatTimeoutIsNotAnInteger(t *testing.T) {
	code, output := runValidator(t, claimTable+"timeout_seconds = 30.0\n")
	if code != 1 || !strings.Contains(output, "check: invalid canary timeout") {
		t.Fatalf("exit %d: %s", code, output)
	}
}

func TestUnknownArgumentsExitTwo(t *testing.T) {
	var stdout, stderr bytes.Buffer
	if code := execute([]string{"--root", t.TempDir(), "--no-such-flag"}, &stdout, &stderr); code != 2 {
		t.Fatalf("exit %d", code)
	}
}
