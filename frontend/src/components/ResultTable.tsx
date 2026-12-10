const MAX_VISIBLE_ROWS = 50;

type Props = {
  columns: string[];
  rows: unknown[][];
  truncated?: boolean;
};

function formatCell(value: unknown): string {
  if (value === null || value === undefined) return "NULL";
  if (typeof value === "number") return Number.isInteger(value) ? String(value) : value.toLocaleString("en-US", { maximumFractionDigits: 4 });
  return String(value);
}

export function ResultTable({ columns, rows, truncated }: Props) {
  if (rows.length === 0) return <p className="muted">The query returned no rows.</p>;
  const visible = rows.slice(0, MAX_VISIBLE_ROWS);
  const hidden = rows.length - visible.length;

  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c}>{c}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {visible.map((row, i) => (
            <tr key={i}>
              {row.map((cell, j) => (
                <td key={j} className={typeof cell === "number" ? "num" : undefined}>
                  {formatCell(cell)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      <p className="muted small">
        {rows.length} row{rows.length === 1 ? "" : "s"}
        {hidden > 0 ? `, showing the first ${visible.length}` : ""}
        {truncated ? " (the server stopped at its row limit)" : ""}
      </p>
    </div>
  );
}
