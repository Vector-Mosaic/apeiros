/** One instance serves a single account. Native workers retain all decisions about
 * readiness, holds and provider retry delays. Only ready attempts enter this queue. */
export type ScheduleMode =
  | { kind: 'observe' }
  | { kind: 'fixed'; limit: number }
  | { kind: 'cohort'; limit: number; sliceMs: number }
  | { kind: 'adaptive'; min: number; max: number; initial: number }

type Outcome = 'ok' | 'overload' | 'error' | 'cancel'
type Participant = {
  family: string
  lead: boolean
  leadFamily?: boolean
  compaction?: boolean
}
type Request = Participant & {
  queuedAt: number
  grant: () => void
  phase: 'waiting' | 'active' | 'done'
  generation: number
}
type Sample = {
  limit: number
  perSecond: number
  overloadShare: number
  score: number
}

function initialLimit(mode: ScheduleMode): number | null {
  const valid = (n: number) => Number.isSafeInteger(n) && n > 0
  if (mode.kind === 'observe') return null
  if (mode.kind === 'fixed' && valid(mode.limit)) return mode.limit
  if (mode.kind === 'cohort' && valid(mode.limit) && mode.limit >= 2 && valid(mode.sliceMs)) return mode.limit
  if (mode.kind === 'adaptive' && valid(mode.min) && valid(mode.max) && valid(mode.initial)
      && mode.min <= mode.initial && mode.initial <= mode.max) return mode.initial
  throw new RangeError('Invalid inference schedule')
}

function windowFrom(now: number) {
  return { start: now, last: now, pressureMs: 0, ok: 0, overload: 0, error: 0 }
}

export class InferenceSchedule {
  private mode: ScheduleMode
  private limit: number | null
  private readonly active = new Set<Request>()
  private sampling = 0
  private readonly waiting = new Set<Request>()
  private readonly compactions = new Set<Request>()
  // Only ordinary families use timed places. Role1 and its helpers always share
  // the reserved place, including while the root is between model requests.
  private readonly expires = new Map<string, number>()
  private admissions = 0
  private readonly lead = new Set<Request>()
  private readonly families = new Map<string, Set<Request>>()
  private lastOrdinary?: string
  private leadLast = false
  private scheduled = false
  private deliveryErrors = 0
  private generation = 0
  private window: ReturnType<typeof windowFrom>
  private baseline?: Sample
  private lastSample?: Sample
  private decision: 'initial' | 'hold' | 'probe' | 'accept' | 'rollback' = 'initial'

  constructor(mode: ScheduleMode, private readonly now: () => number) {
    this.limit = initialLimit(mode)
    this.mode = { ...mode }
    this.window = windowFrom(now())
  }

  configure(mode: ScheduleMode): void {
    const limit = initialLimit(mode)
    const old = this.mode
    if ((mode.kind === 'observe' && old.kind === 'observe')
        || (mode.kind === 'fixed' && old.kind === 'fixed' && mode.limit === old.limit)
        || (mode.kind === 'cohort' && old.kind === 'cohort'
          && mode.limit === old.limit && mode.sliceMs === old.sliceMs)
        || (mode.kind === 'adaptive' && old.kind === 'adaptive'
          && mode.initial === old.initial && mode.min === old.min && mode.max === old.max)) return
    this.mode = { ...mode }
    this.expires.clear()
    this.admissions = 0
    if (mode.kind === 'cohort') {
      // On a live change, count existing streams until they drain. They have
      // no priority for a fresh slice over families already waiting.
      const at = this.now()
      for (const r of this.active) if (!r.leadFamily) this.expires.set(r.family, at)
    }
    this.lastSample = this.baseline = undefined
    this.select(limit, 'initial')
  }

  private select(limit: number | null, decision: InferenceSchedule['decision']): void {
    this.decision = decision
    this.limit = limit
    this.window = windowFrom(this.now())
    this.generation++
    // Shrink by draining. A request already in flight always retains its place.
    this.schedule()
  }

  enqueue(input: Participant, grant: () => void): (outcome: Outcome) => void {
    const queuedAt = this.accountTime()
    const request: Request = { ...input, leadFamily: input.lead || input.leadFamily,
      grant, queuedAt, phase: 'waiting', generation: -1 }
    this.waiting.add(request)
    if (input.compaction) this.compactions.add(request)
    else if (input.lead) this.lead.add(request)
    else {
      let family = this.families.get(input.family)
      if (!family) this.families.set(input.family, family = new Set())
      family.add(request)
    }
    this.schedule()
    return outcome => this.finish(request, outcome)
  }

  private remove(request: Request, granted: boolean): void {
    this.waiting.delete(request)
    if (request.compaction) this.compactions.delete(request)
    else if (request.lead) this.lead.delete(request)
    else {
      const family = this.families.get(request.family)!
      family.delete(request)
      if (!family.size || granted) this.families.delete(request.family)
      if (granted && family.size) this.families.set(request.family, family)
    }
  }

  private finish(request: Request, outcome: Outcome): void {
    if (request.phase === 'done') return
    this.accountTime()
    if (request.phase === 'waiting') this.remove(request, false)
    else {
      this.active.delete(request)
      if (!request.compaction) {
        this.sampling--
        if (request.generation === this.generation && outcome !== 'cancel') this.window[outcome]++
      }
    }
    request.phase = 'done'
    this.schedule()
  }

