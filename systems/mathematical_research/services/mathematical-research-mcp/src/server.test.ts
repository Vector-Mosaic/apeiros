import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { promises as fs } from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import type { Transport } from "@modelcontextprotocol/sdk/shared/transport.js";
import {
  ChildProcessMathematicalResearchValidationClient,
  MathematicalResearchValidationError,
  type MathematicalResearchValidationClient,
} from "./adapter.js";
import { startupFailureRecord } from "./audit.js";
import { MCP_PROTOCOL_REVISION } from "./mcp-contract.js";
import {
  createMathematicalResearchMcpServer,
  type AuditRecord,
} from "./server.js";
import { ExactProtocolVersionTransport } from "./transport.js";

const AUTHORITY_RESULT = {
  valid: true,
  scope: "all" as const,
  finding_count: 0,
  error_count: 0,
  counts: { claims: 3, dag_edges: 1 },
  mathematical_effect: "none" as const,
  may_change_proof_state: false as const,
};

const REMOTE_RESULT = {
  attempt_id: "rca-0123456789abcdef0123",
  valid: true as const,
  verification_outcome: "failed" as const,
  evidence_class: "software_and_finite_calculations_only" as const,
  mathematical_effect: "none" as const,
  may_promote_claim: false as const,
  may_change_proof_state: false as const,
};

const SOURCE_REPO_ROOT = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "..",
  "..",
  "..",
  "..",
  "..",
);
const REAL_REMOTE_SOURCE_PATHS = [
  "scripts/tools/rh_remote_research_verification.py",
  "systems/mathematical_research/contracts/rh_remote_research_verification_profile.v1.json",
  "systems/mathematical_research/packages/research_core/research_core/remote_research_verification_contract.py",
  "systems/mathematical_research/packages/research_core/research_core/validator.py",
  "systems/mathematical_research/packages/research_core/research_core/json_support.py",
] as const;
const FIXTURE_DIGEST = "a".repeat(64);
const FIXTURE_SOURCE_COMMIT = "b".repeat(40);
const FIXTURE_PYTHON = "/example/research-install/rh/.venv/bin/python";

interface RemoteFixture {
  root: string;
  attemptId: string;
  sentinel: string;
}

function sortedJsonValue(value: unknown): unknown {
  if (Array.isArray(value)) return value.map((item) => sortedJsonValue(item));
  if (typeof value !== "object" || value === null) return value;
  return Object.fromEntries(
    Object.entries(value as Record<string, unknown>)
      .sort(([left], [right]) => left.localeCompare(right))
      .map(([key, item]) => [key, sortedJsonValue(item)]),
  );
}

function canonicalJsonBytes(value: unknown): Buffer {
  return Buffer.from(`${JSON.stringify(sortedJsonValue(value))}\n`, "utf8");
}

function sha256(value: string | Buffer): string {
  return createHash("sha256").update(value).digest("hex");
}

function cloneJson<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

async function writeFixtureFile(
  root: string,
  relativePath: string,
  contents: string | Buffer,
): Promise<void> {
  const destination = path.join(root, ...relativePath.split("/"));
  await fs.mkdir(path.dirname(destination), { recursive: true });
  await fs.writeFile(destination, contents);
}

async function copyFixtureFile(root: string, relativePath: string): Promise<void> {
  const source = path.join(SOURCE_REPO_ROOT, ...relativePath.split("/"));
  const destination = path.join(root, ...relativePath.split("/"));
  await fs.mkdir(path.dirname(destination), { recursive: true });
  await fs.copyFile(source, destination);
}

