import cors from "@fastify/cors";
import Fastify from "fastify";
import type { FastifyInstance } from "fastify";
import type pg from "pg";
import { createAgentClient } from "./agentClient.ts";
import { WEB_ORIGIN } from "./config.ts";
import type { Config } from "./config.ts";
import { createPool } from "./db.ts";
import { registerErrors } from "./errors.ts";
import { RunListener } from "./listener.ts";
import { registerArtifactRoutes } from "./routes/artifacts.ts";
import { registerDocumentRoutes } from "./routes/documents.ts";
import { registerEvalRoutes } from "./routes/evals.ts";
import { registerRunRoutes } from "./routes/runs.ts";
import { registerSearchRoutes } from "./routes/search.ts";
import { registerThreadRoutes } from "./routes/threads.ts";
import { registerWorkspaceRoutes } from "./routes/workspaces.ts";
import { registerSecurity } from "./security.ts";
import { RunStreams } from "./sse.ts";

declare module "fastify" {
  interface FastifyInstance {
    db: pg.Pool;
    runListener: RunListener;
    runStreams: RunStreams;
  }
}

/** Builds the API without listening, so tests can use `app.inject`. */
export async function buildApp(config: Config): Promise<FastifyInstance> {
  const app = Fastify({ logger: config.logger });

  const db = createPool(config.databaseUrl, app.log);
  app.decorate("db", db);
  app.addHook("onClose", async () => {
    await db.end();
  });

  // One LISTEN connection for every SSE stream. Open streams end before the server closes.
  const listener = new RunListener(config.databaseUrl, app.log);
  const streams = new RunStreams();
  app.decorate("runListener", listener);
  app.decorate("runStreams", streams);
  app.addHook("onReady", async () => {
    listener.start();
  });
  app.addHook("preClose", async () => {
    streams.endAll();
  });
  app.addHook("onClose", async () => {
    await listener.close();
  });

  registerSecurity(app, config.port);
  registerErrors(app);
  await app.register(cors, {
    origin: WEB_ORIGIN,
    methods: ["GET", "POST", "PATCH", "DELETE"],
    allowedHeaders: ["Content-Type", "X-TaskMaster"],
  });

  app.get(
    "/health",
    {
      schema: {
        response: {
          200: {
            type: "object",
            properties: { ok: { type: "boolean" } },
            required: ["ok"],
            additionalProperties: false,
          },
        },
      },
    },
    async () => ({ ok: true }),
  );

  registerWorkspaceRoutes(app, config.uploadDir);
  registerDocumentRoutes(app, config.uploadDir);
  registerThreadRoutes(app);
  registerRunRoutes(app, listener, streams);
  registerArtifactRoutes(app);
  registerEvalRoutes(app);
  registerSearchRoutes(
    app,
    createAgentClient({ baseUrl: config.agentUrl, token: config.internalToken, timeoutMs: config.agentTimeoutMs }),
  );

  return app;
}
