import { createHash } from 'node:crypto'
import fs from 'node:fs/promises'
import type { JsonObject } from './mission-bridge.js'
import { participantDigest } from './participant-communications.js'
import { requireCurrentStoppedCommandScope, verifyStoppedCommandScope } from './participant-stopped-physical-closure.js'

const UNIT = 'vector-mosaic-rh-mission.service'
const MAIN_EXIT = '98e322203f7a4ed290d09fe03c09fe15'
const FAILED = 'd9b373ed55a64feb8242e02dbe79a49c'
const STARTING = '7d4958e842da4a758f6c1cdc7b36dcc5'
const STARTED = '39f53479d3a045ac8e11786248231fbf'
const STOPPING = 'de5b426a63be47a7b6ac3eaac82e2f6f'
const STOPPED = '9d1aaa27d60140bd96365438aad20286'
// This older read predates the kernel capture format. Only these two inspected,
// read-only commands justify parsing the corresponding desktop results. The
// second tests absence of the unit cgroup directory, including its subtree.
const STATUS_COMMAND = '5303720f0ca6fa07f0a91d869190864adcfe1c86271ee84a416b6c91ee13c016'
const CGROUP_COMMAND = 'fe228c35b177e7e92177bfc2f71384c62b10e06728e8825a528635816ad2ab43'
function requireCrash(value: unknown): asserts value {
  if (!value) throw new Error('stopped_recovery_crash_service_scope_unestablished')
}
function obj(value: unknown): JsonObject {
  requireCrash(value && typeof value === 'object' && !Array.isArray(value))
  return value as JsonObject
}
function text(value: unknown): string {
  requireCrash(typeof value === 'string' && value.length && !value.includes('\0'))
  return value
}
function uint(value: unknown): number {
  const n = Number(value)
  requireCrash((typeof value === 'number' || (typeof value === 'string' && /^\d+$/.test(value))) && Number.isSafeInteger(n) && n > 0)
  return n
}
function records(value: unknown): JsonObject[] {
  requireCrash(Array.isArray(value)); return value.map(obj)
}
function millis(value: unknown): number {
  const ms = Date.parse(text(value))
  requireCrash(Number.isFinite(ms))
  return ms
}
function retainedGap(evidence: JsonObject) {
  const gap = obj(evidence.source_gap)
  if (gap.schema === 'workstation_control.crash_original_kernel_gap.v1') {
    const snapshot = obj(gap.scope), owner = obj(snapshot.unit), maintenance = obj(evidence.maintenance_before)
    const release = /^\/opt\/vector-mosaic\/(?:rh-mission|bsd-live-staging)\/releases\/([a-f0-9]{40})$/.exec(text(gap.release_working_directory))
    requireCrash(release && snapshot.phase === 'after' && snapshot.hierarchy === null && owner.Id === UNIT
      && (owner.InvocationID === '' || owner.InvocationID === evidence.original_invocation)
      && (owner.ActiveState === 'failed' || owner.ActiveState === 'inactive') && owner.MainPID === '0' && owner.Delegate === 'no'
      && snapshot.cgroup_path === '/system.slice/' + UNIT && (owner.ControlGroup === '' || owner.ControlGroup === snapshot.cgroup_path)
      && snapshot.boot_id === maintenance.boot_id && snapshot.machine_id === maintenance.machine_id
      && owner.User === obj(maintenance.unit).User && snapshot.principal_uid === maintenance.principal_uid)
    const time = millis(snapshot.observed_at)
    return { first: time, last: time, release: release[1]!, turn: 'systemd_and_cgroup_v2', monotonic: uint(snapshot.monotonic_usec) }
  }
  const rows = records(gap.observations)
  requireCrash(gap.schema === 'workstation_control.operator_command_observations.v1'
    && gap.source === 'Codex desktop read_thread commandExecution readback' && rows.length === 2)
  const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/
  requireCrash(uuid.test(text(gap.thread_id)) && uuid.test(text(gap.turn_id)))
  const [status, absent] = rows as [JsonObject, JsonObject]
  for (const [row, hash] of [[status,STATUS_COMMAND],[absent,CGROUP_COMMAND]] as const) {
    requireCrash(/^exec-[a-f0-9-]{36}$/.test(text(row.id)) && row.exit_code === 0 && row.truncated === false
      && createHash('sha256').update(text(row.command)).digest('hex') === hash)
  }
  const lines = text(status.output).trimEnd().split('\n'), stamp = millis(lines[0])
  const release = /^\/opt\/vector-mosaic\/rh-mission\/releases\/([0-9a-f]{40})$/.exec(lines[4] ?? '')
  requireCrash(status.id !== absent.id && lines.length === 5 && lines[1] === 'MainPID=0'
    && lines[2] === 'ActiveState=failed' && lines[3] === 'SubState=failed' && release
    && text(absent.output).trimEnd().split('\n').at(-1) === 'cgroup exists False pids None')
  const first = millis(gap.turn_start), last = millis(gap.turn_end)
  requireCrash(first <= stamp && stamp <= last)
  return { first, last, release: release[1]!, turn: text(gap.turn_id), monotonic: undefined }
}
function maintenanceScope(evidence: JsonObject) {
  return { schema: 'workstation_control.command_scope_closure.v1',
    before: obj(evidence.maintenance_before), after: obj(evidence.maintenance_after) }
}

