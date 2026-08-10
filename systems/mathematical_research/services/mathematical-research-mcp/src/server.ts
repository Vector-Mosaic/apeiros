import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { z } from "zod";
import {
  mathematicalResearchValidationErrorClass,
  type MathematicalResearchValidationClient,
} from "./adapter.js";
import { auditToolInvocation, stderrAudit, type AuditSink } from "./audit.js";
import {
  MCP_SERVER_NAME,
  MCP_SERVER_VERSION,
  MCP_TOOL_DEFINITIONS,
  ValidateAuthorityInputSchema,
  ValidateAuthorityOutputSchema,
  ValidateRemoteAttemptInputSchema,
  ValidateRemoteAttemptOutputSchema,
  type McpToolName,
} from "./mcp-contract.js";

export type { AuditRecord, AuditSink } from "./audit.js";

async function invokeTool(
  client: MathematicalResearchValidationClient,
  tool: McpToolName,
  args: unknown,
  requestId: string | number,
  audit: AuditSink,
): Promise<{
  content: Array<{ type: "text"; text: string }>;
  structuredContent?: Record<string, unknown>;
  isError?: boolean;
}> {
  try {
    const result =
      tool === "mathematical_research.validate_authority"
        ? ValidateAuthorityOutputSchema.parse(
            await client.validateAuthority(ValidateAuthorityInputSchema.parse(args)),
          )
        : ValidateRemoteAttemptOutputSchema.parse(
            await client.validateRemoteAttempt(
              ValidateRemoteAttemptInputSchema.parse(args),
            ),
          );
    auditToolInvocation(audit, requestId, tool, "success");
    return {
      content: [{ type: "text", text: JSON.stringify(result) }],
      structuredContent: result as Record<string, unknown>,
    };
  } catch (error) {
    const errorClass = mathematicalResearchValidationErrorClass(error);
    auditToolInvocation(audit, requestId, tool, "error", errorClass);
    return {
      content: [
        {
          type: "text",
          text: `Mathematical Research validation failed (${errorClass}).`,
        },
      ],
      isError: true,
    };
  }
}

export function createMathematicalResearchMcpServer(
  client: MathematicalResearchValidationClient,
  audit: AuditSink = stderrAudit,
): McpServer {
  const server = new McpServer({
    name: MCP_SERVER_NAME,
    version: MCP_SERVER_VERSION,
  });
  for (const definition of MCP_TOOL_DEFINITIONS) {
    server.registerTool(
      definition.name,
      {
        title: definition.title,
        description: definition.description,
        inputSchema: definition.inputSchema as z.ZodType,
        outputSchema: definition.outputSchema as z.ZodType,
        annotations: definition.annotations,
        _meta: definition._meta,
      },
      async (args: unknown, extra) =>
        invokeTool(client, definition.name, args, extra.requestId, audit),
    );
  }
  return server;
}