async function makeRealRemoteFixture(): Promise<RemoteFixture> {
  const root = await fs.mkdtemp(
    path.join(os.tmpdir(), "mathematical-research-mcp-real-wrapper-"),
  );
  for (const relativePath of REAL_REMOTE_SOURCE_PATHS) {
    await copyFixtureFile(root, relativePath);
  }
  await writeFixtureFile(
    root,
    "systems/mathematical_research/packages/research_core/research_core/__init__.py",
    "\n",
  );

  const profileRelativePath =
    "systems/mathematical_research/contracts/rh_remote_research_verification_profile.v1.json";
  const profileBytes = await fs.readFile(
    path.join(root, ...profileRelativePath.split("/")),
  );
  const profile = JSON.parse(profileBytes.toString("utf8")) as {
    execution: {
      jobs: Record<
        string,
        {
          steps: Array<{
            step_id: string;
            argv: string[];
            timeout_seconds: number;
          }>;
        }
      >;
    };
    source_binding: { required_hash_bindings: string[] };
    proof_boundary: Record<string, unknown>;
  };
  const selector = "rh_sys_ci";
  const selectedJob = profile.execution.jobs[selector];
  const expectedStep = selectedJob?.steps[0];
  assert.ok(selectedJob !== undefined && expectedStep !== undefined);
  const profileSha256 = sha256(profileBytes);
  const jobId = `rcj-${sha256(
    canonicalJsonBytes({
      host_profile_id: "wc.remote_compute_profile.rh_linux",
      research_profile_sha256: profileSha256,
      job_selector: selector,
      source_commit: FIXTURE_SOURCE_COMMIT,
      run_number: 1,
    }),
  ).slice(0, 20)}`;
  const attemptId = `rca-${sha256(
    canonicalJsonBytes({ job_id: jobId, attempt: 1 }),
  ).slice(0, 20)}`;
  const selectedEntrySha256 = sha256(canonicalJsonBytes(selectedJob));
  const sentinel = "SENSITIVE_REMOTE_EVIDENCE_MARKER";
  const artifact = (kind: string): Record<string, unknown> => ({
    path: `artifacts/remote/${sentinel}-${kind}.json`,
    sha256: FIXTURE_DIGEST,
    size_bytes: 10,
  });
  const reference = (name: string): Record<string, unknown> => ({
    path: `artifacts/remote/${sentinel}-${name}.json`,
    sha256: FIXTURE_DIGEST,
    bytes: 10,
  });
  const authorityHashes = Object.fromEntries(
    profile.source_binding.required_hash_bindings.map((key) => [
      key,
      key === "research_verification_profile" ? profileSha256 : FIXTURE_DIGEST,
    ]),
  );
  const proofBoundary = cloneJson(profile.proof_boundary);
  const receipt: Record<string, unknown> = {
    schema_version: "wc.remote_compute_receipt.v2",
    job_id: jobId,
    attempt_id: attemptId,
    run_number: 1,
    attempt: 1,
    profile_id: "wc.remote_compute_profile.rh_linux",
    profile_sha256: FIXTURE_DIGEST,
    bootstrap_receipt_path:
      `artifacts/workstation_control/remote_compute/bootstrap/receipts/${"c".repeat(20)}/bootstrap-receipt.json`,
    bootstrap_receipt_sha256: FIXTURE_DIGEST,
    bootstrap_host_key_fingerprint: `SHA256:${"A".repeat(43)}`,
    environment_authority_sha256: FIXTURE_DIGEST,
    research_profile_ref: profileRelativePath,
    research_profile_sha256: profileSha256,
    selected_entry_sha256: selectedEntrySha256,
    job_selector: selector,
    source_commit: FIXTURE_SOURCE_COMMIT,
    source_delivery: "exact_pushed_commit_archive",
    controller_worktree_included: false,
    source_tree_manifest_sha256: FIXTURE_DIGEST,
    authority_hashes: authorityHashes,
    status: "passed",
    transport_terminal_status: "qualified",
    started_at: "2026-08-02T00:00:00Z",
    finished_at: "2026-08-02T00:00:01Z",
    duration_seconds: 1,
    exit_code: 0,
    timed_out: false,
    cancelled: false,
    artifact_manifest_sha256: FIXTURE_DIGEST,
    environment: {
      os_name: "Ubuntu",
      os_version: "24.04",
      kernel: "6.8",
      architecture: "x86_64",
      python_executable: FIXTURE_PYTHON,
      python_version: "3.12.3",
      isolated_virtual_environment: true,
      package_versions: { sympy: "1.14.0" },
      installed_packages_sha256: FIXTURE_DIGEST,
    },
    isolation: {
      cgroup_v2: true,
      memory_max_bytes: 25_769_803_776,
      memory_swap_max_bytes: 0,
      af_inet_denied: true,
      source_tree_os_read_only: true,
      environment_os_read_only: true,
      control_roots_os_read_only: true,
      writable_paths: ["runtime", "source/artifacts"],
    },
    steps: [
      {
        step_id: expectedStep.step_id,
        argv: [FIXTURE_PYTHON, ...expectedStep.argv.slice(1)],
        timeout_seconds: expectedStep.timeout_seconds,
        outcome: "passed",
        exit_code: 0,
        timed_out: false,
        started_at: "2026-08-02T00:00:00Z",
        ended_at: "2026-08-02T00:00:01Z",
        semantic_output_sha256: FIXTURE_DIGEST,
        telemetry: {
          wall_seconds: 1,
          user_cpu_seconds: 0.5,
          system_cpu_seconds: 0.1,
          peak_rss_bytes: 1024,
          swap_in_bytes: 0,
          swap_out_bytes: 0,
          io_read_bytes: 0,
          io_write_bytes: 0,
          oom_killed: false,
        },
        artifacts: Object.fromEntries(
          ["stdout", "stderr", "combined", "summary", "telemetry"].map(
            (key) => [key, artifact(key)],
          ),
        ),
      },
    ],
    state_integrity: {
      proof_state_writes: false,
      changed_tracked_paths: [],
      source_tree_clean_after: true,
      source_tree_os_read_only: true,
      environment_os_read_only: true,
      environment_authority_unchanged: true,
      environment_receipt_sha256: FIXTURE_DIGEST,
      protected_path_hashes: [
        {
          path: "systems/mathematical_research/projects/riemann_hypothesis/research_state.json",
          before_sha256: FIXTURE_DIGEST,
          after_sha256: FIXTURE_DIGEST,
        },
        {
          path: "docs/systems/mathematical_research/Operations/RH_Active_Research_Campaign.md",
          before_sha256: FIXTURE_DIGEST,
          after_sha256: FIXTURE_DIGEST,
        },
      ],
    },
    failure: null,
    proof_boundary: proofBoundary,
  };
  const collection: Record<string, unknown> = {
    schema_version: "wc.remote_compute_collection_attestation.v2",
    attestation_role: "workstation_control_validated_research_collection",
    job_id: jobId,
    attempt_id: attemptId,
    run_number: 1,
    attempt: 1,
    status: "passed",
    transport_terminal_status: "qualified",
    profile_id: "wc.remote_compute_profile.rh_linux",
    profile_sha256: FIXTURE_DIGEST,
    research_profile_sha256: profileSha256,
    selected_entry_sha256: selectedEntrySha256,
    job_selector: selector,
    source_commit: FIXTURE_SOURCE_COMMIT,
    prepared_evidence: Object.fromEntries(
      ["descriptor", "request", "source_archive", "source_manifest"].map(
        (key) => [key, reference(key)],
      ),
    ),
    bootstrap_receipt: reference("bootstrap-receipt"),
    result_evidence: {
      ...Object.fromEntries(
        ["archive", "checksum", "artifact_manifest", "operational_receipt"].map(
          (key) => [key, reference(key)],
        ),
      ),
      payload_file_count: 5,
      payload_unpacked_bytes: 100,
    },
    validation: {
      prepared_source_rebuilt_from_git_object: true,
      result_archive_checksum_verified: true,
      result_archive_safely_extracted: true,
      result_binding_verified: true,
      every_payload_file_hash_verified: true,
    },
    proof_boundary: cloneJson(proofBoundary),
  };
  const evidenceRoot =
    `artifacts/workstation_control/remote_compute/collected/${attemptId}`;
  await writeFixtureFile(
    root,
    `${evidenceRoot}/receipt.json`,
    `${JSON.stringify(receipt, null, 2)}\n`,
  );
  await writeFixtureFile(
    root,
    `${evidenceRoot}/collection-attestation.json`,
    `${JSON.stringify(collection, null, 2)}\n`,
  );
  return { root, attemptId, sentinel };
}

