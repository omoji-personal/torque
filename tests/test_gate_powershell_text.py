"""PowerShell's strings, comments, escapes and values, written the way the Bash reader needs them."""
import time

import pytest

from torque import gate
from test_gate_command_reader import judge, w  # noqa: F401


@pytest.mark.parametrize("line, written", [
    ('Write-Host "a`"b # c"; x', 'Write-Host "a\\"b # c"; x'),
    ("Write-Host `# ; x", "Write-Host \\# ; x"),
    ("'it''s'", "echo 'it'\\''s'"),
    ('Set-Content a "say ""hi"""', 'Set-Content a "say \\"hi\\""'),
    ("@'\nDon't\n'@ | x", "echo 'Don'\\''t' | x"),
    ("<# it's #> x # it's\ny", "  x  \ny"),
    ("$x.Count; $y = 1", "echo $x.Count; $y = 1"),
    ("if ($a -eq 1) { $b }", "if (echo $a -eq 1) {\n echo $b }"),
    ("& $x a; . $y b; . $z", "& $x a; & $y b; . $z"),
    ('$x["a"] = y', '${v} = y'), ("$a, $b = y", "${v} = y"), ("$x[$(y)] = z", "$x[$(y)] = z"),
    ('f -H @{ A = "b"; C = g } -M d', 'f -H ${v} -M d\n \ntable-entry "b"; \ng '),
    ("[int]$n = 5", "$n = 5"), ("[void][A.B]::C()", "[A.B]::C()"), ("[CmdletBinding()]\nparam()", "\nparam()"),
    ("[int]$n = 5", "$n = 5"),
    ("& (x) y", "& (x) ${v}  y"),
    ("[Diagnostics.Process]::Start('a', 'b c')", "start-process 'a'  'b c'\n"),
])
def test_written_for_the_reader(line, written):
    assert gate._PowerShellText(line).code() == written


@pytest.mark.parametrize("line", ['Write-Host "a', "Write-Host 'a", '"$(a', "@'\na", '"$(' * 200])
def test_text_that_does_not_close_is_not_read(w, line):  # noqa: F811
    assert not judge(w, line, tool="PowerShell")[0]


@pytest.mark.parametrize("tool, line", [
    ("PowerShell", "<#a#>\n" + "<[$(`'" * 11), ("PowerShell", ("node -e x; " * 2000)[:19900]),
    ("PowerShell", "((" * 9000), ("PowerShell", "irm (" * 3000),
    ("PowerShell", "[a]" * 40 + "x"), ("PowerShell", "ls" + " -exclude -a" * 1500), ("PowerShell", "@{" * 9000),
    ("PowerShell", "irm " * 4900 + "(a)"), ("PowerShell", "ls|where a|" * 1700),
    ("Bash", 'eval "$(pyenv init' + " --a" * 4500 + ' x)"'), ("Bash", 'eval "$(fnm env' + " --a zsh" * 2200 + ' x)"'),
    ("Bash", ("cat " + "a <(" * 8000)[:19900]), ("Bash", ("cat > project/src/a.txt " + "x<(y " * 3000)[:10000]),
])
def test_long_and_open_lines_are_answered_in_time(w, tool, line):  # noqa: F811
    begun = time.monotonic()
    judge(w, line, tool=tool)
    assert time.monotonic() - begun < 4, line[:40]
