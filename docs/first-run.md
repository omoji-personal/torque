# Your first Salesforce review with Torque

A service desk needs to edit **Callback Window** without losing access to
**Preferred Contact Method**. In Salesforce, a permission set gives people
access to things like records and fields. This exercise calls each access
entry a **grant**. Can you spot which grant the first draft drops?

Find the missing permission, check a revised file, then leave a handoff another
person or assistant can pick up. Use the fictional files only. You can finish
this exercise without Git, Salesforce, a browser extension or an AI account.

[Mac](#mac) · [Windows](#windows) · [Review the change](#review-the-change) ·
[Try an assistant](#try-an-assistant) · [Troubleshooting](#troubleshooting)

## The short way

If you have [pipx](https://pipx.pypa.io/stable/installation/) or
[uv](https://docs.astral.sh/uv/getting-started/installation/), one line installs the last release. Use one of them:

```sh
pipx install https://github.com/omoji-personal/torque/releases/download/v2.0.0a25/torque_salesforce-2.0.0a25-py3-none-any.whl
uv tool install https://github.com/omoji-personal/torque/releases/download/v2.0.0a25/torque_salesforce-2.0.0a25-py3-none-any.whl
```

Then make the practice folder and go to [Review the change](#review-the-change). Where this guide says
`python -m torque`, type `torque`:

```sh
torque demo torque-demo
cd torque-demo
```

If the terminal does not find `torque`, run `pipx ensurepath` or `uv tool update-shell` and open a new one.
Without pipx and uv, follow the steps below.

## Get the files

1. [Download the main branch ZIP](https://github.com/omoji-personal/torque/archive/refs/heads/main.zip)
   or choose **Code > Download ZIP** on [GitHub](https://github.com/omoji-personal/torque).
   The training files this guide uses are on `main` and in release `v2.0.0a25`.
2. Extract the ZIP into a new, short, writable folder. Open the extracted
   `torque-main` folder containing `pyproject.toml`, `README.md` and `src`.
   Leave room next to it for a new folder named `torque-demo`.
3. Use [Python 3.10 or newer](https://www.python.org/downloads/). Python 3.12 is
   a good starting point. Installation needs internet access for Python packages.
   The demo runs locally after installation. Review the source before installing.

Run the block for your computer. Stop at the first error. These steps install
the downloaded source into an isolated folder named `.venv`. They change the
command search path only in this terminal and programs started from it.

### Mac

In Finder, select the extracted folder and choose **Services > New Terminal at
Folder** if available. Or type `cd ` in Terminal, drag the folder into the window
and press Return.

```sh
python3 --version
python3 -m venv .venv
.venv/bin/python -m pip install .
export PATH="$PWD/.venv/bin:$PATH"
python -m torque --version
python -m torque demo ../torque-demo
cd ../torque-demo
```

### Windows

Extract all files first. Open the folder containing `pyproject.toml` in File
Explorer. Type `powershell` into its address bar and press Enter. Use PowerShell,
not Command Prompt. If `py` is unavailable but `python --version` shows Python
3.10 or newer, replace `py -3` with `python` in the first two lines.

```powershell
py -3 --version
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
$env:Path = "$PWD\.venv\Scripts;$env:Path"
python -m torque --version
python -m torque demo ..\torque-demo
Set-Location ..\torque-demo
```

You do not need to change PowerShell's execution policy. Using `python -m torque`
also avoids relying on the unsigned `torque.exe` launcher.

## Review the change

Keep this terminal open. You should see **Synthetic demo ready** and a path to
`START-HERE.md`. You are now in `torque-demo`, next to the source folder. Open
`START-HERE.md` with a text editor. The commands below work in both shells.

### 1. Find the missing grant

```sh
python -m torque check metadata training/proposed --baseline training/before --analyzer off
python -m torque check metadata training/revised --baseline training/before --analyzer off
```

| Look at | What you should find |
| --- | --- |
| Original | The permission set grants object access and access to Preferred Contact Method. |
| Proposed | `access.permission-set-removes-grants` names `Preferred_Contact_Method__c`. The new field grant replaced the old one. |
| Revised | No findings. Both field grants are present, along with object access. |

The check also brings up an earlier [deployment lesson](../lessons/permission-set-deploy-replaces.md).
Read the report even when the command succeeds. Add `--fail-on warning` if you
want a nonzero exit code for this example's new warning. The training files are
independent comparison samples. They are not a deployable project.

### 2. Keep the decision and the open test

After confirming both results, run this once. If you already completed this
step in `START-HERE.md`, skip to step 3.

```sh
python -m torque session add --workspace . --client synthetic-community-center --status incomplete --check scripted --summary "Offline review kept Preferred Contact Method and added Callback Window." --not-covered "No deployment. Test that an editor can save and a read-only user cannot edit."
```

### 3. Pick up the ticket again

```sh
python -m torque context --workspace . --client synthetic-community-center
python -m torque handoff --workspace . --client synthetic-community-center
```

Find your new note and the words **No deployment** in both outputs. The
original service request still has three unrun acceptance tests. The local
comparison cannot establish who can edit a field or whether a saved value
survives reopening a record. The journal records what you reported.

## Try an assistant

This step is optional. AI services can send files to a provider and may
require an account or paid plan. Use only the fictional demo. It has no org
configured and no Torque enforcement hooks. Your terminal may still have
other permissions. Decline requests to sign in to Salesforce or deploy.

Start **one** installed assistant from the same terminal, inside `torque-demo`.
For a desktop tool, open that folder as the project. Check `python -m torque --version`
in its own terminal first. If it fails, see [troubleshooting](#troubleshooting).

| Assistant | How to start | What to check |
| --- | --- | --- |
| [OpenAI Codex](https://learn.chatgpt.com/docs/codex/cli) | Run `codex`. Sign in with ChatGPT if offered. | Read `AGENTS.md` and `.agents/skills/`. Start Codex directly. Torque has no Codex gate or launch option. |
| [Claude Code](https://code.claude.com/docs/en/quickstart) | Run `claude`. | `CLAUDE.md` imports `AGENTS.md`. Try the `qa` recipe in `.claude/commands/qa.md`. |
| [Google Antigravity CLI](https://antigravity.google/docs/getting-started/?tab=cli) | Run `agy`. | Look for `AGENTS.md` and `.agents/skills/qa/SKILL.md`. Torque's connected mode on this host has offline coverage only. |

Give the assistant this prompt. Start a new session if you want to check how
much of the ticket survives without the original chat.

> Work only in this synthetic demo. Read START-HERE.md. Run
> `python -m torque context --workspace . --client synthetic-community-center`
> and `python -m torque handoff --workspace . --client synthetic-community-center`.
> Which permission was at risk? What did the reviewer check locally? What
> must an editor and a read-only user still try? Quote the note that supports
> your answer. Do not edit files, open a browser or contact Salesforce.
> If a command fails, stop and report the error.

**Check the answer.** The reviewer kept Preferred Contact Method and added
Callback Window. An editor still needs to save a value and reopen the record.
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
| Python is missing or older than 3.10 | Install a supported Python, reopen the terminal in the source folder and check the version again. |
| pip cannot find a project | Check that `pyproject.toml` is in this folder. Extract the ZIP first. Include the final dot in `pip install .`. |
| Package download failed | Check internet access and the allowed Python package index. Retry the install step after fixing the error. |
| `torque-demo` already exists | Keep the existing folder. Resume there or choose a fresh sibling name in both commands. The demo refuses to overwrite files. |
| No module named torque or a different version appears | Reopen the source folder in a terminal. Repeat only the PATH line for your OS, check `python -m torque --version`, then return to the demo folder. An app already running may have a different PATH. |
| `torque.exe` is blocked on Windows | Use `python -m torque` in place of `torque` throughout. Do not disable Smart App Control. |
| Missing `training` directory | Check that you installed the current source ZIP and opened the new demo, not the source folder or an older demo. |
| The assistant can't run commands | Run the two read-only commands yourself. Use the chat exercise above or start the terminal client in the demo folder. |
| `doctor` mentions missing hooks, browser tools or Salesforce CLI | These are optional for the offline exercise. Do not enable org access to fix the tutorial. |

## Next lesson

In `clients/synthetic-community-center/examples` choose an alert, a payment,
a grant or a requirements exercise. Read `input.md`, write your own test plan,
then compare it with `walkthrough.md`. For the fictional service desk, use
`python -m torque workflows show qa` to inspect the QA recipe.

Before any real Salesforce work, read the [host limits](hosts.md),
[data boundaries](../SECURITY.md) and [setup guide](getting-started.md).
Use a separate private workspace with an explicitly selected, authorized
org. Never put real records, customer notes or credentials in this demo.
