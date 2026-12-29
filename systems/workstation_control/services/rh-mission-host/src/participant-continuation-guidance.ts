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
    'Use direct helpers for distinct parallel work when useful. Develop your own part. Reconsider new parallel work as earlier tasks finish. After interruptions check actual outcomes, including later replies and captures, before repeating anything. For useful remaining work on an idle helper use followup_task. A send_message queues mail without starting an idle helper.',
    'Optional root control through rh_mission_organization uses {operation:"continuation",input:{action,reason}}. Use action "status" to read your decision or "continue" to clear a pending choice in this turn. Omit reason for either.',
    'Choose "wait" with a concise reason only when further useful work depends on a message or direction. Tell the appropriate participant what you need through the normal channel. The control itself sends no message.',
    ...(role === 'researcher' ? [] : [
      'Use rh_mission_organization list, kind "research_decisions". With focus.view "comparisons" inspect attempted transfers and what they enabled or ruled out. With "consequences" and optional source (exact id@revision), check affected decisions, including abandoned routes. A shared citation alone proves no dependence.',
      'In scientific Context, include "reliance" in roles for a needed premise. Use why for the exact step and consequence. Recognition can coexist. Set dependency to null unless a current-head guard matters.',
      ...(role === 'role1' ? ['For outstanding intermediate cases, focus.view "reviews" distinguishes a request already made from a separate decision still needed. Check existing assignments before using formal_target.'] : []),
      'When evaluating coverage, rh_mission_inspect with operation "organization" can show executions[].continuation. A running holder may be waiting for input. Compare any author_reason and the work actually conveyed with the assignment. A stopped execution can leave an active assignment needing a decision.',
    ]),
    role === 'researcher'
      ? 'A helper returning or a single approach reaching its limit can leave other work to pursue. Only the responsible executive can end your assignment or replace you. If the full assignment is exhausted, convey the result, limits and any need for direction to that executive. Stay available and wait if further work requires their decision. A final reply here neither sends a message nor suspends work.'
      : 'Review handbacks and gaps in the work you direct through research_coverage. Decide whether to continue, redirect, replace a stopped holder or close the assignment. A message can wake a waiting holder. A stopped holder needs an organizational decision. Keep promising work covered, including opportunities outside existing assignments.',
    'Authorized organization inspectors can read your reason once the choice takes effect. A decision is bound to this root turn and scope. It takes effect only after the turn ends cleanly and outstanding work drains. It changes no assignment, scientific standing or hold.',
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
