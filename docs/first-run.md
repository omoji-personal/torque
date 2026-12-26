# Your first Salesforce review with Torque

A service desk needs to edit **Callback Window** without losing access to
**Preferred Contact Method**. In Salesforce, a permission set gives people
access to things like records and fields. This exercise calls each access
entry a **grant**. Can you spot which grant the first draft drops?

Find the missing permission, check a revised file, then leave a handoff another
person or assistant can pick up. Use the fictional files only. You can finish
this exercise without Git, Salesforce, a browser extension or an AI account.

[Get Torque](#get-torque) · [Review the change](#review-the-change) ·
[Try an assistant](#try-an-assistant) · [Troubleshooting](#troubleshooting)

## Get Torque

You paste a few lines into a window, one box at a time. Go on when you see what is written under the box.
Plan about ten minutes for the whole exercise. Everything goes into your own user folder.
At work, ask your IT team first if you may not install programs.

**1. Open the window.** Mac: press Command and Space, type `Terminal`, press Return.
Windows: open the Start menu, type `PowerShell`, press Enter. Linux: open your terminal program.

**2. Get uv.** This free program installs Torque and brings the Python it needs. It does not matter which
Python your computer has, or if it has one. Mac or Linux:

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Windows:

```powershell
winget install --id=astral-sh.uv -e
```

It worked if you see no error. The Mac line ends with `everything's installed!` and a few hints you can skip.
On Windows, winget may ask you to accept its terms the first time.
**Close the window and open a new one**, so that it finds the new program. The line downloads a script from
uv's makers and runs it; [their page](https://docs.astral.sh/uv/getting-started/installation/) shows other ways.

**3. Install Torque.** This is the last release:

```sh
uv tool install https://github.com/omoji-personal/torque/releases/download/v2.0.0a28/torque_salesforce-2.0.0a28-py3-none-any.whl
```

It worked if you see `Installed 10 executables`. You only need the last one, `torque`.

**Only on Windows**, run one more line, so that PowerShell finds `torque`. It also answers uv's warning
that a folder is not on your PATH:

```powershell
uv tool update-shell
```

Then **close the window and open a new one**. On a Mac and on Linux, step 2 has done this already.

**4. Make the practice folder and go into it.**

```sh
torque demo torque-demo
```

You should see **Synthetic demo ready** and where the folder is. Then:

```sh
cd torque-demo
```

It prints nothing. Now go to [Review the change](#review-the-change)
and keep this window open. In a new window, type `cd torque-demo` first.

**Already using [pipx](https://pipx.pypa.io/stable/installation/)?** Then this line replaces steps 2 and 3:

```sh
pipx install https://github.com/omoji-personal/torque/releases/download/v2.0.0a28/torque_salesforce-2.0.0a28-py3-none-any.whl
```

If the window does not find `torque`, run `uv tool update-shell` or `pipx ensurepath`, open a new window
and repeat only the line that failed.

## From the ZIP, without uv

Use this way if you may not install uv, or want to read the source first. If Torque is installed already,
skip to [Review the change](#review-the-change).

### Get the files

1. [Download the main branch ZIP](https://github.com/omoji-personal/torque/archive/refs/heads/main.zip)
   or choose **Code > Download ZIP** on [GitHub](https://github.com/omoji-personal/torque).
   The training files this guide uses are on `main` and in release `v2.0.0a28`.
2. Extract the ZIP, for example in Downloads (on Windows a folder with a short path).
   Open the extracted `torque-main` folder containing `pyproject.toml`, `README.md` and `src`. Torque will make a second folder next to it, `torque-demo`.
3. Use [Python 3.10 or newer](https://www.python.org/downloads/). Python 3.12 is
   a good starting point. Installation needs internet access for Python packages.
   The demo runs locally after installation. If your company checks programs first,
   send your IT team the link to the source.

Run the boxes for your computer, one at a time. Stop at the first error. These steps
install the downloaded source into a folder of its own named `.venv` (hidden in Finder).
They tell only this window, and programs started from it, where to find Torque.

### Mac

In Finder, select the extracted folder and choose **Services > New Terminal at
Folder** if available. Or type `cd` and a space in Terminal, drag the folder into the
window and press Return. On Linux, open a terminal in that folder; the lines are the same.

```sh
python3 --version
```

**Stop if it says 3.9 or lower**, as the Python that comes with a Mac does. Install Python from
[python.org](https://www.python.org/downloads/), open a new window in this folder and check again.
With 3.10 or higher, go on:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
```

The first line prints nothing. The second worked if you see `Successfully installed` with
`torque-salesforce`. A notice about a new version of pip is optional.

```sh
export PATH="$PWD/.venv/bin:$PATH"
torque --version
torque demo ../torque-demo
cd ../torque-demo
```

### Windows

Extract all files first. Open the folder containing `pyproject.toml` in File
Explorer. Type `powershell` into its address bar and press Enter. Use PowerShell,
not Command Prompt.

```powershell
py -3 --version
```

With 3.10 or higher, go on. If `py` is not found or shows a lower number, try `python --version`.
If that shows 3.10 or higher, type `python` instead of `py -3` below. If neither does, install Python
from [python.org](https://www.python.org/downloads/), open PowerShell in this folder again and check once more.

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
```

It worked if you see `Successfully installed` with `torque-salesforce`.

```powershell
$env:Path = "$PWD\.venv\Scripts;$env:Path"
python -m torque --version
python -m torque demo ..\torque-demo
Set-Location ..\torque-demo
```

You do not need to change PowerShell's execution policy. **Type `python -m torque` wherever this
page says `torque`.** Windows can block `torque.exe` because it is not signed; this form does not use it.

## Review the change

Your window is now in `torque-demo`. Run all commands below there; they are the same on Mac and Windows.
(Only from the ZIP on Windows, each line starts with `python -m torque` instead of `torque`, for example
`python -m torque check metadata training/proposed --baseline training/before --analyzer off`.)
The folder holds the same exercise in `START-HERE.md`. Follow this page or that file, not both.

### 1. Find the missing grant

```sh
torque check metadata training/proposed --baseline training/before --analyzer off
```

Near the end, **Look at this first** names the finding. Scroll up to it and find the field that would
lose its access. Nothing was deployed: the check only reads files. Then check the revised file:

```sh
torque check metadata training/revised --baseline training/before --analyzer off
```

`--analyzer off` skips Salesforce Code Analyzer, an extra tool this exercise does not need.

| Look at | What you should find |
| --- | --- |
| Original | The permission set grants object access and access to Preferred Contact Method. |
| Proposed | `access.permission-set-removes-grants` names `Preferred_Contact_Method__c`. The new field grant replaced the old one. |
| Revised | `No findings in scope.` near the end. Both field grants are present, along with object access. |

The check also brings up earlier lessons. The first one,
[deploying a permission set](../lessons/permission-set-deploy-replaces.md), says why the grant would be
lost: the deploy replaces the whole set. Both reports repeat the lessons and name follow-up commands for
real work. There is nothing to retrieve, rate or edit here.

A warning does not count as an error for the computer, so read the report even when the command
succeeds. In an automated script, add `--fail-on warning` to
make it stop on a warning. The training files are independent comparison samples. They are not a
deployable project.

### 2. Keep the decision and the open test

After confirming both results, run this once. If you already completed this
step in `START-HERE.md`, skip to step 3.

```sh
torque session add --workspace . --client synthetic-community-center --status incomplete --check scripted --summary "Offline review: the draft would drop Preferred Contact Method. The revised file clears the warning." --not-covered "No deployment. Test that an editor can save and a read-only user cannot edit."
```

`Recorded` and a long number mean it is saved. You do not need the number. The status is `incomplete`
because nobody has tested as a user yet.

### 3. Pick up the ticket again

```sh
torque context --workspace . --client synthetic-community-center
torque handoff --workspace . --client synthetic-community-center
```

Both outputs are long. Look for **Where things stand** (on a Mac, press Command-F): it shows your new note and the words
**No deployment**. The handoff repeats the note in its history; it is saved once. `Evidence reference: none supplied` is right:
the note is your own report. The original service request, a separate job for the same client, still has three unrun acceptance tests. The local
comparison cannot establish who can edit a field or whether a saved value
survives reopening a record. The journal records what you reported.

**That is the whole first exercise.** Everything below is optional.

## Try an assistant

This step is optional. AI services can send files to a provider and may
require an account or paid plan. Use only the fictional demo. It has no org
configured and no Torque enforcement hooks. Your terminal may still have
other permissions. Decline requests to sign in to Salesforce or deploy.

Start **one** installed assistant from the same terminal, inside `torque-demo`.
For a desktop tool, open that folder as the project. Check `torque --version`
in its own terminal first. If it fails, see [troubleshooting](#troubleshooting).

| Assistant | How to start | What to check |
| --- | --- | --- |
| [OpenAI Codex](https://learn.chatgpt.com/docs/codex/cli) | Run `codex`. Sign in with ChatGPT if offered. | Read `AGENTS.md` and `.agents/skills/`. Start Codex directly. Torque has no Codex gate or launch option. |
| [Claude Code](https://code.claude.com/docs/en/quickstart) | Run `claude`. | `CLAUDE.md` imports `AGENTS.md`. Try the `qa` recipe in `.claude/commands/qa.md`. |
| [Google Antigravity CLI](https://antigravity.google/docs/getting-started/?tab=cli) | Run `agy`. | Look for `AGENTS.md` and `.agents/skills/qa/SKILL.md`. Torque's connected mode on this host has offline coverage only. |

Give the assistant this prompt. Start a new session if you want to check how
much of the ticket survives without the original chat.

> Work only in this synthetic demo. Read START-HERE.md. Run
> `torque context --workspace . --client synthetic-community-center`
> and `torque handoff --workspace . --client synthetic-community-center`.
> Which permission was at risk? What did the reviewer check locally? What
> must an editor and a read-only user still try? Quote the note that supports
> your answer. Do not edit files, open a browser or contact Salesforce.
> If a command fails, stop and report the error.

**Check the answer.** The draft would drop Preferred Contact Method. The revised
file clears the warning. An editor still needs to save a value and reopen the record.
A read-only user should be unable to change it. A successful deployment,
assigned permission or successful user test would be an unsupported claim.

### Using ChatGPT or Claude without local tools

For a chat without folder access, paste only this invented example. The chat
can review the reasoning. Run Torque yourself to check the files.

> The service desk should gain Callback Window and keep existing access.
> The original set grants Service Request and Preferred Contact Method.
> The draft grants Service Request and Callback Window. The revised set
> contains all three. Nothing was deployed. Name the regression in the draft
> and write two user tests for the revision. Do not claim you ran them.

## Troubleshooting

| Symptom | Next step |
| --- | --- |
| `uv: command not found` | Close the window and open a new one. Still not found: run step 2 again and read its last lines, or use [the ZIP](#get-the-files). |
| `torque: command not found`, on Windows `torque` is not recognized | Close the window and open a new one. Still not found: run `uv tool update-shell` (with pipx: `pipx ensurepath`) and open another. From the ZIP, only the window you installed in knows `torque`: open a terminal in the extracted folder, repeat the line from the Mac steps that starts with `export PATH`, then type `cd ../torque-demo`. |
| `no such file or folder: training/proposed` | The window is not in the practice folder. Type `cd torque-demo` and repeat the line. From the ZIP, that folder is next to the extracted one: `cd ../torque-demo`, on Windows `cd ..\torque-demo`. |
| ZIP: Python is missing or older than 3.10 | Install a supported Python, reopen the terminal in the source folder and check the version again. Or use uv, which brings its own. |
| ZIP: pip cannot find a project | Check that `pyproject.toml` is in this folder. Extract the ZIP first. Include the final dot in `pip install .`. |
| Package download failed | Check internet access and the allowed Python package index. Retry the install step after fixing the error. |
| `torque-demo` already exists | Keep the existing folder. Resume there or choose a fresh sibling name in both commands. The demo refuses to overwrite files. |
| ZIP: no module named torque, or a different version appears | Reopen the source folder in a terminal. Repeat only the PATH line for your OS, check `python -m torque --version`, then return to the demo folder. An app already running may have a different PATH. |
| `torque.exe` is blocked on Windows | [Get the ZIP](#get-the-files), install from it and use `python -m torque` in place of `torque` throughout. Do not disable Smart App Control. |
| ZIP: missing `training` directory | Check that you installed the current source ZIP and opened the new demo, not the source folder or an older demo. |
| The assistant can't run commands | Run the two read-only commands yourself. Use the chat exercise above or start the terminal client in the demo folder. |
| `doctor` mentions missing hooks, browser tools or Salesforce CLI | These are optional for the offline exercise. Do not enable org access to fix the tutorial. |

## Next lesson

In `clients/synthetic-community-center/examples` choose an alert, a payment,
a grant or a requirements exercise. Read `input.md`, write your own test plan,
then compare it with `walkthrough.md`. For the fictional service desk, use
`torque workflows show qa` to inspect the QA recipe.

Before any real Salesforce work, read the [host limits](hosts.md),
[data boundaries](../SECURITY.md) and [setup guide](getting-started.md).
Use a separate private workspace with an explicitly selected, authorized
org. Never put real records, customer notes or credentials in this demo.
