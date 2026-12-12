"""提法扫描：4 个字母的核心词（dash / drop）靠短语提法补上，高频短语不刷噪音。

`mention_audit` 按单词取词只要 5 个字母以上，`a dash of` 的 dash 正好在门槛外，
别的笔记写着 `a dash of` 时扫不到，反向补链就整批漏掉；短语提法只补这个缺口，
`a little bit` 这种没有 4 字母核心词的高频短语不能收进来。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from note_store import NOTES_DIR_NAME, NoteStore  # noqa: E402

OWN_ID = "phrases:a-dash-of-liquid-seasoning"
OWN_NOTE = "phrases-a-dash-of-liquid-seasoning.md"
OTHER_ID = "phrases:a-pinch-of"
OTHER_NOTE = "phrases-a-pinch-of.md"


def note_text(identifier: str, title: str, body: str) -> str:
    return (
        "## 📋 基础信息\n\n"
        '<table style="border-collapse:collapse;width:auto">\n'
        f"<tr><td>记录 ID / 试卷 ID</td><td>{identifier}</td></tr>\n"
        f"<tr><td>目标知识点</td><td>{title}</td></tr>\n"
        "</table>\n\n"
        "## 📘 讲解\n\n"
        f"{body}\n"
    )


class MentionAuditTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.notes = self.root / NOTES_DIR_NAME / "phrases"
        self.notes.mkdir(parents=True)
        self.store = NoteStore(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, name: str, text: str) -> None:
        (self.notes / name).write_text(text, encoding="utf-8")

    def write_own(self, title: str = "a dash of：加一点点（调料、颜色、幽默都算）") -> None:
        self.write(
            OWN_NOTE,
            note_text(OWN_ID, title, "📌 **核心含义**：\n- 随手加进去的一点点"),
        )

    def audit(self) -> dict:
        return self.store.mention_audit(f"{NOTES_DIR_NAME}/phrases/{OWN_NOTE}")

    def test_short_core_word_is_reached_through_the_phrase(self) -> None:
        self.write_own()
        self.write(
            OTHER_NOTE,
            note_text(
                OTHER_ID,
                "a pinch of：手指捏起的一小撮",
                "🥊 **近义辨析**：\n\n"
                "| 说法 | 分量 |\n"
                "|---|---|\n"
                "| a dash of | 约 1/8 茶匙 |\n",
            ),
        )
        result = self.audit()
        self.assertIn("a dash of", result["tokens"])
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["candidates"][0]["token"], "a dash of")
        self.assertEqual(result["candidates"][0]["file"], f"{NOTES_DIR_NAME}/phrases/{OTHER_NOTE}")

    def test_common_short_phrase_stays_out_of_the_token_set(self) -> None:
        self.write_own("a little bit：一点点")
        self.write(
            OTHER_NOTE,
            note_text(OTHER_ID, "a pinch of：手指捏起的一小撮", "- Add a little bit of sugar.（加一点点糖）"),
        )
        result = self.audit()
        self.assertNotIn("a little bit", result["tokens"])
        self.assertEqual(result["count"], 0)

    def test_section_that_already_links_the_record_is_skipped(self) -> None:
        self.write_own()
        self.write(
            OTHER_NOTE,
            note_text(
                OTHER_ID,
                "a pinch of：手指捏起的一小撮",
                f"🥊 **近义辨析**：\n- [[{OWN_ID}|a dash of]] 指液体调料\n- a dash of 也接抽象名词",
            ),
        )
        self.assertEqual(self.audit()["count"], 0)


if __name__ == "__main__":
    unittest.main()