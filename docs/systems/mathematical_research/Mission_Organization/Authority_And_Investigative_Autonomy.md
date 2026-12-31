# Authority, investigative autonomy and informed disagreement

> This reference includes design decisions and earlier execution models. See the [operator guide](../../../operators.md) for supported launch, controls and recovery in the portable edition.

This chapter develops the relationship between Role1's Mission-wide decisions
and investigation executives' continuing scientific responsibility under
[Mission Organization](../Mission_Organization.md). The shared meanings in
[Vocabulary](../Vocabulary.md), the system's proof constitution and the
[research method](../Research_Method.md) retain their force. Role1 directs the
overall scientific undertaking within its effective authority; neither Role1 nor an
investigation executive acquires the power to establish mathematical truth by
organizational decision.

Role1 directs the Mission's wider research commitments. Investigation executives
exercise substantive judgment within those commitments, including discovering
reasons to revise them. Developing mathematics can change what needs deciding,
and an organizational decision can guide the work without settling every
scientific uncertainty. Executives can develop competing accounts of the
same mathematical need. Agreement is unnecessary for either to make a useful
contribution. [Status](../../../operators.md)
distinguishes the selected responsibilities from actual implementation and
deployment.

The relationship is more demanding than assigning strategy to Role1 and
execution to everyone else. Role1 must perform substantive mathematics to
understand the overall possibilities. Executives must make strategic judgments
about how their inquiries should develop. Either can discover something that
changes the larger undertaking. Their distinction concerns responsibility for
the resulting decision, not the permitted scope of mathematical thinking.

## Connected scopes of responsibility

Role1 chooses which sustained inquiries the Mission undertakes, how their
purposes relate, where shared questions need attention and how consequential
commitments should change. Give each executive enough of the wider purpose,
dependencies and constraints to make its own decisions. Respect an independent
opening when sharing the current explanation would defeat its purpose.

An investigation executive develops its own mathematical strategy and
directs the people and effort entrusted to it. It can choose methods, develop
subsidiary questions, recruit researchers within its mandate, test competing
ideas and change course as findings accumulate. It can identify work that
others should pursue and make the case directly to them. It brings a needed
change in the wider commitment to Role1 with its own judgment.

