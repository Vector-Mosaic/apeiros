import fs from 'node:fs'
import path from 'node:path'
import { resolveGoalEpochInstructions } from '../../../packages/codex-thread-core/dist/index.js'
import type { GoalEpochInstructionHierarchy, ManagedParticipantRequest } from '../../../packages/codex-thread-core/dist/index.js'
import type { ParticipantRole } from './participant-state.js'
import { RH_PROJECT_ID, projectGuidePath, scientificProjectIds } from './scientific-project.js'

export type ParticipantInstructionBindingCode = 'retained_role_layout_mismatch'
  | 'retained_instruction_content_changed' | 'role_inline_source_mismatch' | 'instruction_source_invalid'

/** Only these owned local conditions are safe for ordinary operational status. */
export class ParticipantInstructionBindingError extends Error {
  constructor(readonly code: ParticipantInstructionBindingCode) {
    super('Participant release instruction binding requires explicit compatible recovery')
    this.name = 'ParticipantInstructionBindingError'
  }
}

const OWNER = ['docs', 'systems', 'mathematical_research', 'Instructions']
const PROJECT_HEADER = 'Complete canonical project source: '
const ROLES: readonly ParticipantRole[] = ['role1', 'executive', 'researcher', 'helper', 'advisory',
  'candidate_a1_reviewer', 'admission_reviewer', 'admitter', 'closeout']

/** One role layout for fresh scientific requests and retained source rebinding. */
export function participantInstructionLayout(repoRoot: string, role: ParticipantRole): {
  instructionHierarchy: GoalEpochInstructionHierarchy; inlineSources: readonly string[]
} {
  if (typeof repoRoot !== 'string' || !path.isAbsolute(repoRoot) || path.resolve(repoRoot) !== repoRoot || !ROLES.includes(role)) {
    throw new ParticipantInstructionBindingError('retained_role_layout_mismatch')
  }
  const executive = role === 'role1' || role === 'executive'
  const specialist = ['candidate_a1_reviewer', 'admission_reviewer', 'admitter'].includes(role)
  const authorityRoot = path.join(repoRoot, ...OWNER)
  const targetPath = executive ? path.join(authorityRoot, 'executive', role === 'role1' ? 'role1' : 'investigation') : authorityRoot
  const inlineSources = executive ? [] : role === 'closeout' ? ['Admitted_Result_Closeout.md'] : specialist ? ['Restricted_Review.md'] : role === 'helper' ? ['Helper.md']
    : role === 'advisory' ? ['Researcher.md', 'Grounding_Discovery_And_Capabilities.md'] : ['Researcher.md']
  return { instructionHierarchy: { authorityRoot, targetPath }, inlineSources }
}

function directory(location: string): void {
  const stat = fs.lstatSync(location)
  if (!stat.isDirectory() || stat.isSymbolicLink() || fs.realpathSync.native(location) !== location) {
    throw new ParticipantInstructionBindingError('instruction_source_invalid')
  }
}

function source(location: string): string {
  const stat = fs.lstatSync(location)
  if (!stat.isFile() || stat.isSymbolicLink()) throw new ParticipantInstructionBindingError('instruction_source_invalid')
  const bytes = fs.readFileSync(location)
  const content = bytes.toString('utf8')
  if (!Buffer.from(content, 'utf8').equals(bytes)) throw new ParticipantInstructionBindingError('instruction_source_invalid')
  return content
}

/** Historical RH openings bind their subject through the Mission purpose and have no separate project guide. */
function projectBrief(repoRoot: string, projectId: string) {
  const guide = projectGuidePath(projectId)
  if (guide === null) return null
  try {
    const location = path.join(repoRoot, guide)
    directory(path.dirname(location))
    const body = source(location)
    if (!body.trim()) throw new ParticipantInstructionBindingError('instruction_source_invalid')
    return { body, instruction: `${PROJECT_HEADER}${location}\n${body}` }
  } catch {
    throw new ParticipantInstructionBindingError('instruction_source_invalid')
  }
}

