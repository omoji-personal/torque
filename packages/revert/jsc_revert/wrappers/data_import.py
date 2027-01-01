"""jsc data import wrapper — sf data import tree with sObject-tree pre-snapshot.

Phase I.4-extended-2 (v7.17.0). Tree imports create N records across multiple
sObjects. Best-effort revertibility: collect all inserted record IDs from the
sf JSON output, store as before_ids for delete-by-id revert. FK chains may
block the revert if children reference parents that were created in the same
import.
"""

from __future__ import annotations

import argparse
import sys
import re
import time
from pathlib import Path

from . import _common as c
from .. import evidence_json


def _stage_plan(source: Path, folder: Path):
    """Keep the original plan and submit a local plan pointing only at captured inputs."""
    raw = source.read_bytes()
    plan = evidence_json.loads(raw.decode("utf-8-sig"))
    if not isinstance(plan, list) or not plan:
        raise ValueError("Empty tree plan")
    c.bundle.atomic_write_bytes(folder / "import_plan.json", raw)
    expected = 0
    for group, entry in enumerate(plan):
        files = entry.get("files") if isinstance(entry, dict) else None
        if not isinstance(files, list) or not files:
            raise ValueError("Missing tree input")
        for index, item in enumerate(files):
            name = item.get("file") if isinstance(item, dict) else item
            if not isinstance(name, str) or not name.strip():
                raise ValueError("Missing tree filename")
            path = source.parent / name
            if c.bundle.is_link(path):
                raise ValueError("Linked tree input")
            data = path.read_bytes()
            tree = evidence_json.loads(data.decode("utf-8-sig"))
            records = tree.get("records") if isinstance(tree, dict) else None
            if not isinstance(records, list) or not records or not all(isinstance(row, dict) for row in records):
                raise ValueError("Missing tree records")
            pending = list(records)
            while pending:
                row = pending.pop()
                if not isinstance(row, dict):
                    raise ValueError("Invalid tree record")
                expected += 1
                for field in row.values():
                    if isinstance(field, dict) and isinstance(field.get("records"), list):
                        pending.extend(field["records"])
            local = f"tree-{group}-{index}.json"
            c.bundle.atomic_write_bytes(folder / local, data)
            if isinstance(item, dict):
                item["file"] = local
            else:
                files[index] = local
    staged = folder / "submitted-plan.json"
    c.bundle.atomic_write_json(staged, plan)
    return staged, len(raw), expected


def run(args: argparse.Namespace) -> int:
    wrapper_command = f"jsc data import -o {args.target_org} --plan {args.plan}"
    ctx = c.WrapperContext(
        operation_type="data_record_import",
        target_org=args.target_org,
        wrapper_command=wrapper_command,
    )
    rc = ctx.resolve_org()
    if rc: return rc
    rc = ctx.acquire_org_lock()
    if rc: return rc

    try:
        ctx.init_snapshot_dir()

        # Pre: capture plan contents for forensics (no live query — import is creates)
        t0 = time.monotonic()
        plan_path = Path(args.plan)
        try:
            staged, size, expected = _stage_plan(plan_path, ctx.snap_dir)
        except (OSError, ValueError, RecursionError):
            message = "Could not capture the import plan and its record files. No import was submitted."
            ctx.manifest["snapshot_status"] = "failed"
            ctx.update_phase("pre_snapshot", status="failed", error=message)
            ctx.save()
            print(message, file=sys.stderr)
            return c.EXIT_PRESNAP_FAILED_PROD
        ctx.manifest["payload"] = {
            "plan_path": str(plan_path),
            "plan_size_bytes": size,
            "submitted_plan": str(staged),
            "input_row_count": expected,
            "inserted_record_ids": [],
            "inserted_by_sobject": {},
        }
        ctx.set_revert_capabilities()
        ctx.update_phase("pre_snapshot",
            status="complete",
            duration_seconds=round(time.monotonic() - t0, 2),
        )
        ctx.save()

        # ── Underlying ────────────────────────────────────────────────────
        t0 = time.monotonic()
        cmd = ["sf", "data", "import", "tree",
               "--target-org", args.target_org,
               "--plan", str(staged), "--json"]
        exit_code, stdout, stderr = c.run_sf_subprocess(cmd, timeout_seconds=600, cwd=str(ctx.snap_dir))
        duration = round(time.monotonic() - t0, 2)
        c.bundle.atomic_write_text(ctx.snap_dir / "underlying-result.json", stdout)

        ids, by_sobject = _extract_inserted_ids(stdout)
        snapshot_status = "complete" if exit_code == 0 and len(ids) == expected else "partial"
        ctx.manifest["snapshot_status"] = snapshot_status
        ctx.update_phase("underlying_command",
            status=snapshot_status, exit_code=exit_code, duration_seconds=duration,
            raw_artifact_paths=[str(ctx.snap_dir / "underlying-result.json"),
                                str(ctx.snap_dir / "import_plan.json")],
        )

        # Post: parse inserted record IDs from sf output
        t0 = time.monotonic()
        ctx.manifest["payload"]["inserted_record_ids"] = ids
        ctx.manifest["payload"]["inserted_by_sobject"] = by_sobject
        ctx.update_phase("post_finalize",
            status=snapshot_status,
            duration_seconds=round(time.monotonic() - t0, 2),
        )
        return c.finish_record_capture(ctx, snapshot_status, before_ok=True, after_ok=bool(ids))

    finally:
        ctx.release_lock()


def _extract_inserted_ids(stdout: str) -> tuple[list[str], dict[str, list[str]]]:
    """Parse `sf data import tree --json` output. Returns (all_ids, by_sobject)."""
    try:
        data = evidence_json.loads(stdout)
    except (ValueError, RecursionError):
        return [], {}
    if not isinstance(data, dict) or type(data.get("status", 0)) is not int or data.get("status", 0) != 0:
        return [], {}
    result = data.get("result", [])
    if not isinstance(result, list):
        return [], {}
    all_ids: list[str] = []
    by_sobject: dict[str, list[str]] = {}
    seen = set()
    for entry in result:
        if not isinstance(entry, dict) or entry.get("success", True) is not True or entry.get("errors"):
            return [], {}
        rid, sobj = entry.get("id"), entry.get("type")
        if (not isinstance(rid, str) or not re.fullmatch(r"[A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?", rid)
                or rid[:15] in seen or not isinstance(sobj, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", sobj)):
            return [], {}
        seen.add(rid[:15])
        all_ids.append(rid)
        by_sobject.setdefault(sobj, []).append(rid)
    return all_ids, by_sobject
