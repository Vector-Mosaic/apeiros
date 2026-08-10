import assert from "node:assert/strict";
import test from "node:test";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import type { Transport } from "@modelcontextprotocol/sdk/shared/transport.js";
import {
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
