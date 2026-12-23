"""Daily output planning works on saved attempts only, without claiming reviews."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import output
from output import notes

FILE = "notes/english-output-practice/2026-12-10-2100-first.md"
TODAY = date(2026, 12, 20)


def row(state="独立正确", day=10, task="ask-for-help", key="help", level="daily"):
    return {"at": f"2026-12-{day:02d}T21:00", "scene": "shop-" + str(day),
            "task": task, "level": level, "needs": ["提出请求"], "points": {key: [key, state]}}


def record(key, day, score=0, count=0, lapses=0):
    return {"id": key, "title": key, "example": "Test.", "category": key.split(":")[0],
            "status": "learning", "last_learned_at": f"2026-12-{day:02d}T21:00",
            "mastery_score": score, "review_count": count, "lapse_count": lapses}


def block(data=None):
    text = """## 🎯 练习题目

Your friend is moving. Write a message — tell him you can't make it and propose a solution.

朋友要搬家，写信说明去不了并给出补救方案。

### ✍️ 第一次作答

Can I help?

### 📝 练习小结

- **help** 帮忙。
"""
    if data:
        text += "<!-- output " + json.dumps(data, ensure_ascii=False) + " -->\n"
    return text


class PlanTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.note = self.root / FILE
        self.note.parent.mkdir(parents=True)
        self.note.write_text("> **练什么**：范围\n\n" + block(row()))

    def test_trigger_boundaries(self):
        for text in (" Output ", "oUtPuT:", "output：", "output $english-output-practice"):
            self.assertEqual(output.route(text, self.root)["topic"], "")
        for text in ("outputs", "output-a", "an output", "learn: output", "#dev output",
                     FILE + " now", FILE + " " + FILE, "learn:" + FILE,
                     "notes/english-output-practice/README.md", FILE.replace("first", "missing")):
            with self.subTest(text=text), self.assertRaises(ValueError):
                output.route(text, self.root)
        for text in (FILE, f"`{FILE}`", f'"{FILE}"', "./" + FILE, str(self.note), self.root.name + "/" + FILE):
            self.assertEqual(output.route(text, self.root)["file"], FILE)
        legacy = FILE.replace("english-output-practice", "daily-english-output")
        for text in (legacy, f"`{legacy}`", str(self.root / legacy)):
            self.assertEqual(output.route(text, self.root)["file"], FILE)
        self.assertEqual(output.route("output: describe your morning", self.root)["topic"], "describe your morning")

    def test_new_topic_and_speaking(self):
        plan = output.plan("output: speaking basic work", self.root, TODAY)
        self.assertEqual((plan["mode"], plan["level"], plan["topic"]), ("speaking", "basic", "work"))
        self.assertFalse(plan["targets"])
        self.assertEqual(output.plan("output", self.root, TODAY)["targets"][0]["key"], "help")
        self.assertFalse(output.plan("output", self.root, date(2026, 12, 11))["targets"])

    def test_note_only_and_legacy_fallback(self):
        self.note.with_name("2026-12-11-2100-another.md").write_text("> **练什么**：范围\n\n" + block(row("仍有困难", key="other")))
        plan = output.plan(FILE, self.root, date(2026, 12, 11))
        self.assertEqual([p["key"] for p in plan["targets"]], ["help"])
        self.assertFalse(plan["targets"][0]["ready"])
        self.assertEqual(len(plan["history"]), 2)
        self.note.write_text("> **练什么**：范围\n\n" + block())
        plan = output.plan(FILE, self.root, TODAY)
        self.assertEqual(plan["untracked_rounds"], [1])
        self.assertEqual(plan["targets"], [])
        self.assertIn("fallback", plan)
        self.note.write_text("## 🎯 练习题目\n\nNo answer yet.")
        with self.assertRaises(ValueError):
            output.plan(FILE, self.root, TODAY)

    def test_duplicate_by_scene_task_and_pronouns(self):
        for scene, task, prompt in (
            ("shop-10", "new", "New task."),
            ("new", "ask-for-help", "New task."),
            ("new", "new", "The bakery is busy. Write to your friend — tell her you can't make it and propose a solution."),
        ):
            self.assertFalse(output.check(self.root, scene, task, prompt)["ok"])
        self.assertTrue(output.check(self.root, "hotel", "report-loss", "Report the missing bag.")["ok"])

    def test_length_only_closing_does_not_make_distinct_tasks_equal(self):
        first = "Ask a neighbour to feed your cat. Write 3–5 sentences."
        other = "Thank the driver for returning your bag. Write 3–5 sentences."
        self.assertIsNone(notes.collision({"prompt": first}, {"prompt": other}))
        self.assertIsNotNone(notes.collision({"prompt": first}, {"prompt": first}))

    def test_recent_weak_mixed_no_score_changes(self):
        records = [record("grammar:a", 19), record("grammar:b", 18, 5, 3), record("phrases:c", 17, 2, 3, 2),
                   record("usage:d", 15, 9, 4), {**record("errors:e", 20), "status": "mastered"}]
        before = json.dumps(records)
        with patch.object(output, "read_records", return_value=records):
            def targets(mode):
                return [p["key"] for p in output.plan("output: " + mode, self.root, TODAY)["targets"]]
            self.assertEqual(targets("recent"), ["grammar:a", "grammar:b", "phrases:c"])
            self.assertEqual(targets("weak"), ["phrases:c", "grammar:b"])
            self.assertEqual({k.split(":")[0] for k in targets("mixed")}, {"grammar", "phrases", "usage"})
        self.assertEqual(before, json.dumps(records))
        self.assertIn("fallback", output.plan("output: recent", self.root, TODAY, records=[]))

    def test_spoken_practice_excludes_written_only_targets(self):
        writing = row("仍有困难", key="errors:question-mark-on-modals-question")
        writing["mode"] = "speaking"
        self.note.write_text("> **练什么**：范围\n\n" + block(writing))
        for command in ("output speaking", FILE):
            self.assertFalse(output.plan(command, self.root, TODAY)["targets"])
        records = [{**record("grammar:a", 20), "tags": ["spelling"]},
                   {**record("errors:b", 19), "title": "句中大写"},
                   record("usage:c", 18)]
        plan = output.plan("output recent speaking", self.root, TODAY, records=records)
        self.assertEqual([p["key"] for p in plan["targets"]], ["usage:c"])

    def test_cooldown_filters_recent_and_prioritizes_known_difficulty(self):
        self.note.write_text(block(row("仍有困难", 19, key="grammar:a")))
        records = [record("grammar:a", 19, 4, 2)]
        early = output.plan("output: recent", self.root, date(2026, 12, 19), records=records)
        self.assertEqual(early["targets"], [])
        self.assertEqual(len(output.plan("output weak", self.root, TODAY, records=records)["targets"]), 1)

    def test_all_statuses_and_independent_intervals(self):
        rows = [row(state, key=f"point-{i}") for i, state in enumerate(notes.STATES)]
        items = output.progress(rows, TODAY)
        self.assertEqual([p["state"] for p in items], ["仍有困难", "提示后正确", "尚未验证", "已接触", "独立正确"])
        streak = [row(), row(day=12), row("已接触", 13)]
        self.assertEqual(output.progress(streak, TODAY)[0]["due"], "2026-12-26")
        streak.append(row("仍有困难", 19))
        self.assertEqual(output.progress(streak, TODAY)[0]["streak"], 0)
        self.assertTrue(output.progress(streak, TODAY)[0]["ready"])

    def test_difficulty_only_changes_with_evidence(self):
        self.assertEqual(output.difficulty([]), "daily")
        self.assertEqual(output.difficulty([row(), row(day=11)]), "advanced")
        self.assertEqual(output.difficulty([row("仍有困难"), row("仍有困难", 11)]), "basic")
        self.assertEqual(output.difficulty([row(), row("提示后正确", 11)]), "daily")
        self.assertEqual(output.difficulty([row(level="reply")] * 2), "reply")
        self.assertEqual(output.difficulty([row("仍有困难", level="basic")] * 2), "basic")

    def test_invalid_metadata_never_silently_promotes_a_point(self):
        for info in (row("掌握"), row("提示后正确"), row(day=32), {**row(), "needs": []},
                     {**row(), "points": {}}, {**row(), "task": "../"}):
            with self.subTest(info=info), self.assertRaises(ValueError):
                notes.metadata(block(info))
