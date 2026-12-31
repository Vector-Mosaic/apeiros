import assert from 'node:assert/strict'
import test from 'node:test'
import {
  continuationGuidance, continuationPrompt, responsibilityGoal, type ContinuingRole,
} from './participant-continuation-guidance.js'

const roles = ['role1', 'executive', 'researcher'] as const satisfies readonly ContinuingRole[]

test('both continuing modes use the current scientific responsibility without freezing a project or question', () => {
  const duties = {
    role1: /Direct the Mission.*entrust sustained research/,
    executive: /investigation under its current mandate.*resolve local questions.*changes of wider scope to Role1/,
    researcher: /current assignment.*bounded question/,
  }
  for (const role of roles) {
    const objective = responsibilityGoal(role)
    assert.match(objective, duties[role])
    assert.match(objective, /current directions.*pauses, transfers and withdrawal/)
    assert.doesNotMatch(objective, /rh_mission_|"finish"|"wait"|Apeiros/)
    assert.ok(continuationGuidance(role).includes(objective))
    assert.doesNotMatch(continuationGuidance(role), /\b(?:Collatz|BSD1?|RH)\b|\bnative Goal\b/i)
  }
})

test('ordinary replies continue and a blocked line leaves every role free to pursue independent work', () => {
  for (const role of roles) {
    const policy = continuationGuidance(role)
    assert.match(policy, /Helpers .*cannot use this control/)
    assert.match(policy, /continues active work after an ordinary reply/)
    assert.match(policy, /No routine report, poll or continuation call/)
    assert.match(policy, /Earlier prompts cannot override a revised mandate/)
    assert.match(policy, /rh_mission_organization.*operation:"continuation".*"status".*"continue"/)
    assert.doesNotMatch(policy, /\bwait\b|\bwaiting\b|"finish"|input:\{action,reason\}/i)
    assert.match(policy, /Both take no reason.*changes an assignment, scientific standing or hold/)
    assert.match(policy, /paused line of inquiry affects only work that depends on it.*earlier instruction to go idle.*Respect actual holds, resource limits.*independent openings/)
    assert.match(policy, /invent new methods.*before you can promise a proof.*Check feasibility/)
    assert.match(policy, /direct helpers.*parallel.*Reconsider new parallel work.*After interruptions check actual outcomes/)
    assert.match(policy, /idle helper use followup_task.*send_message queues mail without starting an idle helper/)
    if (role === 'researcher') {
      assert.match(policy, /Only Role1 can end your service or replace you/)
      assert.match(policy, /exhausted.*convey.*direction once/)
      assert.match(policy, /Start independent work immediately.*original question is settled.*explore without prior approval/)
      assert.match(policy, /Avoid repeated checks, unchanged reports/)
    } else if (role === 'executive') {
      assert.match(policy, /research_coverage.*focus:\{view:"supervision"\}.*Make local decisions yourself.*stopped holder/)
    } else {
      assert.match(policy, /research_coverage"\}\}.*wider coverage.*view:"supervision",responsibility_id:.*one team/)
    }
  }
})

test('leaders stay on duty when their team or a particular approach cannot progress', () => {
  for (const role of ['role1', 'executive'] as const) {
    const policy = continuationGuidance(role)
    assert.match(policy, /Leadership stays on duty.*preserve its exact limit.*whose work actually depends/)
    assert.match(policy, /Act on your own mathematical judgment.*Deploy available people and resources.*repeated checks/)
  }
})

test('local decisions, strategic direction and open escalation survive a change of supervisor', () => {
  const top = continuationGuidance('role1')
  const lead = continuationGuidance('executive')
  assert.match(top, /Mission-wide Strategy continuously.*no direct researchers.*original arguments.*people and computation.*formal cases/)
  assert.match(top, /local decisions to each executive.*independent openings/)
  assert.match(top, /refreshed overview.*original contributions directly.*outside incoming reports.*lag and omissions/)
  assert.match(top, /orient.*mission_observation\.science.*mission_observation\.operations/)
  assert.match(top, /across all teams.*research_decisions.*view:"changes",since:N.*cut you examined.*empty pages.*selection:row\.read/)
  assert.doesNotMatch(top, /close exhausted work|Go directly to Role1|your own active researcher assignments/)
  assert.match(top, /Continuously integrate.*all teams.*direct strategic helpers.*scientific_queries/)
  assert.match(top, /alone decide.*retirement and replacement.*grounds yourself.*executive recommendations/)
  assert.match(lead, /strategy and staffing.*each return.*inherited work.*without a second signoff.*close exhausted lines.*reasoned recommendation.*Only Role1 can end or replace a researcher/)
  for (const policy of [top, lead]) {
    assert.match(policy, /automatic supervision.*distributes ordinary active research.*Leave team sizes and routine placement to the system/)
    assert.doesNotMatch(policy, /Balance teams|direct exceptions|transfer_supervision|additional_assignments/)
  }
  assert.match(continuationGuidance('researcher'), /current supervisor.*local_supervision\.target.*specific outstanding commitments/)
  for (const role of roles) assert.match(continuationGuidance(role), /affected people directly across teams/)
  for (const role of ['researcher', 'executive'] as const) {
    assert.match(continuationGuidance(role), /routine copies to Role1.*wider scientific consequences.*serious dissent.*urgent risks.*required alerts.*veto an objection/)
  }
})

test('each turn identifies its actor and occasion without injecting a second policy or a mathematical direction', () => {
  const actors = { role1: 'Role1', executive: 'Investigation executive', researcher: 'Researcher' }
  type Event = Parameters<typeof continuationPrompt>[1]
  const occasions = {
    opening: /current mandate/,
    next: /current work/,
    interrupted: /interrupted work.*confirmed outcome/,
    quota: /capacity interruption.*affected operations/,
    incomplete: /unfinished.*confirmed results/,
    retry: /uncertain outcomes before retrying/,
    transition: /current instructions.*prior results/,
    revision: /current direction.*superseded instructions/,
  } satisfies Record<Event, RegExp>
  for (const role of roles) {
    for (const event of Object.keys(occasions) as Event[]) {
      const turn = continuationPrompt(role, event)
      assert.ok(turn.startsWith(actors[role]))
      assert.match(turn, occasions[event])
      assert.doesNotMatch(turn, /\n|\b(?:Collatz|BSD1?|RH|Goal|Apeiros)\b/i)
      assert.doesNotMatch(turn, /direct helpers|rh_mission_organization|wait with|finish"/)
      if (event === 'next') assert.equal(turn, `${actors[role]} — Carry your current work forward where it can make a difference.`)
      assert.ok(!turn.includes(responsibilityGoal(role)))
    }
  }
})
