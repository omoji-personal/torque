"""What an assistant reads before the first request. The floor reaches every host; Claude Code and Antigravity load
`.claude/rules` beside it, so a rule holds only what the floor does not say, and no two texts disagree."""
import json
from pathlib import Path
import re

REPO = Path(__file__).resolve().parents[1]
FLOOR = REPO / "floor" / "AGENTS-floor.md"
RULES = sorted((REPO / ".claude" / "rules").glob("*.md"))
MAIN_RECIPES = ("small-change", "validate-change", "verify-change", "diagnose", "undo", "handoff")
# Characters of all rule files together. 10,843 before the parts the floor repeats were taken out.
MAX_RULES = 6_000


def flat(path):
    return " ".join(path.read_text(encoding="utf-8").split())


def test_the_rules_stay_short():
    total = sum(len(path.read_text(encoding="utf-8")) for path in RULES)
    assert len(RULES) == 5 and total <= MAX_RULES, f"{total} characters; the limit is {MAX_RULES}"


def test_a_rule_repeats_no_command_of_the_floor():
    said = {" ".join(command.split()[:3]) for command in re.findall(r"`((?:torque|sf) [^`]+)`", flat(FLOOR))}
    assert len(said) > 10
    for path in RULES:
        if path.name == "tools-and-artifacts.md":
            said = {command for command in said if not command.startswith("sf ")}      # see the next test
        again = said & {" ".join(command.split()[:3]) for command in re.findall(r"`((?:torque|sf) [^`]+)`", flat(path))}
        assert not again, (path.name, again)


def test_the_floor_names_the_main_recipes_with_their_use():
    # Codex lists skills by name only, so the floor says what the main ones are for.
    text = FLOOR.read_text(encoding="utf-8")
    known = {item["name"] for item in json.loads((REPO / "workflows" / "catalogue.json").read_text(encoding="utf-8"))}
    for name in MAIN_RECIPES:
        assert name in known and re.search(rf"`{name}` \([^)]+\)", text), name


def test_the_floor_says_how_to_search_a_workspace():
    # The workspace's .gitignore holds `*`: a search from its top finds nothing in Claude Code's grep and in ripgrep.
    assert "grep -rn TEXT clients/SLUG" in flat(FLOOR)


def test_every_text_gives_the_same_check_before_a_production_deploy():
    for relative in ("floor/AGENTS-floor.md", "workflows/validate-change.md", "workflows/small-change.md",
                     ".agents/skills/salesforce-flow/references/activation-and-deploy.md",
                     ".agents/skills/salesforce-delivery/references/environments-and-release.md"):
        text = flat(REPO / relative)
        assert "--dry-run" in text and "sf project deploy validate" in text and "deploy quick --job-id" in text, relative


def test_no_recipe_or_rule_says_there_is_no_approval_step():
    # Full mode adds none; a connected workspace asks for one per write.
    wrong = re.compile(r"No Torque approval|adds no (production|mandatory)|retired Torque enforcement|policy ceremony", re.I)
    folders = ("workflows", ".claude/commands", ".claude/rules", ".agents/skills", "floor", "src/torque/data")
    assert [str(path.relative_to(REPO)) for folder in folders for path in sorted((REPO / folder).rglob("*.md"))
            if wrong.search(flat(path))] == []


def test_a_recipe_asks_for_lessons_only_when_the_task_has_none_yet():
    assert "unless you already did for this task" in flat(REPO / "workflows" / "shared" / "lessons.md")


def test_an_old_name_opens_when_typed_but_takes_no_line_in_the_assistants_list():
    # Claude Code leaves a command with this field out of what the model reads at the start; `/NAME` still works.
    records = json.loads((REPO / "workflows/catalogue.json").read_text(encoding="utf-8"))
    old = {record["name"] for record in records if record["kind"] == "compatibility"}
    assert old
    hidden = {path.stem for path in (REPO / ".claude/commands").glob("*.md")
              if "\ndisable-model-invocation: true\n" in path.read_text(encoding="utf-8").split("\n---\n")[0] + "\n"}
    assert hidden == old


def test_the_rules_alone_protect_credentials_and_orgs():
    # A workspace whose own CLAUDE.md does not import AGENTS.md gives Claude Code the rules and not the floor.
    text = " ".join(flat(path) for path in RULES)
    for command in ("sf org display", "sf org open --url-only", "sf org auth show-*", "sf org list --json"):
        assert f"`{command}`" in text and f"`{command}`" in flat(FLOOR), command
    assert "SELECT Id, Name, IsSandbox, OrganizationType FROM Organization" in text
    assert "password" in text and "auth references and recovery files" in text
