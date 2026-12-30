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
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8").split("[project]\n", 1)[1].split("\n[", 1)[0]
    assert f'version = "{torque.__version__}"' in project.splitlines()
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


def test_release_guides_link_to_the_latest_validation_record():
    alpha = released().split("a")[-1]
    record = ROOT / "docs" / f"validation-alpha{alpha}.md"
    assert "## Remaining acceptance" in record.read_text(encoding="utf-8")
    for name in ("README.md", "docs/validation.md", "docs/installation.md"):
        page = ROOT / name
        link = record.relative_to(page.parent).as_posix()
        assert f"]({link})" in page.read_text(encoding="utf-8"), name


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
    assert f"release `v{version}`" in (ROOT / "docs/first-run.md").read_text(encoding="utf-8")
    installation = (ROOT / "docs/installation.md").read_text(encoding="utf-8")
    for command in ("demo torque-demo", "--version"):
        assert f"uvx --from {wheel} torque {command}\n" in installation


def test_a_newcomer_can_follow_one_page_and_paste_one_box_at_a_time():
    # Walked on 23 December 2026 from an empty folder on a Mac without pipx and with its own old Python.
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    guide = (ROOT / "docs/first-run.md").read_text(encoding="utf-8")
    assert "**New here?** [Start here" in readme.split("\n## ", 1)[0]
    steps = guide[guide.index("## Get Torque"):guide.index("## Review the change")]
    # An installer that brings its own Python comes first; the ZIP with Python and pip is the second way.
    order = ["astral.sh/uv/install.sh", "uv tool install https://", "```sh\ntorque demo torque-demo\n```",
             "```sh\ncd torque-demo\n```",
             "## From the ZIP, without uv", "python3 --version", "python3 -m venv .venv"]
    assert [steps.index(text) for text in order] == sorted(steps.index(text) for text in order)
    for name, text in (("README.md", readme), ("docs/first-run.md", guide), ("docs/installation.md",
                       (ROOT / "docs/installation.md").read_text(encoding="utf-8"))):
        boxes = [box.split("```")[0] for box in re.split(r"```(?:sh|powershell)\n", text)[1:]]
        for box in boxes:
            # Two installers in one box get pasted together; a version check needs a stop behind it.
            assert not ("pipx install http" in box and "uv tool install" in box), name
            if name != "docs/installation.md":
                assert not (re.search(r"^(python3|py -3) --version\n.", box, re.M)), box
            # A demo without the step into its folder leaves the next command without its files.
            if "torque demo torque-demo" in box and "uvx" not in box:
                assert "cd torque-demo\n" in text[text.index(box):][:400], name
            # The finding is in the first report; a second one pasted with it pushes it off the screen.
            assert not ("training/proposed" in box and "training/revised" in box), name
            # uv and pipx give a `torque` command, no `python -m torque`.
            assert name != "README.md" or "python -m torque" not in box
    # Whoever has no uv cannot run `uv tool update-shell`, and has no ZIP yet either.
    table = guide[guide.index("## Troubleshooting"):]
    missing_uv = next(line for line in table.splitlines() if "`uv: command not found`" in line)
    blocked = next(line for line in table.splitlines() if "`torque.exe` is blocked" in line)
    assert "update-shell" not in missing_uv and "(#get-the-files)" in missing_uv and "(#get-the-files)" in blocked
    # On Windows winget brings uv without putting the folder of its programs on the PATH (the script for Mac and
    # Linux does), so the line that does it comes before the first use of `torque`, not in the help further down.
    windows = steps[steps.index("uv tool install https://"):steps.index("torque demo torque-demo")]
    assert "```powershell\nuv tool update-shell\n```" in windows and "open a new one" in windows
    # From the ZIP there is no uv or pipx, only the first window knows `torque`, and the demo lies beside the source.
    not_found = next(line for line in table.splitlines() if line.startswith("| `torque: command not found`"))
    no_files = next(line for line in table.splitlines() if "`no such file or folder: training/proposed`" in line)
    assert "ZIP" in not_found and "export PATH" in not_found and "cd ../torque-demo" in not_found
    assert "cd ../torque-demo" in no_files and r"cd ..\torque-demo" in no_files


def test_ci_installs_the_wheel_the_way_the_front_page_says():
    steps = (ROOT / ".github/workflows/validate.yml").read_text(encoding="utf-8")
    assert "-m pipx install" in steps and "-m uv tool install" in steps and steps.count("/torque demo ") == 2


def test_validation_measured_results_precede_review_process():
    record = (ROOT / "docs/validation-alpha19.md").read_text(encoding="utf-8")
    assert record.index("3,550 tests") < record.index("five rounds of adversarial review")


def test_every_data_file_of_a_package_is_named_for_the_wheel():
    # setuptools no longer finds them by itself: that printed hundreds of lines of warnings at every
    # install from source, and a newcomer took them for a broken install.
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "[tool.setuptools]\ninclude-package-data = false\n" in text
    roots = re.findall(r'"([^"]+)"', text[text.index("where = ["):text.index("exclude = [")])
    named = dict(re.findall(r'^(\w+) = \[(.*)\]$', text[text.index("[tool.setuptools.package-data]"):].split("\n\n")[0], re.M))
    for root in roots:
        for package in (p.parent for p in (ROOT / root).glob("*/__init__.py")):
            if package.name.startswith(("tests", "vendor")):
                continue
            covered = {file for glob in re.findall(r'"([^"]+)"', named.get(package.name, "")) for file in package.glob(glob)}
            # A script in a folder without __init__.py is data too: setuptools would leave it out without a word.
            data = {file for file in package.rglob("*") if file.is_file() and file.suffix not in (".pyc", ".pyo")
                    and not (file.suffix == ".py" and (file.parent / "__init__.py").exists())
                    and file.name != ".DS_Store"}
            assert not data - covered, sorted(str(file.relative_to(ROOT)) for file in data - covered)
