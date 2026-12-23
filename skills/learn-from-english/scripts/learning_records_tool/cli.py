"""Command-line interface for the versioned learning-record service."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .cache import DEFAULT_MAX_AGE_SECONDS, get_snapshot, git_head
from .menu import annotate_writes
from .models import CATEGORIES, STATUSES, RecordError, record_id
from .notes import NoteDeletionService, cleanup_links, note_path_candidates
from .papers import PAPER_STATUSES, PaperService
from .round_flow import finish_round
from .service import RecordService
from .store import RecordStore

# `list --status all` 的哨兵值：定位一条已知记录时要跨状态查，不能只查 learning。
ALL_STATUSES = "all"


def find_repo_root() -> Path:
    """仓库根：先认 ``LEARN_ENGLISH_REPO_ROOT``，再向上找 ``contract.json`` 哨兵。"""
    override = os.environ.get("LEARN_ENGLISH_REPO_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "contract.json").is_file():
            return parent
    return here.parents[4]


REPO_ROOT = find_repo_root()


def service() -> RecordService:
    return RecordService(RecordStore(REPO_ROOT))


def paper_service() -> PaperService:
    return PaperService(RecordStore(REPO_ROOT))


def note_deletion_service() -> NoteDeletionService:
    return NoteDeletionService(REPO_ROOT, service())



def read_input(path: str) -> Any:
    try:
        if path == "-":
            return json.load(sys.stdin)
        with Path(path).open(encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise RecordError(f"cannot read valid JSON input: {exc}") from exc


def payload_from_upsert(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "category": args.category,
        "key": args.key,
        "title": args.title,
        "explanation": args.explanation,
        "source": args.source,
        "example": args.example,
        "tags": args.tag,
    }


def handle_upsert(args: argparse.Namespace) -> dict[str, Any]:
    return service().upsert(payload_from_upsert(args))


def handle_batch_upsert(args: argparse.Namespace) -> dict[str, Any]:
    payload = read_input(args.input)
    records = payload.get("records") if isinstance(payload, dict) else payload
    if not isinstance(records, list):
        raise RecordError("batch input must be an array or an object containing records")
    return service().batch_upsert(
        records, dry_run=args.dry_run, expected_revision=args.expected_revision,
        origin=args.error_origin,
    )


def handle_learn_round(args: argparse.Namespace) -> dict[str, Any]:
    from .teaching import learn_round

    return learn_round(read_input(args.input), service(), dry_run=args.dry_run)


def handle_merge(args: argparse.Namespace) -> dict[str, Any]:
    return service().merge_records(
        args.target,
        args.source,
        title=args.title,
        explanation=args.explanation,
        source=args.record_source,
        example=args.example,
    )


def handle_recategorize(args: argparse.Namespace) -> dict[str, Any]:
    """把一条记录换到另一个分类：状态与逐次历史原样带走，不新建空白记录。"""
    return service().recategorize(args.id, args.category, key=args.key)


def handle_retitle(args: argparse.Namespace) -> dict[str, Any]:
    """改一条记录的标题：只动标题，状态与逐次历史不动。"""
    return service().retitle(args.id, args.title)


def handle_delete_record(args: argparse.Namespace) -> dict[str, Any]:
    """删一条记录：笔记文件不归这里管，只动记录库。

    笔记文件不在这里删，但会顺手告诉调用方它还在不在：记录没了、笔记还留着，
    这篇就从「记录的副本」变成指向空记录的孤儿，需要人决定要不要一起删。
    """
    deleted = service().delete_record(args.id)
    if deleted is None:  # missing_ok 默认 False，缺记录会抛错，这里只做类型兜底
        raise RecordError(f"record does not exist: {args.id}")
    result: dict[str, Any] = {**deleted, "deleted": True}
    key = deleted.get("key")
    if key:
        # 路径规则只由 notes 模块给，别在这里再拼一遍；归档目录里的同一篇也要认出来
        note_file = next(
            (
                candidate
                for candidate in note_path_candidates(
                    REPO_ROOT, deleted["category"], key
                )
                if candidate.is_file()
            ),
            None,
        )
        if note_file is not None:
            result["note_file"] = note_file.relative_to(REPO_ROOT).as_posix()
    # 记录删了但笔记还留着时，记录这一半照样点不过去：别处的双链要还原成原文，
    # 否则每写一次 `note.py check --all` 都报「指向不存在的记录」。
    result["link_cleanup"] = cleanup_links(REPO_ROOT, [args.id])
    return result


def handle_delete_note(args: argparse.Namespace) -> dict[str, Any]:
    """删一篇笔记，连同它记录 ID 指到的那条记录；``--keep-record`` / ``--keep-note`` 各留一边。"""
    result = note_deletion_service().delete(
        args.note,
        keep_record=args.keep_record,
        keep_note=args.keep_note,
    )
    if args.strict and result.get("record_error"):
        # 默认退出码 0：md 已经删了，记录失败只是要带给调用方的中间状态。
        # `--strict` 时把它当失败，供人工或别的脚本按退出码判断。
        result["ok"] = False
    return result


def handle_encounter(args: argparse.Namespace) -> dict[str, Any]:
    return service().encounter(args.id)


def handle_complete_review(args: argparse.Namespace) -> dict[str, Any]:
    payload = read_input(args.input)
    if not isinstance(payload, dict):
        raise RecordError("complete-review input must be an object")
    errors = payload.get("errors", [])
    if not isinstance(errors, list):
        raise RecordError("complete-review errors must be an array")
    if isinstance(payload.get("score"), bool):
        raise RecordError("complete-review score must be a number")
    try:
        score = float(payload.get("score", -1))
    except (TypeError, ValueError) as exc:
        raise RecordError("complete-review score must be a number") from exc
    claim_owner = payload.get("claim_owner")
    claim_token = payload.get("claim_token")
    if claim_owner is not None and not isinstance(claim_owner, str):
        raise RecordError("complete-review claim_owner must be a string")
    if claim_token is not None and not isinstance(claim_token, str):
        raise RecordError("complete-review claim_token must be a string")
    return service().complete_review(
        str(payload.get("id", "")),
        score,
        errors,
        claim_owner=claim_owner,
        claim_token=claim_token,
        round_id=payload.get("round_id"),
    )


def handle_rescore(args: argparse.Namespace) -> dict[str, Any]:
    return service().rescore(args.id, args.score)


def handle_review(args: argparse.Namespace, expected_status: str | None = None) -> dict[str, Any]:
    identifier = record_id(args.category, args.key)
    return service().complete_review(
        identifier, args.score, expected_status=expected_status
    )


def handle_list(args: argparse.Namespace) -> list[dict[str, Any]]:
    status = None if args.status == ALL_STATUSES else args.status
    return _maybe_brief(
        service().list_records(category=args.category, status=status), args.brief
    )


def handle_legacy_list(args: argparse.Namespace, status: str) -> list[dict[str, Any]]:
    return _maybe_brief(service().list_records(status=status), getattr(args, "brief", False))


def _maybe_brief(
    records: list[dict[str, Any]], brief: bool
) -> list[dict[str, Any]]:
    """Drop review history and scheduling noise when a list is only a chooser."""
    if not brief:
        return records
    return [
        {
            key: record.get(key)
            for key in (
                "id",
                "category",
                "status",
                "title",
                "explanation",
                "source",
                "example",
                "mastery_score",
                "review_count",
                "lapse_count",
            )
        }
        for record in records
    ]


def handle_search(args: argparse.Namespace) -> list[dict[str, Any]]:
    statuses = set(args.status) if args.status else None
    return service().search(args.query, statuses, brief=args.brief, limit=args.limit)


def handle_summary(args: argparse.Namespace) -> list[dict[str, Any]]:
    counts = service().summary()["by_status"]
    result = []
    for category in CATEGORIES:
        item = {"category": category, "count": counts["learning"][category]}
        if args.include_familiar:
            item["familiar_count"] = counts["familiar"][category]
        if args.include_mastered:
            item["mastered_count"] = counts["mastered"][category]
        if args.include_familiar or args.include_mastered:
            item["total_count"] = sum(
                int(item.get(field, 0))
                for field in ("count", "familiar_count", "mastered_count")
            )
        result.append(item)
    return result


def handle_menu(args: argparse.Namespace) -> dict[str, Any]:
    return service().menu(
        args.context,
        focus=args.focus,
        current_exercise_explained=args.current_exercise_explained,
        has_answer_errors=args.has_answer_errors,
        grammar_explained=args.grammar_explained,
        focus_only=args.focus_only,
        pinned_record=args.pinned_record,
        also=args.also,
    )


def handle_next_review(args: argparse.Namespace) -> dict[str, Any]:
    return service().next_review(
        categories=args.category,
        path=args.path,
        status=args.status,
        randomize=args.random,
        due_only=args.due_only,
        claim_owner=args.claim_owner,
        record_id=args.record_id,
    )


def handle_release_claim(args: argparse.Namespace) -> dict[str, Any]:
    return service().release_claim(
        args.id,
        claim_owner=args.claim_owner,
        claim_token=args.claim_token,
    )


def handle_error_clusters(args: argparse.Namespace) -> dict[str, Any]:
    return service().error_pattern_clusters(
        minimum_size=args.minimum_size
    )


def handle_error_cluster_get(args: argparse.Namespace) -> dict[str, Any]:
    return service().error_cluster_records(
        args.id,
        unclustered=args.unclustered,
        limit=args.limit,
        minimum_size=args.minimum_size,
    )


def handle_review_round(args: argparse.Namespace) -> dict[str, Any]:
    """Score, write the note, validate it and build the menu in one call.

    Keeps the same writes and the same checks as the separate commands; it only
    removes the round trips between them.
    """
    payload = read_input(args.input)
    if not isinstance(payload, dict):
        raise RecordError("review-round input must be an object")
    return finish_round(payload, service(), REPO_ROOT)


def handle_paper_create(args: argparse.Namespace) -> dict[str, Any]:
    return paper_service().create(read_input(args.input))


def handle_paper_get(args: argparse.Namespace) -> dict[str, Any]:
    return paper_service().get(args.paper_id, args.attempt_id)


def handle_paper_list(args: argparse.Namespace) -> Any:
    return paper_service().list(args.status, randomize=args.random)


def handle_paper_submit(args: argparse.Namespace) -> dict[str, Any]:
    return paper_service().submit(read_input(args.input))


def handle_paper_complete(args: argparse.Namespace) -> dict[str, Any]:
    return paper_service().complete(read_input(args.input))


def handle_paper_menu(args: argparse.Namespace) -> list[dict[str, Any]]:
    return annotate_writes(paper_service().menu_options())


def handle_snapshot(args: argparse.Namespace) -> dict[str, Any]:
    """One cheap answer to "where does the repository stand right now?".

    Replaces a round of ``ls``/``grep``/``git log`` calls: commit hash, note
    file index, and the record→note mapping come from a cached snapshot that
    is rebuilt only when missing or older than ``--max-age``.
    """
    snapshot = get_snapshot(REPO_ROOT, refresh=args.refresh, max_age=args.max_age)
    age = float(snapshot.get("age_seconds") or 0.0)
    live_head = git_head(REPO_ROOT)
    payload: dict[str, Any] = {
        "git_head": snapshot.get("git_head"),
        "live_git_head": live_head,
        "head_drift": snapshot.get("git_head") != live_head,
        "generated_at": snapshot.get("generated_at"),
        "age_seconds": age,
        "max_age_seconds": args.max_age,
        "source": snapshot.get("source"),
        "stale": age > args.max_age,
        "counts": snapshot.get("counts", {}),
        "hint": (
            "read-only view for this session; a write through note.append/"
            "append_section/replace refreshes it automatically, so do not "
            "re-run git status/diff before a read-only display. When "
            "head_drift is true the working tree moved on: run --refresh "
            "before a write, not before a display"
        ),
    }
    if args.record:
        payload["record_file"] = snapshot.get("record_files", {}).get(args.record)
    if args.notes:
        payload["notes"] = snapshot.get("notes", {})
    return payload


def handle_record_tracking(args: argparse.Namespace) -> dict[str, Any]:
    """Read-only tracking values for one record or paper, used by the notes skill.

    The note writer lives in the ``take-english-study-notes`` skill; it must not re-derive
    these fields itself, so this command is the single contract for record facts.
    """
    context = service().note_context(args.id)
    return {
        "id": args.id,
        "tracking": context.get("tracking", {}),
        "title": context.get("title"),
    }



def parse_period(value: str) -> int:
    normalized = value.strip().casefold()
    if normalized.endswith("d"):
        normalized = normalized[:-1]
    try:
        days = int(normalized)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("period must look like 30d") from exc
    if days <= 0:
        raise argparse.ArgumentTypeError("period must be positive")
    return days


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    upsert = subparsers.add_parser("upsert", help="add or encounter one record")
    upsert.add_argument("--category", required=True, choices=CATEGORIES)
    upsert.add_argument("--key")
    upsert.add_argument("--title", required=True)
    upsert.add_argument("--explanation", required=True)
    upsert.add_argument("--source", required=True)
    upsert.add_argument("--example", default="")
    upsert.add_argument("--tag", action="append", default=[])
    upsert.set_defaults(handler=handle_upsert)

    batch = subparsers.add_parser("batch-upsert", help="add multiple records in one coordinated write")
    batch.add_argument("--input", required=True, help="JSON file path or - for stdin")
    batch.add_argument("--dry-run", action="store_true")
    batch.add_argument("--expected-revision", type=int)
    batch.add_argument("--error-origin", choices=("exercise", "daily-output", "dialogue"))
    batch.set_defaults(handler=handle_batch_upsert)

    report = subparsers.add_parser("mistakes", help="rank demonstrated errors across categories")
    report.set_defaults(handler=lambda args: service().mistake_report())

    learn = subparsers.add_parser("learn-round", help="save teaching points, explanations and menu")
    learn.add_argument("--input", required=True)
    learn.add_argument("--dry-run", action="store_true")
    learn.set_defaults(handler=handle_learn_round)

    merge = subparsers.add_parser("merge", help="merge duplicate records into one target")
    merge.add_argument("--target", required=True)
    merge.add_argument("--source", action="append", required=True)
    merge.add_argument("--title")
    merge.add_argument("--explanation")
    merge.add_argument("--record-source")
    merge.add_argument("--example")
    merge.set_defaults(handler=handle_merge)

    recategorize = subparsers.add_parser(
        "recategorize",
        help="move one record into another category, keeping its history",
    )
    recategorize.add_argument("--id", required=True, help="<category>:<key>")
    recategorize.add_argument("--category", required=True, help="target category")
    recategorize.add_argument("--key", help="target key (defaults to the current key)")
    recategorize.set_defaults(handler=handle_recategorize)

    correct = subparsers.add_parser(
        "correct-text", help="correct existing teaching text without recording another encounter"
    )
    correct.add_argument("--input", required=True, help="JSON object keyed by record ID, or - for stdin")
    correct.set_defaults(handler=lambda args: service().correct_text(read_input(args.input)))

    retitle = subparsers.add_parser(
        "retitle",
        help="change one record's title (the note's 目标知识点) without touching its history",
    )
    retitle.add_argument("--id", required=True, help="<category>:<key>")
    retitle.add_argument(
        "--title",
        required=True,
        help="new title; widen it to every member the note actually explains",
    )
    retitle.set_defaults(handler=handle_retitle)

    delete_record = subparsers.add_parser(
        "delete-record",
        help="delete one record (learning or mastered); the note file is not touched",
    )
    delete_record.add_argument("--id", required=True, help="<category>:<key>")
    delete_record.set_defaults(handler=handle_delete_record)

    delete_note = subparsers.add_parser(
        "delete-note",
        help="delete one review note together with the record its 记录 ID points at",
    )
    delete_note.add_argument(
        "--note",
        required=True,
        help="repo-relative note path, e.g. notes/errors/errors-foo.md",
    )
    delete_note.add_argument(
        "--strict",
        action="store_true",
        help="exit 1 when the note was deleted but its record could not be",
    )
    delete_note.add_argument(
        "--keep-record",
        action="store_true",
        help="delete only the note file and keep the record it points at",
    )
    delete_note.add_argument(
        "--keep-note",
        action="store_true",
        help="delete only the record the note points at and keep the note file",
    )
    delete_note.set_defaults(handler=handle_delete_note)

    encounter = subparsers.add_parser("encounter", help="record another learning encounter")
    encounter.add_argument("--id", required=True)
    encounter.set_defaults(handler=handle_encounter)

    complete = subparsers.add_parser(
        "complete-review", help="score a record and add demonstrated errors in one coordinated write"
    )
    complete.add_argument("--input", required=True, help="JSON file path or - for stdin")
    complete.set_defaults(handler=handle_complete_review)

    round_flow = subparsers.add_parser(
        "review-round",
        help=(
            "finish a scored round in one call: complete-review, note write, "
            "note check and the follow-up menu"
        ),
    )
    round_flow.add_argument("--input", required=True, help="JSON file path or - for stdin")
    round_flow.set_defaults(handler=handle_review_round)

    rescore = subparsers.add_parser(
        "rescore", help="correct the most recent review score of one record"
    )
    rescore.add_argument("--id", required=True)
    rescore.add_argument("--score", required=True, type=float)
    rescore.set_defaults(handler=handle_rescore)

    for command, expected_status in (("review", "learning"), ("familiar-review", "familiar")):
        review = subparsers.add_parser(command, help=f"score one {expected_status} record")
        review.add_argument("--category", required=True, choices=CATEGORIES)
        review.add_argument("--key", required=True)
        review.add_argument("--score", required=True, type=float)
        review.set_defaults(
            handler=lambda args, status=expected_status: handle_review(args, status)
        )

    listing = subparsers.add_parser("list", help="list records")
    listing.add_argument("--category", choices=CATEGORIES)
    listing.add_argument(
        "--status",
        choices=(*STATUSES, ALL_STATUSES),
        default="learning",
        help=(
            "限制记录状态；默认只列 learning。定位一条已知记录（按 id 找 title/status）"
            f"时必须传 {ALL_STATUSES}，否则 familiar 与 mastered 记录会被静默漏掉"
        ),
    )
    listing.add_argument(
        "--brief", action="store_true", help="omit review history and scheduling timestamps"
    )
    listing.set_defaults(handler=handle_list)
    familiar = subparsers.add_parser("familiar-list", help="list familiar records")
    familiar.add_argument(
        "--brief", action="store_true", help="omit review history and scheduling timestamps"
    )
    familiar.set_defaults(handler=lambda args: handle_legacy_list(args, "familiar"))
    mastered = subparsers.add_parser("mastered-list", help="list mastered records")
    mastered.add_argument(
        "--brief", action="store_true", help="omit review history and scheduling timestamps"
    )
    mastered.set_defaults(handler=lambda args: handle_legacy_list(args, "mastered"))

    search = subparsers.add_parser("search", help="search record content")
    search.add_argument("--query", required=True)
    search.add_argument(
        "--status",
        action="append",
        choices=STATUSES,
        default=[],
        help="limit results to one or more statuses; defaults to all statuses",
    )
    search.add_argument("--brief", action="store_true", help="omit full history and long text")
    search.add_argument("--limit", type=int, help="maximum number of matching points")
    search.set_defaults(handler=handle_search)

    summary = subparsers.add_parser("summary", help="summarize record counts")
    summary.add_argument("--include-familiar", action="store_true")
    summary.add_argument("--include-mastered", action="store_true")
    summary.set_defaults(handler=handle_summary)

    menu = subparsers.add_parser("menu", help="build a context-aware menu")
    menu.add_argument(
        "--context",
        choices=("initial", "review-complete", "learn"),
        default="initial",
    )
    menu.add_argument("--focus", help="current English target used in follow-up labels")
    menu.add_argument(
        "--current-exercise-explained",
        action="store_true",
        help="hide the error-explanation option after it has already been used",
    )
    menu.add_argument(
        "--has-answer-errors",
        action="store_true",
        help="show the error-explanation option after a reviewed answer has mistakes",
    )
    menu.add_argument(
        "--grammar-explained",
        action="store_true",
        help="learn context only: drop the generic grammar-entry option",
    )
    menu.add_argument(
        "--focus-only",
        action="store_true",
        help="keep only the knowledge point's own actions (note-path entry)",
    )
    menu.add_argument(
        "--pinned-record",
        help="record id this menu is scoped to; also adds the pinned review option",
    )
    menu.add_argument("--also", action="append", default=[], help="another point taught this round")
    menu.set_defaults(handler=handle_menu)

    next_review = subparsers.add_parser("next-review", help="select a scheduled record")
    next_review.add_argument("--category", action="append", choices=CATEGORIES, default=[])
    next_review.add_argument("--path")
    review_status = next_review.add_mutually_exclusive_group()
    review_status.add_argument("--status", choices=STATUSES, default="learning")
    review_status.add_argument(
        "--familiar", action="store_const", const="familiar", dest="status"
    )
    review_status.add_argument(
        "--mastered", action="store_const", const="mastered", dest="status"
    )
    next_review.add_argument("--random", action="store_true")
    next_review.add_argument(
        "--id",
        dest="record_id",
        help="pin the draw to this record instead of the schedule",
    )
    next_review.add_argument("--due-only", action="store_true")
    next_review.add_argument("--claim-owner")
    next_review.set_defaults(handler=handle_next_review)

    release_claim = subparsers.add_parser(
        "release-claim", help="release an active review claim"
    )
    release_claim.add_argument("--id", required=True)
    release_claim.add_argument("--claim-owner", required=True)
    release_claim.add_argument("--claim-token", required=True)
    release_claim.set_defaults(handler=handle_release_claim)

    error_clusters = subparsers.add_parser(
        "error-clusters", help="group similar error records for focused review"
    )
    error_clusters.add_argument("--minimum-size", type=int, default=2)
    error_clusters.set_defaults(handler=handle_error_clusters)

    cluster_get = subparsers.add_parser(
        "error-cluster-get", help="load the practice material for one error cluster"
    )
    group = cluster_get.add_mutually_exclusive_group(required=True)
    group.add_argument("--id", help="cluster id returned by error-clusters")
    group.add_argument(
        "--unclustered", action="store_true", help="load unclustered error records"
    )
    cluster_get.add_argument("--limit", type=int, default=None)
    cluster_get.add_argument(
        "--minimum-size",
        type=int,
        default=2,
        help="must match the value used when error-clusters built the ids",
    )
    cluster_get.set_defaults(handler=handle_error_cluster_get)

    duplicates = subparsers.add_parser(
        "duplicates", help="list near-duplicate records that are worth merging"
    )
    duplicates.add_argument("--threshold", type=float, default=0.85)
    duplicates.add_argument("--category", choices=CATEGORIES)
    duplicates.set_defaults(
        handler=lambda args: service().duplicate_candidates(
            threshold=args.threshold, category=args.category
        )
    )

    paper_create = subparsers.add_parser("paper-create", help="persist one generated exam paper")
    paper_create.add_argument("--input", required=True, help="JSON file path or - for stdin")
    paper_create.set_defaults(handler=handle_paper_create)

    paper_get = subparsers.add_parser("paper-get", help="read a paper and optional attempt")
    paper_get.add_argument("--paper-id", required=True)
    paper_get.add_argument("--attempt-id")
    paper_get.set_defaults(handler=handle_paper_get)

    paper_list = subparsers.add_parser("paper-list", help="list persisted exam papers")
    paper_list.add_argument("--status", choices=PAPER_STATUSES)
    paper_list.add_argument("--random", action="store_true")
    paper_list.set_defaults(handler=handle_paper_list)

    paper_submit = subparsers.add_parser("paper-submit", help="save incremental paper answers")
    paper_submit.add_argument("--input", required=True, help="JSON file path or - for stdin")
    paper_submit.set_defaults(handler=handle_paper_submit)

    paper_complete = subparsers.add_parser(
        "paper-complete", help="grade a paper attempt and record demonstrated errors"
    )
    paper_complete.add_argument("--input", required=True, help="JSON file path or - for stdin")
    paper_complete.set_defaults(handler=handle_paper_complete)

    paper_menu = subparsers.add_parser("paper-menu", help="build shared paper-history menu options")
    paper_menu.set_defaults(handler=handle_paper_menu)

    snapshot = subparsers.add_parser(
        "snapshot",
        help="one cheap read-only answer: HEAD, note index, record->note map",
    )
    snapshot.add_argument(
        "--refresh", action="store_true", help="rebuild even when the cache is fresh"
    )
    snapshot.add_argument(
        "--max-age",
        type=float,
        default=DEFAULT_MAX_AGE_SECONDS,
        help="seconds the cached view stays valid (default 1800 = 30 minutes)",
    )
    snapshot.add_argument(
        "--record", help="resolve one record id to the note file that tracks it"
    )
    snapshot.add_argument(
        "--notes", action="store_true", help="include the per-file block/section index"
    )
    snapshot.set_defaults(handler=handle_snapshot)

    tracking = subparsers.add_parser(
        "record-tracking",
        help="read-only tracking values (记录 ID / 目标知识点 / 累计复习次数 / 下次复习 / 状态 · 得分) for one record",
    )
    tracking.add_argument("--id", required=True, help="<category>:<key> or paper_id")
    tracking.set_defaults(handler=handle_record_tracking)


    history = subparsers.add_parser("history", help="show one record's review history")
    history.add_argument("--id", required=True)
    history.set_defaults(handler=lambda args: service().history(args.id))
    stats = subparsers.add_parser("stats", help="show review statistics")
    stats.add_argument("--period", default=30, type=parse_period)
    stats.set_defaults(handler=lambda args: service().stats(args.period))

    validate = subparsers.add_parser("validate", help="validate the canonical database")
    validate.set_defaults(handler=lambda args: service().validate())
    repair = subparsers.add_parser("repair", help="repair unambiguous record issues")
    repair.add_argument("--dry-run", action="store_true")
    repair.set_defaults(handler=lambda args: service().repair(dry_run=args.dry_run))
    backfill_streak = subparsers.add_parser(
        "backfill-mastered-streak",
        help="credit the entry 10 to legacy mastered records (idempotent)",
    )
    backfill_streak.add_argument("--dry-run", action="store_true")
    backfill_streak.set_defaults(
        handler=lambda args: service().backfill_mastered_streak(dry_run=args.dry_run)
    )
    migrate = subparsers.add_parser("migrate-v2", help="migrate legacy record directories")
    migrate.add_argument("--dry-run", action="store_true")
    migrate.set_defaults(handler=lambda args: service().migrate_legacy(dry_run=args.dry_run))
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        result = args.handler(args)
    except (RecordError, ValueError) as exc:
        parser.error(str(exc))
    exit_code = 0
    if isinstance(result, dict):
        check = result.get("check")
        if isinstance(check, dict):
            # 写入是否成功看 appended / replaced，是否合规看 check.ok。
            # 用 note_status 把两者分开，避免 ok:true 配退出码 1 被读成写入失败。
            check_ok = check.get("ok")
            result["check_ok"] = check_ok
            result["note_status"] = (
                "valid"
                if check_ok is True
                else "invalid"
                if check_ok is False
                else "unverified"
            )
            if check_ok is False:
                exit_code = 1
    json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    if isinstance(result, dict) and result.get("ok") is False:
        return 1
    if args.command == "validate" and not result.get("valid", False):
        return 1
    return exit_code
