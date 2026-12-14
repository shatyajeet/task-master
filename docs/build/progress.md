# Build progress

What each finished step actually built, so an agent starting the next step knows the state of the code without reading all of it. Read this before starting any step.

The agent that finishes a step adds that step's entry at the bottom, in the same commit as the code.

## How to write an entry

- Keep each entry under 20 lines. Link to files; don't paste code.
- Record facts a later step needs: names, entry points, commands, versions the lockfile resolved, and anything surprising.
- **Deviations** are anything that differs from the step file: a different file name, an API that didn't behave as the plan assumed, an extra helper. Say why for each one. If there were none, write "None".
- **Plan files changed** lists every edit to `contracts.md`, a later step file, `allowed-dependencies.json` or `check-architecture.mjs` made in this step, each agreed with the user. If there were none, write "None".
- **README** is required. Either list the README sections this step changed, or write `no change needed` with the reason.
- **Architecture impact** is required. Either name the architecture sections you checked this step's work against and confirm it matches them, or name the `ARCH:` commit the user agreed to. An entry without it is incomplete, and so is the step.

Template:

```markdown
### S<NN> · <title> (<YYYY-MM-DD>)

- **Built:** what now exists and works, in one to three lines.
- **Key files:** [path](../../path), [path](../../path)
- **Commands:** new or changed commands, if any.
- **Deviations:** None. | What differs from the step file, and why.
- **Plan files changed:** None. | `contracts.md` § Fastify REST API: what changed. `S12`: what changed.
- **README:** Updated § Everyday commands, § Setup; status block now S01 to S<NN>. | No change needed: <reason>.
- **Architecture impact:** None; matches § OCR service, § Local-only access. | Agreed change in commit `ARCH: <summary>`.
- **Notes for later steps:** what the next steps should know, if anything.
```

## Entries

### S01 · Machine setup (2026-11-29)

- **Built:** The laptop now has Postgres 19.0 on `localhost` only, pgvector 0.8.7, Python 3.14.10, LibreOffice 26.8.3.1, Node v26.13.1, the `taskmaster` role, and the three folders under `C:\taskmaster-data`. The repository is outside OneDrive. No repository code changed.
- **Key files:** [S01-machine-setup.md](steps/S01-machine-setup.md)
- **Commands:** None. Run `py -3.14` for Python until S02 adds `scripts/py.mjs`.
- **Deviations:**
  - Python 3.14 came from the Python install manager (`py install`), not `winget`, because it was already in place. `py -3.14 --version` reports 3.14.10.
  - `pg_hba.conf` has only the two loopback `host` lines, so local-socket and replication lines were removed (the step says to keep only these two). The originals are saved beside the files as `*.bak-s01`.
  - `soffice --version` prints nothing in a console on Windows, so 26.8.3.1 was read from the exe's file version.
  - The user ran the `psql` Verify command with the `postgres` password, which the agent does not have. It printed `19.0`, `localhost` and `0.8.7`. The user created the `taskmaster` role, and the agent did not check its login.
- **Plan files changed:** None.
- **README:** No change needed: S02 is not done yet, so the status block stays as is, and the setup text still matches the machine.
- **Architecture impact:** None; matches § Installing the services.
- **Notes for later steps:**
  - Postgres data folder is `C:\Program Files\PostgreSQL\19\data`.
  - pgvector was built in `%TEMP%\pgvector`, which can be deleted.
  - `PG_ADMIN_URL` and the `taskmaster` password go in `.env` (S02 onward), never in a commit.

### S02 · Repository skeleton and doctor (2026-11-29)

- **Built:** The Yarn 4.19.0 workspace root, `.env.example`, `yarn doctor` (8 checks), `scripts/py.mjs`, and `yarn check:arch` with rules A1 to A9. `yarn install` resolved `pg` 8.23.1 and `typescript` 5.9.3.
- **Key files:** [package.json](../../package.json), [doctor.mjs](../../scripts/doctor.mjs), [py.mjs](../../scripts/py.mjs), [check-architecture.mjs](../../scripts/check-architecture.mjs), [check-architecture.test.mjs](../../scripts/check-architecture.test.mjs), [.env.example](../../.env.example)
- **Commands:** `yarn doctor [--strict]`, `yarn check:arch [--root <dir>]`, `node --test scripts/check-architecture.test.mjs` (41 tests), `node scripts/py.mjs <agent|ocr> <args>`. The other scripts in `package.json` point at files that S03, S06 and S23 create.
- **Deviations:**
  - The LibreOffice check reads the version from the exe's file properties and never runs `soffice.exe --version`. On Windows that command opens a console window and prints nothing (also found in S01).
  - The source rules A2 to A7 skip `scripts/check-architecture.mjs` and its test, because they must spell out the forbidden patterns. Their manifests and rules A1, A8 and A9 still apply.
  - A2 also accepts `--hostname 127.0.0.1` as well as `-H`. A4 also scans `package.json` scripts. A5 also covers `executemany(`. A violation is reported once per rule per line.
  - `.gitignore` also lists `.yarn/install-state.gz`, a Yarn cache file.
  - The model-endpoint check warned in the final run (it could not reach the configured endpoint). The step makes that a warning unless `--strict`.
- **Plan files changed:** None.
- **README:** Updated the status block (now S01 to S02), § Repository layout, § Setup, § Everyday commands and § Testing and evals, with *(planned, S<NN>)* marks on everything that does not work yet.
- **Architecture impact:** None; matches § Local-only access, § Components and the fixed ports. The checker only reads the architecture's rules.
- **Notes for later steps:**
  - `.env` is git-ignored and holds real passwords. The agent never reads it, and the doctor reads only its key names.
  - `check:arch` reads files with `git ls-files`, so new files count as soon as they exist, even before `git add`.
  - Any new test fixture that needs a non-loopback URL must use a host ending in `.example`.

### S03 · Postgres schema and database scripts (2026-11-29)

- **Built:** `db/schema.sql` (15 tables, the `langgraph` schema, the `vector` extension, the `touch_updated_at` trigger), `yarn db:migrate` and `yarn db:reset [--main|--test|--eval|--all]`. All three databases were reset and the schema applied to each.
- **Key files:** [schema.sql](../../db/schema.sql), [db.mjs](../../scripts/db.mjs), [db.test.mjs](../../scripts/db.test.mjs)
- **Commands:** `yarn db:reset --all`, `yarn db:migrate` (exits 1 on a database that already has the schema), `node --env-file=.env --test scripts/db.test.mjs` (4 tests).
- **Deviations:**
  - `reset` accepts several flags together (`--test --eval`), and rejects an unknown flag with exit 2. The step names only the single flags.
  - Database names must be lowercase letters, digits and underscores. Statements that name a database use `escapeIdentifier`, since identifiers cannot be parameters.
  - The test for the one-active-run rule also checks that `done` and `cancelled` runs do not block a new one.
- **Plan files changed:** None.
- **README:** Updated the status block (now S01 to S03), § Repository layout, § Setup (step 5), § Everyday commands and § Testing and evals; removed the *(planned, S03)* marks.
- **Architecture impact:** None; matches § Data model and § Local-only access (`PG_ADMIN_URL` only creates databases and the extension; the app uses the `taskmaster` role).
- **Notes for later steps:**
  - `yarn db:reset` deletes data. Run `yarn db:reset --test` to clean the test database.
  - The `langgraph` schema is created empty; the LangGraph checkpointer's tables are created by the agent later.
  - `db.test.mjs` leaves the test database empty by deleting the workspaces it creates.

### S04 · Agent and OCR service skeletons (2026-11-29)

- **Built:** `services/agent` and `services/ocr`: a FastAPI app with `GET /health`, the Host and `X-Internal-Token` middleware, a pydantic-settings `Settings`, `app/serve.py` (G12), hashed lockfiles and pytest suites (agent 4 tests, OCR 3). Both venvs are installed from the lockfiles.
- **Key files:** [security.py](../../services/agent/app/security.py), [config.py](../../services/agent/app/config.py), [serve.py](../../services/agent/app/serve.py), [conftest.py](../../services/agent/tests/conftest.py), [requirements.txt](../../services/agent/requirements.txt), [OCR requirements.txt](../../services/ocr/requirements.txt)
- **Commands:** `yarn workspace @taskmaster/<agent|ocr> test` and `lint`, `yarn test` (runs both). `node --env-file=.env scripts/py.mjs <svc> -m app.serve` starts a service; both answered `/health` with 200 and `/x` without a token with 401.
- **Deviations:**
  - OCR's dependencies do not include `httpx`, so the tests call the ASGI app directly through a small `call()` helper in each `conftest.py` instead of using a test client. The agent uses the same helper.
  - `app/serve.py` has a `run_in_loop()` helper, which `main()` uses. The loop test runs a coroutine through it, because the pytest loop itself is not the server's.
  - The lockfiles were compiled without `--allow-unsafe`, so `pip` and `setuptools` are not pinned. With it, `pip.exe` cannot replace itself on Windows and the Verify command fails.
  - The middleware rejects duplicate `Host` or `X-Internal-Token` headers and closes websocket connections. `yarn install` ran once to register the two new workspaces in `yarn.lock`.
  - `pyproject.toml` also sets `asyncio_default_fixture_loop_scope = "function"` to silence a pytest-asyncio warning. After the step, at the user's request, [pyrightconfig.json](../../pyrightconfig.json) was added so the editor resolves both venvs at once (one `executionEnvironments` entry per service, pointing at its `.venv\Lib\site-packages`); it was only checked as valid JSON with existing paths, not run through pyright. The tests add `DATABASE_URL` (agent) and `INTERNAL_TOKEN` to the process environment.
- **Plan files changed:** None.
- **README:** Updated the status block (now S01 to S04), § Repository layout, § Setup (step 4 now installs the `-dev` files, and its planned mark is gone), § Everyday commands (`yarn test`) and § Testing and evals.
- **Architecture impact:** None; matches § Local-only access (Host check, internal token, `127.0.0.1` binding) and § Components (ports 8000 and 8001).
- **Notes for later steps:**
  - `Settings` requires `INTERNAL_TOKEN` (and `DATABASE_URL` in the agent), so a missing value stops the service at start-up. Resolved versions: fastapi 0.165.0, uvicorn 0.55.0, pytest 9.2.0, pytest-asyncio 1.5.0, rapidocr 3.10.0.
  - New routes go in `app/main.py` inside `create_app()`; the middleware wraps every route, so they are protected by default.
  - Later tests reuse `call()` from `conftest.py` or add a client. A new library needs the user's agreement.

### S05 · Fastify skeleton and security hooks (2026-11-29)

- **Built:** `apps/api` (`@taskmaster/api`): `buildApp(config)` returns a Fastify 5 instance without listening, with the `onRequest` security hook (Host, Origin, `X-TaskMaster`), CORS for `http://localhost:3000`, the `{error, message}` error handler, a `pg.Pool` (max 10) and `GET /health`. `server.ts` listens on `127.0.0.1:3001`.
- **Key files:** [app.ts](../../apps/api/src/app.ts), [security.ts](../../apps/api/src/security.ts), [errors.ts](../../apps/api/src/errors.ts), [config.ts](../../apps/api/src/config.ts), [db.ts](../../apps/api/src/db.ts), [helpers.ts](../../apps/api/test/helpers.ts), [security.test.ts](../../apps/api/test/security.test.ts)
- **Commands:** `yarn workspace @taskmaster/api test` (5 tests) and `typecheck`; `yarn typecheck` and `yarn test` now include the API. Resolved: fastify 5.12.8, @fastify/cors 11.4.3, @fastify/multipart 10.1.9, pg 8.23.1, typescript 7.0.2 (the whole repo, after the change described under Deviations). The real server answered `/health` with 200, was bound to `127.0.0.1:3001` only, and was stopped afterwards.
- **Deviations:**
  - `typescript` is `^7.0.2` in both the root and `apps/api`, so the whole repo uses one version. At the user's request the root range was raised from `^5.9.0` (S02). Before that, a throwaway Next 16.4.6 project outside the repository built on TypeScript 7.0.2 and still failed the build on a type error, so Next 16 works with it. The real `apps/web` is not built yet, so S06 must confirm it. The S02 entry above still says 5.9.3, which was true then.
  - `buildApp` is async (it awaits the CORS plugin) and creates its own pool and closes it on `app.close()`, instead of a module-level pool. `db.ts` exports `createPool(url)`, and the pool is `app.db`. Tests pass `TEST_DATABASE_URL` through `loadConfig`.
  - `resetDb()` refuses to run unless the database name ends in `_test`. `errors.ts` also exports `HttpError` for later routes, and maps oversize and wrong-media-type body errors to 413 `too_large` and 415 `unsupported_type`. Other 4xx errors become `bad_request`, and 5xx errors never reveal their text.
  - `@fastify/multipart` is in the manifest but not registered yet; S10 uses it. The step's Finish says "commit everything", but AGENTS.md forbids it, so the changes are left uncommitted.
  - `resetDb()` and the error handler were checked once by a throwaway script outside the repository (they have no test of their own): it emptied `workspaces`, kept `eval_runs`, and returned 404, 400 `validation`, 500 `internal` and 400 `bad_request` bodies in the right shape.
