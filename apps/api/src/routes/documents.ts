import crypto from "node:crypto";
import { createWriteStream } from "node:fs";
import fs from "node:fs/promises";
import path from "node:path";
import { Transform } from "node:stream";
import { pipeline } from "node:stream/promises";
import multipart from "@fastify/multipart";
import type { FastifyInstance } from "fastify";
import { HttpError } from "../errors.ts";
import { enqueueJob } from "../jobs.ts";
import { requireUuid } from "./workspaces.ts";

export interface DocumentRow {
  id: string;
  workspace_id: string;
  filename: string;
  extension: string;
  size_bytes: string;
  status: string;
  error: string | null;
  page_count: number | null;
  created_at: Date;
  updated_at: Date;
}

const MAX_BYTES = 26214400;
const EXTENSIONS = new Set([
  "txt",
  "md",
  "pdf",
  "doc",
  "docx",
  "xls",
  "xlsx",
  "ppt",
  "pptx",
  "png",
  "jpg",
  "jpeg",
  "tif",
  "tiff",
]);

const COLUMNS = "id, workspace_id, filename, extension, size_bytes, status, error, page_count, created_at, updated_at";

/** The part of a client-supplied name after the last slash or backslash. Never used as a path. */
function baseName(filename: string): string {
  return filename.split(/[\\/]/).pop() ?? "";
}

function extensionOf(name: string): string {
  const dot = name.lastIndexOf(".");
  return dot < 0 ? "" : name.slice(dot + 1).toLowerCase();
}

/** `size_bytes` is a bigint, which `pg` returns as a string. The API returns a number. */
function present(row: DocumentRow): Omit<DocumentRow, "size_bytes"> & { size_bytes: number } {
  return { ...row, size_bytes: Number(row.size_bytes) };
}

