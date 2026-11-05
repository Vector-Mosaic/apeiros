import { execFile } from "node:child_process";
import { promises as fs } from "node:fs";
import path from "node:path";
import { promisify } from "node:util";
import { MathematicalResearchValidationError, sanitizedPythonEnvironment, type AdapterOptions } from "./adapter.js";

const execute = promisify(execFile);
const ENTRY = "systems/mathematical_research/services/mathematical-research-mcp/dist/main.js";

type VerifyRunner = (command: string, args: string[], options: {
  cwd: string; env: NodeJS.ProcessEnv; encoding: "utf8"; maxBuffer: number; windowsHide: boolean;
}) => Promise<{stdout: string}>;

export async function verifyInstalledClient(
  binding: AdapterOptions,
  entrypoint: string,
  run: VerifyRunner = execute,
): Promise<void> {
  try {
    if (await fs.realpath(entrypoint) !== await fs.realpath(path.join(binding.repoRoot, ENTRY))) {
      throw new Error("entrypoint");
    }
    // This bounds only the install owner's small metadata readback. The retained
    // scientific interpreter still has no repository deadline or payload cap.
    const result = await run(binding.pythonExecutable, ["-I", "-B",
      path.join(binding.repoRoot, "scripts/tools/observation_clients.py"), "validate",
      "--runtime-id", "mathematical_research.mcp", "--format", "json"], {
      cwd: binding.repoRoot, env: sanitizedPythonEnvironment(), encoding: "utf8",
      maxBuffer: 1024 * 1024, windowsHide: true,
    });
    const value = JSON.parse(result.stdout) as Record<string, unknown>;
    if (value.status !== "validated" || value.product !== "rh-observation-clients" ||
        value.runtime_id !== "mathematical_research.mcp") throw new Error("installation");
  } catch {
    throw new MathematicalResearchValidationError("input_unavailable");
  }
}
