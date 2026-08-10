import { createHmac, randomBytes } from "node:crypto";
import type { ValidationErrorClass } from "./adapter.js";
import type { McpToolName } from "./mcp-contract.js";

const REQUEST_CORRELATION_KEY = randomBytes(32);

export type AuditedToolClass = McpToolName | "unrecognized";
export type ToolInvocationErrorClass =
  | ValidationErrorClass
  | "invalid_tool_arguments"
  | "unknown_tool";

export interface AuditRecord {
  ts: string;
  level: "info" | "warn";
  system: "mathematical_research";
  component: "mathematical-research-mcp";
  env: "local";
  msg: "mcp_tool_invocation";
  event: "mcp.tool_invocation";
  effective_principal_class: "invoking_os_user";
  acting_client_class: "unauthenticated_local_mcp_host";
  authentication: "none";
  confirmation: "not_required_read_only";
  request_correlation: string;
  tool: AuditedToolClass;
  outcome: "success" | "error";
  error_class?: ToolInvocationErrorClass;
}

export type AuditSink = (record: AuditRecord) => void;

export interface StartupFailureRecord {
  ts: string;
  level: "error";
  system: "mathematical_research";
  component: "mathematical-research-mcp";
  env: "local";
  msg: "mcp_startup_failed";
  event: "mcp.startup";
  outcome: "startup_error";
  error_class: "mcp_startup_failed";
}

export function stderrAudit(record: AuditRecord): void {
  process.stderr.write(`${JSON.stringify(record)}\n`);
}

export function startupFailureRecord(
  clock: () => Date = () => new Date(),
): StartupFailureRecord {
  return {
    ts: clock().toISOString(),
    level: "error",
    system: "mathematical_research",
    component: "mathematical-research-mcp",
    env: "local",
    msg: "mcp_startup_failed",
    event: "mcp.startup",
    outcome: "startup_error",
    error_class: "mcp_startup_failed",
  };
}

export function stderrStartupFailure(): void {
  process.stderr.write(`${JSON.stringify(startupFailureRecord())}\n`);
}

export function requestCorrelation(requestId: string | number): string {
  const digest = createHmac("sha256", REQUEST_CORRELATION_KEY);
  digest.update(typeof requestId);
  digest.update("\0");
  digest.update(
    typeof requestId === "number" && Object.is(requestId, -0)
      ? "-0"
      : String(requestId),
  );
  return digest.digest("hex");
}

export function auditToolInvocation(
  audit: AuditSink,
  requestId: string | number,
  tool: AuditedToolClass,
  outcome: "success" | "error",
  errorClass?: ToolInvocationErrorClass,
  clock: () => Date = () => new Date(),
): void {
  audit({
    ts: clock().toISOString(),
    level: outcome === "success" ? "info" : "warn",
    system: "mathematical_research",
    component: "mathematical-research-mcp",
    env: "local",
    msg: "mcp_tool_invocation",
    event: "mcp.tool_invocation",
    effective_principal_class: "invoking_os_user",
    acting_client_class: "unauthenticated_local_mcp_host",
    authentication: "none",
    confirmation: "not_required_read_only",
    request_correlation: requestCorrelation(requestId),
    tool,
    outcome,
    ...(errorClass === undefined ? {} : { error_class: errorClass }),
  });
}
