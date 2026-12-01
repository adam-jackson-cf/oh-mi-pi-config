import type { HtmlFormData, HtmlFormValue } from "@oh-my-pi/pi-coding-agent";

export type Prior = HtmlFormData | undefined;
export type Choice = [value: string, label: string];

export const escape = (text: string) => text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
export const code = (text: string) => `<code>${escape(text)}</code>`;

export function chosen(value: HtmlFormValue | undefined): string[] {
	if (value === undefined) return [];
	return Array.isArray(value) ? value : [String(value)];
}

const options = (choices: Choice[], selected: (value: string) => boolean) =>
	choices.map(([value, label]) => `<option value="${escape(value)}"${selected(value) ? " selected" : ""}>${escape(label)}</option>`).join("");

export function select(prior: Prior, name: string, label: string, choices: Choice[], fallback: string): string {
	const picked = prior ? prior[name] : fallback;
	return `<label>${escape(label)} <select name="${name}">${options(choices, value => value === picked)}</select></label>`;
}

export function multiSelect(prior: Prior, name: string, label: string, choices: Choice[], fallback: string[]): string {
	const picked = new Set(prior ? chosen(prior[name]) : fallback);
	return `<label>${escape(label)} <select name="${name}" multiple>${options(choices, value => picked.has(value))}</select></label>`;
}

export function textInput(prior: Prior, name: string, label: string, fallback: string, placeholder: string): string {
	const value = prior ? String(prior[name] ?? "") : fallback;
	return `<label>${escape(label)} <input type="text" name="${name}" value="${escape(value)}" placeholder="${escape(placeholder)}"></label>`;
}

const row = (cells: string[], tag: "th" | "td") => `<tr>${cells.map(cell => `<${tag}>${cell}</${tag}>`).join("")}</tr>`;

export function table(header: string[], rows: string[][]): string {
	return `<table><thead>${row(header, "th")}</thead><tbody>${rows.map(cells => row(cells, "td")).join("")}</tbody></table>`;
}

export const list = (items: string[]) => `<ul>${items.map(item => `<li>${item}</li>`).join("")}</ul>`;

export function form(intro: string[], problems: string[], controls: string[]): string {
	const refused = problems.length ? ["<p><strong>Fix these, then submit again:</strong></p>", list(problems.map(escape))] : [];
	return ["<form>", ...intro, ...refused, ...controls.map(control => `<fieldset>${control}</fieldset>`), "</form>"].join("\n");
}
