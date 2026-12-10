import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, fetchDatasets, streamChat, type ChatMessage, type DatasetInfo } from "./api";
import { StepView } from "./components/StepView";
import { applyEvent, emptyAssistantTurn } from "./reducer";
import type { AssistantTurn, Turn } from "./types";

const EXAMPLES: Record<string, string[]> = {
  chinook: [
    "Which 5 countries bring in the most revenue?",
    "Who are the top 3 customers by total spend, and what country are they from?",
    "Which genre has the most tracks, and how many?",
    "How did total revenue change from year to year?",
  ],
  financial: [
    "How many loans are there per status, and what share is in debt?",
    "Which region has the highest average loan amount?",
    "Berapa jumlah nasabah perempuan yang punya kartu gold?",
    "Which 5 districts had the most cash withdrawals in 1997?",
  ],
};
const GENERIC_EXAMPLES = ["Which tables are there, and what do they contain?"];

function toHistory(turns: Turn[]): ChatMessage[] {
  return turns
    .map((turn): ChatMessage | null => {
      if (turn.role === "user") return { role: "user", content: turn.text };
      return turn.answer.trim() ? { role: "assistant", content: turn.answer.trim() } : null;
    })
    .filter((m): m is ChatMessage => m !== null);
}

export default function App() {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [datasets, setDatasets] = useState<DatasetInfo[]>([]);
  const [dataset, setDataset] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    fetchDatasets()
      .then((list) => {
        setDatasets(list);
        setDataset((list.find((d) => d.default) ?? list[0])?.name ?? null);
      })
      .catch(() => setDatasets([]));
  }, []);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [turns]);

  const updateLast = useCallback((fn: (turn: AssistantTurn) => AssistantTurn) => {
    setTurns((prev) => {
      const last = prev[prev.length - 1];
      if (!last || last.role !== "assistant") return prev;
      return [...prev.slice(0, -1), fn(last)];
    });
  }, []);

  async function send(text: string) {
    const question = text.trim();
    if (!question || busy) return;

    const history = [...toHistory(turns), { role: "user" as const, content: question }];
    setTurns((prev) => [...prev, { role: "user", text: question }, emptyAssistantTurn()]);
    setInput("");
    setBusy(true);

    const controller = new AbortController();
    abortRef.current = controller;
    try {
      await streamChat(history, dataset, (event) => updateLast((turn) => applyEvent(turn, event)), controller.signal);
      updateLast((turn) => (turn.status === "streaming" ? { ...turn, status: "done" } : turn));
    } catch (err) {
      if (controller.signal.aborted) {
        updateLast((turn) => ({ ...turn, status: "stopped" }));
      } else {
        const message = err instanceof ApiError ? err.message : "Could not reach the server.";
        updateLast((turn) => ({ ...turn, status: "error", error: message }));
      }
    } finally {
      abortRef.current = null;
      setBusy(false);
    }
  }

  const current = datasets.find((d) => d.name === dataset);
  const examples = (dataset && EXAMPLES[dataset]) || GENERIC_EXAMPLES;

  return (
    <div className="app">
      <header>
        <div className="title-row">
          <h1>NLQ Agent</h1>
          {datasets.length > 1 && (
            <select
              aria-label="Dataset"
              value={dataset ?? ""}
              disabled={busy}
              onChange={(e) => {
                setDataset(e.target.value);
                setTurns([]);
              }}
            >
              {datasets.map((d) => (
                <option key={d.name} value={d.name}>
                  {d.name}
                </option>
              ))}
            </select>
          )}
        </div>
        <p className="muted">
          {current?.description || "Ask questions about the data in plain language."} Every answer shows the SQL it ran.
        </p>
      </header>

      <main>
        {turns.length === 0 && (
          <div className="examples">
            {examples.map((q) => (
              <button key={q} className="chip" onClick={() => void send(q)} disabled={busy}>
                {q}
              </button>
            ))}
          </div>
        )}

        {turns.map((turn, i) =>
          turn.role === "user" ? (
            <div key={i} className="bubble user">
              {turn.text}
            </div>
          ) : (
            <div key={i} className="bubble assistant">
              {turn.steps.map((step, j) => (
                <StepView key={j} step={step} />
              ))}
              {turn.answer && <p className="answer">{turn.answer}</p>}
              {turn.status === "streaming" && !turn.answer && <p className="muted">Working…</p>}
              {turn.status === "stopped" && <p className="muted">Stopped.</p>}
              {turn.status === "error" && <p className="error-text">{turn.error}</p>}
            </div>
          ),
        )}
        <div ref={bottomRef} />
      </main>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          void send(input);
        }}
      >
        <input
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Ask a question about the data…"
          maxLength={2000}
          aria-label="Question"
          autoFocus
        />
        {busy ? (
          <button type="button" onClick={() => abortRef.current?.abort()}>
            Stop
          </button>
        ) : (
          <button type="submit" disabled={!input.trim()}>
            Ask
          </button>
        )}
      </form>
    </div>
  );
}
