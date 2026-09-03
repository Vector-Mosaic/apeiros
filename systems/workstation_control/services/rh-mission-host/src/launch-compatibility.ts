import { createHash } from 'node:crypto'

import type { BoundedGoalEpochRequest } from '../../../packages/codex-thread-core/dist/index.js'
import { loadPinnedCodexModelCatalog, type MissionHostConfig } from './config.js'

function measure(text: string) {
  return {
    utf8_bytes: Buffer.byteLength(text, 'utf8'),
    characters: Array.from(text).length,
    sha256: createHash('sha256').update(text, 'utf8').digest('hex'),
  }
}

/** One deterministic, local, pre-effect accounting path for launch and inspection. */
export function measureMissionLaunchCompatibility(
  config: MissionHostConfig,
  request: BoundedGoalEpochRequest,
  launchMode: string,
) {
  const policy = loadPinnedCodexModelCatalog(config.modelCatalogPath)
  const requestJson = JSON.stringify(request)
  const components = {
    objective: measure(request.objective),
    developer_instructions: measure(request.developerInstructions),
    dynamic_tools: measure(JSON.stringify(request.dynamicTools)),
    environments: measure(JSON.stringify(request.environments)),
    selected_capabilities: measure(JSON.stringify(request.selectedCapabilities)),
    request_json: measure(requestJson),
    resolved_base_instructions: measure(policy.baseInstructions),
  }
  // Byte-level BPE represents each accounted UTF-8 byte with at most one token.
  // Count the whole request JSON (including its quoting/keys) conservatively,
  // plus the resolved catalog template once. Component metrics are not summed.
  const upperBound = components.request_json.utf8_bytes + components.resolved_base_instructions.utf8_bytes
  const established = upperBound <= policy.effectiveContextAllowanceTokens
  return {
    schema_version: 'workstation_control.rh_mission_launch_compatibility.v1',
    status: established ? 'compatible' as const : 'compatibility_not_established' as const,
    scope: 'accounted_host_controlled_launch_payload' as const,
    model: config.expectedModel,
    catalog: { path: policy.catalogPath, sha256: policy.catalogSha256 },
    context_allowance: {
      model_context_window_tokens: policy.contextWindowTokens,
      effective_context_window_percent: policy.effectiveContextWindowPercent,
      tokens: policy.effectiveContextAllowanceTokens,
      source: 'pinned_model_catalog' as const,
    },
    compaction_threshold: {
      configured_tokens: policy.configuredCompactionThresholdTokens,
      source: policy.configuredCompactionThresholdTokens === null
        ? 'not_configured_in_pinned_catalog' as const : 'pinned_model_catalog' as const,
      runtime_default_established: false,
      effective_tokens: policy.configuredCompactionThresholdTokens,
    },
    measurement: {
      method: 'utf8_byte_level_bpe_conservative_upper_bound' as const,
      accounted_token_upper_bound: upperBound,
      tokenizer_estimate: null,
      tokenizer_estimate_is_certification: false,
      base_instructions_source: policy.baseInstructionsSource,
      base_instructions_count: 1,
      components,
    },
    unmeasured: [
      'provider_message_framing', 'runtime_builtin_tools', 'output_and_reasoning_reservation',
      ...(launchMode === 'resume_suspended_goal' ? ['retained_native_thread_history'] : []),
    ],
    provider_wire_equivalence_claimed: false,
    history_erasure_claimed: false,
  }
}

export class MissionLaunchCompatibilityError extends Error {
  readonly code = 'compatibility_not_established'
  constructor(readonly compatibility: ReturnType<typeof measureMissionLaunchCompatibility>) {
    super('Accounted Host launch payload compatibility is not established')
    this.name = 'MissionLaunchCompatibilityError'
  }
}

export function requireMissionLaunchCompatibility(
  compatibility: ReturnType<typeof measureMissionLaunchCompatibility>,
): void {
  if (compatibility.status !== 'compatible') {
    throw new MissionLaunchCompatibilityError(compatibility)
  }
}