async function fixtureTreeDigests(root: string): Promise<Record<string, string>> {
  const result: Record<string, string> = {};
  const walk = async (directory: string): Promise<void> => {
    const entries = await fs.readdir(directory, { withFileTypes: true });
    for (const entry of entries.sort((left, right) => left.name.localeCompare(right.name))) {
      const absolute = path.join(directory, entry.name);
      if (entry.isDirectory()) {
        await walk(absolute);
      } else {
        assert.equal(entry.isFile(), true);
        result[path.relative(root, absolute).replaceAll("\\", "/")] = sha256(
          await fs.readFile(absolute),
        );
      }
    }
  };
  await walk(root);
  return result;
}

test("startup failure record is fixed, bounded, and carries safe minimum fields", () => {
  const record = startupFailureRecord(
    () => new Date("2026-08-10T20:00:00.000Z"),
  );
  assert.deepEqual(record, {
    ts: "2026-08-10T20:00:00.000Z",
    level: "error",
    system: "mathematical_research",
    component: "mathematical-research-mcp",
    env: "local",
    msg: "mcp_startup_failed",
    event: "mcp.startup",
    outcome: "startup_error",
    error_class: "mcp_startup_failed",
  });
  assert.ok(JSON.stringify(record).length < 320);
});

async function withClient(
  validationClient: MathematicalResearchValidationClient,
  audit: (record: AuditRecord) => void,
  run: (client: Client, clientTransport: Transport) => Promise<void>,
): Promise<void> {
  const server = createMathematicalResearchMcpServer(validationClient, audit);
  const client = new Client(
    { name: "mathematical-research-mcp-test", version: "1.0.0" },
    { capabilities: {} },
  );
  const [clientTransport, rawServerTransport] = InMemoryTransport.createLinkedPair();
  await server.connect(
    new ExactProtocolVersionTransport(
      rawServerTransport,
      MCP_PROTOCOL_REVISION,
      audit,
    ),
  );
  try {
    await client.connect(clientTransport);
    await run(client, clientTransport);
  } finally {
    await client.close();
    await server.close();
  }
}

