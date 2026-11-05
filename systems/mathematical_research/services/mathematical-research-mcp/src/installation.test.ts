import assert from "node:assert/strict";
import { promises as fs } from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { verifyInstalledClient } from "./installation.js";
import { MathematicalResearchValidationError } from "./adapter.js";

test("startup validates its actual installed entry and exact interpreter before stdio", async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), "math-mcp-install-"));
  try {
    const entry = path.join(root, "systems/mathematical_research/services/mathematical-research-mcp/dist/main.js");
    await fs.mkdir(path.dirname(entry), {recursive: true});
    await fs.writeFile(entry, "fixture");
    const binding = {repoRoot: root, collectedRoot: root, pythonExecutable: process.execPath};
    let calls = 0;
    await verifyInstalledClient(binding, entry, async (command, args) => {
      calls++;
      assert.equal(command, process.execPath);
      assert.deepEqual(args, ["-I", "-B", path.join(root, "scripts/tools/observation_clients.py"),
        "validate", "--runtime-id", "mathematical_research.mcp", "--format", "json"]);
      return {stdout: JSON.stringify({status: "validated", product: "rh-observation-clients", runtime_id: "mathematical_research.mcp"})};
    });
    assert.equal(calls, 1);
    await assert.rejects(verifyInstalledClient(binding, entry, async () => ({stdout: "PRIVATE_INVALID"})),
      (error: unknown) => error instanceof MathematicalResearchValidationError && !error.message.includes("PRIVATE"));
    const other = path.join(root, "other.js");
    await fs.writeFile(other, "fixture");
    await assert.rejects(verifyInstalledClient(binding, other, async () => {throw new Error("must not launch");}),
      MathematicalResearchValidationError);
  } finally {
    await fs.rm(root, {recursive: true, force: true});
  }
});
