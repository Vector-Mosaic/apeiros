import { createHash } from 'node:crypto'
import path from 'node:path'
import { isDeepStrictEqual as same } from 'node:util'
import { missionPermissionProfileId, RELEASE_CODEX_CLI_RELATIVE_PATH } from './config.js'
import type { JsonObject } from './mission-bridge.js'
import { closedTerminalResearchGoal } from './participant-closed-completion.js'
import { participantRequestBindingMetadata, type ParticipantExecutionRecord, type ParticipantNativeHelperCustody } from './participant-state.js'
import { verifyPeerNativeFiles } from './participant-stopped-family.js'
import { verifyOriginalCommandScope, verifyStoppedCommandScope } from './participant-stopped-physical-closure.js'
import { identifyStoppedAuxiliaryReaders, verifyStoppedNativeStdio } from './participant-stopped-readers.js'

type Binding = {mission_id: string; release_sha: string; workspace_root: string; runtime_dir: string}
export type UnloadedNativeSelector = {execution_id:string; native_pid:number; start_ticks:number}
export type ClosedRetirementSelector = UnloadedNativeSelector & {native_thread_id:string; custody_id:string}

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

export function parseClosedRetirement(value: unknown): ClosedRetirementSelector {
  const row = obj(value)
  check(same(Object.keys(row).sort(),['custody_id','execution_id','native_pid','native_thread_id','start_ticks'])
    && [row.execution_id,row.native_thread_id,row.custody_id].every(id =>
      typeof id === 'string' && id.length > 0 && id.trim() === id && !/[\/\0]/.test(id))
    && positive(row.native_pid) && row.native_pid > 1 && positive(row.start_ticks),'closed_retirement_selector_invalid')
  return row as ClosedRetirementSelector
}

/** A refused cold recovery can leave the old Host retrying retirement of an
 * already terminal, closed family. The only mutable fact is the retry time.
 * Match the original status projection, including all helper and output heads.
 * No new closure, continuation or evidence of scientific retirement is issued. */
export function verifyClosedRetirementRecord(execution: ParticipantExecutionRecord, row: JsonObject, selected: ClosedRetirementSelector) {
  check(execution.executionId === selected.execution_id && execution.nativeThreadId === selected.native_thread_id
    && execution.nativeCustodyId === selected.custody_id && execution.phase === 'retiring' && execution.disposition === 'stop'
    && execution.failure?.site === 'recover_native_participant' && execution.failure.phase === 'completed'
    && execution.failure.execution_id === execution.executionId && execution.failure.outcome === 'unresolved'
    && closedTerminalResearchGoal(execution) && execution.nativeHelpers && typeof row.updatedAt === 'string'
    && Date.parse(row.updatedAt) <= Date.parse(execution.updatedAt), 'closed_retirement_changed')
  const {request,openingPortions: _portions,closedNativeCustodies,nativeCodeModeCollections,nativeHelpers,...record} = execution
  const counts = (member: ParticipantNativeHelperCustody | ParticipantExecutionRecord) => ({
    closed_native_sessions:Object.keys(member.closedNativeCustodies).length,
    historical_closed_commands:Object.values(member.closedNativeCustodies).reduce((total,c)=>total+c.commands.length,0),
    retained_native_output_collections:Object.keys(member.nativeCodeModeCollections).length,
    pending_native_output_collections:[],
  })
  check(same(row,{...record,updatedAt:row.updatedAt,requestBindingMetadata:participantRequestBindingMetadata(request),
    ...counts(execution),native_helpers:Object.values(nativeHelpers).map(helper=>({
      nativeThreadId:helper.nativeThreadId,nativeCustodyId:helper.nativeCustodyId,parentThreadId:helper.parentThreadId,...counts(helper),
    }))}),'closed_retirement_status_changed')
}
function codeModeOwner(proc: JsonObject, parent: JsonObject | undefined, native: string, uid: number,
  mainPid: number, binding: Binding, pipes: Set<number>, seen: Set<number>, unloadedNativePid?: number) {
  const declared = obj(proc.code_mode_parent)
  check(parent && positive(parent.pid) && !seen.has(parent.pid) && parent.ppid === mainPid && parent.exe === native
    && parent.uid === uid && parent.cwd === binding.runtime_dir && (parent.pid === unloadedNativePid || rows(parent.canonical_fds).length > 0)
    && parent.permission_profile_id === missionPermissionProfileId(binding.mission_id,binding.release_sha)
    && typeof parent.workspace_root === 'string' && proc.exe === path.join(path.dirname(native),'codex-code-mode-host')
    && proc.uid === uid && proc.cwd === binding.runtime_dir && rows(proc.canonical_fds).length === 0
    && positive(proc.pid) && positive(proc.start_ticks) && positive(parent.start_ticks) && parent.start_ticks <= proc.start_ticks
    && declared.pid === parent.pid && declared.start_ticks === parent.start_ticks && declared.workspace_root === parent.workspace_root,
  'code_mode_parent_changed')
  const links = rows(declared.stdio), fds = new Set<number>(), parentFds = new Set<number>()
  check(links.length === 3, 'code_mode_pipes_changed')
  for (const link of links) {
    check(typeof link.fd === 'number' && [0,1,2].includes(link.fd) && !fds.has(link.fd)
      && positive(link.parent_fd) && link.parent_fd > 2 && !parentFds.has(link.parent_fd)
      && positive(link.inode) && !pipes.has(link.inode), 'code_mode_pipes_changed')
    fds.add(link.fd); parentFds.add(link.parent_fd); pipes.add(link.inode)
  }
  seen.add(parent.pid)
  return {pid:proc.pid,start_ticks:proc.start_ticks,native_pid:parent.pid,native_start_ticks:parent.start_ticks,
    workspace_root:parent.workspace_root}
}

