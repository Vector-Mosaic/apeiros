import path from 'node:path'
import { RELEASE_CODEX_CLI_RELATIVE_PATH } from './config.js'
import type { JsonObject } from './mission-bridge.js'
import { isCollectionSettled, type ParticipantExecutionRecord } from './participant-state.js'

type ReaderBinding = Readonly<{
  workspace_root: string
  release_sha: string
  native_executable: string
  permission_profile_id: string
  service_uid: number
}>

function requireReader(value: unknown, cause: string): asserts value {
  if (!value) throw new Error('stopped_recovery_reader_' + cause)
}
function object(value: unknown): JsonObject {
  requireReader(value && typeof value === 'object' && !Array.isArray(value), 'record_invalid')
  return value as JsonObject
}
function rows(value: unknown): JsonObject[] {
  requireReader(Array.isArray(value), 'array_invalid')
  return value.map(object)
}
const positive = (value: unknown): value is number => Number.isSafeInteger(value) && Number(value)>0

/** Read-only auxiliary App Servers carry native stdio socketpairs and zero open rollout FDs.
 * Callers that skip these rows when locating a family's scientific process still rely on
 * identifyStoppedAuxiliaryReaders in the scope verifier to authenticate every stdio process. */
export function isStoppedAuxiliaryReaderRow(proc: JsonObject): boolean {
  return Object.hasOwn(proc, 'native_control_stdio') && Array.isArray(proc.canonical_fds) && proc.canonical_fds.length === 0
}

/** Socket peers are captured from both the native process and the original Host. */
export function verifyStoppedNativeStdio(proc: JsonObject, mainPid: number, endpoints: Set<number>, hostFds: Set<number>) {
  const transport = rows(proc.native_control_stdio), fds = new Set<number>()
  requireReader(transport.length === 3, 'stdio_binding_changed')
  for (const link of transport) {
    requireReader(typeof link.fd === 'number' && [0,1,2].includes(link.fd) && !fds.has(link.fd)
      && link.host_pid === mainPid && positive(link.host_fd) && link.host_fd > 2 && !hostFds.has(link.host_fd)
      && positive(link.inode) && positive(link.host_inode) && link.inode!==link.host_inode
      && !endpoints.has(link.inode) && !endpoints.has(link.host_inode), 'stdio_binding_changed')
    fds.add(link.fd); hostFds.add(link.host_fd); endpoints.add(link.inode); endpoints.add(link.host_inode)
  }
  return transport
}

function historyOwner(owner: string, executions: ReadonlyMap<string, ParticipantExecutionRecord>,
  closedRetirement?: ParticipantExecutionRecord): ParticipantExecutionRecord {
  const [prefix, id, sourceThread, ...extra] = owner.split(':')
  const execution = executions.get(id ?? '')
  if (prefix === 'a1-history') {
    // Private A1 history readers can inspect an active, suspended, completed, or retired
    // actor execution while its own scientific App Server remains open in the same workspace.
    requireReader(id && sourceThread && !extra.length && execution && !execution.pendingStoppedRecovery
      && execution.nativeThreadId, 'history_owner_unestablished')
    const members = [execution, ...Object.values(execution.nativeHelpers ?? {})]
    requireReader(members.some(member => member.nativeThreadId === sourceThread), 'history_custody_unestablished')
    return execution
  }
  requireReader(prefix === 'history' && id && !extra.length && execution && !execution.pendingStoppedRecovery
    && (execution.phase === 'completed' || execution.phase === 'retired'
      || (execution === closedRetirement && sourceThread === undefined)) && execution.nativeThreadId,
  'history_owner_unestablished')
  // A demonstration may name the original root explicitly. Each source is
  // already under closed native custody; no live research Session can be
  // counted as one of the read-only app servers.
  const members = [execution, ...Object.values(execution.nativeHelpers ?? {})]
  requireReader((sourceThread === undefined || members.some(member => member.nativeThreadId === sourceThread))
    && members.every(member => {
      const custody = member.nativeCustodyId && member.closedNativeCustodies[member.nativeCustodyId]
      return custody && custody.custodyId === member.nativeCustodyId && custody.executionId === execution.executionId
        && member.nativeThreadId && custody.nativeThreadId === member.nativeThreadId
        && Object.values(member.nativeCodeModeCollections).every(isCollectionSettled)
    }), 'history_custody_unestablished')
  return execution
}

/** Account for retained inspection-only App Servers in the original, independently
 * verified service-cgroup census. Two authenticated reader keys can use the same
 * workspace. Their stdio links prove separate physical children of this Host.
 * Nothing here ascribes either interchangeable key to a particular child PID. */
