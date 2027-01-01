"""The two local models: which files, from where, and how each one is asked.

Both are fixed by version and by the fingerprint of every file, hold plain weights (no file
that runs code when it is opened) and work without a connection once they are here."""
from __future__ import annotations

from collections.abc import Callable, Iterator
import contextlib
from dataclasses import dataclass
import hashlib
from importlib import metadata
import io
import logging
import os
from pathlib import Path
import re
import shutil
from urllib.request import urlopen
import warnings

from ..workspace import exclusive_temporary, replace_file
from .finder import Detector, FinderProblem
from .spans import Span, merge_spans

SITE = "https://huggingface.co"
# The versions that work together; the extra "mask" in pyproject.toml installs the same.
PACKAGES = {"gliner": ">=0.2.30,<0.2.31", "gliner2": ">=2.2,<2.3", "onnxruntime": ">=1.20,<2",
            "torch": ">=2.6,<2.16", "transformers": ">=5.0,<5.23"}
# The models read about 1,000 characters at a time. The overlap keeps a value whole that
# would otherwise be cut at the edge of a window.
WINDOW, OVERLAP = 720, 144

Predict = Callable[[str], list[Span]]


@dataclass(frozen=True)
class Model:
    name: str
    repo: str
    revision: str
    licence: str
    threshold: float
    load: Callable[[Path], Predict]
    files: dict  # name: (size, sha256)

    @property
    def size(self) -> int:
        return sum(size for size, _ in self.files.values())


# ---------------------------------------------------------------- GLiNER2

_GLINER2 = {
    "PERSON": "person full_name first_name middle_name last_name",
    "DOB": "date_of_birth", "EMAIL": "email", "PHONE": "phone_number",
    "ADDRESS": "address street_address postal_code", "LOCATION": "city state_or_region country",
    "ID_NUMBER": ("government_id national_id_number passport_number drivers_license_number license_number tax_id "
                  "tax_number bank_account account_number iban account_id sensitive_account_id"),
    "CREDIT_CARD": "payment_card card_number",
    "DATE": "sensitive_date document_date expiration_date transaction_date",
    "ROUTING_NUMBER": "routing_number", "CARD_EXPIRY": "card_expiry", "CARD_CVV": "card_cvv",
    "USERNAME": "username", "IP_ADDRESS": "ip_address", "PASSWORD": "password", "SECRET": "secret",
    "API_KEY": "api_key", "ACCESS_TOKEN": "access_token", "RECOVERY_CODE": "recovery_code",
}


def _device() -> str:
    import torch
    return "mps" if torch.backends.mps.is_available() else "cpu"


def _load_gliner2(folder: Path) -> Predict:
    from gliner2 import GLiNER2
    from transformers import DebertaV2Model
    kinds = {label: kind for kind, labels in _GLINER2.items() for label in labels.split()}

    class Local(GLiNER2):
        # The package's own helper allows code from the download site; this model needs none.
        @staticmethod
        def _load_encoder(model_name, encoder_config, *args, **kwargs):
            return DebertaV2Model(encoder_config).float()

    model = Local.from_pretrained(str(folder), local_files_only=True, map_location=_device()).eval()

    def predict(text: str) -> list[Span]:
        found = model.extract_entities(text, list(kinds), threshold=GLINER2.threshold,
                                       include_confidence=True, include_spans=True)["entities"]
        return [Span(e["start"], e["end"], kinds[label], float(e["confidence"]), "gliner2")
                for label, entities in found.items() for e in entities]
    return predict


# ---------------------------------------------------------------- GLiNER

_GLINER = {
    "name": "PERSON", "first name": "PERSON", "last name": "PERSON", "organization": "ORG",
    "email address": "EMAIL", "phone number": "PHONE", "location address": "ADDRESS",
    "location city": "LOCATION", "location state": "LOCATION", "location country": "LOCATION",
    "location zip": "ADDRESS", "date": "DATE", "dob": "DOB", "ssn": "SSN", "case number": "CASE_NUMBER",
    "id number": "ID_NUMBER", "account number": "ID_NUMBER", "username": "USERNAME",
    "ip address": "IP_ADDRESS", "credit card": "CREDIT_CARD", "url": "URL", "password": "PASSWORD",
}


