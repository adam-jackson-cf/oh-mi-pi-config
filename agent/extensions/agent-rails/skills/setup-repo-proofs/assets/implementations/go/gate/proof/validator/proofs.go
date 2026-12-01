package main

import (
	"fmt"
	"path/filepath"
	"sort"
	"strings"
	"time"

	"github.com/BurntSushi/toml"
)

var configTables = []string{"structure", "layout", "test_budget", "python_quality", "surface", "identity_artefacts", "golden", "dependency_audit", "coverage"}
var topLevel = append([]string{"schema", "scope", "hooks", "claim", "not_applicable", "exception"}, configTables...)
var evidencePoints = map[string]string{"local_ci": "ci", "git_hook": "hook", "later_job": "later"}

type validation struct {
	root   string
	run    bool
	live   bool
	errors []string
}

func (v *validation) guard(err error) bool {
	if err != nil {
		v.errors = append(v.errors, err.Error())
		return false
	}
	return true
}

func shape(proofs table) []string {
	var errors []string
	known := map[string]bool{}
	for _, key := range topLevel {
		known[key] = true
	}
	var unknown []string
	for key := range proofs {
		if !known[key] {
			unknown = append(unknown, key)
		}
	}
	sort.Strings(unknown)
	for _, key := range unknown {
		errors = append(errors, "unknown top-level key: "+key)
	}
	if !isInteger(proofs["schema"], 1) {
		errors = append(errors, "schema must be 1")
	}
	var notTables []string
	for _, key := range configTables {
		if value, ok := proofs[key]; ok {
			if _, isTable := value.(table); !isTable {
				notTables = append(notTables, key)
			}
		}
	}
	sort.Strings(notTables)
	for _, key := range notTables {
		errors = append(errors, key+" must be a table")
	}
	errors = append(errors, scope(proofs)...)
	return append(errors, dependencyAudit(proofs)...)
}

func scope(proofs table) []string {
	found, ok := proofs["scope"].(table)
	mode, _ := found["mode"].(string)
	if !ok || (mode != "whole" && mode != "changed" && mode != "paths") {
		return []string{"invalid scope: mode must be whole, changed or paths"}
	}
	if _, err := checkedTable(found, "invalid scope", "scope", "mode", "base_ref", "paths", "claims"); err != nil {
		return []string{err.Error()}
	}
	if base, _ := found["base_ref"].(string); mode == "changed" && strings.TrimSpace(base) == "" {
		return []string{"invalid scope: changed mode needs base_ref"}
	}
	if mode == "paths" && !relativePaths(found["paths"]) {
		return []string{"invalid scope: paths mode needs repo-relative paths without '..'"}
	}
	return scopeClaims(mode, found, proofs["claim"])
}

func scopeClaims(mode string, found table, claims any) []string {
	named, set := found["claims"]
	if mode == "whole" {
		if set {
			return []string{"invalid scope: whole mode takes no claims"}
		}
		return nil
	}
	ids, ok := ruleList(named)
	if !ok {
		return []string{"invalid scope: " + mode + " mode needs claims"}
	}
	known := map[string]bool{}
	for _, item := range list(claims) {
		if entry, isTable := item.(table); isTable {
			if id, isText := entry["id"].(string); isText {
				known[id] = true
			}
		}
	}
	var errors []string
	for _, id := range ids {
		if !known[id] {
			errors = append(errors, "invalid scope: claims names unknown claim: "+id)
		}
	}
	return errors
}

const auditShape = "invalid dependency_audit: excluded must be an array of {path, origin} tables"

func dependencyAudit(proofs table) []string {
	audit, ok := proofs["dependency_audit"].(table)
	if !ok {
		return nil
	}
	excluded, isList := audit["excluded"].([]any)
	if len(audit) != 1 || !isList {
		return []string{auditShape}
	}
	var errors []string
	for _, item := range excluded {
		entry, isTable := item.(table)
		path, isText := entry["path"].(string)
		origin, _ := entry["origin"].(string)
		if !isTable || len(entry) != 2 || !isText || strings.TrimSpace(origin) == "" {
			return []string{auditShape}
		}
		if !exactPath(path) {
			errors = append(errors, "invalid dependency_audit: excluded path must be an exact repo-relative path: "+path)
		}
	}
	return errors
}

func exactPath(path string) bool {
	if path == "" || strings.HasPrefix(path, "/") || strings.ContainsAny(path, "*?[") {
		return false
	}
	for _, part := range strings.Split(path, "/") {
		if part == ".." {
			return false
		}
	}
	return true
}