function inertClient(): MathematicalResearchValidationClient {
  return {
    async validateAuthority() {
      throw new Error("must not run");
    },
    async validateRemoteAttempt() {
      throw new Error("must not run");
    },
  };
}

test("exact current revision discovers only the two curated proof-neutral descriptors", async () => {
  await withClient(inertClient(), () => undefined, async (client) => {
    const listed = await client.listTools();
    const tools = [...listed.tools].sort((left, right) =>
      left.name.localeCompare(right.name),
    );
    assert.deepEqual(
      tools.map((tool) => tool.name),
      [
        "mathematical_research.validate_authority",
        "mathematical_research.validate_remote_attempt",
      ],
    );
    for (const tool of tools) {
      assert.deepEqual(tool.annotations, {
        readOnlyHint: true,
        destructiveHint: false,
        idempotentHint: true,
        openWorldHint: false,
      });
      assert.deepEqual(tool._meta?.securitySchemes, [{ type: "noauth" }]);
      assert.equal(tool._meta?.["mr/interfaceId"], "if.mathematical_research.local_operator_mcp");
      assert.equal(tool._meta?.["mr/contractLineId"], "math.mcp.local_operator");
      assert.equal(tool._meta?.["mr/principalClass"], "local_os_user");
      assert.equal(tool._meta?.["mr/mathematicalEffect"], "none");
      assert.equal(tool.inputSchema.additionalProperties, false);
      assert.equal(tool.outputSchema?.additionalProperties, false);
    }
    assert.deepEqual(client.getServerVersion(), {
      name: "mathematical-research-local-validation",
      version: "0.1.0",
    });
    assert.equal(MCP_PROTOCOL_REVISION, "2025-11-25");
  });
});