/** The native process can outlive its managed thread. Attribute this retained process
 * by its original start, permission workspace and both authenticated transports. The
 * separate native, canonical and kernel proofs establish why the thread was lost. */
export function verifyUnloadedNativeProcess(before: JsonObject, execution: ParticipantExecutionRecord, binding: Binding,
  unloaded: UnloadedNativeSelector, companion: 'code_mode' | 'absent' = 'code_mode') {
  const processes = rows(before.processes), unit = obj(before.unit), mainPid = Number(unit.MainPID)
  const main = processes.find(proc=>proc.pid === mainPid)
  check(positive(mainPid) && main && main.ppid === 1 && positive(main.uid) && absolute(main.exe) && path.basename(main.exe) === 'node'
    && absolute(main.cwd) && /^[a-f0-9]{40}$/.test(binding.release_sha) && main.cwd.endsWith('/releases/'+binding.release_sha)
    && unit.Id === 'vector-mosaic-rh-mission.service' && typeof unit.InvocationID === 'string' && /^[a-f0-9]{32}$/.test(unit.InvocationID),
  'unloaded_host_changed')
  const native = path.join(main.cwd, RELEASE_CODEX_CLI_RELATIVE_PATH)
  const owners = processes.filter(proc=>proc.workspace_root === execution.workspaceRoot)
  const owner = owners[0]
  check(unloaded.execution_id === execution.executionId && execution.nativeThreadId && execution.nativeCustodyId
    && absolute(execution.workspaceRoot) && execution.workspaceRoot !== binding.workspace_root
    && positive(unloaded.native_pid) && positive(unloaded.start_ticks) && owners.length === 1 && owner && owner.pid === unloaded.native_pid
    && owner.start_ticks === unloaded.start_ticks && owner.ppid === mainPid && owner.uid === main.uid && owner.exe === native
    && owner.cwd === binding.runtime_dir && owner.permission_profile_id === missionPermissionProfileId(binding.mission_id,binding.release_sha)
    && rows(owner.canonical_fds).length === 0 && owner.capacity_reader_workspace_root === undefined, 'unloaded_native_owner_changed')
  const threads = [execution.nativeThreadId,...Object.keys(execution.nativeHelpers ?? {})]
  check(processes.every(proc=>rows(proc.canonical_fds).every(file=>absolute(file.path)
    && !threads.some(thread=>(file.path as string).endsWith('-'+thread+'.jsonl')))), 'unloaded_family_file_open')
  const children = processes.filter(proc=>proc.ppid === owner.pid), child = children[0]
  const transport = verifyStoppedNativeStdio(owner,mainPid,new Set(),new Set())
  const identity = {execution_id:execution.executionId,native_thread_id:execution.nativeThreadId,custody_id:execution.nativeCustodyId,
    invocation_id:unit.InvocationID,workspace_root:execution.workspaceRoot,native_pid:owner.pid,start_ticks:owner.start_ticks,
    host_pid:mainPid,transport}
  if (companion === 'absent') {
    check(children.length === 0,'unloaded_native_descendants_changed')
    return {...identity, companion:null, companion_pipes:[]}
  }
  check(children.length === 1 && child && !processes.some(proc=>proc.ppid === child.pid), 'unloaded_native_descendants_changed')
  const ownerProof = codeModeOwner(child,owner,native,main.uid,mainPid,binding,new Set(),new Set(),unloaded.native_pid)
  return {...identity,companion:ownerProof,companion_pipes:obj(child.code_mode_parent).stdio}
}
const RELEASE_AGY_CLI_RELATIVE_PATH = 'systems/workstation_control/services/rh-mission-host/runtime/agy'
const RELEASE_ACP_RELAY_RELATIVE_PATH = 'systems/workstation_control/packages/antigravity-acp-core/dist/mcp-stdio-relay.js'
const PEER_WORKSPACE_REL_RE = /^(?:role1-peer|formal-review-peer)\/[a-f0-9]{16}$/

