"""Audit the local emote archives and optionally emit a JSON Lines manifest."""

import argparse
import csv
import hashlib
import json
import re
import struct
import zipfile
from collections import Counter
from pathlib import Path

ARCHIVES = ("emotes", "love_emotes")
PNG = b"\x89PNG\r\n\x1a\n"


def metadata(path, *, cleaned):
    result = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream)
        fields = {"id", "name_label"} if cleaned else {"id"}
        if not fields.issubset(rows.fieldnames or []):
            raise ValueError(f"{path.name} requires {sorted(fields)}")
        for row in rows:
            key = row["id"]
            if not key or not re.fullmatch(r"[a-zA-Z0-9_-]+", key) or key in result:
                raise ValueError(
                    f"Bad or duplicate id in {path.name} at row {rows.line_num}"
                )
            if cleaned and row["name_label"] is None:
                raise ValueError(f"Incomplete row {rows.line_num} in {path.name}")
            result[key] = row["name_label"].strip() if cleaned else None
    return result


def inspect_png(archive, member):
    if member.file_size > 4 * 1024 * 1024:
        raise ValueError(f"Oversized emote {member.filename}")
    # Reading the complete entry verifies its ZIP CRC without extracting files.
    data = archive.read(member)
    if len(data) < 33 or not data.startswith(PNG + b"\0\0\0\rIHDR"):
        raise ValueError(f"Invalid PNG header in {member.filename}")
    width, height = struct.unpack_from(">II", data, 16)
    if not width or not height:
        raise ValueError(f"Invalid dimensions in {member.filename}")
    return width, height, hashlib.sha256(data).hexdigest()


def build_index(folder):
    clean = metadata(folder / "database_emotes_clean.csv", cleaned=True)
    raw = metadata(folder / "database_emotes.csv", cleaned=False)
    if clean.keys() != raw.keys():
        raise ValueError("CSV inventories do not contain the same IDs")
    records = []
    summary = {"metadata_ids": len(clean), "archives": {}}
    id_counts, hashes = Counter(), Counter()
    for name in ARCHIVES:
        path = folder / f"{name}.zip"
        counts = Counter(files=0, matched=0, labeled=0, unlabeled=0, missing=0)
        seen = set()
        with zipfile.ZipFile(path) as archive:
            for member in sorted(archive.infolist(), key=lambda item: item.filename):
                if member.is_dir():
                    continue
                match = re.fullmatch(rf"{name}/([0-9]+)(?:_v2)?\.png", member.filename)
                if not match or match[1] in seen:
                    raise ValueError(
                        f"Invalid or duplicate member in {path.name}: {member.filename}"
                    )
                key = match[1]
                seen.add(key)
                width, height, digest = inspect_png(archive, member)
                label = clean.get(key)
                state = (
                    "missing" if label is None else "labeled" if label else "unlabeled"
                )
                counts["files"] += 1
                counts["matched"] += int(label is not None)
                counts[state] += 1
                id_counts[key] += 1
                hashes[digest] += 1
                records.append(
                    {
                        "archive": path.name,
                        "member": member.filename,
                        "id": key,
                        "label": label or None,
                        "state": state,
                        "width": width,
                        "height": height,
                        "sha256": digest,
                    }
                )
        summary["archives"][name] = dict(counts)
    for record in records:
        record["repeated_id"] = id_counts[record["id"]] > 1
        record["repeated_content"] = hashes[record["sha256"]] > 1
    summary["unique_ids"] = len(id_counts)
    summary["unique_contents"] = len(hashes)
    summary["repeated_ids"] = sum(n > 1 for n in id_counts.values())
    summary["repeated_contents"] = sum(n > 1 for n in hashes.values())
    return records, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument(
        "--manifest", type=Path, help="Write all entries to a new .jsonl file"
    )
    args = parser.parse_args()
    try:
        records, summary = build_index(args.root)
        if args.manifest:
            with args.manifest.open("x", encoding="utf-8", newline="\n") as output:
                for record in records:
                    output.write(json.dumps(record, ensure_ascii=False) + "\n")
        print(json.dumps(summary, indent=2))
    except (OSError, ValueError, zipfile.BadZipFile, csv.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
