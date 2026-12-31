import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test, { type TestContext } from 'node:test'
import { fileURLToPath } from 'node:url'
import { resolveGoalEpochInstructions, type ManagedParticipantRequest } from '../../../packages/codex-thread-core/dist/index.js'
import { PINNED_MODEL, PINNED_MODEL_PROVIDER } from './config.js'
import { effectiveParticipantModelRequest } from './participant-model-policy.js'
import { participantRuntimePolicyText } from './participant-runtime-policy.js'
import {
  ParticipantInstructionBindingError,
  effectiveParticipantInstructions,
  participantInstructionLayout,
  rebindParticipantInstructions,
  resolveParticipantInstructions,
} from './participant-instructions.js'
import type { ParticipantRole } from './participant-state.js'
import { BSD_PROJECT_ID, projectGuidePath, RH_PROJECT_ID } from './scientific-project.js'

const SOURCE_DIRECTORY = path.join('docs', 'systems', 'mathematical_research', 'Instructions')
const CONTENT: Readonly<Record<string, string>> = {
  'AGENTS.md': '# Scientific instructions\nPreserve mathematical qualifications.\n',
  'executive/AGENTS.md': '# Executive instructions\nMaintain the current scientific account.\n',
  'executive/role1/AGENTS.md': '# Role1 instructions\nContinue the original Mission responsibility.\n',
  'executive/investigation/AGENTS.md': '# Investigation instructions\nOwn the assigned investigation.\n',
  'Helper.md': '# Helper instructions\nAnswer the actual bounded request.\n',
  'Researcher.md': '# Researcher instructions\nDistinguish evidence from conclusions.\n',
  'Grounding_Discovery_And_Capabilities.md': '# Discovery instructions\nRead the relevant sources.\n',
  'Restricted_Review.md': '# Review instructions\nPreserve the specified review exposure.\n',
  'Admitted_Result_Closeout.md': '# Closeout instructions\nOnly the exact admitted-result final Strategy.\n',
}

function source(repoRoot: string, name: string): string {
  return path.join(repoRoot, SOURCE_DIRECTORY, ...name.split('/'))
}

function releases(context: TestContext): { oldRoot: string; selectedRoot: string } {
  const directory = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'rh-instruction-rebinding-')))
  context.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const roots = [path.join(directory, 'releases', 'a'.repeat(40)), path.join(directory, 'releases', 'b'.repeat(40))]
  for (const root of roots) {
    for (const [name, content] of Object.entries(CONTENT)) {
      const filename = source(root, name)
      fs.mkdirSync(path.dirname(filename), { recursive: true })
      fs.writeFileSync(filename, content)
    }
  }
  return { oldRoot: roots[0]!, selectedRoot: roots[1]! }
}

function hierarchy(repoRoot: string, role: ParticipantRole) {
  const authorityRoot = path.join(repoRoot, SOURCE_DIRECTORY)
  return { authorityRoot, targetPath: role === 'role1' ? path.join(authorityRoot, 'executive', 'role1')
    : role === 'executive' ? path.join(authorityRoot, 'executive', 'investigation') : authorityRoot }
}

function retainedRequest(repoRoot: string, role: ParticipantRole, developerInstructions: string): ManagedParticipantRequest {
  return {
    executionId: 'original-execution', mode: role === 'helper' ? 'turn' : 'goal',
    objective: `Preserve the unresolved ζ argument and its historical source ${repoRoot}.`,
    developerInstructions, instructionHierarchy: hierarchy(repoRoot, role),
    initialContextText: `Original scientific Context and opening portions reference ${repoRoot}; do not recompute them.`,
    initialInput: { deliveryId: 'original-delivery', text: `Original assignment quoting ${repoRoot}.` },
    dynamicTools: [{ type: 'function', name: 'retained_research_read', description: `Historical source ${repoRoot}`,
      inputSchema: { type: 'object', properties: { source: { const: repoRoot } } } }],
    environments: [{ environmentId: 'original-environment', cwd: path.join(repoRoot, 'retained-workspace') }],
    selectedCapabilities: { localRoots: [{ kind: 'skill', id: 'retained-capability', location: {
      type: 'environment', environmentId: 'original-environment', path: path.join(repoRoot, 'retained-capability') } }],
      mcpServers: [{ id: 'retained-server', enabledTools: ['original-read'] }],
      apps: [{ id: 'retained-app', enabledTools: ['original-navigation'] }], browser: null },
    nativeAgentRoles: [{ name: 'retained-role', description: 'Original role descriptor',
      configFile: path.join(repoRoot, 'retained-role.toml') }],
  }
}

