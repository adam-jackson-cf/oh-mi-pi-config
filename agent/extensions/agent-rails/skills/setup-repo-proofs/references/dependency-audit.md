# Dependency audit

Run the target's audit over every owned lockfile and dependency manifest at commit
and in clean-room CI. Keep and grow the existing auditor or use an ecosystem tool
or OSV-Scanner. Check that each manifest with dependencies has a lock and that the
auditor actually supports its format. Record exact fixture, vendor or frozen
exclusions with origin evidence in the audit configuration or invocation.

For each advisory, record the lockfile, version, advisory reference, fixed release
and any pinned dependency that blocks the upgrade. Distinguish runtime from
development exposure and record reachability evidence for triage. Preserve the
auditor's blocking outcome unless the owner approves a supported, dated exception.

Bring malicious packages, severe advisories, unavailable fixes and blocked upgrades
to the owner. Escalate credential exposure when a malicious dependency ran.
Use the rule catalogue to record exception evidence and expiry. Include decisions
in Step 2 when a finding is known during inventory. After approval, report new
findings as blockers when they require a decision beyond the approved scope.
