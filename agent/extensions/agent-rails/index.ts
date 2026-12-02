import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { homedir } from "node:os";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

export default async function loadAgentRails(pi: ExtensionAPI): Promise<void> {
  const root = process.env["AGENT_RAILS_ROOT"] || resolve(homedir(), "Projects/tools/agent-rails");
  const entry = pathToFileURL(resolve(root, "src/adapters/omp/index.ts"));
  if (!(await Bun.file(entry).exists())) {
    pi.on("session_start", (_event, ctx) => {
      ctx.ui.notify(`Agent Rails is unavailable. Install it at ${root} or set AGENT_RAILS_ROOT.`, "warning");
    });
    return;
  }
  const adapter: { default: (api: ExtensionAPI) => void | Promise<void> } = await import(entry.href);
  await adapter.default(pi);
}