test(
  "built stdio process negotiates, lists, and runs fixed authority validation without client-info leakage",
  { timeout: 30_000 },
  async () => {
    const sensitiveClientName = "SENSITIVE_CLIENT_INFO_NAME";
    const sensitiveClientVersion = "SENSITIVE_CLIENT_INFO_VERSION";
    const stderrChunks: Buffer[] = [];
    let stderrBytes = 0;
    const protocolErrors: string[] = [];
    const transport = new StdioClientTransport({
      command: process.execPath,
      args: [
        path.join(
          SOURCE_REPO_ROOT,
          "systems",
          "mathematical_research",
          "services",
          "mathematical-research-mcp",
          "dist",
          "main.js",
        ),
      ],
      cwd: SOURCE_REPO_ROOT,
      stderr: "pipe",
    });
    transport.stderr?.on("data", (chunk: Buffer | string) => {
      const bytes = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
      stderrBytes += bytes.byteLength;
      if (stderrBytes <= 8 * 1024) stderrChunks.push(bytes);
    });
    const client = new Client(
      { name: sensitiveClientName, version: sensitiveClientVersion },
      { capabilities: {} },
    );
    client.onerror = (error) => protocolErrors.push(error.message);
    let connected = false;
    let listed: Awaited<ReturnType<Client["listTools"]>> | undefined;
    let authority: Awaited<ReturnType<Client["callTool"]>> | undefined;
    try {
      await client.connect(transport);
      connected = true;
      assert.ok(transport.pid !== null && transport.pid > 0);
      listed = await client.listTools();
      authority = await client.callTool({
        name: "mathematical_research.validate_authority",
        arguments: { scope: "all" },
      });
      await new Promise<void>((resolve) => setImmediate(resolve));
    } finally {
      if (connected) {
        await client.close();
      } else {
        await transport.close();
      }
    }

    assert.deepEqual(protocolErrors, []);
    assert.deepEqual(
      listed?.tools.map((tool) => tool.name).sort(),
      [
        "mathematical_research.validate_authority",
        "mathematical_research.validate_remote_attempt",
      ],
    );
    assert.equal(authority?.isError, undefined);
    const structured = authority?.structuredContent as Record<string, unknown>;
    assert.equal(structured.valid, true);
    assert.equal(structured.scope, "all");
    assert.equal(structured.finding_count, 0);
    assert.equal(structured.error_count, 0);
    assert.equal(structured.mathematical_effect, "none");
    assert.equal(structured.may_change_proof_state, false);
    const visibleResult = JSON.stringify({ listed, authority });
    assert.ok(Buffer.byteLength(visibleResult, "utf8") < 8 * 1024);
    assert.doesNotMatch(
      visibleResult,
      /SENSITIVE_CLIENT_INFO|research_state\.json|RH_Active_Research_Campaign|finding(s)?\b/i,
    );

    assert.ok(stderrBytes > 0 && stderrBytes < 2 * 1024);
    const stderrText = Buffer.concat(stderrChunks).toString("utf8");
    const stderrLines = stderrText.split(/\r?\n/).filter((line) => line.length > 0);
    assert.equal(stderrLines.length, 1);
    const audit = JSON.parse(stderrLines[0] ?? "") as Record<string, unknown>;
    assert.deepEqual(Object.keys(audit).sort(), [
      "acting_client_class",
      "authentication",
      "component",
      "confirmation",
      "effective_principal_class",
      "env",
      "event",
      "level",
      "msg",
      "outcome",
      "request_correlation",
      "system",
      "tool",
      "ts",
    ]);
    assert.equal(audit.tool, "mathematical_research.validate_authority");
    assert.equal(audit.outcome, "success");
    assert.match(String(audit.request_correlation), /^[a-f0-9]{64}$/);
    assert.doesNotMatch(
      stderrText,
      /SENSITIVE_CLIENT_INFO|research_state\.json|RH_Active_Research_Campaign|[A-Za-z]:\\|\/home\//i,
    );
    assert.equal(transport.pid, null);
  },
);

