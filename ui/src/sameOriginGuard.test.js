import { describe, expect, it } from "vitest";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

/**
 * Guard: every API request in the UI must route through the shared BASE
 * export from api.js. On prod the app is a static Cloudflare Pages host
 * (app.rivus.global) and the API lives at VITE_API_BASE, so a bare
 * same-origin path like fetch("/api/...") silently targets the static
 * host and breaks only in production (see PRs #845/#851).
 *
 * A call site is flagged when fetch( or rivusFetch( is passed a string
 * or template literal that starts with "/" instead of `${BASE}...`.
 */

const SRC_DIR = path.dirname(fileURLToPath(import.meta.url));

const BARE_PATH_CALL = /\b(?:rivusFetch|fetch)\(\s*(?:"\/|'\/|`\/)/;

function sourceFiles(dir) {
  const out = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      out.push(...sourceFiles(full));
    } else if (
      /\.(js|jsx)$/.test(entry.name) &&
      !/\.test\.(js|jsx)$/.test(entry.name)
    ) {
      out.push(full);
    }
  }
  return out;
}

describe("same-origin request guard", () => {
  it("no fetch/rivusFetch call site uses a bare same-origin path", () => {
    const offenders = [];
    for (const file of sourceFiles(SRC_DIR)) {
      const lines = fs.readFileSync(file, "utf8").split("\n");
      lines.forEach((line, i) => {
        if (BARE_PATH_CALL.test(line)) {
          offenders.push(`${path.relative(SRC_DIR, file)}:${i + 1}: ${line.trim()}`);
        }
      });
    }
    expect(offenders, `Bare same-origin API calls found — prefix with \${BASE} from api.js:\n${offenders.join("\n")}`).toEqual([]);
  });
});
