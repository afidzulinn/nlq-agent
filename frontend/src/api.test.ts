import { afterEach, expect, it, vi } from "vitest";
import { streamChat, type ChatMessage } from "./api";

afterEach(() => vi.unstubAllGlobals());

it("keeps a long chat within API limits without changing the displayed messages", async () => {
  const messages: ChatMessage[] = Array.from({ length: 50 }, (_, index) => ({
    role: index % 2 === 0 ? "user" : "assistant",
    content: String(index),
  }));
  messages[49].content = "🎵".repeat(2200);
  messages.push({ role: "user", content: "Kalau 2025?" });
  const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(new Response('data: {"type":"done","steps":1}\n\n'));
  vi.stubGlobal("fetch", fetchMock);

  await streamChat(messages, "chinook", () => {});
  const body = JSON.parse(String(fetchMock.mock.calls[0][1]?.body));
  expect(body.dataset).toBe("chinook");
  expect(body.messages).toHaveLength(10);
  expect(body.messages[0]).toEqual(messages[41]);
  expect(body.messages[8].content).toBe("🎵".repeat(2000));
  expect(body.messages[9]).toEqual(messages[50]);
  expect(messages[49].content).toBe("🎵".repeat(2200));
});

it("reports a stream that ends after a partial answer", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response('data: {"type":"token","text":"Total"}\n\n')));
  await expect(streamChat([{ role: "user", content: "Total?" }], null, () => {})).rejects.toThrow("before the answer was complete");
});