export function identifyStoppedAuxiliaryReaders(before: JsonObject, host: JsonObject,
  executions: readonly ParticipantExecutionRecord[], binding: ReaderBinding, unloadedNativePid?: number,
  closedRetirement?: ParticipantExecutionRecord): Set<number> {
  const mainPid = Number(object(before.unit).MainPID), processes = rows(before.processes)
  requireReader(positive(mainPid) && positive(binding.service_uid) && /^[a-f0-9]{40}$/.test(binding.release_sha)
    && path.isAbsolute(binding.workspace_root) && path.normalize(binding.workspace_root) === binding.workspace_root
    && path.isAbsolute(binding.native_executable) && path.normalize(binding.native_executable) === binding.native_executable
    && binding.native_executable.endsWith('/'+binding.release_sha+'/'+RELEASE_CODEX_CLI_RELATIVE_PATH)
    && binding.permission_profile_id.startsWith('rh-mission-linux-'+binding.release_sha+'-')
    && processes.filter(row => row.pid === mainPid).length === 1, 'source_binding_invalid')
  const byId = new Map(executions.map(execution=>[execution.executionId,execution]))
  requireReader(byId.size === executions.length, 'duplicate_execution')
  const ownerKeys = new Set<string>(), groups = new Map<string, number>()
  for (const reader of rows(host.retained_readers)) {
    const key = reader.owner
    requireReader(typeof key === 'string' && reader.failure === null && !ownerKeys.has(key), 'logical_owner_invalid')
    ownerKeys.add(key)
    const workspace = key==='capacity' ? binding.workspace_root : historyOwner(key,byId,closedRetirement).workspaceRoot
    requireReader(key==='capacity' ? !executions.some(e=>e.workspaceRoot===workspace)
      : workspace!==binding.workspace_root && executions.filter(e=>e.workspaceRoot===workspace).length===1,
    'workspace_owner_ambiguous')
    groups.set(workspace, (groups.get(workspace) ?? 0)+1)
  }
  if (closedRetirement) {
    // Only the held-scope owner supplies an authenticated, already-closed former.
    // Its refused restart left one more idle transport beside its history reader.
    // Both must pass the same complete stdio and process checks. No PID is
    // presumed to implement a particular one of the two logical roles.
    requireReader(!unloadedNativePid && byId.get(closedRetirement.executionId) === closedRetirement
      && ownerKeys.has('history:'+closedRetirement.executionId) && groups.get(closedRetirement.workspaceRoot) === 1,
      'closed_retirement_reader_changed')
    groups.set(closedRetirement.workspaceRoot,2)
  }
  const seen = new Set<number>(), endpoints = new Set<number>(), hostFds = new Set<number>()
  for (const proc of processes) {
    if (proc.pid === unloadedNativePid && unloadedNativePid !== undefined) {
      // The stopped-family owner checks this scientific process and its Code Mode companion.
      // Its transport cannot simultaneously satisfy any reader's connection.
      verifyStoppedNativeStdio(proc,mainPid,endpoints,hostFds)
      continue
    }
    const capacity = Object.hasOwn(proc,'capacity_reader_workspace_root')
    const stdio = Object.hasOwn(proc,'native_control_stdio')
    const workspace = capacity ? proc.capacity_reader_workspace_root : proc.workspace_root
    const canonical = rows(proc.canonical_fds)
    // Leave each scientific process, including completed Sessions that still
    // own their rollout FD, in the ordinary family and original-file checks.
    if (!capacity && !stdio && (typeof workspace !== 'string' || !groups.has(workspace) || canonical.length)) continue
    requireReader(stdio && typeof workspace === 'string' && groups.has(workspace)
      && (capacity ? workspace === binding.workspace_root && proc.workspace_root == null : workspace !== binding.workspace_root)
      && !canonical.length && proc.exe === binding.native_executable && proc.permission_profile_id === binding.permission_profile_id
      && proc.uid === binding.service_uid && proc.ppid === mainPid && positive(proc.pid) && proc.pid!==mainPid
      && positive(proc.start_ticks) && !seen.has(proc.pid) && !processes.some(other=>other.ppid===proc.pid),
    'unbound_native_process')
    verifyStoppedNativeStdio(proc,mainPid,endpoints,hostFds)
    seen.add(proc.pid)
    groups.set(workspace,(groups.get(workspace) ?? 0)-1)
  }
  requireReader([...groups.values()].every(count=>count===0), 'inventory_mismatch')
  return seen
}
