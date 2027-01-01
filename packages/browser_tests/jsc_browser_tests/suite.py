"""suite.py — top-level suite: flow discovery now; full orchestration in Phase 3."""
from __future__ import annotations
import os
import importlib.util
import hashlib

import importlib
import pkgutil
from pathlib import Path
from torque.workspace import is_link
from .diagnostics import exception_detail, redact, artifact_child


def _flow_files(root: Path):
    def unreadable(exc):
        raise exc

    for folder, dirs, files in os.walk(root, onerror=unreadable):
        dirs[:] = [d for d in dirs if not is_link(Path(folder, d))]
        for name in files:
            if name.endswith(".py"):
                yield Path(folder, name)


def discover_flows() -> list:
    """Discover generic built-ins plus explicitly configured trusted Python flows.

    TORQUE_BROWSER_FLOWS is an os.pathsep-separated list of files/directories.
    Those files are executable operator configuration; none are auto-discovered
    from client documents or downloaded content.
    """
    from .library.smoke_login import FLOW
    found = [FLOW]
    for item in filter(None, os.environ.get("TORQUE_BROWSER_FLOWS", "").split(os.pathsep)):
        root = Path(item).expanduser().resolve()
        paths = sorted(_flow_files(root), key=lambda p: p.relative_to(root).as_posix()) if root.is_dir() else [root]
        for path in paths:
            if path.name.startswith("_"):
                continue
            if not path.is_file():
                raise ValueError(f"Configured browser flow does not exist: {path}")
            name = "torque_client_flow_" + hashlib.sha256(str(path).encode()).hexdigest()[:16]
            spec = importlib.util.spec_from_file_location(name, path)
            if spec is None or spec.loader is None:
                raise ValueError(f"Cannot load browser flow: {path}")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            flow = getattr(module, "FLOW", None)
            if flow is None or getattr(flow, "spec", None) is None:
                raise ValueError(f"Configured browser flow must export FLOW with a FlowSpec: {path}")
            if any(f.spec.name == flow.spec.name for f in found):
                raise ValueError(f"Duplicate browser flow name: {flow.spec.name}")
            found.append(flow)
    return found


class WriteGateError(Exception):
    """Raised when the target org is not safe to write TEST records to."""


def resolve_write_gate(org_info, has_token: bool = False, trust_sandbox: bool = False,
                       *, allow_production_writes: bool = False) -> bool:
    """Explicit run-level production test-data choice; never reads a global token."""
    if org_info is None:
        raise WriteGateError("Cannot identify target org; reconnect the explicitly selected org.")
    kind = getattr(org_info, "detected_org_type", "unknown")
    if kind in ("sandbox", "developer"):
        return True
    if kind == "production" and allow_production_writes:
        return True
    raise WriteGateError("Test records require an identified sandbox/developer org or --allow-production-writes for an identified production org.")


def _resolve_org_lazy(target_org):
    """Resolve org type via the (separate) jsc_revert package; None if unavailable/offline."""
    try:
        from jsc_revert.org_detect import resolve_org
        return resolve_org(target_org)
    except Exception:
        return None


async def _live_cell_executor(cell, config):
    """Default executor: reuse run_flow_variation (owns browser+auth+cell_runner)."""
    import dataclasses
    from pathlib import Path
    from .runner import run_flow_variation
    var = dataclasses.replace(cell.variation, profile=cell.profile)
    seed = config.get("seed") or {}
    test_user = None
    if cell.profile != "admin":
        test_user = (seed.get("users") or {}).get(cell.profile)
    return await run_flow_variation(
        cell.flow, var, config["target_org"], Path(config["run_dir"]),
        test_user=test_user, headed=config.get("headed", False),
        sf_client=config["sf"], values=config.get("values") or {}, runid=config.get("runid"),
        expected_org_id=config.get("expected_org_id"),
    )


async def _live_preflight(config):
    """Login-As/Logout-As smoke for each declared non-admin user, once, before the matrix."""
    profiles = config.get("profiles") or ["admin"]
    seed = config.get("seed") or {}
    needed = [p for p in profiles if p != "admin"]
    if not needed:
        return {}
    missing = [p for p in needed if not (seed.get("users") or {}).get(p, {}).get("user_id")]
    if missing:
        return {**{p: "FAIL" for p in missing}, "preflight_error": "Missing test user for requested profile(s)"}
    from . import auth
    auth.refuse_debug_env_before_sign_in(auth.cdp_endpoint_from_env())
    from playwright.async_api import async_playwright
    from .matrix import login_as_preflight
    sf = config["sf"]
    async with async_playwright() as pw:
        # Asked for once Playwright runs, just before the browser is sent to it.
        admin_auth = auth.get_admin_auth(sf, config["target_org"])
        expected = config.get("expected_org_id") or seed.get("org_id_18")
        if expected and admin_auth.org_id_18[:15] != expected[:15]:
            raise auth.AuthError("The org changed before preflight. No flow was executed.")
        sess = await auth.open_session(pw, admin_auth,
                                       cdp_endpoint=auth.cdp_endpoint_from_env(),
                                       headed=config.get("headed", False))
        try:
            selected_seed = {"users": {p: seed["users"][p] for p in needed}}
            return await login_as_preflight(sess.page, selected_seed, admin_auth, auth.sign_in_client(sess, sf))
        finally:
            await auth.close_session(sess)


