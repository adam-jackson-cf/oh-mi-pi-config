import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import type { GuardSettings } from '../javascript/node_guard/install.ts';

interface ReporterOptions {
  tier: string;
  report: string;
}

interface GlobalConfig {
  rootDir: string;
}

interface ProjectConfig {
  setupFilesAfterEnv: string[];
}

interface JestTest {
  context: { config: ProjectConfig };
}

interface AssertionResult {
  ancestorTitles: string[];
  title: string;
  status: string;
  duration?: number | null;
  failureMessages: string[];
  invocations?: number;
  failing?: boolean;
}

interface FileResult {
  testFilePath: string;
  testResults: AssertionResult[];
  testExecError?: { message?: string } | null;
}

interface RunResults {
  testResults: FileResult[];
}

interface GuardEvent {
  kind: string;
  guards?: string[];
  reason?: string;
}

const TIERS = ['t1', 't2', 't3'];
const SKIPPED = new Set(['pending', 'skipped', 'disabled', 'todo']);
const ESCAPES = new Map([['&', '&amp;'], ['<', '&lt;'], ['>', '&gt;'], ['"', '&quot;'], ["'", '&apos;']]);
const escape = (value: string | number | undefined) => String(value ?? '').replace(/[&<>"']/g, char => ESCAPES.get(char) ?? char);
const property = (name: string, value: string | number) => `<property name="${escape(name)}" value="${escape(value)}"/>`;
const outcome = (tag: string, reason: string, type = '') => `<${tag} message="${escape(reason)}"${type ? ` type="${escape(type)}"` : ''}/>`;

function armedGuards(events: GuardEvent[]): Set<string> {
  const armed = events.filter(event => event.kind === 'armed').map(event => new Set(event.guards ?? []));
  return armed.reduce((left, right) => new Set([...left].filter(value => right.has(value))), armed[0] ?? new Set<string>());
}

function outsideRepository(root: string, report: string): boolean {
  const relative = path.relative(root, report);
  return relative !== '' && (relative.startsWith('..' + path.sep) || relative === '..' || path.isAbsolute(relative));
}

export class RunRecords {
  readonly records: string[] = [];
  failed = 0;
  errors = 0;

  appendError(file: string, name: string, reason: string): void {
    this.errors++;
    this.records.push(`<testcase file="${escape(file)}" classname="${escape(file)}" name="${escape(name)}" time="0">${outcome('error', reason)}</testcase>`);
  }

  result(test: AssertionResult): string {
    if (test.status === 'failed') { this.failed++; return outcome('failure', test.failureMessages.join('\n')); }
    if (SKIPPED.has(test.status)) return outcome('skipped', test.title);
    if (test.status !== 'passed') { this.failed++; return outcome('error', `test ended ${test.status}`); }
    return test.failing ? outcome('skipped', test.title, 'xfail') : '';
  }

  addFile(file: string, result: FileResult): void {
    for (const test of result.testResults) {
      const name = [...test.ancestorTitles, test.title].join(' > ');
      const retries = Math.max((test.invocations ?? 1) - 1, 0);
      this.records.push(`<testcase file="${escape(file)}" classname="${escape(file)}" name="${escape(name)}" time="${(test.duration ?? 0) / 1000}"><properties>${property('retries', retries)}</properties>${this.result(test)}</testcase>`);
    }
    if (result.testExecError) this.appendError(file, 'guardrails::file', result.testExecError.message ?? String(result.testExecError));
  }
}

export default class GuardrailsJestReporter {
  readonly options: ReporterOptions;
  readonly root: string;
  readonly started = performance.now();
  readonly events: string;
  readonly setup: string;
  readonly settings: GuardSettings;
  readonly environment: Record<string, string>;
  failure: Error | undefined;

  constructor(globalConfig: GlobalConfig, options: ReporterOptions) {
    const { tier, report } = options;
    if (!TIERS.includes(tier) || !path.isAbsolute(report)) throw new Error('Jest evidence needs a tier and absolute external report');
    this.root = globalConfig.rootDir;
    if (!outsideRepository(this.root, report)) throw new Error('Jest evidence must be outside the target repository');
    this.options = options;
    const scratch = fs.mkdtempSync(path.join(path.dirname(report), '.jest-guard-'));
    const home = path.join(scratch, 'home');
    const temporary = path.join(scratch, 'tmp');
    fs.mkdirSync(home);
    fs.mkdirSync(temporary);
    this.events = path.join(scratch, 'events.jsonl');
    fs.writeFileSync(this.events, '');
    this.settings = { tier, events: this.events, protectedHome: os.homedir(), allowed: [scratch] };
    this.environment = {
      HOME: home, USERPROFILE: home, TMPDIR: temporary, TMP: temporary, TEMP: temporary,
      XDG_CONFIG_HOME: path.join(home, '.config'), XDG_DATA_HOME: path.join(home, '.local', 'share'),
      XDG_CACHE_HOME: path.join(home, '.cache'), APPDATA: path.join(home, 'AppData', 'Roaming'),
      LOCALAPPDATA: path.join(home, 'AppData', 'Local'),
    };
    this.setup = path.join(scratch, 'setup.cjs');
    const guard = new URL('./setup.ts', import.meta.url).pathname;
    fs.writeFileSync(this.setup, [
      "const load = process.getBuiltinModule && process.getBuiltinModule('node:module');",
      "if (!load) throw new Error('TEST.failure-propagation: the Jest guard needs process.getBuiltinModule (Node 22.3 or later)');",
      `load.createRequire(__filename)(${JSON.stringify(guard)}).start(${JSON.stringify(this.settings)}, globalThis, afterEach);`,
      '',
    ].join('\n'));
  }

  onRunStart(): void {
    Object.assign(process.env, this.environment);
  }

  onTestFileStart(test: JestTest): void {
    const config = test.context.config;
    if (!config.setupFilesAfterEnv.includes(this.setup)) config.setupFilesAfterEnv = [this.setup, ...config.setupFilesAfterEnv];
  }

  onRunComplete(_contexts: ReadonlySet<JestTest["context"]>, results: RunResults): void {
    const run = new RunRecords();
    for (const result of results.testResults) run.addFile(path.relative(this.root, result.testFilePath).split(path.sep).join('/'), result);
    const events: GuardEvent[] = fs.readFileSync(this.events, 'utf8').split('\n').filter(Boolean).map(line => JSON.parse(line));
    for (const event of events.filter(entry => entry.kind === 'violation')) run.appendError('', 'guardrails::violation', event.reason ?? '');
    this.writeReport(run, armedGuards(events));
  }

  writeReport(run: RunRecords, guards: Set<string>): void {
    const exitCode = run.failed || run.errors || !run.records.length ? 1 : 0;
    if (exitCode) this.failure = new Error('TEST.failure-propagation: the guarded Jest run failed; the run report names each failure');
    const wall = (performance.now() - this.started) / 1000;
    const properties: [string, string | number][] = [
      ['guardrails.tier', this.options.tier], ['guardrails.guards', [...guards].join(',')],
      ['guardrails.runtime', `node ${process.version}; jest`], ['guardrails.revision', process.env['GUARDRAILS_REVISION'] ?? ''],
      ['guardrails.wall_s', wall], ['guardrails.exit_code', exitCode],
    ];
    const xml = `<?xml version="1.0" encoding="UTF-8"?><testsuite tests="${run.records.length}" failures="${run.failed}" errors="${run.errors}" time="${wall}"><properties>${properties.map(([key, value]) => property(key, value)).join('')}</properties>${run.records.join('')}</testsuite>\n`;
    fs.writeFileSync(this.options.report, xml);
  }

  getLastError(): Error | undefined {
    return this.failure;
  }
}