The same responsibility applies when the Host
[provides an executive or changes supervision](Continuity_And_Succession.md#automatic-supervision-and-scientific-direction).
The receiving executive can judge and advance each existing inquiry
immediately within its mandate. It can bring related arguments together
where that helps, keep distinct work independent and seek a strategic
decision where obligations conflict. Neither receiving a mixed group nor
having work that concerns the whole conjecture makes the executive a relay.

An investigation might discover that a property is better understood in another
representation; several apparent conditions arise from one difficulty; a weaker
statement captures the consequential issue; the initial question bundles
different problems; or a construction has a useful feature the assignment did
not anticipate. These discoveries can shape the inquiry. An executive that must
have Role1 rediscover the mathematics and approve every next local question
would lack the judgment needed to carry its responsibility. Role1 would again
be drawn into managing the internal progression of every investigation.

Conversely, investigative autonomy does not give each executive authority to
redefine the Mission's commitments whenever its local work becomes interesting.
An executive may identify a reason to reconsider an entire approach without
possessing final authority over the wider commitment. Role1 may examine a
detailed argument without thereby taking over the investigation that produced
it. Scientific thought can cross organizational boundaries while responsibility
for what the undertaking commits to doing remains intelligible.

A continuing commitment must genuinely guide work while remaining revisable. If
it cannot change when the mathematics warrants change, autonomy becomes
superficial. If it loses force whenever an executive prefers another direction,
Role1's overall responsibility becomes superficial. Sustained investigative
independence and a coherent undertaking are both required.

## Scope follows what a decision changes

The scope of a decision follows what it commits, changes or places in reliance.
It does not follow technical difficulty, duration, the number of workers
involved, the amount of altered assignment wording or prior investment.

A long, sophisticated derivation can remain entirely within an investigation's
purpose. A small normalization correction can affect premises used by several
investigations. Replacing a local argument may preserve the purpose and its
relationships; changing the class of objects being studied may make the
anticipated result unusable by an inquiry waiting for it. These consequences
determine the relevant responsibility.

Almost any useful finding could eventually matter elsewhere. That possibility
alone does not make every investigative choice a Mission-wide decision. An
executive can develop potentially far-reaching mathematics without asking
Role1 to direct every step. Wider coordination becomes consequential where the
work changes the undertaking's organization, what other investigations expect
to supply or use, or the continuing commitments being made.

The boundary therefore concerns actual meaning rather than a fixed size limit
on local changes. A development can require both local scientific judgment and
a wider commitment decision. Preserving that relationship avoids both central
micromanagement and unnoticed changes to shared purposes.

## Deciding what follows a researcher's return

A researcher can bring back an answer, a failed argument or a request for
direction. The executive responsible for that assignment examines what
the work now permits and decides what to do within its mandate. If work is
[still directly assigned to Role1](Investigations_And_Integration.md#placing-researchers-and-balancing-supervision),
Role1 exercises that responsibility until supervision changes or the work
ends. An investigation executive can develop a different question, combine
findings, pursue distinct possibilities in parallel, change an assignment
and discontinue a spent approach while Role1 works on other matters.
To end the researcher's assignment or replace its holder, the executive
brings the proposal and its grounds to Role1.
The executive's contribution includes forming a judgment the researchers and Role1
may have missed.

Suppose the researcher found an estimate uniform on every fixed finite
range. The executive checks where the consumer needs uniformity and finds
that its range grows with the input. It can ask the consumer directly
which rates would suffice, have the researcher bound the dependence on the
range and pursue an alternative way of avoiding the loss. If another
investigation would have to abandon a different promised result to make
that work possible, the executive brings that choice to Role1 with its
own assessment of the alternatives. The executive promptly tells affected
users which estimates they can still rely on. Local work can proceed on
that basis.

When the researcher comes back with a rate, the same responsibility applies
again. Check it against the range the consumer actually uses. A sufficient
rate may permit the application to proceed and free someone for a different
problem. A loss that still grows too quickly may justify a new construction,
another attempt at removing the dependence or a recommendation to end
that assignment.
Communicate the choice to those affected and check whether it changed the
work. The executive can follow this through while Role1 compares unrelated
programs. Where a researcher can act independently, leave that freedom intact.

The disposition follows the actual work and holder.

* A finished attempt leaves the researcher free to pursue the strongest
  opportunity for the Mission, even one outside the old question. Start
  it directly. When a decision really is needed, give the current
  executive the outcome, its support and limits, and the question to
  decide. A final reply leaves the assignment in force. Communicate an
  actual request directly. The executive can
  [examine the original question](Cross_Level_Communication.md#following-a-researchers-return)
  after the researcher has moved on. If a decision needs a missing
  fact, pursue it and give someone responsibility for using it.
* To locate work needing attention, compare `research_coverage` with the
  actual assignment, communications and recorded work. A running holder
  can still need a decision. Read the original argument, answer the
  researcher directly and check the effect on the work. If the
  instructions themselves change, use `revise_assignment` through the
  organization interface and check that the affected work follows it.
* If the current director tries to make a reserved researcher decision,
  the organization owner rejects it during preparation. A confirmed
  `not_executed` leaves the work and holder unchanged. The caller can
  recover that refusal by its original operation ID and take the reason
  to the competent supervisor or Role1. A missing reply or an unresolved
  outcome still needs reconciliation before another attempt.
* A stopped holder can leave useful work without anyone pursuing it.
  Reconcile actual outcomes and applicable holds. When the work warrants a
  replacement, only Role1 can use `prepare_successor`,
  verify the [preparation](Continuity_And_Succession.md#preparation-effective-transfer-and-continuing-command)
  and use `transfer_responsibility` for that assignment. Check that the
  successor actually takes up the work. If the purpose is fulfilled or
  pursuit ends, Role1 distinguishes completion from withdrawal in
  `set_work_state`. Preserve remaining dependencies and unresolved
  mathematics in either case.

A sound decision to stop one line can leave researchers available.
Consider which obligations remain, what work can proceed independently
and where those researchers could contribute next. When a team depends
on another inquiry, check the actual dependence of each task. For
example, one argument might require a particular estimate while another
can investigate an alternative hypothesis or try to avoid that estimate
entirely. Redirect people within the mandate where worthwhile. Where
the useful opportunity requires a change in wider commitment, present
the actual choice to Role1 and continue working within current authority.
An executive owes these decisions even while researchers work independently.

These decisions can reveal the need for [different continuing supervision](Continuity_And_Succession.md#changing-supervision-of-existing-research)
or an entirely new investigation. Role1 judges that wider opportunity.
Neither a return nor a vacant assignment requires a replacement by default.
The test is whether worthwhile work has an effective owner who can act
on it, including opportunities that have yet to become assignments.

## Purpose guides research without fixing an itinerary

A meaningful investigation has an intelligible purpose within the Mission.
That purpose may concern a construction, obstruction, proposed relationship or
approach whose implications remain uncertain. Role1 needs to understand why
sustained attention is worthwhile. It need not know the investigation's
complete development in advance.

In an open problem, discovering how to express a difficulty can itself be major research.
Role1 may establish an investigation precisely because its internal structure
is unclear. An executive's responsibility then includes developing that
understanding. A changed question, representation or intermediate target can
make the investigation more faithful to its purpose, even when its wording and
methods change substantially.

Fidelity concerns that actual scientific purpose, not the first wording of the
assignment. But the broad objective of advancing the Mission cannot make every
new direction part of the same inquiry. Work can gradually acquire a different
purpose while retaining an old name. It may be valuable, but its present reason
for sustained attention must be understood on its own grounds. A convenient
retrospective explanation cannot replace the purpose that actually governed the
earlier work.

Several connected subjects may develop differently:

- the mathematical question under investigation;
- why answering it could matter to the undertaking;
- the continuing responsibility and attention committed to that inquiry;
- the relationships other investigations understand themselves to have with it.

These are aspects of understanding the work, not proposed reporting fields. An
executive can substantially reformulate the question while preserving its
purpose. The same question can remain under study while its original reason
weakens. Mathematics developed for one purpose can reveal another. Changed
wording does not itself prove a changed commitment, and unchanged wording does
not prove continuity of its grounds.

A commitment means a decision to pursue or maintain a body of research, not a
guarantee that its hoped-for result will be obtained. It can be exploratory,
conditional and revisable. This permits ambitious research under profound
uncertainty while retaining an intelligible basis for its pursuit.

The discretion available depends on the responsibility entrusted to the
executive. An investigation expressly concerned with discovering useful
constructions or formulations may move among substantial questions within that
responsibility. A more specifically situated inquiry may concern a particular
obstruction or an ingredient for a shared argument. Describe that
obligation precisely so others know what they can count on. Every
continuing leader and ordinary researcher also has standing authority
to pursue useful mathematics toward the Mission outside that initial
question. A researcher may start independently while the executive
decides how to sustain the new direction. The executive can mobilize
the team immediately while consulting Role1 on wider commitments.
Changing an obligation to others still requires the competent owner.

## Discovery and adoption of a continuing direction

An executive needs room to encounter and examine opportunities the assignment
did not anticipate. It may try another construction, investigate a conjectural
connection or ask a researcher whether a proposed relaxation is meaningful.
Such examination may involve substantial mathematics: deriving consequences,
checking conditions, testing a change of domain or locating the obstruction
that would govern further work.

The executive should not need a complete case for an opportunity before it can
perform the work that could reveal such a case. Recognizing a possibility and
learning what it supplies can be legitimate development within its existing
responsibility. Exploration neither commits the Mission to treating a conjecture
as true nor automatically reorganizes other investigations around its expected
result.

Two achievements nevertheless remain distinct: discovering and understanding a
potentially useful direction, and deciding that the Mission should devote an
investigation's continuing responsibility to that direction. The first informs
the second. The second also concerns other available approaches, shared
dependencies, unfinished commitments and what developed expertise makes
possible elsewhere. Role1's wider responsibility enters through those
consequences.

A promising discovery can deserve immediate development while Role1
considers its wider effect. The executive can put researchers to work
on it, bring in peers who could test it, or develop the idea personally.
Give Role1 the strategic choice if the direction would change commitments
across investigations. Silence leaves that choice open.

If the lead depends on a conjectural connection, say so. While one team
tries the connection on an actual consumer, others can attack the
conjecture, try to disprove it or invent a way around it. An inability to
complete one inference today leaves room for an aggressive attack on the
problem. No additional approval or paperwork is needed to start.

Calling work exploratory does not exempt it from its actual consequences. It
can grow into the inquiry's continuing purpose, require a new contribution from
another executive, displace attention committed to a shared question, or cause
other work to rely on an anticipated ingredient. At that point the development
has wider meaning that cannot remain unrecognized. This is not a formal
classification requirement for each action; it is an obligation to understand
what the research is actually doing.

## Distinguishing reformulation, fulfillment and replacement

Suppose investigation A seeks an estimate \(E\) on a family \(F\), because a
proposed route needs that estimate for objects in \(F\).

If A discovers a representation of \(F\) that makes \(E\) more approachable, the
change can be ordinary development within its responsibility, even if it
requires a major change of technique. It still addresses the intended purpose.

If A shows that the consumer requires only a weaker estimate \(E_0\), establishes
\(E_0\) on \(F\) under the applicable conditions and justifies the revised
consumer argument, it may fulfill the purpose without proving \(E\). Both
meanings must survive: the stronger estimate remains unproved, while the actual
consumer requirement was supplied through a justified revision. Insisting on
\(E\) solely because it appeared in the first assignment could preserve wording
while losing purpose. If understanding \(E\) had a separate purpose, however,
fulfilling this consumer through \(E_0\) would not necessarily exhaust the
investigation.

If A instead proves \(E\) on another family \(G\) without establishing its use on
\(F\), the result may be sound and important but has not supplied the original
ingredient. It might suggest a transformation from \(G\) to \(F\), another route
or reconsideration of the initial construction. The executive can examine those
possibilities. If the proposed continuing work becomes developing a different
route through \(G\), there is a further Mission commitment to consider.

Role1 might redirect A, maintain its original purpose while arranging another
inquiry, pursue only the relationship between the families, or leave the new
opportunity available without sustained attention for now. None changes what
was proved on \(G\). Adopting another direction also does not mark the old
requirement on \(F\) as solved. It can remain open, become unnecessary through
a valid alternative argument or cease to be pursued. Those outcomes are
different.

This example is not a fixed sequence of actions. It shows why changing methods
or finding something useful does not alone decide the authority question. The
effect on the actual purpose and relationships does.

## Gradual development and shared reliance

A commitment can change without a dramatic pivot. An executive examines an
auxiliary question to remove an obstruction; that question reveals a structure;
the structure leads to a conjecture; the conjecture gradually becomes the
inquiry's center while the original obstacle receives little attention.

The development may be excellent science. It may also leave the Mission with an
outdated account of what the investigation is doing and why. The question is not
whether one step was too large or the detour lasted too long. It is whether the
actual current work still serves the continuing responsibility the Mission
understands it to have. The connection may remain strong: developing the
auxiliary structure may be the best route to the original question. Alternatively,
the work may have acquired a different purpose that deserves consideration on
its present grounds. Continuing intelligibility of purpose requires neither a
fixed review cadence nor a justification ritual for every intermediate step.

Shared reliance can change while an investigation's own purpose remains stable.
An executive may still pursue the same objective while discovering that its
anticipated conclusion requires an additional condition, narrower parameter
range, different object class or different form of control. Another inquiry may
be developing a consumer around the former formulation. Role1 may have
understood the two as potentially compatible.

The executive does not need authorization to recognize or state the corrected
mathematics. Its consequence must nevertheless reach the undertaking's
understanding of the relationship. Other work should not proceed using a
description the producer knows is inaccurate. This does not prohibit conditional
separation: a consumer argument can develop while a required ingredient remains
unknown. What must stay truthful is the condition being investigated and what
is actually available.

Role1 may judge that separate inquiries should continue, that compatibility
deserves its own examination or that a purpose should change. The finding
supplies grounds for coordination, not a single mandatory organizational
response. The same responsibility applies positively when an unexpected use
becomes available or a revised consumer no longer needs a stronger ingredient.
Delivery of information alone does not accomplish the scientific integration.

## Informed wider direction and truthful correction

Role1 considers consequential commitments using the investigators' developed
understanding and its own command of the Mission-wide position. The existing
assignment has no special scientific weight merely because it came first. A
better opportunity may justify changing it. A worthwhile opportunity that
can proceed independently can receive its own assignment alongside the
current commitment. An unmet prerequisite or a real conflict for the same
resources can justify keeping an alternative available until circumstances change.

Relevant understanding can concern what new work could enable, what remains
unknown, which old purpose would be left unfinished, what others expected from
the inquiry and where its expertise is especially useful. These are
relationships to reason about, not a mandatory proposal template. Role1 must
also be able to recognize that an original purpose has lost its basis, without
requiring an executive to maintain it through increasingly indirect explanations.

An executive may know that an apparent redirection would abandon a nearly
understood mechanism, invalidate a necessary construction choice, or duplicate
work already settled in the inquiry. Those are consequential grounds for Role1
to examine and potentially revise its judgment. Conversely, the executive may
not yet understand a change elsewhere that substantially weakens its original
purpose. Neither the wider perspective nor the deeper local perspective is
automatically sufficient. Role1 carries responsibility for the wider decision;
the executive contributes the substantive expertise and judgment it requires.

Organizational authority never licenses a knowingly false account of the
mathematics. A demonstrated defect must not remain described as a sound argument
because Role1 selected the route. An unproved condition must not be treated as
discharged. An unresolved objection must not become a refutation because it
challenges the preferred direction. Support determines mathematical meaning;
rank does not.

An alleged correction is itself subject to examination. A challenge cannot be
dismissed by hierarchy, and expertise cannot make it correct by assertion. A
material unresolved challenge may warrant attention without establishing
falsity. The [composition and correction account](../Research_Method/Composition_And_Correction.md)
owns the distinctions between lost support, narrowed results, surviving uses
and refuted conclusions.

Scientific correction changes what can truthfully be relied on. Role1's
coordination determines how the undertaking responds to that changed position.
Consequences may take further work to understand; correction of affected
reliance cannot wait for a complete reorganization. Unaffected arguments can
continue, conditional work can remain conditional and repair can proceed while
acknowledging the open gap. A defect in one inference does not erase independent
valid results or require unrelated inquiries to stop.

## What a disagreement concerns

Role1 and an executive can disagree about validity, available support,
applicability, the possibilities an application creates, or the prospective
value of different research directions. These subjects may coexist, but do not
call for identical treatment.

For example, an executive may explain that an improved bound does not remove a
uniformity condition still needed for a later exchange of limits. This is a
question about the argument. Role1 cannot establish the missing implication by
declaring the new direction preferred. Once both agree on the remaining
condition, they may still differ about whether pursuing it deserves sustained
attention. That is a research-choice disagreement under uncertainty.

Role1 should understand which grounds the executive advances. Repeating a
priority decision does not address an invalid inference. Treating every
difference of research forecast as a mathematical error does not address it
either. Capable investigators may reasonably prefer different approaches even
after they understand each other's grounds.

Objections must be examined at their actual strength. A purported counterexample
may lie outside the domain; a supposedly missing premise may already follow
from available mathematics; an incompatibility may concern an abandoned
formulation. Conversely, a short objection may expose a defect in an extensive
argument. Neither subordinate status nor time invested settles correctness.
Focused examination should address the consequential uncertainty: the exact
inference, an existing justification, a missing condition or corrected scope.
It does not automatically require a new independent investigation of the whole
route.

Accepting an objection is different from accepting the executive's preferred
response. Suppose an additional condition \(H\) is genuinely required. The
executive may think \(H\) accessible and the route especially promising; Role1
may see a better opportunity elsewhere. Role1 might instead judge \(H\) itself
worth investigating while the executive prefers abandoning the original route.
The correction does not decide every subsequent choice. A participant can be
right about the mathematics without being right about the best commitment of
continuing attention. Role1 can make a defensible choice while correcting the
mathematical explanation it first gave. Neither participant must be wholly
right or wholly wrong before the Mission can proceed.

## A weaker consumer, a stronger ingredient and a disputed redirection

Suppose A pursues a strong estimate \(E\) because B's proposed argument appears
to require it. B develops an argument using only a weaker estimate \(E_0\), and
Role1 proposes redirecting A. A's executive believes continuing toward \(E\)
is warranted.

Three different contributions may be inside that objection. First, B may still
use \(E\) implicitly at a later step. The claimed removal then needs mathematical
examination; a preference for the weaker route cannot answer it. Second, the
revision may be sound while \(E\) supplies another consequential application
Role1 has not understood. That is a positive reason for considering continuation.
Third, both participants may understand the available applications and still
judge their prospective value differently.

Role1 considers the actual case for continuation, the case for redirection and
the wider position. It may continue A, redirect it, arrange focused examination
of the disputed connection or change the organization of attention. The design
does not select an outcome in advance. It preserves the meanings through the
choice: the \(E_0\)-based consumer is valid only if its requirements are justified;
an unresolved \(E\) remains unresolved; another sound application of \(E\) remains
possible even if not selected; and a demonstrated defect cannot be ignored
because the preferred redirection depends on the argument being sound.

The analogous construction case is that A supplies weaker \(G_0\) while strong
\(G\) requires a distinct obstruction to be overcome. Locally, A can examine the
obstruction, clarify \(G_0\), seek another construction or determine whether
stronger \(G\) is intrinsic to the method. If B shows that the actual consumer
needs only \(G_0\), Role1 must consider whether that resource really matches B's
conditions, whether \(G\) has other consequential uses, whether understanding
the obstruction is independently valuable, and where A's expertise now matters.
The application may itself remain uncertain. Continuation, changed purpose,
a focused contribution to B or conclusion of A can each be warranted. The wider
decision concerns more than the natural next step visible from inside A.

These cases constrain meaning; they do not prescribe a compulsory review cycle
for every finding. They also preserve the value of difficult work that has not
yet yielded the hoped-for strong result.

## Command sufficient for choice, without certainty or consensus

Role1 needs sufficient mathematical command to make the actual decision, not
enough rhetorical force to win an exchange. It should understand what an
executive believes redirection would lose, what the alternative could enable and
which uncertainties materially affect the comparison. That may require further
explanation or focused mathematical examination. The
[mathematical-command account](Visibility_And_Mathematical_Command.md) develops
warranted reliance on distributed expertise without personal reproduction of
every derivation.

Understanding those grounds does not require agreement on the forecast. Role1
need not prove that the chosen direction is globally optimal or that every
unselected alternative is inferior. Otherwise central decision responsibility
would exist in name while commitments remained indefinitely unsettled. Repeatedly
debating an understood preference is not necessarily improving the choice,
although an unanswered consequential objection cannot be closed merely by
restating the priority.

Role1's own lack of understanding must remain visible. It may not yet know
whether an objection defeats a direction, affects only one argument or is
irrelevant to a proposed use. Authority does not remove that limitation. It can
seek precision, inspect the mathematics, arrange focused work or choose a course
whose warrant does not depend on settling that issue. Investigating whether
\(H\) holds, developing an unaffected part of an approach or pursuing another
question while preserving an unresolved connection can all be substantive
responses.

Actual reliance must match the uncertainty. A commitment called conditional
cannot direct downstream use of its disputed premise as established. Nor does
the word conditional establish that an inquiry deserves attention: Role1 still
needs a reason for pursuing that uncertainty and an understanding of what its
resolution could change. This permits ambitious work without converting hoped-for
consequences into available mathematics.

## Developed expertise and prospective value

The executive's case for continuation may embody more than attachment to an
assignment. It may have developed command of a difficult structure, identified
superficial obstacles or brought earlier results to a point where they can now
be used together. That accumulated capability can change what further work is
feasible. Role1 should take it seriously rather than discounting it because it
is concentrated in one investigation; sustained depth is a purpose of this
organization.

Investment already made does not establish that continuation remains worthwhile.
Developed command can reveal weakening prospects or that the same expertise is
more useful under another question. The relevant issue is its prospective
mathematical consequence. In mathematical research, immediate productivity, recent output and
visible novelty are inadequate general substitutes for judgment. Difficult
sustained inquiry can deserve substantial attention; a broad reframing can be
more valuable than another local improvement. Role1's wider perspective and the
executive's deeper command must inform the choice together in the actual
research position.

## Operative decisions and faithful investigative judgment

A commitment decision needs to be clear enough that the executive understands
the purpose it is now responsible for developing and how it relates to other
work. A vague instruction to prioritize another route can leave whether the old
inquiry continues, who owns a shared question or what the executive should now
develop unresolved. The Mission must not appear to have chosen while its
participants operate under incompatible meanings of that choice. The required
clarity concerns the actual consequence, not a fixed proposal or command schema.

Role1 can close the commitment decision without claiming uncertainty has
disappeared or requiring unanimous agreement. It may choose continuation,
redirection, focused inquiry or the end of a commitment while preserving its
mathematics. Investigative autonomy is not permanent immunity from such a
decision, and an executive's unchanged preference is not a permanent veto.

Faithful execution does not require false agreement. An executive may retain a
different view of prospective value while conducting the selected work with
full scientific judgment: improving its formulation, examining difficulties,
recognizing alternatives and developing the mathematics competently. It must
not quietly maintain a displaced commitment under another label, or treat every
difficulty as vindication of its prior preference. It must also never be required
to defend an invalid argument or suppress a consequential qualification.

New defects, missing premises and unexpected opportunities remain admissible
scientific contributions after the choice. The executive remains responsible
for understanding and developing the work, rather than for vindicating Role1's
decision. The selected purpose guides actual activity; substantive judgment
continues within it; consequential findings remain capable of changing it.

## Preserved alternatives, reconsideration and truthful disposition

An unselected position can retain useful scientific substance: its available
mathematics, proposed opportunity, reasons it seemed promising, unresolved
conditions and material objections. That is different from an indefinite demand
to reverse the choice. An alternative must not become parallel authority over
the current assignment. The executive should not have to repeat the same case
at every opportunity to keep its mathematics from being lost; useful content
belongs in the Mission's cumulative understanding.

Later work may supply a previously inaccessible estimate, expose another
consumer or undermine the selected route's rationale. Preserved grounds allow
reconsideration from a stronger position rather than from a caricature of a
rejected idea. A choice not to pursue a direction now does not establish that
it is inaccessible, unimportant, false or permanently excluded.

Reopening follows consequential grounds. A failed premise, resolved relationship,
changed mathematical access, new application or overlooked consideration can
change the comparison. New external evidence or a theorem is not always needed:
an earlier objection may only now be understood correctly. Role1's prior decision
does not itself answer that objection. Conversely, an unchanged preference does
not automatically require a new decision round. A disappointing outcome does
not by itself show that an earlier choice was unwarranted; reasonable research
under uncertainty can fail. Examine both the grounds available then and what
has changed or become understood since.

Redirection must preserve the old purpose's actual disposition. An open statement
remains open. A valid reformulation can remove its necessity for one argument
without proving it. A construction excluded under specified conditions retains
that scoped obstruction. Setting an inquiry aside for another opportunity is a
research decision, not mathematical resolution. Independently valid results
remain usable even if their original motivation fails or is displaced.

This truthful continuity supports cumulative capability. Future investigators
can understand why the earlier work did not supply its anticipated consequence,
reuse what it did establish and distinguish genuinely new access from a renamed
unresolved requirement. Closure and reconsideration serve the same continuing
purpose: sustained work responsive to the mathematics, without either perpetual
debate or immunity from correction.

## Relationship to execution and remaining choices

The responsibility relationship governs concrete communication, intervention,
contribution and succession described by [Mission Organization](../Mission_Organization.md).
Direct visibility does not itself transfer an investigation. A conversation with
a helper and a change to that helper's assignment have different consequences.
Whichever supported action is used, the executive must not be left responsible
for work being driven by incompatible directions whose effects nobody
integrates. Equally, an executive's contribution to Mission-wide reasoning does not
acquire Role1's commitment authority simply by addressing a global question.

These principles do not fix the number of investigations, resource shares,
an interruption cadence, exact command fields or a software classifier for
scientific relevance. Concrete interfaces must express their actual force and
authority without converting every local development into an approval gate.
Current implementation limits remain facts to change or work within through
their actual owners; they do not narrow the selected target by implication.

Role1's decisions and investigative autonomy thus remain connected without
collapsing into either central control of every question or disconnected local
preferences. The design preserves a sound result through changed purpose, a
warranted commitment through genuine uncertainty, and an executive's scientific
judgment through a decision it did not prefer. These distinctions enable the
Mission to sustain difficult mathematics while revising what it undertakes.
