"""Application services for learning-record workflows."""

from __future__ import annotations

import json
import os
import re
import uuid
from collections import Counter
from difflib import SequenceMatcher
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from .menu import REVIEW_PATHS, annotate_writes, build_menu, counts_for
from .models import (
    CATEGORIES,
    RecordError,
    empty_database,
    new_record,
    normalize_tags,
    now_iso,
    parse_timestamp,
    record_id,
    validate_database,
)
from .scheduler import (
    MASTERED_AUTO_DELETE_TEN_COUNT,
    REQUIRED_MASTERY_TEN_COUNT,
    interval_days,
    review_priority,
    schedule_review,
    status_for_score,
    ten_score_count,
)
from .store import RecordStore


LEGACY_LOCATIONS = {
    "learning-records": "learning",
    "familiar-learning-records": "familiar",
    "mastered-learning-records": "mastered",
}
REVIEW_CLAIM_TTL = timedelta(minutes=45)
NEW_ITEM_REVIEW_INTERVAL = 4

# 完整表达找不到时退回按词检索：查询里多带一个词
# （把 `can't stand` 写成 `cant stand doing`）不该让整条检索归零。
SEARCH_STOPWORDS = frozenset(
    {
        "a", "an", "the", "to", "of", "in", "on", "at", "for", "and", "or", "but",
        "is", "are", "was", "were", "be", "been", "being", "do", "does", "did",
        "it", "this", "that", "with", "from", "not", "no", "can", "cannot",
        "could", "would", "should", "will", "may", "might", "must", "i", "you", "he",
        "she", "they", "we", "my", "your", "his", "her", "their", "our", "as", "if",
        "when", "while", "than", "then", "so", "such", "sth", "sb", "someone",
        "something",
    }
)
TOKEN_SEARCH_RESULT_LIMIT = 15
# 新建记录时给出的“疑似同知识点”提示阈值：低于它不提醒，高于它交给调用方核对。
DEDUPE_ADVISORY_SIMILARITY = 0.55


