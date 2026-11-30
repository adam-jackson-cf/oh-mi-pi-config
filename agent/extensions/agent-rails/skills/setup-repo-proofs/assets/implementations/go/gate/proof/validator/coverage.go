package main

import (
	"fmt"
	"sort"
)

type owner struct {
	pattern   string
	claim     *claim
	exclusion *exclusion
}

func rows(catalog table) (map[string]table, error) {
	version, _ := catalog["schema_version"].(float64)
	items, ok := catalog["rules"].([]any)
	if version != 1 || !ok {
		return nil, fail("invalid catalog schema")
	}
	found := map[string]table{}
	for _, item := range items {
		row, ok := item.(table)
		id, named := row["id"].(string)
		if !ok || !named {
			return nil, fail("invalid catalog rule")
		}
		if _, seen := found[id]; seen {
			return nil, fail("duplicate catalog rule: %s", id)
		}
		if _, known := evidencePoints[evidenceKind(row)]; !known && evidenceKind(row) != "host_query" {
			return nil, fail("%s: unknown evidence kind", id)
		}
		found[id] = row
	}
	if len(found) == 0 {
		return nil, fail("empty catalog rule set")
	}
	return found, nil
}

func evidenceKind(row table) string {
	if kind, ok := row["evidence_kind"].(string); ok {
		return kind
	}
	return fmt.Sprint(row["evidence_kind"])
}

func coverage(catalog table, claims []*claim, exclusions []*exclusion) ([]string, error) {
	rowsByID, err := rows(catalog)
	if err != nil {
		return nil, err
	}
	owners := ownersOf(claims, exclusions)
	ids := make([]string, 0, len(rowsByID))
	for id := range rowsByID {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	errors := unknownPatterns(owners, ids)
	for _, id := range ids {
		errors = append(errors, covered(id, rowsByID[id], owners)...)
	}
	return errors, nil
}

func ownersOf(claims []*claim, exclusions []*exclusion) []owner {
	var owners []owner
	for _, entry := range claims {
		for _, rule := range entry.rules {
			owners = append(owners, owner{pattern: rule, claim: entry})
		}
	}
	for _, entry := range exclusions {
		owners = append(owners, owner{pattern: entry.rule, exclusion: entry})
	}
	return owners
}

func unknownPatterns(owners []owner, ids []string) []string {
	patterns := map[string]bool{}
	for _, item := range owners {
		patterns[item.pattern] = true
	}
	var sortedPatterns []string
	for pattern := range patterns {
		sortedPatterns = append(sortedPatterns, pattern)
	}
	sort.Strings(sortedPatterns)
	var errors []string
	for _, pattern := range sortedPatterns {
		known := false
		for _, id := range ids {
			known = known || matches(id, pattern)
		}
		if !known {
			errors = append(errors, "unknown rule pattern: "+pattern)
		}
	}
	return errors
}

func covered(id string, row table, owners []owner) []string {
	var found []owner
	for _, item := range owners {
		if matches(id, item.pattern) {
			found = append(found, item)
		}
	}
	switch {
	case len(found) == 0:
		return []string{"missing rule: " + id}
	case len(found) > 1:
		return []string{"rule covered more than once: " + id}
	}
	match := found[0]
	if match.claim != nil && match.claim.broken {
		return nil
	}
	var problems []string
	if problem := fit(id, row, match); problem != "" {
		problems = append(problems, problem)
	}
	return append(problems, ruleCanary(id, row, match)...)
}

func ruleCanary(id string, row table, match owner) []string {
	if match.claim == nil || match.claim.isHost || row["kind"] != "bespoke" {
		return nil
	}
	for _, item := range match.claim.canary {
		canary, _ := item.(table)
		if canary["rule"] == id {
			return nil
		}
	}
	return []string{fmt.Sprintf("%s: claim %s has no canary for this rule", id, match.claim.id)}
}

func fit(id string, row table, match owner) string {
	if match.exclusion != nil {
		if row["applicability"] != "conditional" {
			return id + ": always-applicable rule cannot be excluded"
		}
		return ""
	}
	kind := evidenceKind(row)
	if kind == "host_query" {
		if match.claim.isHost {
			return ""
		}
		return fmt.Sprintf("%s: claim %s lacks a host query", id, match.claim.id)
	}
	point := evidencePoints[kind]
	for _, item := range match.claim.points {
		if item["point"] == point {
			return ""
		}
	}
	return fmt.Sprintf("%s: claim %s lacks a %s enforcement point", id, match.claim.id, point)
}