export function projectScientificInstructions(repoRoot: string, projectId: string): string[] {
  const brief = projectBrief(repoRoot, projectId)
  return brief ? [brief.instruction] : []
}

function readBinding(repoRoot: string, role: ParticipantRole, projectId: string) {
  const layout = participantInstructionLayout(repoRoot, role)
  const { authorityRoot, targetPath } = layout.instructionHierarchy
  try {
    directory(repoRoot)
    let current = repoRoot
    for (const part of path.relative(repoRoot, targetPath).split(path.sep)) {
      current = path.join(current, part)
      directory(current)
    }
    const hierarchyPaths = [authorityRoot]
    if (targetPath !== authorityRoot) hierarchyPaths.push(path.dirname(targetPath), targetPath)
    const expected = hierarchyPaths.map(location => path.join(location, 'AGENTS.md'))
    // Every canonical level is required. The shared resolver remains the owner
    // of hierarchy ordering and the exact inherited text delivered natively.
    for (const location of expected) source(location)
    const resolved = resolveGoalEpochInstructions({ developerInstructions: 'Participant instruction source inspection',
      instructionHierarchy: layout.instructionHierarchy }, [repoRoot]).instructionSources
    if (resolved.length !== expected.length || resolved.some((item, index) => item.path !== expected[index])) {
      throw new ParticipantInstructionBindingError('retained_role_layout_mismatch')
    }
    const inline = layout.inlineSources.map(name => ({ name, content: source(path.join(authorityRoot, name)) }))
    const brief = projectBrief(repoRoot, projectId)
    return { ...layout, inherited: resolved.map(item => ({ name: path.relative(authorityRoot, item.path), content: item.content })),
      projectBody: brief?.body,
      inline, roleInstructions: [...(brief ? [brief.instruction] : []),
        ...inline.map(item => `Complete canonical role source: ${path.join(authorityRoot, item.name)}\n${item.content}`)] }
  } catch (error) {
    if (error instanceof ParticipantInstructionBindingError) throw error
    throw new ParticipantInstructionBindingError('instruction_source_invalid')
  }
}

export function resolveParticipantInstructions(repoRoot: string, role: ParticipantRole, projectId: string = RH_PROJECT_ID): {
  instructionHierarchy: GoalEpochInstructionHierarchy; roleInstructions: string[]
} {
  const { instructionHierarchy, roleInstructions } = readBinding(repoRoot, role, projectId)
  return { instructionHierarchy, roleInstructions }
}

/** The same release texts as Role1, without host paths, participant requests, tools or private state. */
export function strategicPeerSources(repoRoot: string, projectId: string): string {
  const { inherited, projectBody } = readBinding(repoRoot, 'role1', projectId)
  const sources = inherited.map(({ name, content }) => ({ name: [...OWNER, name].join('/'), content }))
  const guide = projectGuidePath(projectId)
  if (guide && projectBody) sources.push({ name: guide, content: projectBody })
  if (sources.some(({ content }) => !content.trim())) {
    throw new ParticipantInstructionBindingError('instruction_source_invalid')
  }
  return sources.map(({ name, content }) => `### Reference source ${name}\n\n${content}`).join('\n\n')
}

