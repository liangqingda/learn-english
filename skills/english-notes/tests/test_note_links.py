"""跨笔记引用：`[[<category>:<key>|<原文>]]` 的断链、自链、位置与裸 ID 提示。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

import check_note  # noqa: E402

NOTES_DIR = "notes"
OWN_ID = "errors:a-little-bit-of-noun-missing-of"
OWN_NOTE = "errors-a-little-bit-of-noun-missing-of.md"
TARGET_ID = "errors:a-little-bit-earlier-comparative"
TARGET_NOTE = "errors-a-little-bit-earlier-comparative.md"
BARE_ONLY_ID = "errors:a-little-bit-of-with-plural-countable"


def note_text(explain_line: str = "", dated_block: str = "") -> str:
    """最小可过检的笔记：基础信息表 + 讲解 + 可选的日期区块。"""
    values = {
        "记录 ID / 试卷 ID": OWN_ID,
        "目标知识点": "a little bit 后接名词时缺少 of",
        "笔记生成时间": "2026-12-09 21:00",
        "笔记更新时间": "2026-12-09 21:00",
    }
    rows = "\n".join(
        f"<tr><td>{row}</td><td>{values.get(row, '—')}</td></tr>" for row in check_note.BASIC_ROWS
    )
    text = (
        "## 📋 基础信息\n\n"
        '<table style="border-collapse:collapse;width:auto">\n'
        '<colgroup><col width="150"><col></colgroup>\n'
        f"{rows}\n"
        "</table>\n\n"
        "## 📘 讲解\n\n"
        "🧨 **错误机制**：\n"
        "- **a little bit** 后接名词时必须先加 **of**，**of** 不能省\n"
        "  - ❌ He has a little bit good fortune recently.\n"
    )
    if explain_line:
        text += explain_line + "\n"
    text += (
        "\n🔍 **为什么错**：\n"
        "- 错法是把 **a little bit** 当 **a little** 用，直接贴在名词前\n"
    )
    if dated_block:
        text += "\n" + dated_block
    return text


class LinkValidationTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        notes = self.root / NOTES_DIR
        (notes / "errors").mkdir(parents=True)
        (notes / "archived").mkdir(parents=True)
        (self.root / "learning-records").mkdir(parents=True)
        self.write_records({"errors.json": [OWN_ID, TARGET_ID, BARE_ONLY_ID]})
        (notes / "errors" / TARGET_NOTE).write_text("# placeholder\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write_records(self, files: dict[str, list[str]]) -> None:
        for name, identifiers in files.items():
            body = {"schema_version": 1, "revision": 1, "category": "errors", "records": {i: {"id": i} for i in identifiers}}
            (self.root / "learning-records" / name).write_text(json.dumps(body), encoding="utf-8")

    def check(self, text: str, name: str = OWN_NOTE) -> list[dict]:
        path = self.root / NOTES_DIR / "errors" / name
        path.write_text(text, encoding="utf-8")
        return check_note.check(path)

    def messages(self, text: str) -> str:
        return "\n".join(issue["message"] for issue in self.check(text))

    def test_link_to_existing_note_passes(self) -> None:
        issues = self.check(note_text(f"- 同类错见 [[{TARGET_ID}|the earlier one]]"))
        self.assertEqual([issue["message"] for issue in issues], [])

    def test_link_to_mastered_note_counts_as_existing(self) -> None:
        note = self.root / NOTES_DIR / "archived" / TARGET_NOTE
        note.write_text("# placeholder\n", encoding="utf-8")
        issues = self.check(note_text(f"- 同类错见 [[{TARGET_ID}|the earlier one]]"))
        self.assertEqual([issue["message"] for issue in issues], [])

    def test_link_to_record_without_note_is_rejected(self) -> None:
        text = note_text(f"- 同类错见 [[{BARE_ONLY_ID}|a little bit of + 名词]]")
        self.assertIn("还没有笔记文件", self.messages(text))

    def test_link_to_unknown_record_is_rejected(self) -> None:
        text = note_text("- 同类错见 [[errors:never-recorded|同类错]]")
        self.assertIn("指向不存在的记录", self.messages(text))

    def test_self_link_is_rejected(self) -> None:
        text = note_text(f"- 本篇见 [[{OWN_ID}|本篇的提法]]")
        self.assertIn("不能链接到自己", self.messages(text))

    def test_link_inside_dated_block_is_rejected(self) -> None:
        dated = (
            "# 🗓 2026-12-09 21:00 · 复习\n\n"
            "## 🧪 本轮习题\n\n"
            f"- 同类错见 [[{TARGET_ID}|the earlier one]]\n"
        )
        text = note_text(dated_block=dated)
        self.assertIn("日期区块不写链接", self.messages(text))

    def test_malformed_links_are_rejected(self) -> None:
        for raw in (
            "[[errors:Foo-Bar|x]]",
            "[[ errors:a-little-bit-earlier-comparative |x]]",
            "[[errors:a-b]]",
            "[[errors:a-b|]]",
        ):
            with self.subTest(raw=raw):
                self.assertIn("双链要写成", self.messages(note_text(f"- 同类错见 {raw}")))

    def test_link_label_repeating_the_word_before_it_is_rejected(self) -> None:
        """显示文字把左边已有的词又包了一遍：渲染成 `at at breakfast`，同一个词出现两次。"""
        text = note_text(f"- I was reading it at [[{TARGET_ID}|at breakfast]]")
        self.assertIn("把前一个词又写了一遍", self.messages(text))

    def test_link_label_not_repeating_the_word_before_it_passes(self) -> None:
        text = note_text(f"- I was reading it [[{TARGET_ID}|at breakfast]]")
        self.assertEqual([issue["message"] for issue in self.check(text)], [])

    def test_word_in_the_previous_table_cell_is_not_a_repeat(self) -> None:
        """表格里前一格也写着 at：两格之间有竖线，读者看到的是两段，不算重复。"""
        text = note_text(f"| 时间点 | at |\n| 例句 | [[{TARGET_ID}\\|at breakfast]] |")
        self.assertEqual([issue["message"] for issue in self.check(text)], [])

    def test_without_record_store_only_placement_rules_apply(self) -> None:
        notes = self.root / NOTES_DIR
        (notes / "errors" / OWN_NOTE).unlink(missing_ok=True)
        for store in ("learning-records", "mastered-learning-records"):
            target = self.root / store
            if target.is_dir():
                for item in target.iterdir():
                    item.unlink()
                target.rmdir()
        text = note_text("- 同类错见 [[errors:never-recorded|同类错]]")
        self.assertEqual([issue["message"] for issue in self.check(text)], [])

    def test_bare_id_with_note_is_flagged_for_link(self) -> None:
        """目标已有笔记：裸 ID 应当写成双链。"""
        text = note_text(f"- 同类错见 {TARGET_ID}")
        path = self.root / NOTES_DIR / "errors" / OWN_NOTE
        path.write_text(text, encoding="utf-8")
        advisories = check_note.link_advisories(path)
        self.assertEqual([item["metric"] for item in advisories], ["跨笔记引用"])
        self.assertIn(f"[[{TARGET_ID}|原文]]", advisories[0]["message"])

    def test_bare_id_without_note_is_flagged_for_removal(self) -> None:
        """目标没有笔记：连裸 ID 都不该留，提示删掉。"""
        text = note_text(f"- 同类错见 {BARE_ONLY_ID}")
        path = self.root / NOTES_DIR / "errors" / OWN_NOTE
        path.write_text(text, encoding="utf-8")
        advisories = check_note.link_advisories(path)
        self.assertEqual([item["value"] for item in advisories], [BARE_ONLY_ID])
        self.assertIn("删掉", advisories[0]["message"])

    def test_own_record_id_in_basic_table_is_not_an_advisory(self) -> None:
        text = note_text("")
        path = self.root / NOTES_DIR / "errors" / OWN_NOTE
        path.write_text(text, encoding="utf-8")
        self.assertEqual(check_note.link_advisories(path), [])

    def test_link_report_counts_edges(self) -> None:
        path = self.root / NOTES_DIR / "errors" / OWN_NOTE
        path.write_text(note_text(f"- 同类错见 [[{TARGET_ID}|the earlier one]]"), encoding="utf-8")
        report = check_note.link_report(self.root)
        self.assertEqual(report["count"], 1)
        self.assertEqual(report["links"], [f"{OWN_ID} → {TARGET_ID}"])
        self.assertEqual(report["bare_ids"], 0)

    def test_empty_record_store_makes_every_link_dangling(self) -> None:
        for item in (self.root / "learning-records").iterdir():
            item.unlink()
        text = note_text(f"- 同类错见 [[{TARGET_ID}|the earlier one]]")
        self.assertIn("指向不存在的记录", self.messages(text))

    def test_record_ids_see_records_added_later_in_the_same_process(self) -> None:
        before = check_note.record_ids(self.root)
        self.write_records({"errors.json": [OWN_ID, TARGET_ID, BARE_ONLY_ID, "errors:added-later"]})
        self.assertIn("errors:added-later", check_note.record_ids(self.root))
        self.assertEqual(len(before), 3)


class _DisplayAdvisoryFixture(unittest.TestCase):
    """两档显示范围检查共用的夹具：一篇目标笔记 + 一篇写引用的笔记。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.notes = self.root / NOTES_DIR / "phrases"
        self.notes.mkdir(parents=True)
        (self.root / "learning-records").mkdir(parents=True)
        body = {
            "schema_version": 1,
            "revision": 1,
            "category": "phrases",
            "records": {
                "phrases:hardly-when": {"id": "phrases:hardly-when"},
                "phrases:the-moment-clause": {"id": "phrases:the-moment-clause"},
            },
        }
        (self.root / "learning-records" / "phrases.json").write_text(
            json.dumps(body), encoding="utf-8"
        )
        self.set_target_title("phrases:hardly-when", "hardly / scarcely / barely … when 表示刚一……就……")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def set_target_title(self, identifier: str, title: str) -> None:
        name = identifier.split(":", 1)[1]
        (self.notes / f"phrases-{name}.md").write_text(
            "## 📋 基础信息\n\n"
            '<table style="border-collapse:collapse;width:auto">\n'
            f"<tr><td>记录 ID / 试卷 ID</td><td>{identifier}</td></tr>\n"
            f"<tr><td>目标知识点</td><td>{title}</td></tr>\n"
            "</table>\n\n"
            "## 📘 讲解\n\n"
            "📌 **核心含义**：\n"
            "- 表示「刚一……就……」\n",
            encoding="utf-8",
        )

    def advisories(self, line: str) -> list[dict]:
        own = self.notes / "phrases-own.md"
        own.write_text(
            "## 📋 基础信息\n\n"
            '<table style="border-collapse:collapse;width:auto">\n'
            "<tr><td>记录 ID / 试卷 ID</td><td>phrases:own</td></tr>\n"
            "<tr><td>目标知识点</td><td>own</td></tr>\n"
            "</table>\n\n"
            "## 📘 讲解\n\n"
            "📌 **核心含义**：\n"
            f"{line}\n",
            encoding="utf-8",
        )
        return [item for item in check_note.advisories(own) if item.get("metric") == "跨笔记引用"]

