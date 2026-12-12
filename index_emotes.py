"""Audit the local emote archives and optionally emit a JSON Lines manifest."""

import argparse
import binascii
import csv
import hashlib
import json
import os
import re
import struct
import tempfile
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
    if not (0 < width < 2**31 and 0 < height < 2**31):
        raise ValueError(f"Invalid dimensions in {member.filename}")

    # A ZIP CRC also succeeds when the original PNG was truncated before
    # archiving. Check the PNG framing without decompressing the pixel data.
    offset = len(PNG)
    image_bytes = 0
    while offset + 12 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, offset)
        end = offset + size + 12
        if end > len(data):
            break
        stored_crc = struct.unpack_from(">I", data, end - 4)[0]
        if stored_crc != binascii.crc32(data[offset + 4:end - 4]):
            raise ValueError(f"Invalid PNG checksum in {member.filename}")
        if kind == b"IHDR" and offset != len(PNG):
            raise ValueError(f"Duplicate PNG header in {member.filename}")
        if kind == b"IDAT":
            image_bytes += size
        if kind == b"IEND":
            if size or end != len(data) or not image_bytes:
                break
            return width, height, hashlib.sha256(data).hexdigest()
        offset = end
    raise ValueError(f"Incomplete PNG in {member.filename}")


def group_records(records, *, validation_percent=None, seed=42):
    """Connect all copies by ID or digest before any partition is assigned."""
    if validation_percent is not None and (
        type(validation_percent) is not int or not 1 <= validation_percent <= 99
    ):
        raise ValueError("Validation percentage must be an integer from 1 to 99")

    # A single ID can bridge two different byte contents. Path compression
    # keeps following long chains cheap. The smallest digest names the group.
    parent = {}
    first_digest = {}

    def root(digest):
        while parent[digest] != digest:
            parent[digest] = parent[parent[digest]]
            digest = parent[digest]
        return digest

    for record in records:
        digest = record["sha256"]
        parent.setdefault(digest, digest)
        previous = first_digest.setdefault(record["id"], digest)
        left, right = root(digest), root(previous)
        if left != right:
            parent[max(left, right)] = min(left, right)

    groups = {}
    for record in records:
        key = root(record["sha256"])
        groups.setdefault(key, []).append(record)

    conflicts = 0
    partitions = Counter(train=0, validation=0)
    for key, group in groups.items():
        labels = {record["label"] for record in group if record["label"]}
        conflict = len(labels) > 1
        conflicts += int(conflict)
        if validation_percent is not None:
            token = hashlib.sha256(f"{seed}:{key}".encode("ascii")).digest()
            value = int.from_bytes(token[:8], "big")
            partition = "validation" if value * 100 < validation_percent * 2**64 else "train"
            partitions[partition] += len(group)
        for record in group:
            record.update(group_id=key, group_size=len(group), conflicting_labels=conflict)
            if validation_percent is not None:
                record["partition"] = partition
            else:
                record.pop("partition", None)
    stats = {"groups": len(groups), "conflicting_groups": conflicts}
    if validation_percent is not None:
        stats.update(validation_percent=validation_percent, seed=seed, partitions=dict(partitions))
    return stats


def build_index(folder, *, validation_percent=None, seed=42):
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
                match = re.fullmatch(rf"{name}/([A-Za-z0-9_-]+)\.png", member.filename)
                # Strip the legacy suffix only for numeric IDs. It can be
                # part of a modern alphanumeric identifier.
                key = re.sub(r"^([0-9]+)_v2$", r"\1", match[1]) if match else None
                if not key or key in seen:
                    raise ValueError(
                        f"Invalid or duplicate member in {path.name}: {member.filename}"
                    )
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
    summary.update(group_records(records, validation_percent=validation_percent, seed=seed))
    return records, summary


def write_manifest(path, records):
    """Publish a complete manifest without replacing an existing file."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False
        ) as output:
            temporary = Path(output.name)
            for record in records:
                output.write(json.dumps(record, ensure_ascii=False) + "\n")
            output.flush()
            os.fsync(output.fileno())
        # Unlike replace(), creating this link fails if another writer won.
        os.link(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument(
        "--manifest", type=Path, help="Write all entries to a new .jsonl file"
    )
    parser.add_argument("--validation-percent", type=int, help="Target validation share, 1–99")
    parser.add_argument("--seed", type=int, default=42, help="Group partition seed (default 42)")
    args = parser.parse_args()
    if args.validation_percent is not None and not 1 <= args.validation_percent <= 99:
        parser.error("--validation-percent must be between 1 and 99")
    if args.manifest and os.path.lexists(args.manifest):
        parser.error("Choose a new manifest path")
    try:
        records, summary = build_index(
            args.root, validation_percent=args.validation_percent, seed=args.seed
        )
        if args.manifest:
            write_manifest(args.manifest, records)
        print(json.dumps(summary, indent=2))
    except (OSError, ValueError, zipfile.BadZipFile, csv.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
