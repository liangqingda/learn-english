"""过程笔记（`notes/english-output-practice/`）的布局校验：自带一套规则，不套知识点笔记模板。

一组练习一份文件：一轮练习是 `## 🎯 练习题目`，作答与这一轮自己的 `### 📝 练习小结` 都是它下面的 `###` 子节。
本文件锁住两件事：过程笔记按自己的分组 / 子节 / 编号校验，以及那几条真正的布局错误仍然拦得住。
"""

from __future__ import annotations

import json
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

SECOND_SUMMARY = "- **sign up for**：报名参加用 for，关系从句里也不能省。\n  - the class (that) I signed up for\n"

SCOPE = "> **练什么**：位置与方位——说清某处怎么走、某个东西在哪儿；每轮换一个具体场合。"

PROMPT = ("Give a colleague directions to the nearest bank.", "给同事指一下去最近银行的路。")

OTHER_PROMPT = ("Tell a colleague the bank has moved.", "告诉同事银行搬走了。")


def round_block(
    heading: str = "## 🎯 练习题目",
    *,
    attempts_level: int = 3,
    prompt: tuple[str, str] = PROMPT,
    first: str = "The bank is traffic bank.",
    second: str | None = "The bank is the Bank of Communications.",
    corrected_in_first: bool = False,
    extra_after_first: str = "",
    summary: str | None = SUMMARY,
    summary_level: int = 3,
    before_summary: str = "",
) -> list[str]:
    """一轮练习：题面 + `###` 作答子节 + 这一轮自己的 `### 📝 练习小结`。

    `attempts_level=2` 用来造旧版「作答写成 ##」的样例，`summary_level=2` 造「小结写成 ##」的样例。
    """
    marks = "#" * attempts_level
    parts = [heading, "", prompt[0], ""]
    if prompt[1]:
        parts += [prompt[1], ""]
    parts += [f"{marks} ✍️ 第一次作答", "", first, ""]
    parts += [
        "🔍 **错误讲解**：",
        "",
        "- traffic bank → the Bank of Communications",
        "  - 机构名是专有名词，按官方英文名整块使用。",
        "",
    ]
    if extra_after_first:
        parts += [extra_after_first, ""]
    if corrected_in_first:
        parts += ["✨ **正确版本**：", "", "The bank is the Bank of Communications.", ""]
    if second:
        parts += [f"{marks} ✍️ 第二次作答", "", second, ""]
        parts += [
            "| 检查项 | 第一次 | 第二次 |",
            "| --- | --- | --- |",
            "| 机构名 | traffic bank | the Bank of Communications |",
            "",
        ]
        parts += ["✨ **正确版本**：", "", "The bank is the Bank of Communications.", ""]
        parts += ['<p class="noteTranslation">银行是交通银行。</p>', ""]
    if before_summary:
        parts += [before_summary, ""]
    if summary is not None:
        parts += [f"{'#' * summary_level} 📝 练习小结", "", summary, ""]
    return parts


def note_with(*blocks: list[str], scope: bool = True) -> str:
    parts = [SCOPE, ""] if scope else []
    parts += [line for block in blocks for line in block]
    return "\n".join(parts) + "\n"


