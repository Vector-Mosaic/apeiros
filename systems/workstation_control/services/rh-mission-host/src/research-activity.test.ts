import assert from 'node:assert/strict'
import test from 'node:test'
import { ToolActivity } from './participant-timing.js'
import { ActivityTrend, compareActivity, ResearchActivity } from './research-activity.js'

test('observations separate roots, distinct helper families, partial intervals, retries and compactions', () => {
  const a = new ResearchActivity(123)
  const first = { root: 'root-private', thread: 'root-private', turn: 'turn-private', compaction: false,
    outcome: 'ok', output: 3, reasoning: 0, reported: 1, attempt: 1, role: 'role1', queuedMs: 0 }
  const two = { ...first, thread: 'child-private' }
  a.record(124, first)
  a.record(125, two)
  a.record(126, { ...first, turn: 'two', compaction: true })
  a.record(127, { ...two, thread: 'different', outcome: 'overload', queuedMs: 50 })
  a.record(128, { ...two, attempt: 2, thread: 'another', outcome: 'cancel' })
  a.record(5200, { ...first, reported: 0, output: 0 })
  a.record(5300, { ...two, reasoning: 1 })
  a.record(5600, { ...two, root: 'other', thread: 'child2' })
  const s = a.read(6000)
  assert.equal(s.primary_ok, 2)
  assert.equal(s.helper_ok, 3)
  assert.equal(s.primary_output, 3)
  assert.equal(s.helper_output, 9)
  assert.equal(s.unavailable_usage, 1)
  assert.equal(s.lead_ok, 2)
  assert.equal(s.last_role1_reply_ms_ago, 800)
  assert.equal(s.reasoning_reported, 0)
  assert.equal(s.responding_helpers, 2)
  assert.equal(s.primary_roots, 1)
  assert.equal(s.families_with_helper_replies, 2)
  assert.equal(s.primary_with_helper_replies, 1)
  assert.equal(s.primary_turns, 1)
  assert.equal(s.single_reply_turns_in_window, 0)
  assert.deepEqual([s.retries,s.cancelled,s.errors,s.overloads,s.max_queue_ms,s.failed_helpers,s.compactions], [1,1,1,1,50,1,1])
  assert.equal(s.window_ms, 5877)
  assert.equal(JSON.stringify(a.read(6000)).includes('private'), false)
  assert.equal(a.read(305000).single_reply_turns_in_window, 1)
  assert.equal(a.read(310000).primary_ok, 0)
  assert.equal(a.read(310000).last_role1_reply_ms_ago, null)
})

test('reference tracks helper losses across same-profile windows without drawing conclusions from absent evidence', () => {
  const mission = 'mission.collatz.autonomous.1'
  const ordinary = { window_ms: 300000, primary_roots: 96, primary_ok: 1800, helper_ok: 2200,
    primary_with_helper_replies: 95, primary_output: 1050000, helper_output: 1900000, other_profiles: 0,
    primary_turns: 96, unavailable_usage: 0 }
  const collapsed = { ...ordinary, helper_ok: 12, primary_with_helper_replies: 6, helper_output: 39000 }
  assert.equal(compareActivity(ordinary, mission).comparison, 'within_reference_on_observed_components')
  const severe = compareActivity({ ...collapsed, primary_output: 720000 }, mission)
  assert.equal(severe.comparison, 'joint_decline')
  assert.ok('below_every_reference_output' in severe && severe.below_every_reference_output)
  assert.equal(compareActivity(collapsed, mission).comparison, 'joint_decline')
  assert.equal(compareActivity(collapsed, 'another_mission').comparison, 'different_or_unknown_profile')
  assert.equal(compareActivity({ ...ordinary, other_profiles: 1 }, mission).comparison, 'different_or_unknown_profile')
  assert.equal(compareActivity({ ...collapsed, window_ms: 290000 }, mission).comparison, 'initializing')
  assert.equal(compareActivity({ ...collapsed, primary_ok: 0, helper_ok: 0 }, mission).comparison, 'no_observed_replies')
  assert.equal(compareActivity({ ...ordinary, unavailable_usage: 3 }, mission).output_per_responding_root, null)
  const smaller = compareActivity({ ...ordinary, primary_roots: 49, primary_with_helper_replies: 48 }, mission)
  assert.ok('outside_reference_population' in smaller && smaller.outside_reference_population)
  // Strong surviving roots cannot hide a simultaneous loss of workers and throughput.
  const reduced = compareActivity({ ...ordinary, primary_roots: 40, primary_with_helper_replies: 40,
    primary_ok: 894, helper_ok: 1249, primary_turns: 40 }, mission)
  assert.equal(reduced.comparison, 'aggregate_decline')
  assert.ok('aggregate_decline' in reduced && reduced.aggregate_decline)
  const trend = new ActivityTrend()
  for (let j = 0; j <= 330000; j += 30000) trend.observe(j, j < 60000 ? 'joint_decline' : reduced.comparison, true)
  assert.equal(trend.read(330001, reduced.comparison).sustained_aggregate_decline, true)
  assert.equal(trend.read(330001, reduced.comparison).sustained_joint_decline, false)
  assert.equal(trend.read(395000, reduced.comparison).sustained_aggregate_decline, false)
  trend.observe(395000, 'component_decline')
  assert.equal(trend.read(395001, reduced.comparison).sustained_aggregate_decline, false)
})

