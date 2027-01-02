"""Which components are the change: a deploy result, a baseline folder, a list, files, or everything."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import os

from .components import BUNDLE_TYPES, CODE_SUFFIXES, MDAPI_SUFFIXES, SOURCE_SUFFIXES, Component, read_tree, without_rules
from . import deploy_result

READ_TYPES = ({t for _, t in SOURCE_SUFFIXES} | {t for _, t in MDAPI_SUFFIXES} | {t for _, t in CODE_SUFFIXES}
              | set(BUNDLE_TYPES.values()))
GRANT_TYPES = ("PermissionSet", "Profile")
UNREADABLE = "the file could not be read"
NO_FILE = "no file under the checked folder"
STATE_STATUS = {"Created": "new", "Changed": "changed", "Unchanged": "unchanged", "Failed": "failed"}


def _without_rules(paths: list[str], before: str | None = None) -> dict:
    """The files of types with no rules here, as Scope keeps them: `Type:Name` of each, with a baseline of the new and
    changed ones; the names of those that could not be read; what only the baseline has; whether there was any."""
    names, old_names = {}, {}
    unreadable: list = []
    old = without_rules([before], READ_TYPES, old_names) if before else {}
    found = without_rules(paths, READ_TYPES, names, unreadable)
    changed = []
    for key, texts in found.items():
        # Keep the case-insensitive comparison. Match exact spellings first when
        # several copies have identical text, so we name the one that was added.
        remaining = texts - old.get(key, Counter())
        for text, name in (names[key] - old_names.get(key, Counter())).elements():
            if remaining[text]:
                changed.append(name)
                remaining[text] -= 1
    missing = []
    for key in old:
        if key not in found:
            missing.extend(dict.fromkeys(name for _, name in old_names[key]))
    return {"ruleless": changed, "unreadable": unreadable, "baseline_only": missing,
            "other_files": bool(found or unreadable)}


class ScopeError(ValueError):
    """The scope input cannot be used; the message says what to do."""


@dataclass
class Scope:
    mode: str                                   # changed-from, baseline, only, files, all
    source: str | None
    everything: list[Component]
    in_scope: list[Component]
    grant_scope: list[Component]
    baseline: list[Component] | None = None
    unchanged: int = 0
    outside: int = 0                            # read under PATH but not part of the change
    not_found: list[dict] = field(default_factory=list)
    deleted: list[dict] = field(default_factory=list)
    ruleless: list[str] = field(default_factory=list)       # `Type:Name` in the change, of a type with no rules here
    unreadable: list[str] = field(default_factory=list)     # file names, of a type that cannot be told
    baseline_only: list[str] = field(default_factory=list)  # `Type:Name` with no file under PATH; why cannot be told
    originals_unreadable: list[str] = field(default_factory=list)   # readable here, its original in the baseline is not
    other_files: bool = False                   # metadata files of types with no rules are there, changed or not
    result: deploy_result.DeployResult | None = None

    @property
    def missing(self) -> list[str]:
        """What the scope names and the folder does not have. What the deploy left unchanged is no part of the change."""
        return [f"{item['type']}:{item['name']}" for item in self.not_found if item.get("state") != "Unchanged"]

    @property
    def nothing_there(self) -> bool:
        """No metadata file at all under the paths given, so there was nothing a rule could have looked at."""
        return (self.mode in ("all", "files", "baseline") and not self.other_files
                and not (self.in_scope if self.mode == "files" else self.everything))

    @property
    def unsupported(self) -> Counter:
        """How many of each type with no rules here."""
        return Counter(name.split(":", 1)[0] for name in self.ruleless)

    def left_out(self, ignored: list[Component] = (), ruleless: str = "no rules for this type") -> list[tuple[str, str]]:
        """What belongs to the change and is not in `in_scope`, each with its reason. A component the deploy left
        unchanged is no part of the change, with or without a file here."""
        label = lambda item: f"{item['type']}:{item['name']}"
        return ([(name, UNREADABLE) for name in self.unreadable]
                + [(name, NO_FILE) for name in self.missing]
                + [(name, ruleless) for name in self.ruleless]
                + [(label(item), "deleted") for item in self.deleted]
                + [(f"{c.type}:{c.name}", "ignored by the configuration") for c in ignored])

    @property
    def noun_place(self) -> tuple[str, str]:
        """The words of the closing line: only a deploy result or a baseline shows what the change is."""
        return "component", "in this change" if self.mode in ("changed-from", "baseline") else "in scope"

    def status_counts(self) -> dict:
        return dict(Counter(c.status for c in self.in_scope))


def changed_from(paths: list[str], result_path: str) -> Scope:
    result = deploy_result.read(result_path)
    if result.assessment() == "pending":
        raise ScopeError(f"The deploy in {result_path} is not finished, so the file does not say yet what changed. Get "
                         f"the final report with `sf project deploy report --job-id {result.report_id()} --target-org "
                         "ALIAS --json`.")
    if (result.ambiguous_json or result.conflicting_components or result.totals_disagree()
            or result.assessment() == "conflicting_counts" or (result.detail and result.invalid_component_rows())):
        raise ScopeError("The file has ambiguous JSON or inconsistent counts, names or states. Give one unambiguous "
                         "deploy report, or use --only Type:Name to select the scope explicitly.")
    if not result.detail and not result.explicit_empty():
        raise ScopeError(f"{result_path} has no per-component list (only totals, or nothing), so the change cannot be "
                         "told from it and an empty scope would look like nothing to check. Save the full result "
                         f"with `sf project deploy report --job-id {result.report_id()} --target-org ALIAS --json` to "
                         "a file and give that, or use --baseline DIR or --only Type:Name.")
    everything = read_tree(paths)
    by_key: dict[tuple, list[Component]] = {}
    for c in everything:
        by_key.setdefault(c.key, []).append(c)
    scope = Scope("changed-from", result_path, everything, [], [], result=result)
    chosen: set[int] = set()
    for entry in result.components:
        if entry.state == "Deleted":
            scope.deleted.append({"type": entry.type, "name": entry.name})
            continue
        # read_tree decodes escaped file names; a result can still carry the escaped name (a Layout with a slash).
        # A path alone cannot establish identity, and a name that fits two files is not guessed.
        matches = [c for name in {entry.name.lower(), deploy_result.plain_name(entry.name)}
                   for c in by_key.get((entry.type, name), [])]
        if len(matches) > 1:
            raise ScopeError("More than one local definition for the same component. Select one source folder.")
        if not matches:
            if entry.type in READ_TYPES:
                scope.not_found.append({"type": entry.type, "name": entry.name, "state": entry.state})
            elif entry.state != "Unchanged":
                scope.ruleless.append(f"{entry.type}:{entry.name}")
            continue
        for c in matches:
            c.state = entry.state
            c.status = STATE_STATUS.get(entry.state, "unknown")
            if c.type in GRANT_TYPES:
                scope.grant_scope.append(c)
            if c.status == "unchanged":
                scope.unchanged += 1
            elif id(c) not in chosen:
                chosen.add(id(c))
                scope.in_scope.append(c)
    scope.outside = sum(1 for c in everything if not c.state)
    return scope


def with_baseline(paths: list[str], baseline_dir: str) -> Scope:
    if not os.path.isdir(baseline_dir):
        raise ScopeError(f"--baseline {baseline_dir} is not a folder; give the folder retrieved before the change")
    everything = read_tree(paths)
    base = read_tree([baseline_dir])
    index = {}
    for b in base:
        previous = index.setdefault(b.key, b)
        if previous is not b and (b.error or previous.error or previous.fingerprint() != b.fingerprint()):
            raise ScopeError(f"Conflicting baseline definitions for {b.ref}. Select one baseline folder.")
    if not base and not without_rules([baseline_dir], READ_TYPES):
        raise ScopeError(f"--baseline {baseline_dir} has no Salesforce metadata file, so there is nothing to compare "
                         "with. Give the folder retrieved before the change, or leave --baseline out when all "
                         "of it is new.")
    scope = Scope("baseline", baseline_dir, everything, [], [c for c in everything if c.type in GRANT_TYPES],
                  baseline=base, **_without_rules(paths, baseline_dir))
    here = {c.key for c in everything}
    scope.baseline_only[:0] = [f"{b.type}:{b.name}" for key, b in index.items() if key not in here]
    for c in everything:
        b = index.get(c.key)
        if b is None:
            c.status = "new"
        elif c.error or b.error:
            c.status = "unknown"
            if not c.error:
                scope.originals_unreadable.append(f"{c.type}:{c.name}")
        elif b.fingerprint() == c.fingerprint():
            c.status = "unchanged"
            scope.unchanged += 1
            continue
        else:
            c.status, c.baseline = "changed", b
        scope.in_scope.append(c)
    return scope


def only(paths: list[str], items: list[str]) -> Scope:
    wanted = []
    for item in items:
        typ, sep, name = item.partition(":")
        if not sep or not typ or not name:
            raise ScopeError(f"--only {item!r}: write Type:Name, for example CustomField:Account.Region__c or "
                             "Flow:Donation_Thank_You")
        if (typ.lower(), name.lower()) not in {(t.lower(), n.lower()) for t, n in wanted}:
            wanted.append((typ, name))
    everything = read_tree(paths)
    others = None                                            # read once, and only when a name is not found
    by_key: dict[tuple, list[Component]] = {}
    for c in everything:
        by_key.setdefault((c.type.lower(), c.name.lower()), []).append(c)
    scope = Scope("only", None, everything, [], [])
    for typ, name in wanted:
        hits = by_key.get((typ.lower(), name.lower()))
        if not hits and typ.lower() not in {t.lower() for t in READ_TYPES}:
            others = _without_rules(paths)["ruleless"] if others is None else others
            asked = f"{typ}:{name}".lower()
            there = [full for full in others if full.lower() == asked or (
                "/" in full and full.partition(":")[0].lower() == typ.lower()
                and full.rsplit("/", 1)[-1].lower() == name.lower())]
            if there:
                scope.ruleless += [full for full in there if full not in scope.ruleless]
                continue
        if not hits:
            scope.not_found.append({"type": typ, "name": name, "state": ""})
            continue
        for c in hits:
            if c not in scope.in_scope:
                scope.in_scope.append(c)
                if c.type in GRANT_TYPES:
                    scope.grant_scope.append(c)
    scope.outside = len(everything) - len(scope.in_scope)
    return scope


def files(paths: list[str], context_dirs: list[str]) -> Scope:
    picked = read_tree(paths)
    keys = {os.path.normcase(os.path.abspath(c.path)) for c in picked}
    context = [c for c in read_tree(context_dirs) if os.path.normcase(os.path.abspath(c.path)) not in keys]
    return Scope("files", None, picked + context, picked, [c for c in picked if c.type in GRANT_TYPES],
                 outside=len(context), **_without_rules(paths))


def everything_under(paths: list[str]) -> Scope:
    comps = read_tree(paths)
    return Scope("all", None, comps, list(comps), [c for c in comps if c.type in GRANT_TYPES],
                 **_without_rules(paths))
