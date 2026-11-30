package main

import (
	"golang.org/x/tools/go/analysis/multichecker"

	"gate/goquality/placeholder"
	"gate/goquality/productmocks"
)

func main() {
	multichecker.Main(placeholder.Analyzer, productmocks.Analyzer)
}
