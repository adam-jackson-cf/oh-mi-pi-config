package placeholder_test

import (
	"slices"
	"testing"

	"proofschecks/internal/fixture"
	"proofschecks/placeholder"
)

func TestPlaceholderBodiesAreReported(t *testing.T) {
	got := fixture.Diagnostics(t, placeholder.Analyzer, "testdata/shop", "shop")
	want := []string{
		`shop.go:6: CODE.no-placeholder-bodies: Charge has a placeholder body (panic("not implemented")); implement it or delete the declaration`,
		`shop.go:20: CODE.no-placeholder-bodies: function literal has a placeholder body (panic("TODO")); implement it or delete the declaration`,
	}
	if !slices.Equal(got, want) {
		t.Fatalf("diagnostics:\n%q\nwant:\n%q", got, want)
	}
}
