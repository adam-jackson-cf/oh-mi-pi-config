import { install, type GuardSettings, type RuntimeGuards } from '../javascript/node_guard/install.ts';

type AfterEach = (hook: () => void) => void;

const CONTEXT_NETWORK = ['fetch', 'WebSocket'];
let installed: { guards: RuntimeGuards; violations: string[] } | undefined;

export function start(settings: GuardSettings, context: typeof globalThis, afterEach: AfterEach): string[] {
  if (!installed) {
    let captured: RuntimeGuards | undefined;
    const violations = install(settings, guards => { captured = guards; });
    if (!captured) throw new Error('TEST.failure-propagation: the Jest guard did not arm');
    installed = { guards: captured, violations };
  }
  const { guards, violations } = installed;
  if (guards.tier === 't1') {
    for (const name of CONTEXT_NETWORK) guards.patch(context, name, () => guards.deny('TEST.fast-tier-isolation', name));
  }
  afterEach(() => {
    if (violations.length) throw new Error(violations.join('\n'));
  });
  return violations;
}
