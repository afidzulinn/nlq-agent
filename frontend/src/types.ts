export type AgentEvent =
  | { type: "token"; text: string }
  | { type: "tool_call"; id: string; name: string; arguments: string }
  | ({ type: "tool_result"; id: string; name: string } & ToolOutcome)
  | { type: "error"; message: string }
  | { type: "done"; steps: number };

export type ToolOutcome =
  | { ok: true; columns?: string[]; rows?: unknown[][]; truncated?: boolean; table?: string }
  | { ok: false; error: string };

export type ToolStep = {
  kind: "tool";
  id: string;
  name: string;
  arguments: string;
  outcome?: ToolOutcome;
};

export type ThoughtStep = { kind: "thought"; text: string };

export type Step = ToolStep | ThoughtStep;

export type UserTurn = { role: "user"; text: string };

export type AssistantTurn = {
  role: "assistant";
  steps: Step[];
  answer: string;
  status: "streaming" | "done" | "error" | "stopped";
  error?: string;
};

export type Turn = UserTurn | AssistantTurn;
