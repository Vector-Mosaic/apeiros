import assert from 'node:assert/strict'
import test from 'node:test'
import {
  continuationGuidance, continuationPrompt, responsibilityGoal, type ContinuingRole,
} from './participant-continuation-guidance.js'

const roles = ['role1', 'executive', 'researcher'] as const satisfies readonly ContinuingRole[]

test('both continuing modes use the current scientific responsibility without freezing a project or question', () => {
  const duties = {
    role1: /Direct the Mission.*entrust sustained research/,
    executive: /investigation under its current mandate.*changes of scope to Role1/,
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

test('ordinary replies continue without polling and only the root can choose what happens after a clean turn', () => {
  for (const role of roles) {
    const policy = continuationGuidance(role)
    assert.match(policy, /Helpers .*cannot use this control/)
    assert.match(policy, /continues active work after an ordinary reply/)
    assert.match(policy, /No routine report, poll or continuation call/)
    assert.match(policy, /Earlier prompts cannot override a revised mandate/)
    assert.match(policy, /rh_mission_organization.*operation:"continuation".*"status".*"continue".*pending choice in this turn/)
    assert.match(policy, /Choose "wait" with a concise reason.*message or direction/)
    assert.match(policy, /bound to this root turn and scope.*turn ends cleanly and outstanding work drains/)
    assert.match(policy, /changes no assignment, scientific standing or hold/)
    assert.doesNotMatch(policy, /"finish"/)
    assert.match(policy, /direct helpers.*parallel.*Reconsider new parallel work.*After interruptions check actual outcomes/)
    assert.match(policy, /idle helper use followup_task.*send_message queues mail without starting an idle helper/)
    if (role === 'researcher') {
      assert.match(policy, /Only the responsible executive can end your assignment or replace you/)
      assert.match(policy, /full assignment is exhausted.*convey.*Stay available/)
    } else {
      assert.match(policy, /research_coverage.*stopped holder.*wake a waiting holder/)
    }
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
