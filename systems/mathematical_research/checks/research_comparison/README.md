# Compare what researchers can establish

Suppose two solvers start with the same question. One sees an earlier observation.
Does it help them prove something stronger? The paired protocol makes two
packets per question, holds later evidence back and assigns random labels
for independent review. The [example](example.json) contains four synthetic
arithmetic questions. “Unresolved” means that the packet supplies no later
resolution. These are teaching examples.

From the root of a source checkout run the following commands.

```sh
umask 077
kit=systems/mathematical_research/checks/research_comparison
work=$(mktemp -d)
python3 -IB "$kit/compare.py" prepare --plan "$kit/example.json" --run "$work/trial"
python3 -IB "$kit/compare.py" status --run "$work/trial"
python3 -B -m unittest discover -s "$kit"
```

The test suite runs both protocols with scripted responses. The prepared
trial is yours to fill. Keep one trusted operator and a private directory.
Give each solver only their own JSON packet from `trial/packets`. Keep
the plan, mappings and worksheets private. Check free text for inadvertent
clues before sharing it. Preserve missing responses and disclose any
unequal resources, shared authors or exposure to other material.

Collect responses in a copy of `trial/form.json` named `answers.json` in
the working directory. Run the first command below. Give each independent
assessor their own packet from `trial/blind/packets`. The assessor evaluates
both arguments without the assignment labels. Collect the judgments in a
copy of `trial/blind/form.json` named `reviews.json` before running the
second command.

```sh
python3 -IB "$kit/compare.py" blind --run "$work/trial" --answers "$work/answers.json"
python3 -IB "$kit/compare.py" reveal --run "$work/trial" --reviews "$work/reviews.json"
```

Examine `trial/reveal/record.json` for the assignments, answers, judgments,
later evidence and cautions. Use `status` to inspect a run after interruption.
A bound record preserves what the operator supplied. A human still has
to check the reasoning and assess independence.

## Follow existing work over time

For unpaired observations, [the worked fixture](test_observation.py)
shows the plan, timelines and judgments. It follows three assignments at
three horizons. The operator supplies a starting point, a frozen roster,
documented exposures, checks, resource differences and missing follow-up.
Keep all initial observation packets with the operator. Only the later
blinded packets go to assessors. The [observation reader](observation.py)
keeps evidence after each horizon out of its review. A later use can show
that an idea travelled. Establishing why a method worked requires separate
evidence.

These local tools read supplied JSON and write private files. They never
start a model, read a live Mission or admit a mathematical claim.
