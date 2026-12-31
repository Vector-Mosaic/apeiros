"""Optional local aids for checking and sharing a computational method.

These functions work on ordinary data. No tool is invoked, source executed,
or scientific judgment made. Use the original receipts and supplied tools
within your role. See assistance.md for a complete worked exchange.
"""

from __future__ import annotations

import json
from pathlib import PurePosixPath
import re


def _text(value):
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError("expected nonempty text")
    return value


def _record(value):
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def request(task_name: str, question: str, *, fork_turns: str = "all") -> dict:
    """Draft spawn_agent arguments for a permitted direct Mission helper."""
    if not re.fullmatch(r"[a-z0-9_]+", _text(task_name)) or fork_turns not in ("all", "none"):
        raise ValueError("choose a task name and whether to inherit the parent's history")
    return dict(task_name=task_name, fork_turns=fork_turns, message=(
        "You are my direct organic helper at depth 1. One generation only. Do not delegate further. "
        + _text(question) +
        " Keep the question and its assumptions intact. Check the cheapest decisive cases and count "
        "the actual work before scaling. Return what transfers, what fails and why. For a program "
        "include replayable material, checks, costs and limits. Preserve other work in our workspace."
    ))


def _exact(value):
    # Python equality silently equates True, 1 and 1.0. Compare the exact
    # selected JSON values, avoiding rounded floats or mutable object coercion.
    if type(value) in (str, int, bool):
        return
    if type(value) is list:
        for item in value:
            _exact(item)
        return
    if type(value) is dict and all(type(k) is str for k in value):
        for item in value.values():
            _exact(item)
        return
    raise ValueError("use exact JSON data, decimal strings for bounds and a separate check for approximations")


def compare(reference: dict, returns: dict, *, fields=None) -> dict:
    """Compare exact fields of named results against the owner's reference.

    By default compare the entire record including its keys. Select explicit
    fields for reports containing other material such as variable timings.
    No majority vote, speed ranking or inference of equivalent domains.
    """
    if not isinstance(reference, dict) or not reference or not isinstance(returns, dict) or not returns:
        raise ValueError("supply a nonempty reference and named returns")
    if fields is not None and not isinstance(fields, (list, tuple)):
        raise ValueError("choose a list of field names")
    keys = [_text(k) for k in (reference if fields is None else fields)]
    if not keys or len(keys) != len(set(keys)) or any(k not in reference for k in keys):
        raise ValueError("choose distinct fields present in the reference")

    def encoded(value):
        _exact(value)
        return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))

    expected = {k: encoded(reference[k]) for k in keys}
    differences = {}
    for name, item in returns.items():
        _text(name)
        if not isinstance(item, dict):
            raise ValueError("each return must be a record")
        changed = [k for k in keys if k not in item or encoded(item[k]) != expected[k]]
        if fields is None:
            changed.extend(_text(k) for k in item if k not in reference)
        if changed:
            differences[name] = changed
    return dict(fields=keys, compared=list(returns), agree=not differences, differences=differences)


def packed_files(pack: dict, *, expected=None) -> list[dict]:
    """Check the shape of an original file receipt and optional path→SHA-256 pins.

    Returns the ordered manifest. Only the Host can establish actual custody
    or authorize file access. This function does no I/O.
    """
    expected = {} if expected is None else expected
    _record(expected)
    statuses = {"pack_files": "packed", "unpack_files": "unpacked"}
    op = _text(_record(pack).get("operation"))
    if op not in statuses or pack.get("status") != statuses[op] or (
            op == "unpack_files" and pack.get("workspace_status") != "present_verified"):
        raise ValueError("use the complete successful file receipt")
    handle = _text(pack.get("capture_handle"))
    if (not re.fullmatch(r"capture:raw-capture:[0-9a-f]{48}", handle)
            or not isinstance(pack.get("files"), list) or not pack["files"]):
        raise ValueError("missing Capture or manifest")
    prefix = "capture-artifact:" + handle.removeprefix("capture:") + "#"
    seen = set()
    for ordinal, file in enumerate(pack["files"]):
        path = _text(_record(file).get("path"))
        if ("\\" in path or any(ord(c) < 32 or ord(c) == 127 for c in path)
                or any(p in {"", ".", "..", ".codex", ".git", ".agents"}
                       or p.startswith(".participant-file-stage-") for p in path.split("/"))):
            raise ValueError("expected a relative workspace file")
        if path in seen or file.get("artifact_handle") != prefix + str(ordinal):
            raise ValueError("duplicate path or mismatched artifact handle")
        seen.add(path)
        if (type(file.get("byte_length")) is not int or file["byte_length"] < 0 or
                not re.fullmatch(r"[0-9a-f]{64}", _text(file.get("sha256")))):
            raise ValueError("invalid file length or hash")
        if path in expected and expected[path] != file["sha256"]:
            raise ValueError("the Capture differs from the expected input")
    if any(str(p) in seen for path in seen for p in PurePosixPath(path).parents):
        raise ValueError("file and directory collision")
    if expected.keys() - seen:
        raise ValueError("an expected file was missing from the Capture")
    return [dict(file) for file in pack["files"]]


