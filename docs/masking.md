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

```sh
# Torque installed with pipx: add the packages to the same place
pipx inject torque-salesforce "gliner>=0.2.30,<0.2.31" "gliner2>=2.2,<2.3" "onnxruntime>=1.20,<2" \
  "torch>=2.6,<2.16" "transformers>=5.0,<5.23"
# Torque from a source folder
python -m pip install '.[mask]'

torque mask setup          # says what it would load, from where, and loads nothing
torque mask setup --yes    # loads the two models
torque mask status
```

Setup checks each file's fingerprint. Later runs work offline. Find `torque/mask-models`
under `XDG_CACHE_HOME` (default `~/.cache`) or on Windows under `%LOCALAPPDATA%`.
Set `TORQUE_MASK_MODELS` to choose the model folder.

## Make a copy

So that the original never passes through the assistant, use your own terminal. Run this from
the workspace folder (`.`). Replace `NAME` with the client slug.

```sh
torque mask copy intake.txt reply.txt --workspace . --client NAME
```

- Copies start at `clients/NAME/masked/RUN/document-1.txt`. For `--out FOLDER`, choose
  an existing folder the [build-only](ai-access.md) session can read.
- In one run, matching names share a placeholder even for different people.
- The list of replacements stays in `clients/NAME/masked/RUN/private/`, readable only by you.
- The screen shows counts and paths. It never shows a value or the name of your file, because
  an assistant that runs the command reads the screen too.

In `clients/NAME/masked/words.txt`, list one whole term per line. Case is ignored.
Lines starting with `#` are comments.

## Put the values back

```sh
torque mask restore answer.txt --run RUN --workspace . --client NAME
```

Use the original run ID and a UTF-8 answer. Open the private result yourself and check it for
unknown placeholders. The assistant doesn't need it.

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
