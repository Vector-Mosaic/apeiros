/** Execute the actual worked examples in the worker guide. Scientific receipt
 * revisions and interrupted replies are controlled so failures can be exercised
 * without replaying a write. The request contract and message store are real. */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { runInNewContext } from 'node:vm'
import { ParticipantCommunications } from './participant-communications.js'

const repo = fileURLToPath(new URL('../../../../../', import.meta.url))
const guide = await readFile(path.join(repo,
  'docs/systems/mathematical_research/Instructions/Constructing_Correcting_And_Composing.md'), 'utf8')
const section = guide.split('## File dependent work in one Code Mode call\n')[1]!.split('\n## ')[0]!
const cells = Array.from(section.matchAll(/^```js\n([\s\S]*?)^```$/gm), match => match[1])
assert.equal(cells.length, 2)

type Request = { operation: string; input: Record<string, unknown> }
type Tool = (input: Request) => Promise<string>
async function runExample(index: number, mission: Tool, message?: (input: any) => Promise<string>) {
  const output: any[] = []
  await runInNewContext('(async () => {\n' + cells[index] + '\n})()', {
    tools: { rh_mission: mission, rh_mission_message: message ?? (() => assert.fail('unexpected message')) },
    text: (value: unknown) => output.push(typeof value === 'string' ? JSON.parse(value) : structuredClone(value)),
  })
  return output
}

function checkScienceRequests(requests: Request[]) {
  const python = [
    'import json,sys',
    'from research_core.mission_operation_contract import MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION, validate_semantic_request',
    'for request in json.load(sys.stdin):',
    '    validate_semantic_request({**request, "schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION}, participant=True)',
  ].join('\n')
  const result = spawnSync(process.platform === 'win32' ? 'python' : 'python3', ['-c', python], {
    cwd: path.join(repo, 'systems/mathematical_research/packages/research_core'),
    encoding: 'utf8', input: JSON.stringify(requests),
  })
  assert.equal(result.status, 0, result.stderr)
}

const evidenceId = 'evidence:square-residues-mod-four'
const candidateId = 'candidate:two-squares-mod-four'
const handoffId = 'candidate:odd-square-mod-eight'
const completed = (result: object) => JSON.stringify({ status: 'completed', result })

test('documented in-cell proposal uses the exact committed Evidence revision and its own mathematical judgment', async () => {
  const requests: Request[] = []
  const output = await runExample(0, async request => {
    requests.push(request)
    if (request.operation === 'interpret_material') {
      return completed({ records: [{record_id: 'evidence:other', revision: 1}, {record_id: evidenceId, revision: 7}] })
    }
    assert.equal(request.operation, 'record_candidate')
    assert.deepEqual(structuredClone(request.input.supporting_refs), [{id: evidenceId, revision: 7}])
    assert.match(String(request.input.exact_statement), /sum of two integer squares/)
    return completed({record_id: candidateId, revision: 3})
  })
  checkScienceRequests(requests)
  assert.equal(requests.length, 2)
  assert.deepEqual(output[0], {evidence_saved: {id: evidenceId, revision: 7}})
  assert.equal(output[1].result.revision, 3)
})

test('documented notification sends the chosen message with the saved revision and can recover its original separately', async t => {
  const dir = await mkdtemp(path.join(os.tmpdir(), 'rh-authored-handoff-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const target = {kind: 'responsibility', id: 'example.residue-investigation'}
  const caller = {participantId: 'origin', executionId: 'origin-execution', nativeThreadId: 'origin-thread'}
  const messages = new ParticipantCommunications(dir, {
    authorize: async (_sender, recipient) => { assert.deepEqual(recipient, target) },
    resolve: async () => null,
    present: async () => assert.fail('chosen recipient is currently offline'),
    reconcile: async () => assert.fail('no native presentation was attempted'),
  })
  const requests: Request[] = []
  let sent: any
  const output = await runExample(1, async request => {
    requests.push(request)
    return completed({record_id: handoffId, revision: 9})
  }, async request => {
    sent = structuredClone(request)
    return JSON.stringify(await messages.execute(sent, caller))
  })
  checkScienceRequests(requests)
  assert.equal(requests.length, 1)
  assert.deepEqual(output[0], {candidate_saved: {id: handoffId, revision: 9}})
  const receipt = output[1].communication
  assert.match(receipt.body, /surviving residue still needs/)
  assert.deepEqual(receipt.references, [{id: handoffId, revision: 9}])
  assert.deepEqual(receipt.target, target)
  const read = await messages.execute({operation: 'read', message_id: receipt.message_id}, caller)
  assert.deepEqual(read.communication, receipt)
  assert.equal((await messages.execute(sent, caller)).replay, true)
})

test('documented cells withhold dependent effects on missing, rejected or mismatched receipts', async () => {
  const outcomes = [
    {status: 'not_confirmed', owner_read: {tool: 'rh_mission_organization'}},
    {status: 'rejected', error: {code: 'rejected'}},
    {status: 'completed', result: {records: [{record_id: 'evidence:other', revision: 2}], record_id: handoffId, revision: 0}},
  ]
  for (const index of [0, 1]) {
    for (const outcome of outcomes) {
      let writes = 0
      const output = await runExample(index, async () => {
        writes++
        return JSON.stringify(outcome)
      })
      assert.equal(writes, 1)
      assert.deepEqual(output, [outcome])
    }
  }
})

test('partial completion keeps the first saved revision and surfaces the second recovery receipt once', async () => {
  const unconfirmed = {status: 'not_confirmed', owner_read: {tool: 'original-owner', arguments: {}}}
  for (const index of [0, 1]) {
    let saves = 0, attempts = 0
    const second = async () => { attempts++; return JSON.stringify(unconfirmed) }
    const output = await runExample(index, async request => {
      saves++
      if (index === 0) {
        if (request.operation === 'record_candidate') return second()
        return completed({records: [{record_id: evidenceId, revision: 12}]})
      }
      return completed({record_id: handoffId, revision: 12})
    }, second)
    assert.equal(saves, index === 0 ? 2 : 1)
    assert.equal(attempts, 1)
    assert.deepEqual(output, [index === 0 ? {evidence_saved: {id: evidenceId, revision: 12}}
      : {candidate_saved: {id: handoffId, revision: 12}}, unconfirmed])
  }
})
