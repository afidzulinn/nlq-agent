import type { AgentEvent, AssistantTurn } from "./types";

export function emptyAssistantTurn(): AssistantTurn {
  return { role: "assistant", steps: [], answer: "", status: "streaming" };
}

/** Fold one server event into the assistant turn. Pure, so it is easy to test. */
export function applyEvent(turn: AssistantTurn, event: AgentEvent): AssistantTurn {
  switch (event.type) {
    case "token":
      return { ...turn, answer: turn.answer + event.text };

    case "tool_call": {
      // Text streamed before a tool call was the model thinking aloud, not the final answer.
      const steps = [...turn.steps];
      if (turn.answer.trim()) steps.push({ kind: "thought", text: turn.answer.trim() });
      steps.push({ kind: "tool", id: event.id, name: event.name, arguments: event.arguments });
      return { ...turn, steps, answer: "" };
    }

    case "tool_result": {
      const { type: _type, id, name: _name, ...outcome } = event;
      return {
        ...turn,
        steps: turn.steps.map((step) =>
          step.kind === "tool" && step.id === id ? { ...step, outcome } : step,
        ),
      };
    }

    case "error":
      return { ...turn, status: "error", error: event.message };

    case "done":
      return { ...turn, status: turn.status === "streaming" ? "done" : turn.status };
  }
}

/** Pull the SQL out of a run_sql call's JSON arguments, if it has any. */
export function sqlFromArguments(raw: string): string | null {
  try {
    const parsed: unknown = JSON.parse(raw);
    if (parsed && typeof parsed === "object" && "query" in parsed) {
      const query = (parsed as { query: unknown }).query;
      return typeof query === "string" ? query : null;
    }
  } catch {
    // Arguments can be partial or invalid JSON; show nothing rather than crash.
  }
  return null;
}
