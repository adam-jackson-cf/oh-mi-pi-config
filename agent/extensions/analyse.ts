import type { ToolCallEvent } from "@oh-my-pi/pi-coding-agent";

type Notify = (message: string, level: "info" | "warning" | "error") => void;

export interface AnalyseCommandContext {
  ui: { notify: Notify };
  waitForIdle(): Promise<void>;
}

export interface AnalyseStartEvent {
  prompt: string;
  systemPrompt: string[];
}

export interface AnalyseToolCallEvent {
  toolName: string;
  input?: ToolCallEvent["input"];
}

export interface AnalyseAPI {
  registerCommand(
    name: string,
    options: {
      description?: string;
      handler(args: string, ctx: AnalyseCommandContext): Promise<void>;
    },
  ): void;
  on(event: "before_agent_start", handler: (event: AnalyseStartEvent) => Promise<{ systemPrompt: string[] } | undefined>): void;
  on(event: "tool_call", handler: (event: AnalyseToolCallEvent) => Promise<{ block: true; reason: string } | undefined>): void;
  on(event: "agent_end", handler: () => Promise<void>): void;
  sendUserMessage(content: string): void;
}

const ANALYSE_SYSTEM_PROMPT = `<analyse-mode>
This is a read only mode that reports findings based on the user request but takes no actions other than to report.
You MAY inspect available evidence with read-only tools. You MUST NOT modify files, execute commands, delegate work, interact with external systems, or perform any other side effect. Return only the requested findings.
</analyse-mode>`;

const READ_ONLY_TOOLS = new Set(["read", "find", "grep", "glob", "ast_grep"]);

// Matches OMP's LSP_READONLY_ACTIONS in src/lsp/servers.ts.
const READ_ONLY_LSP_ACTIONS = [
  "diagnostics",
  "definition",
  "type_definition",
  "implementation",
  "references",
  "hover",
  "symbols",
  "status",
  "capabilities",
];

export function isAnalyseToolAllowed(toolName: string, input?: AnalyseToolCallEvent["input"]): boolean {
  if (toolName === "lsp") {
    if (!input || !("action" in input)) return false;
    return READ_ONLY_LSP_ACTIONS.some((allowedAction) => allowedAction === input["action"]);
  }
  return READ_ONLY_TOOLS.has(toolName);
}

export default function analyse(pi: AnalyseAPI): void {
  let pendingRequest: string | undefined;
  let active = false;

  pi.registerCommand("analyse", {
    description: "Report findings for a request without taking actions",
    handler: async (args, ctx) => {
      const request = args.trim();
      if (!request) {
        ctx.ui.notify("Usage: /analyse <request>", "warning");
        return;
      }

      await ctx.waitForIdle();
      pendingRequest = request;
      pi.sendUserMessage(request);
    },
  });

  pi.on("before_agent_start", async (event) => {
    if (event.prompt !== pendingRequest) return;

    pendingRequest = undefined;
    active = true;
    return {
      systemPrompt: [...event.systemPrompt, ANALYSE_SYSTEM_PROMPT],
    };
  });

  pi.on("tool_call", async (event) => {
    if (!active || isAnalyseToolAllowed(event.toolName, event.input)) return;

    return {
      block: true,
      reason: "Blocked by /analyse: this mode permits read-only inspection and reporting only",
    };
  });

  pi.on("agent_end", async () => {
    active = false;
  });
}
