package main

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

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

func gitRun(t *testing.T, dir string, args ...string) {
	t.Helper()
	cmd := exec.Command("git", append([]string{"-C", dir, "-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false"}, args...)...)
	for _, entry := range os.Environ() {
		if !strings.HasPrefix(entry, "GIT_") {
			cmd.Env = append(cmd.Env, entry)
		}
	}
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("git %v: %v: %s", args, err, out)
	}
}

func TestBaseReadsTheLogicalProofsPathBehindASymlink(t *testing.T) {
	dir := t.TempDir()
	write(t, dir, "proofs.toml", claimTable)
	write(t, dir, "hook.sh", "sh check.sh\n")
	write(t, dir, "check.sh", "true\n")
	write(t, dir, "good.txt", "good\n")
	gitRun(t, dir, "init", "-q")
	gitRun(t, dir, "add", "-A")
	gitRun(t, dir, "commit", "-q", "-m", "base")
	write(t, dir, "proofs-head.toml", strings.NewReplacer(`rules = ["A.*"]`, `rules = ["B.*"]`, `expect = "A.rule"`, `expect = "B.rule"`).Replace(claimTable))
	if err := os.Remove(filepath.Join(dir, "proofs.toml")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("proofs-head.toml", filepath.Join(dir, "proofs.toml")); err != nil {
		t.Fatal(err)
	}
	var stdout, stderr bytes.Buffer
	code := execute([]string{"--root", dir, "--structure-only", "--base", "HEAD"}, &stdout, &stderr)
	output := stdout.String() + stderr.String()
	if code != 1 || !strings.Contains(output, "A.*: claim removed since base") {
		t.Fatalf("exit %d: %s", code, output)
	}
}
