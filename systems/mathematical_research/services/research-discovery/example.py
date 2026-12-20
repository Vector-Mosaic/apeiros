"""Replay a correction in a temporary Discovery index, using only local text."""

import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

BINARY = Path(__file__).resolve().parent / "target" / "debug" / "rh-research-discovery"
DRAFT = "At 1729, the bases in each pair are coprime. This should suffice."
CORRECTION = "At 1729, the bases 9 and 12 share a factor of 3. Check all six pairs."


def ingest(version: str, body: str) -> dict:
    return {
        "operation": "ingest_source",
        "source": {
            "source_id": "example:cubes",
            "version": version,
            "title": "Notebook on sums of cubes",
            "corpus": "external",
            "original": {
                "sha256": hashlib.sha256(body.encode()).hexdigest(),
                "media_type": "text/plain",
                "locator": f"example.py#{version}",
            },
            "metadata": {},
            "passages": [{
                "passage_id": "p1",
                "ordinal": 0,
                "text": body,
                "representation": "source_text",
                "location": {"line": 1},
            }],
        },
    }


def check(binary: Path, database: Path) -> dict:
    def call(request: dict, *, writable=False, expected_error=None) -> dict:
        # Reopen the actual index at every step, just as independent readers can.
        command = [str(binary), "serve", "--database", str(database)]
        if writable:
            command.append("--writable")
        result = subprocess.run(command, input=json.dumps(request) + "\n",
                                capture_output=True, encoding="utf-8", timeout=20)
        if result.returncode:
            raise RuntimeError(result.stderr or result.stdout)
        reply = json.loads(result.stdout)
        expected = "error" if expected_error else "ok"
        if reply["status"] != expected or reply.get("error", {}).get("code") != expected_error:
            raise RuntimeError(f"Unexpected reply from {request['operation']}: {reply}")
        return reply

    draft = ingest("draft", DRAFT)
    call(draft, writable=True)
    replay = call(draft, writable=True)
    if not replay["unchanged"]:
        raise RuntimeError("An identical source was indexed twice")
    search = {"operation": "search", "query": "1729 bases", "corpora": ["external"]}
    first = call(search)
    handle = first["items"][0]["handle"]
    read = {"operation": "read", "handle": handle, "snapshot": first["snapshot"],
            "index_id": first["index_id"]}

    correction = ingest("correction", CORRECTION)
    call(correction, expected_error="operation_not_allowed")
    call(correction, writable=True)
    old_text = call(read)["passages"][0]["text"]
    latest = call({**search, "revision_scope": "current"})
    retained = call(search)
    if len(latest["items"]) != 1 or len(retained["items"]) != 2:
        raise RuntimeError("Expected one current revision and two retained revisions")
    corrected_text = call({"operation": "read", "handle": latest["items"][0]["handle"],
                           "snapshot": latest["snapshot"], "index_id": latest["index_id"]})["passages"][0]["text"]
    if (old_text, corrected_text) != (DRAFT, CORRECTION):
        raise RuntimeError("The returned passages differ from the source revisions")

    # A pinned result preserves identity, while present availability still governs access.
    call({"operation": "set_source_state", "source_id": "example:cubes",
          "availability": "quarantined", "notices": []}, writable=True)
    call(read, expected_error="source_unavailable")
    return {"draft_at_first_snapshot": old_text, "current_revision": corrected_text,
            "retained_revisions": len(retained["items"]), "identical_replay": "unchanged",
            "write_through_reader": "denied", "old_read_after_quarantine": "denied"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=BINARY, help="Path to rh-research-discovery")
    parser.add_argument("--json", action="store_true", help="Print the result as JSON")
    args = parser.parse_args()
    if not args.binary.is_file():
        parser.error("Build rh-research-discovery with Cargo or supply --binary")
    with tempfile.TemporaryDirectory(prefix="apeiros-discovery-") as scratch:
        result = check(args.binary.resolve(), Path(scratch).resolve() / "notes.sqlite")
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"Draft       {result['draft_at_first_snapshot']}")
        print(f"Correction  {result['current_revision']}")
        print("Both versions were retrievable. An identical replay added no duplicate.")
        print("The reader refused a write. Quarantine also blocked the earlier read.")


if __name__ == "__main__":
    main()
