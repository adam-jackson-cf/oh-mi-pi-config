package placeholder

import (
	"go/ast"
	"go/token"
	"regexp"
	"strconv"
	"strings"

	"golang.org/x/tools/go/analysis"
)

const rule = "CODE.no-placeholder-bodies"

var placeholderText = regexp.MustCompile(`(?i)\b(todo|tbd|not (yet )?implemented|unimplemented|implement me)\b`)

var Analyzer = &analysis.Analyzer{
	Name: "placeholder",
	Doc:  rule + ": a function whose whole body is a panic with placeholder text",
	Run:  run,
}

func run(pass *analysis.Pass) (any, error) {
	for _, file := range pass.Files {
		if strings.HasSuffix(pass.Fset.File(file.Pos()).Name(), "_test.go") {
			continue
		}
		ast.Inspect(file, func(node ast.Node) bool {
			switch found := node.(type) {
			case *ast.FuncDecl:
				report(pass, found.Body, found.Name.Name)
			case *ast.FuncLit:
				report(pass, found.Body, "function literal")
			}
			return true
		})
	}
	return nil, nil
}

func report(pass *analysis.Pass, body *ast.BlockStmt, name string) {
	call, ok := soleCall(body)
	if !ok {
		return
	}
	message, ok := placeholderMessage(call)
	if !ok {
		return
	}
	pass.Reportf(call.Pos(), "%s: %s has a placeholder body (panic(%q)); implement it or delete the declaration", rule, name, message)
}

func soleCall(body *ast.BlockStmt) (*ast.CallExpr, bool) {
	if body == nil || len(body.List) != 1 {
		return nil, false
	}
	statement, ok := body.List[0].(*ast.ExprStmt)
	if !ok {
		return nil, false
	}
	call, ok := statement.X.(*ast.CallExpr)
	return call, ok
}

func placeholderMessage(call *ast.CallExpr) (string, bool) {
	if callee, ok := call.Fun.(*ast.Ident); !ok || callee.Name != "panic" || len(call.Args) != 1 {
		return "", false
	}
	literal, ok := call.Args[0].(*ast.BasicLit)
	if !ok || literal.Kind != token.STRING {
		return "", false
	}
	message, err := strconv.Unquote(literal.Value)
	if err != nil || !placeholderText.MatchString(message) {
		return "", false
	}
	return message, true
}
