package coverage

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/BurntSushi/toml"
	"gopkg.in/yaml.v3"
)

const (
	floorRule           = "TEST.coverage-floor"
	ratchetRule         = "TEST.coverage-ratchet"
	testcoverageFile    = ".testcoverage.yml"
	proofsFile          = "proofs.toml"
	minimumFloorPercent = 95
	gitTimeout          = time.Minute
	usage               = "usage:\n  coverage floor --repo-root <dir> [--report <file>]\n  coverage ratchet --repo-root <dir> --base <commit>\n"
)

var (
	coverIgnore = regexp.MustCompile(`//\s*coverage-ignore`)
	hunkHeader  = regexp.MustCompile(`^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@`)
)

type finding struct {
	file    string
	line    int
	rule    string
	problem string
	fix     string
}

type exception struct {
	Rule    string `toml:"rule"`
	Path    string `toml:"path"`
	Expires string `toml:"expires"`
	Check   string `toml:"check"`
}

type proofsDocument struct {
	Coverage  *coverageTable `toml:"coverage"`
	Exception []exception    `toml:"exception"`
}

type coverageTable struct {
	Floor any `toml:"floor"`
}

type testcoverageDocument struct {
	Threshold struct {
		Total any `yaml:"total"`
	} `yaml:"threshold"`
}

type floor struct {
	file     string
	declared bool
	value    float64
	ok       bool
	problem  string
}

type reader func(name string) ([]byte, bool, error)

type addedLine struct {
	file string
	line int
	text string
}

type block struct {
	statements int
	covered    bool
}

func Run(args []string, stdout, stderr io.Writer) int {
	if len(args) == 0 {
		fmt.Fprint(stderr, usage)
		return 2
	}
	var (
		found []finding
		err   error
	)
	switch args[0] {
	case "floor":
		found, err = floorCommand(args[1:], stderr)
	case "ratchet":
		found, err = ratchetCommand(args[1:], stderr)
	default:
		fmt.Fprintf(stderr, "coverage: unknown command %q\n%s", args[0], usage)
		return 2
	}
	if err != nil {
		fmt.Fprintf(stderr, "coverage: %v\n", err)
		return 2
	}
	for _, item := range found {
		fmt.Fprintf(stdout, "%s:%d: %s: %s; %s\n", item.file, item.line, item.rule, item.problem, item.fix)
	}
	if len(found) > 0 {
		return 1
	}
	return 0
}

func floorCommand(args []string, stderr io.Writer) ([]finding, error) {
	flags := flag.NewFlagSet("floor", flag.ContinueOnError)
	flags.SetOutput(stderr)
	root := flags.String("repo-root", ".", "repository root")
	report := flags.String("report", "", "go test -coverprofile report")
	if err := flags.Parse(args); err != nil {
		return nil, err
	}
	if flags.NArg() > 0 {
		return nil, fmt.Errorf("unexpected argument %q", flags.Arg(0))
	}
	return floorFindings(*root, *report)
}

func ratchetCommand(args []string, stderr io.Writer) ([]finding, error) {
	flags := flag.NewFlagSet("ratchet", flag.ContinueOnError)
	flags.SetOutput(stderr)
	root := flags.String("repo-root", ".", "repository root")
	base := flags.String("base", "", "base commit")
	if err := flags.Parse(args); err != nil {
		return nil, err
	}
	if flags.NArg() > 0 {
		return nil, fmt.Errorf("unexpected argument %q", flags.Arg(0))
	}
	if *base == "" {
		return nil, errors.New("--base is required")
	}
	return ratchetFindings(*root, *base)
}

func floorFindings(root, report string) ([]finding, error) {
	read := diskReader(root)
	exceptions, err := exceptionsOf(read)
	if err != nil {
		return nil, err
	}
	resolved, err := resolveFloor(read)
	if err != nil {
		return nil, err
	}
	if !resolved.declared {
		return []finding{{file: testcoverageFile, line: 1, rule: floorRule, problem: "no coverage floor is set", fix: fmt.Sprintf("set threshold.total in .testcoverage.yml to %d or more", minimumFloorPercent)}}, nil
	}
	if resolved.problem != "" {
		return []finding{{file: resolved.file, line: 1, rule: floorRule, problem: resolved.problem, fix: "keep exactly one numeric coverage floor"}}, nil
	}
	var found []finding
	if resolved.value < minimumFloorPercent && !excepted(exceptions, floorRule, "minimum", resolved.file) {
		found = append(found, finding{file: resolved.file, line: 1, rule: floorRule, problem: fmt.Sprintf("coverage floor %v is below the minimum %d", resolved.value, minimumFloorPercent), fix: fmt.Sprintf("raise the floor to %d or add a dated minimum exception to proofs.toml", minimumFloorPercent)})
	}
	if resolved.file != proofsFile {
		return found, nil
	}
	return append(found, reportFindings(root, report, resolved.value)...), nil
}

