import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate as defer } from 'node:timers/promises'
import { CodexAppServerBoundary, type ManagedParticipantState } from '../../../packages/codex-thread-core/dist/index.js'
import type { JsonObject } from './mission-bridge.js'
import type { CalculationRecord } from './participant-calculations.js'
import { ParticipantResearchHealth, type ResearchHealthOwners } from './participant-research-health.js'
import type { ParticipantExecutionRecord } from './participant-state.js'

const service = '/system.slice/vector-mosaic-rh-mission.service'
const leader = process.pid + 1000
const linux = { skip: process.platform !== 'linux' || process.arch !== 'x64' }
const privateText = 'private-text-never-in-health'
const helper = { threadId: 'child', parentThreadId: 'root', custodyId: 'child-session' }
const grandchild = { threadId: 'grandchild', parentThreadId: 'child', custodyId: 'grandchild-session' }
const helpers = [helper, grandchild]
const observedAt = '2026-12-30T00:00:00.000Z'

function command(itemId: string) {
  return { itemId, processId: 'opaque-handle-' + itemId, turnId: 'turn', status: 'inProgress', exitCode: null,
    descendantStatus: 'unestablished', command: privateText, cwd: privateText, output: privateText }
}

function family(executionId = 'e', items = ['ordinary'], children = 0, override: JsonObject = {}): ManagedParticipantState {
  const common = { executionId, freshness: 'fresh', lifecycle: 'active', mode: 'turn', observedAt,
    commandCoverage: 'connection_lifetime', latestTurn: { text: privateText }, commands: [command('history-only')] }
  const members = helpers.slice(0, children)
  return { ...common, threadId: 'root', observedRunningCommands: items.map(command),
    control: { executionId, custodyId: 'root-session', helpersCoverage: 'current_family_incarnation', helperMembers: members },
    internalHelpers: members.map(m => ({ ...common, threadId: m.threadId, internalHelperParentThreadId: m.parentThreadId,
      control: { executionId, custodyId: m.custodyId }, observedRunningCommands: [command(m.threadId)] })),
    ...override } as unknown as ManagedParticipantState
}

function execution(executionId = 'e', role: ParticipantExecutionRecord['role'] = 'researcher'): ParticipantExecutionRecord {
  return { participantId: 'p-' + executionId, executionId, role, assignmentId: 'a-' + executionId,
    nativeThreadId: 'root', nativeCustodyId: 'root-session', closedNativeCustodies: {}, phase: 'running',
    nativeHelpers: Object.fromEntries(helpers.map(m => [m.threadId, { nativeThreadId: m.threadId,
      parentThreadId: m.parentThreadId, nativeCustodyId: m.custodyId, closedNativeCustodies: {} }])),
    request: { objective: privateText }, workspaceRoot: privateText } as unknown as ParticipantExecutionRecord
}

function stat(pid: number, parent: number, pages = 1, ticks = 0, start = 1) {
  const fields = Array<string>(22).fill('0')
  fields[0] = 'R'
  fields[1] = String(parent)
  fields[11] = String(ticks)
  fields[19] = String(start)
  fields[21] = String(pages)
  return pid + ' (' + privateText + ' ) alias\nname) ' + fields.join(' ')
}

function setup(record = execution()) {
  const files = new Map<number, string>([
    [process.pid, stat(process.pid, 1, 1000)],
    [leader, stat(leader, process.pid, 2, 10, 2)],
    [leader + 1, stat(leader + 1, leader, 3, 20, 3)],
    [leader + 2, stat(leader + 2, leader + 1, 5, 30, 4)],
    [leader + 3, stat(leader + 3, process.pid, 9999)],
  ])
  const paths: string[] = []
  const lookups: string[] = []
  const source = {
    ms: 0, total: 1000, group: service, pressureCalls: 0,
    now() { return source.ms },
    async pressure(): Promise<JsonObject> {
      source.pressureCalls++
      return { state: 'observed', availableBytes: 123456, fullStallPercent10s: 0.5,
        contention: { cpuSomePercent10s: 7, ioSomePercent10s: 0, memorySomePercent10s: 1 } }
    },
    async read(path: string) {
      paths.push(path)
      if (path === '/proc/self/cgroup') return '0::' + source.group + '\n'
      if (path === '/sys/fs/cgroup' + service + '/cgroup.procs') return [...files.keys()].join('\n')
      if (path === '/proc/stat') return 'cpu ' + source.total + ' 0 0 0 0 0 0 0 0 0\ncpu0 1\ncpu1 1\n'
      const row = files.get(Number(/^\/proc\/(\d+)\/stat$/.exec(path)?.[1]))
      if (!row) throw new Error(privateText)
      return row
    },
  }
  const records = new Map([[record.executionId, record]])
  const pids = new Map([[record.executionId, leader]])
  const owners: ResearchHealthOwners = {
    execution: id => records.get(id) ?? null,
    familyPid: id => pids.get(id) ?? null,
    memberCommands: async (binding, custody, commands) => {
      lookups.push(binding.executionId + '/' + binding.nativeThreadId + '/' + custody)
      return new Map(commands.map(c => [c.itemId, { record: null, issue: null }]))
    },
  }
  return { source, owners, files, paths, lookups, records, pids, health: new ParticipantResearchHealth(source) }
}

