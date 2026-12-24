"""Optional: replace personal details in a text before an AI reads it.

Two local language models find the values, patterns add numbers with a known shape, and a
private list keeps what each placeholder stands for. The models and their packages are
installed only by someone who wants this part; without them nothing is written."""

# The result of the last exam: made-up documents that nobody had tuned on.
MEASURED = ("In a test with 240 made-up documents, 16 of 3,072 details stayed readable, most of them initials. "
            "A person has to read the copy before it goes to an AI.")
