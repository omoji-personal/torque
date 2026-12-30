"""Keep human-readable reports printable on redirected, legacy code pages."""
import sys

_PLAIN = str.maketrans({
    "✓": "[+]", "✗": "[-]", "→": "->", "⚠": "!", "\ufe0f": "",
    "⏳": "...", "⊘": "-", "‼": "!!", "—": "-",
})


def print_text(text: str) -> None:
    try:
        print(text)
    except UnicodeEncodeError as exc:
        # Preserve the stream's encoding. Keep status symbols readable and
        # escape any other unrepresentable characters in names or paths.
        encoding = getattr(sys.stdout, "encoding", None) or exc.encoding
        plain = text.translate(_PLAIN)
        print(plain.encode(encoding, errors="backslashreplace").decode(encoding))
