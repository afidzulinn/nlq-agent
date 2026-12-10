import { SseParser } from "./sse";
import type { AgentEvent } from "./types";

export type ChatMessage = { role: "user" | "assistant"; content: string };

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

export type DatasetInfo = { name: string; description: string; tables: string[]; default: boolean };

export async function fetchDatasets(): Promise<DatasetInfo[]> {
  const response = await fetch("/api/datasets");
  if (!response.ok) throw new ApiError(`Could not load datasets (${response.status})`, response.status);
  return (await response.json()) as DatasetInfo[];
}

/** POST the conversation and call onEvent for every server-sent event as it arrives. */
export async function streamChat(
  messages: ChatMessage[],
  dataset: string | null,
  onEvent: (event: AgentEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const response = await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(dataset ? { messages, dataset } : { messages }),
    signal,
  });

  if (!response.ok || !response.body) {
    const detail = response.status === 401 ? "The API key is missing or wrong." : response.statusText;
    throw new ApiError(`Request failed (${response.status}): ${detail}`, response.status);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  const parser = new SseParser();
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    for (const event of parser.push(decoder.decode(value, { stream: true }))) {
      onEvent(event);
    }
  }
}
