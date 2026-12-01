import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { z, type ExtensionUIContext } from "@oh-my-pi/pi-coding-agent";
import { code, escape, form, list, select, table, type Choice } from "./form-html.ts";
import type { JudgmentOverride } from "./repo-config.ts";

export type JudgmentUi = Pick<ExtensionUIContext, "formDialog">;
export type OfferedQuestion = { key: string; mode: "enforced" | "shadow"; shadowable: boolean };
export type Logged = { decisions: number; labelledFlags: number; trueFlags: number };
type Question = OfferedQuestion & { name: string; asks: string; logged: Logged | undefined };
export type JudgmentGroup = { judgment: string; cases: number; questions: Question[] };

const reportRows = z.object({
	questions: z.array(z.object({
		judgment: z.string(), question: z.string(), decisions: z.number(),
		labelled_flags: z.number().nullable(), true_flags: z.number().nullable(),
	})),
});
const questionsFile = z.object({ questions: z.record(z.string(), z.object({ instructions: z.string() })) });

export function loggedByQuestion(reportJson: string): Map<string, Logged> {
	const logged = new Map<string, Logged>();
	for (const row of reportRows.parse(JSON.parse(reportJson)).questions) {
		const key = `${row.judgment}/${row.question}`;
		const sum = logged.get(key) ?? { decisions: 0, labelledFlags: 0, trueFlags: 0 };
		logged.set(key, {
			decisions: sum.decisions + row.decisions, labelledFlags: sum.labelledFlags + (row.labelled_flags ?? 0), trueFlags: sum.trueFlags + (row.true_flags ?? 0),
		});
	}
	return logged;
}

function asked(instructions: string): string {
	return instructions.split(/(?<=[.?])\s+(?=[A-Z])/).findLast(sentence => sentence.endsWith("?")) ?? instructions;
}

export async function judgmentGroups(judgmentsDir: string, offered: OfferedQuestion[], logged: Map<string, Logged> | undefined): Promise<JudgmentGroup[]> {
	const judgments = [...new Set(offered.map(question => question.key.split("/")[0] ?? ""))].toSorted();
	return Promise.all(judgments.map(async judgment => {
		const dir = join(judgmentsDir, judgment);
		const wording = questionsFile.parse(JSON.parse(await readFile(join(dir, "questions.json"), "utf8"))).questions;
		const cases = (await readFile(join(dir, "cases.jsonl"), "utf8")).split("\n").filter(line => line.trim()).length;
		const questions = offered.filter(question => question.key.startsWith(`${judgment}/`)).map(question => {
			const name = question.key.slice(judgment.length + 1);
			return { ...question, name, asks: asked(wording[name]?.instructions ?? ""), logged: logged === undefined ? undefined : logged.get(question.key) ?? { decisions: 0, labelledFlags: 0, trueFlags: 0 } };
		});
		return { judgment, cases, questions };
	}));
}

const shipped = (question: OfferedQuestion) => question.mode === "enforced" ? "blocks" : "logs only";

function loggedCells(logged: Logged | undefined): string[] {
	if (logged === undefined) return ["unavailable", "unavailable", "unavailable"];
	const precision = logged.labelledFlags ? `${Math.round(100 * logged.trueFlags / logged.labelledFlags)}%` : "none labelled";
	return [String(logged.decisions), String(logged.labelledFlags), precision];
}

function intro(group: JudgmentGroup, position: string): string[] {
	return [
		`<p><strong>Judgment ${position}: ${escape(group.judgment)}</strong>. A model answers each question below about the agent's work. ` +
		"<strong>Blocks</strong>: a yes stops the action. <strong>Logs only</strong>: the answer is recorded for review and never blocks. " +
		"<strong>Shipped</strong> follows the setting each release ships, so a later release that changes it applies here. " +
		"Submit opens the next judgment; Cancel writes nothing.</p>",
		table(["Question", "Ships as", "Logged here", "Flags labelled", "Precision"],
			group.questions.map(question => [code(question.name), shipped(question), ...loggedCells(question.logged)])),
		`<p>Shipped evaluation: ${group.cases} labelled cases. Logged figures come from this machine's decision store; ` +
		"precision is the share of labelled flags that were right.</p>",
		list(group.questions.map(question => `${code(question.name)}: ${escape(question.asks)}`)),
	];
}

function choices(question: OfferedQuestion): Choice[] {
	return [
		["shipped", `Shipped: ${shipped(question)}`],
		...(question.mode === "enforced" && question.shadowable ? [["shadow", "Logs only"] satisfies Choice] : []),
		["off", "Off"],
	];
}

function current(question: OfferedQuestion, override: JudgmentOverride | undefined): string {
	if (override === undefined) return "shipped";
	if (!override.enabled) return "off";
	return override.mode === "shadow" && question.mode === "enforced" ? "shadow" : "shipped";
}

const settings = { shadow: { enabled: true, mode: "shadow" }, off: { enabled: false } } satisfies Record<string, JudgmentOverride>;

export async function runJudgmentWalk(ui: JudgmentUi, groups: JudgmentGroup[], start: Record<string, JudgmentOverride>): Promise<Record<string, JudgmentOverride> | undefined> {
	const next = { ...start };
	for (const [index, group] of groups.entries()) {
		const controls = group.questions.map(question => select(undefined, question.key, question.name, choices(question), current(question, start[question.key])));
		const submitted = await ui.formDialog?.(form(intro(group, `${index + 1} of ${groups.length}`), [], controls));
		if (submitted === undefined) return undefined;
		for (const question of group.questions) {
			const picked = submitted.data[question.key];
			if (picked === "shadow" || picked === "off") next[question.key] = settings[picked];
			else Reflect.deleteProperty(next, question.key);
		}
	}
	return next;
}
