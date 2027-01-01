"""A snapshot belongs to an org, not to the name the org had when it was taken."""
import pytest

from jsc_revert import bundle, manifest as mf

SHORT = "00D000000000001"
OTHER = "00D000000000002"


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("JSC_REVERT_DIR", str(tmp_path / "revert"))
    return tmp_path / "revert"


def take(alias, snapshot_id, short=SHORT, captured="2026-01-02T03:04:05Z", stamp="20260102T030405Z"):
    folder = bundle.org_dir(short, alias) / f"{stamp}-{snapshot_id[:8]}"
    folder.mkdir()
    mf.save(folder, {**dict.fromkeys(("operator", "tooling", "phases", "payload", "revert_capabilities", "revert"), {}),
                     "schema_version": mf.SCHEMA_VERSION, "snapshot_id": snapshot_id, "wrapper_command": "x",
                     "operation_type": "data_record_update", "captured_at": captured,
                     "org": {"org_id_18": short + "AAA", "alias": alias}})
    return folder


def test_a_snapshot_is_found_after_the_alias_changed(store):
    folder = take("acme-old", "a" * 16)
    assert mf.load_by_id(SHORT, "acme-new", "a" * 16)[0] == folder
    assert [found[0] for found in mf.list_snapshots(SHORT, "acme-new")] == [folder]
    assert [path.name for path in store.iterdir()] == [f"{SHORT}-acme-old"]       # looking makes no folder


def test_saved_snapshot_with_an_editor_signature_is_listed_and_found():
    folder = take("acme", "a" * 16)
    path = folder / "manifest.json"
    saved = path.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8-sig")
    path.write_bytes(saved)
    assert [found[0] for found in mf.list_snapshots(SHORT, "acme")] == [folder]
    assert mf.load_by_id(SHORT, "acme", "a" * 16)[0] == folder
    assert path.read_bytes() == saved


def test_snapshots_of_every_name_are_listed_newest_first():
    old = take("acme-old", "a" * 16)
    new = take("acme-new", "b" * 16, stamp="20260202T030405Z")
    assert [found[0] for found in mf.list_snapshots(SHORT, "acme-new")] == [new, old]
    assert [found[0] for found in mf.list_snapshots(SHORT, "acme-new", limit=1)] == [new]


def test_another_orgs_snapshot_is_never_found():
    take("acme", "a" * 16, short=OTHER)
    assert mf.list_snapshots(SHORT, "acme") == []
    with pytest.raises(FileNotFoundError):
        mf.load_by_id(SHORT, "acme", "a" * 16)


def test_two_snapshots_that_start_alike_are_told_apart():
    first = take("acme-old", "a" * 8 + "1" * 8)
    second = take("acme-new", "a" * 8 + "2" * 8, stamp="20260202T030405Z")
    assert mf.load_by_id(SHORT, "acme-new", "a" * 8 + "1" * 8)[0] == first
    assert mf.load_by_id(SHORT, "acme-new", "a" * 8 + "2" * 8)[0] == second
    with pytest.raises(ValueError, match="mismatch"):
        mf.load_by_id(SHORT, "acme-new", "a" * 8 + "3" * 8)


@pytest.mark.parametrize("damage", [lambda folder: (folder / "manifest.json").unlink(),
                                    lambda folder: (folder / "manifest.json").write_text("{", encoding="utf-8"),
                                    lambda folder: (folder / "manifest.json").write_text("{}", encoding="utf-8")])
def test_a_damaged_snapshot_does_not_hide_a_good_one(damage):
    good = take("acme-new", "a" * 8 + "1" * 8)
    broken = take("acme-old", "a" * 8 + "2" * 8, stamp="20260202T030405Z")
    damage(broken)
    assert mf.load_by_id(SHORT, "acme-new", "a" * 8 + "1" * 8)[0] == good
    with pytest.raises((FileNotFoundError, ValueError, mf.ManifestValidationError)):
        mf.load_by_id(SHORT, "acme-new", "a" * 8 + "2" * 8)