func reportFindings(root, report string, floorValue float64) []finding {
	if report == "" {
		return []finding{{file: proofsFile, line: 1, rule: floorRule, problem: "no coverage report to check the [coverage] floor against", fix: "pass --report with the go test -coverprofile output"}}
	}
	data, err := os.ReadFile(resolvePath(root, report))
	if errors.Is(err, fs.ErrNotExist) {
		return []finding{{file: report, line: 1, rule: floorRule, problem: "coverage report is missing", fix: fmt.Sprintf("run go test -coverprofile=%s ./... before the check", report)}}
	}
	if err != nil {
		return []finding{unreadableReport(report, err)}
	}
	covered, total, err := parseProfile(data)
	if err != nil {
		return []finding{unreadableReport(report, err)}
	}
	percent := float64(covered) * 100 / float64(total)
	if percent >= floorValue {
		return nil
	}
	return []finding{{file: report, line: 1, rule: floorRule, problem: fmt.Sprintf("total coverage %.2f%% is below the floor %v%%", percent, floorValue), fix: "add tests until the report meets the floor"}}
}

func unreadableReport(report string, err error) finding {
	return finding{file: report, line: 1, rule: floorRule, problem: fmt.Sprintf("coverage report cannot be read: %v", err), fix: "regenerate it with go test -coverprofile"}
}

func parseProfile(data []byte) (int, int, error) {
	lines := strings.Split(string(data), "\n")
	if !strings.HasPrefix(lines[0], "mode:") {
		return 0, 0, errors.New("first line is not a mode line")
	}
	blocks := map[string]block{}
	for _, line := range lines[1:] {
		if line == "" {
			continue
		}
		fields := strings.Fields(line)
		if len(fields) != 3 {
			return 0, 0, fmt.Errorf("malformed block %q", line)
		}
		statements, err := strconv.Atoi(fields[1])
		if err != nil {
			return 0, 0, fmt.Errorf("malformed block %q", line)
		}
		count, err := strconv.Atoi(fields[2])
		if err != nil {
			return 0, 0, fmt.Errorf("malformed block %q", line)
		}
		entry := blocks[fields[0]]
		entry.statements = statements
		entry.covered = entry.covered || count > 0
		blocks[fields[0]] = entry
	}
	covered, total := 0, 0
	for _, entry := range blocks {
		total += entry.statements
		if entry.covered {
			covered += entry.statements
		}
	}
	if total == 0 {
		return 0, 0, errors.New("no statements")
	}
	return covered, total, nil
}

func ratchetFindings(root, base string) ([]finding, error) {
	if _, err := git(root, "rev-parse", "--verify", "--quiet", base+"^{commit}"); err != nil {
		return nil, fmt.Errorf("base %q is not a commit", base)
	}
	head := diskReader(root)
	before := baseReader(root, base)
	exceptions, err := exceptionsOf(head)
	if err != nil {
		return nil, err
	}
	added, err := addedLines(root, base)
	if err != nil {
		return nil, err
	}
	var found []finding
	for _, item := range added {
		if strings.HasSuffix(item.file, ".go") && coverIgnore.MatchString(item.text) && !excepted(exceptions, ratchetRule, "pragma", item.file) {
			found = append(found, finding{file: item.file, line: item.line, rule: ratchetRule, problem: "coverage-ignore pragma added", fix: "cover the code with a test, or ask the owner for a dated pragma exception"})
		}
	}
	lowered, err := ratchetFloor(before, head, exceptions)
	if err != nil {
		return nil, err
	}
	excluded, err := ratchetExclusion(before, head, exceptions)
	if err != nil {
		return nil, err
	}
	return append(append(found, lowered...), excluded...), nil
}

func ratchetFloor(before, after reader, exceptions []exception) ([]finding, error) {
	was, err := resolveFloor(before)
	if err != nil {
		return nil, err
	}
	now, err := resolveFloor(after)
	if err != nil {
		return nil, err
	}
	if !was.ok {
		return nil, nil
	}
	problem, file := "", now.file
	switch {
	case !now.ok:
		problem, file = fmt.Sprintf("coverage floor %v is removed or is no longer a single number", was.value), was.file
	case now.value < was.value:
		problem = fmt.Sprintf("coverage floor lowered from %v to %v", was.value, now.value)
	}
	if problem == "" || excepted(exceptions, ratchetRule, "floor", was.file, now.file) {
		return nil, nil
	}
	return []finding{{file: file, line: 1, rule: ratchetRule, problem: problem, fix: "restore the floor, or ask the owner for a dated floor exception"}}, nil
}

