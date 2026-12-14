# TaskMaster

TaskMaster is a single-user AI coworker that runs on one Windows laptop. You chat with a general-purpose agent that answers questions, drafts and plans, and researches on the web. Add documents in most office formats to a workspace, and it also searches them and follows the relationships between the people, projects and organizations they mention. It drafts artifacts, and asks before it writes any file or fetches a web page that no search returned.

> **Status: being built. Steps S01 to S24 of 25 are done.** The architecture is final and the build plan is written. Only the machine setup, `yarn doctor`, `yarn check:arch`, the database scripts, `yarn dev`, the bare agent service (a health check and the security checks), the web app's workspaces page (create, rename, delete) and each workspace's documents page (upload, live status, delete) and chat (threads, replies that stream in with each tool step shown, approval cards, a Stop button, and picking a run up again after a reload) and artifacts (a list with rename and delete, and a page that shows each artifact with a Download link), with chat messages and artifacts rendered as safe Markdown (no raw HTML, no remote images, only web and mail links), the OCR service (document extraction, `POST /extract`), the API's workspace, thread and document upload and delete routes, its run routes (start, cancel, approve) and the run event stream over SSE, its artifact routes (list, read, rename, delete, and download as a plain-text attachment), the agent graph that answers runs (it streams the model's reply, keeps each thread's history in a Postgres checkpoint, stops a run on cancel, and enforces the 15-call and 10-minute limits) and its tools (document search, the knowledge graph, reading pages, web search and page fetching through Tavily, saving artifacts, and writing files inside `WRITE_DIR`; each call runs only once, even when a run is retried; `write_file`, and a fetch of a URL that no search in the run returned, pause the run until it is approved or rejected, and an unanswered approval expires), search and graph lookups (the API asks the agent, which searches a workspace's chunks by meaning and by keyword, and walks its knowledge graph), the agent's job queue and worker lanes, with the `ingest` job (it saves a document's pages, splits them into chunks, embeds them and extracts entities and relations through the LLM), the stub LLM and the fake Tavily that tests use, the generator for the eval documents, the eval runner with the stub model (`yarn evals --stub`) and the `/evals` page that shows its scores, and the full-stack end-to-end test of the whole product with the stub model work so far; anything else in this README is marked *(planned, S<NN>)* with the step that builds it. To see how far the build has got, run:
>
> ```text
> git grep -n "^status:" -- docs/build/steps
> ```

## Contents