function assertPreserved(before: ManagedParticipantRequest, after: ManagedParticipantRequest): void {
  for (const field of ['dynamicTools', 'environments', 'selectedCapabilities', 'initialInput', 'nativeAgentRoles'] as const) {
    assert.equal(after[field], before[field], `${field} identity must be preserved`)
  }
}

function assertBindingFailure(action: () => unknown, code: string): void {
  assert.throws(action, (error: unknown) => {
    assert.ok(error instanceof ParticipantInstructionBindingError)
    assert.equal(error.code, code)
    return true
  })
}

test('fresh and retained BSD roles receive the current calculation and recovery guidance at developer authority', context => {
  const { oldRoot, selectedRoot } = releases(context)
  const sourceRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../../../..')
  const guide = projectGuidePath(BSD_PROJECT_ID)!
  // Exercise the actual release texts against a preceding synthetic carrier.
  for (const name of Object.keys(CONTENT)) fs.copyFileSync(source(sourceRoot, name), source(selectedRoot, name))
  for (const root of [oldRoot, selectedRoot]) {
    fs.mkdirSync(path.dirname(path.join(root, guide)), { recursive: true })
    fs.copyFileSync(path.join(sourceRoot, guide), path.join(root, guide))
  }
  const common = fs.readFileSync(source(selectedRoot, 'AGENTS.md'), 'utf8')
  assert.ok(/rh_mission_calculation.{1,45}"action":"usage".{1,75}installed/s.test(common))
  const guidance = common.replace(/\s+/g, ' ')
  for (const cue of ['your own program', 'computational engineering', 'useful parallelism',
    'cheapest case', 'Count what the program actually visits', 'first_true', 'indexed_pairs',
    'engineering.range.pilot', 'pair_visits', 'engineering.assistance', 'engineering/native.py pilot', 'recurrence32', 'trialOwned', 'Before committing substantial work, demonstrate recovery',
    'An account switch can terminate an ordinary command', 'compare the answer and coverage',
    'representative pilot', 'time through verification', 'exact arithmetic', 'what blocks it',
    'calculationTools.engineering', 'nativeSdk', 'expressionCpu', 'managed.guides.start',
    'managed.guides.engineering', 'managed.guides.assistance', 'share the comparison', '"operation":"pack_files"',
    'custody.inline_source_route.trial', 'SIGTERM', 'without waiting for another signal',
    'a fresh `plan.calculationId`', 'resumeFrom', 'artifact_handle', 'interrupted_helpers', 'followup_task']) {
    assert.ok(guidance.includes(cue), 'missing worker guidance for ' + cue)
  }
  for (const role of ['role1', 'executive', 'researcher', 'helper', 'advisory', 'candidate_a1_reviewer',
    'admission_reviewer', 'admitter', 'closeout'] as const) {
    const selection = { projectId: BSD_PROJECT_ID, role, expectedModelProvider: PINNED_MODEL_PROVIDER, expectedModel: PINNED_MODEL,
      reasoningEffort: 'persistent', helperReasoningEffort: 'persistent' } as const
    const assignment = 'Keep this exact assignment for ' + role
    const opening = (root: string) => {
      const current = resolveParticipantInstructions(root, role, BSD_PROJECT_ID)
      const request = retainedRequest(root, role, [...current.roleInstructions, 'Scientific opening.'].join('\n'))
      return effectiveParticipantModelRequest({ ...request, allowInternalHelpers: true }, selection, assignment)
    }
    const original = opening(oldRoot)
    assert.equal(resolveGoalEpochInstructions(original, [oldRoot]).developerInstructions.includes(common), false)
    const refreshed = effectiveParticipantInstructions(original, role, selectedRoot, BSD_PROJECT_ID)
    assertPreserved(original, refreshed)
    const fresh = resolveGoalEpochInstructions(opening(selectedRoot), [selectedRoot]).developerInstructions
    const retained = resolveGoalEpochInstructions(effectiveParticipantModelRequest(refreshed, selection, assignment),
      [selectedRoot]).developerInstructions
    const held = participantRuntimePolicyText({ ...selection, policyRevision: 'fixture@2', allowInternalHelpers: true,
      developerInstructions: retained, assignmentInstructions: assignment })
    assert.ok(fresh === retained, role + ' changed the current developer body on resume')
    for (const carrier of [fresh, held]) {
      assert.equal(carrier.split(common).length, 2, role + ' must receive the complete current common text once')
      assert.ok(carrier.includes(assignment))
    }
    assert.ok(held.includes('For an organic helper, the role instructions below govern its responsible parent.'))
    assert.ok(original.instructionHierarchy!.authorityRoot === path.join(oldRoot, SOURCE_DIRECTORY))
  }
})