export function registerDocumentRoutes(app: FastifyInstance, uploadDir: string): void {
  // Registered in this plugin's scope, so only the documents routes parse multipart bodies.
  void app.register(async (scope) => {
    await scope.register(multipart, { limits: { fileSize: MAX_BYTES, files: 1 } });

    scope.post<{ Params: { wid: string } }>("/workspaces/:wid/documents", async (request, reply) => {
      const wid = requireUuid(request.params.wid, "Workspace");
      const workspace = await app.db.query("SELECT 1 FROM workspaces WHERE id = $1", [wid]);
      if (workspace.rowCount === 0) throw new HttpError(404, "not_found", "Workspace not found");
      if (!request.isMultipart()) throw new HttpError(400, "bad_request", "Expected a multipart upload");

      const part = await request.file();
      if (part === undefined || part.fieldname !== "file") {
        throw new HttpError(400, "bad_request", "Expected one file in the field 'file'");
      }

      // 1. The extension.
      const filename = baseName(part.filename);
      const extension = extensionOf(filename);
      if (filename.length < 1 || filename.length > 255) {
        part.file.resume();
        throw new HttpError(400, "bad_request", "The file name must be 1 to 255 characters");
      }
      if (!EXTENSIONS.has(extension)) {
        part.file.resume();
        throw new HttpError(415, "unsupported_type", `Files of type ".${extension}" are not accepted`);
      }

      // 2. Stream to a temporary file, hashing and counting on the way.
      const workspaceDir = path.join(uploadDir, wid);
      await fs.mkdir(workspaceDir, { recursive: true });
      const temp = path.join(workspaceDir, `.incoming-${crypto.randomBytes(12).toString("hex")}`);
      let final: string | undefined;
      let committed = false;
      const client = await app.db.connect();
      try {
        const hash = crypto.createHash("sha256");
        let size = 0;
        const meter = new Transform({
          transform(chunk: Buffer, _encoding, callback) {
            hash.update(chunk);
            size += chunk.length;
            callback(null, chunk);
          },
        });
        try {
          await pipeline(part.file, meter, createWriteStream(temp, { flags: "wx" }));
        } catch (err) {
          if ((err as { code?: string }).code === "FST_REQ_FILE_TOO_LARGE") throw tooLarge();
          throw err;
        }
        if (part.file.truncated) throw tooLarge();
        if (size === 0) throw new HttpError(400, "bad_request", "The file is empty");

        // 3. Insert the document and its job in one transaction.
        await client.query("BEGIN");
        const inserted = await client.query<DocumentRow>(
          `INSERT INTO documents (workspace_id, filename, extension, size_bytes, sha256)
           VALUES ($1, $2, $3, $4, $5) RETURNING ${COLUMNS}`,
          [wid, filename, extension, size, hash.digest("hex")],
        );
        const document = inserted.rows[0]!;
        await enqueueJob(client, wid, "ingest", { document_id: document.id });

        // 4. Move the file into place, then commit.
        final = path.join(workspaceDir, `${document.id}.${extension}`);
        await fs.rename(temp, final);
        await client.query("COMMIT");
        committed = true;
        return await reply.status(201).send(present(document));
      } catch (err) {
        if ((err as { code?: string }).code === "23503") {
          // The workspace was deleted while the file was arriving.
          throw new HttpError(404, "not_found", "Workspace not found");
        }
        throw err;
      } finally {
        if (!committed) {
          await client.query("ROLLBACK").catch(() => undefined);
          await fs.rm(temp, { force: true });
          if (final !== undefined) await fs.rm(final, { force: true });
        }
        client.release();
      }
    });

    scope.get<{ Params: { wid: string } }>("/workspaces/:wid/documents", async (request) => {
      const wid = requireUuid(request.params.wid, "Workspace");
      const workspace = await app.db.query("SELECT 1 FROM workspaces WHERE id = $1", [wid]);
      if (workspace.rowCount === 0) throw new HttpError(404, "not_found", "Workspace not found");
      const { rows } = await app.db.query<DocumentRow>(
        `SELECT ${COLUMNS} FROM documents WHERE workspace_id = $1 ORDER BY created_at DESC, id DESC`,
        [wid],
      );
      return rows.map(present);
    });

    scope.get<{ Params: { wid: string; id: string } }>("/workspaces/:wid/documents/:id", async (request) => {
      const wid = requireUuid(request.params.wid, "Workspace");
      const id = requireUuid(request.params.id, "Document");
      const { rows } = await app.db.query<DocumentRow>(
        `SELECT ${COLUMNS} FROM documents WHERE id = $1 AND workspace_id = $2`,
        [id, wid],
      );
      if (rows.length === 0) throw new HttpError(404, "not_found", "Document not found");
      return present(rows[0]!);
    });

    scope.delete<{ Params: { wid: string; id: string } }>("/workspaces/:wid/documents/:id", async (request, reply) => {
      const wid = requireUuid(request.params.wid, "Workspace");
      const id = requireUuid(request.params.id, "Document");
      const client = await app.db.connect();
      let extension: string;
      try {
        await client.query("BEGIN");
        // Pages, chunks and relations go with the document (ON DELETE CASCADE).
        const deleted = await client.query<{ extension: string }>(
          "DELETE FROM documents WHERE id = $1 AND workspace_id = $2 RETURNING extension",
          [id, wid],
        );
        if (deleted.rowCount === 0) {
          throw new HttpError(404, "not_found", "Document not found");
        }
        extension = deleted.rows[0]!.extension;
        await client.query(
          `DELETE FROM entities e WHERE e.workspace_id = $1 AND NOT EXISTS (
             SELECT 1 FROM relations r WHERE r.source_entity_id = e.id OR r.target_entity_id = e.id)`,
          [wid],
        );
        await client.query("COMMIT");
      } catch (err) {
        await client.query("ROLLBACK").catch(() => undefined);
        throw err;
      } finally {
        client.release();
      }
      // The rows are gone. Now the file.
      await fs.rm(path.join(uploadDir, wid, `${id}.${extension}`), { force: true });
      return reply.status(204).send();
    });
  });
}

function tooLarge(): HttpError {
  return new HttpError(413, "too_large", "The file is larger than 25 MB");
}
