import type { FastifyInstance } from "fastify";
import { HttpError } from "../errors.ts";
import { requireUuid } from "./workspaces.ts";

interface ArtifactSummaryRow {
  id: string;
  workspace_id: string;
  thread_id: string | null;
  run_id: string | null;
  title: string;
  created_at: Date;
  updated_at: Date;
}

interface ArtifactRow extends ArtifactSummaryRow {
  content: string;
}

type Params = { wid: string; id: string };

/** The title with every character outside `[A-Za-z0-9 ._-]` replaced by `_`, cut to 100 characters. */
export function safeFilename(title: string): string {
  // The `u` flag makes a character outside the BMP one match, so it becomes one `_`.
  return title.replace(/[^A-Za-z0-9 ._-]/gu, "_").slice(0, 100);
}

/** RFC 8187 encoding for `filename*`: percent-encoded UTF-8, with `'()*!` escaped too. */
function encodeExtValue(value: string): string {
  return encodeURIComponent(value).replace(
    /[!'()*]/g,
    (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`,
  );
}

export function contentDisposition(title: string): string {
  return `attachment; filename="${safeFilename(title)}.md"; filename*=UTF-8''${encodeExtValue(`${title}.md`)}`;
}

// `content` is never served as HTML: the get route returns it inside JSON, and the download
// route sends it as text/plain, as an attachment, with nosniff.
export function registerArtifactRoutes(app: FastifyInstance): void {
  app.get<{ Params: { wid: string } }>("/workspaces/:wid/artifacts", async (request) => {
    const wid = requireUuid(request.params.wid, "Workspace");
    const workspace = await app.db.query("SELECT 1 FROM workspaces WHERE id = $1", [wid]);
    if (workspace.rowCount === 0) throw new HttpError(404, "not_found", "Workspace not found");
    const { rows } = await app.db.query<ArtifactSummaryRow>(
      `SELECT id, workspace_id, thread_id, run_id, title, created_at, updated_at
       FROM artifacts WHERE workspace_id = $1 ORDER BY created_at DESC, id DESC`,
      [wid],
    );
    return rows;
  });

  app.get<{ Params: Params }>("/workspaces/:wid/artifacts/:id", async (request) => {
    const wid = requireUuid(request.params.wid, "Workspace");
    const id = requireUuid(request.params.id, "Artifact");
    const { rows } = await app.db.query<ArtifactRow>(
      `SELECT id, workspace_id, thread_id, run_id, title, content, created_at, updated_at
       FROM artifacts WHERE id = $1 AND workspace_id = $2`,
      [id, wid],
    );
    if (rows.length === 0) throw new HttpError(404, "not_found", "Artifact not found");
    return rows[0];
  });

  app.get<{ Params: Params }>("/workspaces/:wid/artifacts/:id/download", async (request, reply) => {
    const wid = requireUuid(request.params.wid, "Workspace");
    const id = requireUuid(request.params.id, "Artifact");
    const { rows } = await app.db.query<{ title: string; content: string }>(
      "SELECT title, content FROM artifacts WHERE id = $1 AND workspace_id = $2",
      [id, wid],
    );
    const artifact = rows[0];
    if (artifact === undefined) throw new HttpError(404, "not_found", "Artifact not found");
    return reply
      .header("Content-Type", "text/plain; charset=utf-8")
      .header("Content-Disposition", contentDisposition(artifact.title))
      .header("X-Content-Type-Options", "nosniff")
      .send(artifact.content);
  });

  app.patch<{ Params: Params; Body: { title: string } }>(
    "/workspaces/:wid/artifacts/:id",
    {
      schema: {
        body: {
          type: "object",
          properties: { title: { type: "string", minLength: 1, maxLength: 200 } },
          required: ["title"],
          additionalProperties: false,
        },
      },
    },
    async (request) => {
      const wid = requireUuid(request.params.wid, "Workspace");
      const id = requireUuid(request.params.id, "Artifact");
      const { rows } = await app.db.query<ArtifactRow>(
        `UPDATE artifacts SET title = $3 WHERE id = $2 AND workspace_id = $1
         RETURNING id, workspace_id, thread_id, run_id, title, content, created_at, updated_at`,
        [wid, id, request.body.title],
      );
      if (rows.length === 0) throw new HttpError(404, "not_found", "Artifact not found");
      return rows[0];
    },
  );

  app.delete<{ Params: Params }>("/workspaces/:wid/artifacts/:id", async (request, reply) => {
    const wid = requireUuid(request.params.wid, "Workspace");
    const id = requireUuid(request.params.id, "Artifact");
    const { rowCount } = await app.db.query("DELETE FROM artifacts WHERE id = $1 AND workspace_id = $2", [id, wid]);
    if (rowCount === 0) throw new HttpError(404, "not_found", "Artifact not found");
    return reply.status(204).send();
  });
}
