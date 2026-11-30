package testreport

import (
	"bufio"
	"encoding/json"
	"encoding/xml"
	"fmt"
	"io"
	"regexp"
	"strings"
)

type event struct {
	Action  string
	Package string
	Test    string
	Elapsed float64
	Output  string
}

type result struct {
	name    string
	action  string
	elapsed float64
	output  strings.Builder
}

type suite struct {
	name    string
	tests   []*result
	byName  map[string]*result
	output  strings.Builder
	action  string
	elapsed float64
}

type failure struct {
	Message string `xml:"message,attr"`
	Text    string `xml:",chardata"`
}

type testCase struct {
	ClassName string   `xml:"classname,attr"`
	Name      string   `xml:"name,attr"`
	Time      string   `xml:"time,attr"`
	Failure   *failure `xml:"failure,omitempty"`
	Skipped   *failure `xml:"skipped,omitempty"`
}

type testSuite struct {
	Name     string     `xml:"name,attr"`
	Tests    int        `xml:"tests,attr"`
	Failures int        `xml:"failures,attr"`
	Skipped  int        `xml:"skipped,attr"`
	Time     string     `xml:"time,attr"`
	Cases    []testCase `xml:"testcase"`
}

type testSuites struct {
	XMLName xml.Name    `xml:"testsuites"`
	Suites  []testSuite `xml:"testsuite"`
}

func Convert(input io.Reader, output io.Writer) error {
	suites, err := read(input)
	if err != nil {
		return err
	}
	report := testSuites{}
	for _, found := range suites {
		if converted, keep := convert(found); keep {
			report.Suites = append(report.Suites, converted)
		}
	}
	if _, err := io.WriteString(output, xml.Header); err != nil {
		return err
	}
	encoder := xml.NewEncoder(output)
	encoder.Indent("", "  ")
	if err := encoder.Encode(report); err != nil {
		return err
	}
	_, err = io.WriteString(output, "\n")
	return err
}

func read(input io.Reader) ([]*suite, error) {
	var order []*suite
	byPackage := map[string]*suite{}
	scanner := bufio.NewScanner(input)
	scanner.Buffer(make([]byte, 1024*1024), 16*1024*1024)
	for line := 1; scanner.Scan(); line++ {
		var found event
		if err := json.Unmarshal(scanner.Bytes(), &found); err != nil || found.Package == "" {
			return nil, fmt.Errorf("line %d is not a go test -json event", line)
		}
		current := byPackage[found.Package]
		if current == nil {
			current = &suite{name: found.Package, byName: map[string]*result{}}
			byPackage[found.Package] = current
			order = append(order, current)
		}
		current.add(found)
	}
	return order, scanner.Err()
}

func (s *suite) add(found event) {
	if found.Test == "" {
		s.output.WriteString(found.Output)
		if found.Action == "pass" || found.Action == "fail" || found.Action == "skip" {
			s.action, s.elapsed = found.Action, found.Elapsed
		}
		return
	}
	test := s.byName[found.Test]
	if test == nil {
		test = &result{name: found.Test}
		s.byName[found.Test] = test
		s.tests = append(s.tests, test)
	}
	test.output.WriteString(found.Output)
	if found.Action == "pass" || found.Action == "fail" || found.Action == "skip" {
		test.action, test.elapsed = found.Action, found.Elapsed
	}
}

func convert(found *suite) (testSuite, bool) {
	converted := testSuite{Name: found.name, Time: seconds(found.elapsed)}
	failed := false
	for _, test := range found.tests {
		item := testCase{ClassName: found.name, Name: test.name, Time: seconds(test.elapsed)}
		switch test.action {
		case "fail":
			item.Failure = &failure{Message: "failed", Text: test.output.String()}
			converted.Failures++
			failed = true
		case "skip":
			item.Skipped = &failure{Message: skipReason(test.output.String()), Text: test.output.String()}
			converted.Skipped++
		case "":
			item.Failure = &failure{Message: "no result", Text: test.output.String()}
			converted.Failures++
			failed = true
		}
		converted.Cases = append(converted.Cases, item)
	}
	if found.action == "fail" && !failed {
		converted.Cases = append(converted.Cases, testCase{
			ClassName: found.name, Name: found.name, Time: seconds(found.elapsed),
			Failure: &failure{Message: "package failed", Text: found.output.String()},
		})
		converted.Failures++
	}
	converted.Tests = len(converted.Cases)
	return converted, converted.Tests > 0
}

var logEntry = regexp.MustCompile(`^    \S+\.go:\d+:(?: (.*))?$`)

func skipReason(output string) string {
	var reason []string
	for _, line := range strings.Split(output, "\n") {
		if found := logEntry.FindStringSubmatch(line); found != nil {
			reason = []string{found[1]}
		} else if reason != nil && strings.HasPrefix(line, "        ") {
			reason = append(reason, strings.TrimSpace(line))
		}
	}
	message := strings.TrimSpace(strings.Join(reason, "\n"))
	if message == "" {
		return "skipped"
	}
	return message
}

func seconds(value float64) string {
	return fmt.Sprintf("%.3f", value)
}