def _load_gliner(folder: Path) -> Predict:
    from gliner import GLiNER as Package
    model = Package.from_pretrained(str(folder), load_onnx_model=True, onnx_model_file="onnx/model.onnx",
                                    local_files_only=True)

    def predict(text: str) -> list[Span]:
        return [Span(e["start"], e["end"], _GLINER[e["label"]], float(e["score"]), "gliner")
                for e in model.predict_entities(text, list(_GLINER), threshold=GLINER.threshold)]
    return predict


# The low thresholds are deliberate: hiding a word too many costs less than showing a name.
GLINER2 = Model(
    "GLiNER2", "fastino/gliner2-privacy-filter-PII-multi", "bb79244e189b0b5ae62b0abe00922b5931800864",
    "Apache-2.0", 0.025, _load_gliner2, {
        "config.json": (252, "164f17362bcf9d114067d3465e7374bfdd79ce6b605acb745de5a49dabb9595c"),
        "encoder_config/config.json": (895, "f27dd63cc43a248d2566f0b6ad7a115db353676ce0561dcbca45bac766464c1a"),
        "model.safetensors": (1228421964, "0280f6f39f6012da50b6640bad438d9b7e763a1b0102094115d1b710c4dd79b6"),
        "tokenizer.json": (16020604, "f6df10ec83bea993035b2dd7c39345a3d4fcf23421c2adb6cb4ffc1e6d1bc4b5"),
        "tokenizer_config.json": (711, "233beed1f1095cccfc7907cde31a8d90a0c6aa4fdfaf6493f8e55fd162e81ae6"),
    })
GLINER = Model(
    "GLiNER", "knowledgator/gliner-pii-large-v1.0", "f847f54fbc97ad6e78bfa20ed9c5e5d5c43327b9",
    "Apache-2.0", 0.007, _load_gliner, {
        "gliner_config.json": (3870, "0f85c68effd06bad4c3bd532d2094c1b83d3a765bfbaf1e702d8ee6c44083a97"),
        "onnx/model.onnx": (1763443637, "308d687c1bf41676a59edee57957a9a67e400c2ef453957733ff42d1ba48c281"),
        "special_tokens_map.json": (970, "b2f1b2f15f29a6b6d9d6ea4eca1675d2c231a71477f151d48f79cc83a625ba21"),
        "tokenizer.json": (8649416, "8ab96e6f4643bf269d56818f7f507c8ac1173adb28402704dfe7b7c1e6124ccf"),
        "tokenizer_config.json": (1837, "884542579ae0063aaf25a0a19f66838428f3070b1740dc30c8dea20d79b51365"),
    })
MODELS: tuple[Model, ...] = (GLINER2, GLINER)


# ---------------------------------------------------------------- where they are

def folder() -> Path:
    if named := os.environ.get("TORQUE_MASK_MODELS"):
        return Path(named).expanduser()
    if os.name == "nt":
        cache = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    else:
        cache = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(cache) / "torque" / "mask-models"


def _place(model: Model) -> Path:
    return folder() / model.repo.split("/")[1]


def _version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.match(r"\d+(?:\.\d+)*", version)[0].split("."))


def missing_packages() -> list[str]:
    """Packages that are absent, or here in a version that does not fit."""
    absent = []
    for name, needs in PACKAGES.items():
        least, below = (_numbers(limit.lstrip("<>=")) for limit in needs.split(","))
        version = _version(name)
        if version is None:
            absent.append(name)
        elif not least <= _numbers(version) < below:
            absent.append(f"{name} {version}, needs {needs}")
    return absent


def installed_packages() -> dict[str, str]:
    return {name: version for name in PACKAGES if (version := _version(name))}


