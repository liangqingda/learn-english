from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock


SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from learning_records_tool.models import RecordError, empty_database  # noqa: E402
from learning_records_tool.menu import build_menu  # noqa: E402
from learning_records_tool.papers import CET_ANSWER_KEYS, CET_FORMAT, PaperService  # noqa: E402
from learning_records_tool.service import RecordService  # noqa: E402
from learning_records_tool.store import RecordStore  # noqa: E402


SCRIPT = SCRIPT_DIR / "learning_records.py"


def payload(category: str, key: str) -> dict[str, object]:
    return {
        "category": category,
        "key": key,
        "title": f"{category} {key}",
        "explanation": f"Explanation for {key}",
        "source": f"Source for {key}",
        "example": f"Example for {key}",
        "tags": ["core", "review"],
    }


def distinct_payload(category: str, key: str, title: str) -> dict[str, object]:
    item = payload(category, key)
    item["title"] = title
    item["explanation"] = f"{title} 的专项说明，重点不同于其他测试记录。"
    item["source"] = f"Source sentence about {title}."
    item["example"] = f"Example sentence about {title}."
    return item


def mark_mastered(service: RecordService, identifier: str) -> dict[str, object]:
    service.complete_review(identifier, 10)
    service.complete_review(identifier, 10)
    return service.complete_review(identifier, 10)


def read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def paper_payload(
    source_id: str, *, exam_type: str = "cet4", theme: str = "校园与成长"
) -> dict[str, object]:
    def questions(first: int) -> list[dict[str, object]]:
        return [
            {
                "number": number,
                "prompt": f"Question {number}",
                "choices": ["A", "B", "C", "D"],
                "answer": "A",
                "explanation": f"Explanation for Question {number}.",
            }
            for number in range(first, first + 10)
        ]

    return {
        "exam_type": exam_type,
        "exam_name": "CET-4" if exam_type == "cet4" else "CET-6",
        "format_id": CET_FORMAT,
        "theme": theme,
        "source_record_ids": [source_id],
        "sections": {
            "writing": {
                "directions": "Write an essay.",
                "prompt": "Discuss effective learning habits.",
                "word_requirement": "120-180 words",
                "reference_answer": "A reference essay.",
            },
            "listening": {"omitted": True, "question_slots": 25},
            "reading": {
                "section_a": {
                    "directions": "Choose words.",
                    "passage": "Section A passage.",
                    "questions": questions(26),
                },
                "section_b": {
                    "directions": "Match paragraphs.",
                    "passage": "Section B passage.",
                    "questions": questions(36),
                },
                "section_c": {
                    "directions": "Read carefully.",
                    "passage": "Section C passage.",
                    "questions": questions(46),
                },
            },
            "translation": {
                "directions": "Translate the paragraph.",
                "source_text": "这是一段翻译材料。",
                "reference_answer": "This is a translation passage.",
            },
        },
        "answer_keys": list(CET_ANSWER_KEYS),
        "objective_items": {
            str(number): {
                "answer": "A",
                "points": 0.5 if number <= 35 else 1.0 if number <= 45 else 2.0,
            }
            for number in range(26, 56)
        },
        "subjective_components": {
            "writing": {"max_score": 15.0},
            "translation": {"max_score": 15.0},
        },
        "grading_scheme": {
            "raw_max_score": 65.0,
            "reported_max_score": 710.0,
            "pass_score": 425.0,
            "conversion": "linear",
            "precision": 2,
            "rounding_step": None,
            "score_unit": "分",
            "score_note": "无听力模拟折算分，不是官方成绩。",
        },
        "record_map": {key: [source_id] for key in CET_ANSWER_KEYS},
    }


def ielts_paper_payload(source_id: str) -> dict[str, object]:
    return {
        "exam_type": "ielts",
        "exam_name": "IELTS",
        "format_id": "ielts-writing-speaking-v1",
        "theme": "Education and Technology",
        "source_record_ids": [source_id],
        "sections": {
            "writing": {"prompt": "Discuss technology in education."},
            "speaking": {"prompt": "Describe a useful learning tool."},
        },
        "answer_keys": ["writing", "speaking"],
        "objective_items": {},
        "subjective_components": {
            "writing": {"max_score": 9.0},
            "speaking": {"max_score": 9.0},
        },
        "grading_scheme": {
            "raw_max_score": 18.0,
            "reported_max_score": 9.0,
            "pass_score": 6.5,
            "conversion": "linear",
            "precision": 1,
            "rounding_step": 0.5,
            "score_unit": "Band",
            "score_note": "IELTS 风格练习分，以本卷配置的目标 Band 判定。",
        },
        "record_map": {
            "writing": [source_id],
            "speaking": [source_id],
        },
    }


class LearningRecordsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name)
        self.store = RecordStore(self.root)
        self.store.initialize(empty_database())
        self.service = RecordService(self.store)

    def test_correct_text_keeps_every_non_editorial_field(self):
        first = self.service.upsert(payload("phrases", "ask-for-help"))["id"]
        second = self.service.upsert(payload("grammar", "question-mark"))["id"]
        self.service.complete_review(first, 8)
        mark_mastered(self.service, second)
        before = self.service.records()
        edits = {first: {"title": "请求帮助", "explanation": "提出请求。"}, second: {"explanation": "直接问句。"}}
        self.assertEqual(set(self.service.correct_text(edits)["changed"]), set(edits))
        for key, fields in edits.items():
            before[key].update(fields)
        # The compact mastered format derives source from explanation on load.
        before[second]["source"] = edits[second]["explanation"]
        self.assertEqual(self.service.records(), before)
        self.assertEqual(self.service.correct_text(edits)["changed"], {})

    def test_correct_text_rejects_entire_bad_batch(self):
        key = self.service.upsert(payload("phrases", "ask-for-help"))["id"]
        previous = self.service.records()
        for edits in ({}, {key: {"title": " "}}, {key: {"source": "new"}},
                      {key: {"explanation": "would change"}, "missing": {"title": "no"}}):
            with self.assertRaises(RecordError):
                self.service.correct_text(edits)
            self.assertEqual(self.service.records(), previous)

    def test_retitle_changes_only_the_title(self) -> None:
        """标题能改，状态、复习次数与逐次历史一律不动。"""
        created = self.service.upsert(payload("phrases", "the-moment-clause"))
        self.service.complete_review(created["id"], 8)

        result = self.service.retitle(
            created["id"], "the moment / the instant + 从句：一……就……"
        )

        self.assertTrue(result["changed"])
        self.assertEqual(result["previous_title"], "phrases the-moment-clause")
        record = self.service.records()[created["id"]]
        self.assertEqual(record["title"], "the moment / the instant + 从句：一……就……")
        self.assertEqual(record["review_count"], 1)
        self.assertEqual(len(record["review_history"]), 1)
        self.assertEqual(record["mastery_score"], 8.0)

    def test_retitle_keeps_a_mastered_record_in_the_mastered_files(self) -> None:
        created = self.service.upsert(payload("phrases", "mastered-then-retitled"))
        mark_mastered(self.service, created["id"])

        result = self.service.retitle(created["id"], "改过标题的已掌握记录")

        self.assertEqual(result["status"], "mastered")
        self.assertEqual(result["file"], "mastered-learning-records/phrases.json")

    def test_retitle_rejects_an_empty_title(self) -> None:
        created = self.service.upsert(payload("phrases", "blank-title"))
        with self.assertRaises(RecordError):
            self.service.retitle(created["id"], "   ")

    def test_recategorize_moves_a_record_and_keeps_its_history(self) -> None:
        created = self.service.upsert(payload("usage", "while-for-duration"))
        self.service.complete_review(created["id"], 7)

        moved = self.service.recategorize(created["id"], "grammar")

        self.assertEqual(moved["id"], "grammar:while-for-duration")
        self.assertEqual(moved["previous_id"], "usage:while-for-duration")
        self.assertEqual(moved["review_count"], 1)
        records = self.service.records()
        self.assertNotIn("usage:while-for-duration", records)
        grammar_record = records["grammar:while-for-duration"]
        self.assertEqual(grammar_record["category"], "grammar")
        self.assertEqual(len(grammar_record["review_history"]), 1)
        self.assertEqual(grammar_record["mastery_score"], 7.0)

    def test_recategorize_keeps_a_mastered_record_in_the_mastered_files(self) -> None:
        created = self.service.upsert(payload("usage", "mastered-then-moved"))
        mark_mastered(self.service, created["id"])

        moved = self.service.recategorize(created["id"], "phrases")

        self.assertEqual(moved["status"], "mastered")
        self.assertEqual(moved["file"], "mastered-learning-records/phrases.json")

    def test_recategorize_refuses_an_occupied_target_id(self) -> None:
        self.service.upsert(payload("usage", "shared-key"))
        self.service.upsert(payload("grammar", "shared-key"))

        with self.assertRaises(RecordError):
            self.service.recategorize("usage:shared-key", "grammar")

    def test_recategorize_refuses_while_a_note_file_exists(self) -> None:
        self.service.upsert(payload("usage", "note-bound-record"))
        note_path = self.store.repo_root / "notes" / "usage" / "usage-note-bound-record.md"
        note_path.parent.mkdir(parents=True, exist_ok=True)
        note_path.write_text("记录 ID usage:note-bound-record\n", encoding="utf-8")

        with self.assertRaises(RecordError):
            self.service.recategorize("usage:note-bound-record", "phrases")

        self.assertIn("usage:note-bound-record", self.service.records())

    def test_recategorize_refuses_while_a_mastered_note_exists(self) -> None:
        """归档只是挪了位置：笔记还在，改分类前同样要先处理它。"""
        self.service.upsert(payload("usage", "mastered-note-record"))
        note_path = (
            self.store.repo_root
            / "notes"
            / "archived"
            / "usage-mastered-note-record.md"
        )
        note_path.parent.mkdir(parents=True, exist_ok=True)
        note_path.write_text("记录 ID usage:mastered-note-record\n", encoding="utf-8")

        with self.assertRaises(RecordError):
            self.service.recategorize("usage:mastered-note-record", "phrases")

    def test_review_errors_follow_their_declared_knowledge_category(self) -> None:
        self.service.upsert(payload("grammar", "present-perfect-review-target"))
        spelling = payload("vocabulary", "receive-spelling")
        spelling["category"] = "vocabulary"
        spelling["title"] = "receive 的拼写规则"
        spelling["explanation"] = "i before e except after c: receive 写作 re-ceive。"
        spelling["source"] = "I recieve your email."
        spelling["example"] = "I receive your email."
        tense = payload("grammar", "past-simple-yesterday")
        tense["title"] = "yesterday 要求一般过去时"
        tense["explanation"] = "有 yesterday 这类明确过去时间时用一般过去时。"
        tense["source"] = "I receive your email yesterday."
        tense["example"] = "I received your email yesterday."
        errors_before = self.store.category_path("errors").read_bytes()

        result = self.service.complete_review(
            "grammar:present-perfect-review-target", 6, errors=[spelling, tense]
        )

        error_ids = [entry["id"] for entry in result["errors"]]
        self.assertEqual(
            error_ids, ["vocabulary:receive-spelling", "grammar:past-simple-yesterday"]
        )
        records = self.service.records()
        self.assertEqual(records["vocabulary:receive-spelling"]["category"], "vocabulary")
        self.assertEqual(records["grammar:past-simple-yesterday"]["category"], "grammar")
        # 错题都按判型进了知识分类，errors.json 不该被顺手写出来
        self.assertEqual(self.store.category_path("errors").read_bytes(), errors_before)

    def test_review_error_without_category_stays_in_errors(self) -> None:
        self.service.upsert(payload("grammar", "review-target-with-default-error"))

        result = self.service.complete_review(
            "grammar:review-target-with-default-error",
            5,
            errors=[payload("errors", "one-off-sentence")],
        )

        self.assertEqual(result["errors"][0]["id"], "errors:one-off-sentence")
        self.assertEqual(
            self.service.records()["errors:one-off-sentence"]["category"], "errors"
        )

    def test_similar_merge_never_crosses_categories(self) -> None:
        first = payload("grammar", "sentence-needs-past-tense")
        first["title"] = "yesterday 要求一般过去时"
        first["explanation"] = "有 yesterday 这类明确过去时间时用一般过去时。"
        first["source"] = "I receive your email yesterday."
        first["example"] = "I received your email yesterday."
        self.service.upsert(first)

        # 同一句话、同样的错法，但这次声明成证据型错误：不得并进 grammar 记录
        same_sentence = {**first, "category": "errors", "key": "yesterday-past-tense-evidence"}
        created = self.service.upsert(same_sentence)

        self.assertTrue(created["created"])
        self.assertEqual(created["id"], "errors:yesterday-past-tense-evidence")
        records = self.service.records()
        self.assertEqual(len(records), 2)
        self.assertEqual(records["grammar:sentence-needs-past-tense"]["learned_count"], 1)

    def test_batch_upsert_is_atomic_and_tracks_repeated_encounters(self) -> None:
        result = self.service.batch_upsert(
            [payload("grammar", "present-perfect"), payload("phrases", "wait-for")]
        )
        self.assertEqual(result["count"], 2)
        self.assertTrue(all(item["created"] for item in result["results"]))

        repeated = self.service.upsert(payload("grammar", "present perfect"))

        self.assertFalse(repeated["created"])
        self.assertTrue(repeated["encountered"])
        self.assertEqual(repeated["learned_count"], 2)
        self.assertEqual(len(self.service.records()), 2)

    def test_transaction_does_not_rewrite_unchanged_category_files(self) -> None:
        before = {
            category: self.store.category_path(category).read_bytes()
            for category in ("phrases", "vocabulary", "usage", "errors")
        }

        self.service.upsert(payload("grammar", "category-local-revision"))

        grammar = read_json(self.store.category_path("grammar"))
        self.assertEqual(grammar["revision"], 1)
        for category, content in before.items():
            self.assertEqual(self.store.category_path(category).read_bytes(), content)

    def test_later_transaction_preserves_previously_changed_category(self) -> None:
        self.service.upsert(payload("grammar", "first-category-change"))
        grammar_before = self.store.category_path("grammar").read_bytes()

        self.service.upsert(payload("vocabulary", "second-category-change"))

        self.assertEqual(self.store.category_path("grammar").read_bytes(), grammar_before)
        vocabulary = read_json(self.store.category_path("vocabulary"))
        self.assertEqual(vocabulary["revision"], 2)

    def test_batch_preview_allows_explicit_reuse_before_writing(self) -> None:
        original = payload("errors", "back-east-direction")
        original["title"] = "back east 不能表示西行方向"
        original["explanation"] = "back east 通常指美国东部，不适合修饰从东部去西部的行程。"
        original["source"] = "She travels to Los Angeles back east every summer."
        original["example"] = "She travels west to Los Angeles every summer."
        self.service.upsert(original)
        similar = payload("errors", "back-east-geographic-direction")
        similar["title"] = "back east 的地域方向误用"
        similar["explanation"] = "back east 通常指美国东部，不能描述去美国西部的行程。"
        similar["source"] = original["source"]
        similar["example"] = original["example"]

        preview = self.service.batch_upsert([similar], dry_run=True)
        suggestion = preview["results"][0]["possible_duplicates"][0]
        self.assertEqual(suggestion["id"], "errors:back-east-direction")
        self.assertEqual(len(self.service.records()), 1)
        similar["key"] = original["key"]
        repeated = self.service.batch_upsert(
            [similar], expected_revision=preview["revision"]
        )["results"][0]

        self.assertFalse(repeated["created"])
        self.assertEqual(repeated["id"], "errors:back-east-direction")
        self.assertEqual(repeated["match_reason"], "exact-id")
        self.assertEqual(len(self.service.records()), 1)
        self.assertEqual(self.service.records()["errors:back-east-direction"]["learned_count"], 2)

    def test_enrichment_requires_explicit_id_and_preserves_existing_text(self) -> None:
        original = payload("usage", "polite-request")
        original["title"] = "polite request with could"
        original["explanation"] = "Could makes a request polite."
        original["source"] = "Could you help?"
        original["example"] = ""
        original["tags"] = ["requests"]
        self.service.upsert(original)
        richer = {**original, "key": "polite-could-request"}
        richer["explanation"] = "Could you is a conventional way to make a request sound more polite."
        richer["source"] = "Could you help me carry these boxes after the meeting?"
        richer["example"] = "Could you open the window, please?"
        richer["tags"] = ["requests", "politeness"]

        preview = self.service.batch_upsert([richer], dry_run=True)
        self.assertTrue(preview["results"][0]["created"])
        self.assertEqual(preview["results"][0]["possible_duplicates"][0]["id"], "usage:polite-request")
        richer.update(key=original["key"], supplement=True)
        result = self.service.upsert(richer)

        record = self.service.records()["usage:polite-request"]
        self.assertFalse(result["created"])
        self.assertEqual(
            set(result["enriched_fields"]), {"tags", "explanation", "example"}
        )
        self.assertEqual(record["tags"], ["politeness", "requests"])
        self.assertEqual(record["example"], richer["example"])
        self.assertEqual(record["source"], original["source"])
        self.assertEqual(record["explanation"], original["explanation"] + "\n" + richer["explanation"])
        self.assertNotIn("explanation", self.service.upsert(richer)["enriched_fields"])
        self.assertEqual(record["status"], "learning")

    def test_different_points_share_the_same_sentence(self):
        tense = dict(payload("grammar", "past"), title="一般过去时",
                     source="Yesterday she go to library.", example="Yesterday she went to the library.")
        article = dict(tense, key="article", title="特指定冠词", explanation="特指双方知道的名词。")
        result = self.service.batch_upsert([tense, article])
        self.assertEqual([r["id"] for r in result["results"]], ["grammar:past", "grammar:article"])
        self.assertEqual(self.service.records()["grammar:past"]["explanation"], tense["explanation"])
        self.assertEqual(self.service.mistake_report(), [])
        self.service.complete_review("grammar:past", 7, [tense, article])
        self.service.batch_upsert([article], origin="daily-output")
        rows = self.service.mistake_report()
        self.assertEqual(rows[0]["by_origin"], {"daily-output": 1, "review": 1})
        self.assertEqual(rows[1]["count"], 1)
        self.assertIn("error-clusters", [r["kind"] for r in self.service.menu("initial")["options"]])
        groups = self.service.error_pattern_clusters()
        self.assertEqual(set(groups["unclustered"]), {"grammar:past", "grammar:article"})
        mark_mastered(self.service, "grammar:article")
        self.assertEqual(self.service.mistake_report(), rows)

    def test_preview_validates_and_stale_revision_does_not_write(self):
        first = payload("grammar", "future")
        with self.assertRaises(RecordError):
            self.service.batch_upsert([dict(first, tags=["中文"])], dry_run=True)
        preview = self.service.batch_upsert([first], dry_run=True)
        self.service.upsert(payload("usage", "request"))
        with self.assertRaisesRegex(RecordError, "since preview"):
            self.service.batch_upsert([first], expected_revision=preview["revision"])
        self.assertNotIn("grammar:future", self.service.records())

    def test_merge_crosses_mastery_boundary_and_clears_claims(self):
        a = self.service.upsert(payload("grammar", "a"))["id"]
        b = self.service.upsert(payload("grammar", "b"))["id"]
        for key in [a, a, b]:
            self.service.complete_review(key, 10)
        self.service.next_review(record_id=b, claim_owner="test")
        result = self.service.merge_records(a, [b])
        self.assertEqual(result["status"], "mastered")
        self.assertNotIn(b, self.store.read_review_claims()["claims"])
        self.assertEqual(self.service.next_review(status="mastered")["record"]["id"], a)
        self.assertEqual(self.service.stats(30)["review_count"], 3)

    def test_claimed_retry_across_archive_and_stats_after_exit(self):
        key = self.service.upsert(payload("grammar", "ten"))["id"]
        for index in range(5):
            claim = self.service.next_review(record_id=key, claim_owner="test")["record"]["review_claim"]
            args = dict(round_id=str(index), claim_owner="test", claim_token=claim["token"])
            self.service.complete_review(key, 10, **args)
            replay = self.service.complete_review(key, 10, **args)
            self.assertTrue(replay["already_completed"])
            self.assertEqual(replay["deleted"], index == 4)
            if index < 4:
                self.assertEqual(len(self.service.history(key)["history"]), index + 1)
            self.assertEqual(self.service.stats(30)["review_count"], index + 1)
        self.assertNotIn(key, self.service.records())
        self.assertEqual(self.service.stats(30)["mastery_count"], 1)

    def test_focus_and_search(self):
        menu = self.service.menu("learn", focus="check out", grammar_explained=True)
        self.assertEqual(next(o["focus"] for o in menu["options"] if o["kind"] == "focus-story"), "check out")
        self.assertNotIn("follow-up-grammar", [o["id"] for o in menu["options"]])
        a = self.service.upsert(distinct_payload("phrases", "dish-out", "dish out"))["id"]
        b = self.service.upsert(distinct_payload("grammar", "past-rule", "使用一般过去时"))["id"]
        self.assertEqual(self.service.search("check out"), [])
        self.assertEqual(self.service.search("is"), [])
        self.assertEqual(self.service.search("一般过去时")[0]["id"], b)
        self.assertEqual(self.service.search(a)[0]["id"], a)
        self.assertEqual(self.service.search("past rule")[0]["id"], b)
        self.assertNotIn("review_history", self.service.search("out", brief=True, limit=1)[0])
        self.assertEqual(self.service.menu("review-complete", pinned_record=b)["options"][0]["focus"], "使用一般过去时")

    def test_merge_keeps_notes_and_archived_history(self):
        old = self.service.upsert(payload("grammar", "old"))["id"]
        new = self.service.upsert(payload("grammar", "new"))["id"]
        mark_mastered(self.service, old)
        note = self.root / "notes/archived/grammar-old.md"
        note.parent.mkdir(parents=True)
        note.write_text("original content", encoding="utf-8")
        report = self.service.merge_records(new, [old])
        self.assertEqual(report["retained_notes"], ["notes/archived/grammar-old.md"])
        self.assertEqual(note.read_text(), "original content")
        self.assertEqual(len(self.service.history(new)["history"]), 3)
        self.assertEqual(self.service.stats(30)["review_count"], 3)

    def test_merge_records_combines_counts_and_deletes_sources(self) -> None:
        first = payload("errors", "first-error")
        first["title"] = "will 后接动词原形"
        first["explanation"] = "情态动词 will 后面接动词原形，不能接第三人称单数形式。"
        first["source"] = "That will makes work difficult."
        first["example"] = "That will make work difficult."
        second = payload("errors", "second-error")
        second["title"] = "before 后接动名词"
        second["explanation"] = "介词 before 后面接动作时，常使用动名词形式。"
        second["source"] = "Before begin the test, read the instructions."
        second["example"] = "Before beginning the test, read the instructions."
        self.service.upsert(first)
        self.service.upsert(second)
        self.service.complete_review("errors:first-error", 7)
        self.service.complete_review("errors:second-error", 6)

        result = self.service.merge_records(
            "errors:first-error",
            ["errors:second-error"],
            title="合并后的错误模式",
            explanation="合并后的复习说明。",
        )

        records = self.service.records()
        self.assertEqual(result["deleted_count"], 1)
        self.assertIn("errors:first-error", records)
        self.assertNotIn("errors:second-error", records)
        self.assertEqual(records["errors:first-error"]["title"], "合并后的错误模式")
        self.assertEqual(records["errors:first-error"]["learned_count"], 2)
        self.assertEqual(records["errors:first-error"]["review_count"], 2)
        self.assertEqual(records["errors:first-error"]["mastery_score"], 6)

    def test_merge_two_single_perfect_records_remains_familiar(self) -> None:
        first = distinct_payload(
            "grammar", "first-perfect", "modal deduction in past contexts"
        )
        second = distinct_payload(
            "grammar", "second-perfect", "article omission before abstract nouns"
        )
        self.service.upsert(first)
        self.service.upsert(second)
        self.service.complete_review("grammar:first-perfect", 10)
        self.service.complete_review("grammar:second-perfect", 10)

        result = self.service.merge_records(
            "grammar:first-perfect", ["grammar:second-perfect"]
        )

        record = self.service.records()["grammar:first-perfect"]
        self.assertEqual(result["status"], "familiar")
        self.assertEqual(record["status"], "familiar")
        self.assertEqual(record["review_count"], 2)
        self.assertEqual(len(record["review_history"]), 2)

    def test_invalid_batch_rolls_back_every_record(self) -> None:
        before = self.store.category_path("usage").read_text(encoding="utf-8")
        invalid = payload("grammar", "broken")
        invalid["source"] = ""

        with self.assertRaisesRegex(RecordError, "source must not be empty"):
            self.service.batch_upsert([payload("usage", "valid"), invalid])

        self.assertEqual(self.store.category_path("usage").read_text(encoding="utf-8"), before)

    def test_batch_rejects_non_object_records_and_non_string_tags(self) -> None:
        with self.assertRaisesRegex(RecordError, "record must be an object"):
            self.service.batch_upsert(["not-an-object"])  # type: ignore[list-item]
        invalid_tags = payload("usage", "invalid-tags")
        invalid_tags["tags"] = ["valid", 3]
        with self.assertRaisesRegex(RecordError, "tags must be an array of strings"):
            self.service.batch_upsert([invalid_tags])
        self.assertEqual(self.service.records(), {})

    def test_tags_are_lowercased_hyphenated_and_deduplicated(self) -> None:
        record_payload = payload("usage", "tag-normalization")
        record_payload["tags"] = ["Core", "core", " review ", "word choice"]

        result = self.service.upsert(record_payload)

        self.assertEqual(result["tags"], ["core", "review", "word-choice"])

    def test_complete_review_scores_and_records_errors_in_one_transaction(self) -> None:
        self.service.upsert(payload("grammar", "target-rule"))
        error = payload("errors", "missing-article")

        result = self.service.complete_review("grammar:target-rule", 8, [error])

        self.assertEqual(result["status"], "familiar")
        self.assertTrue(result["archived"])
        self.assertEqual(result["review_count"], 1)
        self.assertEqual(len(result["errors"]), 1)
        records = self.service.records()
        self.assertIn("errors:missing-article", records)
        self.assertEqual(records["grammar:target-rule"]["review_history"][0]["score"], 8)
        self.assertIsNotNone(records["grammar:target-rule"]["next_review_at"])

    def test_invalid_error_rolls_back_review_score(self) -> None:
        self.service.upsert(payload("grammar", "target-rule"))
        invalid_error = payload("errors", "invalid-error")
        invalid_error["source"] = ""

        with self.assertRaisesRegex(RecordError, "source must not be empty"):
            self.service.complete_review("grammar:target-rule", 7, [invalid_error])

        record = self.service.records()["grammar:target-rule"]
        self.assertEqual(record["review_count"], 0)
        self.assertEqual(record["mastery_score"], 0)

    def test_expected_review_status_is_checked_inside_transaction(self) -> None:
        self.service.upsert(payload("grammar", "status-check"))

        with self.assertRaisesRegex(RecordError, "familiar record does not exist"):
            self.service.complete_review(
                "grammar:status-check", 8, expected_status="familiar"
            )

        self.assertEqual(self.service.records()["grammar:status-check"]["review_count"], 0)

    def test_status_transitions_and_lapses(self) -> None:
        self.service.upsert(payload("phrases", "solid-phrase"))
        first = self.service.complete_review("phrases:solid-phrase", 10)
        self.assertEqual(first["status"], "familiar")
        self.assertIsNone(first["mastered_at"])

        second = self.service.complete_review("phrases:solid-phrase", 10)
        self.assertEqual(second["status"], "familiar")
        self.assertIsNone(second["mastered_at"])

        third = self.service.complete_review("phrases:solid-phrase", 10)
        self.assertEqual(third["status"], "mastered")
        mastered_at = third["mastered_at"]

        mastered_record_id = next(
            record["id"]
            for record in self.service.records().values()
            if record["title"] == "phrases solid-phrase"
        )
        fourth = self.service.complete_review(mastered_record_id, 10)
        self.assertEqual(fourth["status"], "mastered")
        self.assertEqual(fourth["mastered_at"], mastered_at)

        lapsed = self.service.complete_review(mastered_record_id, 6)
        self.assertEqual(lapsed["status"], "learning")
        self.assertEqual(lapsed["lapse_count"], 1)

    def test_three_perfect_reviews_are_required_for_mastery(self) -> None:
        self.service.upsert(payload("grammar", "three-perfects"))

        first = self.service.complete_review("grammar:three-perfects", 10)
        second = self.service.complete_review("grammar:three-perfects", 10)
        third = self.service.complete_review("grammar:three-perfects", 10)

        self.assertEqual(first["status"], "familiar")
        self.assertEqual(second["status"], "familiar")
        self.assertEqual(third["status"], "mastered")
        self.assertIsNotNone(third["mastered_at"])

    def test_mastered_records_are_stored_as_slim_content(self) -> None:
        self.service.upsert(payload("usage", "polite-request"))
        mark_mastered(self.service, "usage:polite-request")

        stored = read_json(self.store.mastered_category_path("usage"))
        record = next(
            item for item in self.service.records().values()
            if item["title"] == "usage polite-request"
        )

        self.assertEqual(
            set(stored[0]),
            {
                "id",
                "key",
                "title",
                "explanation",
                "example",
                "tags",
                "mastered_at",
                "mastered_ten_streak",
            },
        )
        self.assertEqual(stored[0]["id"], "usage:polite-request")
        self.assertEqual(stored[0]["key"], "polite-request")
        self.assertEqual(record["status"], "mastered")
        self.assertEqual(record["source"], "Explanation for polite-request")
        self.assertEqual(record["example"], "Example for polite-request")
        self.assertEqual(record["tags"], ["core", "review"])

    def test_mastered_records_move_to_mastered_category_file(self) -> None:
        titles = [
            "ancient river metaphor",
            "subway ticket deadline",
            "formal meeting agenda",
            "kitchen safety notice",
            "library renewal policy",
            "weather forecast nuance",
            "hotel checkout request",
            "museum audio guide",
            "software release note",
            "campus shuttle schedule",
        ]
        for index, title in enumerate(titles):
            self.service.upsert(distinct_payload("usage", f"mastered-{index}", title))
            mark_mastered(self.service, f"usage:mastered-{index}")

        primary = read_json(self.store.category_path("usage"))
        mastered = read_json(self.store.mastered_category_path("usage"))

        self.assertFalse(
            any(record["status"] == "mastered" for record in primary["records"].values())
        )
        self.assertEqual(len(mastered), 10)
        first_mastered = mastered[0]
        self.assertEqual(
            set(first_mastered),
            {
                "id",
                "key",
                "title",
                "explanation",
                "example",
                "tags",
                "mastered_at",
                "mastered_ten_streak",
            },
        )
        self.assertNotIn("review_history", first_mastered)
        self.assertNotIn("mastery_score", first_mastered)
        self.assertNotIn("next_review_at", first_mastered)
        self.assertEqual(self.service.summary()["totals"]["mastered"], 10)
        self.assertEqual(len(self.service.list_records(status="mastered")), 10)

    def test_full_mastered_file_is_read_and_rewritten_as_slim_category_file(self) -> None:
        self.service.upsert(payload("usage", "full-mastered"))
        mark_mastered(self.service, "usage:full-mastered")
        database = self.store.read()
        mastered_record = next(
            record for record in database["records"].values()
            if record["title"] == "usage full-mastered"
        )
        write_json(
            self.store.category_path("usage"),
            {
                "schema_version": 2,
                "revision": database["revision"],
                "category": "usage",
                "records": {},
            },
        )
        write_json(
            self.store.mastered_category_path("usage"),
            {
                "schema_version": 2,
                "revision": database["revision"],
                "category": "usage",
                "records": {"usage:full-mastered": mastered_record},
            },
        )

        self.service.upsert(payload("grammar", "new-learning"))

        hydrated_mastered = [
            record
            for record in self.service.records().values()
            if record["title"] == "usage full-mastered"
        ]
        self.assertEqual(len(hydrated_mastered), 1)
        self.assertEqual(hydrated_mastered[0]["status"], "mastered")
        rewritten = read_json(self.store.mastered_category_path("usage"))
        self.assertEqual(
            set(rewritten[0]),
            {
                "id",
                "key",
                "title",
                "explanation",
                "example",
                "tags",
                "mastered_at",
                "mastered_ten_streak",
            },
        )

    def test_mastered_menu_and_selection_read_from_mastered_file(self) -> None:
        titles = [
            "relative clause agreement",
            "past perfect sequence",
            "modal verb deduction",
            "article choice in titles",
            "conditional inversion",
            "gerund after preposition",
            "appositive comma pattern",
            "reported speech backshift",
            "subject complement order",
            "emphatic do usage",
        ]
        for index, title in enumerate(titles):
            self.service.upsert(distinct_payload("grammar", f"cet-source-{index}", title))
            mark_mastered(self.service, f"grammar:cet-source-{index}")

        menu = self.service.menu("initial")
        mastered_paper = next(
            option for option in menu["options"] if option["id"] == "mastered-exam-paper"
        )
        selected = self.service.next_review(status="mastered")

        self.assertEqual(mastered_paper["count"], 10)
        self.assertTrue(self.store.mastered_category_path("grammar").exists())
        self.assertEqual(selected["record"]["status"], "mastered")
        self.assertIn(selected["record"]["title"], titles)

    def test_menu_contexts_include_dynamic_other_options(self) -> None:
        for category in ("errors", "grammar", "vocabulary", "phrases", "usage"):
            self.service.upsert(payload(category, f"{category}-item"))
        self.service.complete_review("grammar:grammar-item", 8)
        mark_mastered(self.service, "usage:usage-item")

        initial = self.service.menu("initial")
        complete = self.service.menu("review-complete", focus="present perfect")
        complete_with_errors = self.service.menu(
            "review-complete",
            focus="present perfect",
            has_answer_errors=True,
        )
        explained = self.service.menu(
            "review-complete",
            focus="present perfect",
            has_answer_errors=True,
            current_exercise_explained=True,
        )

        for menu in (initial, complete, complete_with_errors, explained):
            other_options = [option for option in menu["options"] if option["group"] == "other"]
            self.assertGreaterEqual(len(menu["options"]), 3)
            self.assertGreaterEqual(len(other_options), 3)
            self.assertIn("popular", {option["group"] for option in menu["options"]})
            self.assertIn("scenario-dialogue", {option["id"] for option in menu["options"]})
            self.assertIn("focus-story", {option["id"] for option in menu["options"]})
            self.assertIn(
                "follow-up-directions", {option["id"] for option in menu["options"]}
            )
            # 图标只在同级内要求唯一：嵌套子项允许复用上一层或另一个父项下的 emoji。
            top_icons = [option["icon"] for option in menu["options"]]
            self.assertEqual(len(top_icons), len(set(top_icons)))
            for option in menu["options"]:
                child_icons = [child["icon"] for child in option.get("children", [])]
                self.assertEqual(len(child_icons), len(set(child_icons)))
            self.assertGreaterEqual(
                sum(
                    child["kind"] == "follow-up-learning"
                    for option in other_options
                    for child in option.get("children", [])
                ),
                2,
            )
            for option in menu["options"]:
                if "count" in option and option["id"] != "mastered-exam-paper":
                    self.assertTrue(option["label"].endswith(f"（{option['count']}）"))
        self.assertNotIn(
            "explain-current-exercise", {item["id"] for item in complete["options"]}
        )
        complete_explain = next(
            item
            for item in complete_with_errors["options"]
            if item["id"] == "explain-current-exercise"
        )
        self.assertEqual(complete_explain["group"], "popular")
        self.assertEqual(complete_explain["label"], "讲解错题")
        self.assertEqual(complete_with_errors["options"][0], complete_explain)
        self.assertNotIn(
            "explain-current-exercise", {item["id"] for item in explained["options"]}
        )
        complete_mastered_paper = next(
            item for item in complete["options"] if item["id"] == "mastered-exam-paper"
        )
        self.assertEqual(complete_mastered_paper["count"], 1)
        self.assertEqual(complete_mastered_paper["group"], "popular")
        self.assertEqual(
            complete_mastered_paper["label"],
            "基于 1 个已掌握知识点生成完整英语考试套题",
        )
        self.assertEqual(complete_mastered_paper["action"], {"command": "mastered-list"})
        complete_labels = {item["id"]: item["label"] for item in complete["options"]}
        self.assertNotIn("cet-practice", complete_labels)
        self.assertIn("mastered-exam-paper", complete_labels)
        self.assertIn(
            "follow-up-learning",
            {
                child["kind"]
                for item in complete["options"]
                if item["group"] == "other"
                for child in item.get("children", [])
            },
        )
        self.assertTrue(
            any(
                "present perfect" in child["label"]
                for item in complete["options"]
                for child in item.get("children", [])
                if child["kind"] == "follow-up-learning"
            )
        )
        self.assertIn("present perfect", complete_labels["scenario-dialogue"])
        self.assertIn("完整场景对话", complete_labels["scenario-dialogue"])
        self.assertNotIn("开始一段", complete_labels["scenario-dialogue"])
        initial_labels = {item["id"]: item["label"] for item in initial["options"]}
        self.assertNotIn("咖啡店", initial_labels["scenario-dialogue"])
        self.assertIn("errors errors-item", initial_labels["scenario-dialogue"])
        self.assertIn("完整场景对话", initial_labels["scenario-dialogue"])
        story = next(
            item for item in complete["options"] if item["id"] == "focus-story"
        )
        self.assertIn("present perfect", story["label"])
        self.assertIn("小故事", story["label"])
        self.assertTrue(story["writes"])
        self.assertIn("errors errors-item", initial_labels["focus-story"])
        self.assertNotIn("咖啡店", initial_labels["focus-story"])
        mastered_paper = next(
            item for item in initial["options"] if item["id"] == "mastered-exam-paper"
        )
        self.assertEqual(mastered_paper["count"], 1)
        self.assertEqual(mastered_paper["group"], "popular")
        self.assertEqual(
            mastered_paper["label"],
            "基于 1 个已掌握知识点生成完整英语考试套题",
        )
        mastered_review = next(
            item for item in initial["options"] if item["id"] == "mastered-review"
        )
        self.assertEqual(
            mastered_review["action"],
            {"command": "next-review", "status": "mastered", "random": True},
        )
        self.assertIn("learning-progress", initial_labels)
        progress = next(
            item for item in initial["options"] if item["id"] == "learning-progress"
        )
        self.assertEqual(progress["action"], {"command": "stats", "period": "30d"})
        self.assertNotIn(
            "复习掌握不稳的知识点、语法和句型",
            {item["label"] for item in initial["options"]},
        )

    def test_empty_menu_includes_at_least_three_other_options(self) -> None:
        menu = self.service.menu("initial")
        other_options = [option for option in menu["options"] if option["group"] == "other"]

        self.assertEqual(menu["state"], "empty")
        self.assertGreaterEqual(len(other_options), 3)
        self.assertIn("starter-practice", {option["id"] for option in other_options})
        self.assertIn("scenario-dialogue", {option["id"] for option in other_options})
        self.assertIn("focus-story", {option["id"] for option in other_options})

    def test_follow_up_menu_only_includes_available_review_statuses(self) -> None:
        self.service.upsert(payload("grammar", "status-matrix"))

        learning = self.service.menu("review-complete")
        learning_ids = {option["id"] for option in learning["options"]}
        self.assertIn("continue-review", learning_ids)
        self.assertNotIn("familiar-review", learning_ids)
        self.assertNotIn("mastered-review", learning_ids)

        self.service.complete_review("grammar:status-matrix", 8)
        familiar = self.service.menu("review-complete")
        familiar_ids = {option["id"] for option in familiar["options"]}
        self.assertNotIn("continue-review", familiar_ids)
        self.assertIn("familiar-review", familiar_ids)
        self.assertNotIn("mastered-review", familiar_ids)

        self.service.upsert(payload("usage", "mastered-alongside-familiar"))
        mark_mastered(self.service, "usage:mastered-alongside-familiar")
        mixed = self.service.menu("review-complete", has_answer_errors=True)
        mixed_ids = {option["id"] for option in mixed["options"]}
        self.assertNotIn("continue-review", mixed_ids)
        self.assertIn("familiar-review", mixed_ids)
        self.assertIn("mastered-review", mixed_ids)
        self.assertIn("mastered-exam-paper", mixed_ids)
        self.assertIn("explain-current-exercise", mixed_ids)
        self.assertTrue(any(option["group"] == "popular" for option in mixed["options"]))
        self.assertTrue(
            all(option.get("count", 1) > 0 for option in mixed["options"])
        )

    def test_initial_menu_treats_whitespace_focus_as_missing(self) -> None:
        self.service.upsert(payload("grammar", "whitespace-focus"))

        menu = self.service.menu("initial", focus="   ")
        scenario = next(
            option for option in menu["options"] if option["id"] == "scenario-dialogue"
        )

        self.assertNotIn("咖啡店", scenario["label"])
        self.assertEqual(scenario["focus"], "grammar whitespace-focus")

    def test_merged_review_path_includes_every_category(self) -> None:
        for category in ("errors", "grammar", "vocabulary", "phrases", "usage"):
            self.service.upsert(payload(category, f"{category}-item"))
        self.service.complete_review("errors:errors-item", 2)
        self.service.complete_review("grammar:grammar-item", 3)
        self.service.complete_review("usage:usage-item", 1)
        menu = self.service.menu("initial")
        mixed = next(option for option in menu["options"] if option["id"].startswith("mixed+"))

        selected = self.service.next_review(path=mixed["id"])

        self.assertEqual(mixed["count"], menu["counts"]["totals"]["learning"])
        self.assertEqual(mixed["icon"], "🎯")
        self.assertEqual(len(mixed["children"]), 3)
        self.assertTrue(
            all(child["parent_id"] == mixed["id"] for child in mixed["children"])
        )
        self.assertEqual(
            {child["action"]["path"] for child in mixed["children"]},
            {"errors-grammar", "vocabulary-phrases", "usage"},
        )
        self.assertEqual(
            set(mixed["categories"]), {"errors", "grammar", "vocabulary", "phrases", "usage"}
        )
        self.assertIn(selected["record"]["category"], mixed["categories"])

    def test_menu_exposes_claim_availability_and_busy_state(self) -> None:
        self.service.upsert(payload("grammar", "claimed-grammar"))
        self.service.upsert(payload("vocabulary", "available-vocabulary"))
        availability_counts = {
            "by_status": {"learning": 1, "familiar": 0, "mastered": 0},
            "by_category": {
                "vocabulary": 1,
                "phrases": 0,
                "grammar": 0,
                "usage": 0,
                "errors": 0,
            },
            "claimed_by_status": {"learning": 1, "familiar": 0, "mastered": 0},
            "claimed_by_category": {
                "vocabulary": 0,
                "phrases": 0,
                "grammar": 1,
                "usage": 0,
                "errors": 0,
            },
        }

        initial = build_menu(
            self.service.records(),
            "initial",
            availability_counts=availability_counts,
        )
        mixed = next(item for item in initial["options"] if item["kind"] == "review-path")
        children = {child["id"]: child for child in mixed["children"]}
        self.assertEqual(mixed["available_count"], 1)
        self.assertEqual(mixed["claimed_count"], 1)
        self.assertFalse(mixed["busy"])
        self.assertTrue(children["errors-grammar"]["busy"])
        self.assertTrue(children["errors-grammar"]["disabled"])
        self.assertIn("暂时无可用", children["errors-grammar"]["label"])

        complete = build_menu(
            self.service.records(),
            "review-complete",
            availability_counts=availability_counts,
        )
        continuation = next(
            item for item in complete["options"] if item["id"] == "continue-review"
        )
        self.assertEqual(continuation["available_count"], 1)
        self.assertEqual(continuation["claimed_count"], 1)
        self.assertIn("可用 1", continuation["label"])

    def test_initial_menu_offers_error_cluster_review_for_multiple_errors(self) -> None:
        first = distinct_payload("errors", "article-error", "missing article before job title")
        second = distinct_payload("errors", "preposition-error", "wrong preposition after wait")
        first["tags"] = ["articles", "review-error"]
        second["tags"] = ["prepositions"]
        self.service.upsert(first)
        self.service.upsert(second)

        menu = self.service.menu("initial")
        cluster_option = next(
            item for item in menu["options"] if item["id"] == "error-clusters"
        )

        self.assertEqual(cluster_option["group"], "other")
        self.assertEqual(cluster_option["kind"], "error-clusters")
        self.assertEqual(cluster_option["count"], 2)
        self.assertEqual(
            cluster_option["action"],
            {"command": "error-clusters", "minimum_size": 2},
        )
        self.assertGreaterEqual(
            sum(item["group"] == "other" for item in menu["options"]), 3
        )

    def test_exercise_active_menu_context_is_rejected(self) -> None:
        with self.assertRaisesRegex(RecordError, "invalid menu context"):
            self.service.menu("exercise-active")

    def test_next_review_prefers_due_low_score_and_supports_statuses(self) -> None:
        self.service.upsert(payload("grammar", "low"))
        self.service.upsert(payload("grammar", "high"))
        self.service.complete_review("grammar:high", 8)

        learning = self.service.next_review(categories=["grammar"])
        familiar = self.service.next_review(categories=["grammar"], status="familiar")

        self.assertEqual(learning["record"]["id"], "grammar:low")
        self.assertEqual(familiar["record"]["id"], "grammar:high")

    def test_delete_record_drops_its_pending_review_claim(self) -> None:
        """记录删掉后，它的领取凭据也要一起作废，不能留在 claims 里指向空记录。"""
        self.service.upsert(payload("grammar", "claimed-then-deleted"))
        self.service.next_review(categories=["grammar"], claim_owner="session-a")
        claims = json.loads(self.store.review_claims_path.read_text(encoding="utf-8"))
        self.assertIn("grammar:claimed-then-deleted", claims["claims"])

        deleted = self.service.delete_record("grammar:claimed-then-deleted")

        self.assertTrue(deleted["claim_released"])
        claims = json.loads(self.store.review_claims_path.read_text(encoding="utf-8"))
        self.assertNotIn("grammar:claimed-then-deleted", claims["claims"])
        self.assertNotIn("grammar:claimed-then-deleted", self.service.records())

    def test_next_review_claims_records_to_avoid_parallel_duplicates(self) -> None:
        self.service.upsert(payload("grammar", "first"))
        self.service.upsert(payload("grammar", "second"))

        first = self.service.next_review(categories=["grammar"], claim_owner="session-a")
        second = self.service.next_review(categories=["grammar"], claim_owner="session-b")

        self.assertEqual(first["record"]["id"], "grammar:first")
        self.assertEqual(second["record"]["id"], "grammar:second")
        claims = json.loads(self.store.review_claims_path.read_text(encoding="utf-8"))
        claimed = claims["claims"]["grammar:first"]
        self.assertEqual(claimed["owner"], "session-a")
        self.assertTrue(claimed["token"])
        self.assertNotIn("review_claim", self.service.records()["grammar:first"])

        self.service.complete_review(
            "grammar:first",
            7,
            claim_owner="session-a",
            claim_token=claimed["token"],
        )

        self.assertNotIn("review_claim", self.service.records()["grammar:first"])
        claims = json.loads(self.store.review_claims_path.read_text(encoding="utf-8"))
        self.assertNotIn("grammar:first", claims["claims"])

    def test_same_owner_resumes_claim_and_token_guards_completion_and_release(self) -> None:
        self.service.upsert(payload("grammar", "claim-resume"))
        first = self.service.next_review(categories=["grammar"], claim_owner="session-a")

        resumed = self.service.next_review(categories=["grammar"], claim_owner="session-a")

        self.assertTrue(resumed["resumed"])
        self.assertEqual(resumed["record"]["id"], first["record"]["id"])
        claim = resumed["record"]["review_claim"]
        self.assertEqual(claim["token"], first["record"]["review_claim"]["token"])
        with self.assertRaisesRegex(RecordError, "does not match"):
            self.service.complete_review(
                "grammar:claim-resume",
                7,
                claim_owner="session-a",
                claim_token="wrong-token",
            )
        with self.assertRaisesRegex(RecordError, "does not match"):
            self.service.release_claim(
                "grammar:claim-resume",
                claim_owner="session-b",
                claim_token=claim["token"],
            )

        released = self.service.release_claim(
            "grammar:claim-resume",
            claim_owner="session-a",
            claim_token=claim["token"],
        )

        self.assertTrue(released["released"])
        self.service.complete_review("grammar:claim-resume", 7)

    def test_claim_release_failure_keeps_saved_score_and_is_cleaned_lazily(self) -> None:
        self.service.upsert(payload("grammar", "claim-release-failure"))
        selected = self.service.next_review(
            categories=["grammar"], claim_owner="failing-claim-session"
        )
        claim = selected["record"]["review_claim"]

        with mock.patch.object(
            self.store,
            "_write_review_claims",
            side_effect=OSError("injected claim write failure"),
        ):
            result = self.service.complete_review(
                "grammar:claim-release-failure",
                7,
                claim_owner="failing-claim-session",
                claim_token=claim["token"],
            )

        record = self.service.records()["grammar:claim-release-failure"]
        self.assertEqual(record["review_count"], 1)
        self.assertEqual(record["mastery_score"], 7)
        self.assertFalse(result["claim_released"])
        self.assertIn("cleanup failed", result["warning"])

        selected_again = self.service.next_review(
            categories=["grammar"], claim_owner="retry-session"
        )

        self.assertEqual(selected_again["record"]["id"], "grammar:claim-release-failure")
        self.assertEqual(self.service.records()["grammar:claim-release-failure"]["review_count"], 1)

    def test_database_failure_retains_claim_for_exact_retry(self) -> None:
        self.service.upsert(payload("grammar", "claim-retry"))
        selected = self.service.next_review(categories=["grammar"], claim_owner="session-a")
        claim = selected["record"]["review_claim"]
        os.environ["LEARN_ENGLISH_FAIL_BEFORE_REPLACE"] = "1"
        try:
            with self.assertRaisesRegex(RecordError, "injected failure"):
                self.service.complete_review(
                    "grammar:claim-retry",
                    7,
                    claim_owner="session-a",
                    claim_token=claim["token"],
                )
        finally:
            os.environ.pop("LEARN_ENGLISH_FAIL_BEFORE_REPLACE", None)

        persisted_claim = read_json(self.store.review_claims_path)["claims"][
            "grammar:claim-retry"
        ]
        self.assertEqual(persisted_claim["token"], claim["token"])
        result = self.service.complete_review(
            "grammar:claim-retry",
            7,
            claim_owner="session-a",
            claim_token=claim["token"],
        )
        self.assertEqual(result["review_count"], 1)

    def test_expired_review_claims_are_reused(self) -> None:
        self.service.upsert(payload("grammar", "claim-timeout"))
        first = self.service.next_review(categories=["grammar"], claim_owner="session-a")
        claims = json.loads(self.store.review_claims_path.read_text(encoding="utf-8"))
        claims["claims"]["grammar:claim-timeout"]["expires_at"] = (
            datetime.now().astimezone() - timedelta(seconds=1)
        ).isoformat(timespec="seconds")
        self.store.review_claims_path.write_text(
            json.dumps(claims, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

        second = self.service.next_review(categories=["grammar"], claim_owner="session-b")

        self.assertEqual(first["record"]["id"], "grammar:claim-timeout")
        self.assertEqual(second["record"]["id"], "grammar:claim-timeout")
        self.assertEqual(second["record"]["review_claim"]["owner"], "session-b")

    def test_overdue_records_precede_new_items_but_new_item_gets_fixed_quota(self) -> None:
        self.service.upsert(
            distinct_payload("grammar", "overdue-item", "conditional inversion review")
        )
        self.service.complete_review("grammar:overdue-item", 7)
        self.service.complete_review("grammar:overdue-item", 7)
        self.service.upsert(
            distinct_payload("grammar", "new-item", "article choice in newspaper titles")
        )

        def make_overdue(database: dict[str, object]) -> None:
            record = database["records"]["grammar:overdue-item"]  # type: ignore[index]
            record["first_learned_at"] = (
                datetime.now().astimezone() - timedelta(days=4)
            ).isoformat(timespec="seconds")
            record["last_reviewed_at"] = (
                datetime.now().astimezone() - timedelta(days=3)
            ).isoformat(timespec="seconds")
            record["next_review_at"] = (
                datetime.now().astimezone() - timedelta(days=2)
            ).isoformat(timespec="seconds")

        self.store.transaction(make_overdue)
        overdue = self.service.next_review(categories=["grammar"], claim_owner="session-a")
        self.assertEqual(overdue["record"]["id"], "grammar:overdue-item")
        claim = overdue["record"]["review_claim"]
        self.service.complete_review(
            "grammar:overdue-item",
            7,
            claim_owner="session-a",
            claim_token=claim["token"],
        )
        self.store.transaction(make_overdue)

        quota = self.service.next_review(categories=["grammar"], claim_owner="session-b")

        self.assertEqual(quota["record"]["id"], "grammar:new-item")

    def test_review_priority_compares_timezone_offsets_as_instants(self) -> None:
        self.service.upsert(
            distinct_payload("grammar", "earlier-instant", "modal deduction timeline")
        )
        self.service.upsert(
            distinct_payload("grammar", "later-instant", "gerund after a preposition")
        )

        def set_due_times(database: dict[str, object]) -> None:
            records = database["records"]  # type: ignore[assignment]
            records["grammar:earlier-instant"]["next_review_at"] = "2020-01-01T08:00:00+08:00"
            records["grammar:later-instant"]["next_review_at"] = "2020-01-01T01:00:00+00:00"

        self.store.transaction(set_due_times)

        selected = self.service.next_review(categories=["grammar"], claim_owner="timezone-test")

        self.assertEqual(selected["record"]["id"], "grammar:earlier-instant")

    def test_search_summary_history_and_stats(self) -> None:
        self.service.upsert(payload("vocabulary", "context-word"))
        self.service.complete_review("vocabulary:context-word", 7)

        self.assertEqual(self.service.search("context word")[0]["id"], "vocabulary:context-word")
        self.assertEqual(self.service.summary()["totals"]["learning"], 1)
        self.assertEqual(len(self.service.history("vocabulary:context-word")["history"]), 1)
        stats = self.service.stats(30)
        self.assertEqual(stats["review_count"], 1)
        self.assertEqual(stats["average_score"], 7)

    def test_search_rejects_punctuation_and_ranks_named_fields_across_statuses(self) -> None:
        title_match = distinct_payload(
            "vocabulary", "resilient-title", "resilient"
        )
        source_match = distinct_payload(
            "usage", "resilient-source", "recovering after a difficult event"
        )
        source_match["source"] = "The community proved resilient after the storm."
        self.service.upsert(title_match)
        self.service.upsert(source_match)
        self.service.complete_review("usage:resilient-source", 8)

        with self.assertRaisesRegex(RecordError, "letter or number"):
            self.service.search("!!!")
        results = self.service.search("resilient")

        self.assertEqual(results[0]["id"], "vocabulary:resilient-title")
        self.assertIn("title", results[0]["matched_fields"])
        self.assertIn("source", results[1]["matched_fields"])
        self.assertEqual(results[1]["status"], "familiar")
        self.assertTrue(results[1]["snippet"])

    def test_token_search_falls_back_when_the_phrase_is_not_verbatim(self) -> None:
        existing = distinct_payload(
            "phrases", "can-t-stand-tolerate", "can't stand + 名词/动名词（受不了…）"
        )
        existing["explanation"] = "can't stand 后接名词或动名词，表示受不了，几乎只用于否定与疑问。"
        existing["source"] = "I cannot stand the smell of smoke."
        existing["example"] = "I can't stand people smoking next to me."
        self.service.upsert(existing)

        self.assertEqual(self.service.search("can't stand")[0]["id"], "phrases:can-t-stand-tolerate")

        results = self.service.search("cant stand doing")
        self.assertEqual(results[0]["id"], "phrases:can-t-stand-tolerate")
        self.assertEqual(results[0]["matched_tokens"], ["cant", "stand"])

    def test_new_record_reports_possible_duplicates_without_merging_them(self) -> None:
        first = distinct_payload("phrases", "can-t-stand-tolerate", "can't stand + 名词/动名词")
        first["explanation"] = "can't stand 后接名词或动名词，表示受不了。"
        self.service.upsert(first)

        second = distinct_payload("phrases", "cant-stand-doing", "can't stand doing sth")
        second["explanation"] = "stand 在这里是忍受，不是站立，整体表示受不了做某事。"
        result = self.service.upsert(second)

        self.assertTrue(result["created"])
        self.assertEqual(
            [item["id"] for item in result["possible_duplicates"]],
            ["phrases:can-t-stand-tolerate"],
        )
        self.assertEqual(len(self.service.records()), 2)

    def test_error_pattern_clusters_returns_related_groups_and_unclustered_items(self) -> None:
        first = distinct_payload(
            "errors", "missing-article-job", "missing article before a job title"
        )
        first["tags"] = ["articles"]
        second = distinct_payload(
            "errors", "article-profession", "article omitted before a profession"
        )
        second["tags"] = ["articles", "review-error"]
        unrelated = distinct_payload(
            "errors", "modal-base-form", "modal verbs require the base form"
        )
        unrelated["tags"] = ["modal-verbs", "review-error"]
        self.service.batch_upsert([first, second, unrelated])

        result = self.service.error_pattern_clusters()

        self.assertEqual(result["cluster_count"], 1)
        self.assertEqual(
            set(result["clusters"][0]["record_ids"]),
            {"errors:missing-article-job", "errors:article-profession"},
        )
        self.assertEqual(result["unclustered"], ["errors:modal-base-form"])
        self.assertEqual(
            result["options"][-1]["label"], "复习未归类的错题（1）"
        )
        self.assertEqual(
            result["options"][-1]["kind"], "error-cluster-review-unclustered"
        )
        material = self.service.error_cluster_records(result["clusters"][0]["id"])
        self.assertEqual(
            {record["id"] for record in material["records"]},
            {"errors:missing-article-job", "errors:article-profession"},
        )
        self.assertNotIn("review_history", material["records"][0])
        unclustered_material = self.service.error_cluster_records(
            unclustered=True, limit=1
        )
        self.assertEqual(unclustered_material["count"], 1)
        self.assertEqual(unclustered_material["remaining_count"], 0)

    def test_stats_include_daily_category_distribution_backlog_and_transitions(self) -> None:
        self.service.upsert(
            distinct_payload("grammar", "lapse-stat", "reported speech backshift")
        )
        self.service.complete_review("grammar:lapse-stat", 8)
        self.service.complete_review("grammar:lapse-stat", 6)
        self.service.upsert(
            distinct_payload("usage", "mastery-stat", "formal meeting agenda")
        )
        mark_mastered(self.service, "usage:mastery-stat")
        self.service.upsert(
            distinct_payload("vocabulary", "new-backlog-stat", "queue vocabulary review")
        )

        stats = self.service.stats(7)

        self.assertEqual(len(stats["daily"]), 7)
        grammar = next(
            item for item in stats["by_category"] if item["category"] == "grammar"
        )
        self.assertEqual(grammar["review_count"], 2)
        self.assertEqual(grammar["average_score"], 7)
        self.assertEqual(stats["score_distribution"]["5-7"], 1)
        self.assertEqual(stats["score_distribution"]["8-9"], 1)
        self.assertEqual(stats["lapse_count"], 1)
        self.assertEqual(stats["mastery_count"], 1)
        self.assertEqual(stats["snapshot_totals"], stats["status_counts"])
        self.assertEqual(stats["mastered_random_pool"], 1)
        self.assertEqual(stats["due_backlog"]["by_status"]["mastered"], 0)
        self.assertEqual(stats["due_backlog"]["total"], 1)

    def test_validate_reports_all_schema_errors(self) -> None:
        self.service.upsert(payload("grammar", "invalid-time"))
        database = self.store.read()
        database["records"]["grammar:invalid-time"]["last_learned_at"] = "yesterday"
        database["records"]["grammar:invalid-time"]["tags"] = ["same", "same"]
        write_json(
            self.store.category_path("grammar"),
            {
                "schema_version": database["schema_version"],
                "revision": database["revision"],
                "category": "grammar",
                "records": {"grammar:invalid-time": database["records"]["grammar:invalid-time"]},
            },
        )

        result = self.service.validate()

        self.assertFalse(result["valid"])
        self.assertEqual(result["issue_count"], 2)

    def test_validate_reports_malformed_category_root(self) -> None:
        write_json(self.store.category_path("grammar"), [])

        result = self.service.validate()

        self.assertFalse(result["valid"])
        self.assertEqual(result["issue_count"], 1)
        self.assertEqual(result["issues"], [{"message": "database root must be an object"}])

    def test_repair_deduplicates_tags_and_supports_dry_run(self) -> None:
        self.service.upsert(payload("usage", "repair-tags"))
        database = self.store.read()
        database["records"]["usage:repair-tags"]["tags"] = ["core", "core", " review "]
        write_json(
            self.store.category_path("usage"),
            {
                "schema_version": database["schema_version"],
                "revision": database["revision"],
                "category": "usage",
                "records": {"usage:repair-tags": database["records"]["usage:repair-tags"]},
            },
        )

        preview = self.service.repair(dry_run=True)
        self.assertEqual(preview["change_count"], 1)
        self.assertFalse(self.service.validate()["valid"])

        applied = self.service.repair(dry_run=False)
        self.assertEqual(applied["change_count"], 1)
        self.assertTrue(self.service.validate()["valid"])

    def test_repair_reconciles_status_with_mastery_score(self) -> None:
        self.service.upsert(payload("grammar", "repair-status"))
        database = self.store.read()
        database["records"]["grammar:repair-status"]["mastery_score"] = 8
        write_json(
            self.store.category_path("grammar"),
            {
                "schema_version": database["schema_version"],
                "revision": database["revision"],
                "category": "grammar",
                "records": {"grammar:repair-status": database["records"]["grammar:repair-status"]},
            },
        )

        result = self.service.repair(dry_run=False)

        self.assertIn(
            {"id": "grammar:repair-status", "field": "status"}, result["changes"]
        )
        self.assertEqual(self.service.records()["grammar:repair-status"]["status"], "familiar")

    def test_atomic_failure_preserves_previous_database(self) -> None:
        self.service.upsert(payload("grammar", "before-failure"))
        before = self.store.category_path("grammar").read_bytes()
        os.environ["LEARN_ENGLISH_FAIL_BEFORE_REPLACE"] = "1"
        self.addCleanup(os.environ.pop, "LEARN_ENGLISH_FAIL_BEFORE_REPLACE", None)

        with self.assertRaisesRegex(RecordError, "injected failure"):
            self.service.upsert(payload("grammar", "after-failure"))

        self.assertEqual(self.store.category_path("grammar").read_bytes(), before)

    def test_cross_category_write_failure_rolls_back_replaced_files(self) -> None:
        self.service.upsert(payload("grammar", "rollback-target"))
        grammar_path = self.store.category_path("grammar")
        errors_path = self.store.category_path("errors")
        before_grammar = grammar_path.read_bytes()
        before_errors = errors_path.read_bytes()
        original_write_file = self.store._write_file
        call_count = 0

        def fail_second_write(*args: object, **kwargs: object) -> None:
            nonlocal call_count
            call_count += 1
            if call_count == 2:
                raise OSError("injected second-file failure")
            original_write_file(*args, **kwargs)

        with mock.patch.object(self.store, "_write_file", side_effect=fail_second_write):
            with self.assertRaisesRegex(RecordError, "all changes.*rolled back"):
                self.service.complete_review(
                    "grammar:rollback-target",
                    7,
                    [payload("errors", "rollback-error")],
                )

        self.assertEqual(grammar_path.read_bytes(), before_grammar)
        self.assertEqual(errors_path.read_bytes(), before_errors)

    def test_atomic_write_preserves_database_permissions(self) -> None:
        self.store.category_path("grammar").chmod(0o644)

        self.service.upsert(payload("grammar", "permissions"))

        self.assertEqual(self.store.category_path("grammar").stat().st_mode & 0o777, 0o644)

    def test_legacy_migration_preserves_statuses_and_counts(self) -> None:
        migration_root = self.root / "migration"
        learning = migration_root / "learning-records"
        mastered = migration_root / "mastered-learning-records"
        learning.mkdir(parents=True)
        mastered.mkdir(parents=True)
        timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
        (learning / "grammar.json").write_text(
            json.dumps(
                {
                    "category": "grammar",
                    "items": [
                        {
                            "id": "grammar:legacy-rule",
                            "title": "Legacy rule",
                            "explanation": "Legacy explanation",
                            "source": "Legacy source",
                            "example": "Legacy example",
                            "tags": [],
                            "first_learned_at": timestamp,
                            "last_learned_at": timestamp,
                            "learned_count": 2,
                            "mastery_score": 5,
                            "review_count": 1,
                            "high_score_streak": 0,
                            "last_reviewed_at": timestamp,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        (mastered / "usage.json").write_text(
            json.dumps(
                {
                    "category": "usage",
                    "items": [
                        {
                            "id": "usage:legacy-mastered",
                            "title": "Legacy mastered",
                            "summary": "Preserved summary",
                            "mastered_at": timestamp,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        migration_service = RecordService(RecordStore(migration_root))

        preview = migration_service.migrate_legacy(dry_run=True)
        applied = migration_service.migrate_legacy(dry_run=False)

        self.assertEqual(preview["record_count"], 2)
        self.assertEqual(applied["counts"], {"learning": 1, "familiar": 0, "mastered": 1})
        migrated = migration_service.records()
        self.assertEqual(migrated["grammar:legacy-rule"]["learned_count"], 2)
        self.assertEqual(migrated["usage:legacy-mastered"]["status"], "mastered")
        self.assertEqual(migrated["usage:legacy-mastered"]["explanation"], "Preserved summary")

    def test_migration_refuses_existing_slim_mastered_layout(self) -> None:
        migration_root = self.root / "current-layout"
        mastered = migration_root / "mastered-learning-records"
        mastered.mkdir(parents=True)
        timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
        write_json(
            mastered / "grammar.json",
            [
                {
                    "id": "grammar:already-mastered",
                    "title": "Already mastered",
                    "explanation": "Existing slim mastered record.",
                    "mastered_at": timestamp,
                }
            ],
        )
        migration_service = RecordService(RecordStore(migration_root))

        with self.assertRaisesRegex(RecordError, "record database already exists"):
            migration_service.migrate_legacy(dry_run=True)

    def test_record_service_does_not_commit_git_changes(self) -> None:
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "config", "user.email", "tests@example.com"], cwd=self.root, check=True)
        subprocess.run(["git", "config", "user.name", "Tests"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "learning-records/grammar.json"], cwd=self.root, check=True)
        subprocess.run(["git", "commit", "-qm", "initial"], cwd=self.root, check=True)
        unrelated = self.root / "notes.txt"
        unrelated.write_text("staged\n", encoding="utf-8")
        subprocess.run(["git", "add", "notes.txt"], cwd=self.root, check=True)

        RecordService(self.store).upsert(payload("grammar", "git-scope"))

        status = subprocess.run(
            ["git", "status", "--short"],
            cwd=self.root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        self.assertIn(" M learning-records/grammar.json", status)
        self.assertIn("A  notes.txt", status)

    def test_cli_compatibility_and_batch_input(self) -> None:
        input_path = self.root / "batch.json"
        input_path.write_text(json.dumps({"records": [payload("phrases", "cli-batch")]}), encoding="utf-8")
        environment = {
            **os.environ,
            "LEARN_ENGLISH_REPO_ROOT": str(self.root),
        }

        subprocess.run(
            [sys.executable, str(SCRIPT), "batch-upsert", "--input", str(input_path)],
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )
        listed = subprocess.run(
            [sys.executable, str(SCRIPT), "list", "--category", "phrases"],
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(json.loads(listed.stdout)[0]["id"], "phrases:cli-batch")
        reviewed = subprocess.run(
            [sys.executable, str(SCRIPT), "complete-review", "--input", "-"],
            env=environment,
            input=json.dumps({"id": "phrases:cli-batch", "score": 8, "errors": []}),
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(json.loads(reviewed.stdout)["status"], "familiar")

    def test_cli_review_claim_can_be_released_and_completed(self) -> None:
        self.service.upsert(payload("grammar", "cli-claim"))
        environment = {
            **os.environ,
            "LEARN_ENGLISH_REPO_ROOT": str(self.root),
        }

        claimed = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "next-review",
                "--claim-owner",
                "cli-test",
            ],
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )
        claimed_record = json.loads(claimed.stdout)["record"]
        claim = claimed_record["review_claim"]
        released = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "release-claim",
                "--id",
                claimed_record["id"],
                "--claim-owner",
                claim["owner"],
                "--claim-token",
                claim["token"],
            ],
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertTrue(json.loads(released.stdout)["released"])

        reclaimed = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "next-review",
                "--claim-owner",
                "cli-test",
            ],
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )
        reclaimed_record = json.loads(reclaimed.stdout)["record"]
        reclaimed_claim = reclaimed_record["review_claim"]
        reviewed = subprocess.run(
            [sys.executable, str(SCRIPT), "complete-review", "--input", "-"],
            env=environment,
            input=json.dumps(
                {
                    "id": reclaimed_record["id"],
                    "score": 7,
                    "errors": [],
                    "claim_owner": reclaimed_claim["owner"],
                    "claim_token": reclaimed_claim["token"],
                }
            ),
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(json.loads(reviewed.stdout)["score"], 7)

    def test_cli_search_defaults_to_all_statuses_and_accepts_filters(self) -> None:
        learning_payload = payload("grammar", "search-learning")
        familiar_payload = payload("phrases", "search-familiar")
        mastered_payload = payload("usage", "search-mastered")
        for item in (learning_payload, familiar_payload, mastered_payload):
            item["title"] = f"CLI shared marker {item['key']}"
        self.service.upsert(learning_payload)
        self.service.upsert(familiar_payload)
        self.service.complete_review("phrases:search-familiar", 8)
        self.service.upsert(mastered_payload)
        mark_mastered(self.service, "usage:search-mastered")
        environment = {
            **os.environ,
            "LEARN_ENGLISH_REPO_ROOT": str(self.root),
        }

        all_statuses = subprocess.run(
            [sys.executable, str(SCRIPT), "search", "--query", "CLI shared marker"],
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )
        filtered = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "search",
                "--query",
                "CLI shared marker",
                "--status",
                "learning",
                "--status",
                "mastered",
            ],
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )

        self.assertEqual(
            {item["status"] for item in json.loads(all_statuses.stdout)},
            {"learning", "familiar", "mastered"},
        )
        self.assertEqual(
            {item["status"] for item in json.loads(filtered.stdout)},
            {"learning", "mastered"},
        )

    def test_cli_list_locates_a_record_across_all_statuses(self) -> None:
        """`list` 默认只列 learning；要按 id 找到 familiar / mastered 记录必须传 --status all。"""
        self.service.upsert(payload("errors", "list-familiar"))
        self.service.upsert(
            distinct_payload("errors", "list-mastered", "a little bit 之外的全状态定位测试")
        )
        self.service.complete_review("errors:list-familiar", 8)
        mark_mastered(self.service, "errors:list-mastered")
        environment = {**os.environ, "LEARN_ENGLISH_REPO_ROOT": str(self.root)}

        def listed(*extra: str) -> list[dict[str, object]]:
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "list", "--category", "errors", "--brief", *extra],
                env=environment,
                check=True,
                capture_output=True,
                text=True,
            )
            return json.loads(result.stdout)

        default_ids = {item["id"] for item in listed()}
        all_statuses = listed("--status", "all")

        self.assertNotIn("errors:list-familiar", default_ids)
        self.assertNotIn("errors:list-mastered", default_ids)
        self.assertEqual(
            {(item["id"], item["status"]) for item in all_statuses},
            {("errors:list-familiar", "familiar"), ("errors:list-mastered", "mastered")},
        )

    def test_cli_error_clusters_exposes_minimum_size(self) -> None:
        environment = {
            **os.environ,
            "LEARN_ENGLISH_REPO_ROOT": str(self.root),
        }

        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "error-clusters",
                "--minimum-size",
                "3",
            ],
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )

        output = json.loads(result.stdout)
        self.assertEqual(output["cluster_count"], 0)
        self.assertEqual(output["clusters"], [])

    def test_cli_validate_returns_nonzero_for_invalid_data(self) -> None:
        invalid_root = self.root / "invalid-cli"
        invalid_store = RecordStore(invalid_root)
        invalid_store.initialize(empty_database())
        database = invalid_store.read()
        database["schema_version"] = 999
        write_json(
            invalid_store.category_path("grammar"),
            {
                "schema_version": 999,
                "revision": database["revision"],
                "category": "grammar",
                "records": {},
            },
        )
        environment = {
            **os.environ,
            "LEARN_ENGLISH_REPO_ROOT": str(invalid_root),
        }

        result = subprocess.run(
            [sys.executable, str(SCRIPT), "validate"],
            env=environment,
            check=False,
            capture_output=True,
            text=True,
        )

        self.assertEqual(result.returncode, 1)
        self.assertFalse(json.loads(result.stdout)["valid"])

    def test_cli_next_review_rejects_conflicting_status_selectors(self) -> None:
        environment = {
            **os.environ,
            "LEARN_ENGLISH_REPO_ROOT": str(self.root),
        }
        conflicting_selectors = (
            ("--familiar", "--mastered"),
            ("--status", "learning", "--familiar"),
            ("--status", "mastered", "--mastered"),
        )

        for selectors in conflicting_selectors:
            with self.subTest(selectors=selectors):
                result = subprocess.run(
                    [sys.executable, str(SCRIPT), "next-review", *selectors],
                    env=environment,
                    check=False,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 2)
                self.assertIn("not allowed with argument", result.stderr)

    def test_cli_menu_rejects_removed_exercise_active_context(self) -> None:
        environment = {
            **os.environ,
            "LEARN_ENGLISH_REPO_ROOT": str(self.root),
        }

        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "menu",
                "--context",
                "exercise-active",
            ],
            env=environment,
            check=False,
            capture_output=True,
            text=True,
        )

        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid choice", result.stderr)


class ExamPaperTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name)
        self.store = RecordStore(self.root)
        self.store.initialize(empty_database())
        self.records = RecordService(self.store)
        self.records.upsert(distinct_payload("grammar", "paper-source", "CET paper source"))
        mark_mastered(self.records, "grammar:paper-source")
        self.papers = PaperService(self.store)

    def create_paper(self) -> dict[str, object]:
        return self.papers.create(paper_payload("grammar:paper-source"))

    @staticmethod
    def full_answers(value: str = "A") -> dict[str, str]:
        return {
            key: (
                "A complete writing response." if key == "writing"
                else "A complete translation response." if key == "translation"
                else value
            )
            for key in CET_ANSWER_KEYS
        }

    def test_paper_create_persists_one_titled_paper_and_menu_history(self) -> None:
        created = self.create_paper()
        paper_id = str(created["paper_id"])
        path = self.root / "exam-papers" / f"{paper_id}.json"

        self.assertRegex(paper_id, r"^cet4-\d{8}T\d{6}-[0-9a-f]{8}$")
        self.assertRegex(str(created["title"]), r"^CET-4 模拟卷｜校园与成长｜\d{4}-\d{2}-\d{2}$")
        self.assertTrue(path.exists())
        self.assertEqual(len(list(path.parent.glob("*.json"))), 1)
        self.assertEqual(len(self.papers.get(paper_id)["attempts"]), 0)

        options = self.papers.menu_options()
        history = next(item for item in options if item["id"] == "historical-unanswered-papers")
        self.assertEqual(history["group"], "popular")
        self.assertEqual(history["children"][0]["label"], created["title"])
        integrated = self.records.menu("initial")
        self.assertIn("historical-unanswered-papers", {item["id"] for item in integrated["options"]})

    def test_paper_requires_mastered_sources(self) -> None:
        self.records.upsert(payload("grammar", "not-mastered"))

        with self.assertRaisesRegex(RecordError, "must reference mastered records"):
            self.papers.create(paper_payload("grammar:not-mastered"))

        self.assertFalse((self.root / "exam-papers").exists())

    def test_generic_profile_supports_ielts_style_band_scoring(self) -> None:
        created = self.papers.create(ielts_paper_payload("grammar:paper-source"))
        paper_id = str(created["paper_id"])
        attempt = self.papers.submit(
            {
                "paper_id": paper_id,
                "answers": {
                    "writing": "Technology can improve access to education.",
                    "speaking": "A dictionary app is useful for daily study.",
                },
            }
        )
        completed = self.papers.complete(
            {
                "paper_id": paper_id,
                "attempt_id": attempt["attempt_id"],
                "subjective_scores": {"writing": 7, "speaking": 6.2},
                "feedback": "The configured target Band was reached.",
                "errors": [],
            }
        )

        self.assertRegex(paper_id, r"^ielts-\d{8}T\d{6}-[0-9a-f]{8}$")
        self.assertEqual(created["exam_name"], "IELTS")
        self.assertEqual(completed["reported_score"], 6.5)
        self.assertEqual(completed["reported_max_score"], 9)
        self.assertEqual(completed["pass_score"], 6.5)
        self.assertTrue(completed["passed"])

    def test_validate_includes_persisted_paper_files(self) -> None:
        created = self.create_paper()
        valid = self.records.validate()
        paper_path = self.papers.paper_path(str(created["paper_id"]))
        document = read_json(paper_path)
        document["sections"]["listening"]["question_slots"] = 24
        write_json(paper_path, document)
        invalid = self.records.validate()

        self.assertTrue(valid["valid"])
        self.assertEqual(valid["paper_count"], 1)
        self.assertFalse(invalid["valid"])
        self.assertIn("question_slots must be 25", invalid["issues"][0]["message"])

    def test_incremental_attempt_can_resume_and_same_paper_accepts_multiple_attempts(self) -> None:
        paper_id = str(self.create_paper()["paper_id"])
        first_part = self.papers.submit(
            {"paper_id": paper_id, "answers": {"writing": "First draft", "26": "A"}}
        )
        attempt_id = str(first_part["attempt_id"])
        continued = self.papers.submit(
            {"paper_id": paper_id, "attempt_id": attempt_id, "answers": {"27": "A"}}
        )

        self.assertEqual(continued["answered_count"], 3)
        restored = self.papers.get(paper_id, attempt_id)
        self.assertEqual(restored["attempt"]["answers"]["writing"], "First draft")
        self.assertEqual(restored["attempt"]["answers"]["27"], "A")
        self.assertNotIn(
            "historical-unanswered-papers", {item["id"] for item in self.papers.menu_options()}
        )
        self.assertIn("in-progress-papers", {item["id"] for item in self.papers.menu_options()})

        remaining = {
            key: value
            for key, value in self.full_answers().items()
            if key not in {"writing", "26", "27"}
        }
        self.papers.submit(
            {"paper_id": paper_id, "attempt_id": attempt_id, "answers": remaining}
        )
        completed = self.papers.complete(
            {
                "paper_id": paper_id,
                "attempt_id": attempt_id,
                "subjective_scores": {"writing": 2, "translation": 2},
                "feedback": "The no-listening paper meets the simulated pass threshold.",
                "errors": [],
            }
        )
        second = self.papers.submit(
            {"paper_id": paper_id, "answers": {"writing": "A second attempt."}}
        )

        self.assertEqual(completed["objective_score"], 35)
        self.assertEqual(completed["raw_score"], 39)
        self.assertEqual(completed["reported_score"], 426)
        self.assertEqual(completed["reported_max_score"], 710)
        self.assertEqual(completed["pass_score"], 425)
        self.assertTrue(completed["passed"])
        self.assertNotEqual(second["attempt_id"], attempt_id)
        paper = self.papers.get(paper_id)
        self.assertEqual(len(paper["attempts"]), 2)
        menu_ids = {item["id"] for item in self.papers.menu_options()}
        self.assertIn("in-progress-papers", menu_ids)
        self.assertIn("retry-random-paper", menu_ids)
        random_paper = self.papers.list("completed", randomize=True)
        self.assertEqual(random_paper["paper_id"], paper_id)

    def test_cet_reports_710_point_scale_and_425_pass_line(self) -> None:
        paper_id = str(self.create_paper()["paper_id"])
        failed_attempt = self.papers.submit(
            {"paper_id": paper_id, "answers": self.full_answers()}
        )
        failed = self.papers.complete(
            {
                "paper_id": paper_id,
                "attempt_id": failed_attempt["attempt_id"],
                "subjective_scores": {"writing": 1.95, "translation": 1.95},
                "feedback": "Just below the threshold.",
                "errors": [],
            }
        )
        passed_attempt = self.papers.submit(
            {"paper_id": paper_id, "answers": self.full_answers()}
        )
        passed = self.papers.complete(
            {
                "paper_id": paper_id,
                "attempt_id": passed_attempt["attempt_id"],
                "subjective_scores": {"writing": 1.955, "translation": 1.955},
                "feedback": "At the rounded threshold.",
                "errors": [],
            }
        )

        self.assertEqual(failed["raw_score"], 38.9)
        self.assertEqual(failed["reported_score"], 424.91)
        self.assertFalse(failed["passed"])
        self.assertEqual(passed["raw_score"], 38.91)
        self.assertEqual(passed["reported_score"], 425.02)
        self.assertTrue(passed["passed"])
        self.assertEqual(passed["reported_max_score"], 710)
        self.assertEqual(passed["pass_score"], 425)
        self.assertIn("不是官方成绩", passed["score_note"])

    def test_interruption_before_paper_write_recovers_before_retry(self):
        paper_id = self.create_paper()["paper_id"]
        attempt = self.papers.submit({"paper_id": paper_id, "answers": self.full_answers()})
        data = {"paper_id": paper_id, "attempt_id": attempt["attempt_id"],
                "subjective_scores": {"writing": 10, "translation": 10}, "feedback": "review",
                "errors": [payload("grammar", "article")]}
        write = self.store._write_file

        def interrupt(path, *args, **kwargs):
            if path == self.papers.paper_path(paper_id):
                raise SystemExit
            return write(path, *args, **kwargs)

        with mock.patch.object(self.store, "_write_file", side_effect=interrupt):
            with self.assertRaises(SystemExit):
                self.papers.complete(data)
        self.assertTrue(self.store.pending_transaction())
        self.papers.complete(data)
        self.assertIsNone(self.store.pending_transaction())
        self.assertEqual(self.records.records()["grammar:article"]["learned_count"], 1)
        self.assertEqual(self.records.mistake_report()[0]["by_origin"], {"paper": 1})

    def test_paper_completion_records_errors_and_rolls_back_both_files_on_failure(self) -> None:
        paper_id = str(self.create_paper()["paper_id"])
        attempt = self.papers.submit(
            {"paper_id": paper_id, "answers": self.full_answers()}
        )
        result = self.papers.complete(
            {
                "paper_id": paper_id,
                "attempt_id": attempt["attempt_id"],
                "subjective_scores": {"writing": 10, "translation": 10},
                "feedback": "One reusable article error was explained.",
                "errors": [
                    {
                        "key": "paper-missing-article",
                        "title": "职业名词前缺少冠词",
                        "explanation": "单数可数职业名词作表语时通常需要冠词。",
                        "source": "She is teacher.",
                        "example": "She is a teacher.",
                        "tags": ["paper-error"],
                    }
                ],
            }
        )
        self.assertEqual(len(result["errors"]), 1)
        self.assertIn("errors:paper-missing-article", self.records.records())

        failing_attempt = self.papers.submit(
            {"paper_id": paper_id, "answers": self.full_answers("B")}
        )
        paper_path = self.papers.paper_path(paper_id)
        errors_path = self.store.category_path("errors")
        paper_before = paper_path.read_bytes()
        errors_before = errors_path.read_bytes()
        with mock.patch.dict(os.environ, {"LEARN_ENGLISH_FAIL_PAPER_COMPLETE": "1"}):
            with self.assertRaisesRegex(RecordError, "all changes.*rolled back"):
                self.papers.complete(
                    {
                        "paper_id": paper_id,
                        "attempt_id": failing_attempt["attempt_id"],
                        "subjective_scores": {"writing": 10, "translation": 10},
                        "feedback": "This result must roll back.",
                        "errors": [
                            {
                                "key": "rolled-back-paper-error",
                                "title": "应回滚的试卷错误",
                                "explanation": "该错误用于验证协调回滚。",
                                "source": "He go home.",
                                "example": "He goes home.",
                                "tags": ["paper-error"],
                            }
                        ],
                    }
                )

        self.assertEqual(paper_path.read_bytes(), paper_before)
        self.assertEqual(errors_path.read_bytes(), errors_before)
        self.assertNotIn("errors:rolled-back-paper-error", self.records.records())

    def test_paper_cli_create_list_submit_and_get(self) -> None:
        environment = {**os.environ, "LEARN_ENGLISH_REPO_ROOT": str(self.root)}
        created = subprocess.run(
            [sys.executable, str(SCRIPT), "paper-create", "--input", "-"],
            env=environment,
            input=json.dumps(paper_payload("grammar:paper-source")),
            check=True,
            capture_output=True,
            text=True,
        )
        paper_id = json.loads(created.stdout)["paper_id"]
        listed = subprocess.run(
            [sys.executable, str(SCRIPT), "paper-list", "--status", "unanswered"],
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )
        submitted = subprocess.run(
            [sys.executable, str(SCRIPT), "paper-submit", "--input", "-"],
            env=environment,
            input=json.dumps({"paper_id": paper_id, "answers": {"26": "A"}}),
            check=True,
            capture_output=True,
            text=True,
        )
        attempt_id = json.loads(submitted.stdout)["attempt_id"]
        fetched = subprocess.run(
            [
                sys.executable, str(SCRIPT), "paper-get", "--paper-id", paper_id,
                "--attempt-id", attempt_id,
            ],
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )

        self.assertEqual(json.loads(listed.stdout)[0]["paper_id"], paper_id)
        self.assertEqual(json.loads(fetched.stdout)["attempt"]["answers"], {"26": "A"})


if __name__ == "__main__":
    unittest.main()
