"""Executive comparison of authored inquiries, alternatives and exposed treatment accounts.

This view never creates a relationship. The revision handles on both sides of
a link are responsible for its entire meaning. Unmatched accounts stay visible.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from typing import Any, Mapping

from .comparison_evidence import COMPARISON_ASPECTS, SOURCE_COMPARISON_FIELDS
from .executive_orientation import (
    current_strategy_in_snapshot,
    retrieval_handle,
    scientific_context_in_snapshot,
    semantic_owner_document,
)
from .json_support import canonical_json_bytes


def _excerpt(value: str, size: int = 320) -> str:
    return value if len(value) <= size else value[:size - 1] + "…"


def _selector(ref: Mapping[str, Any]) -> str:
    return f"{ref['id']}@{ref['revision']}"


def _selections(strategy: Mapping[str, Any]):
    # Stable zero-based positions in the displayed Strategy revision only.
    for i, bet in enumerate(strategy["selected_bets"]):
        yield {"kind": "selected_bet", "index": i, "bet": _excerpt(bet["bet"]),
               "discriminator": _excerpt(bet.get("discriminator") or ""),
               "owner_refs": [_selector(ref) for ref in bet["owner_refs"]]}
    for i, item in enumerate(strategy["serious_opportunities"]):
        yield {"kind": "opportunity", "index": i, "relationship": item["relationship"],
               "opportunity_cost": _excerpt(item["qualitative_opportunity_cost"]),
               "owner_refs": [_selector(item["opportunity_ref"])]}
    for i, item in enumerate(strategy["causal_inputs"]):
        yield {"kind": "causal_input", "index": i,
               "decision_consequence": _excerpt(item["decision_consequence"]),
               "owner_refs": [_selector(item["source_ref"])]}
    for i, item in enumerate(strategy["creativity_treatment"]):
        yield {"kind": "creativity_treatment", "index": i, "treatment": _excerpt(item["treatment"]),
               "decision_consequence": _excerpt(item["decision_consequence"]),
               "owner_refs": [_selector(ref) for ref in item["owner_refs"]]}
    for i, item in enumerate(strategy["attention_actions"]):
        yield {"kind": "branch_attention", "index": i, "attention": item["attention"],
               "consequence": _excerpt(item["consequence"]), "owner_refs": [_selector(item["branch_ref"])]}
    for i, item in enumerate(strategy["context_treatment"]):
        yield {"kind": "context_treatment", "index": i, "treatment": _excerpt(item["treatment"]),
               "owner_refs": [_selector(item["context_ref"])]}
    for field in ("reconsideration_conditions", "reversal_conditions", "revival_conditions"):
        for i, item in enumerate(strategy[field]):
            yield {"kind": field, "index": i, "condition": _excerpt(item["condition"]),
                   "owner_refs": [_selector(ref) for ref in item["owner_refs"]]}


def _accounts(science: Mapping[str, Any]):
    notices = defaultdict(list)
    for change in science["source_changes"]:
        ref = change["current_reference"]
        for use in change["affected"]:
            key = (retrieval_handle(use["context_reference"]), use["treatment_id"])
            notices[key].append({"cited": retrieval_handle(change["cited_reference"]),
                                 "state": change["state"],
                                 "current": None if ref is None else retrieval_handle(ref)})
    for i, entry in enumerate(science["treatments"]):
        context = retrieval_handle(entry["context_reference"])
        tid = entry["treatment_id"]
        account = entry["content"]
        refs = [context]
        for source in account["sources"]:
            if {"recognition", "reliance"}.intersection(source["roles"]):
                refs.append(retrieval_handle(source["reference"]))
        changes = notices[context, tid]
        yield {"kind": "treatment", "index": i, "context": context, "treatment_id": tid,
               "question": _excerpt(account["question"]), "account": _excerpt(account["account"]),
               "qualifications": [_excerpt(x) for x in account["qualifications"][:3]],
               "qualification_count": len(account["qualifications"]),
               "source_change_count": len(changes), "source_changes": changes[:3],
               "owner_refs": list(dict.fromkeys(refs))}


def _connect(records, start, size, selected=None):
    # Group authored references once. Two accounts in the same Context alone
    # must never imply a link.
    positions = defaultdict(list)
    citations = defaultdict(list)
    for pos, item in enumerate(records):
        for identity in item["owner_refs"]:
            positions[identity].append(pos)
            if item.get("context") != identity:
                citations[identity].append(pos)
    page = []
    order = range(len(records)) if selected is None else selected
    for pos in order[start:start + size]:
        item = records[pos]
        visible = item["owner_refs"][:8]
        row = {**item, "owner_refs": visible, "reference_count": len(item["owner_refs"])}
        matches = []
        # Prefer specific scientific handles to broad container overlap.
        for ref in sorted(visible, key=lambda value: value.startswith("context:")):
            # Avoid walking every sibling treatment for a common container.
            index = citations if item.get("context") == ref else positions
            for j in index[ref]:
                other = records[j]
                if j == pos:
                    continue
                matches.append({"kind": other["kind"], "index": other["index"], "via": ref,
                                "scope": "context_revision" if ref.startswith("context:") else "exact_revision"})
                if len(matches) >= 6:
                    break
            if len(matches) >= 6:
                break
        row["connections"] = matches
        row["connections_may_omit_matches"] = len(matches) == 6 or len(visible) < row["reference_count"]
        comparable = [r for r in visible if r.startswith(("branch:", "candidate:", "evidence:", "strategy:", "context:"))]
        if comparable:
            row["compare"] = {"mode": "retrieve", "selection": {
                "mode": "compare", "ids": comparable,
                "purpose": "Compare these particular records, their premises, limits and corrections"}}
        page.append(row)
    return page


_FIELDS = {"selected_bet": "selected_bets", "opportunity": "serious_opportunities",
           "causal_input": "causal_inputs", "creativity_treatment": "creativity_treatment",
           "branch_attention": "attention_actions", "context_treatment": "context_treatment",
           **{name: name for name in ("reconsideration_conditions", "reversal_conditions", "revival_conditions")}}
_COMMON = {"question", "source", "kind", "index", "treatment_id"}
_VIEWS = {"questions": _COMMON, "accounts": _COMMON, "alternatives": _COMMON, "all": _COMMON,
          "uses": _COMMON | {"role"}, "reviews": {"since", "source"},
          "consequences": {"source"}, "shared_reliance": {"source"},
          "comparisons": {"since", "question", "source", "aspect"},
          "coverage": {"question", "contributor", "group"}, "changes": {"since"}, "repairs": {"since"},
          "connections": {"source", "direction"}, "affected": {"since"}}
_PURPOSE = "Check the exact step, its hypotheses, changes and surviving consequences."


def _focus(request):
    view = request.get("view", "all")
    if not isinstance(view, str) or view not in _VIEWS or set(request) - {"view"} - _VIEWS[view]:
        raise ValueError("Choose a research_decisions focus and its supported filters with usage for_operation=list.")
    for key, value in request.items():
        if key in ("since", "index"):
            if type(value) is not int or value < 0:
                raise ValueError(f"focus.{key} must be a nonnegative integer.")
        elif not isinstance(value, str) or not value.strip() or value != value.strip() or "\x00" in value:
            raise ValueError(f"focus.{key} must be nonempty text.")
    if "source" in request and not re.fullmatch(
            r"(?:context|strategy|candidate|branch|evidence):[a-zA-Z0-9][a-zA-Z0-9._:-]{0,191}@[1-9][0-9]*",
            request["source"]):
        raise ValueError("focus.source requires one exact scientific id@revision.")
    if view == "connections":
        if "source" not in request or request.get("direction", "incoming") not in ("incoming", "outgoing"):
            raise ValueError("Use one exact focus.source and direction incoming or outgoing.")
    if view == "comparisons":
        if "source" in request and not request["source"].startswith("evidence:"):
            raise ValueError("For comparisons, source selects the exact Evidence owner. Use question to find a citation.")
        if "aspect" in request and request["aspect"] not in SOURCE_COMPARISON_FIELDS:
            raise ValueError("Choose one supplied comparison field from " + ", ".join(SOURCE_COMPARISON_FIELDS) + ".")
    if "kind" in request and request["kind"] not in (*_FIELDS, "treatment"):
        raise ValueError("Select the kind from an executive decision row.")
    if "index" in request and "kind" not in request:
        raise ValueError("An index requires its kind at the current basis.")
    if "role" in request and request["role"] not in {"recognition", "history", "reliance"}:
        raise ValueError("Select the authored role history, recognition or reliance.")
    if "group" in request and request["group"] not in {"running", "not_running", "blocked", "ended"}:
        raise ValueError("Select a research_coverage group.")
    if view in {"changes", "repairs", "affected"} and "since" not in request:
        raise ValueError("Supply focus.since as the last examined project_commit_cut.")
    return view


def _matches(value, phrase):
    if not phrase:
        return True
    if isinstance(value, str):
        return phrase in value.casefold()
    if isinstance(value, Mapping):
        return any(_matches(v, phrase) for v in value.values())
    return isinstance(value, (tuple, list)) and any(_matches(v, phrase) for v in value)


def _select(records, strategy, science, view, focus):
    phrase = focus.get("question", "").casefold()
    for pos, row in enumerate(records):
        kind = row["kind"]
        if view == "questions" and kind != "selected_bet":
            continue
        if view in {"accounts", "uses"} and kind != "treatment":
            continue
        if view == "alternatives" and kind not in {"treatment", "opportunity", "creativity_treatment",
                "reconsideration_conditions", "reversal_conditions", "revival_conditions"}:
            continue
        if any(key in focus and row.get(key) != focus[key] for key in ("index", "kind", "treatment_id")):
            continue
        index = row["index"]
        if kind == "treatment":
            contents = science["treatments"][index]["content"]
            sources = contents["sources"]
            if view == "uses":
                for i, source in enumerate(sources):
                    if "source" in focus and retrieval_handle(source["reference"]) != focus["source"]:
                        continue
                    if "role" in focus and focus["role"] not in source["roles"]:
                        continue
                    if _matches((source, contents["question"], contents["account"], contents["qualifications"]), phrase):
                        yield pos, i
                continue
            if "source" in focus and focus["source"] != row["context"] and not any(
                    retrieval_handle(source["reference"]) == focus["source"] for source in sources):
                continue
        else:
            if "source" in focus and focus["source"] not in row["owner_refs"]:
                continue
            contents = strategy[_FIELDS[kind]][index]
        if _matches(contents, phrase):
            yield pos, None


def _part(row, handle):
    if row["kind"] == "treatment":
        return {"id": row["context"], "treatment_id": row["treatment_id"]}
    return {"id": handle, "field": _FIELDS[row["kind"]], "index": row["index"]}


def _details(service, row, source_index, science, handle, cut, cache):
    from .mission_retrieval import working_record_navigation

    part = _part(row, handle)
    row["part"] = part
    row["argument"] = {"mode": "compare", "parts": [part], "purpose": _PURPOSE}
    # A focused comparison starts at the exact selected question or
    # treatment. Keep the complete inventory's original comparison intact.
    row["compare"] = {"mode": "retrieve", "selection": row["argument"]}
    if row["kind"] != "treatment":
        return
    entry = science["treatments"][row["index"]]
    row["read_account"] = {"mode": "selected_context", "id": row["context"], "purpose": _PURPOSE,
                           "selection": {"mode": "treatments", "treatment_ids": [row["treatment_id"]]}}
    if source_index is None:
        return
    source = entry["content"]["sources"][source_index]
    cited = retrieval_handle(source["reference"])
    row["source_index"] = source_index
    row["source"] = cited
    row["roles"] = source["roles"]
    if cited.startswith(("strategy:", "candidate:", "evidence:", "branch:", "context:")):
        row["consequences"] = _focus_call("consequences", source=cited)
    row["why"] = source["why"]
    row["selection"] = source["selection"]
    if source["dependency"]:
        dep = source["dependency"]
        row["dependency"] = {"change_that_matters": dep["change_that_matters"],
                             "dependent_judgment": dep["dependent_judgment"],
                             "observed_current": retrieval_handle(dep["observed_current_reference"])}
    if not cited.startswith(("strategy:", "candidate:", "evidence:", "branch:", "context:")):
        return
    row["incoming"] = _incoming(cited)
    if cited.startswith("evidence:"):
        row["find_comparisons"] = _focus_call("comparisons", source=cited)
    if cited.startswith("candidate:"):
        row.update(working_record_navigation(service, cited, cut=cut, cache=cache))
    row["argument"]["ids"] = [cited]


def _focus_call(view, **fields):
    return {"operation": "list", "input": {"kind": "research_decisions", "focus": {"view": view, **fields}}}


def _consequences(records, science, handle, target=None):
    """Join exact revisions only. Even a current strategic use can be criticism.

    Do this once from the exposed material already selected in this snapshot,
    including sources beyond the connection preview. Never match whole Context
    membership to an individual treatment or infer reliance from a dependency.
    """
    def entry(ref):
        return by_source.setdefault(ref, {"source": ref, "accounts": [], "decisions": [], "changes": []})

    by_source = {}
    for row in records:
        if row["kind"] == "treatment":
            continue
        for ref in dict.fromkeys(row["owner_refs"]):
            if ref.partition(":")[0] in {"branch", "candidate", "context", "strategy", "evidence"}:
                effect = next((row[k] for k in ("decision_consequence", "consequence", "condition", "bet",
                                                "treatment", "opportunity_cost") if k in row), "")
                entry(ref)["decisions"].append({"part": _part(row, handle), "kind": row["kind"], "excerpt": effect})
    for treatment in science["treatments"]:
        context, tid = retrieval_handle(treatment["context_reference"]), treatment["treatment_id"]
        for i, source in enumerate(treatment["content"]["sources"]):
            ref = retrieval_handle(source["reference"])
            if ref.partition(":")[0] not in {"branch", "candidate", "context", "strategy", "evidence"}:
                continue
            use = {"part": {"id": context, "treatment_id": tid}, "source_index": i,
                   "roles": source["roles"], "why": _excerpt(source["why"])}
            if source["dependency"]:
                use["dependent_judgment"] = _excerpt(source["dependency"]["dependent_judgment"])
            entry(ref)["accounts"].append(use)
    for change in science["source_changes"]:
        ref = retrieval_handle(change["cited_reference"])
        if ref in by_source:
            current = change["current_reference"]
            by_source[ref]["changes"].append({"state": change["state"], "selection": change["selection"],
                                              "current": retrieval_handle(current) if current else None})
    if target:
        return [by_source[target]] if target in by_source else []
    # Expose changes before unchanged entries. No link count is a verdict.
    return sorted(by_source.values(), key=lambda r: (not r["changes"], r["source"]))


def _reliant_treatments(group):
    """One reason per distinct relying treatment. A citation can concern different steps."""
    steps = {}
    for account in group["accounts"]:
        if "reliance" in account["roles"]:
            part = account["part"]
            steps.setdefault((part["id"], part["treatment_id"]), account)
    return list(steps.values())


def _consequence_page(service, groups, cut):
    from .mission_retrieval import working_record_navigation
    cache = {}
    page = []
    for group in groups:
        ref = group["source"]
        uses, decisions = group["accounts"], group["decisions"]
        # Retain the author's original role combinations and reasons. Supply
        # scoped reads when either preview has additional records.
        roles = {role: sum(role in use["roles"] for use in uses)
                 for role in ("reliance", "recognition", "history")}
        distinct = _reliant_treatments(group)
        selected = distinct[:3]
        if len(selected) < 3:
            for use in uses:
                if use not in selected:
                    selected.append(use)
                    if len(selected) == 3:
                        break
        parts = []
        for item in selected + decisions[:3]:
            if item["part"] not in parts:
                parts.append(item["part"])
        compare = {"mode": "compare", "purpose": _PURPOSE, "ids": [ref]}
        if parts:
            compare["parts"] = parts
        row = {"kind": "consequences", "source": ref,
               "source_changes": group["changes"][:3], "change_count": len(group["changes"]),
               "authored_roles": roles, "accounts": selected, "account_count": len(uses),
               "relying_treatment_count": len(distinct),
               "decisions": decisions[:3], "decision_count": len(decisions),
               "compare": {"mode": "retrieve", "selection": compare},
               "all_accounts": _focus_call("uses", source=ref),
               "all_decisions_and_accounts": _focus_call("all", source=ref),
               "incoming": _incoming(ref)}
        if ref.startswith(("candidate:", "evidence:")):
            row.update(working_record_navigation(service, ref, cut=cut, cache=cache))
            row["reviews"] = _focus_call("reviews", source=ref)
        if ref.startswith("evidence:"):
            row["find_comparisons"] = _focus_call("comparisons", source=ref)
        page.append(row)
    return page


def _comparison_after(mission_id, focus, cut, *position):
    return [_digest([mission_id, focus, cut]), json.dumps([cut, *position])]


def _comparison_position(common, after):
    """Page by owner across the Mission, by original row index within one exact owner."""
    if after is None:
        return common["project_commit_cut"], None, 0
    focus = common["focus"]
    try:
        position = json.loads(after[1])
        if not isinstance(position, list) or not position:
            raise ValueError()
        cut = position[0]
        if (type(cut) is not int or not 0 <= cut <= common["project_commit_cut"]
                or after[0] != _digest([common["mission_id"], focus, cut])):
            raise ValueError()
        if "source" in focus:
            _, first = position
            if type(first) is not int or first < 1:
                raise ValueError()
            return cut, None, first
        _, identity, revision = position
        if not isinstance(identity, str) or not identity or type(revision) is not int or revision < 1:
            raise ValueError()
        return cut, ("evidence", identity, revision), 0
    except (ValueError, TypeError) as exc:
        raise ValueError("Copy next_after with the same comparison selection.") from exc


def _comparison_preview(ref, index, row, aspect, phrase):
    field = "subject.source_comparisons" + (f".{aspect}" if aspect else "")
    part = {"id": ref, "field": field, "index": index}
    result = {"index": index}
    truncated, matched = [], []
    for key in SOURCE_COMPARISON_FIELDS:
        if key not in row:
            continue
        value = row[key]
        start = 0
        if phrase and value and (not aspect or aspect == key):
            folded = value.casefold()
            position = folded.find(phrase)
            if position >= 0:
                matched.append(key)
                # Both the excerpt and the exact part use original Unicode
                # character positions. A folded literal can expand one letter.
                if len(folded) != len(value):
                    remaining = position
                    for position, char in enumerate(value):
                        remaining -= len(char.casefold())
                        if remaining < 0:
                            break
                if position + len(phrase) > 256:
                    start = max(0, position - 48)
                    if aspect and start:
                        part["offset"] = start
        if start and len(value) > 320:
            result[key] = "…" + _excerpt(value[start:start + 320], 319)
        else:
            result[key] = _excerpt(value) if value else None
        if result[key] != value:
            truncated.append(key)
    if matched:
        result["matched_fields"] = matched
    if truncated:
        result["truncated_fields"] = truncated
    return result, part


def _comparison_window(rows, aspect, phrase, first, size):
    """Keep original indices for the requested preview and one continuation only."""
    if not aspect and not phrase:
        return len(rows), list(range(first, min(len(rows), first + size + 1)))
    count, indices = 0, []
    for i, row in enumerate(rows):
        if aspect and not row.get(aspect):
            continue
        if phrase and not _matches(row[aspect] if aspect else row, phrase):
            continue
        count += 1
        if i >= first and len(indices) <= size:
            indices.append(i)
    return count, indices


def _comparisons(service, common, after, size):
    """Seek typed comparisons, then verify each against the ordinary reader at the same cut."""
    from .mission_retrieval import _exact_read, working_record_navigation
    focus, mission_id = common["focus"], common["mission_id"]
    cut, prior, first = _comparison_position(common, after)
    if focus.get("since", 0) > cut:
        raise ValueError("since is after the comparison cut.")
    aspect = focus.get("aspect")
    source = focus.get("source")
    next_after = None
    if source:
        # Seek this revision only, even when paging a late row in an old account.
        owners = [{"handle": source}]
    else:
        # New aspects are sparse. Seek their canonical text keys directly.
        # Common fields such as "argument" also occur outside comparisons.
        marker = f'"{aspect}":"' if aspect in COMPARISON_ASPECTS else '"source_comparisons":[{'
        matches = service._store.read_owner_content_search_page(
            mission_id=mission_id, source_project_commit=cut, projection_variant="root",
            kinds=("evidence",), revision_scope="retained_history", fields=("content",),
            query=marker, after=prior, page_size=min(100, size))
        owners = matches["items"]
        if matches["next_after"]:
            next_after = _comparison_after(mission_id, focus, cut, *matches["next_after"][1:])
    records = []
    unavailable = 0
    phrase = focus.get("question", "").casefold()
    cache = {}
    for match in owners:
        if not source and match["source_origin_project_commit"] <= focus.get("since", 0):
            continue
        ref = match["handle"]
        indexed = {}
        item = _exact_read(service, ref, source_project_commit=cut, canonical_cut=cut, indexed_owners=indexed)
        if item["status"] != "readable":
            unavailable += 1
            continue
        origin = indexed[ref]["project_commit"]
        if origin <= focus.get("since", 0):
            continue
        doc = json.loads(item["readable_content"])
        if doc.get("subtype") != "evidence_meaning":
            continue
        comparisons = doc["subject"].get("source_comparisons", [])
        # A compare call accepts up to twelve parts. Cross-owner pages give
        # three previews, with independent continuation for further matches.
        limit = min(12, size) if source else 3
        matched, indices = _comparison_window(comparisons, aspect, phrase, first, limit)
        if first and (not indices or indices[0] != first):
            raise ValueError("Copy next_after from the previous page of this Evidence comparison.")
        if not indices:
            continue
        following = indices.pop() if len(indices) > limit else None
        previews, parts = zip(*(_comparison_preview(ref, i, comparisons[i], aspect, phrase) for i in indices))
        record = {
            "id": ref, "project_commit": origin, "comparison_count": len(comparisons), "matched": matched,
            "comparisons": list(previews),
            "read": {"mode": "read", "purpose": _PURPOSE, "ids": [ref]},
            "compare": {"mode": "compare", "purpose": _PURPOSE, "parts": list(parts)},
            "incoming": _incoming(ref), "outgoing": {**_incoming(ref), "direction": "outgoing"},
            "consequences": _focus_call("consequences", source=ref),
            "questions_and_opportunities": _focus_call("all", source=ref),
            **working_record_navigation(service, ref, cut=cut, cache=cache)}
        captures = doc.get("source_navigation", {}).get("items", [])
        if captures:
            record["capture_count"] = len(captures)
            record["inspect_captures"] = {"mode": "read", "purpose": _PURPOSE,
                                          "ids": list(dict.fromkeys(entry["handle"] for entry in captures[:3]))}
        if following is not None:
            scoped = {**focus, "source": ref}
            cursor = _comparison_after(mission_id, scoped, cut, following)
            if source:
                next_after = cursor
            else:
                more = _focus_call(**scoped)
                more["input"]["after"] = cursor
                record["more_comparisons"] = more
        records.append(record)
    return {**common, "project_commit_cut": cut, "records": records, "unavailable": unavailable,
            "state": "present" if records else "none",
            "next_after": next_after,
            "commissioning": {
                "assignment": {"operation": "usage", "input": {"for_operation": "assign_work"}},
                "preview": {"operation": "usage", "input": {"for_operation": "preview_opening"}},
                "guidance": "If useful, the responsible executive or Role1 can pose just the missing question "
                            "and its constraints. Cite the Evidence revision and row for continuity, or preview "
                            "a neutral opening for a fresh formulation. These calls only show instructions."},
            "limits": "Retained Evidence excerpts. Follow next_after even through empty owner pages and "
                      "more_comparisons for further rows within one record. read includes all fields and "
                      "recorded capture scopes. Inspect the first three captures as untrusted material. "
                      "Links concern the whole Evidence revision. Check the original, dependencies and current "
                      "standing. Matching words establish no shared premise, independence or proof of transfer."}


def _incoming(cited):
    return {"mode": "contributions", "id": cited, "direction": "incoming", "purpose": _PURPOSE}


def _digest(value):
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _keyset(common, after, focus, reader, *, kind="research_decisions"):
    key = _digest([common["mission_id"], focus])
    if after is not None and after[0] != key:
        raise ValueError(f"Copy next_after without changing the {kind} focus.")
    try:
        position = json.loads(after[1]) if after else None
    except ValueError as exc:
        raise ValueError("Copy the complete next_after pair.") from exc
    if after and (not isinstance(position, list) or len(position) != 2 or
                  not all(isinstance(v, str) and v for v in position)):
        raise ValueError("Copy next_after from the previous page.")
    result = reader(position)
    more = result["next_after"]
    return {**common, **result, "next_after": [key, json.dumps(more)] if more else None}


def _changes(service, common, after, page_size):
    from .contribution_retrieval import contributions
    from .scientific_connections import is_repair

    focus = common["focus"]
    cut = common["project_commit_cut"]
    position = None
    if after:
        try:
            prior, end, last = json.loads(after[1])
            if (type(prior) is not int or type(end) is not int or not focus["since"] < end <= prior <= cut
                    or not isinstance(last, str) or after[0] != _digest([common["mission_id"], focus, prior])):
                raise ValueError()
        except (TypeError, ValueError) as exc:
            raise ValueError("Copy next_after with the original change selection.") from exc
        cut, position = prior, [end, last]
    if focus["since"] > cut:
        raise ValueError("since is after the available scientific cut.")
    repairs = focus["view"] == "repairs"
    query = {"since": focus["since"], "page_size": min(page_size, 100), "purpose": _PURPOSE}
    if repairs:
        query["kinds"] = ["candidate"]
    page, more = contributions(service, query, cut=cut, position=position, include_change_commit=True)
    for record in page["items"]:
        targets = dict.fromkeys(link["target_id"] for link in record["links"] if is_repair(link))
        if targets:
            record["inspect_uses"] = [_incoming(target) for target in targets]
            record["consequences"] = [_focus_call("consequences", source=target) for target in targets]
            if record["links_omitted"]:
                record["all_links"] = {**_incoming(record["id"]), "direction": "outgoing"}
    if repairs:
        page["items"] = [record for record in page["items"] if record.get("inspect_uses")]
        page["limits"] = ("Only authored Candidate repair_of links in this journal window. "
                          "Follow next_after through empty windows. Inspect the target, current standing, "
                          "other corrections and surviving uses before acting. " + page["limits"])
    page["limits"] += (" A later Evidence selection has change_project_commit in addition to the original "
                       "write at origin_project_commit. After examining all pages and checking omissions, "
                       "use updates_after_examination for the next interval. This records no acknowledgement.")
    return {**common, "project_commit_cut": cut, "records": page["items"], "omissions": page["omissions"],
            "state": "present" if page["items"] else "none", "limits": page["limits"],
            **({} if more else {"updates_after_examination": _focus_call(focus["view"], since=cut)}),
            "next_after": [_digest([common["mission_id"], focus, cut]), json.dumps([cut, *more])] if more else None}


def _review_candidate_selector(service, authority, source, cut):
    """A Case needs the owner's digest, which the scientific projection deliberately omits."""
    if not source or not source.startswith("candidate:") or authority is None or authority.role != "role1":
        return None
    facts = authority.material["authorization"]
    if (authority.mission_id != service._mission_id or authority.project_id != service.project_id
            or not facts["current_holder"] or facts["preparing"] or facts["work_disposition"] != "continue"):
        return None
    from .intermediate_admission import candidate_claim
    from .mission_retrieval import _exact_read
    from .workspace_store import WorkspaceIntegrityError

    # _focus requires an explicit revision. Reuse the ordinary reader's security
    # disposition and the very same authenticated owner in this held snapshot.
    owners = {}
    item = _exact_read(service, source, source_project_commit=cut, canonical_cut=cut, indexed_owners=owners)
    if item["status"] != "readable":
        return None
    indexed = owners.get(source)
    if (indexed is None or item["id"] != source or indexed["project_commit"] > cut
            or indexed["owner"]["mission_id"] != service._mission_id
            or retrieval_handle(indexed["owner"]["reference"]) != source):
        raise WorkspaceIntegrityError("Intermediate review source differs from its authenticated revision.")
    owner = indexed["owner"]
    try:
        candidate_claim(owner["document"])
    except ValueError:
        return None  # Complete claims, constructions and other ineligible records retain their own paths.
    ref = owner["reference"]
    return {"id": "candidate:" + ref["identity"], "revision": ref["revision"], "payload_sha256": ref["payload_sha256"]}


