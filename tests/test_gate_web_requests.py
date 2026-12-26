"""A web request that can change something shows the host it goes to, or the gate asks (connected
mode) or stops it (build-only). None of these examples go to a shell or a network."""
import json
from pathlib import Path

import pytest

from torque import gate
from test_gate_command_reader import judge, w  # noqa: F401 - the build-only workspace
from test_gate_connected import run, w as connected  # noqa: F401 - the connected one

with (Path(__file__).parent / "data" / "gate-web-requests.jsonl").open(encoding="utf-8") as lines:
    CASES = [json.loads(line) for line in lines]


def test_build_only_stops_a_change_at_a_hidden_address(w):  # noqa: F811
    wrong = [c for c in CASES if judge(w, c["command"], tool=c["tool"])[0] == c["hidden"]]
    assert not wrong
    ok, reason = judge(w, 'curl -X DELETE "$URL"')
    assert not ok and "Write the address out" in reason


def test_connected_mode_asks_about_a_change_at_a_hidden_address(connected):  # noqa: F811
    for case in CASES:
        decision = run(connected, case["tool"], {"command": case["command"]})
        if case["hidden"]:
            assert decision.action in ("ask", "deny"), case
        elif case["tool"] == "Bash" and "-e robots" not in case["command"]:
            assert decision.action == "allow", (case, decision.reason)


WEB = "https:" + "//"  # split, so that the public-content scan does not take a variable for a real host


@pytest.mark.parametrize("address, shown", [
    ("https://example.com/$ID", True), ("example.com", True), ("http://localhost:$PORT/x", True),
    ("http://[::1]:8080/x", True), (WEB + "user:$PW@example.com/x", True), ("file:///tmp/$X", True),
    ("$URL", False), (WEB + "$HOST/x", False), (WEB + "example$X/x", False), (WEB + "x@$HOST", False),
    ("https://acme%2Eexample.com", False), ("https://{a,b}.example.com", False), ("", False), ("http:$X", False),
    ("https://acme\u3002example.com", False), ("$(cat url.txt)", False), ("${BASE:-http://localhost}/x", False),
])
def test_only_a_plain_host_counts_as_shown(address, shown):
    assert gate._web_host_shown(address) is shown


@pytest.mark.parametrize("name, args, hidden", [
    ("curl", ["-X", "GET", "$U"], False), ("curl", ["-G", "-d", "a=b", "$U"], False), ("curl", ["-I", "$U"], False),
    ("curl", ["-H", "$AUTH", "$U"], False), ("curl", ["-o", "$F", "-d", "x", "https://example.com"], False),
    ("curl", ["-sSLd", "x", "$U"], True), ("curl", ["--reques", "PUT", "$U"], True), ("curl", ["-Kfile"], True),
    ("curl", ["https://example.com", "--next", "-d", "x", "$U"], True), ("curl", ["$A", "$B"], True),
    ("wget", ["-O", "$F", "$U"], False), ("wget", ["--post-data=x", "$U"], True), ("http", ["GET", "$U"], False),
    ("http", ["$U", "a=b"], True), ("irm", ["-Method", "Get", "$u"], False), ("irm", ["$u", "-Method", "Put"], True),
    ("curl", ["$BASE/services/data/v65.0/query"], True), ("curl", ["--help"], False), ("ls", ["$U"], False),
])
def test_what_a_request_says_of_itself(name, args, hidden):
    assert bool(gate.web_request_hidden(name, args)) is hidden