test('all BSD roles carry the release project guide and recover only within its project', context => {
  const { oldRoot, selectedRoot } = releases(context)
  const guide = 'systems/mathematical_research/projects/birch_swinnerton_dyer/AGENTS.md'
  const body = 'Prove the rank conjecture over the rationals or supply one certified counterexample.\n'
  const selectedBody = body + 'Check exact analytic vanishing.\n'
  for (const [root, content] of [[oldRoot, body], [selectedRoot, selectedBody]] as const) {
    fs.mkdirSync(path.dirname(path.join(root, guide)), { recursive: true })
    fs.writeFileSync(path.join(root, guide), content)
  }
  for (const role of ['role1', 'executive', 'researcher', 'helper', 'advisory', 'candidate_a1_reviewer',
    'admission_reviewer', 'admitter', 'closeout'] as const) {
    const opening = resolveParticipantInstructions(oldRoot, role, BSD_PROJECT_ID)
    assert.equal(opening.roleInstructions[0], `Complete canonical project source: ${path.join(oldRoot, guide)}\n${body}`)
    assert.equal(opening.roleInstructions.filter(part => part.includes(body)).length, 1)
    const request = retainedRequest(oldRoot, role, [...opening.roleInstructions, 'Authenticated assignment.'].join('\n'))
    assert.equal(effectiveParticipantInstructions(request, role, oldRoot, BSD_PROJECT_ID), request)
    assertBindingFailure(() => effectiveParticipantInstructions(request, role, oldRoot, RH_PROJECT_ID), 'retained_role_layout_mismatch')
    assertBindingFailure(() => effectiveParticipantInstructions(retainedRequest(oldRoot, role, 'RH opening'), role, oldRoot, BSD_PROJECT_ID), 'retained_role_layout_mismatch')
    const updated = effectiveParticipantInstructions(request, role, selectedRoot, BSD_PROJECT_ID)
    assert.ok(updated.developerInstructions.startsWith(`Complete canonical project source: ${path.join(selectedRoot, guide)}\n${selectedBody}`))
    assert.ok(updated.developerInstructions.endsWith('Authenticated assignment.'))
    assertBindingFailure(() => rebindParticipantInstructions(request, role, selectedRoot), 'retained_instruction_content_changed')
  }
  fs.unlinkSync(path.join(selectedRoot, guide))
  assertBindingFailure(() => resolveParticipantInstructions(selectedRoot, 'role1', BSD_PROJECT_ID), 'instruction_source_invalid')
})

