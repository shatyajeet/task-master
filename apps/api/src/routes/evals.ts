import type { FastifyInstance } from "fastify";
import { HttpError } from "../errors.ts";
import { requireUuid } from "./workspaces.ts";

interface LayerCounts {
  passed: number;
  total: number;
  skipped: number;
}

interface EvalRunRow {
  id: string;
  model: string;
  judge_model: string;
  git_sha: string;
  started_at: Date;
  finished_at: Date | null;
  layers: Record<string, LayerCounts>;
}

interface EvalResultRow {
  id: string;
  eval_run_id: string;
  case_id: string;
  layer: string;
  passed: boolean;
  score: number | null;
  details: Record<string, unknown>;
}

// `yarn evals` writes these rows; the API only reads them. Skipped cases (a `--stub` run's
// `graph` and `answer` layers) count in `total`, never in `passed`, and also in `skipped`.
export function registerEvalRoutes(app: FastifyInstance): void {
  app.get("/evals/runs", async () => {
    const { rows } = await app.db.query<EvalRunRow>(
      `SELECT r.id, r.model, r.judge_model, r.git_sha, r.started_at, r.finished_at,
         COALESCE(
           jsonb_object_agg(l.layer, jsonb_build_object('passed', l.passed, 'total', l.total, 'skipped', l.skipped))
             FILTER (WHERE l.layer IS NOT NULL),
           '{}'::jsonb) AS layers
       FROM eval_runs r
       LEFT JOIN (
         SELECT eval_run_id, layer,
           count(*) FILTER (WHERE passed)::int AS passed,
           count(*)::int AS total,
           count(*) FILTER (WHERE details -> 'skipped' = 'true'::jsonb)::int AS skipped
         FROM eval_results GROUP BY eval_run_id, layer
       ) l ON l.eval_run_id = r.id
       GROUP BY r.id
       ORDER BY r.started_at DESC, r.id DESC`,
    );
    return rows;
  });

  app.get<{ Params: { id: string } }>("/evals/runs/:id/results", async (request) => {
    const id = requireUuid(request.params.id, "Eval run");
    const run = await app.db.query("SELECT 1 FROM eval_runs WHERE id = $1", [id]);
    if (run.rowCount === 0) throw new HttpError(404, "not_found", "Eval run not found");
    const { rows } = await app.db.query<EvalResultRow>(
      `SELECT id, eval_run_id, case_id, layer, passed, score, details
       FROM eval_results WHERE eval_run_id = $1 ORDER BY case_id, id`,
      [id],
    );
    return rows;
  });
}
