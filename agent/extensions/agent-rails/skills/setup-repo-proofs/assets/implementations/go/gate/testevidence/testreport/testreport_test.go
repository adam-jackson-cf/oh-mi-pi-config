package testreport_test

import (
	"bytes"
	"strings"
	"testing"

	"gate/testevidence/testreport"
)

const stream = `{"Action":"run","Package":"shop","Test":"TestCharge"}
{"Action":"output","Package":"shop","Test":"TestCharge","Output":"--- PASS: TestCharge\n"}
{"Action":"pass","Package":"shop","Test":"TestCharge","Elapsed":0.01}
{"Action":"run","Package":"shop","Test":"TestRefund"}
{"Action":"output","Package":"shop","Test":"TestRefund","Output":"refund.go:9: wrong total\n"}
{"Action":"fail","Package":"shop","Test":"TestRefund","Elapsed":0.02}
{"Action":"run","Package":"shop","Test":"TestLive"}
{"Action":"skip","Package":"shop","Test":"TestLive","Elapsed":0}
{"Action":"fail","Package":"shop","Elapsed":0.5}
{"Action":"output","Package":"broken","Output":"broken.go:3: undefined: x\n"}
{"Action":"fail","Package":"broken","Elapsed":0}
{"Action":"output","Package":"docs","Output":"?   \tdocs\t[no test files]\n"}
{"Action":"skip","Package":"docs","Elapsed":0}
`

func TestEachTestBecomesACaseWithItsOutcome(t *testing.T) {
	var report bytes.Buffer
	if err := testreport.Convert(strings.NewReader(stream), &report); err != nil {
		t.Fatal(err)
	}
	text := report.String()
	for _, wanted := range []string{
		`<testsuite name="shop" tests="3" failures="1" skipped="1" time="0.500">`,
		`<testcase classname="shop" name="TestRefund" time="0.020">`,
		`<failure message="failed">refund.go:9: wrong total`,
		`<failure message="package failed">broken.go:3: undefined: x`,
	} {
		if !strings.Contains(text, wanted) {
			t.Fatalf("report lacks %s:\n%s", wanted, text)
		}
	}
	if strings.Contains(text, `name="docs"`) {
		t.Fatalf("a package with no test files must be left out:\n%s", text)
	}
}

func TestAnEventThatIsNotJSONFails(t *testing.T) {
	if err := testreport.Convert(strings.NewReader("ok  \tshop\n"), &bytes.Buffer{}); err == nil {
		t.Fatal("plain go test output must be refused")
	}
}

func TestASkipKeepsOnlyItsOwnReason(t *testing.T) {
	const skipped = `{"Action":"run","Package":"shop","Test":"TestLive"}
{"Action":"output","Package":"shop","Test":"TestLive","Output":"=== RUN   TestLive\n"}
{"Action":"output","Package":"shop","Test":"TestLive","Output":"    live_test.go:8: setup complete\n"}
{"Action":"output","Package":"shop","Test":"TestLive","Output":"    live_test.go:9: waiting on vendor fix\n"}
{"Action":"output","Package":"shop","Test":"TestLive","Output":"--- SKIP: TestLive (0.00s)\n"}
{"Action":"skip","Package":"shop","Test":"TestLive","Elapsed":0}
{"Action":"run","Package":"shop","Test":"TestBare"}
{"Action":"output","Package":"shop","Test":"TestBare","Output":"    bare_test.go:6: \n"}
{"Action":"output","Package":"shop","Test":"TestBare","Output":"--- SKIP: TestBare (0.00s)\n"}
{"Action":"skip","Package":"shop","Test":"TestBare","Elapsed":0}
{"Action":"pass","Package":"shop","Elapsed":0.1}
`
	var report bytes.Buffer
	if err := testreport.Convert(strings.NewReader(skipped), &report); err != nil {
		t.Fatal(err)
	}
	text := report.String()
	for _, wanted := range []string{`<skipped message="waiting on vendor fix">`, `<skipped message="skipped">`} {
		if !strings.Contains(text, wanted) {
			t.Fatalf("report lacks %s:\n%s", wanted, text)
		}
	}
}
