import fs from 'node:fs/promises'
import path from 'node:path'
import { participantDigest } from './participant-communications.js'
import type { JsonObject } from './mission-bridge.js'

function requireScope(value: unknown): asserts value {
  if (!value) throw new Error('stopped_recovery_command_service_scope_unestablished')
}
function object(value: unknown): JsonObject {
  requireScope(value && typeof value === 'object' && !Array.isArray(value))
  return value as JsonObject
}
function list(value: unknown): readonly unknown[] {
  requireScope(Array.isArray(value))
  return value
}
function text(value: unknown): string {
  requireScope(typeof value === 'string' && value.length && !value.includes('\0'))
  return value
}
function positive(value: unknown): number {
  requireScope(typeof value === 'number' && Number.isSafeInteger(value) && value > 0)
  return value
}
function time(value: unknown): number {
  const result = Date.parse(text(value))
  requireScope(Number.isFinite(result))
  return result
}
function servicePath(candidate: unknown): string {
  const group = text(candidate)
  requireScope(/^\/system\.slice\/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*\.service$/.test(group))
  return group
}

// Migrating a task across a cgroup v2 boundary requires write access to the
// common ancestor's cgroup.procs. A UID-unprivileged command cannot leave
// this non-delegated system service by forking, setsid, or changing namespace.
function protectedMigrationPaths(snapshot: JsonObject, group: string) {
  const expected = ['/', '/system.slice', ...(snapshot.hierarchy === null ? [] : [group])]
  const rows = list(snapshot.migration_permissions).map(object)
  requireScope(rows.length === expected.length)
  for (const [index, row] of rows.entries()) {
    requireScope(row.path === expected[index])
    for (const key of ['directory', 'procs', 'threads']) {
      const metadata = object(row[key]), mode = metadata.mode
      requireScope(metadata.uid === 0 && typeof mode === 'number' && Number.isInteger(mode)
        && mode > 0 && mode <= 0o7777 && (mode & 0o022) === 0)
    }
  }
}
function readMembers(snapshot: JsonObject, group: string, expectPopulated: boolean): Map<number, number> {
  protectedMigrationPaths(snapshot, group)
  const members = new Map<number, number>()
  if (snapshot.hierarchy === null) {
    requireScope(!expectPopulated)
    return members
  }
  const hierarchy = object(snapshot.hierarchy)
  positive(hierarchy.device); positive(hierarchy.inode)
  requireScope(hierarchy.populated === (expectPopulated ? 1 : 0))
  const paths = new Set<string>()
  for (const row of list(hierarchy.nodes).map(object)) {
    const name = text(row.path)
    requireScope((name === group || name.startsWith(group + '/')) && path.posix.normalize(name) === name && !paths.has(name))
    paths.add(name)
    const pids = list(row.pids), observations = list(row.members).map(object)
    requireScope(pids.length === observations.length)
    for (const [index, member] of observations.entries()) {
      const pid = positive(member.pid)
      requireScope(pid > 1 && pids[index] === pid && !members.has(pid) && member.cgroup === name)
      const ids = list(member.uid)
      requireScope(ids.length === 4 && ids.every(value => value === snapshot.principal_uid))
      for (const field of ['effective_caps', 'permitted_caps', 'ambient_caps']) requireScope(/^0{16}$/.test(text(member[field])))
      members.set(pid, positive(member.start_ticks))
    }
  }
  requireScope(paths.has(group) && (members.size !== 0) === expectPopulated)
  for (const name of paths) requireScope(name === group || paths.has(path.posix.dirname(name)))
  return members
}

/** Validate the original service, kernel restrictions and process IDs independently of its later exit. */
export function verifyOriginalCommandScope(before: JsonObject, origin: JsonObject) {
  requireScope(origin.phase === 'before' && /^[a-f0-9]{32}$/.test(text(origin.machine_id))
    && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(text(origin.boot_id)))
  positive(origin.monotonic_usec); positive(origin.principal_uid); time(before.observed_at); time(origin.observed_at)
  const originalUnit = object(before.unit), preUnit = object(origin.unit), group = servicePath(origin.cgroup_path)
  const unit = path.posix.basename(group), invocation = text(preUnit.InvocationID)
  requireScope(group === originalUnit.ControlGroup && group === preUnit.ControlGroup && preUnit.Id === unit
    && /^[a-f0-9]{32}$/.test(invocation) && !/^0+$/.test(invocation) && originalUnit.InvocationID === invocation
    && ['active','deactivating'].includes(String(preUnit.ActiveState)) && ['active','deactivating'].includes(String(originalUnit.ActiveState))
    && preUnit.MainPID === originalUnit.MainPID && Number(preUnit.MainPID) > 1 && preUnit.ExecMainPID === preUnit.MainPID
    && preUnit.Delegate === 'no' && text(preUnit.User) !== 'root')
  const members = readMembers(origin, group, true), processes = list(before.processes).map(object)
  requireScope(members.has(Number(preUnit.MainPID)) && processes.length > 0 && processes.some(row => row.pid === Number(preUnit.MainPID)))
  for (const row of processes) requireScope(members.get(positive(row.pid)) === positive(row.start_ticks))
  return {group, unit, invocation}
}

