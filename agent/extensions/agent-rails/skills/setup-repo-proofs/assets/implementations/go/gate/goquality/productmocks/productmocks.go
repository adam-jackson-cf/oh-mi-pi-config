package productmocks

import (
	"strconv"
	"strings"

	"golang.org/x/tools/go/analysis"
)

const rule = "CODE.no-product-mocks"

var mockModules = []string{
	"github.com/golang/mock",
	"go.uber.org/mock",
	"github.com/stretchr/testify/mock",
	"github.com/vektra/mockery",
	"github.com/gojuno/minimock",
	"github.com/maxbrunsfeld/counterfeiter",
}

var support string

var Analyzer = &analysis.Analyzer{
	Name: "productmocks",
	Doc:  rule + ": product code imports a mock library",
	Run:  run,
}

func init() {
	Analyzer.Flags.StringVar(&support, "support", "", "comma-separated import-path prefixes of the declared test support packages")
}

func run(pass *analysis.Pass) (any, error) {
	if supported(pass.Pkg.Path()) {
		return nil, nil
	}
	for _, file := range pass.Files {
		if strings.HasSuffix(pass.Fset.File(file.Pos()).Name(), "_test.go") {
			continue
		}
		for _, spec := range file.Imports {
			path, err := strconv.Unquote(spec.Path.Value)
			if err == nil && isMock(path) {
				pass.Reportf(spec.Pos(), "%s: product code imports mock package %s; move the mock into a _test.go file or a declared support package", rule, path)
			}
		}
	}
	return nil, nil
}

func isMock(path string) bool {
	for _, module := range mockModules {
		if path == module || strings.HasPrefix(path, module+"/") {
			return true
		}
	}
	return false
}

func supported(pkg string) bool {
	for _, prefix := range strings.Split(support, ",") {
		if prefix != "" && (pkg == prefix || strings.HasPrefix(pkg, prefix+"/")) {
			return true
		}
	}
	return false
}
