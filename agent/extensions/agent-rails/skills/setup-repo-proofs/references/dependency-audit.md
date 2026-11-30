# Dependency audit

`SECURITY.dependency-audit` in [the catalogue](../assets/guardrail-rules.json) is the audit's contract: its scope, triggers,
output grammar and exception file. The repo always owns the audit (`keep` or `grow`); a repo with no audit gets one.
Agents draft exception entries only from the evidence below; the owner approves the exact entries as one decision
(Step 5, or the report in item 5 below), and only approved entries are written, each with its `expires` date. Excluded
fixture, vendored and frozen paths live in `proofs.toml` `[dependency_audit]` `excluded`, one exact path each with its origin.
With no existing auditor, the default is `osv-scanner` (JSON output) over every lock, wrapped by the audit checker that prints the
contract's lines; an ecosystem tool (`pip-audit`, `npm audit`, `govulncheck`) runs only through the same wrapper.

## Responding to findings

1. Parse each line strictly by the contract's grammar; a line that starts with the rule ID but does not match is a failure, never
   skipped. Key each advisory `<lock>:<package>@<version>:<advisory>`.
2. Gather evidence per advisory: the published advisory text and URL (OSV or GHSA), `runtime` or `dev` scope with the manifest line,
   code-search hits for the vulnerable function or option in owned code, fix options (a replacement package or mitigation, required
   when no fix version is listed), and any pinned dependent that blocks the fix (exact version, declared constraint, upstream HTTPS
   source). A fix that merely needs an upgrade is not blocked. A fix that breaks a baseline check or test (Step 4) extends to the
   dependent: upgrade or replace it too; where an instruction file requires review for that change, it is a Step 5 owner-only decision. Evidence routes a
   finding; it never suppresses it.
3. A malicious package (an advisory ID or alias starting `MAL-`) is critical and goes to the owner regardless of scope, reachability
   or fix: remove or replace it and rotate every credential the environments that installed it exposed.
4. Rate every other advisory with this rubric:
   - impact class sets the base: remote code execution, authentication bypass and unclear impact are critical; data exposure and
     integrity loss are high; denial of service and information leak are medium;
   - one level lower when a precondition (local only, privileges, user interaction) clearly applies;
   - one level lower for a dev-only dependency;
   - one level lower when owned code clearly does not reach the vulnerable feature;
   - never below low; unclear evidence rounds up.
5. Stop and report to the owner every malicious package, every high or critical advisory, every advisory with no fixed release or with a
   fix blocked by a pinned dependent, and every exception-file failure, naming the advisory, severity, evidence and suggested fix.
   Do not upgrade, replace or mitigate those in the flow; a blocked fix waits for an owner-approved dated exception, drafted with
   that evidence. Ask exactly: "Approve these drafted exception entries, or keep the findings open?" **STOP** until the owner
   replies; "keep" leaves each finding as a blocker.
   Otherwise upgrade each package to a listed fixed version, fix failures (unknown lock format, missing lock, auditor error), and rerun.