func ratchetExclusion(before, after reader, exceptions []exception) ([]finding, error) {
	was, err := exclusions(before)
	if err != nil {
		return nil, err
	}
	now, err := exclusions(after)
	if err != nil {
		return nil, err
	}
	if was == now || excepted(exceptions, ratchetRule, "exclusion", testcoverageFile) {
		return nil, nil
	}
	return []finding{{file: testcoverageFile, line: 1, rule: ratchetRule, problem: "exclude settings changed", fix: "restore the previous exclude settings, or ask the owner for a dated exclusion exception"}}, nil
}

func resolveFloor(read reader) (floor, error) {
	data, _, err := read(testcoverageFile)
	if err != nil {
		return floor{}, err
	}
	var configured testcoverageDocument
	if err := yaml.Unmarshal(data, &configured); err != nil {
		return floor{}, fmt.Errorf("%s: %w", testcoverageFile, err)
	}
	proofs, err := proofsOf(read)
	if err != nil {
		return floor{}, err
	}
	inYAML := configured.Threshold.Total != nil
	inProofs := proofs.Coverage != nil && proofs.Coverage.Floor != nil
	switch {
	case inYAML && inProofs:
		return floor{file: proofsFile, declared: true, problem: "coverage floor is set in both .testcoverage.yml and proofs.toml"}, nil
	case inYAML:
		return numericFloor(testcoverageFile, configured.Threshold.Total), nil
	case inProofs:
		return numericFloor(proofsFile, proofs.Coverage.Floor), nil
	}
	return floor{file: testcoverageFile}, nil
}

func numericFloor(file string, value any) floor {
	number, ok := numeric(value)
	if !ok {
		return floor{file: file, declared: true, problem: "coverage floor is not a number"}
	}
	return floor{file: file, declared: true, value: number, ok: true}
}

func numeric(value any) (float64, bool) {
	switch number := value.(type) {
	case int:
		return float64(number), true
	case int64:
		return float64(number), true
	case float64:
		return number, true
	}
	return 0, false
}

func exclusions(read reader) (string, error) {
	data, _, err := read(testcoverageFile)
	if err != nil {
		return "", err
	}
	var document map[string]any
	if err := yaml.Unmarshal(data, &document); err != nil {
		return "", fmt.Errorf("%s: %w", testcoverageFile, err)
	}
	encoded, err := json.Marshal(normalise(document["exclude"]))
	return string(encoded), err
}

func normalise(value any) any {
	switch typed := value.(type) {
	case map[string]any:
		kept := map[string]any{}
		for key, item := range typed {
			if normalised := normalise(item); normalised != nil {
				kept[key] = normalised
			}
		}
		if len(kept) == 0 {
			return nil
		}
		return kept
	case []any:
		var kept []any
		for _, item := range typed {
			if normalised := normalise(item); normalised != nil {
				kept = append(kept, normalised)
			}
		}
		return kept
	}
	return value
}

func exceptionsOf(read reader) ([]exception, error) {
	document, err := proofsOf(read)
	return document.Exception, err
}

func proofsOf(read reader) (proofsDocument, error) {
	data, _, err := read(proofsFile)
	if err != nil {
		return proofsDocument{}, err
	}
	var document proofsDocument
	if _, err := toml.Decode(string(data), &document); err != nil {
		return proofsDocument{}, fmt.Errorf("%s: %w", proofsFile, err)
	}
	return document, nil
}

func excepted(exceptions []exception, rule, check string, files ...string) bool {
	now := time.Now().UTC()
	today := time.Date(now.Year(), now.Month(), now.Day(), 0, 0, 0, 0, time.UTC)
	for _, entry := range exceptions {
		expires, err := time.Parse(time.DateOnly, entry.Expires)
		if entry.Rule != rule || (entry.Check != "" && entry.Check != check) || err != nil || expires.Before(today) {
			continue
		}
		for _, file := range files {
			if matches(entry.Path, file) {
				return true
			}
		}
	}
	return false
}

func matches(pattern, name string) bool {
	compiled, err := regexp.Compile("(?s)^" + globSource(pattern) + "$")
	return err == nil && compiled.MatchString(name)
}

func globSource(pattern string) string {
	var expression strings.Builder
	for index := 0; index < len(pattern); index++ {
		switch pattern[index] {
		case '*':
			expression.WriteString(".*")
		case '?':
			expression.WriteString(".")
		case '[':
			end := classEnd(pattern, index)
			if end == -1 {
				expression.WriteString(`\[`)
				continue
			}
			expression.WriteString(classSource(pattern[index+1 : end]))
			index = end
		default:
			_, size := utf8.DecodeRuneInString(pattern[index:])
			expression.WriteString(regexp.QuoteMeta(pattern[index : index+size]))
			index += size - 1
		}
	}
	return expression.String()
}