test('time since submission includes action in progress, with independent partial page and failed method counts', () => {
  let now = 99
  const t = new ToolActivity(() => now)
  const open = t.begin({ tool: 'rh_mission_message', arguments: { mode: 'send' } } as Parameters<typeof t.begin>[0])
  const end = t.begin({ tool: 'rh_mission', arguments: { operation: 'secret' } } as Parameters<typeof t.begin>[0])
  now += 3000
  end(false)
  end(true)
  const page = { mode: 'discover', state: 'present',
    coverage: { all_responded: false, resume: { cursor: 'secret' }, fresh_search_required: ['first'],
      collections: [{ state: 'present', other_method: { state: 'unavailable' } }, { state: 'deferred' }] } }
  const output = { schema_version: 'mathematical_research.participant_research_read_result.v1', mode: 'retrieve' }
  t.discovery({ ...output, result: { mode: 'compare', coverage: { discovery: { mode: 'discover_batch',
    items: [{ result: page }, { result: { mode: 'discover', state: 'none' } }] } } } })
  t.discovery({ ...output, result: { mode: 'history', note: page } })
  const s = t.read()
  assert.equal(s.tool_returns['rh_mission_message.send']?.oldest_ms, 3000)
  assert.equal(s.tool_returns['rh_mission.other']?.failed, 1)
  assert.equal(JSON.stringify(s).includes('secret'), false)
  assert.deepEqual(s.discovery, { pages: 2, present: 1, none: 1, unavailable: 0, deferred: 0,
    other: 0, multiple: 1, partial: 1, resumable: 1, fresh_search_required: 1, unavailable_methods: 1, deferred_methods: 1 })
  now += 310000
  assert.equal(t.read().discovery.pages, 0)
  assert.equal(t.read().tool_returns['rh_mission_message.send']?.oldest_ms, 313000)
  open(true)
  assert.equal(t.read().tool_returns['rh_mission_message.send']?.ok, 1)
})

test('a transient warning or an observation gap cannot be read as sustained decline', () => {
  const t = new ActivityTrend()
  const joint = 'joint_decline'
  for (let n = 0; n <= 300000; n += 30000) t.observe(n, joint)
  assert.equal(t.read(300000, joint).sustained_joint_decline, false)
  t.observe(330000, joint)
  assert.equal(t.read(331000, joint).sustained_joint_decline, true)
  assert.equal(t.read(331001, 'initializing').sustained_joint_decline, false)
  assert.equal(t.read(391000, joint).sustained_joint_decline, false)
  t.observe(392000, joint)
  assert.equal(t.read(392000, joint).joint_decline_observed_ms, 0)
  t.observe(393000, 'component_decline')
  assert.equal(t.read(393000, joint).joint_decline_observed_ms, null)
})
