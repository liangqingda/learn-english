"""跨笔记引用升级：`relink` 把讲解区里的一处提法本身换成双链，其余文字不动。"""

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
TARGET_ID = "grammar:as-soon-as-clause-past-tense"
TARGET_NOTE = "grammar-as-soon-as-clause-past-tense.md"
TARGET2_ID = "grammar:hardly-scarcely-when-inversion"
TARGET2_NOTE = "grammar-hardly-scarcely-when-inversion.md"
NO_NOTE_ID = "grammar:as-soon-as-future-main-clause"
SECTION = "## 🔄 扩展「no sooner ... than」相关词汇和搭配"
MENTION = "as soon as + 从句"
TABLE = (
    "| 表达 | 是否倒装 |\n"
    "|---|---|\n"
    f"| `{MENTION}` | 不倒装 |\n"
    "| `immediately / instantly` | 状语，不连句 |"
)


def note_text(section_body: str = TABLE, dated_block: str = "") -> str:
    """最小笔记：基础信息 + 讲解 + 一个讲解型小节（可再带一个日期区块）。"""
    text = (
        "## 📋 基础信息\n\n"
        '<table style="border-collapse:collapse;width:auto">\n'
        f"<tr><td>记录 ID / 试卷 ID</td><td>{OWN_ID}</td></tr>\n"
        "<tr><td>笔记更新时间</td><td>2026-12-09 21:00</td></tr>\n"
        "</table>\n\n"
        "## 📘 讲解\n\n"
        "📌 **核心含义**：\n"
        "- `no sooner ... than` 表示「刚一……就……」，句首倒装\n\n"
        f"{SECTION}\n\n"
        f"{section_body}\n"
    )
    if dated_block:
        text += "\n" + dated_block
    return text


def target_note_text(identifier: str) -> str:
    return (
        "## 📋 基础信息\n\n"
        '<table style="border-collapse:collapse;width:auto">\n'
        f"<tr><td>记录 ID / 试卷 ID</td><td>{identifier}</td></tr>\n"
        "</table>\n\n"
        "## 📘 讲解\n\n"
        "⚙️ **语法机制**：\n"
        "- `as soon as` 引导时间状语从句，主句用一般过去时\n"
    )


class RelinkTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        notes = self.root / NOTES_DIR_NAME
        for category in ("phrases", "grammar"):
            (notes / category).mkdir(parents=True)
        (self.root / "learning-records").mkdir(parents=True)
        self.write_records(
            {
                "phrases.json": [OWN_ID],
                "grammar.json": [TARGET_ID, NO_NOTE_ID],
            }
        )
        self.own = notes / "phrases" / OWN_NOTE
        self.store = NoteStore(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write_records(self, files: dict[str, list[str]]) -> None:
        for name, identifiers in files.items():
            body = {
                "schema_version": 1,
                "revision": 1,
                "category": name[: -len(".json")],
                "records": {identifier: {"id": identifier} for identifier in identifiers},
            }
            (self.root / "learning-records" / name).write_text(
                json.dumps(body), encoding="utf-8"
            )

    def write_own(self, text: str = note_text()) -> None:
        self.own.write_text(text, encoding="utf-8")

    def write_target(self, identifier: str = TARGET_ID) -> None:
        for name, target in (
            (TARGET_NOTE, identifier),
            (TARGET2_NOTE, TARGET2_ID),
        ):
            (self.root / NOTES_DIR_NAME / "grammar" / name).write_text(
                target_note_text(target), encoding="utf-8"
            )

    def relink(
        self, pairs: list[tuple[str, str]], section: str = SECTION, extend: bool = False
    ) -> dict:
        return self.store.relink(self.relative_own(), section, pairs, extend=extend)

    def relative_own(self) -> str:
        return f"{NOTES_DIR_NAME}/phrases/{OWN_NOTE}"

    def test_mention_in_bold_becomes_a_link_inside_the_bold(self) -> None:
        """加粗的提法连加粗一起换：链接写进加粗里，读者看到的仍是加粗原话。"""
        self.write_own(note_text(section_body=f"- **{MENTION}** 才能连两个动作"))
        self.write_target()
        result = self.relink([(MENTION, TARGET_ID)])
        self.assertEqual(result["relinked"], 1)
        text = self.own.read_text(encoding="utf-8")
        self.assertIn(f"- **[[{TARGET_ID}|{MENTION}]]** 才能连两个动作", text)

    def test_mention_in_table_cell_becomes_the_link(self) -> None:
        self.write_own()
        self.write_target()
        result = self.relink([(MENTION, TARGET_ID)])
        self.assertEqual(result["relinked"], 1)
        self.assertTrue(result["changed"])
        text = self.own.read_text(encoding="utf-8")
        # 表格单元格里是 ID + 原文：分隔符写成 `\|`，读者看到的仍是 as soon as + 从句
        self.assertIn(f"| [[{TARGET_ID}\\|{MENTION}]] | 不倒装 |", text)
        self.assertNotIn("]] |", text.split("| 表达 |")[0])  # 只写 ID 的旧形态不再出现
        self.assertNotIn(f"`[[{TARGET_ID}", text)
        # 小节其余内容与表格结构一字不动
        self.assertIn("| `immediately / instantly` | 状语，不连句 |", text)
        self.assertIn("| 表达 | 是否倒装 |", text)
        self.assertIn("📌 **核心含义**：", text)
        self.assertTrue(result["section"].startswith("## "))

    def test_link_is_added_once_per_mention(self) -> None:
        self.write_own(
            note_text(section_body=f"- `{MENTION}` 先说一遍\n- `{MENTION}` 又说一遍")
        )
        self.write_target()
        result = self.relink([(MENTION, TARGET_ID)])
        self.assertEqual(result["relinked"], 1)
        text = self.own.read_text(encoding="utf-8")
        self.assertEqual(text.count(f"[[{TARGET_ID}|{MENTION}]]"), 1)

    def test_plain_text_mention_is_replaced_inline(self) -> None:
        self.write_own(
            note_text(section_body=f"- 句首倒装之外，{MENTION} 也能连接两个动作")
        )
        self.write_target()
        result = self.relink([(MENTION, TARGET_ID)])
        self.assertEqual(result["relinked"], 1)
        text = self.own.read_text(encoding="utf-8")
        # 正文里没有表格：分隔符就是普通 `|`，显示文字是原话
        self.assertIn(f"- 句首倒装之外，[[{TARGET_ID}|{MENTION}]] 也能连接两个动作", text)
        self.assertNotIn("\\|", text)

    def test_explanation_section_itself_is_a_valid_target(self) -> None:
        self.write_own(
            note_text(section_body=TABLE)
            .replace("📌 **核心含义**：", f"📌 **核心含义**：\n- 与 {MENTION} 家族相近，但这里不是链接")
        )
        self.write_target()
        result = self.relink([(MENTION, TARGET_ID)], section="## 📘 讲解")
        self.assertEqual(result["relinked"], 1)
        text = self.own.read_text(encoding="utf-8")
        self.assertIn(f"- 与 [[{TARGET_ID}|{MENTION}]] 家族相近", text)

    def test_mention_outside_the_named_section_is_left_alone(self) -> None:
        self.write_own(
            note_text()
            + "\n## 🎭 看一套时间连词的场景对话\n\n"
            f"- 顺带提到 `{MENTION}`，这里不动\n"
        )
        self.write_target()
        self.relink([(MENTION, TARGET_ID)])
        text = self.own.read_text(encoding="utf-8")
        self.assertIn(f"`{MENTION}`，这里不动", text)
        self.assertIn(f"[[{TARGET_ID}\\|{MENTION}]]", text)

    def test_target_without_note_is_refused_and_file_untouched(self) -> None:
        self.write_own()
        before = self.own.read_text(encoding="utf-8")
        with self.assertRaises(NoteError) as caught:
            self.relink([(MENTION, NO_NOTE_ID)])
        self.assertIn("还没有笔记文件", str(caught.exception))
        self.assertEqual(self.own.read_text(encoding="utf-8"), before)

    def test_self_link_is_refused(self) -> None:
        self.write_own()
        with self.assertRaises(NoteError) as caught:
            self.relink([(MENTION, OWN_ID)])
        self.assertIn("不能链接到自己", str(caught.exception))

    def test_bad_identifier_is_refused(self) -> None:
        self.write_own()
        self.write_target()
        with self.assertRaises(NoteError) as caught:
            self.relink([(MENTION, "grammar:As-Soon-As")])
        self.assertIn("category>:<key>", str(caught.exception))

    def test_dated_block_section_is_refused(self) -> None:
        dated = (
            "# 🗓 2026-12-09 21:00 · 复习\n\n"
            "## 🧪 本轮习题\n\n"
            f"- 顺带提到 `{MENTION}`\n"
        )
        self.write_own(note_text(dated_block=dated))
        self.write_target()
        with self.assertRaises(NoteError) as caught:
            self.relink([(MENTION, TARGET_ID)], section="## 🧪 本轮习题")
        self.assertIn("不在文件级讲解区", str(caught.exception))

    def test_missing_mention_changes_nothing(self) -> None:
        self.write_own()
        self.write_target()
        before = self.own.read_text(encoding="utf-8")
        result = self.relink([("hardly ... when", TARGET_ID)])
        self.assertEqual(result["relinked"], 0)
        self.assertFalse(result["changed"])
        self.assertEqual(result["results"][0]["status"], "not-found")
        self.assertEqual(self.own.read_text(encoding="utf-8"), before)

    def test_already_linked_target_is_not_linked_twice(self) -> None:
        self.write_own(
            note_text(section_body=f"- [[{TARGET_ID}|{MENTION}]] 已经链过\n- `{MENTION}`")
        )
        self.write_target()
        result = self.relink([(MENTION, TARGET_ID)])
        self.assertEqual(result["relinked"], 0)
        self.assertEqual(result["results"][0]["status"], "already-linked")
        self.assertEqual(
            self.own.read_text(encoding="utf-8").count(f"[[{TARGET_ID}|{MENTION}]]"), 1
        )

    def test_several_links_in_one_call(self) -> None:
        self.write_own(
            note_text(
                section_body=(
                    f"- `{MENTION}` 与 `no sooner ... than` 对照\n"
                    "- `the moment + 从句` 也能连句"
                )
            )
        )
        self.write_target()
        result = self.relink(
            [(MENTION, TARGET_ID), ("the moment + 从句", TARGET2_ID)]
        )
        self.assertEqual(result["relinked"], 2)
        text = self.own.read_text(encoding="utf-8")
        self.assertIn(f"[[{TARGET2_ID}|the moment + 从句]] 也能连句", text)
        self.assertIn(f"[[{TARGET_ID}|{MENTION}]]", text)
        self.assertIn("`no sooner ... than` 对照", text)

    def test_extend_merges_the_member_left_outside_the_link(self) -> None:
        split = f"| [[{TARGET_ID}|hardly / scarcely ... when]] / barely ... when ... | when |"
        self.write_own(note_text(section_body=split))
        self.write_target()
        wanted = "hardly / scarcely / barely ... when ..."
        result = self.relink([(wanted, TARGET_ID)], extend=True)
        self.assertEqual(result["relinked"], 1)
        self.assertEqual(result["results"][0]["status"], "extended")
        text = self.own.read_text(encoding="utf-8")
        self.assertIn(f"| [[{TARGET_ID}" + "\\|" + f"{wanted}]] | when |", text)
        self.assertEqual(text.count(f"[[{TARGET_ID}"), 1)

    def test_extend_refuses_a_text_the_link_was_not_split_from(self) -> None:
        split = f"| [[{TARGET_ID}|hardly / scarcely ... when]] / barely ... when ... | when |"
        self.write_own(note_text(section_body=split))
        self.write_target()
        before = self.own.read_text(encoding="utf-8")
        result = self.relink([("hardly / scarcely ... when", TARGET_ID)], extend=True)
        self.assertEqual(result["relinked"], 0)
        self.assertEqual(result["results"][0]["status"], "shape-mismatch")
        self.assertEqual(self.own.read_text(encoding="utf-8"), before)


if __name__ == "__main__":
    unittest.main()