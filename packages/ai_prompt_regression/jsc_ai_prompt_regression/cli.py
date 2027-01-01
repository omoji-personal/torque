"""CLI for jsc_ai_prompt_regression."""

from __future__ import annotations

import argparse
from collections import Counter
import json
import sys
from pathlib import Path

from jsc_common.workspace import external_ai_disabled
from jsc_common.models import _MODEL_ID
from .contracts import parse_targets, strict_json, validate_against_spec
from .harness import (
    DEFAULT_TIMEOUT_S,
    gemini_models,
    gemini_available,
    load_fixture,
    replay_directory,
    replay_fixture,
)


def _read_json(path):
    return strict_json(Path(path).read_text(encoding="utf-8-sig"))


def cmd_check_output(args: argparse.Namespace) -> int:
    """Apply the replay shape checks to an existing response with no provider or workspace."""
    try:
        data = _read_json(args.spec)
        specs = parse_targets(data)
        active = sum(s.active for s in specs)
    except (OSError, ValueError, TypeError, AttributeError, LookupError, RecursionError, OverflowError):
        print("Provide a readable JSON target specification with at least one active target.", file=sys.stderr)
        return 2
    try:
        result = validate_against_spec(_read_json(args.response), specs)
    except (OSError, ValueError, TypeError, AttributeError, RecursionError, OverflowError):
        print("Provide one readable JSON response without duplicate keys or extra text.", file=sys.stderr)
        return 2
    # A response may contain identifying values and even identifying keys.
    print(json.dumps({"status": result.status, "check": "shape", "provider_called": False,
                      "active_targets": active,
                      "findings": dict(Counter(f.severity for f in result.findings))}, indent=2))
    return 0 if result.is_ok() else 1


def cmd_replay(args: argparse.Namespace) -> int:
    fd = Path(args.fixture)
    if not fd.exists():
        print(f"ERROR: fixture not found: {fd}", file=sys.stderr)
        return 2
    try:
        fixture = load_fixture(fd)
    except ValueError as e:
        print(f"ERROR: invalid fixture: {e}", file=sys.stderr)
        return 2
    result = replay_fixture(
        fixture,
        models=args.models,
        timeout_s=args.timeout,
    )
    print(json.dumps(result.to_dict(), indent=2))
    return 0 if result.status == "PASS" else 1


def cmd_replay_all(args: argparse.Namespace) -> int:
    root = Path(args.fixtures_root)
    if not root.exists():
        print(f"ERROR: fixtures root not found: {root}", file=sys.stderr)
        return 2
    results = replay_directory(
        root,
        models=args.models,
        timeout_s=args.timeout,
    )
    summary = {
        "total": len(results),
        "passed": sum(1 for r in results if r.status == "PASS"),
        "failed": sum(1 for r in results if r.status not in ("PASS",)),
        "results": [r.to_dict() for r in results],
    }
    print(json.dumps(summary, indent=2))
    return 0 if summary["failed"] == 0 and summary["total"] > 0 else 1


def cmd_check_env(args: argparse.Namespace) -> int:
    avail = gemini_available()
    print(json.dumps({
        "gemini_available": avail,
        "external_ai_disabled": external_ai_disabled(),
        "default_model_chain": list(gemini_models()),
        "default_timeout_s": DEFAULT_TIMEOUT_S,
        "ready": avail,
    }, indent=2))
    return 0 if avail else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check saved JSON from any model locally or replay prompts through the optional Gemini CLI.",
    )
    sub = parser.add_subparsers(dest="cmd")

    local = sub.add_parser("check-output", help="Validate one saved JSON response locally, counts only")
    local.add_argument("spec", help="Target specification JSON file")
    local.add_argument("response", help="JSON output file from any provider")
    local.set_defaults(func=cmd_check_output)

    p1 = sub.add_parser("replay", help="Replay one fixture dir")
    p1.add_argument("fixture", help="Path to fixture dir (containing spec.json + prompt.txt + input.txt)")
    p1.add_argument("--models", help="Comma-separated model chain override")
    p1.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_S)
    p1.set_defaults(func=cmd_replay)

    p2 = sub.add_parser("replay-all", help="Replay every fixture in a root dir")
    p2.add_argument("fixtures_root", help="Path to fixtures root (one subdir per fixture)")
    p2.add_argument("--models")
    p2.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_S)
    p2.set_defaults(func=cmd_replay_all)

    p3 = sub.add_parser("check-env", help="Check local Gemini CLI availability without invoking a model")
    p3.set_defaults(func=cmd_check_env)

    args = parser.parse_args(argv)
    if args.cmd in ("replay", "replay-all") and external_ai_disabled():
        print("External replay is disabled. Use check-output SPEC RESPONSE for local validation.", file=sys.stderr)
        return 2
    if args.cmd in ("replay", "replay-all"):
        if args.timeout <= 0:
            print("Provide a positive timeout.", file=sys.stderr)
            return 2
        if args.models is not None:
            args.models = tuple(name.strip() for name in args.models.split(",") if name.strip())
            if not args.models or not all(_MODEL_ID.fullmatch(name) for name in args.models):
                print("Provide a comma-separated list of model IDs.", file=sys.stderr)
                return 2
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