func classEnd(pattern string, start int) int {
	index := start + 1
	if index < len(pattern) && pattern[index] == '!' {
		index++
	}
	if index < len(pattern) && pattern[index] == ']' {
		index++
	}
	end := strings.IndexByte(pattern[index:], ']')
	if end == -1 {
		return -1
	}
	return index + end
}

func classSource(body string) string {
	members := strings.NewReplacer(`\`, `\\`, "[", `\[`, "]", `\]`, "^", `\^`)
	if strings.HasPrefix(body, "!") {
		return "[^" + members.Replace(body[1:]) + "]"
	}
	return "[" + members.Replace(body) + "]"
}

func addedLines(root, base string) ([]addedLine, error) {
	diff, err := git(root, "-c", "core.quotePath=false", "diff", "-U0", "-M", "--no-prefix", "--no-color", "--no-ext-diff", "--relative", base, "--", ".")
	if err != nil {
		return nil, err
	}
	added := parseDiff(diff)
	names, err := git(root, "ls-files", "--others", "--exclude-standard", "-z")
	if err != nil {
		return nil, err
	}
	for _, name := range strings.Split(string(names), "\x00") {
		if name == "" {
			continue
		}
		data, err := os.ReadFile(filepath.Join(root, name))
		if err != nil {
			return nil, err
		}
		for index, text := range strings.Split(string(data), "\n") {
			added = append(added, addedLine{file: name, line: index + 1, text: text})
		}
	}
	return added, nil
}

func parseDiff(diff []byte) []addedLine {
	var added []addedLine
	var file string
	var oldLeft, newLeft, line int
	for _, text := range strings.Split(string(diff), "\n") {
		if oldLeft == 0 && newLeft == 0 {
			switch {
			case strings.HasPrefix(text, "+++ "):
				file = strings.TrimSuffix(strings.TrimPrefix(text, "+++ "), "\t")
				if file == "/dev/null" {
					file = ""
				}
			case hunkHeader.MatchString(text):
				match := hunkHeader.FindStringSubmatch(text)
				oldLeft, newLeft = span(match[1]), span(match[3])
				line, _ = strconv.Atoi(match[2])
			}
			continue
		}
		switch {
		case strings.HasPrefix(text, "-"):
			oldLeft--
		case strings.HasPrefix(text, "+"):
			added = append(added, addedLine{file: file, line: line, text: text[1:]})
			line++
			newLeft--
		}
	}
	return added
}

func span(count string) int {
	if count == "" {
		return 1
	}
	number, _ := strconv.Atoi(count)
	return number
}

func diskReader(root string) reader {
	return func(name string) ([]byte, bool, error) {
		data, err := os.ReadFile(filepath.Join(root, name))
		if errors.Is(err, fs.ErrNotExist) {
			return nil, false, nil
		}
		if err != nil {
			return nil, false, err
		}
		return data, true, nil
	}
}

func baseReader(root, base string) reader {
	return func(name string) ([]byte, bool, error) {
		listing, err := git(root, "ls-tree", "-z", base, "--", name)
		if err != nil {
			return nil, false, err
		}
		if len(listing) == 0 {
			return nil, false, nil
		}
		header, _, _ := bytes.Cut(listing, []byte("\t"))
		fields := strings.Fields(string(header))
		if len(fields) != 3 || fields[1] != "blob" {
			return nil, false, fmt.Errorf("%s in %s is not a file", name, base)
		}
		data, err := git(root, "cat-file", "blob", fields[2])
		if err != nil {
			return nil, false, err
		}
		return data, true, nil
	}
}

func resolvePath(root, name string) string {
	if filepath.IsAbs(name) {
		return name
	}
	return filepath.Join(root, name)
}

func git(root string, args ...string) ([]byte, error) {
	ctx, cancel := context.WithTimeout(context.Background(), gitTimeout)
	defer cancel()
	command := exec.CommandContext(ctx, "git", append([]string{"-C", root}, args...)...)
	command.Env = withoutGitEnv(os.Environ())
	var stdout, stderr bytes.Buffer
	command.Stdout = &stdout
	command.Stderr = &stderr
	if err := command.Run(); err != nil {
		return nil, fmt.Errorf("git %s: %v: %s", strings.Join(args, " "), err, strings.TrimSpace(stderr.String()))
	}
	return stdout.Bytes(), nil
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