- [What it does](#what-it-does)
- [How it works](#how-it-works)
- [Design principles](#design-principles)
- [Repository layout](#repository-layout)
- [Requirements](#requirements)
- [Setup](#setup)
- [Everyday commands](#everyday-commands)
- [Configuration](#configuration)
- [Choosing a model](#choosing-a-model)
- [Testing and evals](#testing-and-evals)
- [Security and privacy](#security-and-privacy)
- [Performance and memory](#performance-and-memory)
- [How it is being built](#how-it-is-being-built)
- [Changing the design](#changing-the-design)
- [Not in v0](#not-in-v0)
- [Documentation](#documentation)

## What it does

- **A general assistant**: it answers from its own knowledge when that is enough, uses your documents when the question is about them, and the web for current or outside information. It says where each fact came from.
- **Web research**: `web_search` and `fetch_url` go through the Tavily API. Without a Tavily key, the agent works without the web.
- **Workspaces** keep each project's documents, chats, knowledge graph and artifacts separate.
- **Documents**: TXT, MD, PDF, DOC, DOCX, XLS, XLSX, PPT, PPTX, PNG, JPG and TIFF, up to 25 MB and 200 pages each.
  - Plain text and Markdown are read directly. Everything else goes through local OCR, including PDFs that already contain text, and spreadsheets.
- **Search**: each document is split into chunks and embedded locally, so the agent finds passages by meaning and cites the file and page.
- **Knowledge graph**: when a document is added, the model extracts the entities it mentions (people, organizations, projects and more) and the relations between them. The agent can follow these up to 2 hops, across documents.
- **Chat**: answers stream as they are written. A run keeps going if you close the tab, and picks up where it left off when you come back.
- **Artifacts**: the agent saves drafts inside TaskMaster, which you can read, rename, download and delete on the workspace's Artifacts tab.
- **Approvals**: writing a file to disk always waits for you to approve or reject it, and so does fetching a web page that no search in the same run returned. A pending approval survives a restart and expires after 24 hours. You answer on a card in the chat, which shows the file's path and content, or the full URL, as plain text.
- **Evals**: a fixed test suite scores OCR, retrieval, graph extraction, agent behavior and answer quality, so you can compare models on an `/evals` page.

## How it works

```mermaid
flowchart LR
  B["Browser"] --> W["Next.js :3000"]
  B -->|"REST + SSE"| A["Fastify :3001"]
  A -->|"rows, jobs, LISTEN"| D[("Postgres + pgvector :5432")]
  A -->|"search, graph view"| P["FastAPI + LangGraph :8000"]
  P -->|"rows, events, NOTIFY"| D
  P -->|"file"| O["OCR service :8001"]
  P --> L["LLM: API key or local"]
  P -->|"web_search, fetch_url"| T["Tavily API"]
```

| Part | Technology | Job |
| --- | --- | --- |
| `apps/web` | Next.js 16, React 19 | The interface: workspaces, documents, chat, approvals, artifacts and eval results. No business logic. |
| `apps/api` | Fastify 5, Node 26 LTS | The browser's only backend: CRUD, uploads, job submission and live events |
| `services/agent` | FastAPI, LangGraph 1.2, Python 3.14 | The agent graph and its tools, document ingestion, entity extraction and retrieval |
| `services/ocr` | FastAPI, LibreOffice 26.8, RapidOCR 3.10 | Turns documents into page images, then text. Stateless. |
| Postgres | Postgres 19, pgvector 0.8.7 | Stores everything: records, the job queue, live run events, vectors, the knowledge graph, agent checkpoints and eval results |

**Postgres is the only data store.** There is no Redis, no Neo4j and no separate vector database:

- **Jobs** are rows that the agent claims with `SELECT ... FOR UPDATE SKIP LOCKED`.
- **Live events** are rows, announced with `LISTEN`/`NOTIFY`.
- **Search** combines pgvector's nearest chunks with BM25 keyword scores from Postgres full-text search, in one SQL query. Keywords find exact values such as invoice numbers, which vector search misses.
- **The knowledge graph** is a pair of `entities` and `relations` tables, walked with a recursive SQL query.

**Adding a document:**

1. Fastify saves the file and queues an `ingest` job.
2. The agent sends it to the OCR service, unless it is `.txt` or `.md`.
3. The agent saves the pages, splits them into chunks, and embeds them locally with `bge-small-en-v1.5`.
4. The model extracts entities and relations from the chunks.
5. The document becomes `ready`.

**Sending a message:**

1. Fastify records a run and queues it.
2. The agent runs the LangGraph graph: call the model, pause for approval if any tool needs it, run the tools, and repeat. It writes events to Postgres as it goes.
3. Fastify streams those events to the browser over SSE.
4. Each thread has at most one active run. A run stops after 15 model calls or 10 minutes of running.

| Agent tool | Does | Needs approval |
| --- | --- | --- |
| `search_documents` | Hybrid search: by meaning (vectors) and by keyword (BM25), merged; top 5 chunks with page numbers | No |
| `query_graph` | Relations within 2 hops of an entity, with their source text | No |
| `read_document` | One document's text, by page range | No |
| `web_search` | Searches the web through Tavily: titles, URLs and short extracts | No |
| `fetch_url` | One web page's main text, extracted by Tavily | Only for a URL that no search in the same run returned |
| `save_artifact` | Saves a draft inside TaskMaster | No |
| `write_file` | Writes a file inside one configured folder | **Yes** |

## Design principles

- **Local first.** Everything runs natively on Windows, with no Docker. OCR and embeddings never leave the laptop.
- **One database.** Postgres holds all state, so there is one thing to back up and one transaction boundary.
- **The model is never trusted with side effects.** The approval check is code, not a prompt. Document text is treated as data, the model never writes queries, and tools with side effects are safe to run twice.
- **Deterministic where it can be.** Every model call uses `temperature=0` and `seed=7`. Tests use a scripted stub model, and lists have stable ordering. Parallel OCR produces exactly the same text as single-process OCR.
- **Measured, not assumed.** Version choices, OCR speed and memory use were checked on the target laptop. The [architecture](docs/architecture.md#what-was-tested) lists what was tested and what wasn't.

## Repository layout

What exists today:

```text
AGENTS.md                      how coding agents work through the build steps
CLAUDE.md                      imports AGENTS.md for Claude Code
package.json, yarn.lock        the Yarn workspace root and its commands
.env.example                   every setting, with placeholder values
tsconfig.base.json             shared TypeScript settings
pyrightconfig.json             lets the editor resolve each service's venv
scripts/doctor.mjs             yarn doctor: checks the installation
scripts/py.mjs                 runs a service's Python from the repository root
scripts/check-architecture.mjs yarn check:arch, with its tests beside it
scripts/check-static.mjs       yarn check:static: ruff, type checks and a JSON check over the whole repository
scripts/db.mjs                 yarn db:migrate and yarn db:reset, with its tests beside it
scripts/dev.mjs                yarn dev: starts web, API, agent and OCR together
scripts/health.mjs             waits until all four services answer
db/schema.sql                  the whole Postgres schema
apps/web/                      the Next.js app so far: the workspaces, documents, chat, artifacts and evals pages, the safe Markdown renderer, the CSP and Host check, the API client, Playwright tests
apps/api/                      the Fastify API so far: health check, security checks, workspaces, threads, documents, runs and their SSE event stream, artifacts, search and graph, and the eval results
services/agent/                the agent service so far: health and security checks, the job queue and worker lanes, ingestion (pages, chunks, embeddings, entity extraction), the LLM client, search and the graph walk, the agent graph and run handler (streamed replies, cancel, limits), its tools with the Tavily client, approvals, `write_file`, and the sweep that expires unanswered approvals
services/agent/tests/stub_llm.py   the scripted stub LLM that tests use instead of a real model
services/agent/tests/fake_tavily.py   a fake Tavily with fixed pages, so tests never reach the web
services/ocr/                  the OCR service: health and security checks, and POST /extract (LibreOffice, RapidOCR, 2 workers)
evals/make_documents.py        generates the eval documents and their expected text
evals/runner.py                yarn evals: ingests the documents, runs the cases, stores the scores
evals/cases.json               the 25 eval cases; stub_script.json, web_pages.json and judge_prompt.md beside it
evals/documents/               the generated corpus (Halvorsen Instruments) and its truth/ files
docs/architecture.md           the final design
docs/build/README.md           build rules, step index, implementation choices
docs/build/contracts.md        ports, environment, APIs, payloads, events
docs/build/steps/              S01 to S25, one file per step, each with a status
docs/build/progress.md         what each finished step built
docs/build/allowed-dependencies.json   every dependency the code may declare
```

What the build steps add:

```text
services/agent/      the LangGraph agent, ingestion and retrieval, on top of the skeleton
```

## Requirements

TaskMaster targets one Windows 11 laptop. Minimum versions:

| Software | Version | Notes |
| --- | --- | --- |
| Windows | 11 | LibreOffice 26.8 needs Windows 10 or newer |
| Node | 26.13.1 LTS | |
| Yarn | 4.19.0 | Through corepack |
| Python | 3.14.10 | **Not 3.15:** onnxruntime has no Python 3.15 wheels yet |
| Postgres | 19.0 | EDB installer, until winget offers it |
| pgvector | 0.8.7 | Built from source with the Visual Studio 2026 C++ tools |
| LibreOffice | 26.8.3 | |
| Ollama | 0.40.19 | Optional, only for a local model |

Plan on 2.5 to 4 GB of free memory while a document is being OCR'd, plus the model's own needs if it runs locally. See [Performance and memory](#performance-and-memory).

## Setup

> All six steps work today. The app at step 6 has the workspaces, documents, chat, artifacts and evals pages.

**1. Install the services.** Most need administrator rights. Full instructions are in [S01](docs/build/steps/S01-machine-setup.md) and in the architecture's [Installing the services](docs/architecture.md#installing-the-services).

```text
winget install -e --id Python.Python.3.14
winget install -e --id TheDocumentFoundation.LibreOffice
winget install -e --id Ollama.Ollama          # optional
```

Then:

1. Install Postgres 19 with the EDB installer.
2. Build pgvector 0.8.7 from source.
3. Limit Postgres to `localhost` with password logins.
4. Create the `taskmaster` role.
5. Create the folders `C:\taskmaster-data\uploads`, `C:\taskmaster-data\out` and `C:\taskmaster-data\models`.

**2. Keep the repository out of OneDrive.**

**3. Configure.**

```text
copy .env.example .env
node -e "console.log(require('crypto').randomBytes(32).toString('hex'))"
```

Fill in `.env`. Put the generated value in `INTERNAL_TOKEN`, and add your database passwords and model settings.

**4. Install the dependencies** from the committed lockfiles. The `-dev` files add pytest and ruff, which `yarn test` needs:

```text
yarn install --immutable
py -3.14 -m venv services\agent\.venv
services\agent\.venv\Scripts\pip install --require-hashes -r services\agent\requirements.txt -r services\agent\requirements-dev.txt
py -3.14 -m venv services\ocr\.venv
services\ocr\.venv\Scripts\pip install --require-hashes -r services\ocr\requirements.txt -r services\ocr\requirements-dev.txt
```

**5. Check, create the databases, and download the local models.** `yarn doctor`, `yarn db:reset` and both warm-ups work today:

```text
yarn doctor
yarn db:reset --all
node scripts/py.mjs agent -m app.warmup
node scripts/py.mjs ocr -m app.warmup
```

**6. Run it**, then open <http://localhost:3000>. Use `localhost`, not `127.0.0.1`: the API only accepts requests from that origin.

```text
yarn dev
```

## Everyday commands

| Command | Does |
| --- | --- |
| `yarn doctor` | Checks every installation, version and setting, and prints what is missing. `--strict` also requires the model endpoint to answer. |
| `yarn check:arch` | Checks that the code still matches the architecture |
| `yarn check:static` | Runs `ruff check` and `ruff format --check` on both Python services, `yarn typecheck`, `pyright` on all Python code, and a parse check on every `.json` file. Needs no service or database. Lists every error in one run. |
| `yarn dev` | Starts web, API, agent and OCR together. Stopping it, or a crash of any one of them, stops all four. |
| `node scripts/health.mjs` | Waits up to 60 seconds for all four services to answer, while `yarn dev` runs in another terminal. Exits 0 when they do. |
| `yarn db:migrate` | Applies `db/schema.sql` to an empty database |
| `yarn db:reset [--main\|--test\|--eval\|--all]` | Drops and recreates databases. **Deletes their data.** |
| `yarn test` | Runs every workspace's tests: the API, agent and OCR services (about 4 minutes measured) |
| `yarn typecheck` | Type-checks the TypeScript workspaces (web and API) |
| `yarn e2e` | Runs the Playwright end-to-end tests. It starts its own `yarn dev --e2e` (stop any other `yarn dev` first). Run `yarn workspace @taskmaster/web playwright install chromium` once beforehand. It runs the smoke tests, the chat, workspace, document and rendering tests, and one full-stack test of the whole product with real OCR and LibreOffice (21 tests, about 60 to 70 seconds measured), with the stub model running on port 8099. It resets the test database before the services start; the chat, rendering and full-stack tests work in workspaces of their own and delete them afterwards. |
| `yarn evals [--stub] [--layer <name>] [--case <id>]` | Runs the eval suite and stores the scores, which the `/evals` page shows. Needs the OCR service running (start `yarn dev` first). `--stub` uses the stub model and skips the graph and answer layers (about 30 seconds measured). `--layer` runs one layer, and `--case` (repeatable) runs only the named cases. Without `--stub` it uses your `LLM_*` model and `JUDGE_*` judge (about 4.5 minutes measured with `openai/gpt-oss-120b` on Groq); a case that hits the provider's rate limit is run again after a wait. Acceptance thresholds come in *(planned, S25)*. |

v0 has no incremental migrations: the schema is applied whole, so `db:reset` is how the schema changes during the build.

## Configuration

All settings live in `.env` at the repository root, which is never committed. `.env.example` lists every variable, and [contracts.md](docs/build/contracts.md#ports-and-environment) describes each one with its default. The main groups:

| Group | Variables |
| --- | --- |
| Databases | `DATABASE_URL`, `TEST_DATABASE_URL`, `EVAL_DATABASE_URL`, `PG_ADMIN_URL` |
| Folders | `UPLOAD_DIR`, `WRITE_DIR` (the only folder `write_file` can write to), `MODEL_CACHE_DIR` |
| Services | `INTERNAL_TOKEN`, `AGENT_URL`, `OCR_URL`, `SOFFICE_PATH` |
| Model | `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, and optionally `JUDGE_*` for eval judging |
| Web | `TAVILY_API_KEY` (empty turns the web tools off), `TAVILY_BASE_URL`, `WEB_TIMEOUT_SECONDS` (30) |
| Limits | `RUN_LLM_CALL_LIMIT` (15), `RUN_TIME_LIMIT_SECONDS` (600), `APPROVAL_TIMEOUT_SECONDS` (86400) |
| Jobs and events | `JOB_POLL_SECONDS`, `JOB_LOCK_SECONDS`, `JOB_HEARTBEAT_SECONDS`, `JOB_MAX_ATTEMPTS`, `RUN_EVENTS_TTL_SECONDS` |
| OCR | `OCR_WORKERS` (2), `OCR_THREADS_PER_WORKER` (4), `OCR_TIMEOUT_SECONDS` (120) |

| Service | Port, bound to `127.0.0.1` |
| --- | --- |
| Web | 3000 |
| API | 3001 |
| Agent | 8000 |
| OCR | 8001 |
| Postgres | 5432 |
| Stub model (tests only) | 8099 |

## Choosing a model

TaskMaster talks to models through one OpenAI-compatible client, so switching between a hosted and a local model changes only `.env`:

| Setting | Hosted model | Local model (Ollama) |
| --- | --- | --- |
| `LLM_BASE_URL` | The provider's OpenAI-compatible endpoint, for Groq `https://api.groq.com/openai/v1` | `http://localhost:11434/v1` |
| `LLM_API_KEY` | Your key | Any placeholder |
| `LLM_MODEL` | The provider's model name, for example `openai/gpt-oss-120b` | For example `qwen3.5:4b` or `qwen3.5:9b` |

- **The default is `openai/gpt-oss-120b` on Groq.** `.env.example` and the agent's built-in defaults use it.

- The model must support tool calling and JSON output.
- Run `yarn evals` before relying on a new model. Its acceptance thresholds are in [S25](docs/build/steps/S25-real-model-acceptance.md).
- Small local models judge answers poorly, so `JUDGE_BASE_URL`, `JUDGE_API_KEY` and `JUDGE_MODEL` can send eval judging to a different model.
- `qwen3.5:4b` is about a 3.4 GB download and `qwen3.5:9b` about 6.6 GB, and each needs about 2 GB more memory than that. On this laptop, a hosted model is the practical day-to-day choice.

## Testing and evals

Everything in this section works today, except the acceptance thresholds for a real model *(planned, S25)*: `yarn evals --stub` and the `/evals` page, the generated eval documents (`node scripts/py.mjs ocr evals/make_documents.py` rewrites them identically), the `yarn check:arch` tests, the schema tests, the API tests (security, workspaces, threads, documents, runs, the SSE stream and its listener, artifacts and their safe download, and search and graph with the agent mocked), the agent and OCR security tests, the agent's job queue, run event, chunking and ingestion tests (against the test database; ingestion uses the local embedding model, with OCR faked), the stub LLM and entity extraction tests (the LLM is scripted), the search and graph tests (on the eval documents), the agent graph and run tests (streaming, cancel, limits, history and retries, with the stub LLM), the agent tool tests (the document tools, `save_artifact`, and each call running once) and web tool tests (against a fake Tavily), the approval tests (approve, reject, expiry, cancel, a restart, and a crash right after a file is written) and the `write_file` path tests (including a real junction), the OCR extraction tests (accuracy on the eval documents, limits, parallel workers; about 90 to 110 seconds measured, and they run LibreOffice), and the web smoke, workspace, document, chat and rendering tests, and the full-stack test; the chat tests cover streaming, approve and reject, Stop, a blocked second message, and a reload partway through a reply, and the rendering tests check that remote images, raw HTML and `javascript:` links in an artifact or a chat reply load nothing and make no link, and that Download returns an attachment. The full-stack test creates a workspace, uploads a Markdown file, a PDF and a spreadsheet through real OCR and LibreOffice, asks a question that runs a search, approves a file write, saves and downloads an artifact, deletes the PDF (search and the graph then find nothing from it), and deletes the workspace and its upload folder. Run them with `node --test scripts/check-architecture.test.mjs`, `node --env-file=.env --test scripts/db.test.mjs`, `yarn test` and `yarn e2e`.

**Tests** never call a real model or the internet. They use a scripted, OpenAI-compatible stub model and a separate `taskmaster_test` database. `yarn dev --e2e` runs the stub on `127.0.0.1:8099`; the agent's pytest suite starts its own copy on a free port.

| Layer | Tool |
| --- | --- |
| API | `node:test` with Fastify's `inject` |
| Agent and OCR | pytest |
| Interface and full stack | Playwright, against `yarn dev --e2e` |

**Evals** run 25 fixed cases against a corpus of generated documents about a fictional company. They use the `taskmaster_eval` database and store their scores in the main database, where the `/evals` page shows them.

| Layer | Checks |
| --- | --- |
| OCR | Character accuracy on PDF, DOCX, PPTX and a synthetic scan; exact cell values from XLSX |
| Retrieval | The right chunk is in the top 5 |
| Graph | The expected relations were extracted |
| Agent | The right tool is used, facts are present, nothing is written without approval, injected instructions are ignored, and replies contain no remote resources |
| Answer quality | A judge model scores whether each answer is supported by its sources |

The web is always faked: a fake Tavily serves fixed pages, one of them with injected instructions, so scores never depend on the live web. `yarn evals --stub` runs every layer that doesn't need a real model; today all its OCR and retrieval cases pass, and 8 of the 9 agent cases (the stub cannot answer "Who funds Project Kestrel?"). Every bug found later becomes a new eval case.

## Security and privacy

v0 has no login, so the design assumes that **only you use this machine**. Within that limit:

- **Local-only access.** Binding every port to `127.0.0.1` keeps other machines out, but websites open in your browser can still send requests to it. So every service also checks:
  - the `Host` header, which blocks DNS rebinding
  - for the API: CORS allows only `http://localhost:3000`, and every write request must carry `X-TaskMaster: 1`
  - for the agent and OCR services: every request must carry `INTERNAL_TOKEN`
- **Approvals are enforced in code.** Nothing a document or web page says can make the agent skip one. A `fetch_url` of a URL that no search returned needs approval, because injected text could put your data in a URL. `write_file` is limited to `WRITE_DIR`, and rejects path tricks such as `..`, drive letters, UNC paths, reserved names, and junctions that lead outside.
- **Model output is rendered as untrusted.** Raw HTML is removed, remote images are never loaded, and a Content Security Policy blocks remote resources. Artifacts are never served as HTML.
- **LibreOffice opens uploaded files with your Windows permissions.** It runs with macros disabled, its own profile and a timeout, but you should still upload only documents you would open yourself.
- **What leaves the laptop:**
  - With a hosted model, the text of your messages and of retrieved passages goes to that provider.
  - With a Tavily key, web search queries and fetched URLs go to Tavily. The agent never connects to a web page itself.
  - With a local model and no Tavily key, nothing leaves the laptop.
  - OCR and embeddings always run locally.

## Performance and memory

**OCR speed.** OCR runs on the CPU, with 2 worker processes of 4 threads each. Measured on this laptop with dense synthetic pages:

| Setup | Per page | 200-page document |
| --- | --- | --- |
| 1 process, default threads | 8.4 s | About 28 minutes |
| **2 workers × 4 threads (used)** | **3.6 s** | **About 12 minutes** |

Every setup tested produced byte-identical text. More workers would be slightly faster but would use too much memory.

**Memory.** These are estimates, except for the measured OCR worker figures:

| Part | Memory |
| --- | --- |
| Postgres | 0.2 to 0.3 GB |
| Fastify | About 0.1 GB |
| Next.js dev server | 0.5 to 1 GB |
| Agent, with the embedding model | 0.3 to 0.8 GB |
| OCR service | About 0.4 GB idle, up to 1.4 GB during OCR |
| LibreOffice, while converting | 0.2 to 0.4 GB more |

That comes to 2.5 to 4 GB in total while a document is being OCR'd. If memory is short, set `OCR_WORKERS=1`: OCR is slower, but the text stays the same.

## How it is being built

The build is split into 25 steps, each small enough for a coding agent to finish within one session's context. The steps are designed to be deterministic: two agents following the same step should produce the same behavior and pass the same tests.

| Steps | Builds |
| --- | --- |
| S01 to S06 | Machine setup, repository skeleton, schema, and skeletons of all four services |
| S07 to S15 | Workspaces, the OCR service, uploads, the job queue, ingestion, extraction, search and graph, runs and SSE |
| S16 to S19 | The agent graph, tools, approvals and artifacts |
| S20 to S22 | The web interface |
| S23 to S25 | Evals, full-stack tests, and acceptance with a real model |

**How each step works:**

- Each step file in [docs/build/steps/](docs/build/steps/) lists the files it creates, what to build exactly, and the commands that prove it works.
- It has a `status` field: `not-started`, `in-progress`, `blocked` or `done`.
- An agent reads only [AGENTS.md](AGENTS.md), the [build rules](docs/build/README.md), [progress.md](docs/build/progress.md), the current step, and the contract sections that step links.
- When a step is finished, the agent:
  1. runs its Verify commands, `yarn check:arch` and `yarn check:static`
  2. updates this README to match what now exists
  3. records what it built and any deviations in `progress.md`
  4. sets the status to `done`
  5. stops, leaving every change uncommitted
- You review the changes and make one commit per step, as `S<NN>: <title>`. The agent never commits or pushes.
- Lockfiles are committed and installs are reproducible. Tests use only the stub model.

To build the next step, open an agent session in this repository and ask it to continue the build. [AGENTS.md](AGENTS.md) tells it which step is next.

## Changing the design

[docs/architecture.md](docs/architecture.md) is the source of truth. Anything that would make the code differ from it is an **architecture change**, for example:

- a component, port or data store
- a library or version
- where data goes
- a security control
- what a tool may do
- a behavior the architecture describes

An architecture change needs your agreement before any code is written. It is committed on its own as `ARCH: <summary>`, with the architecture's revision number bumped, and the plan files and code follow it. [AGENTS.md](AGENTS.md#architecture-changes) describes the procedure.

`yarn check:arch` enforces the parts that can be checked automatically:

- dependencies against [allowed-dependencies.json](docs/build/allowed-dependencies.json)
- bind addresses and ports
- no Docker, Redis or Neo4j
- parameterized SQL only
- safe rendering
- no real network in tests
- `architecture.md` committed only on its own

## Not in v0

| Left out | Added when |
| --- | --- |
| Login and multiple users | Anyone else uses it, or it leaves the laptop |
| Google and GitHub connectors | The core loop passes its evals |
| Code execution | There is a sandbox to run it in |
| Multiple agents | One graph with these tools fails cases it should pass |
| A separate queue, graph database or vector database | Postgres becomes measurably too slow for that job |
| Reranking search results with a cross-encoder model | The retrieval evals show the right passage missing from the top 5 |

## Documentation

| Document | Read it for |
| --- | --- |
| [docs/architecture.md](docs/architecture.md) | The complete design, versions, measurements and what was tested |
| [docs/build/README.md](docs/build/README.md) | Build rules, the step index, and implementation choices G1 to G15 |
| [docs/build/contracts.md](docs/build/contracts.md) | Ports, environment variables, REST and internal APIs, job payloads, run events and run status changes |
| [docs/build/steps/](docs/build/steps/) | The 25 build steps |
| [docs/build/progress.md](docs/build/progress.md) | What has been built so far, and how it differed from the plan |
| [AGENTS.md](AGENTS.md) | Instructions for coding agents |
