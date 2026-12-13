import type { FastifyInstance } from "fastify";
import type { AgentClient } from "../agentClient.ts";
import { HttpError } from "../errors.ts";
import { requireUuid } from "./workspaces.ts";

export interface SearchResult {
  chunk_id: string;
  document_id: string;
  filename: string;
  page: number;
  text: string;
  score: number;
}

export interface GraphEntity {
  id: string;
  name: string;
  kind: string;
}

export interface GraphRelation {
  id: string;
  source_id: string;
  target_id: string;
  type: string;
  document_id: string;
  filename: string;
  chunk_id: string;
  page: number;
  text: string;
}

function queryOf(name: string, maxLength: number) {
  return {
    type: "object",
    properties: { [name]: { type: "string", minLength: 1, maxLength } },
    required: [name],
  } as const;
}

/** Search and graph go through the agent, which owns the embeddings and the graph query. */
export function registerSearchRoutes(app: FastifyInstance, agent: AgentClient): void {
  async function requireWorkspace(wid: string): Promise<string> {
    requireUuid(wid, "Workspace");
    const { rowCount } = await app.db.query("SELECT 1 FROM workspaces WHERE id = $1", [wid]);
    if (rowCount === 0) throw new HttpError(404, "not_found", "Workspace not found");
    return wid;
  }

  app.get<{ Params: { wid: string }; Querystring: { q: string } }>(
    "/workspaces/:wid/search",
    { schema: { querystring: queryOf("q", 1000) } },
    async (request) => {
      const wid = await requireWorkspace(request.params.wid);
      const reply = await agent.post<{ results: SearchResult[] }>("/search", {
        workspace_id: wid,
        query: request.query.q,
      });
      return { results: reply.results };
    },
  );

  app.get<{ Params: { wid: string }; Querystring: { entity: string } }>(
    "/workspaces/:wid/graph",
    { schema: { querystring: queryOf("entity", 200) } },
    async (request) => {
      const wid = await requireWorkspace(request.params.wid);
      const reply = await agent.post<{ entities: GraphEntity[]; relations: GraphRelation[] }>("/graph", {
        workspace_id: wid,
        entity: request.query.entity,
      });
      return { entities: reply.entities, relations: reply.relations };
    },
  );
}
