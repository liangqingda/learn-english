from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from learning_records_tool.models import RecordError, empty_database  # noqa: E402
from learning_records_tool.notes import NoteDeletionService, cleanup_links  # noqa: E402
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
        "tags": ["core"],
    }


CATEGORIES_JSON = {
    "categories": [
        {"key": "errors", "label": "错题"},
        {"key": "phrases", "label": "短语"},
        {"key": "usage", "label": "用法"},
        {"key": "grammar", "label": "语法"},
        {"key": "vocabulary", "label": "词汇"},
        {"key": "paper", "label": "套题", "hidden": True},
    ]
}


def write_categories(root: Path) -> None:
    """笔记分类清单：删除只认它，测试里按真实仓库的形态铺一份。"""
    directory = root / "notes"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "categories.json").write_text(
        json.dumps(CATEGORIES_JSON, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def note_text(record_id: str) -> str:
    return "\n".join(
        [
            "## 基础信息",
            "",
            '<table style="border-collapse:collapse;width:auto">',
            '<colgroup><col width="150"><col></colgroup>',
            f"<tr><td>记录 ID / 试卷 ID</td><td>{record_id}</td></tr>",
            "<tr><td>目标知识点</td><td>demo</td></tr>",
            "</table>",
            "",
            "## 讲解",
            "",
        ]
    )


class NoteDeletionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name)
        self.store = RecordStore(self.root)
        self.store.initialize(empty_database())
        self.records = RecordService(self.store)
        self.deletions = NoteDeletionService(self.root, self.records)
        write_categories(self.root)

    def write_note(self, relative: str, text: str) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_delete_record_removes_it_and_bumps_the_revision(self) -> None:
        self.records.upsert(payload("errors", "first"))
        self.records.upsert(payload("errors", "second"))
        before = json.loads(self.store.category_path("errors").read_text(encoding="utf-8"))

        deleted = self.records.delete_record("errors:first")

        self.assertEqual(deleted["status"], "learning")
        self.assertEqual(deleted["category"], "errors")
        self.assertNotIn("errors:first", self.records.records())
        self.assertIn("errors:second", self.records.records())
        after = json.loads(self.store.category_path("errors").read_text(encoding="utf-8"))
        self.assertEqual(after["revision"], before["revision"] + 1)

    def test_delete_record_can_report_a_missing_record_without_error(self) -> None:
        with self.assertRaises(RecordError):
            self.records.delete_record("errors:missing")
        self.assertIsNone(self.records.delete_record("errors:missing", missing_ok=True))

    def test_delete_note_removes_the_note_and_its_record(self) -> None:
        self.records.upsert(payload("errors", "demo"))
        note = self.write_note("notes/errors/errors-demo.md", note_text("errors:demo"))

        result = self.deletions.delete("notes/errors/errors-demo.md")

        self.assertFalse(note.exists())
        self.assertEqual(result["note"], "notes/errors/errors-demo.md")
        self.assertEqual(result["record_id"], "errors:demo")
        self.assertIsNone(result["record_error"])
        self.assertEqual(result["record"]["file"], "learning-records/errors.json")
        self.assertFalse(result["record"]["mastered"])
        self.assertNotIn("errors:demo", self.records.records())

    def test_delete_note_from_the_mastered_archive_removes_record_too(self) -> None:
        """归档目录里的笔记也能删：分类取文件名前缀，记录照常一起删。"""
        self.records.upsert(payload("errors", "demo"))
        note = self.write_note(
            "notes/archived/errors-demo.md", note_text("errors:demo")
        )

        result = self.deletions.delete("notes/archived/errors-demo.md")

        self.assertFalse(note.exists())
        self.assertEqual(result["record_id"], "errors:demo")
        self.assertEqual(result["record"]["file"], "learning-records/errors.json")
        self.assertNotIn("errors:demo", self.records.records())

    def test_delete_note_can_keep_the_record(self) -> None:
        """只删 Markdown：记录留在库里，之后还能继续复习这个知识点。"""
        self.records.upsert(payload("errors", "demo"))
        note = self.write_note("notes/errors/errors-demo.md", note_text("errors:demo"))

        result = self.deletions.delete(
            "notes/errors/errors-demo.md", keep_record=True
        )

        self.assertFalse(note.exists())
        self.assertIsNone(result["record"])
        self.assertTrue(result["record_kept"])
        self.assertIsNone(result["record_error"])
        self.assertIn("errors:demo", self.records.records())

    def test_delete_note_with_keep_record_reports_when_there_was_no_record(self) -> None:
        """没有记录 ID 的笔记勾了保留也只是删 md，`record_kept` 不冒充「保留了一条记录」。"""
        self.write_note("notes/errors/errors-plain.md", note_text(""))

        result = self.deletions.delete(
            "notes/errors/errors-plain.md", keep_record=True
        )

        self.assertFalse(result["record_kept"])
        self.assertIsNone(result["record_error"])

    def test_delete_note_can_keep_the_note_and_delete_only_the_record(self) -> None:
        """只删记录：md 原样留着，记录退出复习库。"""
        self.records.upsert(payload("errors", "demo"))
        note = self.write_note("notes/errors/errors-demo.md", note_text("errors:demo"))

        result = self.deletions.delete(
            "notes/errors/errors-demo.md", keep_note=True
        )

        self.assertTrue(note.exists())
        self.assertFalse(result["note_deleted"])
        self.assertEqual(result["record"]["file"], "learning-records/errors.json")
        self.assertNotIn("errors:demo", self.records.records())

    def test_delete_note_refuses_to_keep_both_sides(self) -> None:
        with self.assertRaises(RecordError) as caught:
            self.deletions.delete(
                "notes/errors/errors-demo.md",
                keep_record=True,
                keep_note=True,
            )

        self.assertIn("nothing to delete", str(caught.exception))

    def test_delete_note_keep_note_refuses_when_the_note_has_no_record(self) -> None:
        """只删记录时找不到记录就是失败：不能让一次「只删记录」白按。"""
        note = self.write_note("notes/errors/errors-plain.md", note_text(""))

        with self.assertRaises(RecordError):
            self.deletions.delete(
                "notes/errors/errors-plain.md", keep_note=True
            )

        self.assertTrue(note.exists())

    def test_delete_note_points_a_mastered_record_at_the_mastered_file(self) -> None:
        self.records.upsert(payload("grammar", "demo"))
        for _ in range(3):
            self.records.complete_review("grammar:demo", 10)
        self.write_note("notes/grammar/grammar-demo.md", note_text("grammar:demo"))

        result = self.deletions.delete("notes/grammar/grammar-demo.md")

        self.assertEqual(result["record"]["file"], "mastered-learning-records/grammar.json")
        self.assertTrue(result["record"]["mastered"])
        self.assertNotIn("grammar:demo", self.records.records())

    def test_delete_note_keeps_the_record_when_the_id_does_not_match_the_file(self) -> None:
        self.records.upsert(payload("errors", "other"))
        note = self.write_note("notes/errors/errors-demo.md", note_text("errors:other"))

        result = self.deletions.delete("notes/errors/errors-demo.md")

        self.assertFalse(note.exists())
        self.assertIsNone(result["record"])
        self.assertIn("记录 ID 与笔记文件不一致", result["record_error"])
        # 错 ID 不能顺着删掉别人的知识点
        self.assertIn("errors:other", self.records.records())

    def test_delete_note_without_a_record_id_only_removes_the_note(self) -> None:
        note = self.write_note(
            "notes/usage/usage-demo.md",
            "## 讲解\n\nno basic table here\n",
        )

        result = self.deletions.delete("notes/usage/usage-demo.md")

        self.assertFalse(note.exists())
        self.assertEqual(result["record_id"], "")
        self.assertIsNone(result["record"])

    def test_delete_note_skips_paper_ids(self) -> None:
        note = self.write_note(
            "notes/paper/paper-demo.md", note_text("paper-2026-01-01-abc")
        )

        result = self.deletions.delete("notes/paper/paper-demo.md")

        self.assertFalse(note.exists())
        self.assertIsNone(result["record"])
        self.assertIsNone(result["record_error"])
        self.assertEqual(result["record_id"], "paper-2026-01-01-abc")

    def test_delete_note_rejects_paths_outside_the_notes_directory(self) -> None:
        self.write_note("README.md", "not a note\n")

        with self.assertRaises(RecordError):
            self.deletions.delete("README.md")
        with self.assertRaises(RecordError):
            self.deletions.delete("notes/../README.md")
        with self.assertRaises(RecordError):
            self.deletions.delete("notes/errors/other-demo.md")

    def test_delete_note_leaves_the_record_alone_when_the_file_cannot_be_removed(
        self,
    ) -> None:
        self.records.upsert(payload("errors", "demo"))
        self.write_note(
            "notes/errors/errors-demo.md", note_text("errors:demo")
        )

        with mock.patch.object(Path, "unlink", side_effect=OSError("read-only")):
            with self.assertRaises(RecordError) as caught:
                self.deletions.delete("notes/errors/errors-demo.md")

        self.assertIn("cannot delete note file", str(caught.exception))
        # md 没删掉，记录也不能先被删掉
        self.assertIn("errors:demo", self.records.records())

    def test_delete_note_rejects_a_missing_note(self) -> None:
        with self.assertRaises(RecordError):
            self.deletions.delete("notes/errors/errors-missing.md")

    def test_delete_note_refuses_when_the_category_list_is_missing(self) -> None:
        """破坏性操作读不到分类清单就拒绝，不猜一套兜底分类。"""
        note = self.write_note("notes/errors/errors-demo.md", note_text("errors:demo"))
        (self.root / "notes" / "categories.json").unlink()

        with self.assertRaises(RecordError) as caught:
            self.deletions.delete("notes/errors/errors-demo.md")

        self.assertIn("cannot read note categories", str(caught.exception))
        self.assertTrue(note.exists())

    def test_delete_note_restores_links_to_the_deleted_record(self) -> None:
        """两边都删之后，别处那条点空的双链要还原成它显示的原话。"""
        self.records.upsert(payload("errors", "demo"))
        self.write_note("notes/errors/errors-demo.md", note_text("errors:demo"))

        with mock.patch(
            "learning_records_tool.notes.cleanup_links",
            return_value={"ok": True, "changed": True, "removed": 2},
        ) as cleanup:
            result = self.deletions.delete("notes/errors/errors-demo.md")

        cleanup.assert_called_once_with(self.deletions.repo_root, ["errors:demo"])
        self.assertEqual(result["link_cleanup"]["removed"], 2)

    def test_delete_note_keep_record_still_restores_links(self) -> None:
        """记录留着、md 删掉：链接指向的笔记没了，同样点空，也要还原。"""
        self.records.upsert(payload("errors", "demo"))
        self.write_note("notes/errors/errors-demo.md", note_text("errors:demo"))

        with mock.patch(
            "learning_records_tool.notes.cleanup_links", return_value={"ok": True}
        ) as cleanup:
            self.deletions.delete("notes/errors/errors-demo.md", keep_record=True)

        cleanup.assert_called_once_with(self.deletions.repo_root, ["errors:demo"])

    def test_delete_note_keep_note_restores_links_because_the_record_is_gone(self) -> None:
        self.records.upsert(payload("errors", "demo"))
        self.write_note("notes/errors/errors-demo.md", note_text("errors:demo"))

        with mock.patch(
            "learning_records_tool.notes.cleanup_links", return_value={"ok": True}
        ) as cleanup:
            self.deletions.delete("notes/errors/errors-demo.md", keep_note=True)

        cleanup.assert_called_once_with(self.deletions.repo_root, ["errors:demo"])

    def test_delete_note_leaves_valid_links_alone_when_the_id_points_elsewhere(
        self,
    ) -> None:
        """ID 与文件对不上时记录还留着：它自己的笔记也许好好的，不能拆好链接。"""
        self.records.upsert(payload("errors", "other"))
        other = self.write_note("notes/errors/errors-other.md", note_text("errors:other"))
        self.write_note("notes/errors/errors-demo.md", note_text("errors:other"))

        with mock.patch(
            "learning_records_tool.notes.cleanup_links",
            return_value={"ok": True, "changed": False},
        ) as cleanup:
            result = self.deletions.delete("notes/errors/errors-demo.md")

        self.assertIsNotNone(result["record_error"])
        self.assertTrue(other.exists())
        cleanup.assert_called_once_with(self.deletions.repo_root, [""])

    def test_delete_note_survives_a_missing_note_script(self) -> None:
        """临时仓库里没有 note.py：收尾按跳过回报，删除本身照样成功。"""
        self.records.upsert(payload("errors", "demo"))
        self.write_note("notes/errors/errors-demo.md", note_text("errors:demo"))

        result = self.deletions.delete("notes/errors/errors-demo.md")

        self.assertTrue(result["note_deleted"])
        self.assertIsNone(result["link_cleanup"]["ok"])
        self.assertEqual(result["link_cleanup"]["skipped"], "note script not found")


class DeleteCliTest(unittest.TestCase):
    """CLI surface: my-dashboard 靠 stdout 的 JSON 与退出码判断结果。"""

    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name)
        store = RecordStore(self.root)
        store.initialize(empty_database())
        RecordService(store).upsert(payload("errors", "cli"))
        write_categories(self.root)
        self.note = self.root / "notes/errors/errors-cli.md"
        self.note.parent.mkdir(parents=True)
        self.note.write_text(note_text("errors:cli"), encoding="utf-8")

    def run_cli(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        environment = {**os.environ, "LEARN_ENGLISH_REPO_ROOT": str(self.root)}
        return subprocess.run(
            [sys.executable, str(SCRIPT), *arguments],
            capture_output=True,
            check=False,
            env=environment,
            text=True,
        )

    def test_delete_note_prints_json_and_removes_both(self) -> None:
        completed = self.run_cli(
            "delete-note", "--note", "notes/errors/errors-cli.md"
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertTrue(result["note_deleted"])
        self.assertEqual(result["record"]["file"], "learning-records/errors.json")
        self.assertFalse(self.note.exists())
        self.assertNotIn(
            "errors:cli",
            RecordService(RecordStore(self.root)).records(),
        )

    def test_delete_note_keep_record_removes_only_the_note(self) -> None:
        completed = self.run_cli(
            "delete-note",
            "--note",
            "notes/errors/errors-cli.md",
            "--keep-record",
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertTrue(result["note_deleted"])
        self.assertTrue(result["record_kept"])
        self.assertIsNone(result["record"])
        self.assertFalse(self.note.exists())
        self.assertIn("errors:cli", RecordService(RecordStore(self.root)).records())

    def test_delete_note_keep_note_removes_only_the_record(self) -> None:
        completed = self.run_cli(
            "delete-note",
            "--note",
            "notes/errors/errors-cli.md",
            "--keep-note",
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertFalse(result["note_deleted"])
        self.assertEqual(result["record"]["file"], "learning-records/errors.json")
        self.assertTrue(self.note.exists())
        self.assertNotIn("errors:cli", RecordService(RecordStore(self.root)).records())

    def test_delete_note_fails_loudly_on_an_unknown_note(self) -> None:
        completed = self.run_cli(
            "delete-note", "--note", "notes/errors/errors-gone.md"
        )

        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("note does not exist", completed.stderr)

    def test_delete_record_prints_the_file_it_changed(self) -> None:
        completed = self.run_cli("delete-record", "--id", "errors:cli")

        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertTrue(result["deleted"])
        self.assertEqual(result["file"], "learning-records/errors.json")

    def test_delete_record_reports_the_note_it_leaves_behind(self) -> None:
        completed = self.run_cli("delete-record", "--id", "errors:cli")

        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual(
            result["note_file"], "notes/errors/errors-cli.md"
        )

    def test_delete_record_reports_a_mastered_note_it_leaves_behind(self) -> None:
        """笔记归档后也要报出来：删记录不该悄悄留下一份没人认领的 md。"""
        archived = self.root / "notes/archived/errors-cli.md"
        archived.parent.mkdir(parents=True, exist_ok=True)
        self.note.rename(archived)

        completed = self.run_cli("delete-record", "--id", "errors:cli")

        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual(
            result["note_file"], "notes/archived/errors-cli.md"
        )

    def test_delete_note_strict_turns_a_record_failure_into_a_non_zero_exit(self) -> None:
        # 笔记里的 ID 指向别人：md 会删掉，记录保留并回 record_error
        self.note.write_text(note_text("errors:other"), encoding="utf-8")

        completed = self.run_cli(
            "delete-note", "--note", "notes/errors/errors-cli.md", "--strict"
        )

        self.assertEqual(completed.returncode, 1)
        result = json.loads(completed.stdout)
        # md 确实删了，退出码只反映「记录没删成」这半截
        self.assertTrue(result["note_deleted"])
        self.assertIn("记录 ID 与笔记文件不一致", result["record_error"])
        self.assertFalse(result["ok"])


class CleanupLinksTest(unittest.TestCase):
    """`cleanup_links` 只负责触发 note.py，并把它的结果原样带回去。"""

    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name)

    def stub_script(self, body: str) -> Path:
        script = (
            self.root / "skills" / "take-english-study-notes" / "scripts" / "note.py"
        )
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(body, encoding="utf-8")
        return script

    def test_cleanup_hands_every_record_id_to_the_note_script(self) -> None:
        self.stub_script(
            "import json, sys\n"
            "print(json.dumps({'ok': True, 'changed': False, 'removed': 0,"
            " 'record_ids': sys.argv[3::2]}))\n"
        )

        result = cleanup_links(self.root, ["errors:first", "errors:first", "phrases:x"])

        self.assertTrue(result["ok"])
        # 同一个 ID 只传一次；空串丢掉，免得把 `--record ''` 喂给脚本
        self.assertEqual(result["record_ids"], ["errors:first", "phrases:x"])

    def test_cleanup_reports_a_missing_script_as_skipped(self) -> None:
        result = cleanup_links(self.root, ["errors:first"])

        self.assertIsNone(result["ok"])
        self.assertEqual(result["skipped"], "note script not found")

    def test_cleanup_keeps_the_failure_out_of_the_deletion_result(self) -> None:
        self.stub_script(
            "import json, sys\n"
            "print(json.dumps({'ok': False, 'error': 'boom'}))\n"
            "sys.exit(1)\n"
        )

        result = cleanup_links(self.root, ["errors:first"])

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "boom")

    def test_cleanup_without_records_does_nothing(self) -> None:
        result = cleanup_links(self.root, ["", ""])

        self.assertTrue(result["ok"])
        self.assertFalse(result["changed"])


if __name__ == "__main__":
    unittest.main()
