import { execFile, spawn } from "node:child_process";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";
import { z } from "@oh-my-pi/pi-coding-agent";
import { machineName, withStore } from "./decision-store.ts";

const MODEL = "gpt-6.1-sol";
const REFERENCES = join(import.meta.dir, "..", "references");
const REVIEW_TIMEOUT_MS = 240_000;
const exec = promisify(execFile);

const findingSchema = z.object({
	file: z.string().min(1), line: z.number().int().positive().nullable(),
	journey_impact: z.string().min(1), problem: z.string().min(1), fix: z.string().min(1),
}).strict();
const reviewSchema = z.object({
	status: z.enum(["pass", "findings"]), summary: z.string().min(1), findings: z.array(findingSchema),
}).strict().refine(result => (result.status === "pass") === (result.findings.length === 0), "status and findings disagree");

type ReviewVerdict = z.infer<typeof reviewSchema>;
type Review = ReviewVerdict | { status: "error"; summary: string; findings: [] };
type Target = { cwd: string; repo: string; pr: number; head: string; base: string; title: string; body: string };
type Request = { cwd: string; base: string; head: string; prompt: string; schemaPath: string };
export type ReviewTransport = (request: Request) => Promise<string>;

const codexReview: ReviewTransport = async ({ cwd, base, head, prompt, schemaPath }) => {
	for (const revision of [base, head]) {
		try { await exec("git", ["cat-file", "-e", `${revision}^{commit}`], { cwd, timeout: REVIEW_TIMEOUT_MS }); }
		catch (error) { throw new Error(`Git revision ${revision} is unavailable. Fetch the PR base and head`, { cause: error }); }
	}
	const dir = await mkdtemp(join(tmpdir(), "agent-rails-local-review-"));
	try {
		const output = join(dir, "review.json");
		await new Promise<void>((resolve, reject) => {
			const child = spawn("codex", [
				"exec", "review", "-m", MODEL, "-c", 'model_reasoning_effort="medium"',
				"-c", 'sandbox_mode="read-only"', "-c", 'approval_policy="never"',
				"--ephemeral", "--output-schema", schemaPath, "-o", output, "-",
			], { cwd, timeout: REVIEW_TIMEOUT_MS, stdio: ["pipe", "ignore", "ignore"] });
			child.once("error", reject);
			child.once("close", (code, signal) => {
				if (code === 0) resolve();
				else reject(new Error(`Codex CLI review failed (${signal ?? code ?? "process error"})`));
			});
			child.stdin.on("error", reject);
			child.stdin.end(prompt);
		});
		return await readFile(output, "utf8");
	} finally {
		await rm(dir, { recursive: true, force: true });
	}
};

function parseResponse(text: string): ReviewVerdict {
	let value: unknown;
	try { value = JSON.parse(text); }
	catch (error) { throw new Error("Codex review output was not valid JSON", { cause: error }); }
	return reviewSchema.parse(value);
}

async function reviewHead(target: Target, path: string, transport: ReviewTransport): Promise<Review> {
	const latest = withStore(db => db.query<{ status: string; summary: string }, [string, string]>(
		"SELECT status, summary FROM pr_reviews WHERE repo = ? AND head_sha = ? ORDER BY ts DESC, id DESC LIMIT 1",
	).get(target.repo, target.head), path);
	if (latest?.status === "pass") return { status: "pass", summary: latest.summary, findings: [] };

	let result: Review;
	try {
		const instructions = await readFile(join(REFERENCES, "code-review-prompt.md"), "utf8");
		const { cwd, base, head, title, body } = target;
		const prompt = `${instructions}\nRun git diff ${base}..${head} -- and review the entire range.\n\n` +
			`PR metadata for context (JSON):\n${JSON.stringify({ title, objective: body })}\n`;
		const response = await transport({ cwd, base, head, prompt, schemaPath: join(REFERENCES, "code-review-schema.json") });
		result = parseResponse(response);
	} catch (error) {
		result = { status: "error", summary: error instanceof Error ? error.message : String(error), findings: [] };
	}
	withStore(db => db.run(`INSERT INTO pr_reviews (repo, pr, head_sha, base_sha, model, status, summary, findings_json, ts, machine)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`, [
		target.repo, target.pr, target.head, target.base, MODEL, result.status, result.summary,
		JSON.stringify(result.findings), new Date().toISOString(), machineName(),
	]), path);
	return result;
}

/** The shared turn-end and merge review. In-flight work is shared, and completed passes live in SQLite. */
export function localReview(path: string, transport: ReviewTransport = codexReview) {
	const running = new Map<string, Promise<Review>>();
	return async (target: Target): Promise<string | undefined> => {
		const key = `${target.repo}:${target.head}`;
		const pending = running.get(key) ?? reviewHead(target, path, transport).finally(() => running.delete(key));
		running.set(key, pending);
		const result = await pending.catch((error: Error) => ({ status: "error" as const, summary: error.message }));
		if (result.status === "pass") return undefined;
		const review = `Agent rails: local ${MODEL} review for ${target.head}`;
		if (result.status === "error") return `${review} failed: ${result.summary}. Fix the review setup and retry.`;
		const findings = result.findings.map(finding => {
			const location = finding.line === null ? finding.file : `${finding.file}:${finding.line}`;
			return `- ${location} — ${finding.problem}\n  Impact: ${finding.journey_impact}\n  Fix: ${finding.fix}`;
		});
		return `${review} found material issues: ${result.summary}\n${findings.join("\n")}\nFix them and push the new head.`;
	};
}
