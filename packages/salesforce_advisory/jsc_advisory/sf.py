"""The only Salesforce execution boundary used by :mod:`jsc_advisory`.

This module makes the package's read-only contract executable. Even if a future
caller passes the wrong argv, ``SfClient`` refuses every Salesforce CLI shape
except ``sf data query`` and ``sf sobject describe`` before spawning a process.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from typing import Sequence
from jsc_common.soql import soql_literal

try:  # the shared launcher finds sf where Windows installs it as a batch file
    from jsc_common.tools import run as run_tool
except ImportError:
    run_tool = subprocess.run


class AdvisorySafetyError(RuntimeError):
    """A caller attempted to leave the package's read-only command surface."""


class Unknown(RuntimeError):
    """A Salesforce fact could not be established; it is never an empty result."""

    code = ""
    unsupported_object = ""


_API_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
def require_api_name(value: str, label: str = "API name") -> str:
    """Return a syntactically safe Salesforce API identifier or raise ValueError."""
    if not value or not _API_NAME.fullmatch(value):
        raise ValueError(f"invalid {label}: {value!r}")
    return value


def first_reason(stderr: str, stdout: str = "") -> str:
    """Extract a useful, single-line failure reason from CLI output."""
    for raw in (stderr + "\n" + stdout).splitlines():
        line = re.sub(r"\x1b\[[0-9;]*m", "", raw).strip(" ›\t")
        if not line or re.match(r"^(warning|info|note)\b", line, re.I):
            continue
        if re.search(r"\berror\b|not found|invalid|expired|no org config", line, re.I):
            return line[:220]
    for raw in (stderr + "\n" + stdout).splitlines():
        line = raw.strip()
        if line:
            return line[:220]
    return "Salesforce CLI failed without a readable reason"


@dataclass(frozen=True)
class Invocation:
    argv: tuple[str, ...]
    timeout: int


class SfClient:
    """Small JSON-mode client whose public methods are both read-only."""

    def __init__(self) -> None:
        self.invocations: list[Invocation] = []

    @staticmethod
    def _assert_read_only(args: Sequence[str]) -> None:
        """Accept only the two exact argv shapes constructed below.

        Checking only the first two words would let a future caller append a
        new CLI flag with local side effects. This package does not intercept or
        restrict the toolkit's ordinary shell commands; it narrowly constrains its own
        subprocess boundary.
        """
        values = tuple(args)
        query_shape = (
            len(values) in (7, 8)
            and values[:3] == ("data", "query", "--target-org")
            and bool(values[3]) and not values[3].startswith("-")
            and values[4:6] == ("--json", "--query")
            and bool(values[6])
            and (len(values) == 7 or values[7] == "--use-tooling-api")
        )
        describe_shape = (
            len(values) == 7
            and values[:3] == ("sobject", "describe", "--target-org")
            and bool(values[3]) and not values[3].startswith("-")
            and values[4] == "--sobject"
            and bool(values[5]) and not values[5].startswith("-")
            and values[6] == "--json"
        )
        if not (query_shape or describe_shape):
            raise AdvisorySafetyError(
                "jsc-advisory may only execute its fixed `sf data query` and "
                "`sf sobject describe` JSON argv shapes"
            )

    def run(self, args: Sequence[str], timeout: int = 120) -> dict:
        self._assert_read_only(args)
        argv = ("sf", *tuple(args))
        self.invocations.append(Invocation(argv=argv, timeout=timeout))
        try:
            proc = run_tool(argv, capture_output=True, text=True, timeout=timeout)
        except (subprocess.TimeoutExpired, OSError, UnicodeError) as exc:
            raise Unknown(f"Salesforce CLI failed ({type(exc).__name__})") from None
        try:
            payload = json.loads(proc.stdout)
        except (ValueError, TypeError, RecursionError):
            raise Unknown("Salesforce CLI returned unreadable JSON") from None
        if not isinstance(payload, dict):
            raise Unknown("Salesforce returned a non-object JSON envelope")
        if proc.returncode != 0 or ("status" in payload and (
                type(payload["status"]) is not int or payload["status"] != 0)):
            # CLI messages can contain query literals, whole rows or login details.
            name = payload.get("name")
            if name in ("INVALID_TYPE_FOR_OPERATION", "EXTERNAL_OBJECT_UNSUPPORTED_EXCEPTION",
                        "INSUFFICIENT_ACCESS", "INVALID_FIELD", "MALFORMED_QUERY",
                        "REQUEST_LIMIT_EXCEEDED", "INVALID_TYPE", "INVALID_SESSION_ID"):
                # A quoted query can contain the same words. Keep the object from
                # a direct answer for comparison only, never in the diagnostic.
                message = payload.get("message")
                match = None
                if name in ("INVALID_TYPE", "INVALID_TYPE_FOR_OPERATION") and isinstance(message, str):
                    match = re.match(r"entity type (['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1 does not support query\b", message)
                reason = ": does not support query" if match else ""
                error = Unknown(f"Salesforce CLI failed ({name}){reason}")
                error.code = name
                error.unsupported_object = match[2] if match else ""
                raise error
            if name == "NoOrgFound":
                raise Unknown("No authorization information found for the selected org")
            raise Unknown(f"Salesforce CLI query or describe failed (exit {proc.returncode})")
        if "result" not in payload:
            raise Unknown("Salesforce returned success without a result")
        return payload["result"]

    def query(self, target_org: str, soql: str, *, tooling: bool = False,
              timeout: int = 120) -> dict:
        args = ["data", "query", "--target-org", target_org, "--json", "--query", soql]
        if tooling:
            args.append("--use-tooling-api")
        result = self.run(args, timeout=timeout)
        if not isinstance(result, dict):
            raise Unknown("Salesforce query result was not an object")
        return result

    def describe(self, target_org: str, sobject: str, *, timeout: int = 120) -> dict:
        require_api_name(sobject, "sObject API name")
        result = self.run(
            ["sobject", "describe", "--target-org", target_org,
             "--sobject", sobject, "--json"],
            timeout=timeout,
        )
        if not isinstance(result, dict):
            raise Unknown("Salesforce describe result was not an object")
        name = result.get("name", sobject)
        if not isinstance(name, str) or name.casefold() != sobject.casefold():
            raise Unknown("Salesforce describe result did not match the requested object")
        return result


def _check_page(result: dict) -> None:
    if not isinstance(result, dict):
        raise Unknown("Salesforce query result was not an object")
    if result.get("done", True) is not True or result.get("nextRecordsUrl"):
        raise Unknown("Salesforce query returned only part of the result")


def records(result: dict) -> list[dict]:
    _check_page(result)
    rows = result.get("records")
    if not isinstance(rows, list):
        raise Unknown("Salesforce query result omitted its records list")
    if "totalSize" in result and total_size(result) != len(rows):
        raise Unknown("Salesforce query count differs from the records returned")
    if rows and not any(isinstance(row, dict) for row in rows):
        raise Unknown("Salesforce query returned an unreadable record")
    # Keep the positions of bad rows so each caller can name the missing evidence.
    return [row if isinstance(row, dict) else {} for row in rows]


def total_size(result: dict) -> int:
    _check_page(result)
    value = result.get("totalSize")
    if type(value) is not int or value < 0:
        raise Unknown("Salesforce query result omitted a nonnegative integer totalSize")
    return value
