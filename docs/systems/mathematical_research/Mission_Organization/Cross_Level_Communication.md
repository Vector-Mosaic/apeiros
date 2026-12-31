# Cross-level communication and continuing responsibility

> This reference includes design decisions and earlier execution models. See the [operator guide](../../../operators.md) for supported launch, controls and recovery in the portable edition.

This chapter develops direct scientific engagement within the selected
[Mission organization](../Mission_Organization.md). Role1 can examine and
engage with subordinate work at the level useful for its mathematical purpose.
What an interaction changes—understanding, a claim, an assignment, a priority
or continuing responsibility—must remain intelligible to the participants
whose work depends on it.

Direct contact can improve mathematical understanding. Coherent responsibility
makes that understanding usable within the continuing work. Role1's access is
not limited to what executives select for reports, and an executive must remain
able to understand, direct and synthesize the investigation it owns. Researchers
and helpers contribute judgment, including qualifications their original
assignments did not anticipate. These are mutually supporting properties.

The [visibility and mathematical-command account](Visibility_And_Mathematical_Command.md)
owns the grounds for Role1's understanding; the
[authority account](Authority_And_Investigative_Autonomy.md) owns the relationship
between Mission-wide decisions and investigative autonomy.
[Sustained attention](Sustained_Attention.md) explains how deep involvement
remains compatible with Mission-wide work. This chapter applies those meanings to
communication. It specifies the selected scientific target, not a claim of
complete current tooling, and does not silently select message schemas,
interruption powers or new record-changing permissions.

## Communication paths and responsibilities differ

Role1 can inspect a helper's derivation because it matters to another inquiry.
It may ask the helper directly about an exact normalization, assumption or
construction. The helper may be best placed to explain its own argument;
forcing every question through the executive and researcher can obscure
meaning and add unnecessary work.

Direct examination does not make Role1 the helper's continuing research lead.
It does not remove the researcher's responsibility for the work it delegated,
or the executive's responsibility to understand and synthesize its inquiry.
It also does not establish that the executive has already considered the
consequence Role1 notices. Depth of examination and ownership of continuing
development remain different matters.

The path taken by an exchange cannot conceal its effect. If Role1 changes what
a helper should pursue, displaces an assignment, changes an expected result or
introduces a new inquiry, the executive cannot remain coordinating as though
nothing changed. Role1 can reach the mathematics directly; consequential
changes to ongoing work must remain coherent with those responsible for it.

The executive need not mediate every clarification. It does need the meaning
that affects its inquiry's purpose, expected contributions or dependencies.
No one should be left choosing between incompatible directions without
understanding whether one supersedes, qualifies or merely asks about another.
The actual decision and its scope govern. Recency, tone or rank alone cannot
explain those relationships.

## Working directly across investigations

