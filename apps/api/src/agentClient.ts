import { HttpError } from "./errors.ts";

/** Calls the agent's internal HTTP routes (contracts.md, Internal HTTP). */
export interface AgentClient {
  post<T>(path: string, body: unknown): Promise<T>;
}

export interface AgentClientOptions {
  baseUrl: string;
  token: string;
  timeoutMs: number;
}

function unavailable(message: string): HttpError {
  return new HttpError(502, "agent_unavailable", message);
}

/**
 * A client that sends JSON with `X-Internal-Token` and gives up after `timeoutMs`.
 * A network error, a timeout, a 5xx response or a body that is not JSON becomes 502
 * `agent_unavailable`. Any other non-2xx response is a bug on our side, so it becomes a 500.
 */
export function createAgentClient({ baseUrl, token, timeoutMs }: AgentClientOptions): AgentClient {
  return {
    async post<T>(path: string, body: unknown): Promise<T> {
      let response: Response;
      try {
        response = await fetch(`${baseUrl}${path}`, {
          method: "POST",
          headers: { "content-type": "application/json", "x-internal-token": token },
          body: JSON.stringify(body),
          signal: AbortSignal.timeout(timeoutMs),
        });
      } catch {
        throw unavailable("The agent service could not be reached");
      }
      if (response.status >= 500) {
        await response.body?.cancel();
        throw unavailable(`The agent service answered ${response.status}`);
      }
      if (!response.ok) {
        await response.body?.cancel();
        throw new Error(`agent ${path} answered ${response.status}`);
      }
      try {
        return (await response.json()) as T;
      } catch {
        throw unavailable("The agent service sent a reply that could not be read");
      }
    },
  };
}
