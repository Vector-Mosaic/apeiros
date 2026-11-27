import { createHash } from 'node:crypto'
import path from 'node:path'
import { missionPermissionProfileId, RELEASE_CODEX_CLI_RELATIVE_PATH } from './config.js'
import type { JsonObject } from './mission-bridge.js'
import type { ParticipantExecutionRecord } from './participant-state.js'
import { verifyPeerNativeFiles } from './participant-stopped-family.js'
import { verifyStoppedCommandScope } from './participant-stopped-physical-closure.js'
import { identifyStoppedAuxiliaryReaders } from './participant-stopped-readers.js'

type Binding = {mission_id: string; release_sha: string; workspace_root: string; runtime_dir: string}

function check(value: unknown, reason: string): asserts value {
  if (!value) throw new Error('stopped_recovery_held_scope_' + reason)
}
function obj(value: unknown): JsonObject {
  check(value !== null && typeof value === 'object' && !Array.isArray(value), 'record_invalid')
  return value as JsonObject
}
function rows(value: unknown): JsonObject[] {
  check(Array.isArray(value), 'inventory_invalid')
  return value.map(obj)
}
function positive(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0
}
function absolute(value: unknown): value is string {
  return typeof value === 'string' && path.isAbsolute(value) && path.normalize(value) === value && !value.includes('\0')
}

/** Bind each freshly held family to the actual Host's original processes and open
 * history files. The kernel proof separately establishes closure of its entire
 * service subtree. Historical custody never supplies a current process or FD. */
