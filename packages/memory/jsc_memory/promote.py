"""Promote a lesson to a stronger or wider form, through a proposal a person reads.

`propose` writes a proposal file: the exact text, the destination, what the scrub
replaced, and what a person must confirm. It applies nothing. `apply` performs the one
promotion that stays inside the workspace: a client's or an initiative's lesson to a
firm lesson (a copy without client words; the source is marked `promoted_to`). For a
rule, a skill, a recipe, a check or a platform lesson the proposal is the deliverable:
shared and shipped guidance is changed by a person, or by a pull request.
"""
from __future__ import annotations

from dataclasses import replace
import hashlib
from pathlib import Path
import re

from . import lesson as record
from . import feedback, recall, review, scrubber, storage
from .intake import Refused, shipped_ids
from .lesson import Lesson, LessonError
from .storage import Scopes

TARGETS = ("firm", "platform", "rule", "skill", "recipe", "check")
_FENCE = "~~~~"
_BLOCK = re.compile(r"^~~~~lesson[ \t]*\n(.*?)\n~~~~[ \t]*$", re.S | re.M)
_LONG_BLOCK = re.compile(r"^(~{5,})lesson[ \t]*\n(.*?)\n\1[ \t]*$", re.S | re.M)
_DESTINATION = {
    "firm": "this workspace's firm lessons (`lessons/`), shown for every client and initiative",
    "platform": "the `lessons/` folder of the Torque repository, through a pull request (it then ships to everyone)",
    "rule": "a standing rule file{name}: one line that loads on every turn, so add it only with an equal removal "
            "or spare budget",
    "skill": "the gotchas of the skill{name}, loaded when that skill is used",
    "recipe": "a step of the recipe{name}, read when that recipe runs",
    "check": "a deterministic check{name} (a lint, a pre-deploy check or a test) that catches this without "
             "anyone remembering it",
}
_CONFIRM = {
    "firm": ["The text names no client, person, org or client-specific field.",
             "It holds outside the client it came from (a second case, or a reason to expect it everywhere).",
             "No firm lesson already says this (`torque lesson search WORDS`)."],
    "platform": ["The text names no client, person, org or firm practice.",
                 "It was shown outside any client org: an official document, or a reproduction in a scratch or "
                 "developer org. State that evidence honestly in the file.",
                 "A maintainer reviews the pull request; adding the file is not publishing it."],
    "rule": ["It is a default that applies to almost every task; otherwise prefer a recipe step or a check.",
             "The always-loaded text stays within its budget (remove a line for each line added)."],
    "skill": ["The skill is the one an agent loads for this kind of work.", "The entry carries its check."],
    "recipe": ["The step sits where the work happens, before the action it guards."],
    "check": ["A program can decide it from files or command output; write the test first from the original case."],
}


def _sentence(text: str) -> str:
    text = record.one_line(text)
    return text if not text or text.endswith((".", "!", "?")) else text + "."


def _text_for(item: Lesson, target: str) -> str:
    """The exact text proposed for a destination other than a lesson file."""
    when, do, why = item.when or item.title, item.do, item.because
    if target == "rule":
        return _sentence(f"- When {when}: {do or item.title}") + (f" ({_sentence(why)[:-1]}.)" if why else "")
    if target == "skill":
        return (f"- **{_sentence(item.title)}** When {_sentence(f'{when}: {do}' if do else when)}"
                + (f" Why: {_sentence(why)}" if why else "") + " Check: <how to see it holds>.")
    if target == "recipe":
        return _sentence(f"- When {when}: {do or item.title}") + (f" Reason: {_sentence(why)}" if why else "")
    types = ", ".join(item.applies.get("types", [])) or "any"
    commands = ", ".join(item.applies.get("commands", [])) or "none named"
    return "\n".join([f"Detect: {_sentence(when)}", f"Expect: {_sentence(do or item.title)}",
                      f"Reason: {_sentence(why) if why else 'not recorded.'}",
                      f"Metadata types: {types}. Commands: {commands}.",
                      "Report the finding with the fix; do not block unless the consultant asks for a gate."])


