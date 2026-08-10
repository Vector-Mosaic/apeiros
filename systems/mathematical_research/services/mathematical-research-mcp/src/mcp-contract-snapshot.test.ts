import assert from "node:assert/strict";
import { promises as fs } from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import {
  buildMcpContractSnapshot,
  checkMcpContractSnapshot,
  mcpSnapshotPath,
  renderMcpContractSnapshot,
} from "./mcp-contract-snapshot.js";

const sourceDirectory = path.dirname(fileURLToPath(import.meta.url));

test("offline live SDK discovery is deterministic and matches the committed snapshot", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => {
    throw new Error("snapshot discovery attempted network access");
  };
  try {
    const first = await renderMcpContractSnapshot();
    const second = await renderMcpContractSnapshot();
    assert.equal(first, second);
    assert.equal(await fs.readFile(mcpSnapshotPath(), "utf8"), first);
    await checkMcpContractSnapshot();
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("snapshot carries exact identities, provenance, revision, bounds, and sorted tools", async () => {
  const snapshot = await buildMcpContractSnapshot();
  assert.equal(
    snapshot.schema_version,
    "mathematical-research-mcp-contract-snapshot.v1",
  );
  assert.equal(
    snapshot.artifact_id,
    "artifact.mathematical_research.mcp_snapshot.local_stdio_os_user",
  );
  assert.equal(snapshot.artifact_role, "derived_evidence");
  assert.equal(
    snapshot.contract_authority_artifact_id,
    "artifact.mathematical_research.mcp_contract_authority",
  );
  assert.equal(snapshot.interface_id, "if.mathematical_research.local_operator_mcp");
  assert.equal(snapshot.contract_line_id, "math.mcp.local_operator");
  assert.deepEqual(snapshot.protocol, {
    era: "stdio-2025-11",
    supported_revisions: ["2025-11-25"],
  });

  const configuration = snapshot.configuration as Record<string, unknown>;
  assert.equal(
    configuration.partition_id,
    "partition.mathematical_research.local_stdio_os_user",
  );
  assert.equal(
    configuration.catalog_profile_id,
    "catalog.mathematical_research.local_stdio_os_user.default",
  );
  assert.equal(configuration.transport, "stdio");
  assert.equal(configuration.auth_mode, "none");
  assert.equal(configuration.principal_class, "local_os_user");
  assert.equal(configuration.subprocess_concurrency, "one_in_flight_fail_fast");
  assert.equal(configuration.subprocess_timeout_ms, 10_000);
  assert.equal(configuration.subprocess_stdout_limit_bytes, 1024 * 1024);
  assert.equal(configuration.mathematical_effect, "none");
  assert.equal(configuration.mcp_http_listener, false);

  const derivation = snapshot.derivation as Record<string, unknown>;
  assert.equal(
    derivation.generator,
    "systems/mathematical_research/services/mathematical-research-mcp/src/mcp-contract-snapshot.ts",
  );
  assert.equal(
    derivation.registration_source,
    "systems/mathematical_research/services/mathematical-research-mcp/src/server.ts",
  );
  assert.equal(
    derivation.contract_schema_source,
    "systems/mathematical_research/services/mathematical-research-mcp/src/mcp-contract.ts",
  );
  assert.equal(derivation.sdk, "@modelcontextprotocol/sdk@1.29.0");
  assert.equal(derivation.schema_library, "zod@4.4.3");
  assert.equal(derivation.network_access, false);
  assert.equal(derivation.live_state_included, false);
  assert.equal(derivation.live_evidence_included, false);
  assert.equal(derivation.live_secrets_required, false);
  assert.match(String(derivation.source_sha256), /^[a-f0-9]{64}$/);
  const sourceInputs = derivation.source_inputs as string[];
  for (const required of [
    "scripts/tools/validate_mathematical_research.py",
    "scripts/tools/rh_remote_research_verification.py",
    "systems/mathematical_research/packages/research_core/research_core/validator.py",
    "systems/mathematical_research/packages/research_core/research_core/campaign_discovery_validator.py",
    "systems/mathematical_research/packages/research_core/research_core/campaign_validator.py",
    "systems/mathematical_research/packages/research_core/research_core/remote_research_verification_contract.py",
    "systems/mathematical_research/contracts/schemas/research_state.schema.json",
    "systems/mathematical_research/contracts/rh_remote_research_verification_profile.v1.json",
    "systems/mathematical_research/services/mathematical-research-mcp/src/adapter.ts",
    "systems/mathematical_research/services/mathematical-research-mcp/src/audit.ts",
    "systems/mathematical_research/services/mathematical-research-mcp/src/mcp-contract.ts",
    "systems/mathematical_research/services/mathematical-research-mcp/src/transport.ts",
    "systems/mathematical_research/services/mathematical-research-mcp/src/server.ts",
    "systems/mathematical_research/services/mathematical-research-mcp/src/main.ts",
    "normalized-live-catalog",
  ]) {
    assert.ok(sourceInputs.includes(required), `missing digest source ${required}`);
  }
  assert.equal(
    sourceInputs.some((item) => item.endsWith("research_state.json")),
    false,
  );
  assert.equal(
    sourceInputs.some((item) => item.endsWith("RH_Active_Research_Campaign.md")),
    false,
  );
  assert.equal(sourceInputs.some((item) => item.startsWith("artifacts/")), false);

  const catalog = snapshot.catalog as {
    tool_count: number;
    tools: Array<{
      name: string;
      inputSchema: { properties?: Record<string, unknown> };
    }>;
  };
  assert.equal(catalog.tool_count, 2);
  assert.deepEqual(
    catalog.tools.map((tool) => tool.name),
    [
      "mathematical_research.validate_authority",
      "mathematical_research.validate_remote_attempt",
    ],
  );
  assert.deepEqual(
    Object.keys(catalog.tools[0]?.inputSchema.properties ?? {}),
    ["scope"],
  );
  assert.deepEqual(
    Object.keys(catalog.tools[1]?.inputSchema.properties ?? {}),
    ["attempt_id"],
  );
});

test("snapshot and runtime expose no mutation, arbitrary selector, network, or listener lane", async () => {
  const runtimeFiles = [
    "adapter.ts",
    "audit.ts",
    "mcp-contract.ts",
    "transport.ts",
    "server.ts",
    "main.ts",
  ];
  const runtimeSource = (
    await Promise.all(
      runtimeFiles.map((filename) =>
        fs.readFile(path.join(sourceDirectory, "..", "src", filename), "utf8"),
      ),
    )
  ).join("\n");
  const adapterSource = await fs.readFile(
    path.join(sourceDirectory, "..", "src", "adapter.ts"),
    "utf8",
  );
  const mainSource = await fs.readFile(
    path.join(sourceDirectory, "..", "src", "main.ts"),
    "utf8",
  );
  const snapshotText = await fs.readFile(mcpSnapshotPath(), "utf8");

  assert.match(adapterSource, /const PYTHON_EXECUTABLE = "python"/);
  assert.match(adapterSource, /"-I"/);
  assert.match(adapterSource, /"-B"/);
  assert.match(adapterSource, /shell: false/);
  assert.match(adapterSource, /stdio: \["ignore", "pipe", "ignore"\]/);
  assert.match(adapterSource, /path\.win32\.join\(systemRoot, "System32", "taskkill\.exe"\)/);
  assert.match(
    adapterSource,
    /process\.platform === "win32" && windowsTaskkillPath\(\) === undefined/,
  );
  assert.doesNotMatch(adapterSource, /spawn\(\s*"taskkill\.exe"/);
  assert.doesNotMatch(runtimeSource, /node:http|node:https|\bfetch\s*\(/);
  assert.doesNotMatch(mainSource, /createServer|\.listen\s*\(/);
  assert.doesNotMatch(runtimeSource, /rh_remote_qualification\.py|build-aggregate|build-set/);
  assert.doesNotMatch(snapshotText, /[A-Za-z]:\\|\\\\[^"\s]+\\/);
  assert.doesNotMatch(snapshotText, /"(?:root|path|executable|environment|env|endpoint|url)"\s*:/i);
  assert.doesNotMatch(snapshotText, /"(?:write|mutate|promote|dispatch|retry|delete|build)_[^"]*"\s*:/i);
  assert.doesNotMatch(snapshotText, /"(?:timestamp|generated_at|created_at)"\s*:/i);
});
