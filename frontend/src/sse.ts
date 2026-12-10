import type { AgentEvent } from "./types";

/**
 * Incremental parser for a text/event-stream body. Feed it decoded text in any chunk size;
 * it returns the events that are complete so far and keeps the remainder for the next call.
 */
export class SseParser {
  private buffer = "";

  push(text: string): AgentEvent[] {
    this.buffer += text;
    const events: AgentEvent[] = [];
    let boundary = this.buffer.indexOf("\n\n");
    while (boundary !== -1) {
      const block = this.buffer.slice(0, boundary);
      this.buffer = this.buffer.slice(boundary + 2);
      const data = block
        .split("\n")
        .filter((line) => line.startsWith("data:"))
        .map((line) => line.slice(5).trimStart())
        .join("\n");
      if (data) {
        try {
          events.push(JSON.parse(data) as AgentEvent);
        } catch {
          // Ignore a malformed block rather than killing the whole stream.
        }
      }
      boundary = this.buffer.indexOf("\n\n");
    }
    return events;
  }
}
