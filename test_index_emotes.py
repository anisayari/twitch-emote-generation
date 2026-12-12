import base64
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from index_emotes import build_index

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
