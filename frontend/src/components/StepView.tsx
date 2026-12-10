import { sqlFromArguments } from "../reducer";
import type { Step } from "../types";
import { ResultTable } from "./ResultTable";

export function StepView({ step }: { step: Step }) {
  if (step.kind === "thought") {
    return <p className="thought">{step.text}</p>;
  }

  const sql = step.name === "run_sql" ? sqlFromArguments(step.arguments) : null;
  const outcome = step.outcome;
  const state = !outcome ? "running" : outcome.ok ? "ok" : "failed";
  const label =
    step.name === "run_sql"
      ? "Run SQL"
      : step.name === "describe_table"
        ? `Inspect table ${safeTableName(step.arguments)}`
        : step.name;

  return (
    <details className={`step ${state}`} open={step.name === "run_sql" || state === "failed"}>
      <summary>
        <span className="badge">{state === "running" ? "running" : state === "ok" ? "done" : "error"}</span>
        {label}
      </summary>
      {sql && <pre className="sql">{sql}</pre>}
      {outcome && !outcome.ok && <p className="error-text">{outcome.error}</p>}
      {outcome?.ok && outcome.columns && outcome.rows && (
        <ResultTable columns={outcome.columns} rows={outcome.rows} truncated={outcome.truncated} />
      )}
    </details>
  );
}

function safeTableName(raw: string): string {
  try {
    const parsed = JSON.parse(raw) as { table?: unknown };
    return typeof parsed.table === "string" ? parsed.table : "";
  } catch {
    return "";
  }
}
