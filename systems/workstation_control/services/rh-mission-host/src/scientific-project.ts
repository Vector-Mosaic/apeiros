// These selectors bind immutable release inputs and the Core's canonical scientific identity.
// The native rh_mission_* transport names are stable across subjects.
export const RH_PROJECT_ID = 'project.riemann_hypothesis'
export const BSD_PROJECT_ID = 'project.birch_swinnerton_dyer'
export const COLLATZ_PROJECT_ID = 'project.collatz'

const subjects = {
  [RH_PROJECT_ID]: {
    title: 'Riemann Hypothesis', shortName: 'RH', completeTarget: 'riemann_hypothesis',
    missionPrefix: 'mission.rh.', reviewPublishesIntermediate: false,
    seedPath: 'systems/mathematical_research/contracts/rh_autonomous_mission_seed.v1.json',
    projectionName: '.vector-mosaic-rh-mission-model-projection.json',
    a1Classification: 'purported_complete_rh_proof_or_disproof',
    proofGuidance: 'Read canonical:claims/claim.T-001 or canonical:obligations/obligation.stieltjes for applicable reviewed proof requirements.',
  },
  [BSD_PROJECT_ID]: {
    title: 'Birch and Swinnerton-Dyer conjecture', shortName: 'BSD', completeTarget: 'birch_swinnerton_dyer',
    missionPrefix: 'mission.bsd.', reviewPublishesIntermediate: true,
    seedPath: 'systems/mathematical_research/contracts/bsd_autonomous_mission_seed.v1.json',
    projectionName: '.vector-mosaic-bsd-mission-model-projection.json',
    a1Classification: 'purported_complete_target_proof_or_disproof',
    proofGuidance: 'Read canonical:claims/claim.BSD-RANK@0 for the exact rank conjecture and the Mission proof standard. A disproof may identify a curve with incompatible ranks or prove that a mismatch exists without identifying the curve. Use canonical_items to find separately reviewed intermediate claims.',
  },
  [COLLATZ_PROJECT_ID]: {
    title: 'Collatz conjecture', shortName: 'Collatz', completeTarget: 'collatz',
    missionPrefix: 'mission.collatz.', reviewPublishesIntermediate: true,
    seedPath: 'systems/mathematical_research/contracts/collatz_autonomous_mission_seed.v1.json',
    projectionName: '.vector-mosaic-collatz-mission-model-projection.json',
    a1Classification: 'purported_complete_target_proof_or_disproof',
    proofGuidance: 'Read canonical:claims/claim.COLLATZ@0 for the exact map on positive integers and the Mission proof standard. Prove every orbit reaches 1 or prove that some orbit never does. Use canonical_items to find separately reviewed intermediate claims.',
  },
} as const

export const scientificProjectIds = Object.keys(subjects)

export function scientificProject(projectId: string) {
  if (Object.hasOwn(subjects, projectId)) return subjects[projectId as keyof typeof subjects]
  throw new Error(`Unsupported mathematical research project: ${projectId}`)
}

/** RH's original native roles and opening use the common instruction layout. */
export function projectGuidePath(projectId: string): string | null {
  const subject = scientificProject(projectId)
  return projectId === RH_PROJECT_ID ? null : `systems/mathematical_research/projects/${subject.completeTarget}/AGENTS.md`
}
