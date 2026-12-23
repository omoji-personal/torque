"""Every text that says what a permission set deploy does with an entry the file leaves out says the same thing: the
entry's access is removed (reproduced on a practice org on 2026-11-14, lessons/permission-set-deploy-replaces.md)."""
from pathlib import Path
import re

REPO = Path(__file__).resolve().parents[1]
FOLDERS = ("workflows", ".claude/commands", ".claude/rules", ".agents/skills", "lessons", "floor", "docs", "src/torque/data")
KEEPS = re.compile(r"(delet|remov|leav|omit)\w*\s+(out\s+)?(the|an)\s+(entry|grant)[^.]{0,40}(leaves|keeps)\s+(the\s+org's\s+)?"
                   r"(grant|access|it)", re.IGNORECASE)


def test_no_text_says_that_a_left_out_entry_keeps_its_access():
    wrong = [f"{path.relative_to(REPO)}" for folder in FOLDERS for path in sorted((REPO / folder).rglob("*.md"))
             if KEEPS.search(path.read_text(encoding="utf-8"))]
    assert wrong == []


def test_prep_changeset_says_how_to_remove_a_grant():
    text = " ".join((REPO / "workflows/prep-changeset.md").read_text(encoding="utf-8").split())
    assert "To remove a grant, set its flags to false in the full retrieved file." in text
    assert "Any entry you leave out is removed too." in text