function peerAcpOwner(
  proc: JsonObject,
  byPid: ReadonlyMap<unknown, JsonObject>,
  main: JsonObject,
  agyExe: string,
  relayScript: string,
  uid: number,
  binding: Binding,
): JsonObject {
  const declared = obj(proc.peer_acp_owner)
  const role = declared.role
  check(
    positive(proc.pid) && positive(proc.start_ticks) && proc.uid === uid
      && rows(proc.canonical_fds).length === 0
      && typeof proc.cwd === 'string' && absolute(proc.cwd)
      && PEER_WORKSPACE_REL_RE.test(path.relative(binding.runtime_dir, proc.cwd)),
    'peer_acp_owner_changed',
  )
  const parent = byPid.get(proc.ppid)
  check(
    parent && positive(parent.pid) && positive(parent.start_ticks)
      && declared.parent_pid === parent.pid && declared.parent_start_ticks === parent.start_ticks
      && parent.start_ticks <= proc.start_ticks,
    'peer_acp_parent_changed',
  )
  if (role === 'acp_root') {
    check(
      parent.pid === main.pid && proc.exe === agyExe && declared.agent === 'rh_peer_readonly'
        && declared.root_pid === proc.pid && declared.root_start_ticks === proc.start_ticks,
      'peer_acp_root_changed',
    )
    return { pid: proc.pid, start_ticks: proc.start_ticks, role, root_pid: proc.pid, root_start_ticks: proc.start_ticks, cwd: proc.cwd }
  }
  const root = byPid.get(declared.root_pid)
  check(
    root && positive(root.pid) && positive(root.start_ticks) && root.pid !== proc.pid
      && root.ppid === main.pid && root.uid === uid && root.exe === agyExe && root.cwd === proc.cwd
      && Object.hasOwn(root, 'peer_acp_owner') && obj(root.peer_acp_owner).role === 'acp_root'
      && obj(root.peer_acp_owner).agent === 'rh_peer_readonly'
      && declared.root_start_ticks === root.start_ticks && root.start_ticks <= proc.start_ticks,
    'peer_acp_root_changed',
  )
  if (role === 'acp_worker') {
    check(
      parent.pid === root.pid && proc.exe === agyExe && proc.cwd === root.cwd
        && declared.agent === 'rh_peer_readonly',
      'peer_acp_worker_changed',
    )
    return { pid: proc.pid, start_ticks: proc.start_ticks, role, root_pid: root.pid, root_start_ticks: root.start_ticks, cwd: proc.cwd }
  }
  if (role === 'mcp_stdio_relay') {
    const parentRole = Object.hasOwn(parent, 'peer_acp_owner') ? obj(parent.peer_acp_owner).role : null
    check(
      (parent.pid === root.pid || (parentRole === 'acp_worker' && parent.ppid === root.pid))
        && proc.exe === main.exe && proc.cwd === root.cwd && declared.script === relayScript,
      'peer_acp_relay_changed',
    )
    return { pid: proc.pid, start_ticks: proc.start_ticks, role, root_pid: root.pid, root_start_ticks: root.start_ticks, cwd: proc.cwd }
  }
  check(false, 'peer_acp_role_invalid')
}

function absolute(value: unknown): value is string {
  return typeof value === 'string' && path.isAbsolute(value) && path.normalize(value) === value && !value.includes('\0')
}

