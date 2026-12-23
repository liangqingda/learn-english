"""删除收尾：`unlink` 把指向已删记录的双链还原成它显示的那句原话。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from note_store import NOTES_DIR_NAME, NoteError, NoteStore  # noqa: E402

OWN_ID = "phrases:no-sooner-than-inversion"
OWN_NOTE = "phrases-no-sooner-than-inversion.md"
GONE_ID = "grammar:as-soon-as-clause-past-tense"
KEPT_ID = "phrases:on-the-spot"


def note_text(body: str, dated_block: str = "") -> str:
    """最小笔记：基础信息 + 讲解；正文由每个用例给，方便放链接。"""
    text = (
        "## 📋 基础信息\n\n"
        '<table style="border-collapse:collapse;width:auto">\n'
        f"<tr><td>记录 ID / 试卷 ID</td><td>{OWN_ID}</td></tr>\n"
        "<tr><td>笔记更新时间</td><td>2026-12-09 21:00</td></tr>\n"
        "</table>\n\n"
        "## 📘 讲解\n\n"
        "📌 **核心含义**：\n"
        f"{body}\n"
    )
    if dated_block:
        text += "\n" + dated_block
    return text


class UnlinkTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        notes = self.root / NOTES_DIR_NAME
        for category in ("phrases", "grammar"):
            (notes / category).mkdir(parents=True)
        (self.root / "learning-records").mkdir(parents=True)
        body = {
            "schema_version": 1,
            "revision": 1,
            "category": "phrases",
            "records": {OWN_ID: {"id": OWN_ID}},
        }
        (self.root / "learning-records" / "phrases.json").write_text(
            json.dumps(body), encoding="utf-8"
        )
        self.own = notes / "phrases" / OWN_NOTE
        self.store = NoteStore(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write_own(self, body: str, dated_block: str = "") -> None:
        self.own.write_text(note_text(body, dated_block), encoding="utf-8")

    def read_own(self) -> str:
        return self.own.read_text(encoding="utf-8")

    def test_unlink_restores_the_displayed_text(self) -> None:
        self.write_own(
            f"- 时间从句用一般过去时，见 [[{GONE_ID}|as soon as 从句]]\n"
            f"- 现场处置说 [[{KEPT_ID}|on the spot]]\n"
        )

        result = self.store.unlink_targets([GONE_ID])

        self.assertTrue(result["changed"])
        self.assertEqual(result["removed"], 1)
        self.assertEqual(result["files"][0]["links_removed"], 1)
        text = self.read_own()
        self.assertIn("- 时间从句用一般过去时，见 as soon as 从句", text)
        # 别的目标照旧：只还原调用方点名的那条记录
        self.assertIn(f"[[{KEPT_ID}|on the spot]]", text)

    def test_unlink_also_clears_links_inside_a_dated_block(self) -> None:
        dated = (
            "# 🗓 2026-12-09 21:00 · 复习\n\n"
            "## 🧪 本轮习题\n\n"
            f"1. 这一题考 [[{GONE_ID}|as soon as]]\n"
        )
        self.write_own("- 讲解正文\n", dated)

        self.store.unlink_targets([GONE_ID])

        text = self.read_own()
        self.assertIn("1. 这一题考 as soon as", text)
        self.assertNotIn("[[" + GONE_ID, text)

    def test_unlink_drops_a_bare_link_because_there_is_no_text_to_keep(self) -> None:
        self.write_own(f"- 见 [[{GONE_ID}]]\n")

        result = self.store.unlink_targets([GONE_ID])

        self.assertEqual(result["removed"], 1)
        self.assertIn("- 见 \n", self.read_own())

    def test_unlink_handles_the_escaped_pipe_used_inside_table_cells(self) -> None:
        """表格里的链接写成 `[[id\\|原文]]`：分隔符前的反斜杠不能被漏掉。"""
        self.write_own(
            "| 说法 | 量感 |\n"
            "|---|---|\n"
            f"| [[{GONE_ID}\\|as soon as]] | 时间从句 |\n"
        )

        result = self.store.unlink_targets([GONE_ID])

        self.assertEqual(result["removed"], 1)
        self.assertIn("| as soon as | 时间从句 |", self.read_own())

    def test_unlink_does_not_write_the_word_before_the_link_twice(self) -> None:
        """链接把句子已写着的词也包了进来：还原时那个词只留句子自己那份。"""
        self.write_own(f"- I was reading it at [[{GONE_ID}|at breakfast]].\n")

        self.store.unlink_targets([GONE_ID])

        self.assertIn("- I was reading it at breakfast.", self.read_own())
        self.assertNotIn("at at", self.read_own())

    def test_unlink_keeps_a_word_that_only_sits_in_the_previous_cell(self) -> None:
        """表格竖线是边界：前一格里的 at 与这一格的原话不是同一个词，不能吃掉。"""
        self.write_own(f"| at | [[{GONE_ID}\\|at breakfast]] |\n")

        self.store.unlink_targets([GONE_ID])

        self.assertIn("| at | at breakfast |", self.read_own())

    def test_unlink_is_idempotent(self) -> None:
        self.write_own(f"- 见 [[{GONE_ID}|as soon as]]\n")

        self.store.unlink_targets([GONE_ID])
        second = self.store.unlink_targets([GONE_ID])

        self.assertFalse(second["changed"])
        self.assertEqual(second["removed"], 0)

    def test_unlink_bumps_the_updated_at_stamp(self) -> None:
        self.write_own(f"- 见 [[{GONE_ID}|as soon as]]\n")

        self.store.unlink_targets([GONE_ID])

        self.assertNotIn("<td>2026-12-09 21:00</td>", self.read_own().split("## 📘 讲解")[0])

    def test_unlink_rejects_an_identifier_that_is_not_a_record_id(self) -> None:
        with self.assertRaises(NoteError):
            self.store.unlink_targets(["notes/phrases/x.md"])
        with self.assertRaises(NoteError):
            self.store.unlink_targets([])


if __name__ == "__main__":
    unittest.main()
