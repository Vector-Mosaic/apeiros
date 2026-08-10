import { z } from "zod";

export const MCP_INTERFACE_ID = "if.mathematical_research.local_operator_mcp";
export const MCP_CONTRACT_LINE_ID = "math.mcp.local_operator";
export const MCP_PARTITION_ID = "partition.mathematical_research.local_stdio_os_user";
export const MCP_CATALOG_PROFILE_ID =
  "catalog.mathematical_research.local_stdio_os_user.default";
export const MCP_CONTRACT_AUTHORITY_ARTIFACT_ID =
  "artifact.mathematical_research.mcp_contract_authority";
export const MCP_SNAPSHOT_ARTIFACT_ID =
  "artifact.mathematical_research.mcp_snapshot.local_stdio_os_user";
export const MCP_PROTOCOL_ERA = "stdio-2025-11";
export const MCP_PROTOCOL_REVISION = "2025-11-25";
export const MCP_SERVER_NAME = "mathematical-research-local-validation";
export const MCP_SERVER_VERSION = "0.1.0";

export const REMOTE_ATTEMPT_ID_PATTERN = "^rca-[0-9a-f]{20}$";
export const REMOTE_EVIDENCE_CLASS = "software_and_finite_calculations_only";

export const AuthorityScopeSchema = z.enum(["all", "state", "campaign"]);

export const ValidateAuthorityInputSchema = z
  .object({
    scope: AuthorityScopeSchema.default("all"),
  })
  .strict();

export const AuthorityCountsSchema = z
  .object({
    active_campaigns: z.number().int().nonnegative().optional(),
    campaign_lanes: z.number().int().nonnegative().optional(),
    campaign_predictions: z.number().int().nonnegative().optional(),
    campaign_revision: z.number().int().nonnegative().optional(),
    campaign_transfer_entries: z.number().int().nonnegative().optional(),
    claims: z.number().int().nonnegative().optional(),
    counterexamples: z.number().int().nonnegative().optional(),
    dag_edges: z.number().int().nonnegative().optional(),
    dag_nodes: z.number().int().nonnegative().optional(),
    receipts: z.number().int().nonnegative().optional(),
    sources: z.number().int().nonnegative().optional(),
  })
  .strict();

export const ValidateAuthorityOutputSchema = z
  .object({
    valid: z.boolean(),
    scope: AuthorityScopeSchema,
    finding_count: z.number().int().nonnegative(),
    error_count: z.number().int().nonnegative(),
    counts: AuthorityCountsSchema,
    mathematical_effect: z.literal("none"),
    may_change_proof_state: z.literal(false),
  })
  .strict();

export const RemoteAttemptIdSchema = z
  .string()
  .regex(new RegExp(REMOTE_ATTEMPT_ID_PATTERN));

export const ValidateRemoteAttemptInputSchema = z
  .object({
    attempt_id: RemoteAttemptIdSchema,
  })
  .strict();

export const ValidateRemoteAttemptOutputSchema = z
  .object({
    attempt_id: RemoteAttemptIdSchema,
    valid: z.literal(true),
    verification_outcome: z.enum(["passed", "failed"]),
    evidence_class: z.literal(REMOTE_EVIDENCE_CLASS),
    mathematical_effect: z.literal("none"),
    may_promote_claim: z.literal(false),
    may_change_proof_state: z.literal(false),
  })
  .strict();

export type ValidateAuthorityInput = z.input<typeof ValidateAuthorityInputSchema>;
export type ValidateAuthorityOutput = z.output<typeof ValidateAuthorityOutputSchema>;
export type ValidateRemoteAttemptInput = z.input<typeof ValidateRemoteAttemptInputSchema>;
export type ValidateRemoteAttemptOutput = z.output<typeof ValidateRemoteAttemptOutputSchema>;

const READ_ONLY_ANNOTATIONS = {
  readOnlyHint: true,
  destructiveHint: false,
  idempotentHint: true,
  openWorldHint: false,
} as const;

const LOCAL_NOAUTH_METADATA = {
  securitySchemes: [{ type: "noauth" }],
  "mr/interfaceId": MCP_INTERFACE_ID,
  "mr/contractLineId": MCP_CONTRACT_LINE_ID,
  "mr/partitionId": MCP_PARTITION_ID,
  "mr/catalogProfileId": MCP_CATALOG_PROFILE_ID,
  "mr/principalClass": "local_os_user",
  "mr/clientClass": "unauthenticated_local_mcp_host",
  "mr/delegationPosture": "fixed_read_only_validators",
  "mr/mathematicalEffect": "none",
} as const;

export const MCP_TOOL_DEFINITIONS = [
  {
    name: "mathematical_research.validate_authority",
    title: "Validate Mathematical Research authority",
    description:
      "Validate the fixed canonical Mathematical Research state, campaign slot, or both and return only bounded counts and validity. An invalid authority state is an observational result and never changes proof state.",
    inputSchema: ValidateAuthorityInputSchema,
    outputSchema: ValidateAuthorityOutputSchema,
    annotations: READ_ONLY_ANNOTATIONS,
    _meta: LOCAL_NOAUTH_METADATA,
  },
  {
    name: "mathematical_research.validate_remote_attempt",
    title: "Validate remote Mathematical Research evidence",
    description:
      "Validate one canonical collected remote-attempt identity through the fixed finite-evidence interpreter. Passed and coherent failed runs have no mathematical effect and cannot promote a claim or change proof state.",
    inputSchema: ValidateRemoteAttemptInputSchema,
    outputSchema: ValidateRemoteAttemptOutputSchema,
    annotations: READ_ONLY_ANNOTATIONS,
    _meta: LOCAL_NOAUTH_METADATA,
  },
] as const;

export type McpToolName = (typeof MCP_TOOL_DEFINITIONS)[number]["name"];
