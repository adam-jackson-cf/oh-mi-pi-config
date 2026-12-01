package pkg

func Total(values []int) int {
	sum := 0
	for _, value := range values {
		sum += value
	}
	return sum
}

func Ignored() int {
	return 1 // coverage-ignore
}
