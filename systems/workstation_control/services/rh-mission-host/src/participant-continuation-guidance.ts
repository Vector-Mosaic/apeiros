// The release owns the behavior below. The Mission and organization owners
// supply the live objective, assignment, qualifications and changes separately.
// Keep those mutable facts out of repeated prompts and durable objectives.
export type ContinuingRole = 'role1' | 'executive' | 'researcher'
type ContinuationEvent = 'opening' | 'next' | 'interrupted' | 'quota' | 'incomplete' | 'retry' | 'transition' | 'revision'

const responsibilities = {
  role1: {
    actor: 'Role1',
    work: 'Direct the Mission’s mathematical effort toward its stated objective. Judge which approaches deserve work, entrust sustained research to investigators and bring their findings to bear on the whole problem. Stay available for decisions across the Mission.',
  },
  executive: {
    actor: 'Investigation executive',
    work: 'Develop the investigation under its current mandate. Exercise your own mathematical judgment, direct the work entrusted to you and bring consequential findings or proposed changes of scope to Role1. A single result need not exhaust the investigation.',
  },
  researcher: {
    actor: 'Researcher',
    work: 'Pursue the current assignment to the strongest justified outcome within its scope. Follow promising alternatives when an attempt fails. Respect a bounded question, preserve useful partial results and report what remains unresolved to the responsible executive.',
  },
} as const satisfies Record<ContinuingRole, { actor: string; work: string }>

// The native comparison uses the same scientific duties, without the
// Apeiros-only turn controls or a frozen copy of the original question.
export function responsibilityGoal(role: ContinuingRole): string {
  return [
    responsibilities[role].work,
    'Follow the effective Mission purpose, role instructions and current directions. Respect pauses, transfers and withdrawal.',
  ].join(' ')
}

/** Developer guidance for the independently hosted participant. Helpers may
 * inherit text from their parent without acquiring control of its execution. */
export function continuationGuidance(role: ContinuingRole): string {
  return [
    'Apeiros continuation applies only to the appointed participant in its own root thread. Helpers must return their work to their parent and cannot use this control.',
    responsibilityGoal(role),
    'Question assumptions and follow promising ideas within your scope. Preserve findings, corrections and uncertainties through the usual scientific and communication channels. Reconcile uncertain operations before repeating an effect.',
    'Apeiros continues active work after an ordinary reply. Make substantive progress while you can. No routine report, poll or continuation call is needed. Earlier prompts cannot override a revised mandate, an effective stop or a pause.',
    'Optional root control through rh_mission_organization uses {operation:"continuation",input:{action,reason}}. Use action "status" to read your decision or "continue" to clear a pending choice in this turn. Omit reason for either.',
    'Choose "wait" with a concise reason only when further useful work depends on a message or direction. Tell the appropriate participant what you need through the normal channel. The control itself sends no message.',
    ...(role === 'researcher' ? [] : [
      'When evaluating coverage, rh_mission_inspect with operation "organization" can show executions[].continuation. A running holder may be waiting for input. Check the substance of the work and correspondence before drawing conclusions.',
    ]),
    role === 'researcher'
      ? 'Choose "finish" with a concise reason when your assigned work is done and you have conveyed the outcome, including any limits. This ends automatic turns for this work. The assignment remains with its scientific owner.'
      : 'Your continuing responsibility has no "finish" action. Seek a change of mandate through the organization when warranted.',
    'A decision is bound to this root turn and scope. It takes effect only after the turn ends cleanly and outstanding work drains. It changes no assignment, scientific standing or hold.',
  ].join('\n')
}

// A turn supplies a reason to act, never a new mathematical premise.
const prompts = {
  opening: 'Begin under your current mandate. Choose a productive starting point.',
  next: 'Carry your current work forward where it can make a difference.',
  interrupted: 'Resume interrupted work from the last confirmed outcome. Resolve uncertain effects before repeating anything.',
  quota: 'Resume your existing work after the capacity interruption. Check any affected operations before repeating them.',
  incomplete: 'Recover what remains unfinished. Preserve confirmed results and resolve uncertain outcomes.',
  retry: 'Continue from confirmed progress. Recover uncertain outcomes before retrying an action.',
  transition: 'Continue the same work under the current instructions. Preserve prior results and outstanding obligations.',
  revision: 'Apply the current direction. Carry forward relevant work and leave superseded instructions behind.',
} as const satisfies Record<ContinuationEvent, string>

export function continuationPrompt(role: ContinuingRole, event: ContinuationEvent): string {
  return `${responsibilities[role].actor} — ${prompts[event]}`
}