test("both successful tool projections return strict structured content", async () => {
  const audits: AuditRecord[] = [];
  const validationClient: MathematicalResearchValidationClient = {
    async validateAuthority(input) {
      assert.equal(input.scope, "all");
      return AUTHORITY_RESULT;
    },
    async validateRemoteAttempt(input) {
      assert.equal(input.attempt_id, REMOTE_RESULT.attempt_id);
      return REMOTE_RESULT;
    },
  };
  await withClient(validationClient, (record) => audits.push(record), async (client) => {
    const authority = await client.callTool({
      name: "mathematical_research.validate_authority",
      arguments: {},
    });
    assert.equal(authority.isError, undefined);
    assert.deepEqual(authority.structuredContent, AUTHORITY_RESULT);
    const remote = await client.callTool({
      name: "mathematical_research.validate_remote_attempt",
      arguments: { attempt_id: REMOTE_RESULT.attempt_id },
    });
    assert.equal(remote.isError, undefined);
    assert.deepEqual(remote.structuredContent, REMOTE_RESULT);
  });
  assert.equal(audits.length, 2);
  for (const record of audits) {
    assert.match(record.ts, /^\d{4}-\d{2}-\d{2}T/);
    assert.equal(record.level, "info");
    assert.equal(record.system, "mathematical_research");
    assert.equal(record.component, "mathematical-research-mcp");
    assert.equal(record.env, "local");
    assert.equal(record.msg, "mcp_tool_invocation");
    assert.equal(record.outcome, "success");
    assert.match(record.request_correlation, /^[a-f0-9]{64}$/);
  }
  assert.doesNotMatch(JSON.stringify(audits), /rca-0123456789abcdef0123/);
});

test(
  "real remote wrapper and core return one minimized read-only MCP projection",
  { timeout: 30_000 },
  async () => {
    const fixture = await makeRealRemoteFixture();
    try {
      const runtimeSources = await Promise.all(
        REAL_REMOTE_SOURCE_PATHS.filter((item) => item.endsWith(".py")).map(
          (relativePath) =>
            fs.readFile(path.join(fixture.root, ...relativePath.split("/")), "utf8"),
        ),
      );
      assert.doesNotMatch(
        runtimeSources.join("\n"),
        /^\s*(?:from|import)\s+(?:socket|urllib|http|ftplib|smtplib|requests|aiohttp)\b/m,
      );
      const before = await fixtureTreeDigests(fixture.root);
      const audits: AuditRecord[] = [];
      let result: Awaited<ReturnType<Client["callTool"]>> | undefined;
      await withClient(
        new ChildProcessMathematicalResearchValidationClient({
          repoRoot: fixture.root,
        }),
        (record) => audits.push(record),
        async (client) => {
          result = await client.callTool({
            name: "mathematical_research.validate_remote_attempt",
            arguments: { attempt_id: fixture.attemptId },
          });
        },
      );
      assert.equal(result?.isError, undefined);
      assert.deepEqual(result?.structuredContent, {
        attempt_id: fixture.attemptId,
        valid: true,
        verification_outcome: "passed",
        evidence_class: "software_and_finite_calculations_only",
        mathematical_effect: "none",
        may_promote_claim: false,
        may_change_proof_state: false,
      });
      const visibleResult = JSON.stringify(result);
      assert.ok(Buffer.byteLength(visibleResult, "utf8") < 2 * 1024);
      assert.doesNotMatch(
        visibleResult,
        new RegExp(`${fixture.sentinel}|artifacts/remote|findings|errors|summary`, "i"),
      );
      assert.equal(audits.length, 1);
      assert.equal(audits[0]?.tool, "mathematical_research.validate_remote_attempt");
      assert.equal(audits[0]?.outcome, "success");
      assert.doesNotMatch(
        JSON.stringify(audits),
        new RegExp(`${fixture.sentinel}|${fixture.attemptId}|artifacts/remote`, "i"),
      );
      assert.deepEqual(await fixtureTreeDigests(fixture.root), before);
    } finally {
      await fs.rm(fixture.root, { recursive: true, force: true, maxRetries: 3 });
    }
  },
);

