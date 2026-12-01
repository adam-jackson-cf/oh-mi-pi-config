package main

import (
	"fmt"
	"os"

	"gate/testevidence/testreport"
)

func main() {
	if err := testreport.Convert(os.Stdin, os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, "testreport:", err)
		os.Exit(2)
	}
}
