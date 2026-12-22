# Finding mathematics for the Collatz Mission

The [project record](research_state.json) fixes the question. The
[full-text catalog](discovery_sources.json) identifies the selected editions,
source IDs, physical PDF pages and access conditions. The papers present
different routes into the problem. They leave the choice of Strategy open.

## Search and read a paper

Use `rh_mission_research_read` with `{"mode":"usage"}` to see installed
collections and their coverage in `result.collections`. An unscoped query
can expose you to current and earlier Mission work. For literature alone
use `corpora: ["external"]`. Add `collection: "project"` to stay within
the Collatz papers. A specific `source_ids` list already selects the
project unless you name another collection. This request looks for the
original statement in Tao's paper.

```json
{
  "mode": "retrieve",
  "selection": {
    "mode": "discover",
    "purpose": "Check the ordinary map and the exact target in Conjecture 1.1",
    "query": "\"Collatz conjecture\"",
    "source_ids": ["source.tao_collatz"],
    "corpora": ["external"],
    "page_size": 3
  }
}
```

Keep `"mode":"retrieve"` on the outer call for every search, batch, status
check and source read. Put `discover` or `discover_batch` inside `selection`.
For a batch, put the purpose and optional delivery there, with a separate
object for each query. If the reader returns `correction.request_shape`,
the examples show the nesting. Preserve your own question and scope.

For a literature hit, send its `read` selection back with `mode: "retrieve"`.
Keep the handle and collection. On that `source_read` selection, use
`representation: "original_info"` to inspect the edition and qualifications.
Use `representation: "page_image"` and `page_number: 1` for the first page
of the PDF. Check notation on the original pages, especially density bars,
powers and subscripts. Read the argument and dependencies before relying on
a theorem. A report of a formal proof is a lead to the exact declaration,
its assumptions and the checker evidence.

Text search accepts quoted phrases and bibliographic filters. Years here
refer to the selected edition. For example, the catalog dates Tao's v7
to 2026.

## Find an idea under a different name

If you know the mathematical step you need, you can start with that
description even when you have no theorem name. Replace the question in this
Code Mode example with your own. Here the researcher wants to compare the
shared mathematical literature and earlier published investigations.
Omit `collections` to include the Collatz project too.

```js
const retrieve = async selection => JSON.parse(
  await tools.rh_mission_research_read({mode: "retrieve", selection})
);
const page = await retrieve({
  mode: "discover", matching: "description",
  collections: ["shared-library", "mission-archive"],
  purpose: "Compare ways to avoid counting the same object twice",
  query: "How can one count distinct objects when many construction paths can produce the same object?",
  page_size: 3
});
const groups = page.result?.coverage?.collections;
if (!groups?.length) text(page);
else text(groups.map(group => {
  const {collection, state, item_offset, item_count, selection, next_cursor} = group;
  const hits = page.result.items.slice(item_offset, item_offset + item_count);
  return {
    collection, state,
    hits: hits.map(hit => ({title: hit.source.title, selection: hit.read})),
    full: group.details_cursor ? {...selection, cursor: group.details_cursor} : undefined,
    next: next_cursor ? {...selection, cursor: next_cursor} : undefined
  };
}));
```

Each group has its own ranking. The example's `full` selection opens the
same page with all related matches and their qualifications. Use it when
a preview leaves out context you need. The `next` selection opens
that group's deferred first page or next page with `mode: "retrieve"`.
A deferred or unavailable group leaves its search unresolved. Open a
promising hit with the same tool using its `selection`. Keep the returned
handle and scope. To see adjacent passages add `before: 1, after: 1` to
that `source_read` selection. If the useful part is an analogy, test the step on
your own objects and check every hypothesis before transferring it.

## Earlier research

The separately enrolled `mission-archive` includes the
[public BSD edition through commit 97,152](https://doi.org/10.5281/zenodo.25436450).
The edition covers scientific revisions and published working notes. A file
locator may be all that is available. Check linked revisions, mathematical
limits and corrections before adapting anything. A prior admission carries
no standing in this Mission.

For exact phrases use `matching: "text"` with quotes. An exact
`source_read` in this collection gives the published text or its original
locator (`representation: "original_info"`). Follow `passage_navigation`
across longer documents. For related sources follow each available
`known_notices[].target_resolution.read` on the item the same way as
`hit.read`, including corrections and successors. A link records a
relationship. Decide what it means from the contents, scope and order
of the linked records. Where this changes your argument or decision,
cite the edition and exact record in the work, with the change and its limits.

Use `discovery_status` for full coverage across collections or add
`collection: "mission-archive"` for this edition's collection alone.
Indexing new Mission records and computing vectors can finish at different
times. If a recent argument is missing, use Mission search or the exact
Mission Store handle. The [reader guide](../../../../docs/systems/mathematical_research/Instructions/Grounding_Discovery_And_Capabilities.md#discover-by-mathematical-contribution)
covers continuations, original pages and the limits of a search.

## Questions to bring to the sources

- **Which iteration is being counted?** Lagarias, page 1, uses $C$ for
  the ordinary map and $T$ for the shortcut that includes one halving
  after an odd step. Tao, pages 3–4, also considers Syracuse steps between
  successive odd values. Compare stopping events and clocks separately.
- **Which starts reach which target?** Tao, Theorem 1.3, and Mazur,
  *Natural-Density Almost-Bounded Collatz Orbits*, Theorem 1.1, allow
  thresholds growing with the start. Mazur's *Explicit Positive-Density*
  paper and Lau's Corollary 1.2 count starts reaching 1. Compare these
  quantifiers with Mazur's *Predecessors*, page 1, Corollary 1.2. That
  implication would suffice if one proved upper natural density one for
  starts reaching 1. Keep the dependence on a fixed target in Theorem 1.1
  when using it for a hypothetical exception.
- **What information survives a change of starting distribution?**
  Petojević and Tamura, page 4, specify the measure, displacement and
  equal branch counts in balanced coalescence. Younso, pages 1–2, studies
  the label at first passage below a floor. The clock in Theorem 2 covers
  only the final segment. Check the cited input for its lower estimate.
- **Can a path in a graph be realized by one positive integer?**
  Laarhoven and de Weger, pages 3–4, pass from congruences to 2-adic
  integers. For a periodic path, compare Hercher's Theorem 23 with Sadeghi,
  Ma and Pasumarthi's Theorem 1.1. Track how each uses prior finite
  verification. Their parameter counts local minima in a shortcut cycle.
  Even complete cycle exclusion would leave escaping orbits to address.
