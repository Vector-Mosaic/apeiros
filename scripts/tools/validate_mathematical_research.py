#!/usr/bin/env python3
"""Validate tracked mathematical research state and epistemic invariants."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional, Sequence


REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = (
    REPO_ROOT
    / "systems"
    / "mathematical_research"
    / "packages"
    / "research_core"
)
for import_root in (REPO_ROOT, PACKAGE_ROOT):
    if str(import_root) not in sys.path:
        sys.path.insert(0, str(import_root))

from repo_platform.tooling.tool_handshake import (  # noqa: E402
    ToolSelector,
    ToolVerb,
    emit_payload,
    normalize_format,
    tool_result_payload,
    tool_usage_payload,
)
from research_core.validator import validate_file  # noqa: E402


TOOL_ID = "tool.validator.mathematical_research"
ENTRYPOINT = "python scripts/tools/validate_mathematical_research.py"
DEFAULT_STATE = "systems/mathematical_research/projects/riemann_hypothesis/research_state.json"


def _usage_payload() -> dict[str, object]:
    return tool_usage_payload(
        tool_id=TOOL_ID,
        purpose="Validate canonical theorem DAG, claim, provenance, and counterexample state.",
        entrypoint=ENTRYPOINT,
        safe_first_calls=[
            {"label": "usage", "cmd": ENTRYPOINT},
            {"label": "usage-json", "cmd": f"{ENTRYPOINT} usage --format json"},
            {"label": "validate", "cmd": f"{ENTRYPOINT} validate --root ."},
        ],
        verbs=[
            ToolVerb("usage", "none", "Return the compact read-only tool contract."),
            ToolVerb("validate", "repo read-only", "Validate one tracked research-state document."),
        ],
        selectors=[
            ToolSelector("--root", False, "Repo root; defaults to the current directory."),
            ToolSelector("--state", False, f"Repo-relative state path; defaults to {DEFAULT_STATE}."),
        ],
        output_formats=["text", "json"],
        side_effects={
            "writes_repo": False,
            "writes_paths": [],
            "modifies_remote": False,
            "network_access": "none",
            "danger_level": "low",
            "supports_dry_run": False,
        },
        examples=[
            {"label": "Usage JSON", "cmd": f"{ENTRYPOINT} usage --format json"},
            {"label": "Validate RH state", "cmd": f"{ENTRYPOINT} validate --root ."},
            {
                "label": "Validate JSON",
                "cmd": f"{ENTRYPOINT} validate --root . --format json",
            },
        ],
        docs=[
            "docs/systems/mathematical_research/Contracts.md",
            "docs/systems/mathematical_research/Testing.md",
            "docs/systems/mathematical_research/Operations/Research_Protocol.md",
        ],
        errors=[
            {
                "code": "mathematical_research_state_invalid",
                "meaning": "The tracked state is malformed or violates a dependency/epistemic invariant.",
            }
        ],
    )


def _usage_format(argv: list[str]) -> str:
    raw_format: Optional[str] = None
    json_alias = False
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--json":
            json_alias = True
        elif token == "--format" and index + 1 < len(argv):
            raw_format = argv[index + 1]
            index += 1
        elif token.startswith("--format="):
            raw_format = token.split("=", 1)[1]
        index += 1
    return normalize_format(raw_format or "text", json_alias=json_alias)


def _is_usage_request(argv: list[str]) -> bool:
    if not argv:
        return True
    allowed = {"usage", "--json", "--format", "json", "text"}
    return "usage" in argv and all(
        token in allowed or token.startswith("--format=") for token in argv
    )


def _extract_verb(argv: list[str]) -> tuple[str, list[str]]:
    normalized = list(argv)
    for index, token in enumerate(normalized):
        if token in {"validate", "run"}:
            return "validate", normalized[:index] + normalized[index + 1 :]
    return "validate", normalized


def _resolve_state(root: Path, raw_path: str) -> Path:
    candidate = Path(raw_path)
    if candidate.is_absolute():
        return candidate.resolve()
    return (root / candidate).resolve()


def run_validate(root: Path, state_path: Path, *, output_format: str) -> int:
    result = validate_file(state_path)
    summary = (
        f"FAILED: {len(result.errors)} mathematical research state error(s)."
        if result.errors
        else (
            "OK: mathematical research state validated "
            f"({result.counts.get('claims', 0)} claims, "
            f"{result.counts.get('counterexamples', 0)} counterexamples, "
            f"{result.counts.get('dag_edges', 0)} DAG edges)."
        )
    )
    payload = tool_result_payload(
        tool_id=TOOL_ID,
        verb="validate",
        status="error" if result.errors else "ok",
        summary=summary,
        data={
            "repo_root": str(root),
            "state_path": str(state_path),
            "counts": dict(result.counts),
            "findings": [item.to_dict() for item in result.findings],
        },
        errors=[
            {
                "code": "mathematical_research_state_invalid",
                "message": item.message,
                "path": item.location,
            }
            for item in result.errors
        ],
    )
    emit_payload(payload, output_format=output_format, stream=sys.stdout)
    return 1 if result.errors else 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    raw_argv = list(argv or [])
    if _is_usage_request(raw_argv):
        emit_payload(
            _usage_payload(),
            output_format=_usage_format(raw_argv),
            stream=sys.stdout,
        )
        return 0

    _verb, arg_tokens = _extract_verb(raw_argv)
    parser = argparse.ArgumentParser(
        description="Validate tracked mathematical research state."
    )
    parser.add_argument("--root", default=".", help="Repo root (default: .)")
    parser.add_argument(
        "--state",
        default=DEFAULT_STATE,
        help="Repo-relative or absolute research-state path.",
    )
    parser.add_argument(
        "--format", choices=("text", "json"), default="text", help="Output format."
    )
    parser.add_argument("--json", action="store_true", help="Alias for --format json.")
    args = parser.parse_args(arg_tokens)
    root = Path(args.root).resolve()
    output_format = normalize_format(args.format, json_alias=args.json)
    return run_validate(root, _resolve_state(root, args.state), output_format=output_format)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