def propose(scopes: Scopes, wanted: str, target: str, name: str = "") -> dict:
    """Write the proposal for promoting a lesson. Returns what was written; changes no lesson."""
    if target not in TARGETS:
        raise LessonError(f"unknown destination `{target}`: use one of {', '.join(TARGETS)}.")
    item = storage.resolve(recall.everything(scopes), wanted)
    if item.state != "active" or record.unbacked_active(item):
        state = "marked active without a basis" if item.state == "active" else item.state
        raise LessonError(f"{item.id} is {state}; promote an active lesson (review it first: torque lesson "
                          f"verify {item.id} --evidence ...).")
    if target in ("firm", "platform") and item.scope in (target, "platform"):
        raise LessonError(f"{item.id} is already a {item.scope} lesson.")
    folder = review.proposals_dir(scopes)
    if folder is None:
        raise LessonError("a proposal is written in a workspace: add --workspace PATH.")
    day = record.today()
    # A wider-scope copy carries only the keys Torque knows: a key a person added to the
    # file is theirs to judge, so it is named in the proposal and left out of the text.
    copy = replace(item, applies={key: list(values) for key, values in item.applies.items()},
                   evidence=[{k: v for k, v in entry.items() if k in ("type", "ref", "date")}
                             for entry in item.evidence], supersedes=[], promoted_to=[],
                   extra={}, applies_extra={}, path=None)
    terms = scrubber.workspace_terms(scopes.workspace)
    found = scrubber.scrub_lesson(copy, firm_terms=terms, generalize=True)
    if found.refused:
        raise Refused(found.refusal(target).replace("Not saved", "No proposal written"), found)
    left_out = [_key_name(key, terms) for key in item.extra]
    left_out.extend("applies." + _key_name(key, terms) for key in item.applies_extra)
    left_out.extend("evidence." + _key_name(k, terms) for entry in item.evidence for k in entry
                    if k not in ("type", "ref", "date"))
    if target in ("firm", "platform"):
        taken = storage.readable_ids(scopes) | shipped_ids() | {item.id}
        copy.id, copy.scope, copy.created, copy.review_by = record.new_id(day, taken), target, day, record.later(day)
        text = record.render(copy).rstrip("\n")
    else:
        text = _text_for(copy, target)
    custom = sorted(set(scrubber.CUSTOM_NAME.findall(text)))
    name = feedback._clean(scopes, "firm", name)
    label = f" `{name}`" if name else ""
    replaced = ", ".join(f"{kind} ({count})" for kind, count in found.masked.items()) or "nothing"
    path = storage._private_dir(folder) / f"promote-{item.id}-to-{target}.md"
    apply_line = (f"On the consultant's word: `torque lesson promote --apply {path.name}` (from this scope). It "
                  "writes the firm lesson and marks the source; nothing else changes."
                  if target == "firm" else
                  "A person applies this, in the destination above. Afterwards record it, so the lesson is no "
                  f"longer shown twice: `torque lesson edit {item.id} --set promoted_to={target}:"
                  f"{name or 'NAME'}`")
    front = {"proposal": "promote", "lesson": item.id, "from": item.scope, "to": target, "name": name,
             "created": day, "replaced": dict(found.masked), "left_out": left_out,
             "source_hash": hashlib.sha256(record.render(item).encode()).hexdigest()}
    # Choose a fence longer than any example in the lesson itself.
    fence = "~" * max(len(_FENCE), 1 + max(map(len, re.findall(r"^~+", text, re.M)), default=0))
    body = "\n".join([
        "---", *(f"{key}: {record._yaml(value)}" for key, value in front.items()), "---",
        f"# Proposal: promote {item.id} to {target}{label}", "",
        f"Source: {item.id} ({item.scope}): {copy.title}",
        f"Destination: {_DESTINATION[target].format(name=label)}.",
        f"The scrub replaced: {replaced}. It is a heuristic that knows the shapes of secrets and Ids and this "
        "workspace's client list, not every name or every way to write a secret: read the text.",
        *([_left_out_line(left_out)] if left_out else []),
        *([f"Custom names in this text: {', '.join(custom)}. A firm lesson may name fields; confirm none of these "
           "identifies the client (a field only that client has)."] if custom else []), "",
        "## Text", "", "Edit it here if it needs rewording; the text between the fences is what is applied.", "",
        f"{fence}lesson", text, fence, "",
        "## To confirm", "", *(f"- [ ] {line}" for line in _CONFIRM[target]), "",
        "## Apply", "", apply_line, ""])
    path = review.write_draft(path, body)
    return {"proposal": str(path), "lesson": item.id, "from": item.scope, "to": target, "name": name,
            "replaced": dict(found.masked), "left_out": left_out, "custom_names": custom, "text": text,
            "applies_itself": target == "firm"}