/** Validate protected observations captured across the same original service's physical exit.
 * The returned receipt records what is known at closure. It cannot establish when the
 * original command's descendants ceased or whether they succeeded. */
export function verifyStoppedCommandScope(before: JsonObject, after: JsonObject, scopeEvidence: JsonObject): JsonObject {
  requireScope(scopeEvidence.schema === 'workstation_control.command_scope_closure.v1')
  const origin = object(scopeEvidence.before), end = object(scopeEvidence.after)
  const {group, unit, invocation} = verifyOriginalCommandScope(before, origin)
  const finalUnit = object(after.unit), preUnit = object(origin.unit), postUnit = object(end.unit)
  requireScope(end.phase === 'after' && end.machine_id === origin.machine_id && end.boot_id === origin.boot_id
    && positive(origin.monotonic_usec) < positive(end.monotonic_usec) && group === end.cgroup_path
    && postUnit.Id === unit && (postUnit.ControlGroup === '' || postUnit.ControlGroup === group)
    && (finalUnit.ControlGroup === undefined || finalUnit.ControlGroup === '' || finalUnit.ControlGroup === group)
    && (postUnit.InvocationID === '' || postUnit.InvocationID === invocation)
    && (finalUnit.InvocationID === undefined || finalUnit.InvocationID === '' || finalUnit.InvocationID === invocation)
    && ['inactive','failed'].includes(String(finalUnit.ActiveState)) && ['inactive','failed'].includes(String(postUnit.ActiveState))
    && postUnit.MainPID === '0' && finalUnit.MainPID === '0' && list(after.processes).length === 0
    && postUnit.Delegate === 'no' && preUnit.User === postUnit.User && origin.principal_uid === end.principal_uid)
  const originalTime = time(before.observed_at), closureTime = time(after.observed_at)
  requireScope(Math.max(time(origin.observed_at), originalTime) <= Math.min(time(end.observed_at), closureTime))
  const initialGroup = object(origin.hierarchy)
  if (end.hierarchy !== null) {
    const finalGroup = object(end.hierarchy)
    requireScope(finalGroup.device === initialGroup.device && finalGroup.inode === initialGroup.inode)
  }
  readMembers(end, group, false)
  // The later instant is the first time at which both observations have been made.
  return { basis: 'verified_service_cgroup_closure', observed_at: time(end.observed_at) > closureTime ? end.observed_at : after.observed_at,
    evidence_sha256: participantDigest(scopeEvidence) }
}

/** Called while the stopped Host lease and service exclusion are held. The
 * kernel's populated flag covers nested subgroups that cgroup.procs omits. */
export async function requireCurrentStoppedCommandScope(scopeEvidence: JsonObject): Promise<void> {
  const before = object(scopeEvidence.before), group = servicePath(before.cgroup_path)
  const cgroup = path.join('/sys/fs/cgroup', group.slice(1)), parent = path.dirname(cgroup)
  requireScope((await fs.statfs(parent)).type === 0x63677270 && await fs.realpath(parent) === parent)
  requireScope((await fs.readFile('/proc/sys/kernel/random/boot_id', 'utf8')).trim() === before.boot_id
    && (await fs.readFile('/etc/machine-id', 'utf8')).trim() === before.machine_id)
  try {
    const metadata = await fs.stat(cgroup)
    requireScope(metadata.isDirectory() && await fs.realpath(cgroup) === cgroup
      && metadata.dev === object(before.hierarchy).device && metadata.ino === object(before.hierarchy).inode)
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return
    throw error
  }
  requireScope(/^populated 0$/m.test(await fs.readFile(path.join(cgroup, 'cgroup.events'), 'utf8')))
}
