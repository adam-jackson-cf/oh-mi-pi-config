package productmocks_test

import (
	"slices"
	"testing"

	"proofschecks/internal/fixture"
	"proofschecks/productmocks"
)

const mockImport = "CODE.no-product-mocks: product code imports mock package github.com/stretchr/testify/mock; " +
	"move the mock into a _test.go file or a declared support package"

func TestProductCodeMayNotImportMocks(t *testing.T) {
	got := fixture.Diagnostics(t, productmocks.Analyzer, "testdata/shop", "shop")
	if want := []string{"shop.go:3: " + mockImport}; !slices.Equal(got, want) {
		t.Fatalf("diagnostics:\n%q\nwant:\n%q", got, want)
	}
}

func TestUndeclaredSupportPackagesMayNotImportMocks(t *testing.T) {
	got := fixture.Diagnostics(t, productmocks.Analyzer, "testdata/shop/testsupport", "shop/testsupport")
	if want := []string{"fake.go:3: " + mockImport}; !slices.Equal(got, want) {
		t.Fatalf("diagnostics:\n%q\nwant:\n%q", got, want)
	}
}

func TestDeclaredSupportPackagesMayImportMocks(t *testing.T) {
	if err := productmocks.Analyzer.Flags.Set("support", "shop/testsupport"); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if err := productmocks.Analyzer.Flags.Set("support", ""); err != nil {
			t.Error(err)
		}
	})
	if got := fixture.Diagnostics(t, productmocks.Analyzer, "testdata/shop/testsupport", "shop/testsupport"); len(got) != 0 {
		t.Fatalf("a declared support package was reported:\n%q", got)
	}
}
