# Hide personal details before an AI reads a text

Optional. `torque mask` reads a text on your own computer and writes a copy in which names,
addresses, numbers and other personal details are replaced by placeholders. Your assistant
works with the copy. Afterwards you put the real values back into its answer.

```text
Ari Sample called about the visit.          PERSON_001 called about the visit.
Write to ari@example.test.           ->     Write to EMAIL_001.
```

**A person has to read the copy before it goes to an AI.** In a test with 240 made-up
documents, written by a separate AI that had not seen this code, 16 of 3,072 details stayed
readable: 14 initials standing alone ("KS" in a list of shifts), one first name and one day
("the 1st"). Your documents can be harder. A rare event, job or family situation can identify someone.
The copy command reminds you to review each file. Start with initials like "KS".

## What it costs

Nothing, unless you want it. Torque itself needs no new package, downloads nothing and
starts no slower. The masking part needs:

- five free packages (`gliner`, `gliner2`, `onnxruntime`, `torch`, `transformers`), about 1 GB
- two Apache 2.0 models, 3 GB plus 1 GB of free space for setup
- about 4 GB of memory while it runs, and roughly half a second for a page

It was measured on a Mac with Apple silicon. The part around the models is tested on
Windows, Linux and macOS with stand-ins; the models themselves were not run on Windows or
Linux. An Intel Mac is not supported by current versions of `torch`.

## Set it up once

Choose the command for your installation. With pipx, add the packages to Torque's environment.

```sh
pipx inject torque-salesforce "gliner>=0.2.30,<0.2.31" "gliner2>=2.2,<2.3" "onnxruntime>=1.20,<2" \
  "torch>=2.6,<2.16" "transformers>=5.0,<5.23"
```

For a source install, run this in the source folder with the environment active.

```sh
python -m pip install '.[mask]'
```

Preview the download first. This prints the sources and sizes and exits with code 2.

```sh
torque mask setup
```

If you want the two models, download them and check the installation.

```sh
torque mask setup --yes    # loads the two models
torque mask status
```

Setup checks each file's fingerprint. Later runs work offline. Find `torque/mask-models`
under `XDG_CACHE_HOME` (default `~/.cache`) or on Windows under `%LOCALAPPDATA%`.
Set `TORQUE_MASK_MODELS` to choose the model folder.

## Make a copy

So that the original never passes through the assistant, use your own terminal. Run this from
the workspace folder (`.`). Replace `NAME` with the client slug. Keep the original
documents, copies and answer outside other clients' and initiatives' folders.

```sh
torque mask copy intake.txt reply.txt --workspace . --client NAME
```

- Copies start at `clients/NAME/masked/RUN/document-1.txt`. For `--out FOLDER`, choose
  an existing folder the [build-only](ai-access.md) session can read.
- In one run, matching names share a placeholder even for different people. Restore uses
  the first spelling for all of them. Recognised Salesforce IDs keep their case,
  even inside a web address or a phrase from your word list.
- `clients/NAME/masked/RUN/private/replacements.json` holds the values and original file paths.
  On Windows, you, SYSTEM and Administrators have access. On macOS and Linux the file mode is `0600`.
- The screen shows counts and paths. It never shows a value or the name of your file, because
  an assistant that runs the command reads the screen too.

In `clients/NAME/masked/words.txt`, list one whole term per line. Case is ignored.
Lines starting with `#` are comments.

## Put the values back

```sh
torque mask restore answer.txt --run RUN --workspace . --client NAME
```

Use the original run ID and a UTF-8 answer. Keep the original replacement list with
its run. Restore stops if the list is linked, belongs to a different run or gives a
placeholder two values. Restore leaves unknown placeholders in place and counts those
of a type Torque uses. A saved `ADDRESS_001` does not match `ADDRESS_0012`. It does match
inside a longer word: `BILLING_ADDRESS_001` becomes `BILLING_` and the saved address. Check
such places in the result.
Earlier runs could put a plain number right after a placeholder. Their lists still
let restore read trailing digits as plain text. Open the private result yourself and
check it. The assistant doesn't need it.

## What it finds

People, organisations, places, addresses, phone numbers, emails, dates, dates of birth,
social security numbers, case, member and account numbers, bank and card numbers, Salesforce
record IDs, user names, passwords, web and network addresses. Check unlabelled
15-character IDs made of only letters or only digits. Version numbers can look like dates.
The test also hid about a seventh of the ordinary text.

It often misses initials that stand alone, and it can miss a first name that is also a word
(Joy, Hope) when nothing around it says that a person is meant. Put such initials and names
into `words.txt`.

## When it refuses

It writes nothing at all when

- a package or a model is missing, or a model fails. Patterns alone are not enough: on
  made-up practice documents they left 2,085 of 3,273 details readable, mostly names
- a file exceeds 5 MB or is not plain text. Split it or save as UTF-8 first
- Torque detects encoded content such as a base64 mail part. Check for short encoded
  passages yourself. An AI may read them even when the models missed them.

## What it does not do

- It does not stop an assistant from opening the original or the list. In a `full` workspace
  nothing does, and a `connected` session can open its own client's files. Only
  [build-only mode](ai-access.md) keeps a session out of `clients/`; there the assistant can't
  run `torque mask` either, so you make the copy and put it where the session may read.
- It is no legal anonymisation, and no permission from your client. See
  [client adoption and data paths](client-adoption.md).
- It does not read text inside pictures.
