import { spawn, type SpawnOptions } from "node:child_process";
import { createHash } from "node:crypto";
import { promises as fs } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type { Readable } from "node:stream";
import { z } from "zod";
import {
  AuthorityCountsSchema,
  REMOTE_EVIDENCE_CLASS,
  RemoteAttemptIdSchema,
  ValidateAuthorityInputSchema,
  ValidateAuthorityOutputSchema,
  ValidateRemoteAttemptInputSchema,
  ValidateRemoteAttemptOutputSchema,
  type ValidateAuthorityInput,
  type ValidateAuthorityOutput,
  type ValidateRemoteAttemptInput,
  type ValidateRemoteAttemptOutput,
} from "./mcp-contract.js";

const PYTHON_EXECUTABLE = "python";

const AUTHORITY_WRAPPER = "scripts/tools/validate_mathematical_research.py";
const REMOTE_WRAPPER = "scripts/tools/rh_remote_research_verification.py";
const STATE_PATH =
  "systems/mathematical_research/projects/riemann_hypothesis/research_state.json";
const STATE_SCHEMA_PATH =
  "systems/mathematical_research/contracts/schemas/research_state.schema.json";
const REMOTE_PROFILE_PATH =
  "systems/mathematical_research/contracts/rh_remote_research_verification_profile.v1.json";
const REMOTE_EVIDENCE_PREFIX =
  "artifacts/workstation_control/remote_compute/collected";

export type ValidationErrorClass =
  | "input_unavailable"
  | "input_unsafe"
  | "input_changed"
  | "child_unavailable"
  | "child_contract_invalid"
  | "child_exit_invalid"
  | "invalid_evidence";

export class MathematicalResearchValidationError extends Error {
  readonly errorClass: ValidationErrorClass;

  constructor(errorClass: ValidationErrorClass) {
    super(`Mathematical Research validation failed (${errorClass}).`);
    this.name = "MathematicalResearchValidationError";
    this.errorClass = errorClass;
  }
}

export interface MathematicalResearchValidationClient {
  validateAuthority(input: ValidateAuthorityInput): Promise<ValidateAuthorityOutput>;
  validateRemoteAttempt(
    input: ValidateRemoteAttemptInput,
  ): Promise<ValidateRemoteAttemptOutput>;
}

interface SpawnedChild {
  readonly stdout: Readable;
  once(event: "error", listener: (error: Error) => void): this;
  once(
    event: "close",
    listener: (code: number | null, signal: NodeJS.Signals | null) => void,
  ): this;
}

export type SpawnLike = (
  command: string,
  args: readonly string[],
  options: SpawnOptions,
) => SpawnedChild;

interface AdapterOptions {
  repoRoot?: string;
  spawnImpl?: SpawnLike;
}

interface InputDigest {
  relativePath: string;
  sha256: string;
}

interface ChildResult {
  exitCode: number;
  stdout: string;
}

const nodeSpawn: SpawnLike = (command, args, options) =>
  spawn(command, [...args], options) as unknown as SpawnedChild;

function defaultRepoRoot(): string {
  const sourcePath = fileURLToPath(import.meta.url);
  const serviceRoot = path.resolve(path.dirname(sourcePath), "..");
  return path.resolve(serviceRoot, "..", "..", "..", "..");
}

function environmentValue(name: string): string | undefined {
  const wanted = name.toLowerCase();
  const found = Object.entries(process.env).find(
    ([key, value]) => key.toLowerCase() === wanted && value !== undefined,
  );
  return found?.[1];
}

export function sanitizedPythonEnvironment(): NodeJS.ProcessEnv {
  const result: NodeJS.ProcessEnv = {
    PYTHONDONTWRITEBYTECODE: "1",
    PYTHONIOENCODING: "utf-8",
    PYTHONUTF8: "1",
  };
  for (const name of [
    "SYSTEMROOT",
    "WINDIR",
    "PATH",
    "PATHEXT",
    "COMSPEC",
    "TEMP",
    "TMP",
  ]) {
    const value = environmentValue(name);
    if (value !== undefined) result[name] = value;
  }
  return result;
}

function containedRelativePath(repoRoot: string, candidate: string): boolean {
  const relative = path.relative(repoRoot, candidate);
  return relative === "" || (!relative.startsWith(`..${path.sep}`) && relative !== ".." && !path.isAbsolute(relative));
}

