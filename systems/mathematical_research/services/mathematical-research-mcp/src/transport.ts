import type { Transport, TransportSendOptions } from "@modelcontextprotocol/sdk/shared/transport.js";
import type { JSONRPCMessage, MessageExtraInfo } from "@modelcontextprotocol/sdk/types.js";
import { auditToolInvocation, stderrAudit, type AuditSink } from "./audit.js";
import { MCP_PROTOCOL_REVISION, MCP_TOOL_DEFINITIONS } from "./mcp-contract.js";

type JsonRpcRequestId = string | number;

interface RequestCandidate {
  id?: unknown;
  method?: unknown;
  params?: unknown;
}

interface ToolCallRejection {
  requestId: JsonRpcRequestId;
  tool: (typeof MCP_TOOL_DEFINITIONS)[number]["name"] | "unrecognized";
  errorClass: "invalid_tool_arguments" | "unknown_tool";
}

function requestCandidate(message: JSONRPCMessage): RequestCandidate {
  return message as unknown as RequestCandidate;
}

function isRequestId(value: unknown): value is JsonRpcRequestId {
  return (
    typeof value === "string" ||
    (typeof value === "number" && Number.isFinite(value))
  );
}

function initializeRevision(message: JSONRPCMessage): string | undefined | null {
  const candidate = requestCandidate(message) as RequestCandidate & {
    params?: { protocolVersion?: unknown };
  };
  if (candidate.method !== "initialize" || candidate.id === undefined) return undefined;
  return typeof candidate.params?.protocolVersion === "string"
    ? candidate.params.protocolVersion
    : null;
}

function toolCallRejection(message: JSONRPCMessage): ToolCallRejection | null {
  const candidate = requestCandidate(message);
  if (candidate.method !== "tools/call" || !isRequestId(candidate.id)) return null;
  const params =
    typeof candidate.params === "object" && candidate.params !== null
      ? (candidate.params as Record<string, unknown>)
      : {};
  const definition = MCP_TOOL_DEFINITIONS.find((item) => item.name === params.name);
  if (definition === undefined) {
    return {
      requestId: candidate.id,
      tool: "unrecognized",
      errorClass: "unknown_tool",
    };
  }
  const parsed = definition.inputSchema.safeParse(
    params.arguments === undefined ? {} : params.arguments,
  );
  if (!parsed.success) {
    return {
      requestId: candidate.id,
      tool: definition.name,
      errorClass: "invalid_tool_arguments",
    };
  }
  return null;
}

function safeToolErrorResponse(rejection: ToolCallRejection): JSONRPCMessage {
  return {
    jsonrpc: "2.0",
    id: rejection.requestId,
    result: {
      content: [
        {
          type: "text",
          text: `MCP error -32602: MCP tool invocation failed (${rejection.errorClass}).`,
        },
      ],
      isError: true,
    },
  };
}

export class ExactProtocolVersionTransport implements Transport {
  onclose?: () => void;
  onerror?: (error: Error) => void;
  onmessage?: <T extends JSONRPCMessage>(
    message: T,
    extra?: MessageExtraInfo,
  ) => void;

  readonly #inner: Transport;
  readonly #revision: string;
  readonly #audit: AuditSink;

  constructor(
    inner: Transport,
    revision = MCP_PROTOCOL_REVISION,
    audit: AuditSink = stderrAudit,
  ) {
    this.#inner = inner;
    this.#revision = revision;
    this.#audit = audit;
  }

  async start(): Promise<void> {
    this.#inner.onclose = () => this.onclose?.();
    this.#inner.onerror = (error) => this.onerror?.(error);
    this.#inner.onmessage = (message, extra) => {
      const revision = initializeRevision(message);
      if (revision !== undefined && revision !== this.#revision) {
        const id = (message as unknown as { id: string | number }).id;
        void this.#inner
          .send({
            jsonrpc: "2.0",
            id,
            error: {
              code: -32602,
              message: "Unsupported MCP protocol revision.",
            },
          })
          .catch((error: unknown) => {
            this.onerror?.(
              error instanceof Error
                ? error
                : new Error("Protocol revision rejection failed."),
            );
          });
        return;
      }

      const rejection = toolCallRejection(message);
      if (rejection !== null) {
        auditToolInvocation(
          this.#audit,
          rejection.requestId,
          rejection.tool,
          "error",
          rejection.errorClass,
        );
        void this.#inner.send(safeToolErrorResponse(rejection)).catch((error: unknown) => {
          this.onerror?.(
            error instanceof Error ? error : new Error("MCP tool rejection failed."),
          );
        });
        return;
      }
      this.onmessage?.(message, extra);
    };
    await this.#inner.start();
  }

  async send(message: JSONRPCMessage, options?: TransportSendOptions): Promise<void> {
    await this.#inner.send(message, options);
  }

  async close(): Promise<void> {
    await this.#inner.close();
  }

  setProtocolVersion(version: string): void {
    this.#inner.setProtocolVersion?.(version);
  }
}
