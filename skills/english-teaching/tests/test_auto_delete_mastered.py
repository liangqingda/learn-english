"""已掌握记录连续三次 10 分自动删除记录与笔记（含入档那一次满分）。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from learning_records_tool.models import empty_database  # noqa: E402
from learning_records_tool.round_flow import finish_round  # noqa: E402
from learning_records_tool.service import RecordService  # noqa: E402
from learning_records_tool.store import RecordStore  # noqa: E402


def payload(category: str, key: str) -> dict[str, object]:
    return {
        "category": category,
        "key": key,
        "title": f"{category} {key}",
        "explanation": f"Explanation for {key}",
        "source": f"Source for {key}",
        "example": f"Example for {key}",
        "tags": ["core"],
    }


class MasteredAutoDeleteTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name)
        self.store = RecordStore(self.root)
        self.store.initialize(empty_database())
        self.records = RecordService(self.store)

    def mark_mastered(self, identifier: str) -> None:
        """累计第 3 次 10 分进入 mastered（与既有掌握口径一致）；入档分计入连击。"""
        category, key = identifier.split(":", 1)
        self.records.upsert(payload(category, key))
        for _ in range(3):
            self.records.complete_review(identifier, 10)
        self.assertEqual(self.records.records()[identifier]["status"], "mastered")
        self.assertEqual(
            self.records.records()[identifier]["mastered_ten_streak"], 1
        )

    def write_note(self, category: str, key: str) -> Path:
        path = self.root / "notes" / category / f"{category}-{key}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("## 基础信息\n\n## 讲解\n", encoding="utf-8")
        return path

    def set_streak_in_mastered_file(self, category: str, identifier: str, streak: int) -> None:
        """把已掌握文件里的连击计数改成旧口径的值，模拟迁移前的存量数据。"""
        path = self.store.mastered_category_path(category)
        document = json.loads(path.read_text(encoding="utf-8"))
        records = document if isinstance(document, list) else document["records"]
        for record in records:
            if record["id"] == identifier:
                record["mastered_ten_streak"] = streak
        path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")

    def test_three_consecutive_tens_delete_the_record_but_keep_the_note(self) -> None:
        self.mark_mastered("usage:polite-request")
        note = self.write_note("usage", "polite-request")

        first = self.records.complete_review("usage:polite-request", 10)
        second = self.records.complete_review("usage:polite-request", 10)

        self.assertFalse(first["deleted"])
        self.assertEqual(first["mastered_ten_streak"], 2)
        self.assertTrue(second["deleted"])
        self.assertEqual(
            second["deleted_record"],
            {
                "id": "usage:polite-request",
                "category": "usage",
                "key": "polite-request",
                "title": "usage polite-request",
                "ten_streak": 3,
                "file": "mastered-learning-records/usage.json",
            },
        )
        # 只删记录：笔记 md 原样保留，之后仍可按路径练习这个知识点
        self.assertTrue(note.exists())
        self.assertNotIn("note", second)
        self.assertNotIn("note_error", second)
        self.assertNotIn("usage:polite-request", self.records.records())
        self.assertEqual(self.records.summary()["totals"]["mastered"], 0)

    def test_auto_delete_also_restores_the_links_pointing_at_it(self) -> None:
        """记录没了，别处指向它的双链也点空了：自动删除同样要走引用收尾。"""
        self.mark_mastered("usage:polite-request")
        self.write_note("usage", "polite-request")
        self.records.complete_review("usage:polite-request", 10)

        with mock.patch(
            "learning_records_tool.notes.cleanup_links",
            return_value={"ok": True, "changed": True, "removed": 1},
        ) as cleanup:
            second = self.records.complete_review("usage:polite-request", 10)

        self.assertTrue(second["deleted"])
        cleanup.assert_called_once_with(self.store.repo_root, ["usage:polite-request"])
        self.assertEqual(second["link_cleanup"]["removed"], 1)

    def test_a_review_that_deletes_nothing_reports_no_link_cleanup(self) -> None:
        self.mark_mastered("usage:polite-request")

        with mock.patch("learning_records_tool.notes.cleanup_links") as cleanup:
            result = self.records.complete_review("usage:polite-request", 10)

        self.assertFalse(result["deleted"])
        cleanup.assert_not_called()
        self.assertNotIn("link_cleanup", result)

    def test_a_lower_score_resets_the_streak(self) -> None:
        self.mark_mastered("usage:polite-request")

        self.records.complete_review("usage:polite-request", 10)
        reset = self.records.complete_review("usage:polite-request", 9)
        self.assertEqual(reset["mastered_ten_streak"], 0)
        self.assertEqual(reset["status"], "familiar")
        # 掉出 mastered 后计数不再携带，重新掌握要重新连击
        self.assertNotIn("mastered_ten_streak", self.records.records()["usage:polite-request"])

        self.records.complete_review("usage:polite-request", 10)
        self.records.complete_review("usage:polite-request", 10)
        self.assertIn("usage:polite-request", self.records.records())

    def test_the_streak_survives_the_slim_rewrite(self) -> None:
        self.mark_mastered("usage:polite-request")
        self.records.complete_review("usage:polite-request", 10)
        # 另一次写入会把 mastered 文件整份重写成精简形态，计数必须还在
        self.records.upsert(payload("grammar", "another-point"))

        self.assertEqual(
            self.records.records()["usage:polite-request"]["mastered_ten_streak"], 2
        )
        final = self.records.complete_review("usage:polite-request", 10)
        self.assertTrue(final["deleted"])

    def test_the_entry_score_counts_as_the_first_streak(self) -> None:
        self.mark_mastered("usage:polite-request")

        result = self.records.complete_review("usage:polite-request", 10)
        self.assertEqual(result["mastered_ten_streak"], 2)
        self.assertFalse(result["deleted"])

    def test_backfill_credits_the_entry_ten_to_legacy_zero_streak_records(self) -> None:
        self.mark_mastered("usage:polite-request")
        self.set_streak_in_mastered_file("usage", "usage:polite-request", 0)

        dry = self.records.backfill_mastered_streak(dry_run=True)
        self.assertEqual(dry["change_count"], 1)
        self.assertEqual(
            self.records.records()["usage:polite-request"]["mastered_ten_streak"], 0
        )

        applied = self.records.backfill_mastered_streak(dry_run=False)
        self.assertEqual(applied["change_count"], 1)
        self.assertEqual(
            applied["changes"],
            [
                {
                    "id": "usage:polite-request",
                    "category": "usage",
                    "file": "mastered-learning-records/usage.json",
                    "mastered_ten_streak": 1,
                }
            ],
        )
        self.assertEqual(
            self.records.records()["usage:polite-request"]["mastered_ten_streak"], 1
        )

        # 幂等：补过的记录计数是 1，再跑一次不会再加
        again = self.records.backfill_mastered_streak(dry_run=False)
        self.assertEqual(again["change_count"], 0)
        self.assertEqual(
            self.records.records()["usage:polite-request"]["mastered_ten_streak"], 1
        )

    def test_backfill_leaves_a_legacy_nonzero_streak_untouched(self) -> None:
        self.mark_mastered("usage:polite-request")
        self.set_streak_in_mastered_file("usage", "usage:polite-request", 2)

        result = self.records.backfill_mastered_streak(dry_run=False)
        self.assertEqual(result["change_count"], 0)
        self.assertEqual(
            self.records.records()["usage:polite-request"]["mastered_ten_streak"], 2
        )

    def test_backfill_never_touches_records_outside_mastered(self) -> None:
        self.records.upsert(payload("usage", "fresh"))

        result = self.records.backfill_mastered_streak(dry_run=False)
        self.assertEqual(result["change_count"], 0)
        self.assertNotIn("mastered_ten_streak", self.records.records()["usage:fresh"])

    def test_the_note_is_left_untouched_whether_it_exists_or_not(self) -> None:
        """删记录不看笔记：没有笔记就什么都不动，有笔记也不动它。"""
        self.mark_mastered("usage:polite-request")

        existing = self.write_note("usage", "polite-request")
        before = existing.read_text(encoding="utf-8")
        result = None
        for _ in range(2):
            result = self.records.complete_review("usage:polite-request", 10)

        self.assertTrue(result["deleted"])
        self.assertEqual(existing.read_text(encoding="utf-8"), before)
        self.assertNotIn("note", result)

    def test_a_learning_record_is_never_auto_deleted(self) -> None:
        self.records.upsert(payload("usage", "fresh"))
        first = self.records.complete_review("usage:fresh", 10)
        self.assertEqual(first["status"], "familiar")
        self.assertEqual(first["mastered_ten_streak"], 0)
        self.assertFalse(first["deleted"])

    def test_review_round_keeps_the_note_file_when_the_record_was_deleted(self) -> None:
        self.mark_mastered("usage:polite-request")
        note = self.write_note("usage", "polite-request")
        self.records.complete_review("usage:polite-request", 10)

        result = finish_round(
            {
                "review": {"id": "usage:polite-request", "score": 10},
                "note": {
                    "file": "notes/usage/usage-polite-request.md",
                    "date": "2026-11-17",
                    "time": "21:30",
                    "kind": "复习",
                    "body": "## 本轮习题\n\n<table></table>",
                    "explain": {"content": "## 讲解\n\n内容"},
                },
            },
            self.records,
            self.root,
        )

        self.assertTrue(result["ok"])
        self.assertTrue(result["review"]["deleted"])
        self.assertEqual(result["note_skipped"]["reason"], "record-auto-deleted")
        self.assertNotIn("note", result)
        # 笔记 md 保留在原处：记录没了，这篇仍可按路径当练习素材用
        self.assertTrue(note.exists())


if __name__ == "__main__":
    unittest.main()