def scopes(pack: dict, *, complete=None, partial=None, expected=None) -> list[dict]:
    """Map explicitly interpreted file paths to capture_scopes for Evidence.

    Copy a successful pack_files or unpack_files response. expected can pin
    any paths to previously known bare SHA-256 values, e.g. the reference.
    The caller selects exactly which passages were checked. Neither file
    possession nor a matching digest establishes what the file means.
    """
    complete = {} if complete is None else _record(complete)
    partial = {} if partial is None else _record(partial)
    if (not complete and not partial) or complete.keys() & partial.keys():
        raise ValueError("name each interpreted file exactly once")
    result = []
    for ordinal, file in enumerate(packed_files(pack, expected=expected)):
        path = file["path"]
        if path in complete or path in partial:
            result.append(dict(captured_material_id=pack["capture_handle"], artifact_ordinal=ordinal,
                               exact_scope=_text(complete[path] if path in complete else partial[path]),
                               coverage="complete_artifact" if path in complete else "partial_artifact"))
    if len(result) != len(complete) + len(partial):
        raise ValueError("the Capture does not contain every named file")
    return result


def _pin(reference):
    record, revision = _record(reference).get("id"), reference.get("revision")
    if not re.fullmatch(r"evidence:[A-Za-z0-9][A-Za-z0-9._:-]{0,191}", _text(record)) or (
            type(revision) is not int or not 0 < revision < 2**53):
        raise ValueError("expected an exact Evidence reference")
    return f"{record}@{revision}"


def handoff(saved: dict, evidence_id: str, *, target: dict, body: str, operation_id: str,
            attention: str = "normal") -> dict:
    """Draft a direct message using the exact Evidence revision from a completed save."""
    if _record(saved).get("status") != "completed" or not isinstance(saved.get("result"), dict):
        raise ValueError("reconcile the Evidence save before sharing a revision")
    records = saved["result"].get("records")
    if not isinstance(records, list):
        raise ValueError("expected the complete record receipt")
    rows = [r for r in records if _record(r).get("record_id") == evidence_id]
    if len(rows) != 1:
        raise ValueError("select a unique saved Evidence record")
    ref = dict(id=evidence_id, revision=rows[0].get("revision"))
    _pin(ref)
    if set(_record(target)) != {"kind", "id"} or target["kind"] not in ("participant", "responsibility"):
        raise ValueError("choose a participant or responsibility")
    _text(target["id"])
    if attention not in ("normal", "next_input"):
        raise ValueError("choose normal or next_input for direct messages")
    return dict(operation="send", operation_id=_text(operation_id), target=dict(target), body=_text(body),
                references=[ref], attention=attention)


def revisit(reference: dict, purpose: str, *, query: str | None = None) -> dict:
    """Open a pinned Evidence reference or compare it alongside an unscoped Discovery question."""
    selection = dict(mode="read", purpose=_text(purpose), ids=[_pin(reference)])
    if query is not None:
        selection.update(mode="compare", queries=[dict(query=_text(query))])
    return dict(mode="retrieve", selection=selection)
