// Command proofsvalidator fails when a repository's proofs.toml claims are not enforced and proven.
//
// It is a port of the proofs validator; its behaviour is the shipped-validator contract, and the
// conformance cases prove it.
package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"github.com/BurntSushi/toml"
)

const usage = `Usage: proofsvalidator --root <repo> [--proofs <file>] [--catalog <catalogue.json>] [--structure-only] [--live-host-query]

Reads proofs.toml (default <root>/proofs.toml) and the repo files it names. Exit 0 prints proofs PASS,
PASS_WITH_APPROVED_EXCLUSIONS or STRUCTURE_ONLY; exit 1 prints every error as "proofs FAIL: <error>";
exit 2: the root is missing or the arguments are invalid.
`

func main() {
	os.Exit(execute(os.Args[1:], os.Stdout, os.Stderr))
}

type options struct {
	root, proofs, catalog string
	structureOnly, live   bool
}

type printer struct {
	w   io.Writer
	err error
}

func (p *printer) printf(format string, args ...any) {
	if _, err := fmt.Fprintf(p.w, format, args...); err != nil && p.err == nil {
		p.err = err
	}
}

func execute(args []string, stdout, stderr io.Writer) int {
	out := &printer{w: stdout}
	code := check(args, out, &printer{w: stderr})
	if out.err != nil && code == 0 {
		return 1
	}
	return code
}

func check(args []string, out, errOut *printer) int {
	opts, ok := parse(args, errOut)
	if !ok {
		errOut.printf("%s", usage)
		return 2
	}
	resolved, err := filepath.EvalSymlinks(opts.root)
	if err != nil || !isDir(resolved) {
		errOut.printf("proofs FAIL: target root is missing\n")
		return 2
	}
	resolved, _ = filepath.Abs(resolved)
	if opts.proofs == "" {
		opts.proofs = filepath.Join(resolved, "proofs.toml")
	}
	proofs, catalog, err := load(opts.proofs, opts.catalog)
	if err != nil {
		return failed(errOut, []string{err.Error()})
	}
	errors, unqueried := validate(resolved, proofs, catalog, !opts.structureOnly, opts.live)
	if len(errors) > 0 {
		return failed(errOut, errors)
	}
	report(out, proofs, unqueried, opts.structureOnly)
	return 0
}

func parse(args []string, errOut *printer) (options, bool) {
	var opts options
	flags := flag.NewFlagSet("proofsvalidator", flag.ContinueOnError)
	flags.SetOutput(errOut.w)
	flags.Usage = func() { errOut.printf("%s", usage) }
	flags.StringVar(&opts.root, "root", "", "the repository root")
	flags.StringVar(&opts.proofs, "proofs", "", "default: <root>/proofs.toml")
	flags.StringVar(&opts.catalog, "catalog", "", "prove catalogue coverage (skill runs)")
	flags.BoolVar(&opts.structureOnly, "structure-only", false, "check fields and paths without running canaries")
	flags.BoolVar(&opts.live, "live-host-query", false, "run host claims and host command-evidence exclusions live")
	err := flags.Parse(args)
	return opts, err == nil && opts.root != "" && flags.NArg() == 0
}

func failed(errOut *printer, errors []string) int {
	for _, item := range errors {
		errOut.printf("proofs FAIL: %s\n", item)
	}
	return 1
}

func report(out *printer, proofs table, unqueried []string, structureOnly bool) {
	if len(unqueried) > 0 {
		out.printf("proofs HOST_NOT_QUERIED: %s\n", strings.Join(unqueried, ", "))
	}
	exclusions := size(proofs["not_applicable"])
	outcome := "PASS"
	switch {
	case structureOnly:
		outcome = "STRUCTURE_ONLY"
	case exclusions > 0:
		outcome = "PASS_WITH_APPROVED_EXCLUSIONS"
	}
	out.printf("proofs %s: %d claims, %d exclusions\n", outcome, size(proofs["claim"]), exclusions)
}

