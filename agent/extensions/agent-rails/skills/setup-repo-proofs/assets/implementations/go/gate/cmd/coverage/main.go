package main

import (
	"os"

	"gate/testevidence/coverage"
)

func main() {
	os.Exit(coverage.Run(os.Args[1:], os.Stdout, os.Stderr))
}
