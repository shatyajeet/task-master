// yarn check:static: the checks that need no running service and no database.
//
// It runs every check, even after one fails, so a single run lists everything to fix:
//   - ruff check and ruff format --check on both Python services
//   - yarn typecheck (TypeScript: api and web)
//   - pyright on all Python code (services and evals), as configured in pyrightconfig.json
//   - every .json file in the repository parses (tsconfig*.json and .vscode/ allow comments, so they are skipped)
//
// Exit code 0 when every check passes, 1 otherwise.

import { execFileSync, spawnSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const pyWrapper = join(root, "scripts", "py.mjs");
const isWindows = process.platform === "win32";

function run(command, args, { shell = false } = {}) {
  const result = spawnSync(command, args, { cwd: root, encoding: "utf8", shell });
  const output = `${result.stdout ?? ""}${result.stderr ?? ""}`.trim();
  return { ok: result.status === 0, output: result.error ? String(result.error) : output };
}

const ruff = (service, ...args) => run(process.execPath, [pyWrapper, service, "-m", "ruff", ...args]);

function pyright() {
  const bin = join(root, "node_modules", ".bin", isWindows ? "pyright.cmd" : "pyright");
  if (!existsSync(bin)) {
    return { ok: false, output: "pyright is not installed. Run: yarn install --immutable" };
  }
  return run(bin, [], { shell: isWindows });
}

function jsonFiles() {
  // Tracked and new files alike: a step's own files are untracked until the user commits.
  const args = ["-C", root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.json"];
  const out = execFileSync("git", args, { encoding: "utf8" });
  return out
    .split("\0")
    .filter(Boolean)
    .filter((file) => !/(^|\/)tsconfig[^/]*\.json$/.test(file) && !file.startsWith(".vscode/"));
}

function jsonParses() {
  const problems = [];
  const files = jsonFiles();
  for (const file of files) {
    try {
      JSON.parse(readFileSync(join(root, file), "utf8"));
    } catch (error) {
      problems.push(`${file}: ${error.message}`);
    }
  }
  return { ok: problems.length === 0, output: problems.join("\n") || `${files.length} files parse` };
}

const checks = [
  ["ruff check, agent", () => ruff("agent", "check", "services/agent")],
  ["ruff format, agent", () => ruff("agent", "format", "--check", "services/agent")],
  ["ruff check, ocr", () => ruff("ocr", "check", "services/ocr")],
  ["ruff format, ocr", () => ruff("ocr", "format", "--check", "services/ocr")],
  ["typecheck (TypeScript)", () => run("yarn", ["typecheck"], { shell: isWindows })],
  ["pyright", pyright],
  ["JSON files parse", jsonParses],
];

let failed = 0;
for (const [name, check] of checks) {
  const { ok, output } = check();
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}`);
  if (!ok) {
    failed += 1;
    console.log(output.split("\n").map((line) => `      ${line}`).join("\n"));
  }
}
console.log(failed === 0 ? "check:static: ok" : `check:static: ${failed} of ${checks.length} checks failed`);
process.exit(failed === 0 ? 0 : 1);