/** Bind each freshly held family to the actual Host's original processes and open
 * history files. The kernel proof separately establishes closure of its entire
 * service subtree. Historical custody never supplies a current process or FD. */
export function verifyHeldRestartScope(before: JsonObject, after: JsonObject, scope: JsonObject, host: JsonObject,
  executions: readonly ParticipantExecutionRecord[], currentFamilies: ReadonlyMap<string, readonly string[]>, binding: Binding, withCodeMode = false,
  unloaded?: UnloadedNativeSelector, companion: 'code_mode' | 'absent' = 'code_mode', retirement?: ClosedRetirementSelector): JsonObject {
  const closed = verifyStoppedCommandScope(before, after, scope)
  const pre = obj(before.unit), post = obj(after.unit), finalHost = obj(after.physical_host), physical = obj(before.physical_host)
  check(post.Id === pre.Id && finalHost.boot_id === obj(scope.after).boot_id && finalHost.machine_id_sha256 === physical.machine_id_sha256
    && finalHost.nodename === physical.nodename && after.original_invocation_id === pre.InvocationID
    && after.original_control_group === pre.ControlGroup, 'physical_host_changed')
  check(after.original_identities_checked === rows(before.processes).length, 'incomplete_process_census')
  return {...closed,...heldScopeOwners(before,obj(scope.before),host,executions,currentFamilies,binding,withCodeMode,unloaded,companion,retirement)}
}

/** Account for every original process, open native family and reader while the service is still held. */
export function verifyHeldBeforeScope(before: JsonObject, origin: JsonObject, host: JsonObject,
  executions: readonly ParticipantExecutionRecord[], currentFamilies: ReadonlyMap<string, readonly string[]>, binding: Binding,
  retirement?: ClosedRetirementSelector): JsonObject {
  verifyOriginalCommandScope(before,origin)
  return heldScopeOwners(before,origin,host,executions,currentFamilies,binding,true,undefined,'code_mode',retirement)
}