async function rejectSymlinkAncestors(repoRoot: string, relativePath: string): Promise<void> {
  let current = repoRoot;
  for (const segment of relativePath.split("/")) {
    current = path.join(current, segment);
    let stat;
    try {
      stat = await fs.lstat(current);
    } catch {
      throw new MathematicalResearchValidationError("input_unavailable");
    }
    if (stat.isSymbolicLink()) {
      throw new MathematicalResearchValidationError("input_unsafe");
    }
  }
}

async function digestFixedInput(
  repoRoot: string,
  relativePath: string,
): Promise<InputDigest> {
  await rejectSymlinkAncestors(repoRoot, relativePath);
  const candidate = path.resolve(repoRoot, ...relativePath.split("/"));
  let realRepoRoot: string;
  let realCandidate: string;
  let stat;
  try {
    [realRepoRoot, realCandidate, stat] = await Promise.all([
      fs.realpath(repoRoot),
      fs.realpath(candidate),
      fs.stat(candidate),
    ]);
  } catch {
    throw new MathematicalResearchValidationError("input_unavailable");
  }
  if (!containedRelativePath(realRepoRoot, realCandidate) || !stat.isFile()) {
    throw new MathematicalResearchValidationError("input_unsafe");
  }
  const digest = createHash("sha256");
  let observedBytes = 0;
  try {
    const handle = await fs.open(realCandidate, "r");
    try {
      const opened = await handle.stat();
      if (!opened.isFile() || opened.size !== stat.size) {
        throw new MathematicalResearchValidationError("input_changed");
      }
      for await (const chunk of handle.createReadStream({ autoClose: false })) {
        const bytes = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
        observedBytes += bytes.byteLength;
        digest.update(bytes);
      }
      const closed = await handle.stat();
      if (closed.size !== opened.size || closed.mtimeMs !== opened.mtimeMs) {
        throw new MathematicalResearchValidationError("input_changed");
      }
    } finally {
      await handle.close();
    }
  } catch (error) {
    if (error instanceof MathematicalResearchValidationError) throw error;
    throw new MathematicalResearchValidationError("input_unavailable");
  }
  if (observedBytes !== stat.size) {
    throw new MathematicalResearchValidationError("input_changed");
  }
  return {
    relativePath,
    sha256: digest.digest("hex"),
  };
}

async function digestFixedInputs(
  repoRoot: string,
  relativePaths: readonly string[],
): Promise<InputDigest[]> {
  return Promise.all(
    relativePaths.map((item) => digestFixedInput(repoRoot, item)),
  );
}

async function assertInputsUnchanged(
  repoRoot: string,
  before: readonly InputDigest[],
): Promise<void> {
  let after: InputDigest[];
  try {
    after = await digestFixedInputs(
      repoRoot,
      before.map((item) => item.relativePath),
    );
  } catch {
    throw new MathematicalResearchValidationError("input_changed");
  }
  if (
    after.length !== before.length ||
    after.some((item, index) => item.sha256 !== before[index]?.sha256)
  ) {
    throw new MathematicalResearchValidationError("input_changed");
  }
}

function authorityInputPaths(): string[] {
  return [AUTHORITY_WRAPPER, STATE_PATH, STATE_SCHEMA_PATH];
}

function remoteInputPaths(attemptId: string): string[] {
  return [
    REMOTE_WRAPPER,
    REMOTE_PROFILE_PATH,
    `${REMOTE_EVIDENCE_PREFIX}/${attemptId}/receipt.json`,
    `${REMOTE_EVIDENCE_PREFIX}/${attemptId}/collection-attestation.json`,
  ];
}

function decodeJson(text: string): unknown {
  try {
    return JSON.parse(text) as unknown;
  } catch {
    throw new MathematicalResearchValidationError("child_contract_invalid");
  }
}

const FindingWireSchema = z
  .object({
    severity: z.enum(["ERROR", "WARNING"]),
  })
  .strip();

const ErrorWireSchema = z
  .object({
    code: z.string().min(1),
  })
  .strip();

