package main

import (
	"fmt"
	"path"
	"path/filepath"
	"sort"
	"strings"
)

// coverageError is one validation finding; check functions return it and callers collect it.
type coverageError struct{ message string }

func (e *coverageError) Error() string { return e.message }

func fail(format string, args ...any) error {
	return &coverageError{fmt.Sprintf(format, args...)}
}

type table = map[string]any

func text(value any, owner, label string) (string, error) {
	found, ok := value.(string)
	if !ok || strings.TrimSpace(found) == "" {
		return "", fail("%s: missing %s", owner, label)
	}
	return found, nil
}

func argv(value any, owner, label string) ([]string, error) {
	items, ok := value.([]any)
	if !ok || len(items) == 0 {
		return nil, fail("%s: %s must be a nonempty argv array", owner, label)
	}
	parts := make([]string, 0, len(items))
	for _, item := range items {
		part, ok := item.(string)
		if !ok || strings.TrimSpace(part) == "" {
			return nil, fail("%s: %s must be a nonempty argv array", owner, label)
		}
		parts = append(parts, part)
	}
	return parts, nil
}

func checkedTable(value any, owner, label string, allowed ...string) (table, error) {
	found, ok := value.(table)
	if !ok {
		return nil, fail("%s: missing %s table", owner, label)
	}
	known := map[string]bool{}
	for _, key := range allowed {
		known[key] = true
	}
	var unknown []string
	for key := range found {
		if !known[key] {
			unknown = append(unknown, key)
		}
	}
	if len(unknown) > 0 {
		sort.Strings(unknown)
		return nil, fail("%s: unknown %s field: %s", owner, label, strings.Join(unknown, ", "))
	}
	return found, nil
}

func list(value any) []any {
	items, _ := value.([]any)
	return items
}

func isInteger(value any, want int64) bool {
	number, ok := value.(int64)
	return ok && number == want
}

// matches is shell-style rule matching: * and ? wildcards and [ranges], as rule patterns use them.
func matches(name, pattern string) bool {
	found, err := path.Match(pattern, name)
	return err == nil && found
}

func repoPath(root string, value any, owner string, directoryOK bool) (string, error) {
	relative, err := text(value, owner, "path")
	if err != nil {
		return "", err
	}
	if filepath.IsAbs(relative) {
		return "", fail("%s: absolute paths are forbidden: %s", owner, relative)
	}
	resolved, err := filepath.EvalSymlinks(filepath.Join(root, relative))
	missing := fail("%s: missing or outside target path: %s", owner, relative)
	if err != nil {
		return "", missing
	}
	inside, err := filepath.Rel(root, resolved)
	if err != nil || inside == ".." || strings.HasPrefix(inside, ".."+string(filepath.Separator)) {
		return "", missing
	}
	if !isFile(resolved) && (!directoryOK || !isDir(resolved)) {
		return "", missing
	}
	return resolved, nil
}