function heldScopeOwners(before: JsonObject, origin: JsonObject, host: JsonObject,
  executions: readonly ParticipantExecutionRecord[], currentFamilies: ReadonlyMap<string, readonly string[]>, binding: Binding,
  withCodeMode: boolean, unloaded?: UnloadedNativeSelector, companion: 'code_mode' | 'absent' = 'code_mode',
  retirement?: ClosedRetirementSelector): JsonObject {
  const pre = obj(before.unit), physical = obj(before.physical_host)
  check(pre.Id === 'vector-mosaic-rh-mission.service' && obj(origin.unit).Id === pre.Id && typeof origin.machine_id === 'string'
    && physical.machine_id_sha256 === createHash('sha256').update(origin.machine_id).digest('hex')
    && physical.boot_id === origin.boot_id && typeof physical.nodename === 'string' && physical.nodename.length > 0, 'physical_host_changed')
  const processes = rows(before.processes), byPid = new Map(processes.map(proc => [proc.pid, proc]))
  const kernelPids = rows(obj(origin.hierarchy).nodes).flatMap(node => rows(node.members)).map(member => member.pid)
  check(byPid.size === processes.length && kernelPids.length === byPid.size && kernelPids.every(pid => byPid.has(pid)), 'incomplete_process_census')
  const uid = origin.principal_uid, mainPid = Number(pre.MainPID), main = byPid.get(mainPid)
  check(positive(uid) && main && main.uid === uid && main.ppid === 1 && absolute(main.exe) && path.basename(main.exe) === 'node'
    && rows(main.canonical_fds).length === 0 && absolute(main.cwd) && /^[a-f0-9]{40}$/.test(binding.release_sha)
    && main.cwd.endsWith('/releases/' + binding.release_sha), 'host_binding_changed')
  const native = path.join(main.cwd, RELEASE_CODEX_CLI_RELATIVE_PATH), profile = missionPermissionProfileId(binding.mission_id, binding.release_sha)
  const agyExe = path.join(main.cwd, RELEASE_AGY_CLI_RELATIVE_PATH)
  const relayScript = path.join(main.cwd, RELEASE_ACP_RELAY_RELATIVE_PATH)
  const executionById = new Map(executions.map(execution => [execution.executionId,execution]))
  const unloadedExecution = unloaded && executionById.get(unloaded.execution_id)
  check(!unloaded || (withCodeMode && unloadedExecution && !currentFamilies.has(unloaded.execution_id)
    && executions.filter(record=>record.workspaceRoot === unloadedExecution.workspaceRoot).length === 1), 'unloaded_family_binding_changed')
  const unloadedProcess = unloadedExecution && unloaded && verifyUnloadedNativeProcess(before,unloadedExecution,binding,unloaded,companion)
  const former = retirement && executionById.get(retirement.execution_id)
  if (retirement) {
    const participants = obj(host.participants)
    check(withCodeMode && !unloaded && former && !currentFamilies.has(former.executionId)
      && absolute(former.workspaceRoot) && former.workspaceRoot !== binding.workspace_root
      && host.shutting_down === true && host.initialized === true && host.closed === false
      && participants.source === 'host_custody_state' && participants.mission_id === binding.mission_id
      && participants.restriction_active === true && !rows(participants.unresolved_material_custody).length
      && !rows(participants.pending_direction_operations).length, 'closed_retirement_host_changed')
    const retained = rows(participants.executions).filter(row=>row.executionId === former.executionId)
    check(retained.length === 1,'closed_retirement_roster_changed')
    verifyClosedRetirementRecord(former,retained[0]!,retirement)
    const owners = processes.filter(proc=>proc.workspace_root === former.workspaceRoot)
    const threads = [retirement.native_thread_id,...Object.keys(former.nativeHelpers!)]
    check(owners.length === 2 && owners.some(proc=>proc.pid === retirement.native_pid && proc.start_ticks === retirement.start_ticks)
      && owners.every(proc=>proc.cwd === binding.runtime_dir && rows(proc.canonical_fds).length === 0
        && !Object.hasOwn(proc,'capacity_reader_workspace_root') && Object.hasOwn(proc,'native_control_stdio'))
      && processes.every(proc=>rows(proc.canonical_fds).every(file=>absolute(file.path)
        && !threads.some(thread=>(file.path as string).endsWith('-'+thread+'.jsonl')))), 'closed_retirement_process_changed')
  }
  const readerPids = identifyStoppedAuxiliaryReaders(before, host, executions, { workspace_root: binding.workspace_root,
    release_sha: binding.release_sha, native_executable: native, permission_profile_id: profile, service_uid: uid },unloaded?.native_pid,former)
  const workspaceFamilies = new Map<string, { execution: ParticipantExecutionRecord; threads: readonly string[] }>()
  const expectedThreads = new Set<string>()
  check(currentFamilies.size > 0 || unloadedProcess, 'empty_families')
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
  const codeModes: JsonObject[] = [], codeModeParents = new Set<number>(), pipeInodes = new Set<number>()
  const peerAcpChildren: JsonObject[] = []
  let bridge = false
  for (const proc of processes) {
    if (proc.pid === mainPid || readerPids.has(Number(proc.pid)) || (unloaded && proc.pid === unloaded.native_pid)) continue
    if (withCodeMode && Object.hasOwn(proc,'code_mode_parent')) {
      codeModes.push(codeModeOwner(proc,byPid.get(proc.ppid),native,uid,mainPid,binding,pipeInodes,codeModeParents,unloaded?.native_pid))
      continue
    }
    if (withCodeMode && Object.hasOwn(proc,'peer_acp_owner')) {
      peerAcpChildren.push(peerAcpOwner(proc,byPid,main,agyExe,relayScript,uid,binding))
      continue
    }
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
  return { before_observed_at: before.observed_at, invocation_id: pre.InvocationID,
    ...(retirement ? {closed_retirement:retirement} : {}),
    ...(unloadedProcess ? {unloaded_process:unloadedProcess} : {}),
    ...(withCodeMode ? {code_mode_children:codeModes.sort((a,b)=>Number(a.pid)-Number(b.pid))} : {}),
    ...(withCodeMode && peerAcpChildren.length ? {peer_acp_children:peerAcpChildren.sort((a,b)=>Number(a.pid)-Number(b.pid))} : {}),
    participant_files: participantFiles.sort((a,b) => String(a.execution_id).localeCompare(String(b.execution_id))) }
}

export async function verifyHeldRestartFiles(proof: JsonObject): Promise<void> {
  for (const family of rows(proof.participant_files)) await verifyPeerNativeFiles({original_canonical_files: family.files})
}