def decision_page_in_snapshot(service, *, after, page_size, focus=None, authority=None):
    """Current executive inputs, with exact revisions and an optional decision question."""
    request = {} if focus is None else focus
    view = _focus(request)
    cut = service._store.read_metadata()["current_project_commit"]
    common = {"mission_id": service._mission_id, "project_commit_cut": cut, "focus": request}
    if view == "connections":
        from .scientific_connections import decision_page
        return decision_page(service, common, authority=authority, after=after, page_size=page_size)
    if view == "affected":
        from .decision_attention import affected_page
        return affected_page(service, common, authority=authority, after=after, page_size=page_size)
    if view == "coverage":
        from .participant_interface import _ResearchCoverage, _work_in_snapshot
        coverage = _ResearchCoverage(service, authority, _work_in_snapshot(service, authority))
        rows = coverage.selected(**{k: v for k, v in request.items() if k != "view"})
        return _keyset(common, after, request, lambda pos: coverage.page(pos, page_size, selected=rows))
    if view in {"changes", "repairs"}:
        return _changes(service, common, after, page_size)
    if view == "comparisons":
        return _comparisons(service, common, after, page_size)
    if view == "reviews":
        from .intermediate_attention import review_page
        page = _keyset(common, after, request, lambda pos: review_page(service, request, pos, page_size, cut))
        selector = _review_candidate_selector(service, authority, request.get("source"), cut)
        if selector is not None:
            # State and records describe existing Cases, including when none has yet been opened.
            page["candidate_ref"] = selector
        return page

    mission_ref, _ = service._resolve_owner_selector({"id": f"mission:{service._mission_id}"})
    mission = service._read_recovery_owner_revision(
        kind="mission", identity=service._mission_id, revision=mission_ref["revision"])
    strategy = current_strategy_in_snapshot(service, mission)
    handle = retrieval_handle(strategy.to_reference())
    position = semantic_owner_document("strategy", strategy.record.document)
    science = scientific_context_in_snapshot(service, mission)
    records = [*_selections(position), *_accounts(science)]
    grouped = view in ("consequences", "shared_reliance")
    if grouped:
        selected = _consequences(records, science, handle, request.get("source"))
        if view == "shared_reliance":
            # Include unchanged preliminary work. A challenge is often most
            # useful *before* the first dependent result is found wanting.
            selected = [row for row in selected if len(_reliant_treatments(row)) > 1]
    else:
        selected = list(_select(records, position, science, view, request))
    # Unrelated worker activity must not invalidate paging. A changed mathematical
    # basis must not silently reassign an old offset to a different proposal.
    basis = _digest([
        handle, science["root_reference"],
        [[x["context_reference"], x["treatment_id"]] for x in science["treatments"]],
        [[x["state"], x["cited_reference"], x["current_reference"]] for x in science["source_changes"]],
        science["unavailable"],
    ] + ([request] if request else []))
    start = 0
    if after is not None:
        if after[0] != basis:
            raise ValueError("Current Strategy or scientific Context changed. Restart research_decisions without after.")
        offset = after[1]
        if not (len(offset) <= 18 and offset.isascii() and offset.isdecimal()
                and 0 < int(offset) < len(selected) and str(int(offset)) == offset):
            raise ValueError("Copy next_after from the prior research_decisions page.")
        start = int(offset)
    if grouped:
        page = _consequence_page(service, selected[start:start + page_size], cut)
    else:
        page = _connect(records, start, page_size, [i for i, _ in selected])
    if request and not grouped:
        cache = {}
        for row, (_, source_index) in zip(page, selected[start:]):
            _details(service, row, source_index, science, handle, cut, cache)
    end = start + len(page)
    return {
        **common,
        "base_strategy": handle, "integrated_comparison": _excerpt(position["integrated_comparison"], 560),
        "scientific_context_state": science["state"], "unavailable_count": len(science["unavailable"]),
        "state": "present" if page else "none", "records": page, "record_count": len(selected),
        **({"incoming": _incoming(request["source"])}
           if grouped and "source" in request else {}),
        "inventory_count": len(records),
        "direct": {name: _focus_call(name) for name in (
            "questions", "accounts", "alternatives", "uses", "comparisons", "consequences", "shared_reliance",
            "coverage", "reviews")},
        "next_after": [basis, str(end)] if end < len(selected) else None,
        "limits": "Excerpts of Strategy and exposed scientific Context only. Account roles can overlap. "
                  "Shared reliance counts distinct treatments explicitly relying on the same revision. "
                  "The actual deductions can use disjoint parts. There can be users elsewhere. "
                  "Examine exact roles and decision reasons before acting on a correction. "
                  "Indices are zero-based within each "
                  "kind at this basis. Connections preview exact shared revisions, including Context, recognition "
                  "or reliance. They establish neither agreement nor assignment. Read full accounts, restrictions, "
                  "omissions and source changes in orient before deciding. Use the shared reader for other proposals, "
                  "Evidence, scoped failures and contributor history. An absent link leaves relevance open.",
        "orientation": {"operation": "orient", "input": {}},
        "staffing": {"operation": "list", "input": {"kind": "research_coverage"}},
    }