export function verifyHeldRestartScope(before: JsonObject, after: JsonObject, scope: JsonObject, host: JsonObject,
  executions: readonly ParticipantExecutionRecord[], currentFamilies: ReadonlyMap<string, readonly string[]>, binding: Binding): JsonObject {
  const closed = verifyStoppedCommandScope(before, after, scope)
  const origin = obj(scope.before), end = obj(scope.after), pre = obj(before.unit), post = obj(after.unit)
  const physical = obj(before.physical_host), finalHost = obj(after.physical_host), originUnit = obj(origin.unit)
  check(pre.Id === 'vector-mosaic-rh-mission.service' && post.Id === pre.Id && originUnit.Id === pre.Id
    && typeof origin.machine_id === 'string' && physical.machine_id_sha256 === createHash('sha256').update(origin.machine_id).digest('hex')
    && physical.boot_id === origin.boot_id && finalHost.boot_id === end.boot_id && finalHost.machine_id_sha256 === physical.machine_id_sha256
    && typeof physical.nodename === 'string' && physical.nodename.length > 0 && finalHost.nodename === physical.nodename
    && after.original_invocation_id === pre.InvocationID && after.original_control_group === pre.ControlGroup, 'physical_host_changed')
  const processes = rows(before.processes), byPid = new Map(processes.map(proc => [proc.pid, proc]))
  const kernelPids = rows(obj(origin.hierarchy).nodes).flatMap(node => rows(node.members)).map(member => member.pid)
  check(byPid.size === processes.length && kernelPids.length === byPid.size && kernelPids.every(pid => byPid.has(pid))
    && after.original_identities_checked === byPid.size, 'incomplete_process_census')
  const uid = origin.principal_uid, mainPid = Number(pre.MainPID), main = byPid.get(mainPid)
  check(positive(uid) && main && main.uid === uid && main.ppid === 1 && absolute(main.exe) && path.basename(main.exe) === 'node'
    && rows(main.canonical_fds).length === 0 && absolute(main.cwd) && /^[a-f0-9]{40}$/.test(binding.release_sha)
    && main.cwd.endsWith('/releases/' + binding.release_sha), 'host_binding_changed')
  const native = path.join(main.cwd, RELEASE_CODEX_CLI_RELATIVE_PATH), profile = missionPermissionProfileId(binding.mission_id, binding.release_sha)
  const readerPids = identifyStoppedAuxiliaryReaders(before, host, executions, { workspace_root: binding.workspace_root,
    release_sha: binding.release_sha, native_executable: native, permission_profile_id: profile, service_uid: uid })
  const executionById = new Map(executions.map(execution => [execution.executionId,execution]))
  const workspaceFamilies = new Map<string, { execution: ParticipantExecutionRecord; threads: readonly string[] }>()
  const expectedThreads = new Set<string>()
  check(currentFamilies.size > 0, 'empty_families')
  for (const [id, threads] of currentFamilies) {
    const execution = executionById.get(id)
    check(execution && execution.nativeThreadId && threads.includes(execution.nativeThreadId) && !workspaceFamilies.has(execution.workspaceRoot)
      && execution.workspaceRoot !== binding.workspace_root && absolute(execution.workspaceRoot), 'family_binding_changed')
    for (const thread of threads) {
      check(typeof thread === 'string' && thread.length > 0 && !thread.includes('/') && !expectedThreads.has(thread), 'duplicate_thread')
      expectedThreads.add(thread)
    }
    workspaceFamilies.set(execution.workspaceRoot,{ execution, threads })
  }
  const occupied = new Set<string>(), participantFiles: JsonObject[] = []
  let bridge = false
  for (const proc of processes) {
    if (proc.pid === mainPid || readerPids.has(Number(proc.pid))) continue
    check(proc.uid === uid && proc.ppid === mainPid && positive(proc.pid) && proc.pid > 1, 'unbound_process')
    const files = rows(proc.canonical_fds)
    if (!Object.hasOwn(proc,'workspace_root')) {
      const control = obj(proc.bridge_binding)
      check(!bridge && absolute(proc.exe) && /^python3(?:\.\d+)?$/.test(path.basename(proc.exe)) && proc.cwd === main.cwd && files.length === 0
        && control.script === path.join(main.cwd,'scripts/tools/rh_mission.py') && control.operation === 'host-bridge-worker'
        && control.parent_pid === mainPid && control.mission_id === binding.mission_id && control.workspace_root === binding.workspace_root
        && control.runtime_dir === binding.runtime_dir && typeof control.project_id === 'string' && control.project_id.length > 0,
      'core_bridge_binding_changed')
      bridge = true
      continue
    }
    const family = workspaceFamilies.get(String(proc.workspace_root))
    check(family && proc.exe === native && proc.permission_profile_id === profile && proc.cwd === binding.runtime_dir
      && files.length === family.threads.length, 'native_process_binding_changed')
    const remaining = new Set(family.threads), fds = new Set<number>()
    for (const file of files) {
      check(absolute(file.path) && path.basename(file.path).startsWith('rollout-') && positive(file.device) && positive(file.inode)
        && positive(file.bytes) && typeof file.fd === 'number' && Number.isSafeInteger(file.fd) && file.fd >= 0 && !fds.has(file.fd),
      'canonical_file_invalid')
      const name = file.path, matches = [...remaining].filter(thread => name.endsWith('-' + thread + '.jsonl'))
      const key = String(file.device) + '/' + String(file.inode)
      check(matches.length === 1 && !occupied.has(key), 'canonical_file_wrong_family')
      remaining.delete(matches[0]!); occupied.add(key); fds.add(file.fd)
    }
    workspaceFamilies.delete(family.execution.workspaceRoot)
    participantFiles.push({execution_id: family.execution.executionId, pid: proc.pid, start_ticks: proc.start_ticks, files})
  }
  check(bridge && workspaceFamilies.size === 0 && participantFiles.length === currentFamilies.size, 'physical_owner_missing')
  return { ...closed, before_observed_at: before.observed_at, invocation_id: pre.InvocationID,
    participant_files: participantFiles.sort((a,b) => String(a.execution_id).localeCompare(String(b.execution_id))) }
}

export async function verifyHeldRestartFiles(proof: JsonObject): Promise<void> {
  for (const family of rows(proof.participant_files)) await verifyPeerNativeFiles({original_canonical_files: family.files})
}
