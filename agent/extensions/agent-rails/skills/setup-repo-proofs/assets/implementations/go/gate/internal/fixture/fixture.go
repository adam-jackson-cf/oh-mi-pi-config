package fixture

import (
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"go/types"
	"path/filepath"
	"testing"

	"golang.org/x/tools/go/analysis"
)

func Diagnostics(t *testing.T, analyzer *analysis.Analyzer, dir, pkgPath string) []string {
	t.Helper()
	names, err := filepath.Glob(filepath.Join(dir, "*.go"))
	if err != nil {
		t.Fatal(err)
	}
	if len(names) == 0 {
		t.Fatalf("%s holds no Go fixture files", dir)
	}
	fset := token.NewFileSet()
	files := make([]*ast.File, 0, len(names))
	for _, name := range names {
		parsed, err := parser.ParseFile(fset, name, nil, parser.SkipObjectResolution)
		if err != nil {
			t.Fatal(err)
		}
		files = append(files, parsed)
	}
	var found []string
	pass := &analysis.Pass{
		Analyzer: analyzer,
		Fset:     fset,
		Files:    files,
		Pkg:      types.NewPackage(pkgPath, files[0].Name.Name),
		Report: func(diagnostic analysis.Diagnostic) {
			position := fset.Position(diagnostic.Pos)
			found = append(found, fmt.Sprintf("%s:%d: %s", filepath.Base(position.Filename), position.Line, diagnostic.Message))
		},
	}
	if _, err := analyzer.Run(pass); err != nil {
		t.Fatal(err)
	}
	return found
}