# Keys of a preflight result that are text about the run, not a role's PASS or FAIL.
# A warning is kept in the manifest and does not stop the run; an error does.
PREFLIGHT_NOTES = ("preflight_error", "preflight_warning")


def _not_executed(preflight_results: dict) -> str:
    """Why no cell ran, with the preflight's own (redacted) reason and each role's result,
    so --json and the console show the cause, not only that the preflight failed."""
    roles = ", ".join(f"{k}={v}" for k, v in preflight_results.items() if k not in PREFLIGHT_NOTES)
    reason = preflight_results.get("preflight_error") or "a role did not pass"
    return redact("Not executed: browser preflight failed: " + str(reason) + (f" ({roles})" if roles else ""))


async def run_suite(config) -> int:
    """End-to-end: write-gate -> expand cells -> run each (via cell_executor) ->
    score -> manifest/report -> exit code. Returns the exit code.
    """
    from pathlib import Path
    from .matrix import expand_cells
    from . import report, manifest
    from .runner import FlowResult

    from .sf_client import SfClient

    sf = config["sf"]
    target_org = config.get("target_org") or getattr(sf, "target_org", None)
    if not target_org:
        raise ValueError("An explicit target org is required")
    if isinstance(sf, SfClient) and sf.target_org != target_org:
        raise ValueError("Suite target org differs from the Salesforce client target")

    outputs = [Path(config[key]) for key in ("manifest_path", "report_md_path", "audit_log") if config.get(key)]
    if (any(p.is_symlink() or (p.exists() and not p.is_file()) for p in outputs)
            or len({os.path.normcase(str(p.resolve())).casefold() for p in outputs}) != len(outputs)):
        import sys
        print("Choose separate regular files for the manifest, report and audit log.", file=sys.stderr)
        return 2

    flows = config.get("flows")
    if flows is None:
        flows = discover_flows()
    if not flows:
        return 2  # no tests is not a successful suite
    requires_writes = any(getattr(f.spec, "writes", True) for f in flows)
    org_info = config.get("org_info")
    if requires_writes and "org_info" not in config:
        org_info = _resolve_org_lazy(target_org)
    try:
        write_gate_ok = (not requires_writes) or resolve_write_gate(org_info, allow_production_writes=config.get("allow_production_writes", False))
    except WriteGateError:
        write_gate_ok = False

    profiles = config.get("profiles") or ["admin"]
    results: list = []
    preflight_results: dict = {}
    survivors: dict = {}
    cleanup_status = "NOT_CHECKED" if requires_writes else "NOT_APPLICABLE"
    cleanup_detail = "No mutation declared" if not requires_writes else "Run did not reach cleanup verification"
    from .provisioning.fixtures import new_runid
    runid = config.get("runid") or new_runid()

    if write_gate_ok:
        from .provisioning.object_registry import load_registry
        from .provisioning.teardown import MissingCount, carrier_scope, verify_zero_leak
        base = Path(config.get("run_dir") or ".")
        run_dir = artifact_child(base, runid)
        try:
            run_dir.mkdir(parents=True, exist_ok=False, mode=0o700)
        except FileExistsError:
            import sys
            print("This browser run folder already exists. Use a new run ID.", file=sys.stderr)
            return 2
        cell_config = {**config, "target_org": target_org, "run_dir": str(run_dir), "runid": runid}
        expected = getattr(org_info, "org_id_18", None)
        seeded = (config.get("seed") or {}).get("org_id_18")
        if expected and seeded and expected[:15] != seeded[:15]:
            import sys
            print("The selected org differs from the browser seed. No flow was executed.", file=sys.stderr)
            return 2
        cell_config["expected_org_id"] = expected or seeded
        # Preserve the record-name prefix independently of the encoded artifact path.
        cells = expand_cells(flows, profiles)
        cell_config["profiles"] = list(dict.fromkeys(c.profile for c in cells if c.applicable))

        preflight = config.get("preflight", _live_preflight)
        try:
            preflight_results = await preflight(cell_config) or {}
        except Exception as e:
            preflight_results = {"preflight_error": exception_detail(e)}
        preflight_failed = bool(preflight_results.get("preflight_error")) or any(
            value != "PASS" for key, value in preflight_results.items() if key not in PREFLIGHT_NOTES)
        stopped = preflight_failed
        if preflight_failed:
            cleanup_status = "NOT_APPLICABLE"
            cleanup_detail = "No flow executed because browser-session preflight failed"

        executor = config.get("cell_executor") or _live_cell_executor
        executed = 0
        ran_writer = False
        for cell in cells:
            if not cell.applicable:
                not_applicable = FlowResult(flow_name=cell.flow.spec.name, profile=cell.profile,
                                            target_org=target_org, overall_status="NOT_APPLICABLE")
                results.append(not_applicable)
                if config.get("on_result"):
                    config["on_result"](not_applicable)
                continue
            variation = str(getattr(cell.variation, "name", "") or "")
            cell_id = f"{cell.flow.spec.name}/{variation}/{cell.profile}"
            artifact_dir = ""
            if cell.variation is None:
                fr = FlowResult(flow_name=cell.flow.spec.name, profile=cell.profile,
                                target_org=target_org, overall_status="INCOMPLETE",
                                error="No variation is configured for this declared profile")
            elif stopped:
                fr = FlowResult(flow_name=cell.flow.spec.name, profile=cell.profile,
                                target_org=target_org, overall_status="INCOMPLETE",
                                error=_not_executed(preflight_results) if preflight_failed else
                                "Not executed: browser session restoration failed in an earlier cell")
            else:
                # Each executed cell gets its own evidence folder, so a later variation or
                # user cannot overwrite an earlier one's screenshot of the same name. The
                # name is short on purpose (Windows path length); the manifest says which
                # flow, variation and profile it belongs to.
                artifact_dir = f"c{executed}"
                executed += 1
                cell_dir = run_dir / artifact_dir
                try:
                    cell_dir.mkdir(exist_ok=False, mode=0o700)
                    ran_writer = ran_writer or getattr(cell.flow.spec, "writes", True)
                    fr = await executor(cell, {**cell_config, "run_dir": str(cell_dir), "cell_id": cell_id})
                    if (not isinstance(fr, FlowResult) or fr.profile != cell.profile or fr.target_org != target_org
                            or fr.flow_name not in (cell.flow.spec.name, getattr(cell.flow, "name", None))
                            or not isinstance(fr.side_effects, dict)):
                        raise ValueError("Browser result missing or for a different test, profile or org")
                except Exception as exc:
                    fr = FlowResult(flow_name=cell.flow.spec.name, profile=cell.profile,
                                    target_org=target_org, overall_status="FAIL",
                                    error=exception_detail(exc))
            fr.variation, fr.cell_id, fr.artifact_dir = variation, cell_id, artifact_dir
            fr.side_effects = fr.side_effects or {}
            fr.side_effects["is_happy"] = (getattr(cell.variation, "expect", "success") == "success")
            fr.side_effects["is_crud"] = (cell.flow.spec.workflow == "CRUD")
            results.append(fr)
            stopped = stopped or bool(fr.side_effects.get("stop_suite"))
            if config.get("on_result"):
                config["on_result"](fr)

        # post-run zero-leak verification: TEST-<runid> carrier survivors == teardown leak
        try:
            carriers, gap = carrier_scope(load_registry(config.get("registry_path")))
            if carriers and not preflight_failed:
                if not ran_writer:
                    gap = ""  # A read-only run leaves no child records.
                unknown = False
                try:
                    survivors = verify_zero_leak(sf, runid, carriers)
                except MissingCount as exc:
                    survivors = exc.survivors
                    unknown = exc.query_failed
                    gap = f"{gap} {exc}".strip()
                cleanup_status = "LEAK_OBSERVED" if survivors else ("NOT_CHECKED" if gap else "OBSERVED_CLEAR")
                if unknown and not survivors:
                    cleanup_status = "UNKNOWN"
                cleanup_detail = gap or (f"Queried {len(carriers)} configured objects by this run's name prefix; "
                                         "no claim about objects outside that scope.")
            elif requires_writes and not preflight_failed:
                cleanup_status = "NOT_CHECKED"
                cleanup_detail = "No test-record registry supplied for this mutating flow; cleanup has not been verified."
        except Exception as exc:
            cleanup_status = "UNKNOWN"
            cleanup_detail = f"Cleanup verification failed: {type(exc).__name__}"

    score = report.score_run(results)
    teardown_leak = (any((r.side_effects or {}).get("teardown_error") for r in results)
                     or bool(survivors)
                     or cleanup_status in ("UNKNOWN", "NOT_CHECKED"))

    mpath = config.get("manifest_path")
    if mpath:
        manifest.write(mpath, results, score, config.get("audit_entries") or [],
                       audit_log=config.get("audit_log"),
                       extra={"target_org": target_org, "runid": runid,
                              "preflight": redact(preflight_results), "leak_survivors": survivors,
                              "cleanup_status": cleanup_status, "cleanup_detail": cleanup_detail})
    md_path = config.get("report_md_path")
    if md_path:
        from .login import write_private
        write_private(Path(md_path), redact(report.render_md(results, score) + f"\nCleanup: {cleanup_status}. {cleanup_detail}\n"))

    return report.exit_code(score, write_gate_ok=write_gate_ok, teardown_leak=teardown_leak)
