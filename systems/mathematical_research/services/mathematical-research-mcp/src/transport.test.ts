import assert from "node:assert/strict";
import test from "node:test";
import type { Transport, TransportSendOptions } from "@modelcontextprotocol/sdk/shared/transport.js";
import type { JSONRPCMessage, MessageExtraInfo } from "@modelcontextprotocol/sdk/types.js";
import { MCP_PROTOCOL_REVISION } from "./mcp-contract.js";
import { ExactProtocolVersionTransport } from "./transport.js";

class RecordingTransport implements Transport {
  onclose?: () => void;
  onerror?: (error: Error) => void;
  onmessage?: <T extends JSONRPCMessage>(
    message: T,
    extra?: MessageExtraInfo,
  ) => void;
  readonly sent: JSONRPCMessage[] = [];
  started = false;
  closed = false;
  negotiated?: string;

  async start(): Promise<void> {
    this.started = true;
  }

  async send(
    message: JSONRPCMessage,
    _options?: TransportSendOptions,
  ): Promise<void> {
    this.sent.push(message);
  }

  async close(): Promise<void> {
    this.closed = true;
    this.onclose?.();
  }

  setProtocolVersion(version: string): void {
    this.negotiated = version;
  }
}

function initialize(protocolVersion?: string): JSONRPCMessage {
  return {
    jsonrpc: "2.0",
    id: 17,
    method: "initialize",
    params: {
      ...(protocolVersion === undefined ? {} : { protocolVersion }),
      capabilities: {},
      clientInfo: { name: "test-client", version: "1.0.0" },
    },
  } as JSONRPCMessage;
}

for (const revision of ["2025-03-26", "2025-06-18", undefined] as const) {
  test(`version gate rejects non-exact initialize revision ${String(revision)}`, async () => {
    const inner = new RecordingTransport();
    const gate = new ExactProtocolVersionTransport(inner);
    let forwarded = 0;
    gate.onmessage = () => {
      forwarded += 1;
    };
    await gate.start();
    inner.onmessage?.(initialize(revision));
    await new Promise<void>((resolve) => setImmediate(resolve));
    assert.equal(forwarded, 0);
    assert.deepEqual(inner.sent, [
      {
        jsonrpc: "2.0",
        id: 17,
        error: { code: -32602, message: "Unsupported MCP protocol revision." },
      },
    ]);
  });
}

test("version gate forwards only the exact supported initialize revision", async () => {
  const inner = new RecordingTransport();
  const gate = new ExactProtocolVersionTransport(inner);
  const forwarded: JSONRPCMessage[] = [];
  gate.onmessage = (message) => forwarded.push(message);
  await gate.start();
  const current = initialize(MCP_PROTOCOL_REVISION);
  inner.onmessage?.(current);
  assert.deepEqual(forwarded, [current]);
  gate.setProtocolVersion(MCP_PROTOCOL_REVISION);
  assert.equal(inner.negotiated, MCP_PROTOCOL_REVISION);
  await gate.close();
  assert.equal(inner.closed, true);
});