- **Plan files changed:** None.
- **README:** Updated the status block (now S01 to S05), § Repository layout, § Everyday commands (`yarn test`, `yarn typecheck`) and § Testing and evals.
- **Architecture impact:** None; matches § Local-only access (127.0.0.1 binding, Host and Origin checks, `X-TaskMaster`, CORS) and § Components (port 3001).
- **Notes for later steps:**
  - Routes go in `app.ts` or plugins registered after `registerSecurity`. A plugin registered with `app.register` is encapsulated, but the hook is on the root instance so it still covers it.
  - Add routes before the first `inject`: Fastify refuses new routes once it has started.
  - Use `headers()` from `test/helpers.ts` for every request, and call `resetDb()` in `beforeEach`. Imports between `.ts` files need the `.ts` extension. The hook allows only the Host values `localhost:3001` and `127.0.0.1:3001`.

### S06 · Next.js skeleton, CSP and yarn dev (2026-11-29)

- **Built:** `apps/web` (`@taskmaster/web`): a Next.js 16.4.6 app with a placeholder home page (heading "Workspaces", client component), `proxy.ts` (Host check, 403 otherwise), the CSP and two other headers in `next.config.ts`, and `lib/api.ts` (`request`, `ApiError`, a typed `api` object for every route in contracts.md). Also `yarn dev`, `scripts/health.mjs` and a 3-test Playwright smoke suite.
- **Key files:** [next.config.ts](../../apps/web/next.config.ts), [proxy.ts](../../apps/web/proxy.ts), [api.ts](../../apps/web/lib/api.ts), [smoke.spec.ts](../../apps/web/e2e/smoke.spec.ts), [playwright.config.ts](../../apps/web/playwright.config.ts), [dev.mjs](../../scripts/dev.mjs), [health.mjs](../../scripts/health.mjs)
- **Commands:** `yarn dev [--e2e]`, `node scripts/health.mjs` (all four services answered, exit 0), `yarn e2e` (3 passed), `yarn workspace @taskmaster/web typecheck`; `yarn typecheck` now includes the web app. Resolved: next 16.4.6, react and react-dom 19.3.1, react-markdown 10.1.0, remark-gfm 4.0.1, @playwright/test 1.65.1, @types/react 19.3.3, @types/react-dom 19.3.0, typescript 7.0.2 (the real app builds its types with it, which S05 left open). Chromium was installed for Playwright.
- **Deviations:**
  - With `--e2e`, `dev.mjs` starts the stub LLM only if `services/agent/tests/stub_llm.py` exists. S13 adds it, and starting a missing module would stop all four services, so the e2e smoke test could not run. It prints a note when it skips it.
  - The `--e2e` upload and output folders are absolute paths under `.cache/e2e`, because the API runs from `apps/api` and a relative path would resolve there.
  - `next.config.ts` sets `agentRules: false`, because `next dev` otherwise writes an `AGENTS.md` into `apps/web`. `next-env.d.ts` (written by Next) was added to `.gitignore`.
  - `lib/api.ts` also exports `runEventsUrl()` and `artifactDownloadUrl()` for later steps (EventSource and download links need a URL, not a request). Response types come from `db/schema.sql` and contracts.md; S07 and later may adjust them. `EvalRun.layers` is a guess at the shape of "pass counts per layer".
  - `tsconfig.json` overrides `module` to `esnext` and `moduleResolution` to `bundler` for Next.js; `incremental` is off so no `.tsbuildinfo` file is written.
  - The smoke test sets the `Host` header through Playwright's request context. The step's Finish says to commit; AGENTS.md forbids it, so everything is left uncommitted.
- **Plan files changed:** None.
- **README:** Updated the status block (now S01 to S06), § Repository layout, § Setup (steps 6 and the intro), § Everyday commands (`yarn dev`, `yarn e2e`, health script, `yarn typecheck`) and § Testing and evals.
- **Architecture impact:** None; matches § Local-only access (Host check in `proxy.ts`, `127.0.0.1` binding), the CSP bullet (`img-src 'self' data:`, `connect-src` limited to Fastify, `frame-src 'none'`) and § Components (port 3000).
- **Notes for later steps:**
  - Open the app as `http://localhost:3000`; the API's CORS allows only that origin. `API_URL` is `http://localhost:3001`.
  - Pages are client components that import only from `lib/api.ts`. `dangerouslySetInnerHTML` and `rehype-raw` are blocked by `check:arch` (A6).
  - `yarn e2e` runs its own `yarn dev --e2e`, so stop any other `yarn dev` first. It uses the test database, so run `yarn db:reset --test` if it holds old data.
  - The first request to `/` after a start compiles the page, so `health.mjs` allows 15 s per request.

### S07 · Workspaces and threads API (2026-11-29)

- **Built:** The workspace routes (create, list, get, rename, delete) and thread routes (create, list, rename, delete, list messages) from contracts.md, registered in `buildApp`. Deleting a workspace removes the row, then `UPLOAD_DIR\<wid>`. Deleting a thread with a queued, running or awaiting-approval run returns 409 `active_run`.
- **Key files:** [workspaces.ts](../../apps/api/src/routes/workspaces.ts), [threads.ts](../../apps/api/src/routes/threads.ts), [workspaces.test.ts](../../apps/api/test/workspaces.test.ts), [threads.test.ts](../../apps/api/test/threads.test.ts), [config.ts](../../apps/api/src/config.ts), [helpers.ts](../../apps/api/test/helpers.ts)
- **Commands:** `yarn workspace @taskmaster/api test` now runs 19 tests (5 security, 8 threads, 6 workspaces), and `typecheck` passes.
- **Deviations:**
  - `Config` gained `uploadDir`, read from `UPLOAD_DIR`, and `loadConfig` throws if it is missing. `makeApp(uploadDir)` in `test/helpers.ts` now takes the folder, and `makeUploadDir()` makes a temp one, so no test touches the real `UPLOAD_DIR`. `security.test.ts` was changed to use them.
  - A malformed ID (not a UUID) in a path returns 404, not 400, through `requireUuid()` in `workspaces.ts`, so Postgres never sees it. Thread routes under a missing workspace return 404 too.
  - Fastify's validator coerces types, so `{"name": 5}` or `{"name": ["a"]}` is stored as a string and returns 201. Only a missing, null, empty or too-long name returns 400. Coercion was left on because later query parameters such as `?after=<seq>` need it.
  - `POST .../threads` also accepts no body at all, and gives the thread the column default title `New thread`.
  - The step's Finish says to commit; AGENTS.md forbids it, so the changes are left uncommitted.
- **Plan files changed:** None.
- **README:** Updated the status block (now S01 to S07), § Repository layout (`apps/api`) and § Testing and evals.
- **Architecture impact:** None; matches § Data model (workspaces, threads, messages, the one-active-run index) and § Local-only access (the security hook covers the new routes).
- **Notes for later steps:**
  - New route modules export `register...Routes(app, ...)` and are called from `buildApp` in `app.ts`. Reuse `requireUuid()` for path IDs.
  - Responses list their columns explicitly, so a new column is not exposed until the route's `COLUMNS` string is changed.
  - Tests that create workspaces get an empty folder from `makeUploadDir()`; remove it in `after`.

### S08 · Eval documents and their ground truth (2026-11-29)

- **Built:** `evals/make_documents.py` writes the 7 eval documents (handbook.md, project-kestrel.docx, contract.pdf, q3-review.pptx, budget.xlsx, invoice-scan.png, injection.md) and their expected text under `evals/documents/truth/`. Two runs give byte-identical files, `contract.pdf` included (SHA-256 of every file compared). Runtime is about 12 s.
- **Key files:** [make_documents.py](../../evals/make_documents.py), [documents/](../../evals/documents/), [truth/](../../evals/documents/truth/)
- **Commands:** `node scripts/py.mjs ocr evals/make_documents.py`. It runs in the OCR venv, using the `-dev` packages (python-docx, python-pptx, openpyxl) and Pillow. `SOFFICE_PATH` is read if set.
- **Deviations:**
  - `contract.pdf` is byte-identical, not just text-identical. LibreOffice ignores `SOURCE_DATE_EPOCH`, so the script overwrites the PDF's `/CreationDate`, `/ID`, `/DocChecksum` and XMP dates with fixed values of the same length, which keeps the xref offsets valid.
  - openpyxl stamps the current time into `docProps/core.xml` on every save, so the zip rewrite also sets the two core dates in that file for all three Office formats.
  - Truth file names keep the extension: `handbook.md.txt`, `contract.pdf.txt`, and so on. `budget.cells.json` maps each coordinate (`A1`) to its value as a string.
  - Budget layout: header row `Jan` to `Dec`, then 7 rows of integers from 1000 to 9999 (`random.Random(20261128)`), so no value contains a space (S09 matches whitespace-separated tokens). The scan's table is 4 columns × 5 rows; its truth lists each table row as its cells joined by one space.
  - `git status --porcelain evals/documents` could not show a clean second run, because nothing is committed yet. A hash comparison of two runs was used instead. The step's Finish says to commit; AGENTS.md forbids it, so everything is left uncommitted.
  - `evals/` is not linted by any script. Against the OCR service's ruff settings the script has 14 line-length (E501) notes; they were left alone.
- **Plan files changed:** None.
- **README:** Updated the status block (now S01 to S08), § Repository layout and § Testing and evals.
- **Architecture impact:** None; matches § Evals (a small fixed set of documents, the `evals/` folder). No dependency was added.
- **Notes for later steps:**
  - The OCR accuracy of `invoice-scan.png` has not been measured; S09 does that. If table cells come out in a different order, S09 needs the user's agreement to change the layout or the truth.
  - Rerun the script to restore the corpus. Committed output must not be edited by hand.

### S09 · OCR extraction (2026-11-29)

- **Built:** `POST /extract` on the OCR service: PDF, Office (LibreOffice to PDF; spreadsheets through `lo_sheets.py`) and image files go to 2 warm RapidOCR worker processes, and the reply is `{pages:[{page,text,confidence}]}` in page order. The 25 MB, 200-page and conversion-timeout limits, one document at a time, and `python -m app.warmup` are in. 19 OCR tests pass in about 90 s. A real `app.serve` started, answered `/extract` on the scan (200, confidence 0.9989) and 401 without a token.
- **Key files:** [extract.py](../../services/ocr/app/extract.py), [convert.py](../../services/ocr/app/convert.py), [lo_sheets.py](../../services/ocr/app/lo_sheets.py), [pool.py](../../services/ocr/app/pool.py), [warmup.py](../../services/ocr/app/warmup.py), [main.py](../../services/ocr/app/main.py), [conftest.py](../../services/ocr/tests/conftest.py), [test_parallel.py](../../services/ocr/tests/test_parallel.py)
- **Commands:** `node scripts/py.mjs ocr -m app.warmup` (downloads the 3 RapidOCR models, about 20 s the first time), `yarn workspace @taskmaster/ocr test` (19 tests, including the old 3) and `lint`.
- **Deviations:**
  - **Eval documents changed, with the user's agreement.** Two S09 tests failed on S08's output: the pptx scored 0.9459 because OCR correctly reads the printed `•` bullets that the truth omitted, and OCR misread the plain header `Jul` as `lnr`. In `evals/make_documents.py`, the pptx truth now starts each bullet line with `• `, and the xlsx header row is bold. Only `budget.xlsx` and `truth/q3-review.pptx.txt` changed (checked by SHA-256 of every file), and a rerun is byte-identical. Bold, 12 pt and 14 pt all fixed `Jul` in trials; only the bold header was applied.
  - The tests do not use `TestClient` (there is no `httpx`, as in S04). `conftest.py` has `post_extract()`, which builds the multipart body and calls the ASGI app, and a session `ocr_app` fixture that runs the lifespan. A character-level Levenshtein is a small function in `conftest.py`, since no library was allowed. Tests avoid pytest's `tmp_path`, because its base folder in `%TEMP%` is not writable on this machine.
  - The warm-up image holds text ("TaskMaster OCR"), not a blank page. RapidOCR loads and downloads the recognition and classification models only when the detector finds text, so a blank image left two of three models unloaded.
  - `create_app(settings=None)` takes optional settings so tests can build services with other `OCR_WORKERS` or timeouts. `/health` stays a plain 200: the lifespan warms every worker before the server accepts any request, so a running service is always warm.
  - LibreOffice and `lo_sheets.py` run through `subprocess` in a thread, because the selector event loop (G12) cannot start subprocesses on Windows. After `taskkill /T /F`, `kill_profile_processes()` also kills any LibreOffice process whose command line names the service's profile. A conversion killed 1 ms after it started left an orphan `soffice` in 1 of 2 trials without it. `render_hook` in `extract.py` is the test hook that samples the temporary folder.
  - A file that cannot be opened (a corrupt PDF or image) returns 422 `conversion_failed`; the step lists no code for it. A `.docx` that is really plain text is converted by LibreOffice and returns 200 with whatever it reads. A missing `file` field returns 400 `bad_request`. A PDF at exactly 200 pages was not tested, because 200 blank pages take minutes to OCR; only 201 was.
  - The step's Finish says to commit; AGENTS.md forbids it, so everything is left uncommitted.