test('resource anchor belongs only to the ready live App Server', () => {
  const child = { pid: leader, exitCode: null, signalCode: null }
  const read = (values: JsonObject) => CodexAppServerBoundary.prototype.researchFamilyPid.call({
    ready: true, stopped: false, childClosed: false, child, ...values } as unknown as CodexAppServerBoundary)
  assert.equal(read({}), leader)
  for (const state of [{ ready: false }, { stopped: true }, { childClosed: true }, { child: null },
    { child: { ...child, exitCode: 0 } }, { child: { ...child, signalCode: 'SIGTERM' } }]) {
    assert.equal(read(state), null)
  }
})

test('only Host-unit family descendants count, CPU needs surviving identities on two frames', linux, async () => {
  const { source, health, owners, files, paths, lookups } = setup()
  files.set(leader + 4, stat(leader + 4, leader, 3000, 0, 1)) // Older than its apparent parent.
  files.set(leader + 5, stat(leader + 5, leader + 5, 3000)) // Cyclic sample.
  health.observe(family())
  assert.equal(health.summary(owners).state, 'collecting')
  assert.deepEqual([source.pressureCalls, paths.length, lookups.length], [0, 0, 0])
  const [first, parallel] = await Promise.all([health.read(owners), health.read(owners)])
  assert.deepEqual(first, parallel)
  assert.equal(first.state, 'observed')
  assert.equal(source.pressureCalls, 1)
  assert.deepEqual((first.selected_commands as JsonObject[])[0]!.inspect_assignment, {
    tool: 'rh_mission_inspect', arguments: { operation: 'organization', target: { kind: 'assignment', id: 'a-e' } },
  })
  assert.match(JSON.stringify(first.meaning), /research_coverage/)
  assert.deepEqual(first.family_totals, { processes: 3, summed_rss_bytes: 40960, cpu_families: 0, observed_vcpus: null })
  assert.deepEqual(first.major_families, [{ participant_id: 'p-e', execution_id: 'e', assignment_id: 'a-e',
    commands: 1, processes: 3, largest_process_rss_bytes: 20480, summed_rss_bytes: 40960, observed_vcpus: null }])
  source.ms += 10_000
  source.total += 2000
  files.set(leader, stat(leader, process.pid, 2, 260, 2))
  files.set(leader + 1, stat(leader + 1, leader, 3, 520, 3))
  files.set(leader + 2, stat(leader + 2, leader + 1, 5, 10_000, 10)) // Reused PID.
  health.observe(family())
  const second = await health.read(owners)
  assert.equal(second.cpu_window_ms, 10_000)
  assert.deepEqual(second.family_totals, { processes: 3, summed_rss_bytes: 40960, cpu_families: 1, observed_vcpus: 0.75 })
  const summary = health.summary(owners)
  assert.deepEqual(summary.highest_observed_family_cpu, { participant_id: 'p-e', vcpus: 0.75 })
  assert.deepEqual(summary.largest_process_by_family, { participant_id: 'p-e', rss_bytes: 20480 })
  assert.equal(summary.guest_available_bytes, 123456)
  assert.equal(summary.guest_full_stall_percent_10s, 0.5)
  assert.equal(source.pressureCalls, 2)
  assert.deepEqual(lookups, ['e/root/root-session'])
  assert.ok(paths.every(p => p === '/proc/self/cgroup' || p === '/proc/stat' || p === '/sys/fs/cgroup' + service + '/cgroup.procs'
    || /^\/proc\/\d+\/stat$/.test(p)))
  assert.doesNotMatch(JSON.stringify([first, second, summary]), /private-text|opaque-handle|history-only|interrupt|process_id|cmdline/)
  source.ms += 10_000
  source.total += 2000
  files.set(leader, stat(leader, process.pid, 2, 400, 11))
  assert.equal(health.summary(owners).refreshing, true)
  assert.equal(((await health.read(owners)).family_totals as JsonObject).observed_vcpus, null)
})

