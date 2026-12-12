# Twitch emote generation dataset

The two CSVs and ZIPs contain different subsets. Join them by emote ID, never by
row position. The archive name alone is insufficient to assign a label.

## Reproduce the inventory

Use Python 3.10+ from the repository root. No packages, network access or file
extraction are needed.

```sh
python index_emotes.py
python index_emotes.py --manifest emotes.jsonl
python -m unittest -v test_index_emotes
```

The optional output path must be new. Each JSON line records the archive,
member, string ID, dimensions, SHA-256, label, match state and duplicate flags.
Look up only the desired member with `zipfile.ZipFile.open`. The checker reads
ZIP entries to validate the CRC and verifies PNG signatures and dimensions.
It does not fully decode pixels.

## Snapshot

Both CSVs contain the same 34,137 distinct IDs, including newer alphanumeric
IDs. The index removes the filename suffix `_v2` from older numeric IDs.

| Archive | PNGs | Labeled | Matched with empty label | Missing from CSV |
| --- | ---: | ---: | ---: | ---: |
| emotes.zip | 5,991 | 104 | 33 | 5,854 |
| love_emotes.zip | 3,251 | 1,054 | 0 | 2,197 |

The 9,242 members have 9,240 distinct IDs and 9,107 distinct byte contents.
Two IDs and 71 SHA-256 digests occur more than once. Group entries sharing
either identifier before splitting training and evaluation data. For supervised
experiments, use the `labeled` state and review label quality and usage rights.
The `unlabeled` and `missing` states are distinct even though both have a null
label in the manifest.
