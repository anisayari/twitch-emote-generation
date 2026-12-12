import base64
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from index_emotes import build_index, group_records, write_manifest

PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class IndexTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.raw = self.root / "database_emotes.csv"
        self.raw.write_text("id\n1\n2\nemotesv2_abc\n")
        (self.root / "database_emotes_clean.csv").write_text(
            "id,name_label\n1,love\n2,\nemotesv2_abc,gg\n"
        )
        with ZipFile(self.root / "emotes.zip", "w") as archive:
            archive.writestr("emotes/2_v2.png", PIXEL)
            archive.writestr("emotes/1_v2.png", PIXEL)
        with ZipFile(self.root / "love_emotes.zip", "w") as archive:
            archive.writestr("love_emotes/1.png", PIXEL)
            archive.writestr("love_emotes/3.png", PIXEL)

    def test_join_keeps_missing_and_empty_labels_separate(self):
        records, stats = build_index(self.root)
        self.assertEqual(
            [r["state"] for r in records],
            ["labeled", "unlabeled", "labeled", "missing"],
        )
        self.assertIsNone(records[-1]["label"])
        self.assertEqual(stats["repeated_ids"], 1)
        self.assertEqual(stats["unique_contents"], 1)
        self.assertTrue(all(r["repeated_content"] for r in records))
        self.assertFalse(records[-1]["repeated_id"])
        self.assertEqual(build_index(self.root), (records, stats))

    def test_reject_duplicate_and_unpaired_ids(self):
        for rows in ("1\n1\n", "1\n"):
            self.raw.write_text("id\n" + rows)
            with self.assertRaises(ValueError):
                build_index(self.root)

    def test_reject_invalid_header(self):
        with ZipFile(self.root / "emotes.zip", "a") as archive:
            archive.writestr("emotes/4_v2.png", b"broken")
        with self.assertRaisesRegex(ValueError, "PNG"):
            build_index(self.root)

    def test_unexpected_member(self):
        with ZipFile(self.root / "emotes.zip", "a") as archive:
            archive.writestr("other/1.png", PIXEL)
        with self.assertRaisesRegex(ValueError, "member"):
            build_index(self.root)

    def test_numeric_suffix_and_alphanumeric_ids(self):
        with ZipFile(self.root / "emotes.zip", "a") as archive:
            archive.writestr("emotes/emotesv2_abc.png", PIXEL)
            archive.writestr("emotes/emotesv2_abc_v2.png", PIXEL)
        records, stats = build_index(self.root)
        by_id = {row["id"]: row for row in records}
        self.assertEqual(by_id["emotesv2_abc"]["label"], "gg")
        self.assertEqual(by_id["emotesv2_abc_v2"]["state"], "missing")
        self.assertEqual(stats["conflicting_groups"], 1)
        self.assertTrue(all(row["conflicting_labels"] for row in records))
        with ZipFile(self.root / "emotes.zip", "a") as archive:
            archive.writestr("emotes/1.png", PIXEL)
        with self.assertRaisesRegex(ValueError, "duplicate member"):
            build_index(self.root)

    def test_missing_data_truncation_and_internal_crc(self):
        corrupted = bytearray(PIXEL)
        corrupted[41] ^= 1
        for contents in (PIXEL[:33], PIXEL[:-1], PIXEL[:33] + PIXEL[-12:], corrupted):
            with ZipFile(self.root / "emotes.zip", "w") as archive:
                archive.writestr("emotes/1.png", contents)
            with self.assertRaisesRegex(ValueError, "PNG"):
                build_index(self.root)

    def test_groups_connect_id_and_content_chains_independently_of_order(self):
        records = [
            {"id": key, "sha256": digest, "label": label}
            for key, digest, label in [
                ("a", "dd", "love"), ("a", "cc", "love"), ("b", "cc", None),
                ("b", "aa", None), ("c", "aa", "other"), ("d", "bb", "love"),
            ]
        ]
        reverse = [row.copy() for row in reversed(records)]
        stats = group_records(records, validation_percent=30, seed=7)
        self.assertEqual(stats, group_records(reverse, validation_percent=30, seed=7))
        self.assertEqual(records, list(reversed(reverse)))
        self.assertEqual(stats["groups"], 2)
        self.assertEqual(stats["conflicting_groups"], 1)
        self.assertEqual({row["group_id"] for row in records[:-1]}, {"aa"})
        self.assertEqual({row["group_size"] for row in records[:-1]}, {5})
        self.assertEqual(len({row["partition"] for row in records[:-1]}), 1)
        self.assertFalse(records[-1]["conflicting_labels"])
        self.assertEqual(sum(stats["partitions"].values()), 6)
        for percent in (0, 100, True, 0.1):
            with self.assertRaises(ValueError):
                group_records(records, validation_percent=percent)

    def test_interrupted_or_competing_manifest_never_overwrites_a_file(self):
        path = self.root / "manifest.jsonl"
        with self.assertRaises(TypeError):
            write_manifest(path, [{"id": "1"}, {"invalid": object()}])
        self.assertFalse(path.exists())
        write_manifest(path, [{"id": "préservé"}])
        with self.assertRaises(FileExistsError):
            write_manifest(path, [{"id": "other"}])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"id": "préservé"})

    def test_cli_writes_reproducible_group_partitions(self):
        script = Path(__file__).with_name("index_emotes.py").resolve()
        outputs = []
        for name in ("first.jsonl", "second.jsonl"):
            path = self.root / name
            result = subprocess.run(
                [sys.executable, "-B", str(script), "--root", str(self.root),
                 "--manifest", str(path), "--validation-percent", "20", "--seed", "12"],
                cwd=self.root, capture_output=True, text=True, timeout=15, check=True,
            )
            outputs.append(path.read_bytes())
            self.assertEqual(json.loads(result.stdout)["groups"], 1)
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(len({json.loads(row)["partition"] for row in outputs[0].splitlines()}), 1)