export function verifyStoppedCrashScope(evidence: JsonObject): JsonObject {
  requireCrash(evidence.schema === 'workstation_control.rh_stopped_crash_scope.v1' && evidence.unit === UNIT)
  const scope = maintenanceScope(evidence), before = scope.before, after = scope.after, unit = obj(before.unit)
  const machine = text(evidence.machine_id), boot = text(evidence.boot_id), original = text(evidence.original_invocation)
  const maintenance = text(unit.InvocationID)
  requireCrash(/^[a-f0-9]{32}$/.test(original) && !/^0+$/.test(original) && maintenance !== original
    && /^[a-f0-9]{32}$/.test(boot) && !/^0+$/.test(boot) && machine === before.machine_id && text(before.boot_id).replaceAll('-','') === boot
    && unit.Id === UNIT && Array.isArray(evidence.journal_invocations) && evidence.journal_invocations.length === 2
    && evidence.journal_invocations.includes(original) && evidence.journal_invocations.includes(maintenance))
  if (evidence.original_boot_id !== undefined) {
    requireCrash(evidence.source_gap === undefined)
    const originalBoot = text(evidence.original_boot_id), originalRelease = text(evidence.original_release_sha)
    requireCrash(/^[a-f0-9]{32}$/.test(originalBoot) && !/^0+$/.test(originalBoot) && originalBoot !== boot
      && /^[a-f0-9]{40}$/.test(originalRelease))
    const origEvents = records(evidence.original_events), origExpected = [STARTING, STARTED]
    requireCrash(origEvents.length === origExpected.length)
    let prevOrig = 0
    for (let i = 0; i < origEvents.length; i++) {
      const event = origEvents[i]!, stamp = uint(event.__MONOTONIC_TIMESTAMP)
      requireCrash(stamp >= prevOrig && event.MESSAGE_ID === origExpected[i] && event.INVOCATION_ID === original
        && event._PID === '1' && event.UNIT === UNIT && event._MACHINE_ID === machine && event._BOOT_ID === originalBoot)
      uint(event.__REALTIME_TIMESTAMP)
      prevOrig = stamp
    }
    const [origStarting, origStarted] = origEvents as [JsonObject, JsonObject]
    requireCrash(origStarting.JOB_TYPE === 'start' && origStarted.JOB_TYPE === 'start' && origStarted.JOB_RESULT === 'done')
    const events = records(evidence.manager_events)
    const expected = [STARTING, STARTED, STOPPING, MAIN_EXIT, FAILED, STOPPED]
    requireCrash(events.length === expected.length)
    let previous = 0
    for (let i = 0; i < events.length; i++) {
      const event = events[i]!, stamp = uint(event.__MONOTONIC_TIMESTAMP)
      requireCrash(stamp >= previous && event.MESSAGE_ID === expected[i] && event.INVOCATION_ID === maintenance
        && event._PID === '1' && event.UNIT === UNIT && event._MACHINE_ID === machine && event._BOOT_ID === boot)
      uint(event.__REALTIME_TIMESTAMP)
      previous = stamp
    }
    const [starting, started, stopping, exited, final, stopped] = events as [JsonObject, JsonObject, JsonObject, JsonObject, JsonObject, JsonObject]
    requireCrash(starting.JOB_TYPE === 'start' && started.JOB_TYPE === 'start' && started.JOB_RESULT === 'done'
      && stopping.JOB_TYPE === 'stop' && exited.COMMAND === 'ExecStart' && exited.EXIT_CODE === 'killed' && exited.EXIT_STATUS === '9'
      && final.UNIT_RESULT === 'signal' && stopped.JOB_TYPE === 'stop' && stopped.JOB_RESULT === 'done')
    requireCrash(uint(origStarted.__REALTIME_TIMESTAMP) < uint(starting.__REALTIME_TIMESTAMP)
      && uint(unit.ExecMainStartTimestampMonotonic) <= uint(started.__MONOTONIC_TIMESTAMP)
      && uint(stopping.__MONOTONIC_TIMESTAMP) <= uint(before.monotonic_usec)
      && uint(before.monotonic_usec) < uint(exited.__MONOTONIC_TIMESTAMP)
      && uint(stopped.__MONOTONIC_TIMESTAMP) < uint(after.monotonic_usec)
      && uint(after.monotonic_usec) <= uint(evidence.journal_observed_monotonic_usec))
    const members = records(obj(before.hierarchy).nodes).flatMap(node => records(node.members))
    const ticks = uint(evidence.clock_ticks_per_second)
    const main = members.find(member => member.pid === Number(unit.MainPID))
    requireCrash(main)
    const firstTick = uint(main.start_ticks)
    const upperTick = Math.floor(uint(started.__MONOTONIC_TIMESTAMP) * ticks / 1_000_000) + ticks
    requireCrash(firstTick <= upperTick && members.every(member => uint(member.start_ticks) >= firstTick))
    verifyStoppedCommandScope({ observed_at: before.observed_at, unit: before.unit, processes: members },
      { observed_at: after.observed_at, unit: after.unit, processes: [] }, scope)
    return { basis: 'original_service_crash_and_maintenance_scope_closed', original_invocation: original,
      maintenance_invocation: maintenance, original_boot_id: originalBoot, source_gap_observed_by: 'kernel_boot_change',
      original_closed_by: new Date(Math.floor(uint(starting.__REALTIME_TIMESTAMP) / 1000)).toISOString(),
      observed_at: after.observed_at, boot_id: before.boot_id, release_sha: originalRelease, evidence_sha256: participantDigest(evidence) }
  }
  if (evidence.source_gap === undefined) {
    requireCrash(evidence.original_events === undefined)
    const originalRelease = text(evidence.original_release_sha)
    const maintenanceReleaseDir = text(evidence.maintenance_release_working_directory)
    const releaseMatch = /^\/opt\/vector-mosaic\/(?:rh-mission|bsd-live-staging)\/releases\/([a-f0-9]{40})$/.exec(maintenanceReleaseDir)
    requireCrash(/^[a-f0-9]{40}$/.test(originalRelease) && releaseMatch && releaseMatch[1] === originalRelease
      && unit.KillMode === 'mixed' && unit.Delegate === 'no')
    const events = records(evidence.manager_events)
    const expected = [MAIN_EXIT, FAILED, STARTING, STARTED, STOPPING, MAIN_EXIT, FAILED, STOPPED]
    requireCrash(events.length === expected.length)
    let previous = 0
    for (let i = 0; i < events.length; i++) {
      const event = events[i]!, stamp = uint(event.__MONOTONIC_TIMESTAMP)
      requireCrash(stamp >= previous && event.MESSAGE_ID === expected[i] && event.INVOCATION_ID === (i < 2 ? original : maintenance)
        && event._PID === '1' && event.UNIT === UNIT && event._MACHINE_ID === machine && event._BOOT_ID === boot)
      uint(event.__REALTIME_TIMESTAMP)
      previous = stamp
    }
    const [crash, failed, starting, started, stopping, exited, final, stopped] = events as [
      JsonObject, JsonObject, JsonObject, JsonObject, JsonObject, JsonObject, JsonObject, JsonObject,
    ]
    requireCrash(crash.COMMAND === 'ExecStart' && crash.EXIT_CODE === 'killed' && crash.EXIT_STATUS === '9'
      && failed.UNIT_RESULT === 'signal'
      && starting.JOB_TYPE === 'start' && started.JOB_TYPE === 'start' && started.JOB_RESULT === 'done'
      && stopping.JOB_TYPE === 'stop' && exited.COMMAND === 'ExecStart' && exited.EXIT_CODE === 'killed' && exited.EXIT_STATUS === '9'
      && final.UNIT_RESULT === 'signal' && stopped.JOB_TYPE === 'stop' && stopped.JOB_RESULT === 'done')
    requireCrash(uint(failed.__MONOTONIC_TIMESTAMP) < uint(starting.__MONOTONIC_TIMESTAMP)
      && uint(failed.__MONOTONIC_TIMESTAMP) < uint(unit.ExecMainStartTimestampMonotonic)
      && uint(unit.ExecMainStartTimestampMonotonic) <= uint(started.__MONOTONIC_TIMESTAMP)
      && uint(stopping.__MONOTONIC_TIMESTAMP) <= uint(before.monotonic_usec)
      && uint(before.monotonic_usec) < uint(exited.__MONOTONIC_TIMESTAMP)
      && uint(stopped.__MONOTONIC_TIMESTAMP) < uint(after.monotonic_usec)
      && uint(after.monotonic_usec) <= uint(evidence.journal_observed_monotonic_usec))
    const members = records(obj(before.hierarchy).nodes).flatMap(node => records(node.members))
    const ticks = uint(evidence.clock_ticks_per_second)
    const main = members.find(member => member.pid === Number(unit.MainPID))
    requireCrash(main)
    const firstTick = uint(main.start_ticks)
    const lowerTick = Math.floor(uint(failed.__MONOTONIC_TIMESTAMP) * ticks / 1_000_000)
    const upperTick = Math.floor(uint(started.__MONOTONIC_TIMESTAMP) * ticks / 1_000_000)
    requireCrash(firstTick >= lowerTick && firstTick <= upperTick && members.every(member => uint(member.start_ticks) >= firstTick))
    verifyStoppedCommandScope({ observed_at: before.observed_at, unit: before.unit, processes: members },
      { observed_at: after.observed_at, unit: after.unit, processes: [] }, scope)
    return { basis: 'original_service_crash_and_maintenance_scope_closed', original_invocation: original,
      maintenance_invocation: maintenance, source_gap_observed_by: 'systemd_signal_kill_journal',
      original_closed_by: new Date(Math.floor(uint(failed.__REALTIME_TIMESTAMP) / 1000)).toISOString(),
      observed_at: after.observed_at, boot_id: before.boot_id, release_sha: originalRelease, evidence_sha256: participantDigest(evidence) }
  }
  requireCrash(evidence.original_release_sha === undefined && evidence.original_events === undefined)
  const gap = retainedGap(evidence), events = records(evidence.manager_events)
  const abortExpected = [MAIN_EXIT, FAILED, STARTING, STARTED, STOPPING, MAIN_EXIT, FAILED, STOPPED]
  const forcedStopExpected = [MAIN_EXIT, FAILED, STOPPED, STARTING, STARTED, STOPPING, MAIN_EXIT, FAILED, STOPPED]
  const forcedStop = events.length === forcedStopExpected.length
  const expected = forcedStop ? forcedStopExpected : abortExpected
  const originalCount = forcedStop ? 3 : 2
  requireCrash(events.length === expected.length)
  let previous = 0
  for (let i = 0; i < events.length; i++) {
    const event = events[i]!, stamp = uint(event.__MONOTONIC_TIMESTAMP)
    requireCrash(stamp >= previous && event.MESSAGE_ID === expected[i] && event.INVOCATION_ID === (i < originalCount ? original : maintenance)
      && event._PID === '1' && event.UNIT === UNIT && event._MACHINE_ID === machine && event._BOOT_ID === boot)
    uint(event.__REALTIME_TIMESTAMP)
    previous = stamp
  }
  let origEnd: JsonObject
  if (forcedStop) {
    const [crash, failed, origStopped] = events as [JsonObject, JsonObject, JsonObject]
    requireCrash(gap.monotonic !== undefined
      && crash.COMMAND === 'ExecStart' && crash.EXIT_CODE === 'killed' && crash.EXIT_STATUS === '9'
      && failed.UNIT_RESULT === 'signal' && origStopped.JOB_TYPE === 'stop' && origStopped.JOB_RESULT === 'done')
    origEnd = origStopped
  } else {
    const [crash, failed] = events as [JsonObject, JsonObject]
    requireCrash(crash.COMMAND === 'ExecStart' && crash.EXIT_CODE === 'dumped' && crash.EXIT_STATUS === '6' && failed.UNIT_RESULT === 'core-dump')
    origEnd = failed
  }
  const [starting, started, stopping, exited, final, stopped] = events.slice(originalCount) as [JsonObject,JsonObject,JsonObject,JsonObject,JsonObject,JsonObject]
  requireCrash(starting.JOB_TYPE === 'start' && started.JOB_TYPE === 'start' && started.JOB_RESULT === 'done'
    && stopping.JOB_TYPE === 'stop' && stopped.JOB_TYPE === 'stop' && stopped.JOB_RESULT === 'done'
    && exited.COMMAND === 'ExecStart' && exited.EXIT_CODE === 'killed' && exited.EXIT_STATUS === '9' && final.UNIT_RESULT === 'signal')
  requireCrash(uint(origEnd.__REALTIME_TIMESTAMP) / 1000 < gap.first && gap.last < uint(starting.__REALTIME_TIMESTAMP) / 1000
    && (gap.monotonic === undefined || (uint(origEnd.__MONOTONIC_TIMESTAMP) < gap.monotonic && gap.monotonic < uint(starting.__MONOTONIC_TIMESTAMP)))
    && uint(origEnd.__MONOTONIC_TIMESTAMP) < uint(unit.ExecMainStartTimestampMonotonic)
    && (gap.monotonic === undefined || gap.monotonic < uint(unit.ExecMainStartTimestampMonotonic))
    && uint(unit.ExecMainStartTimestampMonotonic) <= uint(started.__MONOTONIC_TIMESTAMP)
    && uint(stopping.__MONOTONIC_TIMESTAMP) <= uint(before.monotonic_usec)
    && uint(before.monotonic_usec) < uint(exited.__MONOTONIC_TIMESTAMP)
    && uint(stopped.__MONOTONIC_TIMESTAMP) < uint(after.monotonic_usec)
    && uint(after.monotonic_usec) <= uint(evidence.journal_observed_monotonic_usec))
  const members = records(obj(before.hierarchy).nodes).flatMap(node => records(node.members))
  const ticks = uint(evidence.clock_ticks_per_second)
  const main = members.find(member => member.pid === Number(unit.MainPID))
  requireCrash(main)
  // The kernel creates the child before PID1 records ExecMainStart; journal
  // reception of the "starting" message can also follow the actual fork.
  // The manager still owns the same MainPID at the frozen census. Bound the
  // birth by the actual previous closure and by the successful startup.
  const firstTick = uint(main.start_ticks)
  const lowerTick = Math.floor((gap.monotonic ?? uint(origEnd.__MONOTONIC_TIMESTAMP)) * ticks / 1_000_000)
  const upperTick = Math.floor(uint(started.__MONOTONIC_TIMESTAMP) * ticks / 1_000_000)
  requireCrash(firstTick >= lowerTick && firstTick <= upperTick && members.every(member => uint(member.start_ticks) >= firstTick))
  // This capture's /proc PID/start pairs and kernel populated bit are collected
  // together. The ordinary closure verifier verifies the whole group and both
  // original systemd bindings; no missing individual command fact is promoted.
  verifyStoppedCommandScope({ observed_at: before.observed_at, unit: before.unit, processes: members },
    { observed_at: after.observed_at, unit: after.unit, processes: [] },scope)
  return { basis: 'original_service_crash_and_maintenance_scope_closed', original_invocation: original,
    maintenance_invocation: maintenance, source_gap_observed_by: gap.turn, original_closed_by: new Date(gap.last).toISOString(),
    observed_at: after.observed_at, boot_id: before.boot_id, release_sha: gap.release, evidence_sha256: participantDigest(evidence) }
}

/** The caller holds the stopped lease. Retained historical replay uses the
 * verifier above instead, so it never queries a subsequently running service. */
export async function requireCurrentStoppedCrashScope(evidence: JsonObject): Promise<void> {
  await requireCurrentStoppedCommandScope(maintenanceScope(evidence))
  const liveBoot = (await fs.readFile('/proc/sys/kernel/random/boot_id', 'utf8')).trim().replaceAll('-', '')
  const liveMachine = (await fs.readFile('/etc/machine-id', 'utf8')).trim()
  requireCrash(evidence.boot_id === liveBoot && evidence.machine_id === liveMachine
    && (evidence.original_boot_id === undefined || evidence.original_boot_id !== liveBoot))
}