Contact the people who can use or challenge the finding. Researchers can
compare arguments directly across investigations. Executives can work out
what one inquiry can supply to another and make the respective local
decisions in parallel. Neither exchange requires Role1 to relay it. Send
ordinary returns and requests for direction to the current executive. Bring
changes affecting another person's work directly to that person as well.
Keep the responsible executives informed of what changes and what others
still need. A local decision can take effect while a distinct
[wider question](Sustained_Attention.md#information-arrival-and-deliberate-examination)
is with Role1. Anyone can raise a material objection directly with Role1
without an intervening executive's approval.

The supervising executive coordinates local work, including major
calculations. Size alone calls for no routine report or approval from
Role1. Coordinate directly with other users of the result or resources.
Bring consequential choices about shared effort to Role1. Preserve
actual execution permissions, limits and custody.

When the executive recommends ending a researcher's assignment or
replacing its holder, send Role1 the proposal and grounds through the
existing communication channel. Explain what should survive the change
where it matters. Role1 can also initiate the decision directly.
The supervisor and researcher keep pursuing useful work meanwhile.

Bring consequential disagreements that local action cannot resolve,
changes to shared commitments and questions of overall strategy to Role1.
An integrity concern can go there immediately, including a concern about
the current supervisor. Preserve each required formal alert, correction
and independent review route. A message to Role1 cannot substitute for
any of them. Moving a family to another executive changes who owes the
next routine decision while all these paths stay open.

For example, a researcher learns that a calculation omitted an endpoint.
The author can contact the person using the resulting count with the exact
revision, omission and known consequence. The recipient may have excluded
the endpoint independently. If so, that use can survive even while another
requires correction. Each executive can address its own affected work.
If a change to the shared objective becomes necessary, Role1 has the
specific implications and the executives' judgments to consider. A message
to the person running the calculation confers no power to stop it.

Use `rh_mission_message` within the applicable roles and exposure boundaries.

* Address a `participant` for that person's contribution or a
  `responsibility` for its current holder. After a
  [change of supervision](Continuity_And_Succession.md#changing-supervision-of-existing-research),
  check the assignment's current responsibility and any surviving explicit
  obligations. A message to the old responsibility follows its holder even
  if the work moved elsewhere.
* Send an actionable request, objection, [return needing a decision](Authority_And_Investigative_Autonomy.md#deciding-what-follows-a-researchers-return)
  or handoff directly. Include the exact sources and the step affected
  where useful. Normal attention requests input. Use `next_input` for
  timely attention. A `report` is retained for inspection without asking
  the recipient to act. Routine progress can stay in the scientific record.
* If delivery matters, reconcile uncertain presentation through the
  original message. A sender can check an exact participant's
  `delivery_receipt` with `read` and `receipt_only=true`. A personal
  message stays addressed to that person through a change of holder.
  If the intended effect still needs a different recipient, establish
  who can act and address that recipient separately. Check the resulting
  reasoning or action where the consequence warrants it.

The order in which instructions arrive can differ from the order in
which the decisions took effect. Use the current assignment or mandate
for direction. A superseded status or brief in the mailbox remains
available for its original reason and commitments. Follow
`direction_context.read_current` through `rh_mission_organization` when
supplied. An attention note cannot reinstate an earlier direction.
An independent correction, objection or promise in correspondence
still deserves consideration on its own terms.

Keep independent openings and formal review conditions intact. A useful
exchange can expose a shared assumption. Preserve that exposure when
judging whether the resulting arguments provide independent support.

### Following a researcher's return

An unanswered question can survive a message, another turn, a change in
supervision or a correction to the research. The current executive can
compare the original question with the response and subsequent work.
Role1 can inspect the same history across investigations. For example,
a researcher who has resumed on another question can still need a
decision on the first one.

Detailed `research_coverage` can include historical `host_handbacks`.
They preserve earlier accounts of dependencies and the original
researcher's reports. The request time may be approximate or unknown.
To inspect one directly, use `rh_mission_message` with `operation: "list"`,
the original researcher as the `participant` target, `view: "reports"`
and the exact reference
`{"kind":"research_handback","assignment_id":"<assignment ID>"}`.
Read the full report by `message_id` and the subsequent correspondence.
An earlier message remains at its original destination.

Current researchers pursue promising work independently while returning
a decision to the executive. Act directly on a question you can resolve.
Use the organization interface to change assignments. Check the effect
where it matters. An earlier note can help recover an action. It cannot
show by itself that the decision reached anyone or resolved the question.
No acknowledgment or new note is required.

## Different effects within the same exchange

The same conversational channel can carry materially different acts:

| Interaction | Consequential meaning |
|---|---|
| Examine recorded work | Obtain an assignment, argument, result or activity without thereby changing its ownership. |
| Contribute mathematics | Offer an argument, objection, construction or connection whose status follows its actual support. |
| Request clarification | Seek understanding of existing work; answering may expose unresolved mathematics. |
| Commission work | Ask for additional investigation or examination. |
| Direct an adjustment | Change what is pursued, relied upon, prioritized or coordinated. |
| Transfer responsibility | Change who sustains an inquiry's development and continuing judgment. |

These are distinctions of meaning, not proposed message categories or mandatory
stages. One exchange can move between them: clarification can expose a missing
theorem, a contribution can suggest an assignment, and examination can expose
a reason to revise a wider commitment. The consequential change in meaning
must be recognized.

Four relationships help explain the effects without forcing them to change
together. Mathematical understanding and support concern what is known,
conditional, suspected, corrected or newly connected. Active research concerns
what someone is actually examining or developing. Commitments and expectations
concern what the Mission asks an investigation to pursue and what other work
expects from it. Continuing responsibility concerns who sustains the inquiry
and makes its ongoing investigative judgments.

A clarification can improve understanding without changing an assignment. A
correction can qualify another investigation's use while leaving the original
result sound. A priority change can leave the purpose and executive intact.
Role1 can contribute substantially without acquiring continuing ownership.
Communication is therefore not adequately described as either information
only or a new order. The actual relationships determine what changed.

## Clarification, new research and covered initiative

Consider these requests:

> Which normalization did you use in this derivation?

> Does the conclusion also hold under the normalization used by investigation B?

> Investigate whether the conclusion survives that change.

> Use B's normalization for the remainder of this work.

The first may be answered from existing work. The second may have an available
answer or reveal a substantial new problem. The third commissions examination.
The fourth can change direction and assumptions throughout an investigation.
Wording alone does not determine all their effects.

A participant can explain that answering a request needs new mathematics.
Role1 should understand that actual work rather than assume a simple-looking
clarification has negligible consequences. Recognizing a question does not
automatically commission all the research it could generate. Nor must a worker
stop reasoning the moment an answer is no longer immediately available.
Examining implications, checking qualifications and following useful
observations can already belong to the entrusted inquiry.

Checking a missing condition may be part of completing an assigned argument;
developing another construction for a different investigation may change a
commitment. A helper may find a cleaner proof, a researcher may discover that
two questions should be studied together, and an executive may choose a
different intermediate construction while remaining faithful to its purpose.
These are normal uses of investigative judgment, not reasons to request new
permission at every step.

At the same time, mathematical interest or possible eventual relevance to the target
does not make every continuation part of every assignment. That would erase
the distinction between an investigation's purpose and the Mission's goal.
The question is whether the development advances or responsibly revises the
entrusted work, or changes a commitment around which others are coordinating.
Duration, difficulty, novelty and reply length do not settle that boundary: a
difficult proof can be central to the current inquiry, while a short change of
assumptions can make its output unsuitable for its intended consumer.

Covered initiative remains available. A consequential change may also be fully
authorized and still need to become understood by those it affects. Authority
to decide and coordination of the decision's consequences are related but
different achievements.

## Mathematical contribution and organizational direction

Role1's mathematical contributions retain their own basis. A conjectural
connection is conjectural. A proposed proof can contain a gap. An apparent
defect can be mistaken. A direction to investigate a proposition does not
establish it or require the investigator to find it true. Organizational rank
does not supply mathematical support.

This is particularly important because a suggestion from Role1 can acquire
more practical force than intended. “Perhaps the weaker condition is enough”
may offer a possibility, ask for examination, or form part of an actual
redirection. It must not silently become an instruction to rewrite an argument
as though sufficiency were established. Conversely, an actual decision to
change a commitment must not remain indistinguishable from speculation.

Treating every question as hypothetical would also be wrong: ordinary language
often expresses real direction through questions. Role1 should make
consequential intent understandable. Recipients interpret it in the actual
context and expose a material ambiguity where it changes what they do. They
need not demand authorization for every inference.

For example, a participant may explain that the existing argument does not
answer a question, that some examination fits within its current work, but
that a stronger version would displace the construction currently being
developed. This supplies substantive grounds for deciding what to pursue. If
Role1 then clearly directs the new priority, the decision has real force;
investigative autonomy does not turn a legitimate Mission-wide decision into
an optional suggestion. Its anticipated mathematical outcome remains open.

The same separation protects upward communication. A helper can understand a
technical limitation more precisely than Role1. An executive can identify a
consequence Role1 overlooked. A worker may recognize that a request changes the
object, assumes unavailable mathematics or conflicts with an intended
consumer. That information can revise the direction without transferring
Mission-wide authority to its author. The recipient contributes judgment,
rather than merely decoding an instruction.

A concern must not become scientifically inaccessible because an intervening
executive assesses it differently. Equally, reaching Role1 does not establish
the concern's correctness or give its author control over Mission commitments.
The argument and its consequences remain to be understood. Role1 retains the
wider decision and needs command of its consequential qualifications.

## Scope of changes and coherent expectations

When Role1 changes ongoing work, the executive needs the consequential meaning:
what is now pursued, what remains in place and how the change bears on purpose
or dependencies. This is not an executive veto. It is necessary for coherent
execution. An executive cannot coordinate an investigation whose helper is
following an undisclosed alternative assignment while other work still expects
the original result.

Nor can Role1 make contradictory expectations harmless merely by possessing
authority over both. If one participant develops a replacement while another
still relies on the abandoned contribution, the wider decision has not been
made usable across the affected work.

The scope needs to be understandable without a complete new plan. Compare:

> Examine whether the estimate supports the growing-parameter application.
> The fixed-parameter result remains the investigation's required contribution.

> Prioritize the growing-parameter application. The fixed-parameter extension
> is no longer the contribution this investigation is currently asked to develop.

The first adds examination while retaining the existing commitment. The
second revises it. Neither requires Role1 to dictate proof steps, and neither
automatically changes the executive. The relevant purpose, status of the prior
expectation and affected reliance must be clear enough for the executive to
exercise substantive judgment under the direction.

Executives can contribute consequences to this decision: the new regime may
change the object, the original contribution may remain necessary elsewhere,
or the alteration may remove the property making a construction useful. These
are mathematical grounds for Role1 to consider, not procedural vetoes.

## An exchange can change understanding, reliance and assignment separately

Suppose a helper has established, for a nonnegative error quantity,

\[
0\leq E_n(T)\leq \frac{C(T)}{n}
\]

for each fixed admissible \(T\). Its investigation needs convergence at a
particular fixed \(T_0\), and the estimate supplies that result. Role1 sees a
possible application where \(T=T(n)\) grows with \(n\), and asks whether the
bound supports it.

The helper might find that the existing proof already controls \(C(T)\)
appropriately. The exchange then recovers useful mathematics that the report
did not make apparent. The original assignment can remain unchanged.

Alternatively, the proof may provide no suitable control along the sequence.
The displayed estimate would supply the desired conclusion if, for example,

\[
\frac{C(T(n))}{n}\longrightarrow 0,
\]

but that condition may be unestablished. The exchange has identified a new
question, not answered it. The helper may be able to pursue it within the
current remit, or obtaining the bound may require substantial work that changes
priorities. Role1 can commission that work, have another investigation examine
the application, or retain the possibility without selecting it now.

There is a separate consequence if another argument was already using the
fixed-parameter estimate as though it justified the moving-parameter
conclusion. That reliance must become accurate before a replacement inquiry
has been selected. The cited estimate does not supply the asserted conclusion
without the missing control. This does not refute the actual convergence:
the error may tend to zero for another reason or a better estimate may prove
it. The fixed-parameter theorem remains sound within its established scope.

One exchange can therefore recover existing mathematics, expose additional
research, identify missing support in a current application and provide a
reason to change priorities. These are distinct consequences at potentially
different times. The correction does not itself select repair, an independent
argument, conditional continuation, a revised approach or another opportunity.

The same distinction appears when a researcher is pursuing \(G\), a helper
has supplied subsidiary mathematics, and Role1 notices that it may supply
\(G_0\) needed elsewhere. Clarifying an existing proof of \(G_0\) need not
alter the \(G\) assignment. If additional mathematics is needed, its pursuit
may be covered initiative or a consequential new commitment. Prioritizing
\(G_0\) can revise the investigation, but cannot mark \(G\) complete.
Role1's recognition of the opportunity does not require it to manage every
subsequent step. Valid content survives each organizational choice.

## When intention, interpretation and actual work diverge

Role1's intended request, the recipient's understanding and actual work, and
the expectations of the investigation and its consumers can differ.
Role1 may intend a brief clarification; a helper may begin a substantial
proof; the executive may continue expecting the original contribution.

The absence of an intended formal redirection does not make the practical
change disappear. The work having started does not make it authorized or
worth continuing. Delivery alone does not resolve either issue. Intention
matters to what was authorized; interpretation explains what happened;
actual work and dependencies determine what now needs attention.

The Mission should recover a coherent understanding and decide how the work
continues. It might adopt the new inquiry, place it elsewhere, narrow it so the
original purpose remains served, or restore the earlier focus. Useful
mathematics produced during a misunderstanding retains its actual content.
It should not be discarded simply because coordination was mistaken, and its
existence does not decide the new commitment or retroactively fulfill the
original objective.

The reverse divergence matters too. A recipient may fail to recognize an
actual direction. Role1 cannot assume that an investigation changed merely
because it sent a message whose consequential meaning was unclear or did not
reach the work. Where the difference affects reliance or commitments, the
participants must reconcile meaning and actual effect.

## Cumulative contact and undeclared responsibility

A series of small exchanges can materially reorganize work without one
dramatic instruction. Role1 may ask a helper about a related case, then a wider
range, then another representation and a possible connection. Each question
can be reasonable while their combination moves the helper into an inquiry
with a new continuing purpose.

That development can be productive. The problem is leaving it unrecognized.
The executive may still coordinate around the old result. Role1 may be
selecting every next step while describing its involvement as clarification.
The helper may face incompatible expectations or be carrying a new
investigation without recognized continuing responsibility.

The response follows the developed situation. The inquiry might belong within
the existing investigation under a clarified purpose, need responsibility of
its own, fit elsewhere, or have reached a point where the executive can resume
its substantive development. There is no fixed number of messages that
establishes this boundary.

Deep participation does not automatically transfer ownership. Equally, an
accumulating pattern does not remain occasional clarification merely because
it is called that. A transfer concerns who is expected to sustain development
and make the relevant continuing judgments. It can concern a particular
question without transferring the whole investigation or changing other
responsibilities. The mathematical history and actual established content
remain unchanged by the transfer itself.

This relationship protects Role1's attention as well as executive autonomy.
Role1 must be able to engage deeply without silently collecting continuing
management of several investigations. Recognizing cumulative changes in the
work is part of preserving the intended organization.

## Truthful correction and the scope of coordination

If an exchange establishes that an inference is unsupported, the Mission must
not continue representing it as established while waiting for a new plan.
A possible defect remains different from a demonstrated one, and a serious
unresolved objection may alter warranted reliance without proving falsity.
“This application is not justified by that estimate” differs from “this
application is impossible.”

The immediate requirement is accurate reliance. Broader decisions may need
further work to determine whether the issue affects a local argument, another
consumer or the entire route. An executive may preserve independent support,
organize inquiry around the missing condition or revise its purpose. Unaffected
mathematics can continue. A qualified restricted result remains available.

The relevant grounds and scope need to reach affected executive and Role1
judgments. That does not require Role1 personally to perform all examination,
every participant to read every conversation, or a Mission-wide suspension.
It also does not grant every participant unrestricted powers to alter records,
interrupt another execution or redirect unrelated work. Scientific correction
and the exact authority to perform an effect remain distinct.

Consequential shared understanding is necessary; universal prior agreement is
not. A helper's explanation of notation may require no circulation. A change
to an output another researcher awaits plainly affects more than the immediate
conversation. Information should reach those whose reasoning, assignments or
expectations depend on it at a time that permits its intended consequence.
An imminent reliance on a qualified claim calls for attention at that
reliance; a longer-term possibility can permit deliberate examination.
Message arrival and novelty alone do not determine urgency.

During partly understood change, preserve uncertainty honestly. Do not invent
an agreed replacement objective, continue treating disputed support as
available, or cancel unrelated work simply to remove ambiguity. Coherence does
not require every part of the Mission to change simultaneously. Each part must
reflect the consequence that actually applies to it.

## Understanding and evidence of effect

Shared understanding should be sufficient for the responsibility exercised.
An executive does not necessarily need every transcript. It needs the meaning
required to direct and synthesize its inquiry. Sometimes a clear revised
priority suffices; sometimes the supporting argument, assumptions or
relationship need examination. Role1 likewise needs command of the consequence
for its wider decision, drawing on executive interpretation and direct sources
without repeating every local proof.

Delivery, acknowledgment and successful coordination remain distinct. A message
can arrive without its significance being understood. A worker can acknowledge
direction while continuing under an incompatible expectation. A useful
clarification can succeed without any assignment changing, because its purpose
was understanding.

Evidence follows the actual interaction. An exact explanation can answer where
a condition entered a derivation. Changing an investigation's objective needs
a coherent basis for believing that the affected work now proceeds under it.
This is not an acknowledgment ritual after every exchange. Where uncertainty
matters, resolve it through the actual account of the work rather than treating
transport success as the scientific or organizational outcome.

Recipients also help establish what an adjustment can accomplish. A helper
might explain that a stronger estimate concerns another family of objects and
would not replace the result the executive needs. Role1 may select that new
inquiry for a different wider reason, the executive may find a connection, or
the clarification may expose a mistaken understanding behind the request.
The organization benefits when such judgment can change direction. Treating
authority as a demand to conceal qualifications or manufacture the expected
result would defeat that benefit.

## Specialized roles and applying boundaries

General direct engagement does not erase the purpose of deliberately
independent review. A collaborative conversation can change a reviewer's
exposure; an instruction can change the question examined. Those changes
affect what the resulting work can establish about independence and the
original target. Role1 cannot restore an independence condition by declaring
it intact. This does not make all clarification impermissible: actual role,
exposure and consequence determine the boundary. The existing A1 and Admission
owners retain their exact independent jobs, claims and authority.

Visibility into recorded work is not automatically permission to influence
every process that produced it. The concrete interfaces must preserve the
distinctions among inspecting, asking, contributing, directing, interrupting,
changing shared records and transferring responsibility. Exact powers and
runtime mechanisms must implement the accepted responsibilities rather than
derive from the mere presence of a hierarchy or an available tool.

The selected organization permits direct scientific engagement and meaningful
initiative while keeping consequential effects coherent with continuing
responsibility. Contributions are judged by support, covered work can develop
without repeated permission, legitimate direction has real force, and changes
in reliance need not await a complete replacement strategy. Direct
participation does not silently transfer ownership; formal ownership does not
excuse ignorance of work that has materially changed. Where declared and
actual work diverge, the Mission recovers a truthful arrangement while
preserving useful mathematics.

This target does not require compulsory routing through every intermediary,
universal acknowledgments or constant intervention. Implementation must make
the actual meanings reliable through its selected interfaces and execution
arrangement. Preserve the original sender, work and relevant exposure when
comparing accounts. A shared source or copied argument can explain agreement.
Reports from different participants alone cannot establish independent
discovery.
