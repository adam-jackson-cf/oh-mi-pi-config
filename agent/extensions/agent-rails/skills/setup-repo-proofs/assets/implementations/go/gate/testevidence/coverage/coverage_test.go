package coverage_test

import (
	"bytes"
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"gate/testevidence/coverage"
)

func TestMissingFloorIsAFinding(t *testing.T) {
	code, output := runFloor(t, "floor-missing")
	requireFinding(t, code, output, "TEST.coverage-floor")
}

func TestFloorAtMinimumIsClean(t *testing.T) {
	code, output := runFloor(t, "floor-at-minimum")
	requireClean(t, code, output)
}

func TestFloorBelowMinimumIsAFinding(t *testing.T) {
	code, output := runFloor(t, "floor-below-minimum")
	requireFinding(t, code, output, "TEST.coverage-floor")
}

func TestFloorBelowMinimumWithDatedExceptionIsClean(t *testing.T) {
	code, output := runFloor(t, "floor-below-minimum-excepted")
	requireClean(t, code, output)
}

func TestExpiredMinimumExceptionIsAFinding(t *testing.T) {
	code, output := runFloor(t, "floor-exception-expired")
	requireFinding(t, code, output, "TEST.coverage-floor")
}

func TestMinimumExceptionForAnotherCheckIsAFinding(t *testing.T) {
	code, output := runFloor(t, "floor-exception-other-check")
	requireFinding(t, code, output, "TEST.coverage-floor")
}

func TestFloorSetInBothHomesIsAFinding(t *testing.T) {
	code, output := runFloor(t, "floor-two-homes")
	requireFinding(t, code, output, "TEST.coverage-floor")
}

func TestCoverageReportAtFloorIsClean(t *testing.T) {
	code, output := runFloor(t, "report-at-floor", "--report", "coverage.out")
	requireClean(t, code, output)
}

func TestCoverageReportBelowFloorIsAFinding(t *testing.T) {
	code, output := runFloor(t, "report-below", "--report", "coverage.out")
	requireFinding(t, code, output, "TEST.coverage-floor")
}

func TestMissingCoverageReportIsAFinding(t *testing.T) {
	code, output := runFloor(t, "report-missing", "--report", "coverage.out")
	requireFinding(t, code, output, "TEST.coverage-floor")
}

func TestAddedPragmaIsAFinding(t *testing.T) {
	code, output := runRatchet(t, "pragma-added")
	requireFinding(t, code, output, "TEST.coverage-ratchet")
}

func TestUntrackedFilePragmaIsAFinding(t *testing.T) {
	code, output := runRatchet(t, "pragma-untracked")
	requireFinding(t, code, output, "TEST.coverage-ratchet")
}

func TestExistingPragmaIsClean(t *testing.T) {
	code, output := runRatchet(t, "pragma-unchanged")
	requireClean(t, code, output)
}

func TestAddedPragmaWithExceptionIsClean(t *testing.T) {
	code, output := runRatchet(t, "pragma-excepted")
	requireClean(t, code, output)
}

func TestLoweredFloorIsAFinding(t *testing.T) {
	code, output := runRatchet(t, "floor-lowered")
	requireFinding(t, code, output, "TEST.coverage-ratchet")
}

func TestRemovedFloorIsAFinding(t *testing.T) {
	code, output := runRatchet(t, "floor-removed")
	requireFinding(t, code, output, "TEST.coverage-ratchet")
}

func TestRaisedFloorIsClean(t *testing.T) {
	code, output := runRatchet(t, "floor-raised")
	requireClean(t, code, output)
}

func TestLoweredFloorWithExceptionIsClean(t *testing.T) {
	code, output := runRatchet(t, "floor-lowered-excepted")
	requireClean(t, code, output)
}

func TestAddedExclusionIsAFinding(t *testing.T) {
	code, output := runRatchet(t, "exclusion-added")
	requireFinding(t, code, output, "TEST.coverage-ratchet")
}

func TestAddedExclusionWithExceptionIsClean(t *testing.T) {
	code, output := runRatchet(t, "exclusion-excepted")
	requireClean(t, code, output)
}

func TestUnreadableCoverageReportIsAFinding(t *testing.T) {
	code, output := runFloor(t, "report-at-floor", "--report", ".")
	requireFinding(t, code, output, "TEST.coverage-floor")
}

func TestPragmaExceptedByClassPatternIsClean(t *testing.T) {
	code, output := runRatchet(t, "pragma-excepted-class")
	requireClean(t, code, output)
}

func TestPragmaExceptedByNameWithSpaceAndNonASCIIIsClean(t *testing.T) {
	code, output := runRatchet(t, "pragma-excepted-names")
	requireClean(t, code, output)
}

func TestMovedFileKeepsPragmaIsClean(t *testing.T) {
	dir := repo(t, "pragma-unchanged")
	runGit(t, dir, "config", "diff.renames", "false")
	runGit(t, dir, "mv", "pkg/service.go", "pkg/renamed.go")
	code, output := run(t, "ratchet", "--repo-root", dir, "--base", "HEAD")
	requireClean(t, code, output)
}