func relativePaths(value any) bool {
	items, ok := value.([]any)
	if !ok || len(items) == 0 {
		return false
	}
	for _, item := range items {
		path, ok := item.(string)
		if !ok || path == "" || strings.HasPrefix(path, "/") {
			return false
		}
		for _, part := range strings.Split(path, "/") {
			if part == ".." {
				return false
			}
		}
	}
	return true
}

const selfCheck = "GATE.self-check"

func selfChecked(claims []*claim) bool {
	for _, entry := range claims {
		if !anyMatch(selfCheck, entry.rules) {
			continue
		}
		for _, point := range entry.points {
			if point["point"] == "ci" {
				return true
			}
		}
	}
	return false
}

func (v *validation) points(claimID string, value any) ([]table, error) {
	items, ok := value.([]any)
	if !ok || len(items) == 0 {
		return nil, fail("%s: no enforcement point", claimID)
	}
	var points []table
	for _, item := range items {
		point, err := v.point(claimID, item)
		if err != nil {
			return nil, err
		}
		points = append(points, point)
	}
	return points, nil
}

func (v *validation) point(claimID string, item any) (table, error) {
	point, err := checkedTable(item, claimID, "enforced_by", "point", "file", "ref", "status")
	if err != nil {
		return nil, err
	}
	kind, _ := point["point"].(string)
	if kind != "hook" && kind != "ci" && kind != "later" {
		return nil, fail("%s: enforcement point must be hook, ci or later", claimID)
	}
	if kind == "ci" {
		if _, err := text(point["status"], claimID, "ci status"); err != nil {
			return nil, err
		}
	} else if _, named := point["status"]; named {
		return nil, fail("%s: only a ci point names a status", claimID)
	}
	if err := hasRef(v.root, point["file"], point["ref"], claimID); err != nil {
		return nil, err
	}
	return point, nil
}

type canarySpec struct {
	command   []string
	passing   string
	violating string
	expect    string
	timeout   int64
}

func (v *validation) canary(claimID string, value any) error {
	spec, err := v.canarySpec(claimID, value)
	if err != nil || !v.run {
		return err
	}
	for _, fixture := range []struct {
		path string
		pass bool
	}{{spec.passing, true}, {spec.violating, false}} {
		if err := v.runCanary(claimID, spec, fixture.path, fixture.pass); err != nil {
			return err
		}
	}
	return nil
}

func (v *validation) canarySpec(claimID string, value any) (canarySpec, error) {
	var spec canarySpec
	found, err := checkedTable(value, claimID, "canary", "command", "passing", "violating", "expect", "timeout_seconds", "rule")
	if err != nil {
		return spec, err
	}
	if rule, named := found["rule"]; named {
		if _, err := text(rule, claimID, "canary rule"); err != nil {
			return spec, err
		}
	}
	if spec.command, err = argv(found["command"], claimID, "canary command"); err != nil {
		return spec, err
	}
	if !strings.Contains(strings.Join(spec.command, "\x00"), "{fixture}") {
		return spec, fail("%s: canary command must use {fixture}", claimID)
	}
	if spec.passing, spec.violating, err = v.fixtures(claimID, found); err != nil {
		return spec, err
	}
	if spec.expect, err = text(found["expect"], claimID, "canary expect"); err != nil {
		return spec, err
	}
	spec.timeout, err = canaryTimeout(claimID, found)
	return spec, err
}

func (v *validation) fixtures(claimID string, found table) (string, string, error) {
	passing, passErr := repoPath(v.root, found["passing"], claimID, true)
	violating, violErr := repoPath(v.root, found["violating"], claimID, true)
	var problems []string
	for _, problem := range []error{passErr, violErr} {
		if problem != nil {
			problems = append(problems, problem.Error())
		}
	}
	if len(problems) > 0 {
		return "", "", fail("%s", strings.Join(problems, "; "))
	}
	return passing, violating, nil
}

func canaryTimeout(claimID string, found table) (int64, error) {
	raw, set := found["timeout_seconds"]
	if !set {
		return 60, nil
	}
	number, ok := raw.(int64)
	if !ok || number < 1 || number > 120 {
		return 0, fail("%s: invalid canary timeout", claimID)
	}
	return number, nil
}

func (v *validation) runCanary(claimID string, spec canarySpec, fixture string, pass bool) error {
	args := make([]string, len(spec.command))
	for i, part := range spec.command {
		args[i] = strings.ReplaceAll(part, "{fixture}", fixture)
	}
	outcome, err := run(args, v.root, claimID, time.Duration(spec.timeout)*time.Second)
	if err != nil {
		return err
	}
	switch {
	case pass && outcome.code != 0:
		return fail("%s: compliant canary failed", claimID)
	case !pass && outcome.code == 0:
		return fail("%s: violating canary passed", claimID)
	case !pass && !strings.Contains(outcome.stdout+outcome.stderr, spec.expect):
		return fail("%s: expected diagnostic missing: %s", claimID, spec.expect)
	}
	return nil
}

