import { createHash } from "node:crypto";
import { promises as fs } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import type { MathematicalResearchValidationClient } from "./adapter.js";
import {
  MCP_CATALOG_PROFILE_ID,
  MCP_CONTRACT_AUTHORITY_ARTIFACT_ID,
  MCP_CONTRACT_LINE_ID,
  MCP_INTERFACE_ID,
  MCP_PARTITION_ID,
  MCP_PROTOCOL_ERA,
  MCP_PROTOCOL_REVISION,
  MCP_SNAPSHOT_ARTIFACT_ID,
} from "./mcp-contract.js";
import { createMathematicalResearchMcpServer } from "./server.js";
import { ExactProtocolVersionTransport } from "./transport.js";

const SNAPSHOT_FILENAME =
  "mathematical-research-mcp-v1.stdio-2025-11.local-os-user.default.json";
const SNAPSHOT_SCHEMA_VERSION =
  "mathematical-research-mcp-contract-snapshot.v1";
const NORMALIZATION_PROFILE =
  "mathematical-research-mcp-live-sdk-discovery-v1";
const GENERATOR_SOURCE =
  "systems/mathematical_research/services/mathematical-research-mcp/src/mcp-contract-snapshot.ts";
const REGISTRATION_SOURCE =
  "systems/mathematical_research/services/mathematical-research-mcp/src/server.ts";
const CONTRACT_SCHEMA_SOURCE =
  "systems/mathematical_research/services/mathematical-research-mcp/src/mcp-contract.ts";
const ADAPTER_SOURCE =
  "systems/mathematical_research/services/mathematical-research-mcp/src/adapter.ts";
const AUDIT_SOURCE =
  "systems/mathematical_research/services/mathematical-research-mcp/src/audit.ts";
const VERSION_GATE_SOURCE =
  "systems/mathematical_research/services/mathematical-research-mcp/src/transport.ts";

const sourcePath = fileURLToPath(import.meta.url);
const serviceRoot = path.resolve(path.dirname(sourcePath), "..");
const repoRoot = path.resolve(serviceRoot, "..", "..", "..", "..");
const contractDirectory = path.resolve(serviceRoot, "..", "..", "contracts", "mcp");

const DIGEST_SOURCE_PATHS = [
  "repo_platform/tooling/tool_handshake.py",
  "scripts/tools/rh_remote_research_verification.py",
  "scripts/tools/validate_mathematical_research.py",
  "systems/mathematical_research/contracts/rh_remote_execution_qualification_profile.v1.json",
  "systems/mathematical_research/contracts/rh_remote_research_verification_profile.v1.json",
  "systems/mathematical_research/contracts/schemas/research_state.schema.json",
  "systems/mathematical_research/packages/research_core/research_core/campaign_contract.py",
  "systems/mathematical_research/packages/research_core/research_core/campaign_discovery_validator.py",
  "systems/mathematical_research/packages/research_core/research_core/campaign_validator.py",
  "systems/mathematical_research/packages/research_core/research_core/json_support.py",
  "systems/mathematical_research/packages/research_core/research_core/remote_research_verification_contract.py",
  "systems/mathematical_research/packages/research_core/research_core/validator.py",
  "systems/mathematical_research/services/mathematical-research-mcp/package.json",
  ADAPTER_SOURCE,
  AUDIT_SOURCE,
  CONTRACT_SCHEMA_SOURCE,
  GENERATOR_SOURCE,
  "systems/mathematical_research/services/mathematical-research-mcp/src/main.ts",
  REGISTRATION_SOURCE,
  VERSION_GATE_SOURCE,
  "systems/workstation_control/contracts/remote-compute-artifact-manifest.v2.schema.json",
  "systems/workstation_control/contracts/remote-compute-collection-attestation.v2.schema.json",
  "systems/workstation_control/contracts/remote-compute-job.v2.schema.json",
  "systems/workstation_control/contracts/remote-compute-receipt.v2.schema.json",
  "docs/systems/mathematical_research/Operations/Research_Protocol.md",
] as const;

const inertClient: MathematicalResearchValidationClient = {
  async validateAuthority() {
    throw new Error("Snapshot discovery must not invoke tools.");
  },
  async validateRemoteAttempt() {
    throw new Error("Snapshot discovery must not invoke tools.");
  },
};

function canonicalize(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonicalize);
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value as Record<string, unknown>)
        .sort(([left], [right]) => (left < right ? -1 : left > right ? 1 : 0))
        .map(([key, item]) => [key, canonicalize(item)]),
    );
  }
  return value;
}

function canonicalBytes(value: unknown): string {
  return `${JSON.stringify(canonicalize(value), null, 2)}\n`;
}

async function installedPackageVersion(
  moduleId: string,
  packageName: string,
): Promise<string> {
  const require = createRequire(import.meta.url);
  let current = path.dirname(require.resolve(moduleId));
  while (true) {
    const candidate = path.join(current, "package.json");
    try {
      const parsed = JSON.parse(await fs.readFile(candidate, "utf8")) as {
        name?: unknown;
        version?: unknown;
      };
      if (parsed.name === packageName && typeof parsed.version === "string") {
        return parsed.version;
      }
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    }
    const parent = path.dirname(current);
    if (parent === current) {
      throw new Error(`Unable to resolve installed ${packageName} version.`);
    }
    current = parent;
  }
}

