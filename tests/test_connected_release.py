from pathlib import Path
import re

import torque

REPO = Path(__file__).resolve().parents[1]


def test_version_is_alpha15_or_later():
    number = re.fullmatch(r"2\.0\.0a(\d+)(\.dev\d+)?", torque.__version__)
    assert number and int(number.group(1)) >= 15
    assert f'version = "{torque.__version__}"' in (REPO / "pyproject.toml").read_text(encoding="utf-8")


def test_changelog_readme_and_record_for_alpha15():
    changelog = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "\n## 2.0.0a15 - " in changelog
    record = (REPO / "docs" / "validation-alpha15.md").read_text(encoding="utf-8")
    assert "## Review scope" in record and "Python 3." in record
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert torque.__version__ in readme.split("\n## ", 1)[0]
    assert "connected mode" in readme


def test_connected_docs_state_the_tier_one_limit():
    text = " ".join((REPO / "docs" / "connected-approval.md").read_text(encoding="utf-8").split())
    assert "can read the key and forge an approval" in text
    assert "Tier 2, `owner-uid` (recommended for stage 2)" in text
    access = " ".join((REPO / "docs" / "ai-access.md").read_text(encoding="utf-8").split())
    assert "It has three values" in access and "connected-approval.md" in access