type claim struct {
	id     string
	rules  []string
	host   table
	points []table
	canary []any
	broken bool
	isHost bool
}

func (v *validation) claims(proofs table) []*claim {
	items, ok := proofs["claim"].([]any)
	if !ok || len(items) == 0 {
		v.errors = append(v.errors, "no claims")
		return nil
	}
	seen := map[string]bool{}
	var parsed []*claim
	for index, item := range items {
		owner := fmt.Sprintf("claim[%d]", index)
		if found, ok := item.(table); ok {
			if id, ok := found["id"].(string); ok && strings.TrimSpace(id) != "" {
				owner = id
			}
		}
		entry, problems, err := v.claim(item, owner, seen)
		if !v.guard(err) {
			continue
		}
		parsed = append(parsed, entry)
		v.errors = append(v.errors, problems...)
	}
	return parsed
}

func (v *validation) claim(value any, owner string, seen map[string]bool) (*claim, []string, error) {
	raw, isTable := value.(table)
	_, isHost := raw["host"]
	isHost = isTable && isHost
	allowed := []string{"id", "rules", "control", "enforced_by", "canary"}
	if isHost {
		allowed = []string{"id", "rules", "host"}
	}
	found, err := checkedTable(value, owner, "claim", allowed...)
	if err != nil {
		return nil, nil, err
	}
	id, err := text(found["id"], owner, "claim id")
	if err != nil {
		return nil, nil, err
	}
	if seen[id] {
		return nil, nil, fail("%s: duplicate claim id", id)
	}
	seen[id] = true
	rules, ok := ruleList(found["rules"])
	if !ok {
		return nil, nil, fail("%s: rules must be a nonempty list of rule IDs or patterns", id)
	}
	entry := &claim{id: id, rules: rules, isHost: isHost}
	if isHost {
		host, err := hostShape(found["host"], id)
		entry.host = host
		return entry, nil, err
	}
	problems := v.claimParts(found, entry)
	entry.broken = len(problems) > 0
	return entry, problems, nil
}

func ruleList(value any) ([]string, bool) {
	items, ok := value.([]any)
	if !ok || len(items) == 0 {
		return nil, false
	}
	var rules []string
	for _, item := range items {
		rule, ok := item.(string)
		if !ok || strings.TrimSpace(rule) == "" {
			return nil, false
		}
		rules = append(rules, rule)
	}
	return rules, true
}

func hostShape(value any, claimID string) (table, error) {
	host, err := checkedTable(value, claimID, "host", "command", "expect")
	if err != nil {
		return nil, err
	}
	if _, err := argv(host["command"], claimID, "host command"); err != nil {
		return nil, err
	}
	if _, err := argv(host["expect"], claimID, "host expect"); err != nil {
		return nil, fail("%s: host expect must be a nonempty list", claimID)
	}
	return host, nil
}

func (v *validation) claimParts(found table, entry *claim) []string {
	var problems []string
	note := func(err error) {
		if err != nil {
			problems = append(problems, err.Error())
		}
	}
	controls, ok := found["control"].([]any)
	if !ok || len(controls) == 0 {
		problems = append(problems, entry.id+": no control paths")
	}
	for _, control := range controls {
		_, err := repoPath(v.root, control, entry.id, true)
		note(err)
	}
	points, err := v.points(entry.id, found["enforced_by"])
	note(err)
	entry.points = points
	canaries, ok := found["canary"].([]any)
	if !ok || len(canaries) == 0 {
		problems = append(problems, entry.id+": canary must be one or more [[claim.canary]] tables")
		canaries = nil
	}
	entry.canary = canaries
	for _, item := range canaries {
		note(v.canary(entry.id, item))
		canary, _ := item.(table)
		named, _ := canary["rule"].(string)
		if named != "" && !anyMatch(named, entry.rules) {
			problems = append(problems, fmt.Sprintf("%s: canary rule not in claim rules: %s", entry.id, named))
		}
	}
	return problems
}

func anyMatch(name string, patterns []string) bool {
	for _, pattern := range patterns {
		if matches(name, pattern) {
			return true
		}
	}
	return false
}