def _key_name(key: object, terms: list) -> str:
    """A key Torque does not know, as a proposal may name it: generalized like the text,
    and withheld when it looks like a secret itself."""
    text, found = scrubber.scrub(str(key), firm_terms=terms, generalize=True)
    return "<a key withheld>" if found.refused else text


def _left_out_line(keys: list) -> str:
    return (f"Left out: {len(keys)} front-matter key(s) Torque does not know ({', '.join(keys)}). A wider-scope copy "
            "carries only the keys Torque knows; their values are not copied. Add one to the text below only if "
            "it names no client and holds no secret: the text between the fences is exactly what is written.")


def _read(scopes: Scopes, proposal: str) -> tuple[Path, dict, str]:
    """(path, front matter, proposed text) of a proposal file, given by path or by its
    name in the selected scope's proposals folder."""
    path = Path(proposal).expanduser()
    folder = review.proposals_dir(scopes)
    if proposal == path.name and folder is not None and (folder / path.name).is_file():
        path = storage._checked(folder / path.name)
    if scopes.foreign(path):
        raise LessonError(f"{proposal} lies in the folder of another client or initiative; select the one the "
                          "lesson comes from: --workspace PATH --client NAME.")
    try:
        front, rest = record.split_front_matter(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        raise LessonError(f"cannot read the proposal {proposal}. Write one with: torque lesson promote ID --to firm"
                          ) from None
    meta = record.load_yaml(front)
    opening = re.search(r"^(~{4,})lesson[ \t]*$", rest, re.M)
    pattern = _LONG_BLOCK if opening and opening[1] != _FENCE else _BLOCK
    block = pattern.match(rest, opening.start()) if opening else None
    if not isinstance(meta, dict) or meta.get("proposal") != "promote" or block is None:
        raise LessonError(f"{path.name} is not a promotion proposal written by `torque lesson promote`.")
    if pattern is _LONG_BLOCK:
        return path, meta, block.group(2)
    text = block.group(1)
    # Older proposals always used four tildes, even inside an example. Accept a
    # later closing fence only when the original lesson accounts for that text.
    end = re.search(r"^~~~~[ \t]*\n\s*## To confirm[ \t]*$", rest[block.end():], re.M)
    if end and scopes.engagement and meta.get("to") == "firm":
        source = storage.resolve(storage.load(scopes, only=scopes.kind), str(meta.get("lesson") or ""))
        candidate = rest[block.start(1):block.end() + end.start()].rstrip("\n")
        body, _ = scrubber.scrub(source.body, firm_terms=scrubber.workspace_terms(scopes.workspace), generalize=True)
        if record.split_front_matter(candidate)[1] == body:
            text = candidate
    return path, meta, text


def apply(scopes: Scopes, proposal: str) -> dict:
    """Apply a client-to-firm (or initiative-to-firm) proposal: write the firm lesson and
    mark the source. Any other proposal is applied by a person."""
    path, meta, text = _read(scopes, proposal)
    target, source_id = meta.get("to"), str(meta.get("lesson") or "")
    if target != "firm":
        raise LessonError(
            f"a proposal for a {target} is applied by a person, in the destination it names; Torque does not change "
            f"shared or shipped guidance. Afterwards record it: torque lesson edit {source_id} --set "
            f"promoted_to={target}:{meta.get('name') or 'NAME'}")
    if scopes.engagement is None or scopes.folder("firm") is None:
        raise LessonError("select the client or initiative the lesson comes from: --workspace PATH --client NAME.")
    copy = record.parse(text)
    if copy.scope != "firm":
        raise LessonError("the proposed text must say `scope: firm`.")
    with storage.transaction(scopes.workspace), storage.transaction(scopes.engagement):
        return _apply_locked(scopes, path, meta, source_id, copy)


def _record_promotion(scopes, source, copy):
    row = {"event": "promoted", "id": source.id, "to": f"firm:{copy.id}"}
    try:
        if any(all(event.get(k) == value for k, value in row.items())
               for event in storage.read_events(scopes.engagement)):
            return
        if storage.log(scopes.engagement, [row], must=True):
            return
    except OSError:
        pass
    raise LessonError("Both lessons saved but the promotion event is missing. Retry the same proposal.")


def _apply_locked(scopes, path, meta, source_id, copy):
    source = storage.resolve(storage.load(scopes, only=scopes.kind), source_id)
    if source.id != source_id or meta.get("from", source.scope) != source.scope:
        raise LessonError("The proposal must identify the exact source lesson and scope.")
    if copy.state != "active" or record.unbacked_active(copy) or copy.promoted_to:
        raise LessonError("The proposed firm copy must be active, backed by evidence and visible.")
    folder = scopes.folder("firm")
    existing = next((item for item in storage.read_folder(folder, "firm", scopes) if item.id == copy.id), None)
    if f"firm:{copy.id}" in source.promoted_to:
        if existing is None:
            raise LessonError("The source was marked promoted but the firm copy is missing. Check both files.")
        _record_promotion(scopes, source, copy)
        return {"firm": copy.id, "source": source.id, "status": "already applied", "path": str(existing.path)}
    if feedback.tally_of(scopes, source).stale_mark:
        raise LessonError(f"{source.id} is marked stale. Verify or restore it before promotion.")
    if source.state != "active" or record.unbacked_active(source):
        state = "marked active without a basis" if source.state == "active" else source.state
        raise LessonError(f"{source.id} is {state} now, and only an active lesson is promoted. Look at it "
                          f"first (torque lesson show {source.id}), or leave the proposal unapplied.")
    found = scrubber.scrub_lesson(copy, firm_terms=scrubber.workspace_terms(scopes.workspace))
    if found.refused:
        raise Refused(found.refusal("firm").replace("Not saved", "Not applied"), found)
    if "source_hash" in meta and meta["source_hash"] != hashlib.sha256(record.render(source).encode()).hexdigest():
        raise LessonError("The source lesson changed. Review it and write a new proposal.")
    if existing is not None:
        if record.render(existing) != record.render(copy) or feedback.tally_of(scopes, existing).stale_mark:
            raise LessonError("A different or stale firm lesson uses this ID. Write a fresh proposal.")
        firm_path = existing.path
    else:
        if copy.id in storage.readable_ids(scopes) or copy.id in shipped_ids():
            raise LessonError(f"a lesson {copy.id} already exists. Write a fresh proposal.")
        firm_path = storage.save(copy, folder)
    source.promoted_to.append(f"firm:{copy.id}")
    try:
        storage.save(source, scopes.folder(source.scope))
    except (OSError, LessonError) as exc:
        raise LessonError(f"Firm copy {copy.id} saved. Source not marked. Check both files before retrying.") from exc
    _record_promotion(scopes, source, copy)
    return {"firm": copy.id, "source": source.id, "status": "applied", "path": str(firm_path),
            "proposal": str(path), "masked": found.masked}
