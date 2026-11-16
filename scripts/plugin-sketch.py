"""Build a Claude Code plugin-shaped tree from the packaged bundle and check it against the documented layout.

  python scripts/plugin-sketch.py OUT            build OUT/torque-plugin and check it
  python scripts/plugin-sketch.py --check TREE   check an existing tree only

A sketch for owner decision D2 (pilot, not a release artifact). The tree is built from src/torque/data, the same
files `workspace init` copies, so the plugin and the copies come from one source:

  .claude-plugin/plugin.json    name, version, description, license
  commands/NAME.md              the recipes, under their catalogue names (Claude Code shows them as /torque:NAME, so
                                no torque-NAME rename is needed)
  agents/NAME.md                the worker roles
  skills/NAME/SKILL.md          the knowledge skills, with their references

Not in it: the standing rules (a plugin has no rules or instruction-file component; they stay in the workspace and
in the Torque block of AGENTS.md) and the gate hook (it runs the workspace's own interpreter). Checks: the manifest
sits in .claude-plugin/ and names the plugin in kebab case; component folders sit at the root; every command and
role has frontmatter with a description; every skill folder has SKILL.md with a name and a description; file and
folder names are kebab case. Writes only under OUT; reads nothing outside this checkout.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import sys

CHECKOUT = Path(__file__).resolve().parents[1]
DATA = CHECKOUT / "src" / "torque" / "data"
NAME = "torque"
KEBAB = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_FRONTMATTER = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.S)


def _version() -> str:
    text = (CHECKOUT / "pyproject.toml").read_text(encoding="utf-8")
    return re.search(r'^version = "([^"]+)"', text, re.M).group(1)


def build(out: Path) -> Path:
    tree = out / "torque-plugin"
    if tree.exists():
        shutil.rmtree(tree)
    (tree / ".claude-plugin").mkdir(parents=True)
    manifest = {"name": NAME, "version": _version(),
                "description": "Torque's Salesforce delivery recipes, worker roles and practice skills.",
                "license": "MIT AND Apache-2.0"}
    (tree / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    for group in ("commands", "agents"):
        (tree / group).mkdir()
        for item in sorted((DATA / group).glob("*.md")):
            shutil.copyfile(item, tree / group / item.name)
    shutil.copytree(DATA / "skills", tree / "skills")
    return tree


def _fields(text: str) -> dict[str, str]:
    match = _FRONTMATTER.match(text)
    if not match:
        return {}
    fields = {}
    for line in match.group(1).splitlines():
        key, separator, value = line.partition(":")
        if separator and not line[:1].isspace():
            fields[key.strip()] = value.strip()
    return fields


def check(tree: Path) -> dict:
    problems: list[str] = []
    manifest_path = tree / ".claude-plugin" / "plugin.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {}
        problems.append(".claude-plugin/plugin.json is missing or not JSON")
    if not KEBAB.fullmatch(str(manifest.get("name", ""))):
        problems.append("plugin.json: name is missing or not kebab case")
    for key, value in manifest.items():
        if isinstance(value, str) and key in ("commands", "agents", "hooks", "mcpServers") and not value.startswith("./"):
            problems.append(f"plugin.json: {key} must be a relative path starting with ./")
    inside = [p.name for p in (tree / ".claude-plugin").iterdir() if p.name != "plugin.json"]
    if inside:
        problems.append("components inside .claude-plugin/: " + ", ".join(inside))
    counts = {}
    for group in ("commands", "agents"):
        files = sorted((tree / group).glob("*.md")) if (tree / group).is_dir() else []
        counts[group] = len(files)
        for item in files:
            if not KEBAB.fullmatch(item.stem):
                problems.append(f"{group}/{item.name}: not kebab case")
            if not _fields(item.read_text(encoding="utf-8")).get("description"):
                problems.append(f"{group}/{item.name}: no description in frontmatter")
    skills = sorted(p for p in (tree / "skills").iterdir() if p.is_dir()) if (tree / "skills").is_dir() else []
    counts["skills"] = len(skills)
    counts["skill_files"] = sum(1 for p in (tree / "skills").rglob("*") if p.is_file()) if skills else 0
    for folder in skills:
        if not KEBAB.fullmatch(folder.name):
            problems.append(f"skills/{folder.name}: not kebab case")
        page = folder / "SKILL.md"
        fields = _fields(page.read_text(encoding="utf-8")) if page.is_file() else {}
        if not page.is_file():
            problems.append(f"skills/{folder.name}: no SKILL.md")
        elif not fields.get("name") or not fields.get("description"):
            problems.append(f"skills/{folder.name}/SKILL.md: name or description missing")
        elif fields["name"] != folder.name:
            problems.append(f"skills/{folder.name}/SKILL.md: name {fields['name']} differs from its folder")
    for extra in ("rules", "CLAUDE.md", "AGENTS.md"):
        if (tree / extra).exists():
            problems.append(f"{extra}: not a plugin component; Claude Code would not load it from a plugin")
    return {"tree": str(tree), "manifest": manifest, "counts": counts, "problems": problems}


def main(argv: list[str]) -> int:
    if argv[:1] == ["--check"] and len(argv) == 2:
        result = check(Path(argv[1]))
    elif len(argv) == 1:
        result = check(build(Path(argv[0])))
    else:
        print(__doc__.split("\n\n", 1)[0])
        return 2
    print(f"{result['tree']}: " + ", ".join(f"{v} {k}" for k, v in result["counts"].items()))
    for problem in result["problems"]:
        print("problem: " + problem)
    print("layout check: " + ("passed" if not result["problems"] else f"{len(result['problems'])} problems"))
    return 1 if result["problems"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
