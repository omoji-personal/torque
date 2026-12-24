"""What the gate lets a session do with `torque mask` when client texts are kept from it."""
from pathlib import Path

import pytest

from test_connected_r2 import run, w  # noqa: F401  (w is a fixture)
from torque import gate


@pytest.mark.parametrize("command", [
    "torque mask status",
    "torque mask copy clients/acme/notes.txt --workspace . --client acme --out work",
    "python -m torque mask copy note.txt --workspace . --client acme",
    "torque mask restore answer.txt --run R --workspace . --client acme",
])
def test_a_build_only_session_does_not_mask_or_restore(command):
    allowed, reason = gate.decide("Bash", {"command": command}, Path("/w"), "build-only")
    assert not allowed and "torque mask" in reason


def test_a_connected_session_masks_a_text_of_its_own_client(w):  # noqa: F811
    assert run(w, "Bash", {"command": "torque mask copy clients/acme/notes.txt --workspace . --client acme"}).action == "allow"


@pytest.mark.parametrize("command", [
    "torque mask copy clients/beta/notes.txt --workspace . --client acme",
    "torque mask copy clients/acme/notes.txt clients/beta/notes.txt --workspace . --client acme",
    "torque mask copy notes.txt --workspace . --client beta",
    "torque mask copy clients/acme/notes.txt --workspace . --client acme --out clients/beta",
    "torque mask restore answer.txt --run R --workspace . --client beta",
    "cat clients/beta/masked/R/private/replacements.json",
])
def test_a_connected_session_leaves_another_clients_texts_alone(w, command):  # noqa: F811
    assert run(w, "Bash", {"command": command}).action == "deny"
