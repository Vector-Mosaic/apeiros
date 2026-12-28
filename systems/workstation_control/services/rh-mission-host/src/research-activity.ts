/** Local observations only. A response, a tool call and a scientific commit
 * are different events. This projection never schedules or contacts a worker.
 * Merge sets across time slices rather than summing distinct worker counts. */
type Sample = {
  model?: string
  effort?: string
  root: string
  thread: string
  turn: string
  role?: string
  compaction: boolean
  outcome: string
  output: number
  reasoning: number
  reported: number
  attempt: number
  queuedMs: number
}

function bucket(at: number) {
  return { at, roots: new Set<string>(), helpers: new Set<string>(), families: new Set<string>(),
    leads: new Set<string>(), turns: new Map<string, number>(),
    total: { primary_ok: 0, helper_ok: 0, primary_output: 0, helper_output: 0,
      other_profiles: 0, unavailable_usage: 0, compactions: 0, cancelled: 0, errors: 0, retries: 0, overloads: 0,
      failed_helpers: 0, lead_ok: 0, leader_ok: 0, reviewer_ok: 0, reasoning_reported: 0 },
    maxQueue: 0, lastLead: null as number | null }
}

const slice = 5_000
const range = 300_000
type Bucket = ReturnType<typeof bucket>

export class ResearchActivity {
  private readonly samples: Bucket[] = []
  constructor(private readonly start: number) {}

  private expire(now: number) {
    while (this.samples.length && this.samples[0]!.at + slice <= now - range) this.samples.shift()
  }

  record(at: number, s: Sample) {
    this.expire(at)
    const offset = Math.floor(at / slice) * slice
    let b = this.samples.at(-1)
    if (!b || b.at !== offset) {
      b = bucket(offset)
      this.samples.push(b)
    }
    const t = b.total
    const helper = s.root !== s.thread
    b.maxQueue = Math.max(b.maxQueue, s.queuedMs)
    if (s.attempt > 1) t.retries++
    if (s.outcome === 'cancel') t.cancelled++
    else if (s.outcome !== 'ok') {
      if (s.outcome === 'overload') t.overloads++
      t.errors++
      if (helper) t.failed_helpers++
    } else if (s.compaction) t.compactions++
    else {
      if (s.model !== 'gpt-6.3-astra' || s.effort !== 'persistent') t.other_profiles++
      if (!s.reported) t.unavailable_usage++
      if (helper) {
        b.helpers.add(s.thread)
        b.families.add(s.root)
        t.helper_ok++
        t.helper_output += s.output
      } else {
        b.roots.add(s.root)
        const key = s.root + '\0' + s.turn
        b.turns.set(key, (b.turns.get(key) ?? 0) + 1)
        t.primary_ok++
        t.primary_output += s.output
        if (s.reasoning > 0) t.reasoning_reported++
        if (s.role === 'role1') { t.lead_ok++; b.lastLead = at }
        if (s.role === 'executive' || s.role === 'role1') { t.leader_ok++; b.leads.add(s.root) }
        if (s.role === 'admission_reviewer' || s.role === 'candidate_a1_reviewer' || s.role === 'admitter') t.reviewer_ok++
      }
    }
  }

  read(now: number) {
    this.expire(now)
    const out = bucket(now)
    for (const b of this.samples) {
      for (const key of Object.keys(b.total) as Array<keyof typeof b.total>) out.total[key] += b.total[key]
      for (const field of ['roots','families','helpers','leads'] as const) for (const id of b[field]) out[field].add(id)
      for (const [key, n] of b.turns) out.turns.set(key, (out.turns.get(key) ?? 0) + n)
      out.maxQueue = Math.max(out.maxQueue, b.maxQueue)
      if (b.lastLead !== null) out.lastLead = b.lastLead
    }
    return { window_ms: Math.round(now - Math.max(this.start, Math.floor((now - range) / slice) * slice)),
      ...out.total, max_queue_ms: out.maxQueue, primary_roots: out.roots.size, responding_helpers: out.helpers.size,
      families_with_helper_replies: out.families.size,
      primary_with_helper_replies: [...out.families].filter(id => out.roots.has(id)).length,
      responding_leaders: out.leads.size, last_role1_reply_ms_ago: out.lastLead === null ? null : Math.round(now - out.lastLead),
      primary_turns: out.turns.size, single_reply_turns_in_window: [...out.turns.values()].filter(n => n === 1).length }
  }
}

