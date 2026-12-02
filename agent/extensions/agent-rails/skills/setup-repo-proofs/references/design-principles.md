# Design principles

- The target repository owns its pins, commands and native configs. A new clone can
  install and run them with repository instructions and ordinary stack tools.
- Give each value one source of truth. Keep rules in native tool configuration and
  selection in native runner configuration. Let the entrypoint dispatch commands and
  propagate failure. Reuse a control that already owns the rule.
- Start with the owned-code boundary. Generated and vendored code, fixtures and
  frozen third-party inputs need evidenced exclusions. Audit owned lockfiles across
  ecosystems, including locks outside the changed source set.
- Prefer deterministic signals and tools already in the stack. Use central tooling
  where the repository already depends on it. Record judgment-dependent rules as
  guidance and unsupported checks as gaps.
- For brownfield adoption, narrow file scope or approve an interim coverage floor.
  Keep active controls in force. Fix findings within the approved scope and avoid
  finding baselines, blanket suppressions and bypasses.
- Design for testability through public entry points, production inputs and isolated
  state before trying to enforce the shape of a test. Put developer guidance in the
  appropriate repository instructions with commands that reflect actual enforcement.