def process_note(**kwargs) -> str:
    return note_with(round_block(**kwargs))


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
        """学习者还没写第二遍时，一轮只有题面、第一次作答与本轮小结也成立。"""
        self.assertEqual(self.check(process_note(second=None)), [])

    def test_feedback_item_needs_a_sub_item(self) -> None:
        """条目行只写「错句 → 改句」：把机制压进条目行会被拦下。"""
        text = process_note().replace(
            "- traffic bank → the Bank of Communications\n"
            "  - 机构名是专有名词，按官方英文名整块使用。\n",
            "- traffic bank → the Bank of Communications：机构名按官方英文名整块使用。\n",
        )
        self.assertIn("反馈的每一条都要有缩进子项", self.messages(text))

    def test_feedback_sub_item_cannot_carry_a_step_label(self) -> None:
        """子项不贴「条件：／本句作用：／原句违反了这一条：」这类标签。"""
        text = process_note().replace(
            "  - 机构名是专有名词，按官方英文名整块使用。",
            "  - 条件：机构名是专有名词。\n  - 本句作用：整块使用官方英文名。",
        )
        self.assertIn("子项不挂", self.messages(text))

    def test_feedback_step_labels_in_bold_are_rejected(self) -> None:
        """标签加粗、或写成「原句违反了这一条：」，一样拦。"""
        text = process_note().replace(
            "  - 机构名是专有名词，按官方英文名整块使用。",
            "  - **条件**：机构名是专有名词。\n"
            "  - **本句作用**：`bank` 是中心词，需要专名。\n"
            "  - **原句违反了这一条**：`traffic bank` 不是机构名。",
        )
        self.assertEqual(self.messages(text).count("子项不挂"), 3)

    def test_feedback_block_intro_must_be_a_label(self) -> None:
        """块首不是固定标签、而是一句导语时，同样拦下。"""
        text = process_note().replace(
            "🔍 **错误讲解**：", "需要改的有三处，先讲会让对方判断出错的那条："
        )
        self.assertIn("小标题只用固定标签", self.messages(text))

    def test_self_made_label_in_attempt_section_is_rejected(self) -> None:
        """「交际收口：」这类自造块名，在作答小节里拦下。"""
        text = process_note(extra_after_first="交际收口：前台还不知道你能不能到。")
        self.assertIn("自造标签", self.messages(text))

    def test_feedback_label_carries_no_parenthetical(self) -> None:
        """标签行只有标签本身：后面不追加「是否可选」这类括号说明。"""
        text = process_note(
            extra_after_first=(
                "💡 **可选润色**（现在的句子成立，是否采用看你要不要加重分量）：\n\n"
                "- the Bank of Communications → Bank of Communications"
            )
        )
        self.assertIn("标签行只写", self.messages(text))

    def test_feedback_label_colon_stays_outside_bold(self) -> None:
        """冒号卷进加粗（`💡 **可选润色：**`）与另外两条标签的写法不一致，同样拦下。"""
        text = process_note(
            extra_after_first=(
                "💡 **可选润色：**\n\n"
                "- the Bank of Communications → Bank of Communications\n"
                "  - 机构名省掉冠词更简洁。"
            )
        )
        self.assertIn("冒号落在加粗外面", self.messages(text))

    def test_feedback_entry_line_uses_plain_text(self) -> None:
        """条目行的错句与改句都写纯文本：套上行内代码同样拦下，引一个词也改用加粗。"""
        text = process_note(
            extra_after_first=(
                "💡 **可选润色**：\n\n"
                "- `the Bank of Communications` → `Bank of Communications`\n"
                "  - 机构名按官方英文名整块用更简洁。"
            )
        )
        self.assertIn("行内代码只出现在场景对话原文与故事原文里", self.messages(text))

    def test_second_attempt_needs_comparison_table(self) -> None:
        """有第二次作答却没有两稿对照表，或表头对不上，都要拦下。"""
        text = process_note().replace(
            "| 检查项 | 第一次 | 第二次 |\n| --- | --- | --- |\n"
            "| 机构名 | traffic bank | the Bank of Communications |\n\n",
            "",
        )
        self.assertIn("有且只有一张两稿对照表", self.messages(text))

    def test_comparison_table_comes_before_correct_version(self) -> None:
        """对照表挪到范文之后，读者先看到答案，顺序不对。"""
        table = (
            "| 检查项 | 第一次 | 第二次 |\n| --- | --- | --- |\n"
            "| 机构名 | traffic bank | the Bank of Communications |\n\n"
        )
        text = process_note().replace(table, "").replace(
            '<p class="noteTranslation">银行是交通银行。</p>',
            '<p class="noteTranslation">银行是交通银行。</p>\n\n' + table.strip(),
        )
        self.assertIn("排在 `✨ 正确版本` 之前", self.messages(text))

    def test_single_sub_item_is_only_reported_as_advice(self) -> None:
        """一层判断也能写成一条子项：只报告，不拦写入。"""
        text = process_note()
        self.assertEqual(self.check(text), [])
        self.assertEqual(len(check_note.feedback_item_advisories(text)), 1)

    def test_each_round_keeps_its_own_summary(self) -> None:
        """同一主题练第二轮：每轮在自己的练习题目下带一节小结，互不共用。"""
        text = note_with(
            round_block("## 🎯 练习题目一"),
            round_block("## 🎯 练习题目二", prompt=OTHER_PROMPT, summary=SECOND_SUMMARY),
        )
        self.assertEqual(self.check(text), [])

    def test_file_level_summary_is_rejected(self) -> None:
        """文件末尾那份共用小结不再成立：小结是每一轮的子节。"""
        text = note_with(round_block()) + "\n## 📝 练习小结\n\n" + SUMMARY + "\n"
        self.assertIn("是每一轮练习的子节", self.messages(text))

    def test_missing_round_summary_is_rejected(self) -> None:
        self.assertIn("这一轮缺 `### 📝 练习小结`", self.messages(process_note(summary=None)))

    def test_round_summary_cannot_repeat(self) -> None:
        text = note_with(round_block(before_summary="### 📝 练习小结\n\n" + SUMMARY.strip()))
        self.assertIn("一轮练习只有一节 `### 📝 练习小结`", self.messages(text))

    def test_round_summary_must_close_the_round(self) -> None:
        block = [
            "## 🎯 练习题目",
            "",
            PROMPT[0],
            "",
            PROMPT[1],
            "",
            "### ✍️ 第一次作答",
            "",
            "The bank is traffic bank.",
            "",
            "### 📝 练习小结",
            "",
            SUMMARY,
            "",
            "### ✍️ 第二次作答",
            "",
            "The bank is the Bank of Communications.",
            "",
        ]
        self.assertIn("放在这一轮最后", self.messages(note_with(block)))

    def test_empty_round_summary_is_rejected(self) -> None:
        self.assertIn("不能空着", self.messages(process_note(summary="")))

    def test_round_summary_must_be_a_list(self) -> None:
        self.assertIn("要逐条列出", self.messages(process_note(summary="整段散文，没有列表。")))

    def test_filename_must_carry_date_and_time(self) -> None:
        self.assertIn("过程笔记文件名必须是", self.messages(process_note(), name="directions-to-bank.md"))

    def test_document_title_is_rejected(self) -> None:
        text = process_note().replace("## 🎯 练习题目", "# 银行指路\n\n## 🎯 练习题目", 1)
        self.assertIn("过程笔记不加文档标题", self.messages(text))

    def test_scope_line_opens_the_file(self) -> None:
        """开篇一行交代这一份练什么，覆盖后面每一轮，而不是第一轮的场合。"""
        self.assertIn("文件第一行用一行引用交代", self.messages(note_with(round_block(), scope=False)))

    def test_scope_line_must_come_first(self) -> None:
        text = "\n".join(round_block() + ["", SCOPE]) + "\n"
        self.assertIn("文件第一行用一行引用交代", self.messages(text))

    def test_scope_line_needs_a_description(self) -> None:
        text = note_with(round_block(), scope=False).replace(
            "## 🎯 练习题目", "> **练什么**：\n\n## 🎯 练习题目", 1
        )
        self.assertIn("文件第一行用一行引用交代", self.messages(text))

    def test_knowledge_note_sections_are_rejected(self) -> None:
        """基础信息、讲解要点、菜单小节都属知识点笔记，不能出现在过程笔记里。"""
        text = note_with(round_block(), ["## 📋 基础信息", "", "| 记录 ID | — |", ""])
        self.assertIn("`## 基础信息` 不属于其中", self.messages(text))

    def test_attempts_are_sub_sections_of_the_round(self) -> None:
        """作答挂在练习题目之下，写成 `###`；写成 `##` 会被点名。"""
        self.assertIn("是练习题目的子节", self.messages(process_note(attempts_level=2)))

    def test_heading_deeper_than_three_is_rejected(self) -> None:
        text = process_note(extra_after_first="#### 备注\n\n课堂上补充的规则。")
        self.assertIn("多开了一层", self.messages(text))

    def test_single_round_keeps_an_unnumbered_heading(self) -> None:
        self.assertIn("只有一轮练习", self.messages(process_note(heading="## 🎯 练习题目一")))

    def test_numerals_round_trip(self) -> None:
        for value in (1, 2, 9, 10, 11, 12, 20, 21):
            self.assertEqual(check_note.parse_cn_number(check_note.cn_numeral(value)), value)

    def test_numbering_keeps_working_past_ten(self) -> None:
        blocks = [
            round_block(
                f"## 🎯 练习题目{check_note.cn_numeral(index)}",
                prompt=(f"Prompt {index}.", f"第 {index} 轮的题干。"),
            )
            for index in range(1, 13)
        ]
        self.assertEqual(self.check(note_with(*blocks)), [])

    def test_round_numbers_must_be_consecutive(self) -> None:
        text = note_with(
            round_block("## 🎯 练习题目一"),
            round_block("## 🎯 练习题目三", prompt=OTHER_PROMPT, summary=SECOND_SUMMARY),
        )
        self.assertIn("连续编号", self.messages(text))

    def test_round_numbers_follow_time_order(self) -> None:
        text = note_with(
            round_block("## 🎯 练习题目二"),
            round_block("## 🎯 练习题目一", prompt=OTHER_PROMPT, summary=SECOND_SUMMARY),
        )
        self.assertIn("连续编号", self.messages(text))

    def test_every_round_needs_a_number_once_there_are_several(self) -> None:
        text = note_with(
            round_block(),
            round_block("## 🎯 练习题目二", prompt=OTHER_PROMPT, summary=SECOND_SUMMARY),
        )
        self.assertIn("连续编号", self.messages(text))

    def test_round_needs_a_first_attempt(self) -> None:
        block = [
            "## 🎯 练习题目",
            "",
            PROMPT[0],
            "",
            PROMPT[1],
            "",
            "### ✍️ 第二次作答",
            "",
            "The bank is beside it.",
            "",
            "### 📝 练习小结",
            "",
            SUMMARY,
            "",
        ]
        self.assertIn("缺 `### ✍️ 第一次作答`", self.messages(note_with(block)))

    def test_attempt_cannot_repeat_inside_one_round(self) -> None:
        text = note_with(round_block(extra_after_first="### ✍️ 第一次作答\n\n再写一次。"))
        self.assertIn("一轮练习只有一次 `### ✍️ 第一次作答`", self.messages(text))

    def test_corrected_version_cannot_come_before_second_attempt(self) -> None:
        self.assertIn("完整正确版本只能写在", self.messages(process_note(corrected_in_first=True)))

    def test_corrected_version_follows_its_own_round(self) -> None:
        """前面那轮没写第二遍，后面那轮的第二遍不能替它放行范文。"""
        text = note_with(
            round_block("## 🎯 练习题目一", second=None, corrected_in_first=True),
            round_block("## 🎯 练习题目二", prompt=OTHER_PROMPT, summary=SECOND_SUMMARY),
        )
        self.assertIn("完整正确版本只能写在这一轮", self.messages(text))

    def test_prompt_needs_chinese_translation(self) -> None:
        self.assertIn("题干要带中文译文", self.messages(process_note(prompt=("Give directions.", ""))))

    def test_empty_prompt_is_rejected(self) -> None:
        text = process_note().replace(PROMPT[0], "").replace(PROMPT[1], "")
        self.assertIn("空着", self.messages(text))

    def test_each_round_prompt_needs_its_own_translation(self) -> None:
        text = note_with(
            round_block("## 🎯 练习题目一"),
            round_block("## 🎯 练习题目二", prompt=("Tell a colleague the bank has moved.", ""), summary=SECOND_SUMMARY),
        )
        self.assertIn("题干要带中文译文", self.messages(text))

    def test_process_notes_are_recognised_by_directory(self) -> None:
        """同一个文件名放进分类目录，仍按知识点笔记校验。"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "notes" / "grammar" / "grammar-directions.md"
            path.parent.mkdir(parents=True)
            path.write_text(process_note(), encoding="utf-8")
            self.assertFalse(check_note.is_process_note(path))
            self.assertTrue(check_note.check(path))


class ProcessNoteLinkTest(unittest.TestCase):
    """过程笔记的引用只进每一轮的小结，且只指向已经有笔记的知识点笔记。"""

    TARGET_ID = "phrases:pick-up-a-parcel"
    NO_NOTE_ID = "phrases:no-note-yet"
    MISSING_ID = "phrases:not-in-the-store"

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "notes" / PROCESS_DIR).mkdir(parents=True)
        (self.root / "notes" / "phrases").mkdir(parents=True)
        (self.root / "learning-records").mkdir(parents=True)
        (self.root / "learning-records" / "phrases.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "revision": 1,
                    "category": "phrases",
                    "records": {i: {"id": i} for i in (self.TARGET_ID, self.NO_NOTE_ID)},
                }
            ),
            encoding="utf-8",
        )
        (self.root / "notes" / "phrases" / "phrases-pick-up-a-parcel.md").write_text(
            "# placeholder\n", encoding="utf-8"
        )

    def check(self, text: str) -> list[dict]:
        path = self.root / "notes" / PROCESS_DIR / GOOD_NAME
        path.write_text(text, encoding="utf-8")
        return check_note.check(path)

    def messages(self, text: str) -> str:
        return "\n".join(issue["message"] for issue in self.check(text))

    def test_link_to_existing_note_in_summary_passes(self) -> None:
        text = note_with(
            round_block(
                summary=f"- **pick up a parcel**：取快递说 pick up，取件点是 the pickup point（[[{self.TARGET_ID}|the pickup point]]）"
            )
        )
        self.assertEqual(self.check(text), [])

    def test_link_in_the_second_round_summary_passes(self) -> None:
        """每轮小结各是一个落点：第二轮的链接不受第一轮那段区间限制。"""
        text = note_with(
            round_block("## 🎯 练习题目一"),
            round_block(
                "## 🎯 练习题目二",
                prompt=OTHER_PROMPT,
                summary=f"- **pick up a parcel**：取件点（[[{self.TARGET_ID}|the pickup point]]）",
            ),
        )
        self.assertEqual(self.check(text), [])

    def test_link_in_the_prompt_is_rejected(self) -> None:
        """题面保留原样：引用要落在这一轮已经讲到那一处的讲解里。"""
        text = note_with(
            round_block(
                prompt=(
                    f"Tell a colleague the parcel is at [[{self.TARGET_ID}|the pickup point]].",
                    "告诉同事包裹在取件点。",
                )
            ),
        )
        self.assertIn("题面保持原样", self.messages(text))

    def test_link_in_the_reference_explanation_passes(self) -> None:
        """参考版讲解折叠块里讲到那一处时，引用就挂在那里，不必另起一条小结。"""
        text = note_with(
            round_block(
                before_summary=(
                    "🎨 **参考版**：\n\n"
                    "The bank is right beside the post office.\n\n"
                    "银行就在邮局旁边。\n\n"
                    "<details>\n"
                    "<summary>参考版讲解</summary>\n\n"
                    f"- 取件点在 [[{self.TARGET_ID}|the pickup point]]，说清怎么走就够。\n\n"
                    "</details>"
                )
            ),
        )
        self.assertEqual(self.check(text), [])

    def test_link_must_carry_its_display_text(self) -> None:
        text = note_with(round_block(summary=f"- **pick up a parcel**：取件点见 [[{self.TARGET_ID}]]"))
        self.assertIn("`|` 后面写这一处的原话", self.messages(text))

    def test_link_to_record_without_a_note_is_rejected(self) -> None:
        text = note_with(
            round_block(summary=f"- **pick up a parcel**：取件点见 [[{self.NO_NOTE_ID}|the pickup point]]")
        )
        self.assertIn("还没有笔记文件", self.messages(text))

    def test_link_to_unknown_record_is_rejected(self) -> None:
        text = note_with(
            round_block(summary=f"- **pick up a parcel**：取件点见 [[{self.MISSING_ID}|the pickup point]]")
        )
        self.assertIn("不存在的记录", self.messages(text))


if __name__ == "__main__":
    unittest.main()
