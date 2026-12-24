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
("the 1st"). Your documents can be harder. Even a perfect copy can point to somebody through what it tells: a rare event, a job, a
family situation. Torque prints this reminder after every run.

When you read the copy, look first for initials that stand alone, such as "KS": they stay
readable most often.

## What it costs

Nothing, unless you want it. Torque itself needs no new package, downloads nothing and
starts no slower. The masking part needs:

- five free packages (`gliner`, `gliner2`, `onnxruntime`, `torch`, `transformers`), about 1 GB
- two free language models, 3 GB, both under the Apache 2.0 licence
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

Each file is fixed by version and compared with its fingerprint. A file that is not exactly
the tested one is thrown away. Later runs need no connection. The models go to
`~/.cache/torque/mask-models` (Windows: `%LOCALAPPDATA%\torque\mask-models`); set
`TORQUE_MASK_MODELS` for another folder.

## Make a copy

Run this in your own terminal, so that the original never passes through the assistant:

```sh
torque mask copy intake.txt reply.txt --workspace . --client NAME
```

- The copies are `clients/NAME/masked/RUN/document-1.txt` and so on. `--out FOLDER` puts
  them somewhere else, for example where a [build-only](ai-access.md) session may read.
- Documents of one run share their placeholders: PERSON_001 is the same person in all of them.
- The list of replacements stays in `clients/NAME/masked/RUN/private/`, readable only by you.
- The screen shows counts and paths. It never shows a value or the name of your file, because
  an assistant that runs the command reads the screen too.

Words only you know to be sensitive, such as a project name, go into
`clients/NAME/masked/words.txt`, one per line. They are always replaced.

## Put the values back

```sh
torque mask restore answer.txt --run RUN --workspace . --client NAME
```

The result is a private file next to the list. Open it yourself; the assistant doesn't need it.

## What it finds

People, organisations, places, addresses, phone numbers, emails, dates, dates of birth,
social security numbers, case, member and account numbers, bank and card numbers, Salesforce
record IDs, user names, passwords, web and network addresses. Field names, times and version
numbers stay readable, so that a log or an error message still makes sense. In the same test
it hid about a seventh of the ordinary text too: a word too many costs less than a name too few.

It often misses initials that stand alone, and it can miss a first name that is also a word
(Joy, Hope) when nothing around it says that a person is meant. Put such initials and names
into `words.txt`.

## When it refuses

It writes nothing at all when

- a package or a model is missing, or a model fails. Patterns alone are not enough: on
  made-up practice documents they left 2,085 of 3,273 details readable, mostly names
- a file is not plain text: Word, Excel, PDF, RTF, pictures. Save it as plain text first
- a text holds encoded parts, for example base64 in a raw email. The models can't read those,
  but an AI can. Torque names the line

## What it does not do

- It does not stop an assistant from opening the original or the list. In a `full` workspace
  nothing does, and a `connected` session can open its own client's files. Only
  [build-only mode](ai-access.md) keeps a session out of `clients/`; there the assistant can't
  run `torque mask` either, so you make the copy and put it where the session may read.
- It is no legal anonymisation, and no permission from your client. See
  [client adoption and data paths](client-adoption.md).
- It does not read text inside pictures.
