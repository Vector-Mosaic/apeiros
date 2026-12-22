import type { MissionHostConfig } from './config.js'
import type { ManagedParticipantRequest } from '../../../packages/codex-thread-core/dist/index.js'

/** Fixed admission contract for continuing scientific work. The current model
 * settings can make a release ineligible, never select a different scheduler. */
export function requireApeirosResearch(config: Pick<MissionHostConfig,
  'expectedModelProvider' | 'expectedModelRuntime' | 'reasoningEffort' | 'helperReasoningEffort'>): void {
  if ('researchContinuation' in config || config.expectedModelProvider !== 'openai'
      || (config.expectedModelRuntime !== undefined && config.expectedModelRuntime !== 'codex')
      || config.reasoningEffort !== 'persistent'
      || (config.helperReasoningEffort !== undefined && config.helperReasoningEffort !== 'persistent')) {
    throw new Error('Apeiros research requires OpenAI Persistent reasoning for participants and helpers. Native Goal continuation is retired. Remove any continuation override and correct the profile before starting.')
  }
}

/** Recheck the exact outbound request, including short paths on warm resume.
 * A recorded historical Goal may identify a parked thread only. */
export function requireApeirosTurn(request: ManagedParticipantRequest): void {
  if (request.mode !== 'turn' || request.continuation?.owner !== 'apeiros') {
    throw new Error('Continuing research requires an Apeiros-managed turn. Native Goal continuation is retired.')
  }
}