func size(value any) int {
	switch found := value.(type) {
	case []any:
		return len(found)
	}
	return 0
}

func load(proofsPath, catalogPath string) (table, table, error) {
	var raw map[string]any
	if _, err := toml.DecodeFile(proofsPath, &raw); err != nil {
		return nil, nil, fail("cannot read proofs file: %s: %v", filepath.Base(proofsPath), err)
	}
	proofs, _ := normalised(raw).(table)
	if catalogPath == "" {
		return proofs, nil, nil
	}
	data, err := os.ReadFile(catalogPath)
	var catalog any
	if err != nil || json.Unmarshal(data, &catalog) != nil {
		return nil, nil, fail("cannot read catalog: %s", filepath.Base(catalogPath))
	}
	found, ok := catalog.(table)
	if !ok {
		return nil, nil, fail("expected JSON object: %s", filepath.Base(catalogPath))
	}
	return proofs, found, nil
}

// normalised turns the TOML decoder's typed arrays of tables into plain lists, as JSON decoding gives them.
func normalised(value any) any {
	switch found := value.(type) {
	case map[string]any:
		out := table{}
		for key, item := range found {
			out[key] = normalised(item)
		}
		return out
	case []map[string]any:
		out := make([]any, len(found))
		for i, item := range found {
			out[i] = normalised(item)
		}
		return out
	case []any:
		out := make([]any, len(found))
		for i, item := range found {
			out[i] = normalised(item)
		}
		return out
	}
	return value
}

func validate(root string, proofs, catalog table, run, live bool) ([]string, []string) {
	v := &validation{root: root, run: run, live: live, errors: shape(proofs)}
	claims := v.claims(proofs)
	hosts, statuses := v.enforcement(proofs, claims)
	for _, entry := range hosts {
		v.guard(v.checkHost(entry, statuses))
	}
	exclusions := v.exclusions(proofs)
	if value, present := proofs["exception"]; present {
		v.guard(exceptions(value))
	}
	if catalog != nil {
		found, err := coverage(catalog, claims, exclusions)
		v.guard(err)
		v.errors = append(v.errors, found...)
	}
	sort.Strings(v.errors)
	if live {
		return v.errors, nil
	}
	return v.errors, unqueried(hosts, exclusions)
}

func (v *validation) enforcement(proofs table, claims []*claim) ([]*claim, []string) {
	var hosts []*claim
	statusSet := map[string]bool{}
	hook := false
	for _, entry := range claims {
		if entry.isHost {
			hosts = append(hosts, entry)
		}
		for _, point := range entry.points {
			hook = hook || point["point"] == "hook"
			if point["point"] == "ci" {
				statusSet[point["status"].(string)] = true
			}
		}
	}
	if hook {
		v.guard(v.hooks(proofs))
	}
	if len(statusSet) > 0 && !selfChecked(claims) {
		v.errors = append(v.errors, "validator: no claim with a ci point covers "+selfCheck)
	}
	statuses := make([]string, 0, len(statusSet))
	for status := range statusSet {
		statuses = append(statuses, status)
	}
	sort.Strings(statuses)
	return hosts, statuses
}

func (v *validation) exclusions(proofs table) []*exclusion {
	entries, present := proofs["not_applicable"]
	if !present {
		return nil
	}
	if _, ok := entries.([]any); !ok {
		v.errors = append(v.errors, "not_applicable must be an array of tables ([[not_applicable]])")
	}
	var exclusions []*exclusion
	for index, item := range list(entries) {
		if found, err := v.exclusion(item, index); v.guard(err) {
			exclusions = append(exclusions, found)
		}
	}
	return exclusions
}

func unqueried(hosts []*claim, exclusions []*exclusion) []string {
	var names []string
	for _, entry := range hosts {
		names = append(names, entry.id)
	}
	for _, entry := range exclusions {
		if entry.host {
			names = append(names, "not_applicable:"+entry.rule)
		}
	}
	return names
}
