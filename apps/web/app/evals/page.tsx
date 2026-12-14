"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { ApiError, api } from "../../lib/api";
import type { EvalResult, EvalRun } from "../../lib/api";

const LAYERS = ["ocr", "retrieval", "graph", "agent", "answer"] as const;

function errorText(error: unknown): string {
  if (error instanceof ApiError) return `${error.error}: ${error.message}`;
  return "The API is not reachable.";
}

/** `passed/total`, noting skipped cases (a `--stub` run skips `graph` and `answer`). */
function layerText(run: EvalRun, layer: string): string {
  const counts = run.layers[layer];
  if (counts === undefined) return "–";
  const text = `${counts.passed}/${counts.total}`;
  if (counts.skipped === counts.total) return `${text} skipped`;
  if (counts.skipped > 0) return `${text} (${counts.skipped} skipped)`;
  return text;
}

function outcome(result: EvalResult): string {
  if (result.details.skipped === true) return "skipped";
  return result.passed ? "pass" : "fail";
}

/** Every eval run, newest first, with pass counts per layer. Choosing a run shows its cases. */
export default function EvalsPage() {
  const [runs, setRuns] = useState<EvalRun[] | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [results, setResults] = useState<EvalResult[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    api
      .listEvalRuns()
      .then(setRuns)
      .catch((e: unknown) => setError(errorText(e)));
  }, []);

  useEffect(() => {
    if (selected === null) return;
    let current = true;
    setResults(null);
    api
      .listEvalResults(selected)
      .then((rows) => {
        if (current) setResults(rows);
      })
      .catch((e: unknown) => {
        if (current) setError(errorText(e));
      });
    return () => {
      current = false;
    };
  }, [selected]);

  const run = runs?.find((r) => r.id === selected);

  return (
    <main>
      <nav className="crumbs">
        <Link href="/">Workspaces</Link>
      </nav>
      <h1>Evals</h1>
      <p role="alert" className="alert">
        {error}
      </p>

      {runs !== null && runs.length === 0 && (
        <p>
          No eval runs yet. Run <code>yarn evals --stub</code> or <code>yarn evals</code>.
        </p>
      )}
      {runs !== null && runs.length > 0 && (
        <table className="documents evals">
          <thead>
            <tr>
              <th>Started</th>
              <th>Model</th>
              <th>Commit</th>
              {LAYERS.map((layer) => (
                <th key={layer} className="number">
                  {layer}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {runs.map((r) => (
              <tr key={r.id} className={r.id === selected ? "selected" : undefined}>
                <td>
                  <button type="button" aria-pressed={r.id === selected} onClick={() => setSelected(r.id)}>
                    {new Date(r.started_at).toLocaleString()}
                  </button>
                </td>
                <td>
                  {r.model}
                  {r.judge_model !== r.model && <div className="artifact-meta">judge: {r.judge_model}</div>}
                </td>
                <td>
                  <code title={r.git_sha}>{r.git_sha.slice(0, 7)}</code>
                </td>
                {LAYERS.map((layer) => (
                  <td key={layer} className="number">
                    {layerText(r, layer)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {run !== undefined && (
        <section aria-label="Cases">
          <h2>
            Cases of the run started {new Date(run.started_at).toLocaleString()} ({run.model})
          </h2>
          {results === null ? (
            <p>Loading…</p>
          ) : (
            <table className="documents eval-results">
              <thead>
                <tr>
                  <th>Case</th>
                  <th>Layer</th>
                  <th>Result</th>
                  <th className="number">Score</th>
                  <th>Details</th>
                </tr>
              </thead>
              <tbody>
                {results.map((result) => (
                  <tr key={result.id}>
                    <td>{result.case_id}</td>
                    <td>{result.layer}</td>
                    <td>
                      <span className={`status eval-${outcome(result)}`}>{outcome(result)}</span>
                    </td>
                    <td className="number">{result.score === null ? "–" : Number(result.score.toPrecision(4))}</td>
                    <td>
                      <details>
                        <summary>Show</summary>
                        <pre className="eval-details">{JSON.stringify(result.details, null, 2)}</pre>
                      </details>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>
      )}
    </main>
  );
}