const AuthorityWireSchema = z
  .object({
    schema_version: z.literal("tool_result.v1"),
    tool_id: z.literal("tool.validator.mathematical_research"),
    status: z.enum(["ok", "error"]),
    verb: z.literal("validate"),
    data: z
      .object({
        counts: z.record(z.string(), z.unknown()),
        findings: z.array(FindingWireSchema),
      })
      .strip(),
    errors: z.array(ErrorWireSchema),
  })
  .strip();

const RemoteWireSchema = z
  .object({
    schema_version: z.literal("tool_result.v1"),
    tool_id: z.literal("tool.mathematical_research.rh_remote_research_verification"),
    status: z.enum(["ok", "error"]),
    verb: z.literal("validate"),
    data: z
      .object({
        attempt_id: RemoteAttemptIdSchema.optional(),
        valid: z.boolean().optional(),
        verification_outcome: z.enum(["passed", "failed", "invalid"]).optional(),
        evidence_class: z.string().optional(),
        mathematical_effect: z.string().optional(),
        may_promote_claim: z.boolean().optional(),
        may_change_proof_state: z.boolean().optional(),
      })
      .strip(),
    errors: z.array(ErrorWireSchema),
  })
  .strip();

function parseAuthorityResult(result: ChildResult): ValidateAuthorityOutput {
  const parsed = AuthorityWireSchema.safeParse(decodeJson(result.stdout));
  if (!parsed.success) {
    throw new MathematicalResearchValidationError("child_contract_invalid");
  }
  const value = parsed.data;
  const errorCount = value.data.findings.filter(
    (item) => item.severity === "ERROR",
  ).length;
  const valid = errorCount === 0;
  if (
    (valid && (result.exitCode !== 0 || value.status !== "ok" || value.errors.length !== 0)) ||
    (!valid &&
      (result.exitCode !== 1 || value.status !== "error" || value.errors.length !== errorCount))
  ) {
    throw new MathematicalResearchValidationError("child_exit_invalid");
  }

  const allowedCountKeys = new Set(Object.keys(AuthorityCountsSchema.shape));
  const projectedCounts = Object.fromEntries(
    Object.entries(value.data.counts).filter(([key]) => allowedCountKeys.has(key)),
  );
  const counts = AuthorityCountsSchema.safeParse(projectedCounts);
  if (!counts.success) {
    throw new MathematicalResearchValidationError("child_contract_invalid");
  }
  return ValidateAuthorityOutputSchema.parse({
    valid,
    finding_count: value.data.findings.length,
    error_count: errorCount,
    counts: counts.data,
    mathematical_effect: "none",
    may_change_proof_state: false,
  });
}

function parseRemoteResult(
  result: ChildResult,
  expectedAttemptId: string,
): ValidateRemoteAttemptOutput {
  const parsed = RemoteWireSchema.safeParse(decodeJson(result.stdout));
  if (!parsed.success) {
    throw new MathematicalResearchValidationError("child_contract_invalid");
  }
  const value = parsed.data;
  if (result.exitCode === 2) {
    throw new MathematicalResearchValidationError("invalid_evidence");
  }
  const data = value.data;
  if (
    data.attempt_id !== expectedAttemptId ||
    data.valid !== true ||
    (data.verification_outcome !== "passed" && data.verification_outcome !== "failed") ||
    data.evidence_class !== REMOTE_EVIDENCE_CLASS ||
    data.mathematical_effect !== "none" ||
    data.may_promote_claim !== false ||
    data.may_change_proof_state !== false
  ) {
    if (data.verification_outcome === "invalid" || data.valid === false) {
      throw new MathematicalResearchValidationError("invalid_evidence");
    }
    throw new MathematicalResearchValidationError("child_contract_invalid");
  }
  const passed = data.verification_outcome === "passed";
  if (
    (passed && (result.exitCode !== 0 || value.status !== "ok" || value.errors.length !== 0)) ||
    (!passed && (result.exitCode !== 1 || value.status !== "error" || value.errors.length !== 0))
  ) {
    throw new MathematicalResearchValidationError("child_exit_invalid");
  }
  return ValidateRemoteAttemptOutputSchema.parse({
    attempt_id: expectedAttemptId,
    valid: true,
    verification_outcome: data.verification_outcome,
    evidence_class: REMOTE_EVIDENCE_CLASS,
    mathematical_effect: "none",
    may_promote_claim: false,
    may_change_proof_state: false,
  });
}