func (v *validation) checkHost(entry *claim, statuses []string) error {
	command, _ := argv(entry.host["command"], entry.id, "host command")
	expect, _ := argv(entry.host["expect"], entry.id, "host expect")
	if origin := originRepository(v.root); origin != "" &&
		!strings.Contains(strings.ToLower(strings.Join(command, " ")), "repos/"+origin+"/") {
		return fail("%s: host command does not query origin %s", entry.id, origin)
	}
	if !v.live {
		return nil
	}
	outcome, err := run(command, v.root, entry.id, 60*time.Second)
	if err != nil {
		return err
	}
	if outcome.code != 0 {
		return fail("%s: host query failed", entry.id)
	}
	for _, item := range expect {
		if !strings.Contains(outcome.stdout, item) {
			return fail("%s: host query lacks: %s", entry.id, item)
		}
	}
	return requiredStatuses(entry, statuses, outcome.stdout)
}

func requiredStatuses(entry *claim, statuses []string, output string) error {
	if !anyMatch("GIT.required-checks", entry.rules) {
		return nil
	}
	for _, status := range statuses {
		if !strings.Contains(output, `"`+status+`"`) {
			return fail("%s: host does not require status: %s", entry.id, status)
		}
	}
	return nil
}

func (v *validation) hooks(proofs table) error {
	hooks, err := checkedTable(proofs["hooks"], "hooks", "hooks", "check", "expect")
	if err != nil {
		return err
	}
	command, err := argv(hooks["check"], "hooks", "check")
	if err != nil {
		return err
	}
	expect, err := text(hooks["expect"], "hooks", "expect")
	if err != nil || !v.run {
		return err
	}
	outcome, err := run(command, v.root, "hooks", 60*time.Second)
	if err != nil {
		return err
	}
	if outcome.code != 0 {
		return fail("hooks: installation check failed")
	}
	if !strings.Contains(outcome.stdout+outcome.stderr, expect) {
		return fail("hooks: installation check lacks: %s", expect)
	}
	return nil
}

type exclusion struct {
	rule string
	host bool
}

func (v *validation) exclusion(value any, index int) (*exclusion, error) {
	owner := fmt.Sprintf("not_applicable[%d]", index)
	entry, err := checkedTable(value, owner, "not_applicable", "rule", "reason", "approved_by", "evidence")
	if err != nil {
		return nil, err
	}
	if owner, err = text(entry["rule"], owner, "rule"); err != nil {
		return nil, err
	}
	if _, err := text(entry["reason"], owner, "not-applicable reason"); err != nil {
		return nil, err
	}
	if _, err := text(entry["approved_by"], owner, "not-applicable approval"); err != nil {
		return nil, err
	}
	found := &exclusion{rule: owner}
	evidence, _ := entry["evidence"].(table)
	if _, ok := evidence["path"]; ok {
		if _, err := checkedTable(evidence, owner, "evidence", "path", "contains"); err != nil {
			return nil, err
		}
		return found, contains(v.root, evidence["path"], evidence["contains"], owner, "evidence")
	}
	if _, ok := evidence["absent"]; ok {
		return found, v.absent(evidence, owner)
	}
	return found, v.commandEvidence(entry["evidence"], owner, found)
}

func (v *validation) absent(evidence table, owner string) error {
	if _, err := checkedTable(evidence, owner, "evidence", "absent"); err != nil {
		return err
	}
	patterns, err := argv(evidence["absent"], owner, "evidence absent patterns")
	if err != nil {
		return err
	}
	command := append([]string{"git", "ls-files", "--cached", "--exclude-standard", "--"}, patterns...)
	outcome, err := run(command, v.root, owner, 60*time.Second)
	if err != nil {
		return err
	}
	if present := strings.Fields(outcome.stdout); outcome.code != 0 || len(present) > 0 {
		if len(present) > 3 {
			present = present[:3]
		}
		return fail("%s: construct present: %s", owner, strings.Join(present, ", "))
	}
	return nil
}

func (v *validation) commandEvidence(value any, owner string, found *exclusion) error {
	evidence, err := checkedTable(value, owner, "evidence", "command", "expect", "host")
	if err != nil {
		return err
	}
	command, err := argv(evidence["command"], owner, "evidence command")
	if err != nil {
		return err
	}
	expect, err := text(evidence["expect"], owner, "evidence expect")
	if err != nil {
		return err
	}
	host, isBool := evidence["host"].(bool)
	if _, set := evidence["host"]; set && !isBool {
		return fail("%s: evidence host must be true or false", owner)
	}
	found.host = host
	if v.live || !host {
		outcome, err := run(command, v.root, owner, 60*time.Second)
		if err != nil {
			return err
		}
		if !strings.Contains(outcome.stdout+outcome.stderr, expect) {
			return fail("%s: evidence lacks: %s", owner, expect)
		}
	}
	return nil
}