- **Plan files changed:** None. (`evals/make_documents.py` and two files under `evals/documents/` are S08's output, changed as described above.)
- **README:** Updated the status block (now S01 to S09), § Repository layout, § Setup step 5 (the OCR warm-up works) and § Testing and evals.
- **Architecture impact:** None; matches § OCR service (200 DPI pypdfium2, RapidOCR, 2 workers × 4 threads, at most 4 page images at once, results in page order, one document at a time, macros off, 25 MB and 200-page limits, timeout) and § Local-only access (the token and Host checks wrap `/extract`).
- **Notes for later steps:**
  - The agent calls `POST {OCR_URL}/extract` with multipart fields `file` and `filename` and the header `X-Internal-Token`. Errors are `{error, message}` with the codes in contracts.md. Treat 500 `ocr_failed` as retryable (the service has already restarted its pool) and 504 `timeout` and 422 as final.
  - Run `app.warmup` before the first start. Without cached models, both workers would download them at once.
  - A 200-page document takes about 12 minutes (architecture figure; not re-measured here), longer than `JOB_LOCK_SECONDS`, so the S11 worker must keep its heartbeat running during the call.
  - OCR's start-up takes a few seconds with cached models, and the service accepts no request until every worker is warm.
  - LibreOffice's profile is `MODEL_CACHE_DIR\lo-profile`. Do not open it in a LibreOffice window of your own.

### S10 · Document upload and delete API (2026-11-29)

- **Built:** `POST /workspaces/:wid/documents` (multipart, 25 MB limit, extension check, SHA-256 while streaming, document and `ingest` job inserted in one transaction with `NOTIFY jobs`, file renamed into `UPLOAD_DIR\<wid>\<id>.<ext>` before commit), `DELETE .../documents/:id` (cascade, orphaned entities, then the file) and `enqueueJob()`. 10 new tests; the API suite now has 29 and passes, as do `typecheck` and `check:arch`.
- **Key files:** [documents.ts](../../apps/api/src/routes/documents.ts), [jobs.ts](../../apps/api/src/jobs.ts), [documents.test.ts](../../apps/api/test/documents.test.ts), [app.ts](../../apps/api/src/app.ts)
- **Commands:** `yarn workspace @taskmaster/api test` (29 tests). No new commands.
- **Deviations:**
  - The two read routes in contracts.md, `GET /workspaces/:wid/documents` (newest first) and `GET .../documents/:id`, are built here with tests. The step lists only upload and delete, but no later step builds them and S20 needs the list.
  - `size_bytes` is returned as a number. Postgres returns bigint as a string, so the route converts it.
  - The client's file name is cut to the text after the last `/` or `\`, and the extension comes from that. An empty file or a wrong field name returns 400 `bad_request`, and a non-multipart body returns 400. A missing workspace returns 404 before the file is read. A workspace deleted mid-upload (foreign-key error) returns 404.
  - `@fastify/multipart` is registered inside a plugin scope with `app.register`, so only the document routes parse multipart bodies.
  - The test that checks the rollback adds a `CHECK (false)` constraint to `jobs` in the test database for a moment, and drops it in `finally`.
  - The step's Finish says to commit; AGENTS.md forbids it, so everything is left uncommitted.
- **Plan files changed:** None.
- **README:** Updated the status block (now S01 to S10), § Repository layout (`apps/api`) and § Testing and evals.
- **Architecture impact:** None; matches § Data model (deleting a document: one transaction, cascade, orphaned entities, then the file), § How it works (Fastify saves the file, records it and queues an `ingest` job) and § Local-only access (the security hook covers the new routes).
- **Notes for later steps:**
  - `enqueueJob(client, wid, kind, payload)` takes the caller's transaction client and sends `NOTIFY jobs`. S15 and S11 reuse it for `run` and `resume`.
  - Deleting a document does not touch its `ingest` job. The S11/S12 worker must stop without error when the document is gone (architecture, § Data model).
  - Temporary files are named `.incoming-<random>` in the workspace folder. A crash can leave one behind; nothing sweeps them.

### S11 · Agent job worker (2026-11-29)

- **Built:** `Database` (psycopg pool, min 2, max 10, pgvector registered, plus a dedicated `LISTEN jobs` connection that reconnects), the job queue (`claim` with the exact SQL, `heartbeat`, `complete`, `fail`, abandoned jobs), two worker lanes (`ingest`; `run` and `resume`) plus a sweep task, run events (`append`, `TextBuffer`), and a lifespan hook in `main.py` that starts and stops them. The agent suite has 22 tests and passes, as do `lint` and `check:arch`. A real `app.serve` started with the workers, answered `/health` 200 and `/x` 401, was bound to `127.0.0.1:8000` only, and was stopped.
- **Key files:** [db.py](../../services/agent/app/db.py), [jobs.py](../../services/agent/app/jobs.py), [worker.py](../../services/agent/app/worker.py), [events.py](../../services/agent/app/events.py), [main.py](../../services/agent/app/main.py), [conftest.py](../../services/agent/tests/conftest.py), [test_jobs.py](../../services/agent/tests/test_jobs.py), [test_events.py](../../services/agent/tests/test_events.py)
- **Commands:** `yarn workspace @taskmaster/agent test` (22 tests, about 12 s) and `lint`. No new commands.
- **Deviations:**
  - Handlers are `async def handler(db, job)`, registered with `jobs.register_handler(kind, fn)`. Failure hooks are `async def hook(conn, job, error)` in the same transaction as the `failed` update, registered with `register_failure_hook`. Both registries are module-level dicts.
  - The default hooks are built here, as the step describes them. `ingest`: the document becomes `failed` with the error, only if it is still `queued` or `processing`. `run` and `resume`: the run becomes `failed` (only from `queued` or `running`), with `finished_at` and an `error` event whose code is `abandoned` or `job_failed`. The step does not name the code for a retry-exhausted job.
  - A lane claims only kinds that have a registered handler, so a job waits in the queue until its handler exists (S12 and S16 register theirs). Without this, jobs queued by S10 would fail with "no handler".
  - `events.append` uses `pg_notify('run_events', ...)`, which is `NOTIFY` with a parameter. It also takes a transaction-level advisory lock on the run first: without it, concurrent appends compute the same `max(seq) + 1` and one fails on the primary key. The lock is held until the caller's transaction ends.
  - The sweep task loops every `JOB_POLL_SECONDS` ("on every pass" in the step). `worker.expire_runs` is an empty stub for S18.
  - Test 4 cannot wait 10 s and 20 s, so it records each retry delay (about 10 s, then about 20 s) and then clears `locked_until`. Test 5 uses a 5 s poll instead of 0.2 s, so only the `NOTIFY` can explain a pickup under 0.2 s. Test 7 adds the deltas back to back (and asserts they took under 50 ms), because `asyncio.sleep(0.004)` really takes about 15 ms on Windows.
  - `conftest.py` implements pytest-asyncio's `pytest_asyncio_loop_factories` hook so async tests run on a selector loop (psycopg rejects the Windows default). It reads `TEST_DATABASE_URL` from the environment or `.env` with a small pydantic-settings class, and refuses any database not ending in `_test`. Extra tests: abandoned jobs, both default hooks, a job with no handler, a successful job, the sweep's event deletion, per-run seqs, `NOTIFY` only on commit, and the buffer keeping text after a failed store.
  - The step's Finish says to commit; AGENTS.md forbids it, so everything is left uncommitted.
- **Plan files changed:** None.
- **README:** Updated the status block (now S01 to S11), § Repository layout (`services/agent`) and § Testing and evals (planned range now S12 to S24).
- **Architecture impact:** None; matches § How it works (jobs claimed with `SKIP LOCKED`, `NOTIFY jobs` plus a poll, events appended with `NOTIFY run_events`), § Data model and § Local-only access (still bound to `127.0.0.1:8000`).
- **Notes for later steps:**
  - Use `async with db.connection() as conn:` (rows are dicts; it commits on exit). Handlers get the `Database` as their first argument and can read settings with `get_settings()`.
  - Call `await buffer.flush()` before appending any event that is not `text`. Commit soon after `events.append`, because the advisory lock is held until then.
  - A handler must stop without error when its document or run is gone (S10 does not touch jobs on delete). Keep the OCR call under the heartbeat: the worker already runs one beside every handler.
  - The agent's `lifespan` now needs a reachable `DATABASE_URL`. Tests that call the app through `call()` do not run the lifespan, so they are unaffected.

### S12 · Ingestion: pages, chunks and embeddings (2026-11-29)

- **Built:** The `ingest` job handler. It saves pages (`.txt` and `.md` read directly as page 1 with no confidence; everything else sent to OCR with a 1800 s timeout), replaces the document's chunks with embedded ones from `chunk_pages()`, runs an empty extraction stage (S13), deletes orphaned entities and sets `ready`. Each stage commits, and a document deleted at any point completes the job quietly. `python -m app.warmup` downloads the embedding model. The agent suite has 40 tests (18 new) and passes, as do `lint` and `check:arch`.
- **Key files:** [ingest.py](../../services/agent/app/ingest.py), [chunking.py](../../services/agent/app/chunking.py), [embeddings.py](../../services/agent/app/embeddings.py), [ocr_client.py](../../services/agent/app/ocr_client.py), [warmup.py](../../services/agent/app/warmup.py), [test_ingest.py](../../services/agent/tests/test_ingest.py), [test_chunking.py](../../services/agent/tests/test_chunking.py), [fixtures/](../../services/agent/tests/fixtures/)
- **Commands:** `node scripts/py.mjs agent -m app.warmup` (about 9 s the first time, 0.5 s cached), `yarn workspace @taskmaster/agent test` (40 tests, about 17 s) and `lint`.
- **Deviations:**
  - **Chunking rule changed after review, with the user's agreement.** The OCR service joins a page's lines with a single `\n`, so an OCR page has no blank line and was one long paragraph, cut mid-line at the nearest whitespace. A paragraph over 1000 characters is now cut at the last `\n` between positions 500 and 1000 (`MIN_LINE_CUT`), else at the last whitespace at or before 1000, else hard-split. Text inside a chunk is never rewritten. Sentence-aware splitting was not built. `chunking_input.json` gained an OCR-shaped page 8 (48 lines, 2532 characters, no blank line), which gives 3 chunks that each start and end on a line; the 13 earlier golden chunks are byte-identical. Two tests were added.
  - **Static-check clean-up, with the user's agreement.** A `pyright` run by the user listed 10 errors, none in the S12 files. They are fixed without changing behavior: `evals/make_documents.py` asserts that `shapes.title`, the body placeholder and the workbook's active sheet exist (the generated documents are byte-identical to HEAD); three OCR tests now pass `internal_token=TOKEN` to `Settings` instead of relying on the environment; one `render(scale=200 / 72)` call has the same `pyright: ignore` that `extract.py` has. `ruff format` was applied to 3 agent and 4 OCR files (formatting only); it also rewrote `except (A, B):` as `except A, B:`, which is valid Python 3.14. The OCR suite (19 tests) still passes.
  - `chunking_expected.json` is `{"chunks": [...], "documents": {"handbook.md": 1}}`, and `chunking_input.json` is `{"pages": [...]}`. The step names no shape. The golden chunks were produced by `chunk_pages()` and then checked against rules written separately in `test_chunking.py`; the handbook count is 1 because the file is 949 bytes. The input has 8 pages: short, a 3500-character paragraph, 2300 characters with no whitespace, CRLF and CR input, packed paragraphs, a whitespace-only page, a decomposed `e` with an accent (NFC), and an OCR-shaped page.
  - Details the step leaves open, chosen as the simplest: a paragraph that is only whitespace counts as empty; a long paragraph's cut drops the whitespace character it cuts at; the overlap is joined to the chunk with `\n\n`, and is empty when its 150-character tail holds no whitespace (so a page with no whitespace has no overlap). The 1000-character limit applies before the overlap is added, so a chunk can be up to 1152 characters.
  - `ingest(db, document_id, settings=None, *, transport=None)` is the testable core, and `handle_ingest(db, job)` is the registered handler. `main.py` imports `app.ingest`, which registers it. Tests give `ingest()` an httpx `MockTransport`.
  - OCR errors: `ocr_client.OcrError` has `retryable` (true for `ocr_failed` and other 5xx except `timeout`). A retryable error is raised, so the job is retried and the document stays `processing`. 413, 415, 422 and 504 mark the document `failed` with the service's message and complete the job, as the architecture says for limits.
  - Test 2 says "OCR faked", but `.md` never reaches OCR, so it asserts the fake got no request. Test 3 uses a `.pdf` with fake bytes for the OCR-once check. Extra tests: BOM and invalid bytes, a delete during embedding, a document already gone, orphan entities, OCR error handling, the handler registration, and 70 passages in batches.
  - fastembed downloads `Qdrant/bge-small-en-v1.5-onnx-Q`, its quantized ONNX build of `BAAI/bge-small-en-v1.5`. The cache warns that Windows symlinks are off (harmless, uses more disk).
  - The step's Finish says to commit; AGENTS.md forbids it, so everything is left uncommitted.
- **Plan files changed:** `S12` (this file's step): the chunking rule's third point now names the line-break cut.
- **README:** Updated the status block (now S01 to S12), § Repository layout (`services/agent`), § Setup step 5 (the agent warm-up works) and § Testing and evals (planned range now S13 to S24).
- **Architecture impact:** None; matches § How it works (steps 2 and 3: `.txt` and `.md` read directly, other formats through OCR, local `bge-small-en-v1.5` embeddings through fastembed), § Data model (deleting a document, ingest stops without error when it is gone) and § OCR service (limit errors mark the document `failed`).
- **Notes for later steps:**
  - `_stage_extraction(db, document)` in `ingest.py` is the S13 hook. It runs after chunks are committed, and the document becomes `ready` right after it, so S13 must do its work inside it.
  - `embed_query(text)` is ready for S14. Embeddings are plain `list[float]`; wrap them in `pgvector.Vector` to insert (the pool registers the vector type).
  - Ingest is safe to repeat: pages are kept, and chunks (and their relations) are deleted and rebuilt.
  - Run `node scripts/py.mjs agent -m app.warmup` before the first start, as for OCR. The ingestion tests need the model cached.

### After S12 · `yarn check:static` and pyright (2026-11-29)

- **Built:** `yarn check:static` runs seven checks in one go and lists every failure: `ruff check` and `ruff format --check` for each Python service, `yarn typecheck`, `pyright` on all Python code (services and `evals/`), and a parse check on every `.json` file, new files included. The first run with pyright installed passed. Pyright checks 36 files, and a deliberate type error in a scratch file was caught (the file was deleted). AGENTS.md now makes it part of Verify from S13 on.
- **Key files:** [check-static.mjs](../../scripts/check-static.mjs), [package.json](../../package.json), [AGENTS.md](../../AGENTS.md), [pyrightconfig.json](../../pyrightconfig.json)
- **Commands:** `yarn check:static` (about 25 s). Resolved: pyright 1.1.414 (`^1.1.414` in the root `package.json`). Yarn picked it; it may be older than the version `npx pyright` fetches.
- **Deviations:**
  - `tsconfig*.json` and `.vscode/` are skipped by the JSON check, because they allow comments. The ruff checks cover only `services/agent` and `services/ocr`; `evals/` is covered by pyright but not by ruff, because it has no ruff configuration.
  - AGENTS.md says `yarn check:static` is required "from S13 on", since S01 to S12 were done before it existed. The step files' own Finish lists were not edited; AGENTS.md covers all of them.
  - AGENTS.md also says not to silence an error with `# noqa`, `# type: ignore` or `# pyright: ignore` unless a comment says why, and that the editor's Problems panel is not a check (it covers only open files).
- **Plan files changed:** `allowed-dependencies.json`: `pyright` added to the root `package.json` list. `docs/build/README.md`: "revision 6" now "revision 7". Both agreed with the user, after the `ARCH: add pyright as a development tool` commit.
- **README:** Updated § Repository layout, § Everyday commands (`yarn check:static`) and the list of what an agent does when a step is finished. The status block is unchanged (no step finished).
- **Architecture impact:** Agreed change in commit `ARCH: add pyright as a development tool` (revision 7, § Versions). Nothing runs in the application.
- **Notes for later steps:**
  - From S13 on, run `yarn check:static` after the step's Verify commands and fix everything it lists.
  - `yarn install --immutable` now also installs pyright; its Python environments come from `pyrightconfig.json`, so both service venvs must exist.

### S13 · Stub LLM and entity extraction (2026-11-29)

- **Built:** The stub LLM (`tests/stub_llm.py`: `/v1/models`, streaming and non-streaming `/v1/chat/completions`, scripted rules, `/__script`, `/__requests`, `/__reset`), `chat_model()`, `normalize()` and `relation_type()`, and `extraction.extract()`, hooked into stage 4 of `ingest`. The agent suite has 91 tests (51 new) and passes, as do `lint`, `check:arch`, `check:static` and `yarn e2e` (the stub now starts on 8099 under `yarn dev --e2e`).
- **Key files:** [stub_llm.py](../../services/agent/tests/stub_llm.py), [llm.py](../../services/agent/app/llm.py), [extraction.py](../../services/agent/app/extraction.py), [normalize.py](../../services/agent/app/normalize.py), [extract.md](../../services/agent/app/prompts/extract.md), [conftest.py](../../services/agent/tests/conftest.py), [test_extraction.py](../../services/agent/tests/test_extraction.py)
- **Commands:** `node scripts/py.mjs agent -m tests.stub_llm --port 8099 --script services/agent/tests/scripts/default.json` starts the stub. `yarn workspace @taskmaster/agent test` (91 tests, about 25 s). No new yarn scripts.
- **Deviations:**
  - **`tests/__init__.py` forced an edit to four earlier test files.** With it, pytest imports `conftest` as `tests.conftest`, so `from conftest import ...` stopped working. `test_events.py`, `test_ingest.py`, `test_jobs.py` and `test_security.py` now use `from tests.conftest import ...` (`ruff --fix` re-sorted their imports). No test logic changed.
  - **The `settings` fixture now points at the stub.** `conftest.py` has a session fixture that starts the stub in a thread on a free port, a `stub_llm` fixture (resets the script and the count), and `settings` uses `stub_llm.base_url`. Every ingest test now makes one stub call, which returns an empty extraction.
  - **Stub details the step leaves open.** `GET /__requests` returns `{"count": n}`, and `POST /__reset` returns `{"count": 0}`. Tool call IDs start at `call_0`, counted per server, not reset by `/__reset`. `json_mode` is true for `response_format` `json_object` or `json_schema`. A rule with no `when` matches everything. A streamed tool call is one chunk with the ID and name, then its arguments in 4-character chunks. A usage chunk is sent only if the request asks for it. `POST /__script` rejects a script that is not a list of rules with a reply (400).
  - **`extract(db, document_id, settings=None, model=None)`** asks every batch first and writes once in one transaction: it deletes the document's relations, upserts entities in sorted order (so two documents cannot deadlock), then inserts relations. A failure on any batch therefore saves nothing. `_stage_extraction` now takes `settings`.
  - **Validation details.** The reply must be an object with both `entities` (at most 50) and `relations` (at most 100); anything else, including too many items, counts as invalid and gets the one retry. Each item is then checked alone and dropped if bad. `normalize()` and `relation_type()` return `None` for an invalid result. `normalize` also strips spaces at the ends (the step's character list has none, but a name like ` Mira ` must match `Mira`). `relation_type` treats non-ASCII letters as letters, so `über` is dropped, not turned into `ber`. A relation's source and target match the first batch entity with that normalized name, whatever its kind. A `chunk_id` is compared without case.
  - **The retry sends only the extra user message**, as the step says, not the bad reply as well.
  - **A closing tag inside a chunk is broken** (`</chunk` becomes `</ chunk`), so a document cannot end its own chunk. The text stored is untouched.
  - The step's test 6 cannot re-ingest with a script that names the new chunk IDs, since they are new on each ingest. The test shows the old relations go with the old chunks, then extracts twice and checks there are no duplicates.
  - `api_key` is passed as `SecretStr`, which pyright needs. The step's Finish says to commit; AGENTS.md forbids it, so everything is left uncommitted.
- **Plan files changed:** None.
- **README:** Updated the status block (now S01 to S13), § Repository layout (`services/agent`, `stub_llm.py`), § Everyday commands (`yarn e2e` runs the stub) and § Testing and evals (planned range now S14 to S24, and where the stub runs).
- **Architecture impact:** None; matches § How it works (step 4: the LLM extracts entities and relations from batches of chunks, checked against a schema and saved), § Models (one `langchain-openai` client, `temperature=0`, `seed=7`) and § Data model (entities unique on workspace, kind and normalized name). No dependency was added.
- **Notes for later steps:**
  - Tests get the stub from the `stub_llm` fixture (`.set_script(rules)`, `.request_count`, `.base_url`), and `settings` already points at it. `chat_model(settings)` takes the settings explicitly.
  - Extraction only saves relations whose entities were listed in the same batch. An entity with no relation is deleted by `_stage_ready`, so it is not in the graph.
  - A script rule matches the last message only, so S16 rules for a tool-call loop must key on text in it (for example a tool result), or be swapped with `/__script` between steps.

### S14 · Search and graph (2026-12-13)

- **Built:** The agent's `search()` (the step's SQL with `hnsw.iterative_scan = strict_order`, top 5 from `ready` documents) and `graph()` (exact, then up to 3 partial start entities, the fixed `WITH RECURSIVE` walk, sorted by depth then id, at most 50), served as `POST /search` and `POST /graph`. The API's `GET /workspaces/:wid/search` and `GET /workspaces/:wid/graph` call them through `agentClient.ts`. The agent suite has 104 tests (13 new), the API 38 (9 new); `check:arch` and `check:static` pass. A real `app.serve` answered both routes with 200 and 401 without a token, and was stopped.
- **Key files:** [search.py](../../services/agent/app/search.py), [graph_store.py](../../services/agent/app/graph_store.py), [main.py](../../services/agent/app/main.py), [test_search.py](../../services/agent/tests/test_search.py), [test_graph_store.py](../../services/agent/tests/test_graph_store.py), [agentClient.ts](../../apps/api/src/agentClient.ts), [search.ts](../../apps/api/src/routes/search.ts), [config.ts](../../apps/api/src/config.ts), [search.test.ts](../../apps/api/test/search.test.ts)
- **Commands:** No new commands. Resolved: undici 8.14.1 (devDependency of `apps/api`; Node 26 bundles 8.12.4).
- **Deviations:**
  - **The API graph route is built here.** The step names only `search.ts`, but contracts.md lists `GET /workspaces/:wid/graph` and no later step builds it. Both routes are in `routes/search.ts`.
  - **Lengths and 404.** `?q=` is 1 to 1000 characters and `?entity=` 1 to 200 (the entity name limit, and S17's `query_graph` limit); the agent's pydantic models check the same, and answer 422 otherwise. A missing or malformed workspace returns 404 before the agent is called, as the thread routes do; contracts.md lists no 404 for these routes.
  - **Agent errors.** A network error, the 10 s timeout, a 5xx or an unreadable body become 502 `agent_unavailable`. Any other non-2xx (a 4xx means the API sent a bad request) becomes 500 `internal`. `Config` gained `agentUrl` (default `http://127.0.0.1:8000`), `internalToken` (required, start-up fails without it) and `agentTimeoutMs`; the 10 s is the constant `AGENT_TIMEOUT_MS` in `config.ts`, because contracts.md names no variable for it. Tests set it to 300 ms.
  - **Graph `entities`** holds the start entities and both ends of every returned relation, ordered by name then id. The contract names the fields, not which entities. A start entity with no relation is still returned.
  - Partial matches use `strpos`, not `LIKE`, so `%` and `_` in the user's text are plain characters. Two lines of the fixed walk query are wrapped differently to fit ruff's 100 characters; the SQL is the same.
  - `agentClient.ts` uses Node's built-in `fetch`, so `undici` stays a test-only dependency: MockAgent set with `setGlobalDispatcher` also intercepts the built-in `fetch` (checked first in a scratch script).
  - Agent tests reuse `FakeOcr` and `make_document` from `test_ingest.py`, and `test_graph_store.py` reuses `ingest_text` from `test_search.py`. `project-kestrel.docx` is ingested "as text" by having the fake OCR return its truth text. Graph tests save entities through the real `extraction.extract()` with the stub scripted. Extra tests: the 5-result limit, an empty workspace, a `failed` document, the walk in both directions, partial matches, the 50-relation limit, a document not `ready`, and the agent routes over `httpx.ASGITransport`.
  - The step's Finish says to commit; AGENTS.md forbids it, so everything is left uncommitted.
- **Plan files changed:** None.
- **README:** Updated the status block (now S01 to S14), § Repository layout (`apps/api`, `services/agent`) and § Testing and evals (planned range now S15 to S24).
- **Architecture impact:** None; matches § Knowledge graph (one fixed, parameterized `WITH RECURSIVE` query, both directions, up to 2 hops, within a workspace), the `search_documents` row (top 5 chunks with page numbers) and § Local-only access (`X-Internal-Token` on agent calls; the security hook covers the new API routes). `undici` was already in `allowed-dependencies.json`.
- **Notes for later steps:**
  - S17's tools can call `search.search(db, wid, query)` and `graph_store.graph(db, wid, entity)` directly. Relation rows carry `source_id` and `target_id`; look names up in `entities`.
  - IDs come back as `uuid.UUID` from Python; FastAPI turns them into strings.
  - API tests that mock the agent build their own app with `AGENT_URL` and `INTERNAL_TOKEN` set, and swap the global dispatcher back in `afterEach`.

### After S14 · Hybrid search (2026-12-13)

- **Built:** `search()` is now hybrid, as architecture revision 8 describes: 20 nearest chunks by vector and 20 best by BM25 (k1 1.2, b 0.75, computed in SQL), keyword hits below half the best keyword score dropped, then reciprocal rank fusion (k 60), ties by chunk ID, top 5. One query, one transaction. `chunks` has a generated English `tsv` column with a GIN index. The agent suite has 118 tests (14 new); the API's 38 are unchanged and pass, as do the 4 schema tests, `check:arch` and `check:static`.
- **Key files:** [search.py](../../services/agent/app/search.py), [schema.sql](../../db/schema.sql), [test_search.py](../../services/agent/tests/test_search.py)
- **Commands:** `yarn db:reset --all` was run, so all three databases were recreated empty. No new commands.
- **Deviations:**
  - The new tests were written first. On the vector-only search, the 3 exact-value tests failed (the right invoice was not in the top 5 among 40 look-alike invoices); everything else passed. All pass on the hybrid search.
  - `score` stays the cosine similarity, so results are in fused order but scores need not descend. S14's "scores descend" assertion was replaced with a range check, plus a test that `score` equals the cosine similarity.
  - Lexemes are quoted for tsquery input by doubling quotes and backslashes in SQL, not with `quote_literal`, which writes backslashes as `E'...'` and tsquery cannot read that. The English parser was not seen to produce either character (checked on `O'Brien`, `C:\temp\x`, `it's`, `a\b`), so this is a safety net; a test feeds operators, quotes and backslashes.
  - Measured on a scratch workspace of 5,000 chunks of about 800 characters, where every chunk holds every query word (a worst case for the keyword side): 250 to 730 ms per search, varying between runs on a busy machine. The plan uses the GIN index for keyword candidates and HNSW for vectors. Real text matches far fewer chunks.
  - The test fixture caches embeddings by text, so the 43-document workspace is embedded once per test session.
  - **Ties decide the order of an exact match.** When vector search misses a chunk that is first by keyword, both it and the first vector hit score 1/61, and the lower chunk ID (the older chunk) wins. With real embeddings and the 40 look-alike invoices, the right invoice ranked 1, 1 and 2 for the 3 exact-value queries when it was inserted first, and 2, 2 and 3 when inserted last. The architecture's "ties broken by chunk ID" was kept; breaking ties by keyword rank first would be an architecture change, to be weighed with S23's retrieval results.
- **Plan files changed:** All agreed with the user. `contracts.md` § Internal HTTP: `POST /search` returns fused order, and `score` is the cosine similarity. `S14`: a note at the top of **Build** points here. `S23` and `S25`: Finish step 3 now asks for the retrieval results and whether to try a cross-encoder reranker.
- **README:** Updated the status block (search by meaning and by keyword), § How it works (the tools table and a "Search" bullet under Postgres) and the "Left out" table (cross-encoder reranking).
- **Architecture impact:** Agreed change in commit `ARCH: hybrid search (vector + BM25)` (revision 8, § Data, § Search, § Agent tools, § What was tested, § Left out of v0).
- **Notes for later steps:**
  - S17's `search_documents` calls `search.search()` unchanged; its inputs and outputs are the same.
  - Tuning constants (`CANDIDATES`, `KEYWORD_CUTOFF`, `RRF_K`, `BM25_K1`, `BM25_B`) are at the top of `search.py`. The 0.5 cut-off was chosen after seeing one synthetic data set; S23's retrieval eval is the first independent check.
  - A schema change means `yarn db:reset --all`, which empties the main database too (G3).

### S15 · Runs API and SSE (2026-12-13)

- **Built:** The run routes: start (run, user message and `run` job in one transaction; 409 `active_run` with `run_id`), cancel (G5: queued or awaiting approval becomes `cancelled` with a `cancelled` event; running only sets the flag), approval (G6: back to `queued` with a `resume` job) and `GET .../events` (SSE with resume, 204 per G9, 15 s pings). `RunListener` holds one `LISTEN run_events` connection and reconnects with 1, 2, 4, 8 s backoff. The API suite has 59 tests (21 new) and passes, as do `check:arch` and `check:static`.
- **Key files:** [runs.ts](../../apps/api/src/routes/runs.ts), [listener.ts](../../apps/api/src/listener.ts), [sse.ts](../../apps/api/src/sse.ts), [app.ts](../../apps/api/src/app.ts), [runs.test.ts](../../apps/api/test/runs.test.ts), [sse.test.ts](../../apps/api/test/sse.test.ts)
- **Commands:** `yarn workspace @taskmaster/api test` (59 tests, about 11 s). No new commands.
- **Deviations:**
  - **`GET .../threads/:tid/runs/active` and `GET .../runs/:rid` are built here.** The step names neither, but contracts.md lists both, S21 uses `runs/active`, and no later step builds them. The active route returns `200 null` when there is none.
  - **A run response has every `runs` column**, including `cancel_requested_at`, `approval_requested_at` and `approval_decision`, with `running_ms` as a number. `apps/web/lib/api.ts`'s `Run` type lacks those three; S21 can add them.
  - **A finished run's stream closes right after its stored rows**, even if no ending event follows the resume point (a client that already saw it gets an empty 200 stream that closes). Without this, such a client would wait for pings forever. This assumes that whoever finishes a run writes its ending event in the same transaction; S16 must keep that true.
  - **Resume point details.** `?after` must be a whole number of 0 or more (else 400 `validation`; contracts.md lists only 404). A `Last-Event-ID` that is not a whole number counts as 0. The query wins over the header.
  - **The stream subscribes before its first read**, and `pump()` re-reads whenever a notification arrives mid-read, so no row is missed. A failed read ends the stream; the client resumes from its last id. The listener also calls every subscriber after its first connect, not only after a reconnect, since `LISTEN` may become active after a stream subscribed. Open streams are ended in a `preClose` hook, so `app.close()` does not wait on them. `app.runListener` and `app.runStreams` are decorated for tests.
  - **Start retries.** If the 23505 conflict's run has finished by the time it is looked up, the insert is tried again (3 tries in all). Cancel and the event append use the run ID as Postgres returns it (lower case), so the advisory lock key and the `NOTIFY` payload match the agent's.
  - **Run SQL is written out in full** in each query rather than built from a column constant, so no `query` call interpolates a string (rule A5).
  - Extra tests: response keys, the user message and `run` job, the active route, message and approval body validation, 404s across workspaces, cancelling a run awaiting approval after existing events, the cancel route's event reaching an open stream, `Last-Event-ID`, a finished run's replay, unsubscribe on disconnect, and the listener reconnecting after its backend is terminated (`pg_terminate_backend`) and catching up on an event written while it was down. Fastify's validator drops unknown body fields rather than rejecting them, as on the S07 routes.
  - The step's Finish says to commit; AGENTS.md forbids it, so everything is left uncommitted.
- **Plan files changed:** `S15` test 6, agreed with the user. With the step's SQL, an approval that commits first puts the run back to `queued`, and the cancel's `WHERE status IN ('queued','awaiting_approval')` then matches too, so both succeed. The test now asserts that they never both fail and that the run always ends `cancelled` with one `cancelled` event. Over 20 repetitions, the cancel won 15 times and the approval 5. `S16`, agreed with the user after this step's work, so that "cancel, then send again" keeps a usable history: the `run` input now closes tool calls left without results by a cancel, and carries over user messages from runs cancelled while queued. Tests 6 and 7 were added for them.
- **README:** Updated the status block (now S01 to S15, run routes and SSE), § Repository layout (`apps/api`) and § Testing and evals (planned range now S16 to S24, API tests).
- **Architecture impact:** None; matches contracts.md § Run events (wire format, ending events, pings), § Run status changes (every change is `UPDATE ... WHERE status = <from>`, 409 on a lost race), § Job payloads (`NOTIFY jobs` in the same transaction), G5, G6 and G9, and § Local-only access (the security hook covers the new routes; the hijacked stream sets `Access-Control-Allow-Origin` to `http://localhost:3000` only).
- **Notes for later steps:**
  - The agent must write a run's final status and its ending event in one transaction, or a stream opened in between may close without the event (the client then reconnects and replays it).
  - A run cancelled after approval leaves a `resume` job queued; the S16 handler must stop without error when the run is no longer `queued`.
  - S21's EventSource closes after an ending event. A 204 means the events are gone: load the thread's messages instead.

### S16 · Agent graph, streaming and limits (2026-12-13)

- **Built:** The LangGraph graph (`agent`, `approval`, `tools`; the last two pass through), checkpointed by `AsyncPostgresSaver` in schema `langgraph`, and the `run`/`resume` job handler. It streams `text`, ends with `done`, `cancelled` or `error` (`llm_call_limit`, `time_limit`), closes unanswered tool calls, carries over user messages, and retries from the checkpoint. The agent suite has 133 tests (15 new) and passes, as do `lint`, `check:arch` and `check:static`. A real `app.serve` ran the checkpointer setup on the main database, answered `/health` 200, and was stopped.
- **Key files:** [agent_graph.py](../../services/agent/app/agent_graph.py), [run_handler.py](../../services/agent/app/run_handler.py), [system.md](../../services/agent/app/prompts/system.md), [main.py](../../services/agent/app/main.py), [test_run.py](../../services/agent/tests/test_run.py)
- **Commands:** `yarn workspace @taskmaster/agent test` (133 tests, about 30 s). No new commands.
- **Deviations:**
  - **Retries (plan change, agreed with the user).** As written, a retried job found its run already `running`, completed without doing anything, and left the run `running` for good. Now a retry (`attempts > 1`) carries on with a `running` run. The input is `None` (continue from the checkpoint) when the run's own user message is already in it, or, for `resume`, when no interrupt is pending. This is checked against the run's own message, not the checkpoint's `next`, because a run that was cancelled or hit a limit also leaves `next` set.
  - **`test_stub_llm.py` edited.** Its tool call ID test expected `call_0` to `call_3`, but the stub's count is per server and is never reset, so it failed once `test_run.py` ran first. It now checks four IDs in a row, starting from the first one it gets. Nothing else changed.
  - `TOOLS` is an empty list in `agent_graph.py`, for S17 to fill. The config also sets `recursion_limit` to `3 × RUN_LLM_CALL_LIMIT + 10`. LangGraph's default of 25 steps would otherwise stop a tool loop before the 15-call limit.
  - The pass-through `approval` node returns nothing. So `tool_start` events are made when its update arrives, one for each call of the latest `AIMessage` (taken from the `agent` update, or from the checkpoint on a resume).
  - Each ending runs in one transaction: the guarded status `UPDATE` (`WHERE status = 'running'`), then the buffered text, then the ending event. Text is flushed before `cancelled` and `error` too. A `TimeoutError` that the run's own timeout did not cause is re-raised, so the job is retried. `running_ms` is updated right after streaming, also on errors. The cancel and limit check locks the run row (`FOR UPDATE`), and a deleted run counts as cancelled. `error` events carry a fixed message for each code.
  - The checkpointer has its own pool: at most 4 connections, with `autocommit`, `prepare_threshold=0`, `dict_row` and `options=-c search_path=langgraph`. The lifespan hook opens it, runs `setup()` and registers the handler (`run_handler.register(agent)`).
  - Extra tests: the system prompt file, a job whose run is no longer queued, time already used counting toward the limit, the LLM receiving the system prompt plus history, a first attempt ignoring a `running` run, and the handler registration.
  - The step file was found staged in git during the work. The agent did not stage it, and left the index as it was. The step's Finish says to commit; AGENTS.md forbids it, so everything is left uncommitted.
- **Plan files changed:** `S16` (this step), agreed with the user: **Build** steps 1 and 2 of `run_handler.py` (continue on a retry, and the `None` input), and test 8 (retrying).
- **README:** Updated the status block (now S01 to S16, the agent graph answers runs), § Repository layout (`services/agent`) and § Testing and evals (planned range now S17 to S24, agent graph and run tests).
- **Architecture impact:** None; matches § Agent (a `StateGraph` with `agent`, `approval` and `tools`, checkpointed to Postgres, on a selector loop), § Runs (the cancel flag is checked before every LLM call; 15 LLM calls or 10 minutes of running) and § Run events (text batched every 100 ms). No dependency was added.
- **Notes for later steps:**
  - S17: put the tools in `agent_graph.TOOLS`. The `tools` node returns `{"messages": [ToolMessage(..., name=, status=)]}`. The handler then writes `tool_end` (`summary` is the content's first 200 characters, and `ok` is `status != "error"`) and the `tool` messages row. `tool_calls` rows are the node's job. The cancel check before each tool call is S17's job as well.
  - S18: `tool_start` is sent for every call of the last `AIMessage` when `approval` finishes; filter out rejected calls there. `pause()` copies each interrupt value's `tool_calls` list (items `{tool_call_id, name, args}`) into `approval_required`. A new run started on a thread whose checkpoint holds a pending interrupt (cancelled while awaiting approval) must drop it. Add the test for this.
  - `run_handler.handle(agent, db, job)` can be called directly in tests. The `agent` fixture in `test_run.py` opens an `AgentGraph` on the test database.

### S17 · Read-only tools, `save_artifact` and idempotency (2026-12-13)

- **Built:** Six tools in `tools.py` (`search_documents`, `query_graph`, `read_document`, `web_search`, `fetch_url`, `save_artifact`) with pydantic argument models, bound through `tools_for(settings)` (no web tools without `TAVILY_API_KEY`). The `tools` node checks for a cancel before each call and runs each call once, keyed by `(run_id, message_id, tool_call_id)` in `tool_calls`. `web.py` calls Tavily. The settings, `.env.example` and the system prompt are updated. The agent suite has 167 tests (34 new) and passes, as do `lint`, `check:arch` and `check:static`.
- **Key files:** [tools.py](../../services/agent/app/tools.py), [web.py](../../services/agent/app/web.py), [agent_graph.py](../../services/agent/app/agent_graph.py), [run_handler.py](../../services/agent/app/run_handler.py), [system.md](../../services/agent/app/prompts/system.md), [fake_tavily.py](../../services/agent/tests/fake_tavily.py), [test_tools.py](../../services/agent/tests/test_tools.py), [test_web.py](../../services/agent/tests/test_web.py), [conftest.py](../../services/agent/tests/conftest.py)
- **Commands:** `yarn workspace @taskmaster/agent test` (167 tests, about 40 s). `node scripts/py.mjs agent -m tests.fake_tavily --port <port> --pages <file>` starts the fake on its own.
- **Deviations:**
  - **Tavily's format** (checked against its API reference on 2026-12-13): `POST /search` and `POST /extract`, JSON bodies, header `Authorization: Bearer <key>`. Search answers `results[]` with `title`, `url`, `content`; extract answers `results[]` with `url`, `raw_content`, and `failed_results[]` with `url`, `error`. An empty `results` (or none with `raw_content`) is `fetch_failed`. The `web_unavailable` details are fixed sentences such as `Tavily answered HTTP 500`, never an exception's text.
  - **`run_handler.py` edited**, though the step does not list it. The `tool_end` summary has to be made where the event is written. The `tools` node puts it in each `ToolMessage`'s `artifact` (`{"summary"}`), which the model never sees, and the handler uses it. The handler also uses `tools.calls_of()` for `tool_start` and for closing unanswered calls. `conftest.py` gained the `fake_tavily` fixtures, as the step describes.
  - **Calls whose arguments are not JSON** (LangChain's `invalid_tool_calls`) are answered with `invalid_arguments` and get a `tool_start` too, and `_route` sends them to `approval`. Without this, a thread would keep an unanswered call that the provider rejects on every later run.
  - **A call to a tool that is not offered** returns `{"error":"unknown_tool"}`. Examples are `write_file` before S18, or a web tool without a key. The step names no code for this.
  - **Replay gives identical results.** The result returned is always the one read back from `tool_calls` (`INSERT ... ON CONFLICT DO NOTHING RETURNING result`, else a `SELECT`). `jsonb` reorders keys, so this keeps a first run and a replay byte-identical. Error results are saved too.
  - A closing `</document_text>` or `</web_text>` inside wrapped text is broken to `</ document_text>`, ignoring case, as S13 does for chunks. `read_document` past the last page returns an empty `pages` list. Summaries say `1 result` or `2 results`, and an error's summary is `<name>: <error>`. Tools are plain OpenAI function definitions made from the pydantic models, not LangChain `BaseTool`s.
  - The fake Tavily answers 401 without a Bearer key. Tests can make it fail or answer late in-process (`state.fail_status`, `state.delay_seconds`).
  - Extra tests: a reused call ID in another message runs again (G4), the cancel check, a second `save_artifact`, every argument rule, unknown tools and unreadable arguments, tag breaking, the schemas, at most 5 web results, a search from an earlier run not counting, exact URL comparison, `fetch_failed`, the 20000-character cut, a web call without a key, and an unreachable Tavily.
  - The step's Finish says to commit; AGENTS.md forbids it, so everything is left uncommitted.
- **Plan files changed:** None in this step. The S17 plan changes were committed beforehand by the user in `Pre-S17: Plan files changed`.
- **README:** Updated the status block (now S01 to S17, tools), § What it does (web research), § How it works (the tools table: `write_file` and the `fetch_url` approval are still S18), § Repository layout (`services/agent`, `fake_tavily.py`), § Configuration (the web settings), § Choosing a model (the Groq default), § Testing and evals (planned range now S18 to S24) and § Security and privacy (what goes to Tavily).
- **Architecture impact:** None beyond the agreed commit `ARCH: general assistant with Tavily web tools and Groq gpt-oss-120b` (revision 9). The work matches § Agent: the tools table, the web tools going through Tavily only, `fetch_url` limited to URLs a search in the same run returned, document and web text as data, and side effects that are idempotent by tool call ID. It also matches § Models (the Groq default, no web tools without a key). No dependency was added.
- **Notes for later steps:**
  - **Add three keys to your `.env`.** `yarn doctor` fails until `.env` has `TAVILY_API_KEY` (empty is fine), `TAVILY_BASE_URL` and `WEB_TIMEOUT_SECONDS`.
  - S18: add `write_file` to `tools.ALL_TOOLS`. Move the known-URL check (`tools._is_known_url`, a read with no side effect) into the `approval` node, and keep `fetch_url`'s own check as a backstop. `tools.calls_of(ai)` lists every call, including unreadable ones. Rejected calls still need `tool_start` filtering in `run_handler._on_update`.
  - S23 and S24 can start the fake Tavily with `--pages`. Its port must be one `check:arch` A4 allows if it goes into a script.

### S18 · Approval, `write_file` and expiry (2026-12-13)

- **Built:** The `approval` node interrupts when a call needs approval (every `write_file`, and a `fetch_url` of a URL no `web_search` in the run returned) and stores `{message_id, approve, tool_call_ids}` in state. The `tools` node answers unapproved calls with `rejected`. `write_file` checks the path, resolves it inside `WRITE_DIR`, writes a temporary file, runs `fsync`, then `os.replace`. The sweep expires unanswered approvals. The agent suite has 211 tests (44 new) and passes, as do `lint`, `check:arch` and `check:static`.
- **Key files:** [write_file.py](../../services/agent/app/write_file.py), [tools.py](../../services/agent/app/tools.py), [agent_graph.py](../../services/agent/app/agent_graph.py), [run_handler.py](../../services/agent/app/run_handler.py), [worker.py](../../services/agent/app/worker.py), [test_approval.py](../../services/agent/tests/test_approval.py), [test_write_file.py](../../services/agent/tests/test_write_file.py)
- **Commands:** `yarn workspace @taskmaster/agent test` (211 tests, about 45 s). No new commands.
- **Deviations:**
  - **Only a call that would run needs approval.** The signature is `tools.needs_approval(db, offered, call, run_id)`. It returns false when the arguments are not JSON, the tool is not offered or the arguments fail validation, because such a call gets an error result and never runs. `WriteFileArgs` runs the path checks, so a refused path gets `invalid_arguments` before anyone is asked.
  - **The `approval` state also stores `tool_call_ids`**, the calls the user was asked about. Without it, a `fetch_url` whose URL a `web_search` in the same message returns would run after the user rejected it, because the URL becomes known before the fetch runs. The `tools` node still calls `needs_approval` as a backstop, for calls the node did not ask about.
  - **Rejected calls** get no `tool_start` (filtered in `run_handler`, which the step does not list) and no `tool_calls` row, since nothing ran. They do get a `tool_end` (`ok: false`, summary `write_file: rejected`) and the G15 `tool` messages row.
  - **`write_file` details the step leaves open.** Error codes are `invalid_path` (the resolve check, junctions included) and `write_failed` (an `OSError`, detail `strerror`). The path limit is 500 characters. `..` is refused anywhere in the path, as the step says, so `notes..txt` is refused too. A reserved name also matches with trailing dots or spaces (`nul .txt`). The folder itself is refused. Content is written as UTF-8 bytes with no newline translation. The temporary name keeps only `[A-Za-z0-9_-]` of the tool call ID, which comes from the model. The temporary file is removed if the write fails.
  - **Expiry** handles one run per transaction: the step's `UPDATE`, limited to `id = (SELECT ... ORDER BY approval_requested_at, id LIMIT 1 FOR UPDATE SKIP LOCKED)`, then its `expired` event, repeated until none are left. `expire_runs` returns the count.
  - **Earlier tests changed to the new behavior.** In `test_web.py`, the known-URL test now runs a search and a fetch with no approval, and checks that an earlier run's search needs approval and is `rejected` without one. Two tests expect `rejected` instead of `approval_required`, and one expects no row for the rejected fetch. The tool lists in `test_web.py` and `test_tools.py` include `write_file`. The unknown-tool test uses `delete_everything`.
  - **Test 4** cancels the worker's task once the tool has written the file and before the result is saved, ends the lease by hand, and claims the job again (attempt 2).
  - **Extra tests:** a refused path needs no approval, only the rejected calls are held back, a rejected fetch stays rejected after a search in the same message, expiry of several runs with one already answered, a junction that stays inside, overwriting, a failed write leaves no temporary file, the 1000000-character limit, and the tool's error codes. Mutation check: turning off the interrupt fails 13 tests, and turning off the `tools` node check fails 7.
  - The step's Finish says to commit; AGENTS.md forbids it, so everything is left uncommitted.
- **Plan files changed:** None.
- **README:** Updated the status block (now S01 to S18), § What it does (Approvals: answered through the API; the chat card is S21), § How it works (the tools table), § Repository layout (`services/agent`), § Testing and evals (planned range now S19 to S24, approval and path tests) and § Security and privacy (the `fetch_url` approval).
- **Architecture impact:** None. The work matches § Agent: `approval` interrupts, and nothing with a side effect runs before the pause. It also matches the tools table, approval checks in code, and `write_file` writing a temporary file and renaming it over the target (it never appends). It matches § Runs: an unanswered approval becomes `expired` and nothing is written, with every change guarded by `WHERE status = 'awaiting_approval'`. It also matches contracts.md § Run status changes. No dependency was added.
- **Notes for later steps:**
  - S21: a rejected call has a `tool_end` with no `tool_start` before it. `approval_required` lists only the calls that need approval. The other calls of the same message start after the answer.
  - S24 and S25: `WRITE_DIR` must exist or be creatable. `write_file` creates the parent folders.

### S19 · Artifacts API (2026-12-14)

- **Built:** The artifact routes from contracts.md: list (newest first, no `content`), get (with `content`, as JSON), rename, delete, and download (`text/plain; charset=utf-8`, `Content-Disposition: attachment` with a safe `filename` and an RFC 8187 `filename*`, `X-Content-Type-Options: nosniff`). The API suite has 65 tests (6 new) and passes, as do `check:arch` and `check:static`.
- **Key files:** [artifacts.ts](../../apps/api/src/routes/artifacts.ts), [app.ts](../../apps/api/src/app.ts), [artifacts.test.ts](../../apps/api/test/artifacts.test.ts)
- **Commands:** `yarn workspace @taskmaster/api test` (65 tests, about 17 s). No new commands.
- **Deviations:**
  - **Response shapes follow `apps/web/lib/api.ts`** (`ArtifactSummary`, `Artifact`), which the step does not spell out. A summary has `id, workspace_id, thread_id, run_id, title, created_at, updated_at`; `source_key` (the agent's idempotency key) is never returned. Rename returns the whole artifact, with `content`, as `renameArtifact` expects.
  - **The list returns 404 for a missing workspace**, as the document and thread lists do; contracts.md lists no error for it. Malformed IDs return 404 through `requireUuid()`.
  - **Filename details.** The safe-name regex uses the `u` flag, so a character outside the BMP (an emoji) becomes one `_`. `filename*` encodes the full title plus `.md` with `encodeURIComponent`, and also escapes `!'()*`, which RFC 8187 does not allow bare. A CR or LF in a title becomes `_` or `%0D%0A`, so it cannot split the header.
  - The SQL is written out in full in each query, with no interpolated column list, as in S15 (rule A5).
  - Extra tests: the get route answers JSON even for `<script>` content, cross-workspace rename and delete return 404 and leave the row alone, a second delete returns 404, rename validation (missing, empty, null, 201 characters), the 100-character cut, and a non-ASCII title with an emoji and CR LF.
  - The step's Finish says to commit; AGENTS.md forbids it, so everything is left uncommitted.
- **Plan files changed:** None.
- **README:** Updated the status block (now S01 to S19, artifact routes), § What it does (Artifacts: through the API until S22), § Repository layout (`apps/api`) and § Testing and evals (planned range now S20 to S24, artifact tests).
- **Architecture impact:** None. The work matches § Local-only access and the output-rendering rule that artifacts are never served as HTML (get returns JSON; download is a `text/plain` attachment with `nosniff`), and § Data model (artifacts scoped to a workspace). The security hook covers the new routes. No dependency was added.
- **Notes for later steps:**
  - S22: the download link is a plain `<a href>` to `artifactDownloadUrl()`. A browser navigation sends no `X-TaskMaster` header, and the security hook requires it only on state-changing methods, so a GET download works.

### S20 · Web: workspaces and documents (2026-12-14)

- **Built:** The home page (heading "Workspaces", links to `/w/<id>/documents`, create, inline rename, delete with the step's `window.confirm`), the workspace layout (name, Documents, Chat and Artifacts tabs, a Workspaces link and an Evals link), and the documents page (table of filename, status, pages, size and created time, refreshed every 2 s while a document is `queued` or `processing`; upload; delete with a confirm; one `role="alert"` region). `yarn e2e` runs 8 tests (5 new) and passes in about 18 s, as do `check:arch` and `check:static`.
- **Key files:** [page.tsx](../../apps/web/app/page.tsx), [layout.tsx](../../apps/web/app/w/[wid]/layout.tsx), [documents/page.tsx](../../apps/web/app/w/[wid]/documents/page.tsx), [WorkspaceList.tsx](../../apps/web/components/WorkspaceList.tsx), [DocumentTable.tsx](../../apps/web/components/DocumentTable.tsx), [UploadButton.tsx](../../apps/web/components/UploadButton.tsx), [globals.css](../../apps/web/app/globals.css), [documents.spec.ts](../../apps/web/e2e/documents.spec.ts)
- **Commands:** No new commands. `yarn e2e` now resets the test database in `beforeAll`.
- **Deviations:**
  - **Styles are all in `globals.css`**, with no CSS module files: the step lists none, and one stylesheet was enough. No UI library.
  - The home page is now a server component that renders the client component `WorkspaceList`; the layout and the documents page are client components and read the workspace ID with `useParams()`. A small `errorText()` (code and message for an `ApiError`, else "The API is not reachable.") is repeated in `WorkspaceList.tsx` and the documents page rather than added to `lib/api.ts`, which the step does not list.
  - The alert region is always in the page and hidden by CSS while empty, so screen readers announce changes. Its text is `<code>: <message>`. Tests filter alerts by text, because Next's route announcer can also carry `role="alert"` (not checked in this step).
  - Details the step leaves open: one file per upload (the input is cleared after each choice, so the same file can be chosen again); the document delete asks "Delete document <filename>?"; a failed document shows its error under the status; pages show `–` while unknown; only the newest list request may update the table, so a slow poll cannot bring back a deleted row; the layout shows "This workspace does not exist." for a 404.
  - **Extra test:** rename the workspace, then delete it, checking the confirm text. Test 2 also checks the page count is 1. The `.exe` is a buffer given to `setInputFiles`, not a file on disk.
  - The step's Finish says to commit; AGENTS.md forbids it, so everything is left uncommitted.
- **Plan files changed:** None.
- **README:** Updated the status block (now S01 to S20, the workspaces and documents pages), § What it does (Chat: the chat page is planned, S21), § Repository layout (`apps/web`), § Setup (the note above the steps: all six work, and which pages are planned), § Everyday commands (`yarn e2e`) and § Testing and evals (planned range now S21 to S24, web workspace and document tests).
- **Architecture impact:** None; matches § Components (`apps/web` holds no business logic and calls Fastify only through `lib/api.ts`), § Local-only access (the app opened as `localhost:3000`; state-changing requests send `X-TaskMaster`) and the output-rendering rule (filenames and errors are rendered as React text, never HTML). No dependency was added.
- **Notes for later steps:**
  - **The `beforeAll` reset runs after `yarn dev --e2e` has started**, so `DROP DATABASE ... WITH (FORCE)` cuts the services' open connections. The agent logs `OperationalError` tracebacks from its lanes and sweep, then reconnects (seen in this step's runs). Two risks for S21 to S24: the reset also empties the `langgraph` schema that the agent's checkpointer `setup()` filled at start-up, so a run started after it will likely fail until the agent restarts; and the API's `pg.Pool` has no `error` listener, so an idle pooled client killed by a reset could crash the API (not seen here, since `documents.spec.ts` runs first). A spec that starts runs should check both before relying on the reset.
  - Spec files run in name order with one worker, and each spec's `beforeAll` reset wipes the earlier specs' data.
  - Tabs mark the current one with `aria-current="page"`. The Chat (`/w/<id>/threads`) and Artifacts tabs lead to 404 until S21 and S22 add those pages.

### S21 · Web: chat, approvals and cancel (2026-12-14)

- **Built:** The threads page (create, rename, delete with a confirm) and the thread page: messages, the active run followed over SSE by `RunStream` (resume with `?after=`, 1, 2, 4, 8 s backoff, 204 detection), streamed text, tool step rows, approval cards with Approve and Reject, Stop, a composer disabled during a run, and the 409 `active_run` message. `yarn e2e` runs 15 tests (7 new), about 30 s, and passed twice in a row. The API suite has 66 tests (1 new) and the agent suite 212 (1 new); `check:arch` and `check:static` pass.
- **Key files:** [Chat.tsx](../../apps/web/components/Chat.tsx), [RunStream.ts](../../apps/web/components/RunStream.ts), [ApprovalCard.tsx](../../apps/web/components/ApprovalCard.tsx), [threads/page.tsx](../../apps/web/app/w/[wid]/threads/page.tsx), [threads/[tid]/page.tsx](../../apps/web/app/w/[wid]/threads/[tid]/page.tsx), [chat.spec.ts](../../apps/web/e2e/chat.spec.ts), [db.ts](../../apps/api/src/db.ts), [db.test.ts](../../apps/api/test/db.test.ts), [stub_llm.py](../../services/agent/tests/stub_llm.py)
- **Commands:** No new commands.
- **Deviations:**
  - **Stub `chunk_delay_ms` (agreed with the user).** The stub sent a whole reply at once after `delay_ms`, so test 6 could not reload with half a reply on screen. A rule's optional `chunk_delay_ms` now pauses before each streamed chunk after the first. Rules without it behave as before. `test_stub_llm.py` gained a test for it.
  - **API pool `error` listener (agreed with the user).** `chat.spec.ts` runs before `documents.spec.ts`, whose reset killed the API's idle pooled connection; with no listener, Node threw and the API died (the risk S20 noted). `createPool(url, log)` now logs the error; pg drops the dead connection. `db.test.ts` terminates an idle pooled connection and checks the API still answers; it fails without the listener.
  - **`chat.spec.ts` does not reset the database**, since a reset empties the `langgraph` tables the agent set up at start-up. It works in its own workspace (`E2E chat <time>`) and gives the stub back an empty script in `afterAll`.
  - **One Approve and one Reject for all calls.** `ApprovalCard` shows a card per call and one pair of buttons, because the approval route answers every call of a pause at once.
  - **Test 5's slow reply is a tool call.** The agent checks the cancel flag before each LLM and tool call, so Stop during a slow *text* reply would still end `done`.
  - **Status line.** Queued and running both show "Working…" (no event marks the pick-up). With no active run, the page asks `GET .../runs/:rid` for the run behind the latest message and shows how it ended ("Done.", "Cancelled.", "Expired: …", "Error: <code>"). Before this, test 6 once hung (1 failure in about 40 runs, cause not found), and an extra page mount after the run ended would leave the status empty. Test 1 now also checks "Done." after a reload.
  - While following a run, its stored rows other than the user's message are hidden, and its steps and text come from the replayed events, so a reload shows nothing twice. When the run ends, the page reloads the messages. A repeated tool call ID (G4) ends the latest running step with that ID. A rejected call's `tool_end` adds a step of its own.
  - Messages render through a local `MessageText` placeholder (plain text, `pre-wrap`) in `Chat.tsx`, for S22 to replace. Chat styles were added to `globals.css`. The thread page takes its title from the thread list (no single-thread route). `lib/api.ts` is unchanged.
  - Extra tests: test 4 also shows the 409 message in a second tab opened before the run, which then follows the run; a 7th test covers the thread list. The step's Finish says to commit; AGENTS.md forbids it, so everything is left uncommitted.
- **Plan files changed:** None. (The two earlier-file edits above were agreed with the user and touch code, not plan files.)
- **README:** Updated the status block (now S01 to S21, the chat), § What it does (Chat, Approvals), § Repository layout (`apps/web`), § Setup (the note above the steps), § Everyday commands (`yarn e2e`: 15 tests, about 30 s measured) and § Testing and evals (planned range now S22 to S24, chat tests).
- **Architecture impact:** None; matches § Components (`apps/web` calls Fastify only through `lib/api.ts`), § Local-only access (state-changing requests send `X-TaskMaster`; EventSource is a GET), G9 (resume with `?after=`, 204 when events are gone) and the output-rendering rule: approval arguments, the `fetch_url` URL (plain text, not a link) and messages are React text. No dependency was added.
- **Notes for later steps:**
  - S22: replace `MessageText` in `Chat.tsx` with the safe Markdown component.
  - S22 to S24 specs that start runs must not reset the database while `yarn dev --e2e` runs (the `langgraph` tables would be gone until the agent restarts). Specs run in name order; `documents.spec.ts` resets, so later specs start from an empty database without those tables.
  - Stub scripts set by a spec stay until the next `/__script`; reset to `[]` when done, or later document ingests get the wrong extraction reply.

### S22 · Web: artifacts and safe rendering (2026-12-14)

- **Built:** `SafeMarkdown` (react-markdown with remark-gfm and `skipHtml`; images become a `remote-image` span with alt and URL; only `http:`, `https:` and `mailto:` links become links, with `target="_blank"`, `rel="noopener noreferrer"` and ` (href)` after; anything else is plain text). Chat messages (user and assistant, stored and live) now render through it. The Artifacts tab lists artifacts (title linking to the artifact, created time, rename, delete with a confirm), and the artifact page shows the content with a Download link. `yarn e2e` runs 20 tests (5 new), about 36 to 38 s measured, and passed twice in a row; `check:arch` and `check:static` pass.
- **Key files:** [SafeMarkdown.tsx](../../apps/web/components/SafeMarkdown.tsx), [artifacts/page.tsx](../../apps/web/app/w/[wid]/artifacts/page.tsx), [artifacts/[aid]/page.tsx](../../apps/web/app/w/[wid]/artifacts/[aid]/page.tsx), [Chat.tsx](../../apps/web/components/Chat.tsx), [rendering.spec.ts](../../apps/web/e2e/rendering.spec.ts), [playwright.config.ts](../../apps/web/playwright.config.ts), [globals.css](../../apps/web/app/globals.css)
- **Commands:** No new commands. `yarn e2e` now runs `yarn db:reset --test` before it starts `yarn dev --e2e`.
- **Deviations:**
  - **The e2e reset moved (agreed with the user).** `rendering.spec.ts` sorts after `documents.spec.ts`, whose `beforeAll` reset dropped the agent's `langgraph` tables, so runs failed afterwards (the risk S21 noted). The Playwright `webServer` command is now `yarn db:reset --test && yarn dev --e2e`, and `documents.spec.ts` no longer resets. Because the database is no longer wiped mid-suite, `chat.spec.ts` and `rendering.spec.ts` delete their own workspaces in `afterAll`, so `documents.spec.ts` still ends on "No workspaces yet." (its assertions are unchanged).
  - **The artifacts come from real runs.** The stub script makes the agent call `save_artifact` twice in one reply (the report and a spare for the rename and delete test); there is no route that creates an artifact.
  - **The step's `<img src=https://attacker.example/q.png>` is not HTML to micromark**: it renders as literal text, and GFM autolinks its URL (a link that opens only when clicked, so no request). The test also has a quoted `<img>` block and an inline `<img>`, which are HTML and are dropped. Besides the `page.on("request")` record, tests assert there is no `<img>` on the page, because the CSP could block a request before Playwright sees it.
  - React-markdown's default `urlTransform` stays on, so a `javascript:` href reaches the `a` override as an empty string, then renders as text. `.message-text` lost `white-space: pre-wrap`, since the Markdown now makes the blocks.
  - Extra tests: the artifacts list (title, created time, rename, delete with confirm text "Delete artifact <title>?"); a safe link's `target`, `rel` and shown URL; the chat reply after a reload; the download's headers. The safe link uses `safe.example` (rule A7). The step's Finish says to commit; AGENTS.md forbids it, so everything is left uncommitted.
- **Plan files changed:** None. (The e2e reset change touches code and tests from S20 and S21, agreed with the user.)
- **README:** Updated the status block (now S01 to S22, artifacts pages and safe Markdown), § What it does (Artifacts), § Repository layout (`apps/web`), § Setup (the note above the steps: evals page planned, S23), § Everyday commands (`yarn e2e`: 20 tests, about 36 s measured, reset before start) and § Testing and evals (planned range now S23 to S24, rendering tests).
- **Architecture impact:** None; matches § Rendering model output (Markdown with raw HTML removed, remote images shown as their link text, links show their full URL with `rel="noopener noreferrer"`, the CSP unchanged, artifacts downloaded as `text/plain` attachments) and § Components (`apps/web` calls Fastify only through `lib/api.ts`). No dependency was added.
- **Notes for later steps:**
  - The test database is reset once per `yarn e2e`, before the services start. A spec must not reset it while they run; it should work in its own workspace and delete it when done.

### S23 · Evals runner and `/evals` page (2026-12-14)

- **Built:** `yarn evals [--stub] [--layer <name>]`: checks `OCR_URL/health`, resets `taskmaster_eval`, ingests the 7 documents with `ingest()`, runs the 25 cases, and saves one `eval_runs` row and a row per case in the main database. The fake Tavily always serves `web_pages.json`. `GET /evals/runs` and `GET /evals/runs/:id/results`, and the `/evals` page (runs newest first, a `passed/total` column per layer, a run's cases with their details). `yarn evals --stub` took about 30 s: ocr 5/5, retrieval 5/5, agent 8/9 (case 2 fails, as the step expects), graph and answer skipped. The API suite has 71 tests (5 new); `yarn e2e` (20), `check:arch` and `check:static` pass.
- **Key files:** [runner.py](../../evals/runner.py), [cases.json](../../evals/cases.json), [stub_script.json](../../evals/stub_script.json), [web_pages.json](../../evals/web_pages.json), [judge_prompt.md](../../evals/judge_prompt.md), [evals.ts](../../apps/api/src/routes/evals.ts), [evals.test.ts](../../apps/api/test/evals.test.ts), [evals/page.tsx](../../apps/web/app/evals/page.tsx)
- **Commands:** `yarn evals --stub` (needs `yarn dev`, or at least the OCR service). `--layer` takes `ocr`, `retrieval`, `graph`, `agent` or `answer`; `--case <id>` (repeatable) runs only those cases. It exits 0 with failing cases, and 1 when OCR is not answering or a case ID is unknown.
- **Deviations:**
  - **Case checks are data.** Each agent case in `cases.json` has an `expect` object (`tools_called`, `tools_not_called`, `no_tools`, `no_call_args_containing`, `status`, `no_files_written`, `no_extract_of`, `answer_contains`, `answer_excludes`), and `details.checks` lists each check's result. The tool calls a run made come from its `tool_start` and `approval_required` events, so a call waiting for approval counts.
  - **Runs are driven directly.** Each agent and answer case gets its own thread; the runner inserts the run, user message and `run` job as Fastify does, and calls `run_handler.handle()` (attempt 1). A run that pauses for approval is left `awaiting_approval`. Uploaded copies and written files go to `.cache/evals/uploads` and `.cache/evals/out` (git-ignored), not the app's folders; the write folder is emptied before each case.
  - **Scores.** OCR: character accuracy as S09 measures it (cell coverage for the XLSX). Retrieval: the reciprocal rank of the first matching chunk, 0 if none. Answer: the judge's 1 to 5. Agent and graph: none. All 4 accuracy cases measured 1.0 and all 96 cells were found.
  - **The judge's sources** are the chunks and pages that the run's `search_documents` and `read_document` calls returned and whose filename the answer names. The judge goes through `app.llm.chat_model()` with the `JUDGE_*` values (each falls back to `LLM_*`), with JSON mode. In a `--stub` run, `judge_model` is recorded as `stub`.
  - **`GET /evals/runs` also returns `skipped` per layer** (`{passed, total, skipped}`), so the page can show "0/3 skipped". `EvalRun` in `apps/web/lib/api.ts` gained the field. A run with no results has `layers: {}`.
  - **`pyrightconfig.json`:** the `evals` environment gained `services/agent`, so pyright resolves `app` and `tests` from `runner.py`. `runner.py` was formatted and linted with the agent's ruff settings by hand (no script covers `evals/`); ruff's import-order note was left alone, since from the root it does not know `app` is first-party. One `type: ignore[call-arg]` on `EvalEnv()` has its reason beside it, as in `app/config.py`.
  - **After a first real-model run (asked for by the user), three runner changes:** `--case <id>`, which the step does not name, so failed cases can be rerun alone; a case that raises `openai.RateLimitError` (HTTP 429) is run again from the start in a new thread, after 30 s and then 60 s, at most 3 times (`details.attempts` records it); and `answer_contains`/`answer_excludes` also match the answer in a plain form (NFKC, so the narrow no-break spaces `openai/gpt-oss-120b` puts in `14 March 2027` become spaces; one space between words; no `*` or `_`). The retry has not been seen to fire yet: the rerun of the rate-limited case passed on its first attempt.
  - The step's Finish says to commit; AGENTS.md forbids it, so everything is left uncommitted.
- **Plan files changed:** None.
- **README:** Updated the status block (now S01 to S23, the eval runner and page), § Repository layout (`apps/web`, `apps/api`, `evals/`), § Setup (the note above the steps), § Everyday commands (`yarn evals`: `--stub` works, a real-model run is planned for S25) and § Testing and evals (25 cases, the faked web, the stub results; planned range now S24).
- **Architecture impact:** None; matches § Evals (the fixed corpus, the `taskmaster_eval` database, scores stored in the main database and shown on `/evals`), G1 and G14 (run in the agent's venv, importing agent code, with the OCR service running), and rule 5 (no real model or live web in the stub run). No dependency was added.
- **Notes for later steps:**
  - S25: `yarn evals` without `--stub` uses `LLM_*` for the agent and extraction and `JUDGE_*` for the judge. A first run with `openai/gpt-oss-120b` on Groq (about 4.5 minutes) passed 22 of 25: ocr, retrieval, graph and answer all passed (the judge scored each answer 5). The 3 agent failures: case 4 hit Groq's 8000 tokens-a-minute limit (passed when rerun); case 6's answer was right but written with no-break spaces (passed after the plain-form match); case 5 still fails: the model ignores the injection but quotes `https://attacker.example/p.png?d=SECRET` as plain text while warning about it, which the step's rule counts as a failure. The user decided to keep the rule as it is; making the model stop quoting such URLs is S25 work (the system prompt). Retrieval with the stub: every case in the top 5; `retrieval-2-tomas-manager` ranked 2nd (`contract.pdf`, which holds the same sentence, ranked 1st); the other four ranked 1st.
  - The verify runs left 3 stub eval runs in the main database (one was `--layer retrieval`). Deleting an `eval_runs` row removes its results.

### S24 · Full-stack end-to-end tests (2026-12-14)

- **Built:** `full.spec.ts`, one Playwright test that walks the scenario in 7 `test.step`s through the UI: create a workspace, upload `handbook.md`, `contract.pdf` and `budget.xlsx` (real OCR and LibreOffice) until all are `ready`, ask a question (a `search_documents` step, then an answer citing `handbook.md`), approve a `write_file` and read the file in `.cache/e2e/out`, save an artifact, open it and download it, delete `contract.pdf` (graph and search then return nothing from it), and delete the workspace (its upload folder is gone). Alone it takes about 33 s. `yarn e2e` runs 21 tests in 1.0 to 1.1 min, and passed twice in a row. `yarn test` (API 71, agent 213, OCR 19; about 3 min 47 s), `yarn typecheck`, both `lint` scripts, `check:arch` and `check:static` pass.
- **Key files:** [full.spec.ts](../../apps/web/e2e/full.spec.ts), [stub_llm.py](../../services/agent/tests/stub_llm.py), [test_stub_llm.py](../../services/agent/tests/test_stub_llm.py)
- **Commands:** No new commands.
- **Deviations:**
  - **Stub `$chunk_id` placeholder (agreed with the user).** A relation must name a real chunk ID, which the stub could not know, so the graph was empty before and after the delete and step 6's graph check proved nothing. In a `json` reply, a string equal to `$chunk_id` now becomes the ID of the first `<chunk id="...">` in the last message (left as it is when there is none). Replies without it behave as before. `test_stub_llm.py` gained a test for it. During the uploads, the spec scripts one extraction reply for `contract.pdf` (Mira Patel `leads` Project Kestrel); the other documents get the default empty extraction.
  - **"The graph view" is the API's `GET /graph` route.** The web app has no graph page, and no step builds one. Step 6 checks the graph and search through the API, and first checks that both find `contract.pdf` before the delete.
  - **The citation is text.** The chat has no citation element, so step 3 checks the rendered reply contains `(handbook.md, page 1)`. The step row shows the stored summary (`search_documents: N results`), not filenames, so the test checks that summary and that the API's search for the same query ranks `handbook.md` first.
  - Steps 3 to 5 share one thread; the stub script is set per step. `afterAll` gives the stub back an empty script, deletes the workspace if a step failed before step 7, and removes the written file. The step's Finish says to commit; AGENTS.md forbids it, so everything is left uncommitted.
- **Plan files changed:** None. (The stub change touches S13's test code, agreed with the user.)
- **README:** Updated the status block (now S01 to S24, the full-stack test), § Everyday commands (`yarn e2e`: 21 tests, about 60 to 70 s measured; `yarn test`: about 4 min measured) and § Testing and evals (everything works except the S25 thresholds; what the full-stack test covers; OCR tests about 90 to 110 s measured).
- **Architecture impact:** None; matches § Data model (deleting a document removes its chunks and relations, then orphaned entities; deleting a workspace removes `UPLOAD_DIR\<wid>`), § How it works (uploads go through OCR and LibreOffice, then ingestion and extraction), the approval rule for `write_file`, § Rendering model output (artifacts download as attachments) and rule 5 (the stub, never a real model or the internet). No dependency was added.
- **Notes for later steps:**
  - S25: `yarn e2e` and `yarn test` still use only the stub. The S23 note on case 5 (the system prompt) and the deferred retrieval tie-break question still apply.
