"""Exercise the public output writer and its validation using a private note store."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_process_notes import round_block, check_note
from note_store import NoteError, NoteStore

CLI = Path(__file__).resolve().parents[1] / "scripts" / "note.py"
NAME = "notes/english-output-practice/2026-12-22-1050-directions.md"
REF = """🎨 **参考版**：

The bank is just next door.

银行就在隔壁。

<details>
<summary>参考版讲解</summary>

- next door 表示紧挨着的那一家。

</details>"""


def draft(key="one", *, second=True, ref=True):
    info = {"at": "2026-12-22T10:50", "scene": key, "task": "find-" + key, "level": "daily",
            "needs": ["问路"], "points": {"directions": ["问路", "仍有困难"]}}
    if second and not ref:
        info["no_reference"] = True
    block = round_block(prompt=(f"Find the bank in {key}.", "找到银行。"),
                        second="It's next door." if second else None,
                        before_summary=REF if second and ref else "")
    return "\n".join(block) + "\n<!-- output " + json.dumps(info, ensure_ascii=False) + " -->\n"


class OutputWriterTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.path = self.root / NAME
        self.store = NoteStore(self.root)

    def run_cli(self, command, *args, content="", code=0):
        result = subprocess.run([sys.executable, str(CLI), command, "--file", NAME, *args],
                                text=True, input=content, capture_output=True,
                                env=dict(os.environ, LEARN_ENGLISH_REPO_ROOT=str(self.root)))
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return json.loads(result.stdout or result.stderr)

    def test_cli_create_append_retry_sections_and_followup(self):
        self.assertFalse(self.run_cli("sections")["exists"])
        create = ("output-round", "--new", "--scope", "问路", "--content-file", "-")
        self.assertTrue(self.run_cli(*create, content=draft())["written"])
        self.assertTrue(self.run_cli(*create, content=draft())["duplicate"])
        self.assertTrue(self.run_cli("sections", "--section", "## 🎯 练习题目")["has_section"])
        self.run_cli("output-round", "--content-file", "-", content=draft("two"))
        body = self.path.read_text()
        self.assertIn("## 🎯 练习题目一\n", body)
        self.assertIn("## 🎯 练习题目二\n", body)
        self.assertNotIn("复习历史", body)
        self.assertTrue(self.run_cli("output-round", "--content-file", "-", content=draft())["duplicate"])
        index = self.run_cli("sections", "--section", "## 🎯 练习题目二")
        self.assertTrue(index["has_section"])
        self.assertEqual(index["block_count"], 2)
        write = ("write", "--content-file", "-", "--expected-sha256", index["sha256"])
        followup = body.replace("表示紧挨着的那一家。", "表示紧挨着的那一家。隔壁也可以是住宅。", 1)
        self.assertTrue(self.run_cli(*write, content=followup)["written"])
        self.assertEqual(self.run_cli(*write, content=body, code=3)["code"], "ECONFLICT")
        self.assertEqual(self.path.read_text(), followup)
        self.assertTrue(self.store.check(NAME)["ok"])

    def test_point_ids_only_trigger_link_advice_in_visible_prose(self):
        folder = self.root / "learning-records"
        folder.mkdir()
        identifier = "grammar:directions"
        (folder / "grammar.json").write_text(json.dumps({"records": {identifier: {"id": identifier}}}))
        self.path.parent.mkdir(parents=True)
        self.path.write_text(draft().replace('"directions":', '"grammar:directions":'))
        self.assertEqual(check_note.link_advisories(self.path), [])
        self.path.write_text(identifier + "\n" + self.path.read_text())
        self.assertEqual([a["value"] for a in check_note.link_advisories(self.path)], [identifier])

    def test_no_overwrite_or_accidental_creation(self):
        with self.assertRaises(NoteError):
            self.store.output_round(NAME, draft())
        self.assertFalse(self.path.exists())
        self.store.output_round(NAME, draft(), new=True, scope="测试")
        with self.assertRaises(NoteError):
            self.store.output_round(NAME, draft("other"), new=True, scope="测试")
        with self.assertRaises(NoteError):
            self.store.output_round(NAME, draft("bad").split("<!--")[0])
        with self.assertRaises(NoteError):
            self.store.output_round(NAME, draft("bad") + draft("more"))

    def test_first_only_and_explicit_no_reference(self):
        self.assertTrue(self.store.output_round(NAME, draft(second=False), new=True, scope="问路")["ok"])
        self.assertTrue(self.store.output_round(NAME, draft("two", ref=False))["ok"])

    def test_invalid_versions_do_not_publish_or_change_existing_bytes(self):
        doc = draft("two")
        bad = [
            doc.replace("✨ **正确版本**：", ""),
            doc.replace("🎨 **参考版**：", ""),
            doc.replace("银行就在隔壁。", ""),
            doc.replace('<p class="noteTranslation">银行是交通银行。</p>', ""),
            doc.replace("找到银行。", "Find a bank."),
            doc.replace("Find the bank in two.", ""),
            doc.replace("It's next door.", ""),
            doc.replace(REF, "").replace("### ✍️ 第二次作答", REF + "\n\n### ✍️ 第二次作答"),
            doc.replace("<summary>参考版讲解</summary>", ""),
            doc.replace("</details>", ""),
            doc.replace("- next door 表示紧挨着的那一家。", ""),
            doc.replace("It's next door.", "It's [[phrases:next-door|next door]]."),
        ]
        self.assertFalse(self.store.output_round(NAME, bad[0], new=True, scope="问路")["ok"])
        self.assertFalse(self.path.exists())
        self.store.output_round(NAME, draft(), new=True, scope="问路")
        original = self.path.read_bytes()
        for block in bad:
            with self.subTest(block=block):
                self.assertFalse(self.store.output_round(NAME, block)["written"])
                self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(self.store.write_entire(NAME, "broken")["ok"])
        self.assertEqual(self.path.read_bytes(), original)

    def test_duplicate_task_across_files(self):
        self.store.output_round(NAME, draft(), new=True, scope="问路")
        other = NAME.replace("directions", "different")
        with self.assertRaisesRegex(NoteError, "交际任务"):
            self.store.output_round(other, draft("two").replace("find-two", "find-one"), new=True, scope="问路")
        self.assertFalse((self.root / other).exists())

    def test_process_paths_are_not_category_paths(self):
        self.assertEqual(self.store.resolve(NAME), self.path)
        legacy = NAME.replace("english-output-practice", "daily-english-output")
        self.assertEqual(self.store.resolve(legacy), self.path)
        for name in ("README.md", "grammar-point.md", "2026-12-22-4567-directions.md", "../" + self.path.name):
            with self.subTest(name=name), self.assertRaises(NoteError):
                self.store.resolve("notes/english-output-practice/" + name)
        with self.assertRaises(NoteError):
            self.store.resolve("outside/" + NAME)
        self.path.parent.mkdir(parents=True)
        self.path.symlink_to(self.root / "not-a-note")
        with self.assertRaises(NoteError):
            self.store.resolve(NAME)

    def test_simultaneous_appends_keep_both_rounds(self):
        self.store.output_round(NAME, draft(), new=True, scope="问路")
        children = [subprocess.Popen(
            [sys.executable, str(CLI), "output-round", "--file", NAME, "--content-file", "-"],
            env=dict(os.environ, LEARN_ENGLISH_REPO_ROOT=str(self.root)), text=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            for _ in range(2)]
        for child, key in zip(children, ["two", "three"]):
            child.stdin.write(draft(key))
            child.stdin.close()
            child.stdin = None
        for child in children:
            out, err = child.communicate(timeout=15)
            self.assertEqual(child.returncode, 0, out + err)
        self.assertEqual(self.store.sections(NAME)["block_count"], 3)
        self.assertTrue(self.store.check(NAME)["ok"])