test("tool failures disclose and audit only a fixed safe class", async () => {
  const audits: AuditRecord[] = [];
  const validationClient: MathematicalResearchValidationClient = {
    async validateAuthority() {
      throw new Error("must not run");
    },
    async validateRemoteAttempt() {
      throw new MathematicalResearchValidationError("invalid_evidence");
    },
  };
  await withClient(validationClient, (record) => audits.push(record), async (client) => {
    const result = await client.callTool({
      name: "mathematical_research.validate_remote_attempt",
      arguments: { attempt_id: "rca-deadbeefdeadbeefdead" },
    });
    assert.equal(result.isError, true);
    assert.match(JSON.stringify(result), /invalid_evidence/);
    assert.doesNotMatch(JSON.stringify(result), /deadbeef|raw|path|argument/i);
  });
  assert.equal(audits.length, 1);
  assert.equal(audits[0]?.level, "warn");
  assert.equal(audits[0]?.tool, "mathematical_research.validate_remote_attempt");
  assert.equal(audits[0]?.outcome, "error");
  assert.equal(audits[0]?.error_class, "invalid_evidence");
  assert.doesNotMatch(JSON.stringify(audits), /deadbeef/);
});

test("known-tool extra and null inputs are rejected before the SDK handler", async () => {
  const audits: AuditRecord[] = [];
  let invoked = false;
  const validationClient: MathematicalResearchValidationClient = {
    async validateAuthority() {
      invoked = true;
      return AUTHORITY_RESULT;
    },
    async validateRemoteAttempt() {
      invoked = true;
      return REMOTE_RESULT;
    },
  };
  await withClient(validationClient, (record) => audits.push(record), async (client) => {
    const extra = await client.callTool({
      name: "mathematical_research.validate_authority",
      arguments: { scope: "all", SECRET_PROPERTY: "SECRET_VALUE" },
    });
    assert.equal(extra.isError, true);
    assert.match(JSON.stringify(extra), /invalid_tool_arguments/);
    assert.doesNotMatch(JSON.stringify(extra), /SECRET|unrecognized_keys|validation error/i);
    const nullInput = await client.callTool({
      name: "mathematical_research.validate_authority",
      arguments: null as unknown as Record<string, unknown>,
    });
    assert.equal(nullInput.isError, true);
    assert.match(JSON.stringify(nullInput), /invalid_tool_arguments/);
  });
  assert.equal(invoked, false);
  assert.deepEqual(
    audits.map((record) => [record.tool, record.error_class]),
    [
      ["mathematical_research.validate_authority", "invalid_tool_arguments"],
      ["mathematical_research.validate_authority", "invalid_tool_arguments"],
    ],
  );
  assert.doesNotMatch(JSON.stringify(audits), /SECRET/);
});

test("unknown tool names are replaced with an unrecognized fixed audit class", async () => {
  const audits: AuditRecord[] = [];
  await withClient(inertClient(), (record) => audits.push(record), async (client) => {
    const result = await client.callTool({
      name: "SECRET_RAW_TOOL_NAME",
      arguments: { SECRET_ARGUMENT: "SECRET_VALUE" },
    });
    assert.equal(result.isError, true);
    assert.match(JSON.stringify(result), /unknown_tool/);
    assert.doesNotMatch(JSON.stringify(result), /SECRET|not found/i);
  });
  assert.equal(audits.length, 1);
  assert.equal(audits[0]?.tool, "unrecognized");
  assert.equal(audits[0]?.error_class, "unknown_tool");
  assert.doesNotMatch(JSON.stringify(audits), /SECRET/);
});

test("long caller JSON-RPC ids become fixed HMAC correlations", async () => {
  const audits: AuditRecord[] = [];
  const rawRequestId = `SECRET_REQUEST_ID_${"x".repeat(20_000)}`;
  const validationClient: MathematicalResearchValidationClient = {
    async validateAuthority() {
      return AUTHORITY_RESULT;
    },
    async validateRemoteAttempt() {
      throw new Error("must not run");
    },
  };
  await withClient(
    validationClient,
    (record) => audits.push(record),
    async (_client, clientTransport) => {
      await clientTransport.send({
        jsonrpc: "2.0",
        id: rawRequestId,
        method: "tools/call",
        params: {
          name: "mathematical_research.validate_authority",
          arguments: {},
        },
      });
      await new Promise<void>((resolve) => setImmediate(resolve));
    },
  );
  assert.equal(audits.length, 1);
  assert.match(audits[0]?.request_correlation ?? "", /^[a-f0-9]{64}$/);
  assert.doesNotMatch(JSON.stringify(audits), /SECRET_REQUEST_ID|x{100}/);
  assert.ok(JSON.stringify(audits[0]).length < 700);
});