func TestMinimumExceptionExpiringTodayIsActive(t *testing.T) {
	dir := repo(t, "floor-below-minimum")
	writeException(t, dir, "TEST.coverage-floor", ".testcoverage.yml", "minimum", time.Now().UTC().Format(time.DateOnly))
	code, output := run(t, "floor", "--repo-root", dir)
	requireClean(t, code, output)
}

func TestExceptionWithoutCheckCoversMinimumFloor(t *testing.T) {
	dir := repo(t, "floor-below-minimum")
	writeException(t, dir, "TEST.coverage-floor", ".testcoverage.yml", "", "2999-12-31")
	code, output := run(t, "floor", "--repo-root", dir)
	requireClean(t, code, output)
}

func TestExceptionWithoutCheckCoversPragma(t *testing.T) {
	dir := repo(t, "pragma-excepted")
	writeException(t, dir, "TEST.coverage-ratchet", "pkg/service.go", "", "2999-12-31")
	code, output := run(t, "ratchet", "--repo-root", dir, "--base", "HEAD")
	requireClean(t, code, output)
}

func writeException(t *testing.T, dir, rule, path, check, expires string) {
	t.Helper()
	entry := "[[exception]]\nrule = \"" + rule + "\"\npath = \"" + path + "\"\nreason = \"legacy package still being brought up\"\napproved_by = \"owner\"\nexpires = \"" + expires + "\"\n"
	if check != "" {
		entry += "check = \"" + check + "\"\n"
	}
	if err := os.WriteFile(filepath.Join(dir, "proofs.toml"), []byte(entry), 0o644); err != nil {
		t.Fatal(err)
	}
}

func runFloor(t *testing.T, scenario string, extra ...string) (int, string) {
	t.Helper()
	args := append([]string{"floor", "--repo-root", repo(t, scenario)}, extra...)
	return run(t, args...)
}

func runRatchet(t *testing.T, scenario string) (int, string) {
	t.Helper()
	return run(t, "ratchet", "--repo-root", repo(t, scenario), "--base", "HEAD")
}

func run(t *testing.T, args ...string) (int, string) {
	t.Helper()
	var stdout, stderr bytes.Buffer
	code := coverage.Run(args, &stdout, &stderr)
	if code == 2 {
		t.Fatalf("%v: %s", args, stderr.String())
	}
	return code, stdout.String()
}

func requireFinding(t *testing.T, code int, output, rule string) {
	t.Helper()
	if code != 1 || !strings.Contains(output, rule) {
		t.Fatalf("exit %d, want 1 with a %s finding:\n%s", code, rule, output)
	}
}

func requireClean(t *testing.T, code int, output string) {
	t.Helper()
	if code != 0 || output != "" {
		t.Fatalf("exit %d, want clean:\n%s", code, output)
	}
}

func repo(t *testing.T, scenario string) string {
	t.Helper()
	dir := t.TempDir()
	runGit(t, dir, "init", "-q")
	base := filepath.Join("testdata", scenario, "base")
	if _, err := os.Stat(base); err == nil {
		copyTree(t, base, dir)
	}
	runGit(t, dir, "add", "-A")
	runGit(t, dir, "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "base")
	wipe(t, dir)
	copyTree(t, filepath.Join("testdata", scenario, "head"), dir)
	return dir
}

func runGit(t *testing.T, dir string, args ...string) {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), time.Minute)
	defer cancel()
	command := exec.CommandContext(ctx, "git", append([]string{"-C", dir}, args...)...)
	command.Env = withoutGitEnv(os.Environ())
	if output, err := command.CombinedOutput(); err != nil {
		t.Fatalf("git %v: %v\n%s", args, err, output)
	}
}

func withoutGitEnv(environment []string) []string {
	kept := make([]string, 0, len(environment))
	for _, entry := range environment {
		if !strings.HasPrefix(entry, "GIT_") {
			kept = append(kept, entry)
		}
	}
	return kept
}

func wipe(t *testing.T, dir string) {
	t.Helper()
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	for _, entry := range entries {
		if entry.Name() == ".git" {
			continue
		}
		if err := os.RemoveAll(filepath.Join(dir, entry.Name())); err != nil {
			t.Fatal(err)
		}
	}
}

func copyTree(t *testing.T, from, to string) {
	t.Helper()
	err := filepath.WalkDir(from, func(name string, entry os.DirEntry, err error) error {
		if err != nil {
			return err
		}
		relative, err := filepath.Rel(from, name)
		if err != nil {
			return err
		}
		target := filepath.Join(to, relative)
		if entry.IsDir() {
			return os.MkdirAll(target, 0o755)
		}
		data, err := os.ReadFile(name)
		if err != nil {
			return err
		}
		return os.WriteFile(target, data, 0o644)
	})
	if err != nil {
		t.Fatal(err)
	}
}
