export interface Config {
  host: string;
  port: number;
  databaseUrl: string;
  uploadDir: string;
  agentUrl: string;
  internalToken: string;
  agentTimeoutMs: number;
  logger: boolean;
}

export const HOST = "127.0.0.1";
export const PORT = 3001;
export const WEB_ORIGIN = "http://localhost:3000";
export const DEFAULT_AGENT_URL = "http://127.0.0.1:8000";
/** How long a call to the agent may take before it counts as unavailable. */
export const AGENT_TIMEOUT_MS = 10_000;

/**
 * Builds the config from an environment object.
 * A missing DATABASE_URL, UPLOAD_DIR or INTERNAL_TOKEN stops start-up.
 */
export function loadConfig(env: NodeJS.ProcessEnv): Config {
  const databaseUrl = env.DATABASE_URL;
  if (!databaseUrl) throw new Error("DATABASE_URL is not set (see .env.example)");
  const uploadDir = env.UPLOAD_DIR;
  if (!uploadDir) throw new Error("UPLOAD_DIR is not set (see .env.example)");
  const internalToken = env.INTERNAL_TOKEN;
  if (!internalToken) throw new Error("INTERNAL_TOKEN is not set (see .env.example)");
  const agentUrl = (env.AGENT_URL || DEFAULT_AGENT_URL).replace(/\/+$/, "");
  return {
    host: HOST,
    port: PORT,
    databaseUrl,
    uploadDir,
    agentUrl,
    internalToken,
    agentTimeoutMs: AGENT_TIMEOUT_MS,
    logger: true,
  };
}
