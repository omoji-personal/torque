#!/usr/bin/env python3
"""Check a built wheel's installed surface and accidental private/source content."""
import argparse
import json
import os
from pathlib import Path
import zipfile
import tarfile

from legacy_commands import check_source_commands
from public_hygiene import scan_distribution

REQUIRED = {
    "torque/cli.py", "torque/workspace.py", "torque/data/catalogue.json",
    "torque/changes.py", "torque/demo.py", "torque/template_updates.py",
    "jsc_common/workspace.py", "jsc_qa/data/qa-router.yaml",
    "jsc_revert/cli.py", "jsc_loganalyzer/cli.py", "jsc_memory/cli.py", "jsc_memory/recall.py",
    "jsc_browser_tests/cli.py", "meeting_processor/cli.py", "jsc_probes/cli.py",
    "jsc_ai_prompt_regression/cli.py", "jsc_advisory/data/salesforce-platform.json",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("--sdist", type=Path)
    args = parser.parse_args()
    private = os.environ.get("TORQUE_PRIVATE_DENYLIST")
    for artifact in filter(None, (args.wheel, args.sdist)):
        findings = scan_distribution(artifact, Path(private).expanduser() if private else None)
        if findings:
            raise SystemExit("Public-content scan failed:\n" + "\n".join(findings))
        print(f"Public-content scan passed: {artifact.name}; private denylist "
              + ("PASSED" if private else "NOT RUN (not configured)"))
    with zipfile.ZipFile(args.wheel) as archive:
        names = set(archive.namelist())
        missing = REQUIRED - names
        if missing:
            raise SystemExit(f"Wheel missing required runtime files: {sorted(missing)}")
        forbidden = {"local", ".git", ".sf", ".sfdx", "node_modules", "clients", "tests", "__pycache__"}
        bad = [name for name in names if forbidden.intersection(Path(name).parts)]
        if bad:
            raise SystemExit(f"Private/development content in wheel: {sorted(bad)}")
        data = json.loads(archive.read("torque/data/catalogue.json"))
        rows = data if isinstance(data, list) else data.get("workflows", data.get("commands", []))
        if not rows:
            raise SystemExit("Empty workflow catalogue")
        source_commands = check_source_commands(rows)
        for row in rows:
            if f"torque/data/commands/{row['name']}.md" not in names:
                raise SystemExit(f"Missing packaged recipe: {row['name']}")
        lessons = [name for name in names if name.startswith("torque/data/lessons/") and name.endswith(".md")]
        if not lessons:
            raise SystemExit("Wheel holds no platform lessons (torque/data/lessons/*.md)")
        if "torque/data/floor/AGENTS-floor.md" not in names:
            raise SystemExit("Wheel holds no floor block (torque/data/floor/AGENTS-floor.md): "
                             "workspace init could not write AGENTS.md")
        home = Path.home().as_posix().rstrip("/") + "/"
        prefixes = [home.replace("/", sep).encode() for sep in ("/", "\\", "\\\\")]
        home_paths = []
        for name in names:
            if name.endswith((".py", ".md", ".json", ".yaml")):
                content = archive.read(name)
                if any(prefix in content for prefix in prefixes):
                    home_paths.append(name)
        if home_paths:
            raise SystemExit(f"Developer-local absolute paths in wheel: {home_paths}")
        print(f"Wheel surface verified: {len(names)} entries, {len(rows)} recipes, "
              f"{len(source_commands)} legacy command mappings.")
    if args.sdist:
        with tarfile.open(args.sdist) as archive:
            paths = [Path(member.name) for member in archive.getmembers()]
            forbidden = {"local", "work", ".git", ".sf", ".sfdx", "node_modules", ".venv", ".venv-continuation", "clients"}
            bad = [str(p) for p in paths if forbidden.intersection(p.parts) or p.name == "torque-marketing.md"]
            if bad:
                raise SystemExit(f"Private/generated source distribution content: {bad}")
            relative = {Path(*p.parts[1:]).as_posix() for p in paths}
            required = {"scripts/test-offline.py", "workflows/catalogue.json", "AGENTS.md", "pyproject.toml", "MANIFEST.in",
                        "lessons/describe-before-deploy.md",
                        "SECURITY.md", "CONTRIBUTING.md", "CHANGELOG.md", "docs/installation.md"}
            if not required <= relative:
                raise SystemExit(f"Source distribution missing: {sorted(required - relative)}")
            print(f"Source distribution surface verified: {len(paths)} entries, source workflows and offline test harness included.")


if __name__ == "__main__":
    main()