async function runChild(
  spawnImpl: SpawnLike,
  repoRoot: string,
  args: readonly string[],
): Promise<ChildResult> {
  let child: SpawnedChild;
  try {
    child = spawnImpl(PYTHON_EXECUTABLE, args, {
      cwd: repoRoot,
      env: sanitizedPythonEnvironment(),
      shell: false,
      windowsHide: true,
      detached: process.platform !== "win32",
      stdio: ["ignore", "pipe", "ignore"],
    });
  } catch {
    throw new MathematicalResearchValidationError("child_unavailable");
  }

  return new Promise<ChildResult>((resolve, reject) => {
    const chunks: Buffer[] = [];
    let totalBytes = 0;
    let settled = false;
    const settleError = (errorClass: ValidationErrorClass): void => {
      if (settled) return;
      settled = true;
      reject(new MathematicalResearchValidationError(errorClass));
    };

    child.stdout.on("data", (chunk: Buffer | string) => {
      if (settled) return;
      const bytes = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
      totalBytes += bytes.byteLength;
      chunks.push(bytes);
    });
    child.once("error", () => settleError("child_unavailable"));
    child.once("close", (code) => {
      if (settled) return;
      settled = true;
      if (code === null || !Number.isSafeInteger(code)) {
        reject(new MathematicalResearchValidationError("child_exit_invalid"));
        return;
      }
      let stdout: string;
      try {
        stdout = new TextDecoder("utf-8", { fatal: true }).decode(
          Buffer.concat(chunks, totalBytes),
        );
      } catch {
        reject(new MathematicalResearchValidationError("child_contract_invalid"));
        return;
      }
      resolve({ exitCode: code, stdout });
    });
  });
}

function validationErrorClass(error: unknown): ValidationErrorClass {
  return error instanceof MathematicalResearchValidationError
    ? error.errorClass
    : "child_contract_invalid";
}

export class ChildProcessMathematicalResearchValidationClient
  implements MathematicalResearchValidationClient
{
  readonly #repoRoot: string;
  readonly #spawn: SpawnLike;

  constructor(options: AdapterOptions = {}) {
    this.#repoRoot = path.resolve(options.repoRoot ?? defaultRepoRoot());
    this.#spawn = options.spawnImpl ?? nodeSpawn;
  }

  async validateAuthority(input: ValidateAuthorityInput): Promise<ValidateAuthorityOutput> {
    ValidateAuthorityInputSchema.parse(input);
    const before = await digestFixedInputs(this.#repoRoot, authorityInputPaths());
    const result = await runChild(
      this.#spawn,
      this.#repoRoot,
      [
        "-I",
        "-B",
        path.join(this.#repoRoot, ...AUTHORITY_WRAPPER.split("/")),
        "validate",
        "--root",
        this.#repoRoot,
        "--format",
        "json",
      ],
    );
    await assertInputsUnchanged(this.#repoRoot, before);
    return parseAuthorityResult(result);
  }

  async validateRemoteAttempt(
    input: ValidateRemoteAttemptInput,
  ): Promise<ValidateRemoteAttemptOutput> {
    const safeInput = ValidateRemoteAttemptInputSchema.parse(input);
    try {
      const before = await digestFixedInputs(
        this.#repoRoot,
        remoteInputPaths(safeInput.attempt_id),
      );
      const result = await runChild(
        this.#spawn,
        this.#repoRoot,
        [
          "-I",
          "-B",
          path.join(this.#repoRoot, ...REMOTE_WRAPPER.split("/")),
          "validate",
          "--attempt-id",
          safeInput.attempt_id,
          "--format",
          "json",
        ],
      );
      await assertInputsUnchanged(this.#repoRoot, before);
      return parseRemoteResult(result, safeInput.attempt_id);
    } catch (error) {
      const errorClass = validationErrorClass(error);
      if (
        errorClass === "input_unavailable" ||
        errorClass === "input_unsafe" ||
        errorClass === "input_changed"
      ) {
        throw new MathematicalResearchValidationError("invalid_evidence");
      }
      throw error;
    }
  }
}

export function mathematicalResearchValidationErrorClass(
  error: unknown,
): ValidationErrorClass {
  return validationErrorClass(error);
}