test('exact Role1 and private helper lineage, ordinary and managed read selectors, uncertain registration stays unknown', async () => {
  const { health, owners } = setup(execution('e', 'role1'))
  const seen: string[] = []
  owners.memberCommands = async (member, custody, targets) => {
    seen.push(member.nativeThreadId + '/' + custody)
    return new Map(targets.map(t => [t.itemId, {
      record: t.itemId === 'ordinary' ? null : { plan: { calculationId: 'calc-' + t.itemId, command: privateText } } as unknown as CalculationRecord,
      issue: t.itemId === 'child' ? 'calculation_registration_scope_uncertain'
        : t.itemId === 'grandchild' ? 'calculation_shared_work_requires_direction' : null,
    }]))
  }
  health.observe(family('e', ['ordinary'], 2))
  const result = await health.read(owners)
  assert.equal(result.state, 'partial')
  assert.deepEqual(seen, ['root/root-session', 'child/child-session', 'grandchild/grandchild-session'])
  assert.deepEqual(result.commands, { positively_observed: 3, ordinary: 1, managed: 1, unclassified: 1, observed_over_10m: 0 })
  const rows = result.selected_commands as JsonObject[]
  assert.ok(rows.every(r => r.inspect_assignment === undefined), 'a Role1 command has no research assignment')
  assert.deepEqual(rows.map(r => [r.member, r.item_id, r.kind]), [
    ['root', 'ordinary', 'ordinary'], ['helper', 'child', 'unclassified'], ['helper', 'grandchild', 'managed']])
  assert.deepEqual(rows[0]!.inspect, { tool: 'rh_mission_calculation',
    arguments: { action: 'list', execution_id: 'e', native_thread_id: 'root', custody_id: 'root-session' } })
  assert.deepEqual(rows[2]!.inspect, { tool: 'rh_mission_calculation',
    arguments: { action: 'read', execution_id: 'e', calculation_id: 'calc-grandchild' } })
  assert.doesNotMatch(JSON.stringify(result), /private-text|opaque-handle|history-only|calc-child|interrupt|process_id/)
})

test('out-of-scope roles, wrong execution, closed custody and retired work never trigger inspection', async () => {
  for (const invalid of [{ role: 'admission_reviewer' }, { role: 'admitter' }, { role: 'helper' }, { executionId: 'other' },
    { nativeThreadId: 'other' }, { nativeCustodyId: 'other' }, { closedNativeCustodies: { 'root-session': {} } },
    { phase: 'retired' }, { phase: 'completed' }]) {
    const { owners, health, records, lookups, paths } = setup()
    Object.assign(records.get('e')!, invalid)
    health.observe(family())
    const result = await health.read(owners)
    assert.equal(result.sampled_families, 0)
    assert.deepEqual(result.selected_commands, [])
    assert.deepEqual([lookups.length, paths.length], [0, 0])
  }
})

test('helper decisions require both native membership and retained custody at each allowed depth', async () => {
  const { health, owners, lookups, source, records } = setup()
  health.observe(family('e', [], 2))
  let result = await health.read(owners)
  assert.equal(result.command_censuses_complete, 0)
  assert.deepEqual(lookups, ['e/child/child-session']) // A researcher may not own a second generation.
  assert.equal((result.selected_commands as JsonObject[]).length, 1)
  records.set('e', execution('e', 'role1'))
  records.get('e')!.nativeHelpers!.child!.nativeCustodyId = 'new-session'
  source.ms += 10_000
  result = await health.read(owners)
  assert.deepEqual(result.selected_commands, [])
  assert.equal(result.command_censuses_complete, 0)
  records.get('e')!.nativeHelpers = {}
  source.ms += 10_000
  result = await health.read(owners)
  assert.deepEqual(result.selected_commands, [])
  records.set('e', execution('e', 'role1'))
  source.ms += 10_000
  health.observe(family('e', [], 2, { control: { executionId: 'e', custodyId: 'root-session',
    helpersCoverage: 'current_family_incarnation', helperMembers: [{ ...helper, closed: true }, grandchild] } }))
  result = await health.read(owners)
  assert.deepEqual(result.selected_commands, [])
  assert.deepEqual(lookups, ['e/child/child-session'])
})

test('stale or uncertain native observations cannot promote stored command history or an exit to live activity', async () => {
  for (const changes of [{ freshness: 'partial' }, { freshness: 'cached' }, { lifecycle: 'suspended' },
    { commandCoverage: 'recovered_partial' }, { observedRunningCommands: [{ ...command('exited'), exitCode: 0 }] },
    { observedRunningCommands: [{ ...command('closed'), descendantStatus: 'settled' }] }]) {
    const { health, owners, lookups } = setup()
    health.observe(family('e', ['ordinary'], 0, changes))
    const result = await health.read(owners)
    assert.equal(result.command_censuses_complete, 0)
    assert.deepEqual(result.selected_commands, [])
    assert.deepEqual(lookups, [])
  }
  const { health, owners, source } = setup()
  health.observe(family())
  source.ms += 600_000
  health.observe(family())
  const result = await health.read(owners)
  assert.equal((result.commands as JsonObject).observed_over_10m, 1)
  source.ms += 90_001
  const expired = await health.read(owners)
  assert.equal(expired.expired_censuses, 1)
  assert.equal(expired.command_censuses_complete, 0)
  assert.deepEqual(expired.selected_commands, [])
  health.forget('e')
  assert.equal(health.summary(owners).state, 'collecting')
  assert.equal((await health.read(owners)).sampled_families, 0)
})

