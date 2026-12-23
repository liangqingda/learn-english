"""提法扫描：标题 `：` 前的英文整段就是提法，命中按小节聚合。

单词门槛（5 个字母）会把 a dash of、a little bit、go off 这类短词短语整批漏掉，
而漏掉时不报错；所以两词以上的表达直接取标题原文，再用「按小节聚合」把候选压回可判断的规模。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from check_note import mention_token_advisories  # noqa: E402
from note_store import NOTES_DIR_NAME, NoteStore  # noqa: E402

OWN_ID = "phrases:a-dash-of-liquid-seasoning"
OWN_NOTE = "phrases-a-dash-of-liquid-seasoning.md"
OTHER_ID = "phrases:a-pinch-of"
OTHER_NOTE = "phrases-a-pinch-of.md"
OWN_TITLE = "a dash of：加一点点（调料、颜色、幽默都算）"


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

    def write_own(self, title: str = OWN_TITLE) -> None:
        self.write(
            OWN_NOTE,
            note_text(OWN_ID, title, "📌 **核心含义**：\n- 随手加进去的一点点"),
        )

    def write_other(self, body: str, title: str = "a pinch of：手指捏起的一小撮") -> None:
        self.write(OTHER_NOTE, note_text(OTHER_ID, title, body))

    def audit(self, name: str = OWN_NOTE) -> dict:
        return self.store.mention_audit(f"{NOTES_DIR_NAME}/phrases/{name}")

    def test_short_core_word_is_reached_through_the_phrase(self) -> None:
        self.write_own()
        self.write_other(
            "🥊 **近义辨析**：\n\n| 说法 | 分量 |\n|---|---|\n| a dash of | 约 1/8 茶匙 |\n"
        )
        result = self.audit()
        self.assertIn("a dash of", result["tokens"])
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["candidates"][0]["token"], "a dash of")
        self.assertEqual(result["candidates"][0]["file"], f"{NOTES_DIR_NAME}/phrases/{OTHER_NOTE}")

    def test_phrase_made_of_short_words_is_scanned_too(self) -> None:
        self.write_own("a little bit：一点点")
        self.write_other("- Add a little bit of sugar.（加一点点糖）")
        result = self.audit()
        self.assertIn("a little bit", result["tokens"])
        self.assertEqual(result["count"], 1)

    def test_two_letter_phrase_is_scanned_and_curly_apostrophe_matches(self) -> None:
        self.write_own("go off：响起、爆炸")
        self.write_other("- It might go off at any minute.（它随时可能响）")
        self.assertEqual(self.audit()["count"], 1)

        self.write_own("can't stand：受不了")
        self.write_other("- I can’t stand the noise.（我受不了这噪音）")
        self.assertEqual(self.audit()["count"], 1)

    def test_matches_in_one_section_collapse_into_one_candidate(self) -> None:
        self.write_own()
        self.write_other(
            "📌 **核心含义**：\n"
            "- a dash of 指液体调料的少量\n"
            "- a dash of 也接抽象名词\n"
            "- Add a dash of vinegar.（倒一点醋）\n"
        )
        result = self.audit()
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["hits"], 3)
        self.assertEqual(len(result["candidates"][0]["lines"]), 3)

    def test_section_that_already_links_the_record_is_skipped(self) -> None:
        self.write_own()
        self.write_other(f"🥊 **近义辨析**：\n- [[{OWN_ID}|a dash of]] 指液体调料\n- a dash of 也接抽象名词")
        self.assertEqual(self.audit()["count"], 0)

    def test_bare_mention_on_a_line_that_links_another_record_is_reported(self) -> None:
        """同一行链了 pull out、又裸提 pull in：跳掉整行就等于永远看不见那一半。"""
        self.write_own()
        self.write_other("- [[phrases:go-off|go off]] 响起；也说 a dash of 醋")
        result = self.audit()
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["candidates"][0]["token"], "a dash of")

    def test_section_heading_alone_is_not_a_mention(self) -> None:
        """`## 扩展「a little bit …」` 里的表达是这一节的标签，不是正文里的裸提。"""
        self.write_minutes_own()
        self.write(
            OTHER_NOTE,
            note_text(OTHER_ID, "a pinch of：手指捏起的一小撮", "- 手指捏起的一小撮")
            + "\n## 📚 扩展「in a matter of minutes 相关搭配」\n\n- 只是标签\n",
        )
        self.assertEqual(self.audit("phrases-a-matter-of-minutes.md")["count"], 0)

    def test_quoted_dialogue_block_is_skipped(self) -> None:
        self.write_own()
        self.write_other(
            "📖 **故事**：\n\n<details>\n<summary>故事原文 · 厨房里</summary>\n\n"
            "She tipped a dash of vinegar into the spoon.\n\n</details>\n"
        )
        self.assertEqual(self.audit()["count"], 0)

    def write_minutes_own(self) -> None:
        self.write(
            "phrases-a-matter-of-minutes.md",
            note_text(
                "phrases:a-matter-of-minutes",
                "in a matter of minutes：短短几分钟之内",
                "📌 **核心含义**：\n- 几分钟之内就办完",
            ),
        )

    def test_section_starting_with_a_shared_word_is_still_reported_as_phrase(self) -> None:
        """一节里先出现的是共用词、后出现整条表达时，候选要按整条表达报，不能停在噪声词上。

        只看第一处命中的话，读到的是「ten minutes late」这种同形词，真正写着
        in a matter of minutes 的那几行就被样例挡在后面，落判时被当成噪声放过。
        """
        self.write_minutes_own()
        self.write_other(
            "| 飞机 | touch down | The plane landed ten minutes late. |\n"
            "| 票 | sell out | The tickets sold out in a matter of minutes. |\n"
        )
        result = self.audit("phrases-a-matter-of-minutes.md")
        candidate = result["candidates"][0]
        self.assertEqual(candidate["token"], "in a matter of minutes")
        self.assertEqual(candidate["strength"], "phrase")
        self.assertEqual(candidate["hits"], 2)
        self.assertIn("sold out in a matter of minutes", candidate["text"])

    def test_shared_word_only_is_reported_as_word(self) -> None:
        self.write_minutes_own()
        self.write_other("- The plane landed ten minutes late.（飞机晚了十分钟落地）")
        candidate = self.audit("phrases-a-matter-of-minutes.md")["candidates"][0]
        self.assertEqual(candidate["token"], "minutes")
        self.assertEqual(candidate["strength"], "word")
        self.assertEqual(candidate["phrase_hits"], 0)


class OutboundMentionAuditTest(unittest.TestCase):
    """反方向：新写的讲解提到同族表达时，必须有人把「本篇漏链」报出来。

    只扫「别的笔记提到本记录」那一侧时，新笔记里写下的 a dash of、a pinch of
    永远没有命令会检查，漏链只能是静默失败。
    """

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

    def write_own(self, body: str) -> None:
        self.write(OWN_NOTE, note_text(OWN_ID, OWN_TITLE, body))

    def write_other(self, body: str = "- 手指捏起的一小撮") -> None:
        self.write(OTHER_NOTE, note_text(OTHER_ID, "a pinch of：手指捏起的一小撮", body))

    def audit(self) -> dict:
        return self.store.outbound_mentions(f"{NOTES_DIR_NAME}/phrases/{OWN_NOTE}")

    def test_bare_mention_of_another_record_is_reported(self) -> None:
        self.write_other()
        self.write_own("🥊 **近义辨析**：\n- a pinch of 是手指捏起的干粉")
        result = self.audit()
        self.assertEqual(result["direction"], "outbound")
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["candidates"][0]["id"], OTHER_ID)
        self.assertEqual(result["candidates"][0]["token"], "a pinch of")

    def test_linked_mention_is_not_reported(self) -> None:
        self.write_other()
        self.write_own(f"🥊 **近义辨析**：\n- [[{OTHER_ID}|a pinch of]] 是手指捏起的干粉")
        self.assertEqual(self.audit()["count"], 0)

    def test_section_linking_one_record_still_scans_the_others(self) -> None:
        """一节里链过 a dash of 之后又裸提 a pinch of，仍要报出来。"""
        self.write_other()
        self.write(
            "phrases-a-dash-of-liquid-seasoning.md",
            note_text("phrases:a-dash-of-liquid-seasoning", OWN_TITLE, "- 一点点"),
        )
        self.write_own(
            "🥊 **近义辨析**：\n"
            "- [[phrases:a-dash-of-liquid-seasoning|a dash of]] 指液体调料\n"
            "- a pinch of 是手指捏起的干粉"
        )
        result = self.audit()
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["candidates"][0]["id"], OTHER_ID)

    def test_outbound_mention_on_a_line_that_links_another_record_is_reported(self) -> None:
        """对照表里一行链一个、裸提另一个，反方向同样要报出来。"""
        self.write_other()
        self.write_own(
            "🥊 **近义辨析**：\n"
            "- [[phrases:go-off|go off]] 响起；a pinch of 是手指捏起的干粉"
        )
        result = self.audit()
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["candidates"][0]["id"], OTHER_ID)

    def test_own_heading_and_dialogue_blocks_are_skipped(self) -> None:
        self.write_other()
        self.write_own(
            "📖 **故事**：\n\n<details>\n<summary>故事原文 · 厨房里</summary>\n\n"
            "She took a pinch of salt.\n\n</details>\n"
        )
        self.assertEqual(self.audit()["count"], 0)

    def test_note_without_other_notes_reports_nothing(self) -> None:
        self.write_own("- a pinch of 是手指捏起的干粉")
        self.assertEqual(self.audit()["count"], 0)


class MentionTokenAdvisoryTest(unittest.TestCase):
    def test_english_title_has_scan_terms(self) -> None:
        self.assertEqual(mention_token_advisories(note_text(OWN_ID, OWN_TITLE, "- 一点点")), [])

    def test_chinese_only_title_reports_empty_scan_terms(self) -> None:
        notes = mention_token_advisories(note_text("phrases:go-off", "响起、爆炸", "- 响起来"))
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["metric"], "扫描提法")


if __name__ == "__main__":
    unittest.main()