class RecordService:
    def __init__(self, store: RecordStore):
        self.store = store

    def records(self) -> dict[str, dict[str, Any]]:
        return self.store.read()["records"]

    @staticmethod
    def _normalized_similarity_text(value: str | None) -> str:
        normalized = (value or "").casefold()
        return re.sub(r"[\W_]+", "", normalized, flags=re.UNICODE)

    @classmethod
    def _text_similarity(cls, left: str | None, right: str | None) -> float:
        return SequenceMatcher(
            None, cls._normalized_similarity_text(left), cls._normalized_similarity_text(right)
        ).ratio()

    @staticmethod
    def _search_text(text: str) -> str:
        text = text.casefold().replace("’", "").replace("'", "")
        # 历史 slug 把缩略词拆成了 can-t / couldn-t。
        text = re.sub(r"(?<=[a-z])-t\b", "t", text)
        return re.sub(r"[\W_]+", " ", text).strip()

    @classmethod
    def _possible_duplicates(
        cls, records: dict[str, dict[str, Any]], candidate: dict[str, Any], *, limit: int = 3
    ) -> list[dict[str, Any]]:
        """同分类里标题足够像的既有记录：给调用方一个“可能是同一个知识点”的提示。

        只在**新建**记录时报告，不自动合并：文本相似度判不出 `can't stand doing`
        与 `can't stand + 名词/动名词` 这种同义不同措辞，硬合并会把两条独立知识点
        揉成一条。提示交给调用方核对后自行决定复用既有 id 还是保留新 key。
        """
        rows = []
        for existing in records.values():
            if existing.get("category") != candidate.get("category"):
                continue
            if existing["id"] == candidate["id"]:
                continue
            title_similarity = cls._text_similarity(candidate.get("title"), existing.get("title"))
            same_evidence = (candidate.get("example") and candidate["example"] == existing.get("example")
                             and candidate["source"] == existing.get("source"))
            if title_similarity < DEDUPE_ADVISORY_SIMILARITY and not same_evidence:
                continue
            rows.append((title_similarity, existing))
        rows.sort(key=lambda item: (-item[0], item[1]["id"]))
        return [
            {
                "id": existing["id"],
                "title": existing["title"],
                "title_similarity": round(similarity, 3),
            }
            for similarity, existing in rows[:limit]
        ]

    @staticmethod
    def _encounter(record: dict[str, Any], timestamp: str) -> None:
        record["last_learned_at"] = timestamp
        record["learned_count"] = int(record.get("learned_count", 0)) + 1

    @classmethod
    def _record_point(
        cls, records: dict[str, dict[str, Any]], payload: dict[str, Any], timestamp: str,
        *, origin: str | None = None,
    ) -> dict[str, Any]:
        candidate = new_record(payload, timestamp=timestamp)
        if not isinstance(payload.get("supplement", False), bool):
            raise RecordError("supplement must be a boolean")
        identifier = candidate["id"]
        existing = records.get(identifier)
        created = existing is None
        changed = []
        possible = []
        if created:
            possible = cls._possible_duplicates(records, candidate)
            record = records[identifier] = candidate
        else:
            record = existing
            cls._encounter(record, timestamp)
            tags = normalize_tags(record["tags"] + candidate["tags"])
            if tags != record["tags"]:
                record["tags"] = tags
                changed.append("tags")
            # 正文纠错由 correct-text 处理。新语境只能补充已有内容。
            for field in ("explanation", "example", "source"):
                incoming = candidate[field]
                if incoming and not record.get(field):
                    record[field] = incoming
                    changed.append(field)
                elif (field == "explanation" and payload.get("supplement") is True
                      and incoming not in record[field]):
                    record[field] += "\n" + incoming
                    changed.append(field)

        if origin:
            record.setdefault("mistakes", []).append({
                "at": timestamp, "origin": origin, "source": candidate["source"],
                "example": candidate["example"],
            })
        result = {
            "id": identifier, "created": created, "encountered": not created,
            "match_reason": None if created else "exact-id",
            "similarity": None if created else 1.0,
            "status": record["status"], "learned_count": record["learned_count"],
            "enriched_fields": changed, "mistake_count": len(record.get("mistakes", [])),
        }
        if possible:
            result["possible_duplicates"] = possible
        return result

    @staticmethod
    def _timestamp_key(value: str | None) -> datetime | None:
        if not value:
            return None
        return parse_timestamp(value)

    @classmethod
    def _earliest_timestamp(cls, values: Iterable[str | None]) -> str | None:
        parsed = [(cls._timestamp_key(value), value) for value in values if value]
        parsed = [(timestamp, value) for timestamp, value in parsed if timestamp is not None]
        return min(parsed, key=lambda item: item[0])[1] if parsed else None

    @classmethod
    def _latest_timestamp(cls, values: Iterable[str | None]) -> str | None:
        parsed = [(cls._timestamp_key(value), value) for value in values if value]
        parsed = [(timestamp, value) for timestamp, value in parsed if timestamp is not None]
        return max(parsed, key=lambda item: item[0])[1] if parsed else None

    @staticmethod
    def _status_for_score(score: float, record: dict[str, Any] | None = None) -> str:
        return status_for_score(score, record)

    @classmethod
    def _merge_record_content(
        cls,
        target: dict[str, Any],
        sources: list[dict[str, Any]],
        *,
        title: str | None = None,
        explanation: str | None = None,
        source: str | None = None,
        example: str | None = None,
    ) -> None:
        records = [target, *sources]
        included_mastered_record = any(record.get("status") == "mastered" for record in records)
        if title is not None:
            target["title"] = title.strip()
        if explanation is not None:
            target["explanation"] = explanation.strip()
        if source is not None:
            target["source"] = source.strip()
        if example is not None:
            target["example"] = example.strip()

        target["tags"] = normalize_tags(
            [tag for record in records for tag in record.get("tags", [])]
        )
        target["first_learned_at"] = cls._earliest_timestamp(
            record.get("first_learned_at") for record in records
        )
        target["last_learned_at"] = cls._latest_timestamp(
            record.get("last_learned_at") for record in records
        )
        target["learned_count"] = sum(int(record.get("learned_count", 0)) for record in records)
        target["review_count"] = sum(int(record.get("review_count", 0)) for record in records)
        target["lapse_count"] = sum(int(record.get("lapse_count", 0)) for record in records)
        target["review_history"] = sorted(
            [
                event
                for record in records
                for event in record.get("review_history", [])
            ],
            key=lambda event: parse_timestamp(event["reviewed_at"]),
        )
        target["last_reviewed_at"] = cls._latest_timestamp(
            record.get("last_reviewed_at") for record in records
        )
        target["mastery_score"] = min(float(record.get("mastery_score", 0)) for record in records)
        mistakes = [e for r in records for e in r.get("mistakes", [])]
        if mistakes:
            target["mistakes"] = sorted(mistakes, key=lambda e: parse_timestamp(e["at"]))
        if target["mastery_score"] == 10:
            target["status"] = (
                "mastered"
                if included_mastered_record or ten_score_count(target) >= REQUIRED_MASTERY_TEN_COUNT
                else "familiar"
            )
        else:
            target["status"] = cls._status_for_score(float(target["mastery_score"]))
        if target["status"] != "mastered":
            target.pop("mastered_ten_streak", None)
        elif not included_mastered_record:
            target["mastered_ten_streak"] = 1
        else:
            target["mastered_ten_streak"] = max(r.get("mastered_ten_streak", 0) for r in records)
        if target["status"] == "learning":
            target["high_score_streak"] = 0
            target["mastered_at"] = None
            earliest = cls._earliest_timestamp(record.get("next_review_at") for record in records)
            target["next_review_at"] = cls._latest_timestamp([earliest, target["last_reviewed_at"]])
        else:
            target["high_score_streak"] = max(
                int(record.get("high_score_streak", 0)) for record in records
            )
            target["next_review_at"] = cls._latest_timestamp(
                record.get("next_review_at") for record in records
            )
            target["mastered_at"] = (
                (cls._earliest_timestamp(record.get("mastered_at") for record in records)
                 or target["last_reviewed_at"])
                if target["status"] == "mastered"
                else None
            )

    def batch_upsert(
        self, payloads: Iterable[dict[str, Any]], *, dry_run: bool = False,
        expected_revision: int | None = None, origin: str | None = None,
    ) -> dict[str, Any]:
        payload_list = list(payloads)
        if not payload_list:
            raise RecordError("at least one record is required")
        if origin not in (None, "exercise", "daily-output", "dialogue"):
            raise RecordError("invalid mistake origin")
        timestamp = now_iso()

        def operation(database: dict[str, Any]) -> dict[str, Any]:
            if expected_revision is not None and database["revision"] != expected_revision:
                raise RecordError("records changed since preview; repeat --dry-run")
            results = [
                self._record_point(database["records"], payload, timestamp, origin=origin)
                for payload in payload_list
            ]
            if dry_run:
                issues = validate_database(database)
                if issues:
                    raise RecordError(issues[0]["message"])
                for row in results:
                    row["tracking"] = self._note_context(database["records"][row["id"]])["tracking"]
                return {"dry_run": True, "revision": database["revision"],
                        "results": results, "count": len(results)}
            return {"results": results, "count": len(results)}

        if dry_run:
            with self.store._exclusive_lock():
                if self.store.pending_transaction():
                    raise RecordError("pending transaction; cannot preview partial records")
                return operation(self.store.read())
        return self.store.transaction(operation)

    def upsert(self, payload: dict[str, Any]) -> dict[str, Any]:
        result = self.batch_upsert([payload])["results"][0]
        record = self.records()[result["id"]]
        return {**record, **result, "location": "learning-records"}

    def encounter(self, identifier: str) -> dict[str, Any]:
        timestamp = now_iso()

        def operation(database: dict[str, Any]) -> dict[str, Any]:
            record = database["records"].get(identifier)
            if record is None:
                raise RecordError(f"record does not exist: {identifier}")
            self._encounter(record, timestamp)
            return {
                "id": identifier,
                "learned_count": record["learned_count"],
                "last_learned_at": timestamp,
            }

        result = self.store.transaction(operation)
        return result

    def recategorize(
        self, identifier: str, category: str, *, key: str | None = None
    ) -> dict[str, Any]:
        """把一条记录换到另一个分类，`key` 默认保持原样。

        只为「当初归错了桶」服务（例如一条 `usage` 其实是短语搭配，应该搬进
        `phrases`）：状态、复习次数、逐次历史、标签全部原样带过去，不新建一条
        空白记录再补历史。笔记 md 不归这里管——分类变了，笔记目录、文件名前缀和
        必写栏都要跟着变（`usage` 要「语气与语域」，`phrases` 要「核心含义」），
        所以目标位置或原位置只要有笔记文件就拒绝写入，交给调用方先处理笔记。
        """
        from .notes import note_path_candidates  # 局部导入，避免 notes ↔ service 循环

        stripped = identifier.partition(":")[0]
        if not stripped:
            raise RecordError(f"invalid record id: {identifier}")
        current_key = identifier.partition(":")[2]
        target_key = (key or current_key).strip()
        target_id = record_id(category, target_key)
        if target_id == identifier:
            raise RecordError("recategorize must change the category or the key")
        for probe_category, probe_key in (
            (stripped, current_key),
            (category, target_key),
        ):
            # 分类目录与归档目录都要看：归档笔记的前缀跟着记录走，同样不能放着不管
            for probe in note_path_candidates(
                self.store.repo_root, probe_category, probe_key
            ):
                if probe.is_file():
                    raise RecordError(
                        f"note file exists for {probe_category}:{probe_key} "
                        f"({probe.relative_to(self.store.repo_root).as_posix()}); "
                        "handle the note before recategorizing the record"
                    )

        def operation(database: dict[str, Any]) -> dict[str, Any]:
            record = database["records"].get(identifier)
            if record is None:
                raise RecordError(f"record does not exist: {identifier}")
            if target_id in database["records"]:
                raise RecordError(f"record already exists: {target_id}")
            moved = {
                **record,
                "id": target_id,
                "category": category,
                "key": record_id(category, target_key).partition(":")[2],
            }
            del database["records"][identifier]
            database["records"][target_id] = moved
            database["moved_ids"] = {identifier: target_id}
            directory = (
                "mastered-learning-records"
                if moved["status"] == "mastered"
                else "learning-records"
            )
            return {
                "id": target_id,
                "previous_id": identifier,
                "category": category,
                "key": moved["key"],
                "status": moved["status"],
                "review_count": moved["review_count"],
                "learned_count": moved["learned_count"],
                "file": f"{directory}/{category}.json",
            }

        # 记录换了身份，旧 ID 上的复习领取凭据一并作废
        return self.store.transaction_releasing_claim(
            identifier, operation, drop_claim=True
        )

    def correct_text(self, edits: dict[str, dict[str, str]]) -> dict[str, Any]:
        """Repair teaching copy without recording another encounter or changing review state."""
        if not isinstance(edits, dict) or not edits:
            raise RecordError("expected a non-empty object keyed by existing record id")

        def operation(database: dict[str, Any]) -> dict[str, Any]:
            changed = {}
            for identifier, fields in edits.items():
                record = database["records"].get(identifier)
                if record is None:
                    raise RecordError(f"record does not exist: {identifier}")
                if (not isinstance(fields, dict) or not fields
                        or set(fields) - {"title", "explanation"}
                        or not all(isinstance(value, str) and value.strip() for value in fields.values())):
                    raise RecordError("only non-empty title and explanation corrections are allowed")
                for key, value in fields.items():
                    value = " ".join(value.split()) if key == "title" else value.strip()
                    if record.get(key) != value:
                        record[key] = value
                        changed.setdefault(identifier, []).append(key)
            return {"changed": changed}

        return self.store.transaction(operation)

    def retitle(self, identifier: str, title: str) -> dict[str, Any]:
        """改一条记录的标题（就是笔记里的「目标知识点」）。

        标题是别的笔记「裸提某个成员」时唯一的扫描入口：一条记录扩到同族新
        成员（`the moment` 扩到 `the instant` / `the minute`）后，成员不写进标
        题，`note.py link-scan` 的扫描词表里就没有它，别的笔记裸提也不会被报出
        来。改完必须 `note.py sync` 回填笔记的「目标知识点」行，否则笔记顶部还
        停在旧标题，和记录对不上。状态、复习次数、逐次历史一律不动。
        """
        cleaned = " ".join(title.split())
        if not cleaned:
            raise RecordError("title must not be empty")

        def operation(database: dict[str, Any]) -> dict[str, Any]:
            record = database["records"].get(identifier)
            if record is None:
                raise RecordError(f"record does not exist: {identifier}")
            previous = record.get("title", "")
            record["title"] = cleaned
            directory = (
                "mastered-learning-records"
                if record["status"] == "mastered"
                else "learning-records"
            )
            return {
                "id": identifier,
                "previous_title": previous,
                "title": cleaned,
                "changed": previous != cleaned,
                "status": record["status"],
                "file": f"{directory}/{record['category']}.json",
            }

        return self.store.transaction(operation)

    def delete_record(
        self,
        identifier: str,
        *,
        missing_ok: bool = False,
    ) -> dict[str, Any] | None:
        """删掉一条记录（未掌握或已掌握都认），走正常事务写入。

        返回值带上 ``file``：这条记录原来落在 `learning-records/` 还是
        `mastered-learning-records/`，由这里说了算，调用方不必自己再判一次。

        `missing_ok` 给「顺带删记录」的调用方用（例如删笔记时记录可能已被手工删过）：
        记录不在库里返回 None，而不是报错把整个删除流程打断。真正的写入问题
        （数据库损坏、写盘失败）仍然抛错，绝不静默吞掉。
        """

        def operation(database: dict[str, Any]) -> dict[str, Any] | None:
            record = database["records"].get(identifier)
            if record is None:
                if missing_ok:
                    return None
                raise RecordError(f"record does not exist: {identifier}")
            database.setdefault("retired", []).append(record)
            del database["records"][identifier]
            directory = (
                "mastered-learning-records"
                if record["status"] == "mastered"
                else "learning-records"
            )
            return {
                "id": identifier,
                "category": record["category"],
                "status": record["status"],
                "title": record["title"],
                "key": record.get("key"),
                "file": f"{directory}/{record['category']}.json",
            }

        # drop_claim：记录要被删掉，这条记录上的复习领取凭据一起作废，
        # 不留在 .review-claims.json 里指向一个已经不存在的 ID
        return self.store.transaction_releasing_claim(
            identifier, operation, drop_claim=True
        )

    @classmethod
    def _upsert_error(
        cls, records: dict[str, dict[str, Any]], payload: dict[str, Any], timestamp: str,
        *, origin: str = "review",
    ) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise RecordError("each error must be an object")
        normalized = {**payload, "category": payload.get("category") or "errors"}
        return cls._record_point(records, normalized, timestamp, origin=origin)

    def merge_records(
        self,
        target_id: str,
        source_ids: Iterable[str],
        *,
        title: str | None = None,
        explanation: str | None = None,
        source: str | None = None,
        example: str | None = None,
    ) -> dict[str, Any]:
        from .notes import note_path_candidates

        source_list = list(dict.fromkeys(source_ids))
        if not source_list:
            raise RecordError("at least one source record is required")
        if target_id in source_list:
            raise RecordError("target record cannot also be a source")

        def operation(database: dict[str, Any]) -> dict[str, Any]:
            records = database["records"]
            target = records.get(target_id)
            if target is None:
                raise RecordError(f"target record does not exist: {target_id}")
            sources = []
            for source_id in source_list:
                source_record = records.get(source_id)
                if source_record is None:
                    raise RecordError(f"source record does not exist: {source_id}")
                if source_record["category"] != target["category"]:
                    raise RecordError("merged records must belong to the same category")
                sources.append(source_record)
            retained_notes = [
                path.relative_to(self.store.repo_root).as_posix()
                for r in sources
                for path in note_path_candidates(self.store.repo_root, r["category"], r["key"])
                if path.is_file()
            ]
            self._merge_record_content(
                target,
                sources,
                title=title,
                explanation=explanation,
                source=source,
                example=example,
            )
            database["moved_ids"] = dict.fromkeys(source_list, target_id)
            for source_id in source_list:
                del records[source_id]
            return {
                "target": target["id"],
                "merged": source_list,
                "retained_notes": retained_notes,
                "deleted_count": len(source_list),
                "status": target["status"],
                "mastery_score": target["mastery_score"],
                "learned_count": target["learned_count"],
                "review_count": target["review_count"],
            }

        return self.store.transaction(operation, drop_claims=tuple(source_list))

    def complete_review(
        self,
        identifier: str,
        score: float,
        errors: Iterable[dict[str, Any]] = (),
        *,
        expected_status: str | None = None,
        claim_owner: str | None = None,
        claim_token: str | None = None,
        round_id: str | None = None,
    ) -> dict[str, Any]:
        if isinstance(score, bool) or not 0 <= score <= 10:
            raise RecordError("score must be between 0 and 10")
        if round_id is not None and (not isinstance(round_id, str) or not round_id.strip()):
            raise RecordError("round_id must be a non-empty string")
        error_payloads = list(errors)
        reviewed_at = datetime.now().astimezone()
        reviewed_at_text = reviewed_at.isoformat(timespec="seconds")

        def replay(database: dict[str, Any]) -> dict[str, Any] | None:
            record = database["records"].get(identifier)
            previous = next((e for e in reversed(record["review_history"] if record else [])
                             if e.get("round_id") == round_id), None)
            if previous is None:
                previous = next((e for e in reversed(self.store.archived_reviews())
                                 if e["id"] == identifier and e.get("round_id") == round_id), None)
            if previous is None:
                return None
            if float(previous["score"]) != score:
                raise RecordError("round_id already used with a different score")
            if not record:
                if previous.get("auto_deleted"):
                    return {"id": identifier, "score": score, "status": "mastered",
                            "already_completed": True, "deleted": True,
                            "deleted_record": previous["auto_deleted"], "errors": []}
                return None
            return {
                "id": identifier,
                "score": float(previous.get("score", score)),
                "previous_status": previous.get("previous_status", record["status"]),
                "status": record["status"],
                "mastery_score": record["mastery_score"],
                "review_count": record["review_count"],
                "high_score_streak": record["high_score_streak"],
                "lapse_count": record["lapse_count"],
                "last_reviewed_at": record["last_reviewed_at"],
                "next_review_at": record["next_review_at"],
                "mastered_at": record["mastered_at"],
                "errors": [],
                "archived": record["status"] == "familiar",
                "mastered": record["status"] == "mastered",
                "moved_to_learning_records": False,
                "deleted": False,
                "deleted_record": None,
                "mastered_ten_streak": int(record.get("mastered_ten_streak") or 0),
                "already_completed": True,
            }

        def operation(database: dict[str, Any]) -> dict[str, Any]:
            record = database["records"].get(identifier)
            if record is None:
                raise RecordError(f"record does not exist: {identifier}")
            if expected_status is not None and record["status"] != expected_status:
                raise RecordError(f"{expected_status} record does not exist: {identifier}")
            previous_status = record["status"]
            record["mastery_score"] = float(score)
            record["review_count"] = int(record.get("review_count", 0)) + 1
            record["last_reviewed_at"] = reviewed_at_text
            schedule_review(record, score, reviewed_at)
            record.pop("review_claim", None)
            record["review_history"].append(
                {
                    "score": float(score),
                    "reviewed_at": reviewed_at_text,
                    "previous_status": previous_status,
                    "new_status": record["status"],
                    **({"round_id": round_id} if round_id is not None else {}),
                }
            )
            error_results = [
                self._upsert_error(database["records"], payload, reviewed_at_text)
                for payload in error_payloads
            ]
            # 已掌握记录再被抽查：连续 10 分够次数就自动退出记录库。
            # 计数跨归档保留在 mastered_ten_streak 里（见 RecordStore.MASTERED_FIELDS）；
            # 进入 mastered 的那次 10 分同样计入连击（记作第 1 次），
            # 掉出 mastered（分数 < 10）当场清零，重新排期时不带着旧连击。
            auto_deleted: dict[str, Any] | None = None
            if record["status"] == "mastered":
                streak = 0
                if float(score) == 10:
                    streak = int(record.get("mastered_ten_streak") or 0) + 1
                record["mastered_ten_streak"] = streak
                if streak >= MASTERED_AUTO_DELETE_TEN_COUNT:
                    auto_deleted = {
                        "id": identifier,
                        "category": record["category"],
                        "key": record.get("key"),
                        "title": record["title"],
                        "ten_streak": streak,
                        # 只有 mastered 记录会走到这里，改动的是已掌握库
                        "file": f"mastered-learning-records/{record['category']}.json",
                    }
                    if round_id:
                        record["review_history"][-1]["auto_deleted"] = auto_deleted
                    database.setdefault("retired", []).append(record)
                    del database["records"][identifier]
            else:
                record.pop("mastered_ten_streak", None)
            return {
                "id": identifier,
                "score": float(score),
                "previous_status": previous_status,
                "status": record["status"],
                "mastery_score": record["mastery_score"],
                "review_count": record["review_count"],
                "high_score_streak": record["high_score_streak"],
                "lapse_count": record["lapse_count"],
                "last_reviewed_at": record["last_reviewed_at"],
                "next_review_at": record["next_review_at"],
                "mastered_at": record["mastered_at"],
                "errors": error_results,
                "archived": record["status"] == "familiar",
                "mastered": record["status"] == "mastered",
                "moved_to_learning_records": previous_status in {"familiar", "mastered"}
                and record["status"] == "learning",
                "deleted": auto_deleted is not None,
                "deleted_record": auto_deleted,
                # 只有仍在 mastered 的才有连击概念；离开 mastered 一律报 0，不报 null
                "mastered_ten_streak": int(record.get("mastered_ten_streak") or 0)
                if record["status"] == "mastered"
                else 0,
            }

        # 自动删除只清记录：笔记 md 原样保留，之后仍可按笔记路径练习这个知识点，
        # 只是不再有记录可写——所以这里不再删文件，也不再回 note / note_error。
        result = self.store.transaction_releasing_claim(
            identifier,
            operation,
            claim_owner=claim_owner,
            claim_token=claim_token,
            replay=replay if round_id else None,
        )
        # 自动删掉的记录会让别处指向它的双链点空，所以删除的收尾在服务层统一补齐，
        # 不指望每一个调用方（review / review-round / complete-review）各自记得。
        return result if result.get("already_completed") else self._with_link_cleanup(result)

    def _with_link_cleanup(self, result: dict[str, Any]) -> dict[str, Any]:
        """删记录之后把指向它的双链还原成原文，结果挂在 ``link_cleanup`` 上。

        延迟导入：``notes`` 依赖本模块的 ``RecordService``，模块层互相导入会成环。
        收尾失败不翻转删除结果——记录已经删了，这一步只是把引用收拾干净，
        它的状态单独报给调用方。
        """
        if not result.get("deleted"):
            return result
        identifier = (result.get("deleted_record") or {}).get("id")
        if not identifier:
            return result
        from .notes import cleanup_links

        result["link_cleanup"] = cleanup_links(self.store.repo_root, [str(identifier)])
        return result

    def rescore(self, identifier: str, score: float) -> dict[str, Any]:
        """Correct the most recent review score and replay derived review state.

        Replaces the score of the latest review-history event, then recomputes
        status, high-score streak, lapse count, mastery time and the next review
        time from the corrected history. It does not add a review, so
        ``review_count`` is left unchanged.
        """
        if not 0 <= score <= 10:
            raise RecordError("score must be between 0 and 10")

        def operation(database: dict[str, Any]) -> dict[str, Any]:
            record = database["records"].get(identifier)
            if record is None:
                raise RecordError(f"record does not exist: {identifier}")
            history = record.get("review_history", [])
            if not history:
                raise RecordError(f"record has no review history to rescore: {identifier}")
            latest = max(reversed(history), key=lambda event: parse_timestamp(event["reviewed_at"]))
            latest["score"] = float(score)
            events = sorted(history, key=lambda event: parse_timestamp(event["reviewed_at"]))
            streak = 0
            lapse = 0
            status = "learning"
            mastered_at = None
            next_review_at = None
            last_reviewed_at = None
            ten_count = 0
            for event in events:
                event_score = float(event.get("score", -1))
                reviewed_at = parse_timestamp(event.get("reviewed_at"))
                if reviewed_at is None:
                    reviewed_at = datetime.now().astimezone()
                previous_status = status
                if event_score >= 8:
                    streak += 1
                else:
                    streak = 0
                if event_score < 8 and previous_status in {"familiar", "mastered"}:
                    lapse += 1
                if event_score == 10:
                    ten_count += 1
                if event_score == 10:
                    if status == "mastered":
                        status = "mastered"
                    elif ten_count >= REQUIRED_MASTERY_TEN_COUNT:
                        status = "mastered"
                    else:
                        status = "familiar"
                elif event_score >= 8:
                    status = "familiar"
                else:
                    status = "learning"
                if status == "mastered" and mastered_at is None:
                    mastered_at = event.get("reviewed_at")
                elif status != "mastered":
                    mastered_at = None
                days = interval_days({"high_score_streak": streak}, event_score)
                next_review_at = (
                    reviewed_at + timedelta(days=days)
                ).isoformat(timespec="seconds")
                last_reviewed_at = event.get("reviewed_at")
                event["previous_status"] = previous_status
                event["new_status"] = status
            record["mastery_score"] = float(score)
            record["status"] = status
            record["high_score_streak"] = streak
            record["lapse_count"] = lapse
            if status == "mastered":
                record["mastered_ten_streak"] = 1
            record["mastered_at"] = mastered_at
            record["next_review_at"] = next_review_at
            record["last_reviewed_at"] = last_reviewed_at
            return {
                "id": identifier,
                "score": float(score),
                "status": record["status"],
                "mastery_score": record["mastery_score"],
                "review_count": record["review_count"],
                "high_score_streak": record["high_score_streak"],
                "lapse_count": record["lapse_count"],
                "last_reviewed_at": record["last_reviewed_at"],
                "next_review_at": record["next_review_at"],
                "mastered_at": record["mastered_at"],
                "rescaled_event": latest.get("reviewed_at"),
            }

        return self.store.transaction(operation)

    def list_records(
        self, *, category: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        records = self.records().values()
        filtered = [
            record
            for record in records
            if (category is None or record["category"] == category)
            and (status is None or record["status"] == status)
        ]
        return sorted(filtered, key=lambda item: (item["category"], item["id"]))

    def search(
        self, query: str, statuses: set[str] | None = None, *,
        limit: int | None = None, brief: bool = False,
    ) -> list[dict[str, Any]]:
        if not query.strip():
            raise RecordError("query must not be empty")
        needle = self._search_text(query)
        if not needle:
            raise RecordError("query must contain at least one letter or number")
        if limit is not None and limit < 1:
            raise RecordError("limit must be positive")
        boundary = re.compile(r"(?<![a-z0-9])" + re.escape(needle) + r"(?![a-z0-9])")
        tokens = list(dict.fromkeys(
            word for word in needle.split() if len(word) > 1 and word not in SEARCH_STOPWORDS
        ))
        weights = {"key": 12, "title": 8, "tags": 7, "source": 5, "example": 4, "explanation": 3}
        exact, partial = [], []
        for record in self.records().values():
            if statuses is not None and record["status"] not in statuses:
                continue
            fields = {key: record.get(key, "") for key in weights}
            fields["tags"] = " ".join(record.get("tags", []))
            normalized = {key: self._search_text(value) for key, value in fields.items()}
            matches = [key for key, value in normalized.items() if boundary.search(value)]
            by_id = query.strip().casefold() == record["id"].casefold()
            if by_id and "key" not in matches:
                matches.insert(0, "key")
            row = dict(record)
            if matches:
                bucket = exact
                score = sum(weights[field] for field in matches)
                if by_id or normalized["key"] == needle:
                    score += 100
                elif normalized["title"] == needle:
                    score += 60
                elif "title" in matches or "key" in matches:
                    score += 30
            else:
                if exact or len(tokens) < 2:
                    continue
                words = {key: set(value.split()) for key, value in normalized.items()}
                hits = [token for token in tokens if any(token in group for group in words.values())]
                if len(hits) < 2 or tokens[0] not in hits:
                    continue
                bucket = partial
                matches = [key for key in weights if words[key].intersection(hits)]
                score = 50 * len(hits) + sum(weights[k] for k in matches)
                row["matched_tokens"] = hits
            snippet = fields[next((key for key in matches if key != "key"), "title")]
            row.update(relevance=score, matched_fields=matches, snippet=snippet[:180])
            if brief:
                row = {key: row[key] for key in (
                    "id", "title", "status", "learned_count", "mastery_score", "review_count",
                    "relevance", "matched_fields", "matched_tokens", "snippet"
                ) if key in row}
                row["mistake_count"] = len(record.get("mistakes", []))
                if record.get("mistakes"):
                    row["latest_mistake"] = record["mistakes"][-1]
            bucket.append(row)
        ranked = exact or partial
        ranked.sort(key=lambda item: (-item["relevance"], item["id"]))
        if limit is None and not exact:
            limit = TOKEN_SEARCH_RESULT_LIMIT
        return ranked[:limit]

    def mistake_report(self) -> list[dict[str, Any]]:
        rows = []
        for record in self.records().values():
            events = record.get("mistakes", [])
            if events:
                rows.append({
                    "id": record["id"], "title": record["title"], "count": len(events),
                    "by_origin": dict(Counter(e["origin"] for e in events)),
                    "latest": events[-1],
                })
        return sorted(rows, key=lambda row: (-row["count"], row["id"]))

    def error_pattern_clusters(self, *, minimum_size: int = 2) -> dict[str, Any]:
        clusters, unclustered, tag_families = self._error_groups(minimum_size)
        brief_clusters = [
            {
                "id": cluster["id"],
                "label": cluster["label"],
                "count": cluster["count"],
                "record_ids": cluster["record_ids"],
            }
            for cluster in clusters
        ]
        options: list[dict[str, Any]] = [
            {
                "id": cluster["id"],
                "icon": "🗂️",
                "label": f"{cluster['label']}（{cluster['count']}）",
                "group": "other",
                "kind": "error-cluster-review",
                "cluster_id": cluster["id"],
                "count": cluster["count"],
            }
            for cluster in clusters
        ]
        if unclustered:
            options.append(
                {
                    "id": "error-cluster-unclustered",
                    "icon": "📌",
                    "label": f"复习未归类的错题（{len(unclustered)}）",
                    "group": "other",
                    "kind": "error-cluster-review-unclustered",
                    "count": len(unclustered),
                }
            )
        return {
            "cluster_count": len(clusters),
            "clusters": brief_clusters,
            "options": annotate_writes(options),
            "unclustered": [item["id"] for item in unclustered],
            "unclustered_count": len(unclustered),
            "tag_families": tag_families[:12],
            "tag_family_total": len(tag_families),
        }

    def note_context(self, identifier: str) -> dict[str, Any]:
        """Return tracking values a review note needs, so the model stops copying them by hand."""
        record = self.records().get(identifier)
        if record is None:
            raise RecordError(f"record does not exist: {identifier}")
        return self._note_context(record)

    @staticmethod
    def _note_context(record: dict[str, Any]) -> dict[str, Any]:
        identifier = record["id"]
        history = record.get("review_history") or []
        last = history[-1] if history else None
        category = record["category"]
        if last:
            # 只有真的改了状态才给值：两端相同（或这轮根本没评分）时不写这一行
            previous, current = last.get("previous_status"), last.get("new_status")
            transition = f"{category} · {previous} → {current}" if previous != current else ""
            score_text = f"{float(last.get('score')):g} / 10"
        else:
            transition = ""
            score_text = "—"
        next_review_at = record.get("next_review_at")
        next_text = "—"
        if next_review_at:
            # 记录里的时间戳自带写入时的时区偏移，按原偏移排版即可；再转一次本机时区会让同一份
            # 记录在时区不同的机器上显示成另一个时间。
            next_text = datetime.fromisoformat(next_review_at).strftime("%Y-%m-%d %H:%M")
        key = record.get("key") or (identifier.split(":", 1)[1] if ":" in identifier else None)
        return {
            "record_id": identifier,
            "category": category,
            "status": record["status"],
            "title": record["title"],
            "note_file": f"notes/{category}/{category}-{key}.md" if key else None,
            "tracking": {
                "记录 ID / 试卷 ID": identifier,
                "分类 · 状态变化": transition,
                "本轮得分": score_text,
                # 小节表格首行：这一节写进笔记的真实时刻（先给模型一个值，写入脚本仍会盖章）
                "生成时间": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M"),
                "目标知识点": record["title"],
                "累计复习次数": str(record.get("review_count", 0)),
                "下次复习": next_text,
                "主观题得分": "—",
                "笔记生成时间": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M"),
                "笔记更新时间": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M"),
            },
            "note": "`题量与错题数` 必须按本轮实际题数与 `错题讲解` 块数填写，脚本无法推断；"
            "`分类 · 状态变化` 为空表示本轮没有改变记录状态，这一行整行不写",
        }

    def error_cluster_records(
        self,
        cluster_id: str | None = None,
        *,
        unclustered: bool = False,
        limit: int | None = None,
        minimum_size: int = 2,
    ) -> dict[str, Any]:
        """Return the full practice material for one cluster or for unclustered errors.

        ``minimum_size`` must match the value used when ``error-clusters`` built the ids,
        otherwise a cluster id returned there may not resolve here.
        """
        clusters, clustered_outliers, _tag_families = self._error_groups(minimum_size)
        if unclustered:
            picked = [self._practice_view(item) for item in clustered_outliers]
            if limit is not None and limit > 0:
                picked = picked[:limit]
            return {
                "source": "unclustered",
                "count": len(picked),
                "remaining_count": len(clustered_outliers) - len(picked),
                "records": picked,
            }
        if not cluster_id:
            raise RecordError("error-cluster-get needs --id or --unclustered")
        matched = next((item for item in clusters if item["id"] == cluster_id), None)
        if matched is None:
            raise RecordError(f"error cluster does not exist: {cluster_id}")
        records = [self._practice_view(item) for item in matched["records"]]
        if limit is not None and limit > 0:
            records = records[:limit]
        return {
            "source": "cluster",
            "cluster_id": cluster_id,
            "label": matched["label"],
            "count": len(records),
            "remaining_count": matched["count"] - len(records),
            "records": records,
        }

    @staticmethod
    def _practice_view(record: dict[str, Any]) -> dict[str, Any]:
        """Only the fields needed to design a focused practice set."""
        return {
            field: record.get(field)
            for field in (
                "id",
                "category",
                "status",
                "title",
                "explanation",
                "source",
                "example",
                "tags",
                "mistakes",
            )
        }

    def _error_groups(
        self, minimum_size: int
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        if minimum_size < 1:
            raise RecordError("minimum cluster size must be at least 1")
        errors = [
            record for record in self.list_records(status=None)
            if record["category"] == "errors" or record.get("mistakes")
        ]
        generic_tags = {
            "error",
            "errors",
            "learning-record",
            "migrated-mastered-record",
            "review",
            "review-error",
        }

        def meaningful_tags(record: dict[str, Any]) -> set[str]:
            return {
                tag.casefold()
                for tag in record.get("tags", [])
                if tag.casefold() not in generic_tags
            }

        def relationship(left: dict[str, Any], right: dict[str, Any]) -> float | None:
            title_similarity = self._text_similarity(left.get("title"), right.get("title"))
            explanation_similarity = self._text_similarity(
                left.get("explanation"), right.get("explanation")
            )
            shared_tags = meaningful_tags(left).intersection(meaningful_tags(right))
            if title_similarity >= 0.68 or explanation_similarity >= 0.78:
                return max(title_similarity, explanation_similarity)
            if shared_tags and (title_similarity >= 0.45 or explanation_similarity >= 0.55):
                return max(title_similarity, explanation_similarity) + 0.1
            return None

        grouped: list[list[dict[str, Any]]] = []
        for record in errors:
            candidates = []
            for index, group in enumerate(grouped):
                score = relationship(group[0], record)
                if score is not None:
                    candidates.append((score, index))
            if candidates:
                _score, group_index = max(candidates, key=lambda item: (item[0], -item[1]))
                grouped[group_index].append(record)
            else:
                grouped.append([record])
        clusters = []
        clustered_ids = set()
        for records in grouped:
            if len(records) < minimum_size:
                continue
            ordered = sorted(
                records,
                key=lambda item: (
                    float(item.get("mastery_score", 0)),
                    -int(item.get("lapse_count", 0)),
                    item["id"],
                ),
            )
            clustered_ids.update(item["id"] for item in ordered)
            common_tags = sorted(set.intersection(*(meaningful_tags(item) for item in ordered)))
            clusters.append(
                {
                    "id": f"error-cluster:{ordered[0]['id'].partition(':')[2]}",
                    "label": common_tags[0] if common_tags else ordered[0]["title"],
                    "count": len(ordered),
                    "record_ids": [item["id"] for item in ordered],
                    "records": ordered,
                }
            )
        clusters.sort(key=lambda item: (-item["count"], item["id"]))
        tag_counts: dict[str, int] = {}
        for record in errors:
            for tag in meaningful_tags(record):
                tag_counts[tag] = tag_counts.get(tag, 0) + 1
        tag_families = [
            {"tag": tag, "count": count}
            for tag, count in sorted(tag_counts.items(), key=lambda item: (-item[1], item[0]))
        ]
        unclustered = [record for record in errors if record["id"] not in clustered_ids]
        return clusters, unclustered, tag_families

    def duplicate_candidates(
        self, *, threshold: float = 0.85, category: str | None = None
    ) -> dict[str, Any]:
        """List same-category record pairs whose text is similar enough to merge."""
        if not 0 < threshold <= 1:
            raise RecordError("duplicate threshold must be between 0 and 1")
        by_category: dict[str, list[dict[str, Any]]] = {}
        for record in self.records().values():
            if category is not None and record["category"] != category:
                continue
            by_category.setdefault(record["category"], []).append(record)
        pairs: list[dict[str, Any]] = []
        for records in by_category.values():
            ordered = sorted(records, key=lambda record: record["id"])
            for index, left in enumerate(ordered):
                for right in ordered[index + 1 :]:
                    title_similarity = self._text_similarity(left.get("title"), right.get("title"))
                    explanation_similarity = self._text_similarity(
                        left.get("explanation"), right.get("explanation")
                    )
                    # Title carries the knowledge point; explanation only breaks ties,
                    # so a shared generic sentence cannot make two distinct items pair up.
                    similarity = 0.7 * title_similarity + 0.3 * explanation_similarity
                    if similarity < threshold:
                        continue
                    pairs.append(
                        {
                            "category": left["category"],
                            "similarity": round(similarity, 3),
                            "title_similarity": round(title_similarity, 3),
                            "explanation_similarity": round(explanation_similarity, 3),
                            "left": {
                                "id": left["id"],
                                "title": left["title"],
                                "status": left["status"],
                            },
                            "right": {
                                "id": right["id"],
                                "title": right["title"],
                                "status": right["status"],
                            },
                        }
                    )
        pairs.sort(key=lambda pair: (-pair["similarity"], pair["left"]["id"], pair["right"]["id"]))
        return {
            "category": category,
            "threshold": threshold,
            "candidate_count": len(pairs),
            "merge_hint": "python3 skills/learn-from-english/scripts/learning_records.py merge --target <保留的 id> --source <被并入的 id>",
            "pairs": pairs,
        }

    def summary(self) -> dict[str, Any]:
        return counts_for(self.records())

    def menu(
        self,
        context: str,
        *,
        focus: str | None = None,
        current_exercise_explained: bool = False,
        has_answer_errors: bool = False,
        grammar_explained: bool = False,
        focus_only: bool = False,
        pinned_record: str | None = None,
        also: Iterable[str] = (),
    ) -> dict[str, Any]:
        records = self.records()
        now = datetime.now().astimezone()
        claims = self.store.read_review_claims().get("claims", {})
        active_claimed_ids = {
            identifier
            for identifier, claim in claims.items()
            if identifier in records and self._active_review_claim(claim, now) is not None
        }
        available = [
            record for identifier, record in records.items() if identifier not in active_claimed_ids
        ]
        claimed = [records[identifier] for identifier in active_claimed_ids]
        availability_counts = {
            "by_status": {
                status: sum(record["status"] == status for record in available)
                for status in ("learning", "familiar", "mastered")
            },
            "by_category": {
                category: sum(
                    record["category"] == category and record["status"] == "learning"
                    for record in available
                )
                for category in CATEGORIES
            },
            "claimed_by_status": {
                status: sum(record["status"] == status for record in claimed)
                for status in ("learning", "familiar", "mastered")
            },
            "claimed_by_category": {
                category: sum(
                    record["category"] == category and record["status"] == "learning"
                    for record in claimed
                )
                for category in CATEGORIES
            },
        }
        effective_focus = focus.strip() if focus and focus.strip() else None
        pinned = records.get(pinned_record) if pinned_record else None
        if pinned_record and not pinned and not effective_focus:
            raise RecordError(f"record does not exist: {pinned_record}")
        if pinned and not effective_focus:
            effective_focus = pinned["title"]
        if effective_focus is None and not focus_only:
            focus_candidates = [record for record in available if record["status"] == "learning"]
            if focus_candidates:
                effective_focus = min(
                    focus_candidates, key=lambda record: review_priority(record, now)
                )["title"]
        from .papers import PaperService

        alternatives = list(dict.fromkeys(also))
        if alternatives and (context != "learn" or focus_only or pinned_record or len(alternatives) > 3):
            raise RecordError("use up to three alternative ids in a teaching menu")
        if any(key not in records for key in alternatives):
            raise RecordError("unknown alternative record")
        result = build_menu(
            records,
            context,
            focus=effective_focus,
            current_exercise_explained=current_exercise_explained,
            has_answer_errors=has_answer_errors,
            grammar_explained=grammar_explained,
            availability_counts=availability_counts,
            paper_options=PaperService(self.store).menu_options(),
            focus_only=focus_only or bool(pinned_record),
            pinned_record=pinned,
            alternatives=[records[key] for key in alternatives],
        )
        result["options"] = annotate_writes(list(result.get("options", [])))
        return result

    @staticmethod
    def _categories_for_path(path_id: str) -> list[str]:
        if path_id.startswith("mixed+"):
            path_ids = path_id.split("+")[1:]
        else:
            path_ids = [path_id]
        matched = [path for path in REVIEW_PATHS if path["id"] in path_ids]
        if len(matched) != len(path_ids):
            raise RecordError(f"review path does not exist: {path_id}")
        return [category for path in matched for category in path["categories"]]

    @staticmethod
    def _active_review_claim(claim: Any, now: datetime) -> dict[str, Any] | None:
        if not isinstance(claim, dict):
            return None
        try:
            expires_at = parse_timestamp(claim.get("expires_at"))
        except (TypeError, ValueError):
            return None
        return claim if expires_at is not None and expires_at > now else None

    @staticmethod
    def _claim_owner() -> str:
        return f"pid-{os.getpid()}:{uuid.uuid4().hex}"

    def next_review(
        self,
        *,
        categories: Iterable[str] = (),
        path: str | None = None,
        status: str = "learning",
        randomize: bool = False,
        due_only: bool = False,
        claim_owner: str | None = None,
        record_id: str | None = None,
    ) -> dict[str, Any]:
        """Select one record to review.

        ``record_id`` pins the draw to that one record (used by the
        knowledge-point menu): its own status and category replace the
        schedule filters, so a mastered record can be reviewed on purpose
        instead of only through a random sample.
        """
        selected_categories = list(categories)
        if path:
            selected_categories.extend(self._categories_for_path(path))
        if not selected_categories:
            selected_categories = list(CATEGORIES)
        now = datetime.now().astimezone()
        owner = claim_owner or self._claim_owner()

        def operation(database: dict[str, Any], claims: dict[str, Any]) -> dict[str, Any]:
            records = database["records"]
            effective_status = status
            if record_id is not None:
                pinned_record = records.get(record_id)
                if pinned_record is None:
                    raise RecordError(f"record does not exist: {record_id}")
                effective_status = pinned_record["status"]
                pinned_categories = [pinned_record["category"]]
            else:
                pinned_categories = list(selected_categories)
            claim_index = claims.setdefault("claims", {})
            for identifier, claim in list(claim_index.items()):
                record = records.get(identifier)
                if record is None:
                    del claim_index[identifier]
                    continue
                active_claim = self._active_review_claim(claim, now)
                try:
                    claimed_at = parse_timestamp(claim.get("claimed_at"))
                    last_reviewed_at = parse_timestamp(
                        record.get("last_reviewed_at") if record is not None else None
                    )
                except (TypeError, ValueError):
                    claimed_at = None
                    last_reviewed_at = None
                claimed_review_count = claim.get("review_count")
                review_completed = (
                    isinstance(claimed_review_count, int)
                    and int(record.get("review_count", 0)) > claimed_review_count
                ) or (
                    claimed_review_count is None
                    and claimed_at is not None
                    and last_reviewed_at is not None
                    and last_reviewed_at >= claimed_at
                )
                if active_claim is None or review_completed:
                    del claim_index[identifier]
            resumable = [
                (identifier, claim)
                for identifier, claim in claim_index.items()
                if claim.get("owner") == owner
                and identifier in records
                and records[identifier]["status"] == effective_status
                and records[identifier]["category"] in pinned_categories
                and (record_id is None or identifier == record_id)
            ]
            if resumable:
                identifier, claim = min(resumable, key=lambda item: item[0])
                if not claim.get("token"):
                    claim["token"] = uuid.uuid4().hex
                claim.setdefault("review_count", int(records[identifier].get("review_count", 0)))
                return {
                    "status": effective_status,
                    "record": {**records[identifier], "review_claim": claim},
                    "resumed": True,
                }
            candidates = [
                record
                for record in records.values()
                if record["status"] == effective_status
                and record["category"] in pinned_categories
                and record["id"] not in claim_index
                and (record_id is None or record["id"] == record_id)
            ]
            overdue = [record for record in candidates if review_priority(record, now)[0] == 0]
            new_items = [record for record in candidates if review_priority(record, now)[0] == 1]
            future = [record for record in candidates if review_priority(record, now)[0] == 2]
            if due_only:
                future = []
            completed_reviews = sum(
                int(record.get("review_count", 0)) for record in records.values()
            )
            if overdue and new_items:
                selection_pool = (
                    new_items
                    if completed_reviews % NEW_ITEM_REVIEW_INTERVAL
                    == NEW_ITEM_REVIEW_INTERVAL - 1
                    else overdue
                )
            elif overdue:
                selection_pool = overdue
            elif new_items:
                selection_pool = new_items
            else:
                selection_pool = future
            if randomize and selection_pool:
                import random

                weights = [
                    max(1.0, 11.0 - float(record["mastery_score"]) + record["lapse_count"] * 2)
                    for record in selection_pool
                ]
                selected = random.choices(selection_pool, weights=weights, k=1)[0]
            else:
                selected = (
                    min(selection_pool, key=lambda item: review_priority(item, now))
                    if selection_pool
                    else None
                )
            if selected is not None:
                claim = {
                    "owner": owner,
                    "token": uuid.uuid4().hex,
                    "review_count": int(selected.get("review_count", 0)),
                    "claimed_at": now.isoformat(timespec="seconds"),
                    "expires_at": (now + REVIEW_CLAIM_TTL).isoformat(timespec="seconds"),
                }
                claim_index[selected["id"]] = claim
                selected = {**selected, "review_claim": claim}
            return {"status": effective_status, "record": selected, "resumed": False}

        return self.store.review_claims_transaction(operation)

    def release_claim(
        self, identifier: str, *, claim_owner: str, claim_token: str
    ) -> dict[str, Any]:
        if not claim_owner or not claim_token:
            raise RecordError("claim owner and token are required")

        def operation(_database: dict[str, Any], claims: dict[str, Any]) -> dict[str, Any]:
            claim_index = claims.setdefault("claims", {})
            claim = claim_index.get(identifier)
            if claim is None:
                raise RecordError(f"review claim does not exist: {identifier}")
            if claim.get("owner") != claim_owner or claim.get("token") != claim_token:
                raise RecordError("review claim owner or token does not match")
            del claim_index[identifier]
            return {"id": identifier, "released": True}

        return self.store.review_claims_transaction(operation)

    def history(self, identifier: str) -> dict[str, Any]:
        record = self.records().get(identifier)
        if record is None:
            raise RecordError(f"record does not exist: {identifier}")
        history = [e for e in self.store.archived_reviews() if e["id"] == identifier]
        history.extend(record["review_history"])
        history.sort(key=lambda event: parse_timestamp(event["reviewed_at"]))
        return {"id": identifier, "history": history}

    def stats(self, days: int) -> dict[str, Any]:
        if days <= 0:
            raise RecordError("period must be a positive number of days")
        now = datetime.now().astimezone()
        start_date = now.date() - timedelta(days=days - 1)
        cutoff = datetime.combine(start_date, datetime.min.time(), tzinfo=now.tzinfo)
        records = list(self.records().values())
        events = [
            e for e in self.store.archived_reviews()
            if datetime.fromisoformat(e["reviewed_at"]) >= cutoff
        ]
        for record in records:
            events.extend(
                {"id": record["id"], "category": record["category"], **event}
                for event in record["review_history"]
                if datetime.fromisoformat(event["reviewed_at"]) >= cutoff
            )
        average = sum(float(event["score"]) for event in events) / len(events) if events else None
        distribution = {"0-4": 0, "5-7": 0, "8-9": 0, "10": 0}
        daily_index = {
            (now.date() - timedelta(days=offset)).isoformat(): {
                "date": (now.date() - timedelta(days=offset)).isoformat(),
                "review_count": 0,
                "average_score": None,
                "lapse_count": 0,
                "mastery_count": 0,
                "_score_total": 0.0,
            }
            for offset in reversed(range(days))
        }
        category_index = {
            category: {
                "category": category,
                "review_count": 0,
                "average_score": None,
                "lapse_count": 0,
                "mastery_count": 0,
                "_score_total": 0.0,
            }
            for category in CATEGORIES
        }
        lapse_count = 0
        mastery_count = 0
        for event in events:
            score = float(event["score"])
            bucket = "10" if score == 10 else "8-9" if score >= 8 else "5-7" if score >= 5 else "0-4"
            distribution[bucket] += 1
            lapsed = event.get("previous_status") in {"familiar", "mastered"} and event.get(
                "new_status"
            ) == "learning"
            mastered = event.get("previous_status") != "mastered" and event.get(
                "new_status"
            ) == "mastered"
            lapse_count += int(lapsed)
            mastery_count += int(mastered)
            day = datetime.fromisoformat(event["reviewed_at"]).astimezone(now.tzinfo).date().isoformat()
            for group in (daily_index.get(day), category_index[event["category"]]):
                if group is None:
                    continue
                group["review_count"] += 1
                group["_score_total"] += score
                group["lapse_count"] += int(lapsed)
                group["mastery_count"] += int(mastered)
        mastery_event_ids = {
            event["id"]
            for event in events
            if event.get("previous_status") != "mastered"
            and event.get("new_status") == "mastered"
        }
        for record in records:
            mastered_at = parse_timestamp(record.get("mastered_at"))
            if (
                record["id"] in mastery_event_ids
                or mastered_at is None
                or mastered_at < cutoff
            ):
                continue
            mastery_count += 1
            day = mastered_at.astimezone(now.tzinfo).date().isoformat()
            if day in daily_index:
                daily_index[day]["mastery_count"] += 1
            category_index[record["category"]]["mastery_count"] += 1
        for group in [*daily_index.values(), *category_index.values()]:
            if group["review_count"]:
                group["average_score"] = round(
                    group.pop("_score_total") / group["review_count"], 2
                )
            else:
                group.pop("_score_total")
        due_records = [
            record
            for record in records
            if record["status"] != "mastered"
            and (
                record.get("next_review_at") is None
                or datetime.fromisoformat(record["next_review_at"]) <= now
            )
        ]
        due_by_status = Counter(record["status"] for record in due_records)
        due_by_category = Counter(record["category"] for record in due_records)
        snapshot_totals = counts_for({r["id"]: r for r in records})["totals"]
        return {
            "period_days": days,
            "review_count": len(events),
            "average_score": round(average, 2) if average is not None else None,
            "status_counts": snapshot_totals,
            "snapshot_totals": snapshot_totals,
            "mastered_random_pool": snapshot_totals["mastered"],
            "daily": list(daily_index.values()),
            "by_category": list(category_index.values()),
            "score_distribution": distribution,
            "due_backlog": {
                "total": len(due_records),
                "by_status": {status: due_by_status[status] for status in ("learning", "familiar", "mastered")},
                "by_category": {category: due_by_category[category] for category in CATEGORIES},
            },
            "lapse_count": lapse_count,
            "mastery_count": mastery_count,
            "events": sorted(events, key=lambda event: event["reviewed_at"]),
        }

    def validate(self) -> dict[str, Any]:
        try:
            database = self.store.read_unvalidated()
            self.store.archived_reviews()
        except RecordError as exc:
            return {"valid": False, "issue_count": 1, "issues": [{"message": str(exc)}]}
        issues = validate_database(database)
        from .papers import PaperService

        paper_result = PaperService(self.store).validate()
        combined_issues = [*issues, *paper_result["issues"]]
        pending_transaction = self.store.pending_transaction()
        return {
            "valid": not combined_issues,
            "issue_count": len(combined_issues),
            "issues": combined_issues,
            "paper_count": paper_result["paper_count"],
            "pending_transaction": (
                "未完成的事务日志将在下一次写操作时先自动回滚"
                if pending_transaction
                else None
            ),
        }

    def repair(self, *, dry_run: bool) -> dict[str, Any]:
        database = self.store.read_unvalidated()
        def apply_repairs(target: dict[str, Any]) -> list[dict[str, Any]]:
            changes = []
            for record in target["records"].values():
                raw_tags = record.get("tags")
                if not isinstance(raw_tags, list) or not all(
                    isinstance(tag, str) for tag in raw_tags
                ):
                    continue
                normalized = normalize_tags(raw_tags)
                if normalized != record.get("tags"):
                    changes.append({"id": record["id"], "field": "tags"})
                    record["tags"] = normalized
                expected_key = record["id"].partition(":")[2]
                if record.get("key") != expected_key:
                    changes.append({"id": record["id"], "field": "key"})
                    record["key"] = expected_key
                score = float(record.get("mastery_score", 0))
                expected_status = status_for_score(score, record)
                if record.get("status") != expected_status:
                    changes.append({"id": record["id"], "field": "status"})
                    record["status"] = expected_status
                expected_mastered_at = (
                    record.get("mastered_at")
                    or record.get("last_reviewed_at")
                    or record.get("last_learned_at")
                    if expected_status == "mastered"
                    else None
                )
                if record.get("mastered_at") != expected_mastered_at:
                    changes.append({"id": record["id"], "field": "mastered_at"})
                    record["mastered_at"] = expected_mastered_at
            return changes

        changes = apply_repairs(database)
        if changes and not dry_run:
            changes = self.store.transaction_unvalidated(apply_repairs)
        return {"dry_run": dry_run, "change_count": len(changes), "changes": changes}

    def backfill_mastered_streak(self, *, dry_run: bool) -> dict[str, Any]:
        """把旧口径下进 mastered 的记录的入档 10 分补进连击。

        旧口径进入 mastered 那一刻把 ``mastered_ten_streak`` 记成 0，入档分不算；
        新口径把入档那次 10 分记作第 1 次。计数为 0 的旧记录补成 1 就能精确复原，
        而且补过之后计数不再是 0，重复执行不会再加，命令天然幂等。
        计数本来就非 0 的旧记录分辨不出「该补 1」还是「已经补过」，不在这条命令的范围内。
        """
        database = self.store.read_unvalidated()

        def credit_entry_ten(target: dict[str, Any]) -> list[dict[str, Any]]:
            changes = []
            for record in target["records"].values():
                if record["status"] != "mastered":
                    continue
                if int(record.get("mastered_ten_streak") or 0) != 0:
                    continue
                record["mastered_ten_streak"] = 1
                changes.append(
                    {
                        "id": record["id"],
                        "category": record["category"],
                        "file": f"mastered-learning-records/{record['category']}.json",
                        "mastered_ten_streak": 1,
                    }
                )
            return changes

        changes = credit_entry_ten(database)
        if changes and not dry_run:
            changes = self.store.transaction_unvalidated(credit_entry_ten)
        return {
            "dry_run": dry_run,
            "change_count": len(changes),
            "changes": changes,
        }

    @staticmethod
    def _looks_like_current_layout_document(document: Any) -> bool:
        if isinstance(document, list):
            return True
        return isinstance(document, dict) and (
            "records" in document or "schema_version" in document
        )

    def migrate_legacy(self, *, dry_run: bool) -> dict[str, Any]:
        current_layout_exists = False
        for category in CATEGORIES:
            for path in (
                self.store.category_path(category),
                self.store.mastered_category_path(category),
            ):
                if not path.exists():
                    continue
                try:
                    document = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise RecordError(f"cannot inspect existing record file {path}: {exc}") from exc
                if self._looks_like_current_layout_document(document):
                    current_layout_exists = True
                    break
            if current_layout_exists:
                break
        if self.store.legacy_data_path.exists() or current_layout_exists:
            raise RecordError(f"record database already exists: {self.store.legacy_data_path}")
        database = empty_database()
        migrated_counts = {status: 0 for status in ("learning", "familiar", "mastered")}
        for location, status in LEGACY_LOCATIONS.items():
            for category in CATEGORIES:
                path = self.store.repo_root / location / f"{category}.json"
                if not path.exists():
                    continue
                try:
                    document = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise RecordError(f"cannot migrate {path}: {exc}") from exc
                if document.get("category") != category or not isinstance(document.get("items"), list):
                    raise RecordError(f"invalid legacy document: {path}")
                for legacy in document["items"]:
                    identifier = str(legacy.get("id", ""))
                    if identifier in database["records"]:
                        raise RecordError(f"duplicate legacy record id: {identifier}")
                    if status == "mastered":
                        learned_at = legacy.get("mastered_at") or now_iso()
                        migrated_summary = legacy.get("summary") or "Migrated mastered record"
                        record = new_record(
                            {
                                "category": category,
                                "key": identifier.partition(":")[2],
                                "title": legacy.get("title", identifier),
                                "explanation": migrated_summary,
                                "source": migrated_summary,
                                "example": "",
                                "tags": ["migrated-mastered-record"],
                            },
                            timestamp=learned_at,
                        )
                        record.update(
                            {
                                "status": "mastered",
                                "mastery_score": 10.0,
                                "high_score_streak": 1,
                                "mastered_at": learned_at,
                            }
                        )
                    else:
                        legacy_score = float(legacy.get("mastery_score", 0))
                        inferred_status = (
                            "mastered"
                            if legacy_score == 10
                            else "familiar"
                            if legacy_score >= 8
                            else "learning"
                        )
                        record = new_record(
                            {
                                "category": category,
                                "key": identifier.partition(":")[2],
                                "title": legacy.get("title", identifier),
                                "explanation": legacy.get("explanation", "Migrated record"),
                                "source": legacy.get("source", ""),
                                "example": legacy.get("example", ""),
                                "tags": legacy.get("tags", []),
                            },
                            timestamp=legacy.get("first_learned_at") or now_iso(),
                        )
                        record.update(
                            {
                                "status": inferred_status,
                                "last_learned_at": legacy.get("last_learned_at")
                                or record["first_learned_at"],
                                "learned_count": int(legacy.get("learned_count", 1)),
                                "mastery_score": legacy_score,
                                "review_count": int(legacy.get("review_count", 0)),
                                "high_score_streak": int(legacy.get("high_score_streak", 0)),
                                "last_reviewed_at": legacy.get("last_reviewed_at"),
                            }
                        )
                        if inferred_status == "mastered":
                            record["mastered_at"] = (
                                legacy.get("last_reviewed_at")
                                or legacy.get("last_learned_at")
                                or record["first_learned_at"]
                            )
                    database["records"][identifier] = record
                    migrated_counts[record["status"]] += 1
        issues = validate_database(database)
        if issues:
            raise RecordError(f"legacy migration would create invalid data: {issues[0]['message']}")
        result = {
            "dry_run": dry_run,
            "record_count": len(database["records"]),
            "counts": migrated_counts,
            "target": str(self.store.learning_dir),
        }
        if not dry_run:
            self.store.replace(database)
        return result