  private retire(at: number): void {
    const busy = new Set(Array.from(this.active, r => r.family))
    for (const [family, end] of this.expires) {
      if (end <= at && !busy.has(family)) this.expires.delete(family)
    }
  }

  private nextInCohort(at: number, mode: Extract<ScheduleMode, { kind: 'cohort' }>): Request | undefined {
    this.retire(at)
    // Scan in ticket order, skipping blocked requests. Each new family takes
    // one slice from its first grant. Repeated calls never extend the slice.
    for (const r of this.waiting) {
      if (r.leadFamily) return r
      const end = this.expires.get(r.family)
      if (end !== undefined) {
        if (end > at) return r
        // Still streaming after expiry. Drain the whole family before reuse.
      } else if (this.expires.size < mode.limit - 1) {
        this.expires.set(r.family, at + mode.sliceMs)
        this.admissions++
        return r
      }
    }
    return undefined
  }

  // The lead can jump the queue once, then an ordinary family gets a grant
  // if waiting. Rotation uses arrival order of waiting families, then FIFO
  // within a family. Extra helpers do not buy more places in the rotation.
  private next(at: number): Request | undefined {
    if (this.mode.kind === 'cohort') return this.nextInCohort(at, this.mode)
    // Fixed and adaptive modes continue to govern ordinary sampling alone.
    if (this.compactions.size) return this.compactions.values().next().value
    if (this.limit !== null && this.sampling >= this.limit) return undefined
    if (this.lead.size && (!this.leadLast || !this.families.size)) return this.lead.values().next().value!
    const entries = this.families.entries()
    let [name, family] = entries.next().value!
    if (name === this.lastOrdinary && this.families.size > 1) family = entries.next().value![1]
    return family.values().next().value!
  }

  private schedule(): void {
    if (this.scheduled || !this.waiting.size) return
    this.scheduled = true
    queueMicrotask(() => {
      this.scheduled = false
      if (!this.waiting.size) return
      const request = this.next(this.accountTime())
      if (!request) return
      this.remove(request, true)
      if (!request.compaction) {
        this.leadLast = request.lead && this.families.size > 0
        if (!request.lead) this.lastOrdinary = request.family
        this.sampling++
      }
      request.generation = this.generation
      request.phase = 'active'
      this.active.add(request)
      try { request.grant() } catch {
        this.deliveryErrors++
        this.finish(request, 'error')
      }
      this.schedule()
    })
  }

  // Integrate actual backlog duration between mutations. No demand is not
  // evidence for either faster or slower service. Use a monotonic clock.
  private accountTime(): number {
    const at = this.now()
    if (this.mode.kind !== 'cohort' && this.waiting.size > this.compactions.size && this.sampling === this.limit) {
      this.window.pressureMs += at - this.window.last
    }
    this.window.last = at
    return at
  }

  tick(): void {
    if (this.mode.kind === 'cohort') {
      this.retire(this.now())
      this.schedule()
      return
    }
    if (this.mode.kind !== 'adaptive' || this.limit === null) return
    const at = this.accountTime()
    const w = this.window
    const elapsed = at - w.start
    const results = w.ok + w.overload
    // Around one observed service retry interval at low volume. Compare
    // adjacent loaded windows, excluding ambiguous transport failures.
    if (elapsed < 120_000 || (results < 12 && elapsed < 360_000)) return
    this.window = windowFrom(at)
    const previous = this.baseline
    this.baseline = undefined
    if (elapsed > 365_000 || w.error || results < 12 || w.pressureMs < elapsed / 2) {
      if (previous) this.select(previous.limit, 'rollback')
      else this.decision = 'hold'
      return
    }

    const perSecond = w.ok * 1000 / elapsed
    const overloadShare = w.overload / results
    const score = perSecond * (1 - overloadShare)
    this.lastSample = { limit: this.limit, perSecond, overloadShare, score }
    if (previous) {
      if (perSecond >= previous.perSecond && score > previous.score * 1.05) this.decision = 'accept'
      else this.select(previous.limit, 'rollback')
      return
    }
    const step = Math.ceil(this.limit / 4)
    const trial = overloadShare >= 0.25 ? Math.max(this.mode.min, this.limit - step)
      : Math.min(this.mode.max, this.limit + step)
    if (trial === this.limit) {
      this.decision = 'hold'
      return
    }
    this.baseline = this.lastSample
    this.select(trial, 'probe')
  }

  snapshot() {
    const at = this.accountTime()
    const oldest = this.waiting.values().next().value
    return {
      mode: { ...this.mode }, limit: this.limit, active: this.active.size, queued: this.waiting.size,
      activeFamilies: new Set(Array.from(this.active, r => r.family)).size,
      waitingFamilies: new Set(Array.from(this.waiting, r => r.family)).size,
      activeCompactions: this.active.size - this.sampling, queuedCompactions: this.compactions.size,
      ...(this.mode.kind === 'cohort' ? {
        ordinarySlots: this.expires.size, admissions: this.admissions,
        draining: Array.from(this.expires.values()).filter(end => end <= at).length,
      } : {}),
      oldestWaitMs: oldest ? at - oldest.queuedAt : 0, deliveryErrors: this.deliveryErrors,
      decision: this.decision, windowMs: at - this.window.start, pressureMs: this.window.pressureMs,
      ok: this.window.ok, overload: this.window.overload, error: this.window.error,
      lastSample: this.lastSample && { ...this.lastSample },
    }
  }
}
