package main

import (
	"bytes"
	"context"
	"errors"
	"os"
	"os/exec"
	"regexp"
	"strings"
	"time"
)

var githubRemote = regexp.MustCompile(
	`^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^/\s]+)/([^/\s]+?)(?:\.git)?/?$`,
)

type result struct {
	code   int
	stdout string
	stderr string
}

func isFile(path string) bool {
	info, err := os.Stat(path)
	return err == nil && info.Mode().IsRegular()
}

func isDir(path string) bool {
	info, err := os.Stat(path)
	return err == nil && info.IsDir()
}

func childEnvironment() []string {
	kept := []string{}
	for _, entry := range os.Environ() {
		if !strings.HasPrefix(entry, "GIT_") {
			kept = append(kept, entry)
		}
	}
	return kept
}

func run(command []string, root, owner string, timeout time.Duration) (result, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	process := exec.CommandContext(ctx, command[0], command[1:]...)
	process.Dir = root
	process.Env = childEnvironment()
	var stdout, stderr bytes.Buffer
	process.Stdout, process.Stderr = &stdout, &stderr
	err := process.Run()
	var exit *exec.ExitError
	switch {
	case ctx.Err() != nil:
		return result{}, fail("%s: command could not complete: %s", owner, command[0])
	case errors.As(err, &exit):
		return result{exit.ExitCode(), stdout.String(), stderr.String()}, nil
	case err != nil:
		return result{}, fail("%s: command could not complete: %s", owner, command[0])
	}
	return result{0, stdout.String(), stderr.String()}, nil
}

func contains(root string, file, needle any, owner, label string) error {
	wanted, err := text(needle, owner, label)
	if err != nil {
		return err
	}
	resolved, err := repoPath(root, file, owner, false)
	if err != nil {
		return err
	}
	data, err := os.ReadFile(resolved)
	if err != nil || !strings.Contains(string(data), wanted) {
		return fail("%s: %v lacks %s: %s", owner, file, label, wanted)
	}
	return nil
}

const refSpace = " \t\n\r\v\f"

func hasRef(root string, file, ref any, owner string) error {
	wanted, err := text(ref, owner, "ref")
	if err != nil {
		return err
	}
	if strings.ContainsAny(wanted, "\n\r") || strings.Trim(wanted, refSpace) != wanted {
		shown := strings.NewReplacer("\n", `\n`, "\r", `\r`).Replace(wanted)
		return fail("%s: ref must be one line without surrounding whitespace: %s", owner, shown)
	}
	resolved, err := repoPath(root, file, owner, false)
	if err != nil {
		return err
	}
	data, err := os.ReadFile(resolved)
	if err == nil {
		for _, line := range strings.Split(string(data), "\n") {
			if refOnLine(line, wanted) {
				return nil
			}
		}
	}
	return fail("%s: %v lacks ref: %s", owner, file, wanted)
}

func refOnLine(line, ref string) bool {
	trimmed := strings.TrimLeft(line, " \t")
	if strings.HasPrefix(trimmed, "#") || strings.HasPrefix(trimmed, "//") {
		return false
	}
	for start := 0; start <= len(line); {
		index := strings.Index(line[start:], ref)
		if index < 0 {
			return false
		}
		at := start + index
		if refBounded(line[:at], line[at+len(ref):]) {
			return true
		}
		start = at + 1
	}
	return false
}

func refBounded(before, after string) bool {
	if before != "" && nameByte(before[len(before)-1]) {
		return false
	}
	if after == "" {
		return true
	}
	if nameByte(after[0]) {
		return false
	}
	if (after[0] == '.' || after[0] == '/') && len(after) > 1 {
		return !wordByte(after[1])
	}
	return true
}

func wordByte(b byte) bool {
	return b == '_' || ('0' <= b && b <= '9') || ('a' <= b && b <= 'z') || ('A' <= b && b <= 'Z')
}

func nameByte(b byte) bool {
	return b == '-' || wordByte(b)
}

func originRepository(root string) string {
	found, err := run([]string{"git", "-C", root, "remote", "get-url", "origin"}, root, "origin", 30*time.Second)
	if err != nil || found.code != 0 {
		return ""
	}
	match := githubRemote.FindStringSubmatch(strings.TrimSpace(found.stdout))
	if match == nil {
		return ""
	}
	return strings.ToLower(match[1] + "/" + match[2])
}