/** Recover the actual canonical source root, not the newly selected release. */
export function participantInstructionSourceRoot(request: ManagedParticipantRequest, role: ParticipantRole): string {
  const retained = request.instructionHierarchy
  if (!retained || typeof retained.authorityRoot !== 'string' || typeof retained.targetPath !== 'string'
      || !path.isAbsolute(retained.authorityRoot) || path.resolve(retained.authorityRoot) !== retained.authorityRoot
      || !path.isAbsolute(retained.targetPath) || path.resolve(retained.targetPath) !== retained.targetPath
      || (retained.instructionFileName !== undefined && retained.instructionFileName !== 'AGENTS.md')) {
    throw new ParticipantInstructionBindingError('retained_role_layout_mismatch')
  }
  let originalRoot = retained.authorityRoot
  for (const _part of OWNER) originalRoot = path.dirname(originalRoot)
  const original = participantInstructionLayout(originalRoot, role)
  if (retained.authorityRoot !== original.instructionHierarchy.authorityRoot
      || retained.targetPath !== original.instructionHierarchy.targetPath) {
    throw new ParticipantInstructionBindingError('retained_role_layout_mismatch')
  }
  return originalRoot
}

/** Historical equivalence for old persisted path-rebinding receipts. */
export function rebindParticipantInstructions(request: ManagedParticipantRequest, role: ParticipantRole,
  repoRoot: string): ManagedParticipantRequest {
  return bindParticipantInstructions(request, role, repoRoot, true)
}

/** Current release instructions for native continuation; the saved request stays original. */
export function effectiveParticipantInstructions(request: ManagedParticipantRequest, role: ParticipantRole,
  repoRoot: string, projectId: string = RH_PROJECT_ID): ManagedParticipantRequest {
  return bindParticipantInstructions(request, role, repoRoot, false, projectId)
}

function bindParticipantInstructions(request: ManagedParticipantRequest, role: ParticipantRole,
  repoRoot: string, requireEqualContent: boolean, expectedProjectId?: string): ManagedParticipantRequest {
  const selected = participantInstructionLayout(repoRoot, role)
  const originalRoot = participantInstructionSourceRoot(request, role)
  let projectId: string = RH_PROJECT_ID
  if (request.developerInstructions.startsWith(PROJECT_HEADER)) {
    const matched = scientificProjectIds.find(id => {
      const guide = projectGuidePath(id)
      return guide !== null && request.developerInstructions.startsWith(`${PROJECT_HEADER}${path.join(originalRoot, guide)}\n`)
    })
    if (!matched) {
      throw new ParticipantInstructionBindingError('role_inline_source_mismatch')
    }
    projectId = matched
  }
  if (expectedProjectId !== undefined && projectId !== expectedProjectId) {
    throw new ParticipantInstructionBindingError('retained_role_layout_mismatch')
  }
  const retained = request.instructionHierarchy!
  if (originalRoot !== repoRoot && path.dirname(originalRoot) !== path.dirname(repoRoot)) {
    throw new ParticipantInstructionBindingError('retained_role_layout_mismatch')
  }
  if (retained.authorityRoot === selected.instructionHierarchy.authorityRoot
      && retained.targetPath === selected.instructionHierarchy.targetPath) {
    if (projectId !== RH_PROJECT_ID && !request.developerInstructions.startsWith(
      projectScientificInstructions(repoRoot, projectId)[0] + '\n')) {
      throw new ParticipantInstructionBindingError('role_inline_source_mismatch')
    }
    return request
  }

  const previous = readBinding(originalRoot, role, projectId)
  const next = readBinding(repoRoot, role, projectId)
  if (requireEqualContent && (JSON.stringify(previous.inherited) !== JSON.stringify(next.inherited)
      || previous.projectBody !== next.projectBody
      || JSON.stringify(previous.inline) !== JSON.stringify(next.inline))) {
    throw new ParticipantInstructionBindingError('retained_instruction_content_changed')
  }
  let developerInstructions = request.developerInstructions
  if (previous.roleInstructions.length > 0) {
    const prefix = previous.roleInstructions.join('\n') + '\n'
    if (!developerInstructions.startsWith(prefix)) throw new ParticipantInstructionBindingError('role_inline_source_mismatch')
    developerInstructions = next.roleInstructions.join('\n') + '\n' + developerInstructions.slice(prefix.length)
  }
  return { ...request, developerInstructions,
    instructionHierarchy: { ...retained, ...next.instructionHierarchy } }
}
