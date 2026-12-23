"""Contributor and first-use documentation contracts from the public audit."""
from pathlib import Path
import re

import torque

ROOT = Path(__file__).resolve().parents[1]


def released():
    """The last release: the newest heading with a version in the changelog."""
    return re.search(r"^## (2\.0\.0a\d+) - ", (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), re.M).group(1)


def test_main_between_two_releases_has_a_version_of_its_own():
    # `torque --version` has to tell the release from the source that follows it.
    changes = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8").split("\n## ")[1]
    number = lambda version: int(re.match(r"2\.0\.0a(\d+)", version).group(1))
    if changes.startswith("Unreleased") and "\n- " in changes:
        assert torque.__version__ == f"2.0.0a{number(released()) + 1}.dev0"
    else:
        assert torque.__version__ == released()


def test_the_front_page_says_what_torque_is_and_for_whom():
    top = " ".join((ROOT / "README.md").read_text(encoding="utf-8").split("\n## ", 1)[0].split())
    assert "command-line tool" in top and "consultants" in top and "admins" in top


def test_the_proof_page_is_current_and_names_what_ran_live():
    page = (ROOT / "docs/validation.md").read_text(encoding="utf-8")
    assert "Ran in a real org" in page and "Not tested yet" in page
    for record in ("alpha5", "alpha8", "alpha20", "alpha21", "alpha22", "alpha23"):
        assert f"(validation-{record}.md)" in page, record
    # The September record it replaced is kept under its own name.
    assert "# Validation through alpha 9" in (ROOT / "docs/validation-alpha9.md").read_text(encoding="utf-8")


def test_no_page_says_that_a_new_workspace_blocks_nothing():
    for name in ("README.md", "SECURITY.md"):
        text = " ".join((ROOT / name).read_text(encoding="utf-8").split())
        assert "blocks nothing" not in text and "does not block commands by default" not in text, name
        assert "consent, approval and control records" in text, name


def test_recipe_editing_instructions_name_sources_and_generation_order():
    instructions = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    rule = next(line for line in instructions.splitlines() if line.startswith("- Edit recipes"))
    assert "`workflows/*.md`" in rule
    # One generator writes every copy; the one it replaced is gone from the instructions.
    assert "python scripts/sync-workflows.py" in rule and "sync_adapters" not in instructions
    assert "Generated workflow adapters" in instructions


def test_readme_demonstrates_value_and_limits_before_control_details():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    install = readme.index("## Install and try")
    for text in ("**Before:**", "**After:**", "| Capability | Practical limit |",
                 "development alpha", "not a universal undo or Salesforce backup"):
        assert readme.index(text) < install
    assert install < readme.index("[delegated approver]")
    # The quick start can be pasted as it is: it checks out the last release's tag.
    assert f"git checkout --detach v{released()}\ngit rev-parse HEAD\n" in readme
    assert f"tag `v{released()}`" in readme


def test_the_one_line_install_names_the_last_release_everywhere():
    # A release attaches this wheel; an address of a version not yet released would not load.
    version = released()
    wheel = (f"https://github.com/omoji-personal/torque/releases/download/v{version}/"
             f"torque_salesforce-{version}-py3-none-any.whl")
    for name in ("README.md", "docs/first-run.md", "docs/installation.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert f"pipx install {wheel}\n" in text and f"uv tool install {wheel}\n" in text, name
        assert set(re.findall(r"https://\S+\.whl", text)) == {wheel}, name
    # The front page shows it before it asks anyone to download or unpack something.
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert readme.index(f"pipx install {wheel}") < readme.index("Download the current ZIP")


def test_ci_installs_the_wheel_the_way_the_front_page_says():
    steps = (ROOT / ".github/workflows/validate.yml").read_text(encoding="utf-8")
    assert "-m pipx install" in steps and "torque demo" in steps


def test_validation_measured_results_precede_review_process():
    record = (ROOT / "docs/validation-alpha19.md").read_text(encoding="utf-8")
    assert record.index("3,550 tests") < record.index("five rounds of adversarial review")