test('incomplete kernel reads, guest failure and registration errors leave independent evidence intact', linux, async () => {
  const { health, owners, source, files } = setup()
  source.pressure = async () => { throw new Error(privateText) }
  owners.memberCommands = async () => { throw new Error(privateText) }
  files.set(leader + 1, '')
  files.set(leader + 3, 'not a valid stat')
  health.observe(family())
  const result = await health.read(owners)
  assert.equal(result.state, 'partial')
  assert.deepEqual(result.guest, { state: 'unavailable' })
  assert.equal(result.missed_service_processes, 2)
  assert.equal((result.family_totals as JsonObject).processes, 1)
  assert.equal((result.commands as JsonObject).unclassified, 1)
  assert.equal((result.commands as JsonObject).ordinary, 0)
  assert.doesNotMatch(JSON.stringify(result), /private-text/)
})

test('no broad process fallback, duplicate family anchor or misleading zero when ancestry is unconfirmed', linux, async () => {
  const { health, owners, source, paths, pids, records, files } = setup()
  source.group = '/user.slice/private.service'
  health.observe(family())
  let result = await health.read(owners)
  assert.equal(result.state, 'partial')
  assert.deepEqual(paths, ['/proc/self/cgroup'])
  assert.equal((result.family_totals as JsonObject).processes, null)
  source.group = service
  source.ms += 10_000
  pids.set('other', leader)
  records.set('other', execution('other', 'executive'))
  health.observe(family('other', []))
  result = await health.read(owners)
  assert.equal(result.sampled_families, 2)
  assert.equal(result.process_families, 0)
  assert.deepEqual(paths, ['/proc/self/cgroup'])
  health.forget('other')
  files.set(leader, stat(leader, 1))
  result = await health.read(owners)
  assert.equal(result.process_families, 0)
  assert.equal((result.family_totals as JsonObject).summed_rss_bytes, null)
})

test('read is bounded even during an unresolved kernel sample and rechecks PID and helper binding before delivery', linux, async () => {
  const { health, owners, source, records, pids } = setup()
  health.observe(family('e', [], 1))
  const before = await health.read(owners)
  assert.equal(before.process_families, 1)
  source.ms += 31_000
  let finish!: (result: JsonObject) => void
  const blocked = new Promise<JsonObject>(resolve => { finish = resolve })
  let requests = 0
  source.pressure = () => { requests++; return blocked }
  const immediate = health.summary(owners)
  assert.equal(immediate.stale, true)
  assert.equal(immediate.refreshing, true)
  assert.equal(requests, 0)
  await defer()
  assert.equal(requests, 1)
  // The Host's timeout is unreferenced. This watchdog stands in for the running event loop.
  const watchdog = setTimeout(() => finish({ state: 'unavailable' }), 3000)
  try {
    const stale = await health.read(owners)
    assert.equal(stale.stale, true)
    assert.equal(stale.refreshing, true)
    assert.equal(stale.age_ms, 31_000)
    assert.equal(requests, 1)
    pids.set('e', leader + 3)
    records.get('e')!.nativeHelpers!.child!.parentThreadId = 'other'
  } finally {
    clearTimeout(watchdog)
    finish({ state: 'observed' })
  }
  await defer()
  const next = await health.read(owners)
  assert.equal(next.stale, false)
  assert.equal(next.process_families, 0)
  assert.deepEqual(next.selected_commands, [])
})

test('registration is independent of worker observation and sampler, with only one lookup per unresolved command', async () => {
  const { health, owners, source } = setup()
  let polls = 0
  let release!: () => void
  const pending = new Promise<void>(resolve => { release = resolve })
  owners.memberCommands = async () => {
    polls++
    await pending
    return new Map([['ordinary', { record: null, issue: null }]])
  }
  health.observe(family())
  assert.equal(polls, 0)
  const first = await health.read(owners)
  assert.equal((first.commands as JsonObject).unclassified, 1)
  assert.equal(first.refreshing, false)
  source.ms += 10_000
  health.observe(family())
  assert.equal(((await health.read(owners)).commands as JsonObject).unclassified, 1)
  assert.equal(polls, 1)
  release()
  await defer()
  source.ms += 10_000
  assert.equal(((await health.read(owners)).commands as JsonObject).ordinary, 1)
  assert.equal(polls, 1)
})
