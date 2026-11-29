package main

import (
	"golang.org/x/tools/go/analysis/multichecker"

	"proofschecks/placeholder"
	"proofschecks/productmocks"
)

func main() {
	multichecker.Main(placeholder.Analyzer, productmocks.Analyzer)
}