class SplitDisplayAdvisoryTest(_DisplayAdvisoryFixture):
    """目标笔记扩大讲解范围后，引用处只链了一半、另一半挂在链接外，要报出来。"""

    def test_member_left_outside_the_link_is_reported(self) -> None:
        items = self.advisories(
            "| [[phrases:hardly-when|hardly / scarcely ... when]] / barely ... when ... | when |"
        )
        self.assertTrue(any("显示范围被切开" in item["message"] for item in items))

    def test_tail_belonging_to_another_record_is_left_alone(self) -> None:
        self.set_target_title("phrases:the-moment-clause", "the moment + 从句：一……就……")
        items = self.advisories(
            "| [[phrases:the-moment-clause|the moment]] / the instant + 从句 | 不倒装 |"
        )
        self.assertFalse(any("显示范围被切开" in item["message"] for item in items))


class DisplayScopeAdvisoryTest(_DisplayAdvisoryFixture):
    """显示文字反过来替目标笔记把范围写大：链接里出现目标没讲过的成员，要报出来。"""

    def test_member_the_target_never_explained_is_reported(self) -> None:
        self.set_target_title("phrases:the-moment-clause", "the moment + 从句：一……就……")
        items = self.advisories(
            "| [[phrases:the-moment-clause|the moment / the instant + 从句]] | 不倒装 |"
        )
        self.assertTrue(any("覆盖过宽" in item["message"] for item in items))

    def test_display_text_inside_the_target_scope_is_left_alone(self) -> None:
        items = self.advisories(
            "| [[phrases:hardly-when|hardly / scarcely / barely ... when ...]] | 倒装 |"
        )
        self.assertFalse(any("覆盖过宽" in item["message"] for item in items))

    def test_target_without_english_members_is_not_judged(self) -> None:
        """目标标题没有可比对的英文成员时无法判断，不报（例如只讲 go off 这类两三个字母的短语）。"""
        self.set_target_title("phrases:the-moment-clause", "一……就……")
        items = self.advisories(
            "| [[phrases:the-moment-clause|the moment / the instant]] | 不倒装 |"
        )
        self.assertFalse(any("覆盖过宽" in item["message"] for item in items))


if __name__ == "__main__":
    unittest.main()