/** Engineering comparison, deliberately not a worker or admission policy.
 * Collatz 1 activations 80,82,87,88, 41 steady five-minute observation windows.
 * Round their lower deciles down. Apply the per-response signals jointly, expose
 * aggregate decline and denominator changes separately. Never qualify the
 * provider, a person's effort or scientific progress from operation counts. */
export function compareActivity(s: { window_ms: number; primary_roots: number; primary_ok: number;
    helper_ok: number; primary_with_helper_replies: number; primary_output: number; helper_output: number;
    primary_turns: number; unavailable_usage: number; other_profiles: number }, mission?: string) {
  const n = s.primary_roots
  const replies = s.primary_ok + s.helper_ok
  const tokens = s.primary_output + s.helper_output
  const ratios = { replies_per_responding_root: n ? replies / n : null,
    output_per_responding_root: n && !s.unavailable_usage ? tokens / n : null,
    helper_fraction: n ? s.primary_with_helper_replies / n : null }
  if (s.window_ms < range) return { ...ratios, comparison: 'initializing' }
  if (!replies) return { ...ratios, comparison: 'no_observed_replies' }
  if (!n) return { ...ratios, comparison: 'no_primary_replies' }
  if (mission !== 'mission.collatz.autonomous.1' || s.other_profiles)
    return { ...ratios, comparison: 'different_or_unknown_profile' }
  const lowParallel = s.primary_with_helper_replies / n < 0.95
  const lowFrequency = replies / n < 33
  const lowOutput = ratios.output_per_responding_root === null ? null : ratios.output_per_responding_root < 22954
  const lowerTotal = replies < 2837
  const lowerPopulation = n < 84
  return { ...ratios, aggregate_decline: lowerTotal && lowerPopulation, comparison: lowParallel && (lowFrequency || lowOutput) ? 'joint_decline'
    : lowerTotal && lowerPopulation ? 'aggregate_decline'
    : lowFrequency || lowOutput || lowParallel ? 'component_decline' : 'within_reference_on_observed_components',
    lower_total_replies: lowerTotal, lower_responding_population: lowerPopulation,
    outside_reference_population: n < 76 || n > 98, low_parallelism: lowParallel,
    low_reply_rate: lowFrequency, low_output: lowOutput,
    below_every_reference_output: ratios.output_per_responding_root === null ? null : ratios.output_per_responding_root < 11198,
    output_fraction_of_reference_median: ratios.output_per_responding_root === null ? null : ratios.output_per_responding_root / 28642,
    excess_turns: Math.max(0, s.primary_turns - n) }
}


// Compare two disjoint five-minute intervals, requiring every intervening
// periodic sample to show the same joint signal. Discard continuity after a
// missing pair of 30-second polls, a profile change or an interrupted trend.
export class ActivityTrend {
  private last?: number
  private since: number | null = null
  private continuous = false
  private aggregateSince: number | null = null

  observe(now: number, comparison: string, aggregateDecline = comparison === 'aggregate_decline') {
    const joint = comparison === 'joint_decline'
    const gap = this.last === undefined || now < this.last || now - this.last > 60000
    if (gap || !joint) this.since = null
    if (gap || !aggregateDecline) this.aggregateSince = null
    if (aggregateDecline && this.aggregateSince === null) this.aggregateSince = now
    if (joint && this.since === null) this.since = now
    this.last = now
    this.continuous = this.since !== null && now - this.since >= range + slice
  }

  read(now: number, comparison: string, aggregateDecline = comparison === 'aggregate_decline') {
    const age = this.last === undefined ? null : Math.round(now - this.last)
    const fresh = age !== null && age >= 0 && age <= 60000
    const current = fresh && comparison === 'joint_decline'
    const aggregate = fresh && aggregateDecline && this.aggregateSince !== null ? Math.round(this.last! - this.aggregateSince) : null
    return { sample_age_ms: age, aggregate_decline_observed_ms: aggregate,
      sustained_aggregate_decline: aggregate !== null && aggregate >= range + slice,
      joint_decline_observed_ms: current && this.since !== null
      ? Math.round(this.last! - this.since) : null, sustained_joint_decline: current && this.continuous }
  }
}
