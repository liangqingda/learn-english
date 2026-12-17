"""过程笔记（`notes/daily-english-output/`）的布局校验：自带一套规则，不套知识点笔记模板。

这些样例以前全部走知识点笔记的模板，因此每篇过程笔记固定报四条「文件名 / 轮次区块 / 基础信息 /
菜单小节」的假阳性，`check --all` 常年 `ok: false`。本文件锁住两件事：过程笔记按自己的四个小节
校验，以及那几条真正的布局错误仍然拦得住。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

import check_note  # noqa: E402

PROCESS_DIR = check_note.PROCESS_NOTE_DIRS[0]
GOOD_NAME = "2026-12-18-0707-directions-to-bank.md"

SUMMARY = "- **beside 与 besides**：一个讲空间、一个讲逻辑。\n  - The bank is beside the post office.\n"


def process_note(
    *,
    prompt_cn: bool = True,
    second: bool = True,
    corrected_in_first: bool = False,
    summary: str = SUMMARY,
    first_attempt: str = "The bank is traffic bank.",
    extra_section: str = "",
) -> str:
    parts = ["## 🎯 练习题目", "", "Give a colleague directions to the nearest bank.", ""]
    if prompt_cn:
        parts += ["给同事指一下去最近银行的路。", ""]
    parts += ["## ✍️ 第一次作答", "", first_attempt, ""]
    parts += ["🔍 **错误讲解**：", "", "- traffic bank → the Bank of Communications", "  - 机构名是专有名词，按官方英文名整块使用。", ""]
    if corrected_in_first:
        parts += ["✨ **正确版本**：", "", "The bank is the Bank of Communications.", ""]
    if second:
        parts += ["## ✍️ 第二次作答", "", "The bank is the Bank of Communications.", ""]
        parts += ["✨ **正确版本**：", "", "The bank is the Bank of Communications.", ""]
        parts += ['<p class="noteTranslation">银行是交通银行。</p>', ""]
    parts += ["## 🧠 练习小结", "", summary]
    if extra_section:
        parts += ["", extra_section]
    return "\n".join(parts) + "\n"


class ProcessNoteValidationTest(unittest.TestCase):
    def check(self, text: str, name: str = GOOD_NAME) -> list[dict]:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "notes" / PROCESS_DIR / name
            path.parent.mkdir(parents=True)
            path.write_text(text, encoding="utf-8")
            return check_note.check(path)

    def messages(self, text: str, name: str = GOOD_NAME) -> str:
        return "\n".join(issue["message"] for issue in self.check(text, name))

    def test_valid_note_passes(self) -> None:
        """一篇合格的过程笔记不该被知识点笔记的模板要求拦下。"""
        self.assertEqual(self.check(process_note()), [])

    def test_first_attempt_only_note_passes(self) -> None:
        """学习者还没写第二遍时，三节版本同样成立。"""
        self.assertEqual(self.check(process_note(second=False)), [])

    def test_filename_must_carry_date_and_time(self) -> None:
        self.assertIn("过程笔记文件名必须是", self.messages(process_note(), name="directions-to-bank.md"))

    def test_document_title_is_rejected(self) -> None:
        self.assertIn("过程笔记不加文档标题", self.messages("# 银行指路\n\n" + process_note()))

    def test_knowledge_note_sections_are_rejected(self) -> None:
        """基础信息、讲解要点、菜单小节都属知识点笔记，不能出现在过程笔记里。"""
        text = process_note(extra_section="## 📋 基础信息\n\n| 记录 ID | — |\n")
        self.assertIn("`## 基础信息` 不属于其中", self.messages(text))

    def test_missing_section_is_rejected(self) -> None:
        text = process_note(summary="").replace("## 🧠 练习小结", "## 🧠 小结草稿")
        self.assertIn("缺少 `## 🧠 练习小结` 小节", self.messages(text))

    def test_prompt_needs_chinese_translation(self) -> None:
        self.assertIn("题干要带中文译文", self.messages(process_note(prompt_cn=False)))

    def test_corrected_version_cannot_come_before_second_attempt(self) -> None:
        self.assertIn("完整正确版本只能写在", self.messages(process_note(corrected_in_first=True)))

    def test_summary_must_be_a_list(self) -> None:
        self.assertIn("要逐条列出本轮讲过的知识点", self.messages(process_note(summary="整段散文，没有列表。\n")))

    def test_sections_must_keep_their_order(self) -> None:
        text = process_note().replace("## 🎯 练习题目", "## 🗂 占位").replace("## 🧠 练习小结", "## 🎯 练习题目")
        self.assertIn("四个小节必须按", self.messages(text))

    def test_duplicate_section_is_rejected(self) -> None:
        text = process_note() + "\n## ✍️ 第一次作答\n\n再来一次。\n"
        self.assertIn("只能有一节", self.messages(text))

    def test_process_notes_are_recognised_by_directory(self) -> None:
        """同一个文件名放进分类目录，仍按知识点笔记校验。"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "notes" / "grammar" / "grammar-directions.md"
            path.parent.mkdir(parents=True)
            path.write_text(process_note(), encoding="utf-8")
            self.assertFalse(check_note.is_process_note(path))
            self.assertTrue(check_note.check(path))


if __name__ == "__main__":
    unittest.main()
