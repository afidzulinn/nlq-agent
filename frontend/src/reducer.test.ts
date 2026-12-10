import { describe, expect, it } from "vitest";
import { applyEvent, emptyAssistantTurn, sqlFromArguments } from "./reducer";
import { SseParser } from "./sse";
import type { AgentEvent, AssistantTurn, ToolStep } from "./types";

const run = (events: AgentEvent[]): AssistantTurn =>
  events.reduce(applyEvent, emptyAssistantTurn());

describe("applyEvent", () => {
  it("accumulates streamed tokens into the answer", () => {
    const turn = run([
      { type: "token", text: "Hello " },
      { type: "token", text: "world" },
      { type: "done", steps: 1 },
    ]);
    expect(turn.answer).toBe("Hello world");
    expect(turn.status).toBe("done");
  });

  it("turns text before a tool call into a thought step", () => {
    const turn = run([
      { type: "token", text: "Let me check." },
      { type: "tool_call", id: "1", name: "run_sql", arguments: '{"query":"SELECT 1"}' },
    ]);
    expect(turn.answer).toBe("");
    expect(turn.steps.map((s) => s.kind)).toEqual(["thought", "tool"]);
  });

  it("attaches a tool result to the matching call", () => {
    const turn = run([
      { type: "tool_call", id: "a", name: "run_sql", arguments: "{}" },
      { type: "tool_call", id: "b", name: "run_sql", arguments: "{}" },
      { type: "tool_result", id: "b", name: "run_sql", ok: true, columns: ["n"], rows: [[1]] },
    ]);
    const [first, second] = turn.steps as ToolStep[];
    expect(first.outcome).toBeUndefined();
    expect(second.outcome).toEqual({ ok: true, columns: ["n"], rows: [[1]] });
  });

  it("keeps the error message", () => {
    const turn = run([{ type: "error", message: "boom" }, { type: "done", steps: 1 }]);
    expect(turn.status).toBe("error");
    expect(turn.error).toBe("boom");
  });
});

describe("sqlFromArguments", () => {
  it("reads the query", () => {
    expect(sqlFromArguments('{"query":"SELECT 1"}')).toBe("SELECT 1");
  });
  it("returns null for broken JSON or other shapes", () => {
    expect(sqlFromArguments("{oops")).toBeNull();
    expect(sqlFromArguments('{"table":"x"}')).toBeNull();
  });
});

describe("SseParser", () => {
  const event = (n: number) => `data: ${JSON.stringify({ type: "token", text: `t${n}` })}\n\n`;

  it("parses events split across arbitrary chunk boundaries", () => {
    const payload = event(1) + event(2) + event(3);
    const parser = new SseParser();
    const seen: AgentEvent[] = [];
    for (let i = 0; i < payload.length; i += 7) seen.push(...parser.push(payload.slice(i, i + 7)));
    expect(seen.map((e) => (e.type === "token" ? e.text : ""))).toEqual(["t1", "t2", "t3"]);
  });

  it("skips malformed blocks and keeps going", () => {
    const parser = new SseParser();
    const seen = parser.push("data: {broken\n\n" + event(1));
    expect(seen).toHaveLength(1);
  });
});
