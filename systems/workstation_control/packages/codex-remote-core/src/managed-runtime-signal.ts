import { execFile } from 'node:child_process'
import path from 'node:path'
import { promisify } from 'node:util'

const execute = promisify(execFile)

export interface ManagedRuntimeSignalTarget {
  executablePath: string
  root: string
  runtimeId: string
}

/** Ask the existing runtime owner to admit a signal to its current child.
 * Observation is not admission: the native signal operation rechecks the exact
 * revision, invocation, child and holds under its own exclusion boundary.
 */
export async function requestManagedRuntimeSignal(target: ManagedRuntimeSignalTarget, signalId: string): Promise<boolean> {
  if (!path.isAbsolute(target.executablePath) || !path.isAbsolute(target.root) ||
      !/^[A-Za-z0-9_.-]+$/.test(target.runtimeId) || !/^[A-Za-z0-9_.-]+$/.test(signalId)) return false
  const selectors = ['--root', target.root, '--runtime-id', target.runtimeId, '--format', 'json']
  try {
    const observation = await execute(target.executablePath, ['status', ...selectors, '--health'], {
      timeout: 5000, maxBuffer: 65536, windowsHide: true,
    })
    const state = JSON.parse(observation.stdout)
    if (state.runtime_id !== target.runtimeId || state.installed !== true || state.running !== true ||
        state.ready !== true || state.ownershipUnverifiable !== false ||
        state.child?.identity_verified !== true || typeof state.signals?.[signalId] !== 'string' ||
        state.control?.desired !== 'running' || !Number.isSafeInteger(state.control?.revision) || state.control.revision < 0 ||
        !state.control?.holds || typeof state.control.holds !== 'object' ||
        Array.isArray(state.control.holds) || Object.keys(state.control.holds).length !== 0 ||
        typeof state.invocation_id !== 'string' || !/^[0-9a-f]{32}$/.test(state.invocation_id)) return false
    const delivery = await execute(target.executablePath, ['signal', ...selectors, '--signal-id', signalId,
      '--revision', String(state.control.revision), '--invocation-id', state.invocation_id], {
      timeout: 5000, maxBuffer: 65536, windowsHide: true,
    })
    // Successful native exit is signal delivery, not renderer/gate completion.
    const accepted = JSON.parse(delivery.stdout)
    return accepted.signal_accepted === true && accepted.application_effect_observed === false && accepted.started === false
  } catch { return false } // No native stderr, protected configuration or body is logged.
}
