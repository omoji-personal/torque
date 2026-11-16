"""The D2 plugin sketch: the tree built from the bundle passes the documented layout check, and the check catches
the shapes Claude Code would not load. Offline; writes only under tmp_path."""
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "plugin-sketch.py"


@pytest.fixture(scope="module")
def sketch():
    spec = importlib.util.spec_from_file_location("plugin_sketch", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_built_tree_passes_the_layout_check(sketch, tmp_path):
    tree = sketch.build(tmp_path)
    result = sketch.check(tree)
    assert result["problems"] == []
    data = sketch.DATA
    assert result["counts"]["commands"] == len(list((data / "commands").glob("*.md")))
    assert result["counts"]["agents"] == len(list((data / "agents").glob("*.md")))
    assert result["counts"]["skills"] == len([p for p in (data / "skills").iterdir() if p.is_dir()])
    assert json.loads((tree / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["name"] == "torque"
    assert not (tree / "rules").exists()


def test_the_check_names_what_a_plugin_cannot_carry(sketch, tmp_path):
    tree = sketch.build(tmp_path)
    (tree / "rules").mkdir()
    (tree / "commands" / "Bad_Name.md").write_text("no frontmatter\n", encoding="utf-8")
    (tree / ".claude-plugin" / "commands").mkdir()
    problems = sketch.check(tree)["problems"]
    assert any(p.startswith("rules:") for p in problems)
    assert any("Bad_Name.md: not kebab case" in p for p in problems)
    assert any("Bad_Name.md: no description" in p for p in problems)
    assert any("inside .claude-plugin/" in p for p in problems)