test('current instruction selection updates only authenticated canonical configuration and preserves original science', context => {
  const { oldRoot, selectedRoot } = releases(context)
  const oldFile = source(oldRoot, 'Helper.md')
  const scientific = 'Original assigned question and exact mathematical hypotheses.'
  const request = retainedRequest(oldRoot, 'helper', `Complete canonical role source: ${oldFile}\n${CONTENT['Helper.md']}\n${scientific}`)
  const original = structuredClone(request)
  fs.appendFileSync(source(selectedRoot, 'AGENTS.md'), 'Each independent participant may use only direct organic helpers.\n')
  const currentRole = '# Current helper instructions\nOrganizational leaf; direct organic helpers remain available.\n'
  fs.writeFileSync(source(selectedRoot, 'Helper.md'), currentRole)
  const selected = effectiveParticipantInstructions(request, 'helper', selectedRoot)
  assert.deepEqual(request, original)
  assertPreserved(request, selected)
  assert.equal(selected.objective, request.objective)
  assert.equal(selected.initialContextText, request.initialContextText)
  assert.deepEqual(selected.instructionHierarchy, hierarchy(selectedRoot, 'helper'))
  assert.equal(selected.developerInstructions,
    `Complete canonical role source: ${source(selectedRoot, 'Helper.md')}\n${currentRole}\n${scientific}`)
  assertBindingFailure(() => rebindParticipantInstructions(request, 'helper', selectedRoot), 'retained_instruction_content_changed')
  assertBindingFailure(() => effectiveParticipantInstructions({ ...request, developerInstructions: 'Not the original canonical prefix' }, 'helper', selectedRoot), 'role_inline_source_mismatch')
})

test('equal-content Role1 instruction rebinding preserves the retained request and is idempotent', context => {
  const { oldRoot, selectedRoot } = releases(context)
  const request = retainedRequest(oldRoot, 'role1', `Keep all scientific text, including the old path ${oldRoot}.`)
  const original = structuredClone(request)
  Object.freeze(request)
  assert.deepEqual(participantInstructionLayout(selectedRoot, 'role1'), {
    instructionHierarchy: hierarchy(selectedRoot, 'role1'), inlineSources: [],
  })
  assert.deepEqual(resolveParticipantInstructions(selectedRoot, 'role1'), {
    instructionHierarchy: hierarchy(selectedRoot, 'role1'), roleInstructions: [],
  })
  const rebound = rebindParticipantInstructions(request, 'role1', selectedRoot)
  assert.notEqual(rebound, request)
  assert.deepEqual(rebound, { ...original, instructionHierarchy: hierarchy(selectedRoot, 'role1') })
  assert.deepEqual(request, original)
  assertPreserved(request, rebound)
  assert.equal(rebindParticipantInstructions(rebound, 'role1', selectedRoot), rebound)
})

test('helper instruction rebinding rewrites only the exact canonical inline-source prefix', context => {
  const { oldRoot, selectedRoot } = releases(context)
  const oldFile = source(oldRoot, 'Helper.md')
  const newFile = source(selectedRoot, 'Helper.md')
  const content = CONTENT['Helper.md']!
  const suffix = `Scientific quotation: ${oldFile}\nComplete canonical role source: ${oldFile}\nThis later mention is original research text.\n`
  const request = retainedRequest(oldRoot, 'helper', `Complete canonical role source: ${oldFile}\n${content}\n${suffix}`)
  const original = structuredClone(request)
  Object.freeze(request)
  assert.deepEqual(participantInstructionLayout(selectedRoot, 'helper'), {
    instructionHierarchy: hierarchy(selectedRoot, 'helper'), inlineSources: ['Helper.md'],
  })
  assert.deepEqual(resolveParticipantInstructions(selectedRoot, 'helper').roleInstructions,
    [`Complete canonical role source: ${newFile}\n${content}`])
  const rebound = rebindParticipantInstructions(request, 'helper', selectedRoot)
  assert.deepEqual(rebound, { ...original, instructionHierarchy: hierarchy(selectedRoot, 'helper'),
    developerInstructions: `Complete canonical role source: ${newFile}\n${content}\n${suffix}` })
  assert.deepEqual(request, original)
  assertPreserved(request, rebound)
  assert.equal(rebindParticipantInstructions(rebound, 'helper', selectedRoot), rebound)
})

test('end-stage assignment receives only common hierarchy and its closeout instructions', context => {
  const { oldRoot, selectedRoot } = releases(context)
  const original = resolveParticipantInstructions(oldRoot, 'closeout')
  assert.equal(original.instructionHierarchy.targetPath, original.instructionHierarchy.authorityRoot)
  assert.deepEqual(participantInstructionLayout(oldRoot, 'closeout').inlineSources, ['Admitted_Result_Closeout.md'])
  const request = retainedRequest(oldRoot, 'closeout', original.roleInstructions.join('\n') + '\nExact end-stage assignment.')
  const rebound = rebindParticipantInstructions(request, 'closeout', selectedRoot)
  assert.ok(rebound.developerInstructions.startsWith(resolveParticipantInstructions(selectedRoot, 'closeout').roleInstructions[0]!))
  assertPreserved(request, rebound)
})