def missing_files(model: Model) -> list[str]:
    """Files that are absent, unreadable or different from the expected model."""
    place = _place(model)
    missing = []
    for name, (size, digest) in model.files.items():
        path = place / name
        try:
            if path.is_file() and path.stat().st_size == size and _fingerprint(path) == digest:
                continue
        except OSError:
            pass
        missing.append(name)
    return missing


# ---------------------------------------------------------------- asking them

def in_windows(predict: Predict, text: str) -> list[Span]:
    found, start = [], 0
    while start < len(text):
        part = text[start:start + WINDOW]
        if part.strip():
            for span in predict(part):
                if not 0 <= span.start < span.end <= len(part):
                    raise ValueError("a place outside the text")
                found.append(Span(start + span.start, start + span.end, span.type, span.score, span.source))
        if start + WINDOW >= len(text):
            break
        start += WINDOW - OVERLAP
    return merge_spans(found)


@contextlib.contextmanager
def _quiet() -> Iterator[None]:
    """The packages write to the screen; a line of theirs could hold text from a document."""
    level = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        with warnings.catch_warnings(), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            warnings.simplefilter("ignore")
            yield
    finally:
        logging.disable(level)


def detectors() -> list[Detector]:
    """Both models, loaded and ready, or a FinderProblem that names what is missing."""
    if absent := missing_packages():
        raise FinderProblem(f"the masking part is not installed (missing: {'; '.join(absent)})")
    if any(missing_files(model) for model in MODELS):
        raise FinderProblem("the language models are not on this computer")
    # No connection from here on, and no usage reports.
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
                      ORT_DISABLE_TELEMETRY="1", TOKENIZERS_PARALLELISM="false")
    ready = []
    for model in MODELS:
        try:
            with _quiet():
                predict = model.load(_place(model))
        except Exception as exc:
            raise FinderProblem(f"the model {model.name} could not be loaded ({type(exc).__name__})") from None

        def detect(text: str, predict: Predict = predict) -> list[Span]:
            with _quiet():
                return in_windows(predict, text)
        ready.append((model.name, detect))
    return ready


# ---------------------------------------------------------------- loading them once

def _open(url: str, timeout: int):
    return urlopen(url, timeout=timeout)  # fixed https address; nothing about the user is sent


def _fingerprint(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while block := stream.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def download(say: Callable[[str], None]) -> None:
    """Fetch what is missing, compare every file with its fingerprint, keep only a match."""
    wanted = []
    for model in MODELS:
        for name, (size, digest) in model.files.items():
            path = _place(model) / name
            if not (path.is_file() and path.stat().st_size == size and _fingerprint(path) == digest):
                wanted.append((model, name, path, size, digest))
    if not wanted:
        say("Both models are here and unchanged.")
        return
    base = folder()
    base.mkdir(parents=True, exist_ok=True)
    needed = sum(size for *_, size, _ in wanted)
    if shutil.disk_usage(base).free < needed + (1 << 30):
        raise FinderProblem(f"not enough free space in {base}: {needed / 1e9:.1f} GB plus 1 GB are needed")
    for model, name, path, size, digest in wanted:
        say(f"Loading {model.name}: {name} ({size / 1e6:,.1f} MB)")
        path.parent.mkdir(parents=True, exist_ok=True)
        part = None
        try:
            found = hashlib.sha256()
            fd, part = exclusive_temporary(path.parent, ".torque-", ".part", short=True)
            with os.fdopen(fd, "wb") as target, \
                    _open(f"{SITE}/{model.repo}/resolve/{model.revision}/{name}", timeout=60) as source:
                while block := source.read(1 << 20):
                    found.update(block)
                    target.write(block)
            if found.hexdigest() != digest:
                raise FinderProblem(f"{name} of {model.name} is not the file Torque was tested with; "
                                    "it was thrown away")
            replace_file(part, path)
        except OSError as exc:
            raise FinderProblem(f"{name} of {model.name} could not be loaded ({type(exc).__name__}); "
                                "run the command again to go on") from None
        finally:
            if part is not None:
                Path(part).unlink(missing_ok=True)
