import fs from 'node:fs'
import path from 'node:path'
import { resolveGoalEpochInstructions } from '../../../packages/codex-thread-core/dist/index.js'
import type { GoalEpochInstructionHierarchy, ManagedParticipantRequest } from '../../../packages/codex-thread-core/dist/index.js'
import type { ParticipantRole } from './participant-state.js'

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

function readBinding(repoRoot: string, role: ParticipantRole) {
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
    return { ...layout, inherited: resolved.map(item => ({ name: path.relative(authorityRoot, item.path), content: item.content })),
      inline, roleInstructions: inline.map(item => `Complete canonical role source: ${path.join(authorityRoot, item.name)}\n${item.content}`) }
  } catch (error) {
    if (error instanceof ParticipantInstructionBindingError) throw error
    throw new ParticipantInstructionBindingError('instruction_source_invalid')
  }
}

export function resolveParticipantInstructions(repoRoot: string, role: ParticipantRole): {
  instructionHierarchy: GoalEpochInstructionHierarchy; roleInstructions: string[]
} {
  const { instructionHierarchy, roleInstructions } = readBinding(repoRoot, role)
  return { instructionHierarchy, roleInstructions }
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
  repoRoot: string): ManagedParticipantRequest {
  return bindParticipantInstructions(request, role, repoRoot, false)
}

function bindParticipantInstructions(request: ManagedParticipantRequest, role: ParticipantRole,
  repoRoot: string, requireEqualContent: boolean): ManagedParticipantRequest {
  const selected = participantInstructionLayout(repoRoot, role)
  const originalRoot = participantInstructionSourceRoot(request, role)
  const retained = request.instructionHierarchy!
  if (originalRoot !== repoRoot && path.dirname(originalRoot) !== path.dirname(repoRoot)) {
    throw new ParticipantInstructionBindingError('retained_role_layout_mismatch')
  }
  if (retained.authorityRoot === selected.instructionHierarchy.authorityRoot
      && retained.targetPath === selected.instructionHierarchy.targetPath) return request

  const previous = readBinding(originalRoot, role)
  const next = readBinding(repoRoot, role)
  if (requireEqualContent && (JSON.stringify(previous.inherited) !== JSON.stringify(next.inherited)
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