func exceptions(value any) error {
	if _, ok := value.([]any); !ok {
		return fail("exception must be an array of tables ([[exception]])")
	}
	for index, item := range list(value) {
		owner := fmt.Sprintf("exception[%d]", index)
		entry, err := checkedTable(item, owner, "exception", "rule", "path", "reason", "approved_by", "expires", "check")
		if err != nil {
			return err
		}
		for _, field := range []string{"rule", "path", "reason", "approved_by"} {
			if _, err := text(entry[field], owner, field); err != nil {
				return err
			}
		}
		if check, set := entry["check"]; set {
			if _, err := text(check, owner, "check"); err != nil {
				return err
			}
		}
		expires, err := text(entry["expires"], owner, "expires")
		if err != nil {
			return err
		}
		if err := expiry(expires, owner); err != nil {
			return err
		}
	}
	return nil
}

func expiry(expires, owner string) error {
	day, err := time.Parse("2006-01-02", expires)
	if err != nil || len(expires) != len("2006-01-02") {
		return fail("%s: expires must be a YYYY-MM-DD date", owner)
	}
	if day.Before(today()) {
		return fail("%s: expired on %s; fix the finding or renew it with the owner", owner, expires)
	}
	return nil
}

func today() time.Time {
	now := time.Now().UTC()
	return time.Date(now.Year(), now.Month(), now.Day(), 0, 0, 0, 0, time.UTC)
}

func patterns(proofs table) map[string]bool {
	found := map[string]bool{}
	for _, item := range list(proofs["claim"]) {
		claim, ok := item.(table)
		if !ok {
			continue
		}
		for _, rule := range list(claim["rules"]) {
			if name, ok := rule.(string); ok {
				found[name] = true
			}
		}
	}
	return found
}

func excepted(items []any, rule, relative string, now time.Time) bool {
	for _, item := range items {
		entry, ok := item.(table)
		if !ok || entry["rule"] != rule || entry["check"] != "claim" {
			continue
		}
		pattern, ok := entry["path"].(string)
		if !ok || !matches(relative, pattern) {
			continue
		}
		expires, ok := entry["expires"].(string)
		if !ok {
			continue
		}
		day, err := time.Parse("2006-01-02", expires)
		if err == nil && !day.Before(now) {
			return true
		}
	}
	return false
}

func baseErrors(root, proofsPath string, proofs table, base string) ([]string, error) {
	absolute, absErr := filepath.Abs(proofsPath)
	parent, parentErr := filepath.EvalSymlinks(filepath.Dir(absolute))
	resolved, fileErr := filepath.EvalSymlinks(absolute)
	if absErr != nil || parentErr != nil || fileErr != nil {
		return nil, fail("base: proofs file is outside the root")
	}
	// The base path keeps the proofs file's own name, so a symlinked proofs.toml is read as proofs.toml at the commit.
	relative, logicalInside := relativeInside(root, filepath.Join(parent, filepath.Base(absolute)))
	_, resolvedInside := relativeInside(root, resolved)
	if !logicalInside || !resolvedInside {
		return nil, fail("base: proofs file is outside the root")
	}
	relative = filepath.ToSlash(relative)
	commit, err := run([]string{"git", "cat-file", "-e", base + "^{commit}"}, root, "base", 30*time.Second)
	if err != nil {
		return nil, err
	}
	if commit.code != 0 {
		return nil, fail("base: commit not found: %s", base)
	}
	object, err := run([]string{"git", "cat-file", "-e", base + ":" + relative}, root, "base", 30*time.Second)
	if err != nil {
		return nil, err
	}
	if object.code != 0 {
		return nil, nil
	}
	shown, err := run([]string{"git", "show", base + ":" + relative}, root, "base", 30*time.Second)
	if err != nil {
		return nil, err
	}
	var raw map[string]any
	if _, err := toml.Decode(shown.stdout, &raw); err != nil {
		return nil, fail("base: cannot read proofs file: %v", err)
	}
	before, _ := normalised(raw).(table)
	excluded := map[string]bool{}
	for _, item := range list(proofs["not_applicable"]) {
		if entry, ok := item.(table); ok {
			if rule, ok := entry["rule"].(string); ok {
				excluded[rule] = true
			}
		}
	}
	current := patterns(proofs)
	now := today()
	var removed []string
	for rule := range patterns(before) {
		if !current[rule] && !excluded[rule] {
			removed = append(removed, rule)
		}
	}
	sort.Strings(removed)
	var errs []string
	for _, rule := range removed {
		if !excepted(list(proofs["exception"]), rule, relative, now) {
			errs = append(errs, rule+": claim removed since base")
		}
	}
	return errs, nil
}
