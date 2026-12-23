"""Coordinate one teaching batch. Only note.py may write the Markdown."""
from __future__ import annotations

from typing import Any

from .models import RecordError
from .notes import note_path_candidates, record_id_from_text
from .round_flow import note_cli_path, run_note
from .service import RecordService


def learn_round(payload: Any, service: RecordService, *, dry_run: bool) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise RecordError("learn-round input must be an object")
    records = payload.get("records")
    if not isinstance(records, list) or not 1 <= len(records) <= 4:
        raise RecordError("provide 1 to 4 records")
    preview = service.batch_upsert(records, dry_run=True)
    ids = [row["id"] for row in preview["results"]]
    if len(set(ids)) != len(ids):
        raise RecordError("combine repeated ids before teaching")
    menu = payload.get("menu")
    if menu is not None:
        if (not isinstance(menu, dict) or not isinstance(menu.get("focus"), str)
                or not isinstance(menu.get("grammar_explained", False), bool)
                or not menu["focus"].strip() or menu.get("id", ids[0]) not in ids):
            raise RecordError("menu requires a focus and must target this batch")
    notes = payload.get("notes", {})
    if not isinstance(notes, dict) or not set(notes).issubset(ids):
        raise RecordError("notes must be keyed by ids in this batch")
    for key, content in notes.items():
        if not isinstance(content, str) or record_id_from_text(content) != key:
            raise RecordError(f"note content must include the matching record id: {key}")
    if dry_run:
        return preview

    revision = payload.get("expected_revision")
    if type(revision) is not int or revision != preview["revision"]:
        raise RecordError("run learn-round --dry-run and supply the current expected_revision")
    root = service.store.repo_root
    cli = note_cli_path(root) if notes else None
    saved = service.batch_upsert(records, expected_revision=revision)
    result = {"ok": True, "records": saved, "notes": {}, "failures": {}}
    for key, content in notes.items():
        regular, archived = note_path_candidates(root, *key.split(":", 1))
        path = archived if archived.is_file() else regular
        name = path.relative_to(root).as_posix()
        try:
            args = ["explain", "--file", name, "--content-file", "-", "--check"]
            if path.exists():
                index = run_note(cli, ["sections", "--file", name])
                if index.get("record_id") != key:
                    raise RecordError(f"existing note id differs: {name}")
                if not index["has_explanation"]:
                    args.append("--update")
            written = run_note(cli, args, content)
            result["notes"][key] = written
            if written.get("note_status") == "invalid":
                result["failures"][key] = "saved but invalid; repair the note"
        except (RecordError, OSError) as exc:
            result["failures"][key] = str(exc)
    if menu:
        try:
            result["menu"] = service.menu(
                "learn", focus=menu["focus"], grammar_explained=menu.get("grammar_explained", False),
                also=[key for key in ids if key != menu.get("id", ids[0])],
            )
        except (RecordError, OSError) as exc:
            result["failures"]["menu"] = str(exc)
    if result["failures"]:
        result.update(ok=False, hint="Records saved. Retry only the failed note or menu step.")
    return result