async function discoverTools(): Promise<unknown[]> {
  const server = createMathematicalResearchMcpServer(inertClient, () => undefined);
  const client = new Client(
    { name: "mathematical-research-mcp-contract-snapshot", version: "1.0.0" },
    { capabilities: {} },
  );
  const [clientTransport, rawServerTransport] = InMemoryTransport.createLinkedPair();
  const serverTransport = new ExactProtocolVersionTransport(
    rawServerTransport,
    undefined,
    () => undefined,
  );
  await server.connect(serverTransport);
  try {
    await client.connect(clientTransport);
    const response = await client.listTools();
    return [...response.tools].sort((left, right) =>
      left.name < right.name ? -1 : left.name > right.name ? 1 : 0,
    );
  } finally {
    await client.close();
    await server.close();
  }
}

async function sourceDigest(tools: unknown[]): Promise<string> {
  const digest = createHash("sha256");
  for (const relativePath of DIGEST_SOURCE_PATHS) {
    const normalized = (
      await fs.readFile(path.join(repoRoot, relativePath), "utf8")
    ).replace(/\r\n/g, "\n");
    digest.update(relativePath);
    digest.update("\0");
    digest.update(normalized);
    digest.update("\0");
  }
  digest.update("normalized-live-catalog\0");
  digest.update(canonicalBytes({ tools }));
  return digest.digest("hex");
}

export function mcpSnapshotPath(): string {
  return path.join(contractDirectory, SNAPSHOT_FILENAME);
}

export async function buildMcpContractSnapshot(): Promise<Record<string, unknown>> {
  const tools = await discoverTools();
  const [sdkVersion, zodVersion, digest] = await Promise.all([
    installedPackageVersion(
      "@modelcontextprotocol/sdk/server/mcp.js",
      "@modelcontextprotocol/sdk",
    ),
    installedPackageVersion("zod", "zod"),
    sourceDigest(tools),
  ]);
  return {
    schema_version: SNAPSHOT_SCHEMA_VERSION,
    artifact_id: MCP_SNAPSHOT_ARTIFACT_ID,
    artifact_role: "derived_evidence",
    contract_authority_artifact_id: MCP_CONTRACT_AUTHORITY_ARTIFACT_ID,
    interface_id: MCP_INTERFACE_ID,
    contract_line_id: MCP_CONTRACT_LINE_ID,
    protocol: {
      era: MCP_PROTOCOL_ERA,
      supported_revisions: [MCP_PROTOCOL_REVISION],
    },
    configuration: {
      partition_id: MCP_PARTITION_ID,
      catalog_profile_id: MCP_CATALOG_PROFILE_ID,
      transport: "stdio",
      principal_class: "local_os_user",
      client_class: "unauthenticated_local_mcp_host",
      auth_mode: "none",
      delegation: "fixed_read_only_python_validators",
      subprocess_concurrency: "one_in_flight_fail_fast",
      subprocess_timeout_ms: REQUEST_TIMEOUT_FOR_SNAPSHOT,
      subprocess_stdout_limit_bytes: STDOUT_LIMIT_FOR_SNAPSHOT,
      input_policy: "fixed_contained_regular_nonsymlink_pre_post_digest",
      mathematical_effect: "none",
      mcp_http_listener: false,
    },
    derivation: {
      generator: GENERATOR_SOURCE,
      registration_source: REGISTRATION_SOURCE,
      contract_schema_source: CONTRACT_SCHEMA_SOURCE,
      adapter_source: ADAPTER_SOURCE,
      audit_source: AUDIT_SOURCE,
      version_gate_source: VERSION_GATE_SOURCE,
      normalization_profile: NORMALIZATION_PROFILE,
      sdk: `@modelcontextprotocol/sdk@${sdkVersion}`,
      schema_library: `zod@${zodVersion}`,
      source_sha256: digest,
      source_inputs: [...DIGEST_SOURCE_PATHS, "normalized-live-catalog"],
      digest_inputs:
        "normalized declared source inputs plus normalized live SDK catalog; no live research state or collected attempt evidence",
      network_access: false,
      live_state_included: false,
      live_evidence_included: false,
      live_secrets_required: false,
    },
    catalog: {
      tool_count: tools.length,
      tools,
    },
  };
}

const REQUEST_TIMEOUT_FOR_SNAPSHOT = 10_000;
const STDOUT_LIMIT_FOR_SNAPSHOT = 1024 * 1024;

export async function renderMcpContractSnapshot(): Promise<string> {
  return canonicalBytes(await buildMcpContractSnapshot());
}

export async function generateMcpContractSnapshot(): Promise<void> {
  await fs.mkdir(contractDirectory, { recursive: true });
  await fs.writeFile(mcpSnapshotPath(), await renderMcpContractSnapshot(), "utf8");
}

export async function checkMcpContractSnapshot(): Promise<void> {
  const expected = await renderMcpContractSnapshot();
  let actual: string;
  try {
    actual = await fs.readFile(mcpSnapshotPath(), "utf8");
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") {
      throw new Error(
        "Mathematical Research MCP contract snapshot is missing; run contract generation.",
      );
    }
    throw error;
  }
  if (actual !== expected) {
    throw new Error(
      "Mathematical Research MCP contract snapshot is stale; run contract generation.",
    );
  }
}

async function main(): Promise<void> {
  const command = process.argv[2];
  if (command === "generate") {
    await generateMcpContractSnapshot();
    process.stdout.write("Generated Mathematical Research MCP contract snapshot.\n");
    return;
  }
  if (command === "check") {
    await checkMcpContractSnapshot();
    process.stdout.write("Checked Mathematical Research MCP contract snapshot.\n");
    return;
  }
  throw new Error("Usage: mcp-contract-snapshot <generate|check>");
}

if (process.argv[1] && path.resolve(process.argv[1]) === sourcePath) {
  main().catch((error) => {
    process.stderr.write(
      `${error instanceof Error ? error.message : "MCP contract snapshot command failed."}\n`,
    );
    process.exitCode = 1;
  });
}
