"""Torque reads the files a command names only when they are regular files: a pipe never ends its wait and a device may
never end at all. The pipes here use no memory; never put an endless device such as /dev/zero in their place."""
import io
import json
import os
import signal
import tracemalloc

import pytest

from test_approval import CONFIG, ORGS, YES, setup  # noqa: F401  (setup is a fixture)
from torque import approval, before_state, workspace as ws

FLOW = "force-app/main/default/flows/New.flow-meta.xml"
BY_NAME = "sf project deploy start -m Flow:New"
BY_FOLDER = "sf project deploy start --source-dir force-app/main/default/flows"

pipes = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="named pipes are POSIX")


@pytest.fixture
def folder(setup):
    def late(*_):
        raise AssertionError("still waiting for a file that is not a regular one")
    folder = setup[3]
    (folder / FLOW).parent.mkdir(parents=True, exist_ok=True)
    (folder / FLOW).write_text("a", encoding="utf-8")
    (folder / "sfdx-project.json").write_text(json.dumps({"packageDirectories": [{"path": "force-app"}]}),
                                              encoding="utf-8")
    if not hasattr(signal, "SIGALRM"):
        yield folder
        return
    before = signal.signal(signal.SIGALRM, late)
    signal.alarm(5)
    yield folder
    signal.alarm(0)
    signal.signal(signal.SIGALRM, before)


def approve(setup, folder, command):
    root, cid = setup[:2]
    req = approval.create_request(root, "Acme", cid, "acme-sbx", argv=[*command.split(), "--target-org", "acme-sbx"],
                                  resolve=ORGS.get, cwd=folder)
    approval.grant(root, "Acme", req["id"], presence=YES, confirm=lambda: True, out=io.StringIO(), resolve=ORGS.get)
    return lambda: approval.consume(root, "Acme", approval.call_key_for_command(req["command"]), "acme-sbx",
                                    config=CONFIG, cwd=req["cwd"])


def put_pipe(path, linked):
    path.unlink()
    pipe = path.parent / "pipe" if linked else path
    os.mkfifo(pipe)
    if linked:
        path.symlink_to(pipe)


@pipes
@pytest.mark.parametrize("linked", [False, True])
@pytest.mark.parametrize("command", [BY_NAME, "sf project deploy start"])
def test_a_project_file_that_is_a_pipe_is_refused_and_never_read(setup, folder, command, linked):
    put_pipe(folder / "sfdx-project.json", linked)
    with pytest.raises(ws.WorkspaceError, match="not a regular file"):
        approve(setup, folder, command)
    [problem] = approval.payload_root_problems(command.split(), folder)
    assert "not a regular file" in problem


@pipes
@pytest.mark.parametrize("command,swapped", [(BY_FOLDER, FLOW), (BY_NAME, FLOW), (BY_NAME, "sfdx-project.json")])
def test_a_file_swapped_for_a_link_to_a_pipe_after_the_approval_is_never_read(setup, folder, command, swapped):
    use = approve(setup, folder, command)
    put_pipe(folder / swapped, linked=True)
    assert not use()[0]


def test_a_file_over_the_size_limit_is_not_read(folder):
    with (folder / FLOW).open("wb") as big:
        big.truncate(64 * 1024 * 1024)
    tracemalloc.start()
    try:
        assert approval.payload_digest(BY_FOLDER.split(), folder) == (None, 0)
        assert tracemalloc.get_traced_memory()[1] < 8 * 1024 * 1024
    finally:
        tracemalloc.stop()


@pipes
@pytest.mark.parametrize("linked", [False, True])
@pytest.mark.parametrize("option", ["--manifest", "--post-destructive-changes"])
def test_a_manifest_that_is_a_pipe_is_never_read(folder, option, linked):
    (folder / "package.xml").write_text("<Package/>", encoding="utf-8")
    put_pipe(folder / "package.xml", linked)
    with pytest.raises(ws.WorkspaceError, match="cannot read manifest"):
        before_state.write_components(["sf", "project", "deploy", "start", option, "package.xml"], folder)


@pytest.mark.skipif(os.name == "nt", reason="chmod cannot deny directory search on Windows")
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root may look up any file")
@pytest.mark.parametrize("command", [BY_FOLDER, BY_NAME, "sf project deploy start -d " + FLOW])
def test_a_file_that_cannot_be_looked_up_is_refused(folder, command):
    flows = (folder / FLOW).parent
    flows.chmod(0o400)                          # its names can be listed, its files not opened or even looked up
    try:
        with pytest.raises(ws.WorkspaceError, match="Permission denied|cannot be looked up"):
            approval.payload_digest(command.split(), folder)
        assert isinstance(approval.payload_root_problems(command.split(), folder), list)
        (flows.parent / "package.xml").write_text("<Package/>", encoding="utf-8")
        flows.parent.chmod(0o400)
        with pytest.raises(ws.WorkspaceError, match="cannot read manifest"):
            before_state.write_components(["sf", "project", "deploy", "start", "-x", str(flows.parent / "package.xml")], folder)
    finally:
        flows.parent.chmod(0o700)
        flows.chmod(0o700)