test('instruction rebinding rejects changed inherited or inline content and changed inherited source layout', async context => {
  for (const change of ['hierarchy-content', 'inline-content', 'hierarchy-layout'] as const) {
    await context.test(change, child => {
      const { oldRoot, selectedRoot } = releases(child)
      const role = change === 'inline-content' ? 'helper' : 'role1'
      const prefix = role === 'helper' ? `Complete canonical role source: ${source(oldRoot, 'Helper.md')}\n${CONTENT['Helper.md']}\n` : ''
      const request = retainedRequest(oldRoot, role, prefix + 'Original developer text.')
      if (change === 'hierarchy-layout') fs.unlinkSync(source(selectedRoot, 'executive/AGENTS.md'))
      else fs.appendFileSync(source(selectedRoot, change === 'inline-content' ? 'Helper.md' : 'executive/AGENTS.md'), 'Changed meaning.\n')
      assertBindingFailure(() => rebindParticipantInstructions(request, role, selectedRoot),
        change === 'hierarchy-layout' ? 'instruction_source_invalid' : 'retained_instruction_content_changed')
    })
  }
})

test('instruction rebinding rejects a wrong-role target, unrelated owner, or noncanonical filename', async context => {
  for (const mismatch of ['role-target', 'unrelated-owner', 'filename'] as const) {
    await context.test(mismatch, child => {
      const { oldRoot, selectedRoot } = releases(child)
      const request = retainedRequest(oldRoot, 'role1', 'Original developer text.')
      if (mismatch === 'role-target') request.instructionHierarchy = hierarchy(oldRoot, 'executive')
      if (mismatch === 'unrelated-owner') request.instructionHierarchy = { authorityRoot: oldRoot, targetPath: oldRoot }
      if (mismatch === 'filename') request.instructionHierarchy = { ...hierarchy(oldRoot, 'role1'), instructionFileName: 'OTHER.md' }
      assertBindingFailure(() => rebindParticipantInstructions(request, 'role1', selectedRoot), 'retained_role_layout_mismatch')
    })
  }
})

test('instruction rebinding rejects an altered canonical inline-source prefix', async context => {
  for (const alteration of ['location', 'content', 'leading-text'] as const) {
    await context.test(alteration, child => {
      const { oldRoot, selectedRoot } = releases(child)
      const file = source(oldRoot, 'Helper.md')
      const prefix = `Complete canonical role source: ${file}\n${CONTENT['Helper.md']}\n`
      const altered = alteration === 'location' ? prefix.replace(file, source(selectedRoot, 'Helper.md'))
        : alteration === 'content' ? prefix.replace('bounded request', 'different request') : 'Unrelated prefix\n' + prefix
      const request = retainedRequest(oldRoot, 'helper', altered + 'Original scientific suffix.')
      assertBindingFailure(() => rebindParticipantInstructions(request, 'helper', selectedRoot), 'role_inline_source_mismatch')
    })
  }
})

test('instruction rebinding rejects symlinked source directories and files in either release', async context => {
  for (const release of ['old', 'selected'] as const) {
    for (const kind of ['directory', 'file'] as const) {
      await context.test(`${release}-${kind}`, child => {
        const { oldRoot, selectedRoot } = releases(child)
        const root = release === 'old' ? oldRoot : selectedRoot
        const filename = kind === 'directory' ? path.join(root, SOURCE_DIRECTORY) : source(root, 'executive/role1/AGENTS.md')
        const physical = filename + '.physical'
        fs.renameSync(filename, physical)
        fs.symlinkSync(physical, filename, kind === 'directory' ? 'dir' : 'file')
        const request = retainedRequest(oldRoot, 'role1', 'Original developer text.')
        assertBindingFailure(() => rebindParticipantInstructions(request, 'role1', selectedRoot), 'instruction_source_invalid')
      })
    }
  }
})
