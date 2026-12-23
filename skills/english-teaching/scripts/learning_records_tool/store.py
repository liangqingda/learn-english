"""Atomic JSON persistence for learning records."""

from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, TypeVar

from .models import (
    CATEGORIES,
    SCHEMA_VERSION,
    TAG_FORMAT_RE,
    RecordError,
    empty_database,
    normalize_key,
    parse_timestamp,
    validate_database,
)


T = TypeVar("T")
Write = tuple[Path, Any, Callable[[Any], list[dict[str, Any]]]]


def validate_archive(events: Any) -> list[dict[str, Any]]:
    if not isinstance(events, list):
        return [{"message": "archived reviews must be an array"}]
    for event in events:
        try:
            if (not isinstance(event, dict) or event["category"] not in CATEGORIES
                    or not isinstance(event["id"], str)
                    or not parse_timestamp(event["reviewed_at"])
                    or not 0 <= event["score"] <= 10):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            return [{"message": "invalid archived review"}]
    return []


class RecordStore:
    MASTERED_FIELDS = (
        "id",
        "key",
        "title",
        "explanation",
        "example",
        "tags",
        "mastered_at",
        # 已掌握记录被抽查时，连续 10 分的次数要跨归档保留，否则每次写入都被精简掉，
        # “连续三次 10 分自动删除”永远数不到第 3 次。
        "mastered_ten_streak",
        "mistakes",
    )

    def __init__(self, repo_root: Path):
        self.repo_root = repo_root.resolve()
        self.learning_dir = self.repo_root / "learning-records"
        self.mastered_dir = self.repo_root / "mastered-learning-records"
        self.legacy_data_path = self.learning_dir / "records.json"
        self.legacy_mastered_path = self.learning_dir / "mastered.json"
        self.data_path = self.legacy_data_path
        self.mastered_path = self.legacy_mastered_path
        self.review_claims_path = self.learning_dir / ".review-claims.json"
        self.archive_path = self.learning_dir / "history" / "reviews.json"
        self.txn_dir = self.learning_dir / ".txn"
        self.txn_journal_path = self.learning_dir / ".txn-journal.json"
        self.txn_recovery_log_path = self.learning_dir / ".txn-recovery.log"

    def category_path(self, category: str) -> Path:
        self._require_category(category)
        return self.learning_dir / f"{category}.json"

    def mastered_category_path(self, category: str) -> Path:
        self._require_category(category)
        return self.mastered_dir / f"{category}.json"

    @staticmethod
    def _require_category(category: str) -> None:
        if category not in CATEGORIES:
            raise RecordError(
                f"invalid category {category!r}; expected one of: {', '.join(CATEGORIES)}"
            )

    def exists(self) -> bool:
        return (
            self.legacy_data_path.exists()
            or any(self.category_path(category).exists() for category in CATEGORIES)
            or any(self.mastered_category_path(category).exists() for category in CATEGORIES)
        )

    def _uses_category_layout(self) -> bool:
        return any(self.category_path(category).exists() for category in CATEGORIES) or any(
            self.mastered_category_path(category).exists() for category in CATEGORIES
        )

    @contextmanager
    def _exclusive_lock(self):
        import fcntl

        self.learning_dir.mkdir(parents=True, exist_ok=True)
        lock_path = self.learning_dir / ".records.lock"
        with lock_path.open("a", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    @staticmethod
    def _empty_category_database(category: str, revision: int = 0) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "revision": revision,
            "category": category,
            "records": {},
        }

    @staticmethod
    def _category_database(
        category: str,
        records: dict[str, dict[str, Any]],
        revision: int,
    ) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "revision": revision,
            "category": category,
            "records": dict(sorted(records.items())),
        }

    @staticmethod
    def _validate_category_database(
        database: Any,
        category: str,
        *,
        allow_mastered: bool,
    ) -> list[dict[str, Any]]:
        issues = validate_database(database)
        if issues:
            return issues
        if database.get("category") not in {None, category}:
            return [
                {
                    "id": None,
                    "field": "category",
                    "message": f"file category must be {category}",
                }
            ]
        for identifier, record in database["records"].items():
            if record["category"] != category:
                return [
                    {
                        "id": identifier,
                        "field": "category",
                        "message": f"record category must be {category}",
                    }
                ]
            if not allow_mastered and record["status"] == "mastered":
                return [
                    {
                        "id": identifier,
                        "field": "status",
                        "message": "mastered records belong in mastered-learning-records",
                    }
                ]
        return []

    def _read_database_file(
        self,
        path: Path,
        *,
        allow_missing: bool = False,
        category: str | None = None,
        allow_mastered: bool = True,
    ) -> dict[str, Any]:
        if not path.exists():
            if allow_missing:
                return (
                    self._empty_category_database(category)
                    if category is not None
                    else empty_database()
                )
            raise RecordError(
                f"record database does not exist: {path}; run migrate-v2 first"
            )
        try:
            with path.open(encoding="utf-8") as handle:
                database = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise RecordError(f"cannot read valid JSON from {path}: {exc}") from exc
        issues = (
            self._validate_category_database(
                database,
                category,
                allow_mastered=allow_mastered,
            )
            if category is not None
            else validate_database(database)
        )
        if issues:
            raise RecordError(f"record database is invalid: {issues[0]['message']}")
        return database

    def _read_mastered_database_file(self, path: Path, category: str) -> dict[str, Any]:
        if not path.exists():
            return self._empty_category_database(category)
        try:
            with path.open(encoding="utf-8") as handle:
                database = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise RecordError(f"cannot read valid JSON from {path}: {exc}") from exc
        issues = self._validate_mastered_database(database, category)
        if issues:
            raise RecordError(f"mastered database is invalid: {issues[0]['message']}")
        return self._hydrate_mastered_database(database, category)

    @classmethod
    def _mastered_records_from_storage(
        cls, database: Any
    ) -> list[tuple[str | None, dict[str, Any]]]:
        if isinstance(database, list):
            return [(None, record) for record in database]
        if isinstance(database, dict) and isinstance(database.get("records"), dict):
            return list(database["records"].items())
        return []

    @staticmethod
    def _mastered_identifier(
        record: dict[str, Any],
        category: str,
        fallback_index: int,
        used_identifiers: set[str],
    ) -> str:
        stored_identifier = record.get("id")
        if isinstance(stored_identifier, str) and stored_identifier.strip():
            identifier = stored_identifier
        else:
            title_key = normalize_key(str(record.get("title") or ""))
            suffix = title_key or f"mastered-record-{fallback_index + 1}"
            identifier = f"{category}:{suffix}"
        if identifier not in used_identifiers:
            used_identifiers.add(identifier)
            return identifier
        prefix = identifier
        counter = 2
        while f"{prefix}-{counter}" in used_identifiers:
            counter += 1
        identifier = f"{prefix}-{counter}"
        used_identifiers.add(identifier)
        return identifier

    @classmethod
    def _validate_mastered_database(
        cls, database: Any, category: str
    ) -> list[dict[str, Any]]:
        issues: list[dict[str, Any]] = []
        if not isinstance(database, (dict, list)):
            return [
                {
                    "id": None,
                    "field": None,
                    "message": "database root must be an object or array",
                }
            ]
        if isinstance(database, dict):
            if database.get("schema_version") != SCHEMA_VERSION:
                issues.append(
                    {
                        "id": None,
                        "field": "schema_version",
                        "message": f"schema_version must be {SCHEMA_VERSION}",
                    }
                )
            revision = database.get("revision")
            if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
                issues.append(
                    {
                        "id": None,
                        "field": "revision",
                        "message": "revision must be a non-negative integer",
                    }
                )
            if database.get("category") not in {None, category}:
                issues.append(
                    {
                        "id": None,
                        "field": "category",
                        "message": f"file category must be {category}",
                    }
                )
        records = cls._mastered_records_from_storage(database)
        if isinstance(database, list) and not records:
            return issues
        if not records:
            if isinstance(database, dict) and database.get("records") == {}:
                return issues
            issues.append(
                {
                    "id": None,
                    "field": "records",
                    "message": "records must be an object or array",
                }
            )
            return issues
        used_identifiers: set[str] = set()
        for index, (stored_identifier, record) in enumerate(records):
            if stored_identifier is not None and not isinstance(stored_identifier, str):
                issues.append(
                    {"id": None, "field": "records", "message": "record keys must be strings"}
                )
                continue
            if not isinstance(record, dict):
                issues.append(
                    {"id": stored_identifier, "field": None, "message": "record must be an object"}
                )
                continue
            identifier = cls._mastered_identifier(record, category, index, used_identifiers)
            if not identifier.startswith(f"{category}:"):
                issues.append(
                    {
                        "id": identifier,
                        "field": "id",
                        "message": f"mastered record id must start with {category}:",
                    }
                )
            if stored_identifier is not None and record.get("id") not in {None, identifier}:
                issues.append(
                    {"id": identifier, "field": "id", "message": "record id must match its object key"}
                )
            record_category = record.get("category", category)
            if record_category != category:
                issues.append(
                    {
                        "id": identifier,
                        "field": "category",
                        "message": f"record category must be {category}",
                    }
                )
            if record.get("status", "mastered") != "mastered":
                issues.append(
                    {"id": identifier, "field": "status", "message": "status must be mastered"}
                )
            for field in ("title", "explanation"):
                if not isinstance(record.get(field), str) or not record[field].strip():
                    issues.append(
                        {"id": identifier, "field": field, "message": f"{field} must not be empty"}
                    )
            if "source" in record and (
                not isinstance(record.get("source"), str) or not record["source"].strip()
            ):
                issues.append(
                    {"id": identifier, "field": "source", "message": "source must not be empty"}
                )
            if "example" in record and not isinstance(record.get("example", ""), str):
                issues.append(
                    {"id": identifier, "field": "example", "message": "example must be a string"}
                )
            tags = record.get("tags")
            if tags is not None:
                if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
                    issues.append(
                        {
                            "id": identifier,
                            "field": "tags",
                            "message": "tags must be an array of strings",
                        }
                    )
                elif len(tags) != len({tag.casefold() for tag in tags}):
                    issues.append(
                        {
                            "id": identifier,
                            "field": "tags",
                            "message": "tags must not contain duplicates",
                        }
                    )
                else:
                    malformed = [
                        tag for tag in tags if not TAG_FORMAT_RE.fullmatch(tag)
                    ]
                    if malformed:
                        issues.append(
                            {
                                "id": identifier,
                                "field": "tags",
                                "message": (
                                    "tags must be lowercase ASCII hyphenated words "
                                    f"(e.g. `word-choice`): {', '.join(malformed)}"
                                ),
                            }
                        )
            try:
                mastered_at = parse_timestamp(record.get("mastered_at"))
                if mastered_at is None:
                    raise ValueError("mastered_at is required")
            except (TypeError, ValueError):
                issues.append(
                    {
                        "id": identifier,
                        "field": "mastered_at",
                        "message": "mastered_at must be an ISO timestamp with timezone",
                    }
                )
            if "mastered_ten_streak" in record:
                streak = record.get("mastered_ten_streak")
                if (
                    not isinstance(streak, int)
                    or isinstance(streak, bool)
                    or streak < 0
                ):
                    issues.append(
                        {
                            "id": identifier,
                            "field": "mastered_ten_streak",
                            "message": "mastered_ten_streak must be a non-negative integer",
                        }
                    )
        return issues

    @classmethod
    def _hydrate_mastered_database(cls, database: Any, category: str) -> dict[str, Any]:
        if isinstance(database, dict) and isinstance(database.get("records"), dict):
            database = {**database, "category": category}
            issues = cls._validate_category_database(database, category, allow_mastered=True)
            if not issues and all(
                record["status"] == "mastered"
                for record in database["records"].values()
            ):
                return {
                    **database,
                    "records": dict(sorted(database["records"].items())),
                }

        records = {}
        used_identifiers: set[str] = set()
        for index, (_stored_identifier, record) in enumerate(
            cls._mastered_records_from_storage(database)
        ):
            identifier = cls._mastered_identifier(record, category, index, used_identifiers)
            mastered_at = record["mastered_at"]
            records[identifier] = {
                "id": identifier,
                "category": category,
                "key": record.get("key") or identifier.partition(":")[2],
                "status": "mastered",
                "title": record["title"],
                "explanation": record["explanation"],
                **({"mistakes": record["mistakes"]} if "mistakes" in record else {}),
                "source": record.get("source") or record["explanation"],
                "example": record.get("example", ""),
                "tags": record.get("tags", []),
                "first_learned_at": mastered_at,
                "last_learned_at": mastered_at,
                "learned_count": 1,
                "mastery_score": 10.0,
                "review_count": 0,
                "high_score_streak": 1,
                "last_reviewed_at": mastered_at,
                "next_review_at": None,
                "lapse_count": 0,
                "mastered_at": mastered_at,
                "mastered_ten_streak": int(record.get("mastered_ten_streak", 0) or 0),
                "review_history": [],
            }
        hydrated = {
            "schema_version": SCHEMA_VERSION,
            "revision": database.get("revision", 0) if isinstance(database, dict) else 0,
            "category": category,
            "records": dict(sorted(records.items())),
        }
        full_issues = cls._validate_category_database(
            hydrated, category, allow_mastered=True
        )
        if full_issues:
            raise RecordError(f"mastered database is invalid: {full_issues[0]['message']}")
        return hydrated

    @classmethod
    def _slim_mastered_records(cls, records: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {field: record[field] for field in cls.MASTERED_FIELDS if field in record}
            for _identifier, record in sorted(records.items())
        ]

    @staticmethod
    def _merge_databases(
        primary: dict[str, Any], mastered: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if not isinstance(primary, dict) or (
            mastered is not None and not isinstance(mastered, dict)
        ):
            raise RecordError("database root must be an object")
        mastered = mastered or empty_database()
        records = {**primary.get("records", {})}
        overlap = set(records).intersection(mastered.get("records", {}))
        if overlap:
            raise RecordError(f"record exists in both databases: {sorted(overlap)[0]}")
        records.update(mastered.get("records", {}))
        return {
            "schema_version": SCHEMA_VERSION,
            "revision": max(
                int(primary.get("revision", 0)),
                int(mastered.get("revision", 0)),
            ),
            "records": dict(sorted(records.items())),
        }

    def _merge_category_files(
        self,
        reader: Callable[[str], dict[str, Any]],
    ) -> dict[str, Any]:
        merged = empty_database()
        invalid_schema_version: Any = None
        for category in CATEGORIES:
            database = reader(category)
            if (
                isinstance(database, dict)
                and database.get("schema_version") != SCHEMA_VERSION
                and invalid_schema_version is None
            ):
                invalid_schema_version = database.get("schema_version")
            merged = self._merge_databases(merged, database)
        if invalid_schema_version is not None:
            merged["schema_version"] = invalid_schema_version
        return merged

    def _load_category_layout(self, *, allow_missing: bool = False) -> dict[str, Any]:
        primary = self._merge_category_files(
            lambda category: self._read_database_file(
                self.category_path(category),
                allow_missing=allow_missing,
                category=category,
                allow_mastered=False,
            )
        )
        mastered = self._merge_category_files(
            lambda category: self._read_mastered_database_file(
                self.mastered_category_path(category),
                category,
            )
        )
        return self._merge_databases(primary, mastered)

    def _load_legacy_layout(self, *, allow_missing: bool = False) -> dict[str, Any]:
        primary = self._read_database_file(self.legacy_data_path, allow_missing=allow_missing)
        mastered = (
            self._read_mastered_database_file(self.legacy_mastered_path, "usage")
            if self.legacy_mastered_path.exists()
            else empty_database()
        )
        return self._merge_databases(primary, mastered)

    def _load(self, *, allow_missing: bool = False) -> dict[str, Any]:
        if self._uses_category_layout():
            return self._load_category_layout(allow_missing=allow_missing)
        return self._load_legacy_layout(allow_missing=allow_missing)

    def _read_unvalidated_file(self, path: Path, *, allow_missing: bool = False) -> Any:
        if not path.exists():
            if allow_missing:
                return empty_database()
            raise RecordError(f"record database does not exist: {path}")
        try:
            with path.open(encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise RecordError(f"cannot read valid JSON from {path}: {exc}") from exc

    def _read_unvalidated_category_database(self, path: Path, category: str) -> dict[str, Any]:
        if not path.exists():
            return self._empty_category_database(category)
        database = self._read_unvalidated_file(path)
        if isinstance(database, dict):
            database.setdefault("category", category)
            return database
        return database

    def read_unvalidated(self) -> dict[str, Any]:
        if not self._uses_category_layout():
            primary = self._read_unvalidated_file(self.legacy_data_path)
            mastered = (
                self._read_mastered_database_file(self.legacy_mastered_path, "usage")
                if self.legacy_mastered_path.exists()
                else empty_database()
            )
            return self._merge_databases(primary, mastered)

        primary = self._merge_category_files(
            lambda category: self._read_unvalidated_category_database(
                self.category_path(category), category
            )
        )
        mastered = self._merge_category_files(
            lambda category: self._read_mastered_database_file(
                self.mastered_category_path(category), category
            )
        )
        merged = self._merge_databases(primary, mastered)
        if primary.get("schema_version") != SCHEMA_VERSION:
            merged["schema_version"] = primary.get("schema_version")
        elif mastered.get("schema_version") != SCHEMA_VERSION:
            merged["schema_version"] = mastered.get("schema_version")
        return merged

    def read(self) -> dict[str, Any]:
        return self._load()

    def _load_review_claims(self) -> dict[str, Any]:
        if not self.review_claims_path.exists():
            return {"claims": {}}
        try:
            with self.review_claims_path.open(encoding="utf-8") as handle:
                claims = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise RecordError(
                f"cannot read valid JSON from {self.review_claims_path}: {exc}"
            ) from exc
        if not isinstance(claims, dict) or not isinstance(claims.get("claims"), dict):
            raise RecordError("review claims file is invalid")
        return claims

    def _write_review_claims(self, claims: dict[str, Any]) -> None:
        import tempfile

        self.review_claims_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".review-claims.", suffix=".tmp", dir=self.review_claims_path.parent
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(claims, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_name, self.review_claims_path)
        except Exception:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass
            raise

    def _write_file(
        self,
        path: Path,
        database: Any,
        *,
        validate: Callable[[Any], list[dict[str, Any]]] = validate_database,
    ) -> None:
        import tempfile

        issues = validate(database)
        if issues:
            raise RecordError(f"refusing to write invalid records: {issues[0]['message']}")
        path.parent.mkdir(parents=True, exist_ok=True)
        file_mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(database, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary_name, file_mode)
            os.replace(temporary_name, path)
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except Exception:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass
            raise

    def _restore_file(self, path: Path, content: bytes | None, mode: int | None) -> None:
        """Restore one file exactly as it was before a coordinated write."""
        import tempfile

        if content is None:
            try:
                path.unlink()
            except FileNotFoundError:
                return
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{path.stem}.rollback.", suffix=".tmp", dir=path.parent
            )
            try:
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())
                if mode is not None:
                    os.chmod(temporary_name, mode)
                os.replace(temporary_name, path)
            except Exception:
                try:
                    os.unlink(temporary_name)
                except FileNotFoundError:
                    pass
                raise

        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

    @staticmethod
    def _canonical_json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"

    def _begin_transaction_journal(
        self,
        pre_images: list[tuple[Path, bytes | None, int | None]],
        revision: int,
    ) -> None:
        """Persist pre-images of every target file before any replace happens.

        If the process dies mid-write, the next command restores these
        pre-images instead of leaving half of a coordinated write applied.
        """
        import shutil
        import tempfile

        if self.txn_journal_path.exists():
            # Never clobber recovery data from an earlier interrupted write.
            self.recover_incomplete_transaction()
        self.txn_dir.mkdir(parents=True, exist_ok=True)
        entries: list[dict[str, Any]] = []
        for index, (path, content, mode) in enumerate(pre_images):
            backup_path = None
            if content is not None:
                backup_path = self.txn_dir / f"backup-{index}-{path.name}"
                backup_path.write_bytes(content)
                try:
                    shutil.copystat(path, backup_path)
                except OSError:
                    pass
            entries.append(
                {
                    "target": str(path),
                    "backup": str(backup_path) if backup_path is not None else None,
                    "mode": mode,
                }
            )
        journal = {"revision": revision, "entries": entries}
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".txn-journal.", suffix=".tmp", dir=self.learning_dir
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(journal, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_name, self.txn_journal_path)
        except Exception:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass
            raise

    def _finish_transaction_journal(self) -> None:
        import shutil

        try:
            self.txn_journal_path.unlink()
        except FileNotFoundError:
            pass
        if self.txn_dir.exists():
            shutil.rmtree(self.txn_dir, ignore_errors=True)

    def _restore_transaction_journal(self, journal: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        for entry in journal.get("entries", []):
            target = Path(str(entry.get("target", "")))
            backup = entry.get("backup")
            content: bytes | None = None
            if backup:
                backup_path = Path(str(backup))
                try:
                    content = backup_path.read_bytes()
                except OSError as exc:
                    errors.append(f"{target}: cannot read backup {backup_path}: {exc}")
                    continue
            try:
                self._restore_file(target, content, entry.get("mode"))
            except Exception as exc:  # pragma: no cover - defensive
                errors.append(f"{target}: {exc}")
        return errors

    def recover_incomplete_transaction(self) -> dict[str, Any] | None:
        """Restore a journal left behind by an interrupted coordinated write."""
        if not self.txn_journal_path.exists():
            return None
        try:
            journal = json.loads(self.txn_journal_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RecordError(
                f"cannot read pending transaction journal {self.txn_journal_path}: {exc}; "
                "inspect the file manually (its pre-images live in the same .txn/ directory) "
                "before deleting it"
            ) from exc
        if not isinstance(journal, dict):
            raise RecordError("pending transaction journal is invalid")
        errors = self._restore_transaction_journal(journal)
        if errors:
            raise RecordError(
                "pending transaction recovery failed; some files may already be restored, "
                "check each target before writing again: " + "; ".join(errors)
            )
        self._finish_transaction_journal()
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        try:
            with self.txn_recovery_log_path.open("a", encoding="utf-8") as handle:
                handle.write(
                    f"{stamp} recovered revision {journal.get('revision')} "
                    f"({len(journal.get('entries', []))} files)\n"
                )
        except OSError:
            pass
        return journal

    def pending_transaction(self) -> dict[str, Any] | None:
        if not self.txn_journal_path.exists():
            return None
        try:
            journal = json.loads(self.txn_journal_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"invalid": True, "path": str(self.txn_journal_path)}
        if isinstance(journal, dict):
            return journal
        return {"invalid": True, "path": str(self.txn_journal_path)}

    def _current_document(self, path: Path) -> Any | None:
        if not path.exists():
            return None
        return self._read_unvalidated_file(path)

    def _split_databases(
        self, database: dict[str, Any]
    ) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
        revision = int(database["revision"])
        learning: dict[str, dict[str, Any]] = {}
        mastered: dict[str, list[dict[str, Any]]] = {}
        for category in CATEGORIES:
            learning_records = {
                identifier: record
                for identifier, record in database["records"].items()
                if record["category"] == category and record["status"] != "mastered"
            }
            mastered_records = {
                identifier: record
                for identifier, record in database["records"].items()
                if record["category"] == category and record["status"] == "mastered"
            }
            learning[category] = self._category_database(
                category,
                learning_records,
                revision,
            )
            mastered[category] = self._slim_mastered_records(mastered_records)
        return learning, mastered

    def archived_reviews(self) -> list[dict[str, Any]]:
        if not self.archive_path.exists():
            return []
        events = self._read_unvalidated_file(self.archive_path)
        issues = validate_archive(events)
        if issues:
            raise RecordError(issues[0]["message"])
        return events

    def _write(
        self,
        database: dict[str, Any],
        *,
        force_all: bool = False,
        extra_writes: tuple[Write, ...] = (),
    ) -> None:
        # Recover before snapshotting: rollback images must describe the
        # post-recovery state, not files a previous crash half-overwrote.
        if self.txn_journal_path.exists():
            self.recover_incomplete_transaction()
        if os.environ.get("LEARN_ENGLISH_FAIL_BEFORE_REPLACE") == "1":
            raise RecordError("injected failure before atomic replace")

        learning, mastered = self._split_databases(database)
        writes: list[Write] = []

        for category in CATEGORIES:
            learning_path = self.category_path(category)
            learning_document = learning[category]
            current_learning = self._current_document(learning_path)
            mastered_path = self.mastered_category_path(category)
            mastered_document = mastered[category]
            current_mastered = self._current_document(mastered_path)

            if current_learning is None:
                learning_changed = True
            else:
                comparable_learning = {
                    **learning_document,
                    "revision": current_learning.get("revision", 0),
                }
                learning_changed = self._canonical_json(
                    current_learning
                ) != self._canonical_json(comparable_learning)

            mastered_changed = bool(current_mastered is not None or mastered_document) and (
                self._canonical_json(current_mastered)
                != self._canonical_json(mastered_document)
            )
            if not force_all and not learning_changed and not mastered_changed:
                learning_document["revision"] = current_learning.get("revision", 0)

            if force_all or self._canonical_json(current_learning) != self._canonical_json(
                learning_document
            ):
                writes.append(
                    (
                        learning_path,
                        learning_document,
                        lambda value, category=category: self._validate_category_database(
                            value, category, allow_mastered=False
                        ),
                    )
                )

            if force_all or current_mastered is not None or mastered_document:
                if self._canonical_json(current_mastered) != self._canonical_json(mastered_document):
                    writes.append(
                        (
                            mastered_path,
                            mastered_document,
                            lambda value, category=category: self._validate_mastered_database(
                                value, category
                            ),
                        )
                    )

        # 精简归档和退出复习库都会移除活动历史。只转存本次要移出的事件。
        retiring = [r for r in database["records"].values() if r["status"] == "mastered"]
        retiring.extend(database.get("retired", []))
        events = [
            {**event, "id": r["id"], "category": r["category"]}
            for r in retiring for event in r["review_history"]
        ]
        moved = database.get("moved_ids", {})
        if events or moved:
            archive = self.archived_reviews()
            changed = False
            for event in archive:
                if event["id"] in moved:
                    new_id = moved[event["id"]]
                    event.update(id=new_id, category=new_id.partition(":")[0])
                    changed = True
            if events or changed:
                writes.append((self.archive_path, archive + events, validate_archive))
        writes.extend(extra_writes)

        snapshots = {
            path: (
                path.read_bytes() if path.exists() else None,
                path.stat().st_mode & 0o777 if path.exists() else None,
            )
            for path, _document, _validator in writes
        }
        attempted: list[Path] = []
        journal_created = False
        pre_images = [(path, *snapshots[path]) for path, _document, _validator in writes]
        if pre_images:
            self._begin_transaction_journal(
                pre_images, int(database.get("revision", 0))
            )
            journal_created = True
        try:
            for path, document, validator in writes:
                attempted.append(path)
                self._write_file(path, document, validate=validator)
        except Exception as write_error:
            rollback_errors = []
            for path in reversed(attempted):
                content, mode = snapshots[path]
                try:
                    self._restore_file(path, content, mode)
                except Exception as rollback_error:
                    rollback_errors.append(f"{path}: {rollback_error}")
            if journal_created and not rollback_errors:
                self._finish_transaction_journal()
            if rollback_errors:
                raise RecordError(
                    f"record write failed ({write_error}); rollback also failed: "
                    + "; ".join(rollback_errors)
                ) from write_error
            raise RecordError(
                f"record write failed; all changes from this operation were rolled back: {write_error}"
            ) from write_error
        else:
            if journal_created:
                self._finish_transaction_journal()

    def initialize(
        self,
        database: dict[str, Any],
        *,
        before_write: Callable[[], None] | None = None,
        after_write: Callable[[], None] | None = None,
    ) -> None:
        self.learning_dir.mkdir(parents=True, exist_ok=True)
        self.mastered_dir.mkdir(parents=True, exist_ok=True)
        if self.exists():
            raise RecordError("record database already exists")
        if before_write:
            before_write()
        self._write(database, force_all=True)
        if after_write:
            after_write()

    def transaction(
        self,
        operation: Callable[[dict[str, Any]], T],
        *,
        before_write: Callable[[], None] | None = None,
        after_write: Callable[[], None] | None = None,
        drop_claims: tuple[str, ...] = (),
    ) -> T:
        with self._exclusive_lock():
            self.learning_dir.mkdir(parents=True, exist_ok=True)
            self.mastered_dir.mkdir(parents=True, exist_ok=True)
            self.recover_incomplete_transaction()
            if before_write:
                before_write()
            database = self._load()
            result = operation(database)
            database["revision"] += 1
            database["records"] = dict(sorted(database["records"].items()))
            extra = ()
            if drop_claims:
                claims = self._load_review_claims()
                if any(key in claims["claims"] for key in drop_claims):
                    for key in drop_claims:
                        claims["claims"].pop(key, None)
                    extra = ((self.review_claims_path, claims, lambda _: []),)
            self._write(database, extra_writes=extra)
            if after_write:
                after_write()
            return result

    def review_claims_transaction(
        self,
        operation: Callable[[dict[str, Any], dict[str, Any]], T],
    ) -> T:
        with self._exclusive_lock():
            self.recover_incomplete_transaction()
            database = self._load()
            claims = self._load_review_claims()
            result = operation(database, claims)
            self._write_review_claims(claims)
            return result

    def read_review_claims(self) -> dict[str, Any]:
        with self._exclusive_lock():
            return self._load_review_claims()

    def transaction_releasing_claim(
        self,
        identifier: str,
        operation: Callable[[dict[str, Any]], T],
        *,
        claim_owner: str | None = None,
        claim_token: str | None = None,
        drop_claim: bool = False,
        replay: Callable[[dict[str, Any]], T | None] | None = None,
    ) -> T:
        """在当前事务里写记录，并顺手清掉 ``identifier`` 的复习领取凭据。

        ``drop_claim`` 给删除这类「记录本来就要消失」的调用方用：凭据不管归谁、
        是否过期，都随记录一起作废，避免凭据留在 ``.review-claims.json`` 里指向
        一条已经不存在的记录。普通评分写入仍然必须带 owner + token。
        """
        with self._exclusive_lock():
            self.learning_dir.mkdir(parents=True, exist_ok=True)
            self.mastered_dir.mkdir(parents=True, exist_ok=True)
            self.recover_incomplete_transaction()
            database = self._load()
            if replay is not None:
                previous = replay(database)
                if previous is not None:
                    return previous
            claims = self._load_review_claims()
            claim_index = claims.setdefault("claims", {})
            claim = claim_index.get(identifier)
            claim_was_present = claim is not None
            if drop_claim:
                # 记录要被删掉了：凭据没有意义，不校验 owner / token
                claim = None
            if claim is not None:
                try:
                    expires_at = parse_timestamp(claim.get("expires_at"))
                except (TypeError, ValueError):
                    expires_at = None
                if expires_at is None or expires_at <= datetime.now().astimezone():
                    claim_index.pop(identifier, None)
                    claim = None
            if claim is not None:
                if not claim_owner or not claim_token:
                    raise RecordError("claim owner and token are required for this review")
                if claim.get("owner") != claim_owner or claim.get("token") != claim_token:
                    raise RecordError("review claim owner or token does not match")
            elif claim_owner is not None or claim_token is not None:
                raise RecordError(f"review claim does not exist: {identifier}")
            removed = claim_was_present
            result = operation(database)
            database["revision"] += 1
            database["records"] = dict(sorted(database["records"].items()))
            self._write(database)
            claim_warning = None
            if removed:
                claim_index.pop(identifier, None)
                try:
                    self._write_review_claims(claims)
                except Exception as exc:
                    claim_warning = f"review saved but claim cleanup failed: {exc}"
            if isinstance(result, dict):
                result["claim_released"] = removed and claim_warning is None
                if claim_warning is not None:
                    result["warning"] = claim_warning
            return result

    def transaction_unvalidated(
        self,
        operation: Callable[[dict[str, Any]], T],
        *,
        before_write: Callable[[], None] | None = None,
        after_write: Callable[[], None] | None = None,
    ) -> T:
        with self._exclusive_lock():
            self.learning_dir.mkdir(parents=True, exist_ok=True)
            self.mastered_dir.mkdir(parents=True, exist_ok=True)
            self.recover_incomplete_transaction()
            if before_write:
                before_write()
            database = self.read_unvalidated()
            result = operation(database)
            database["revision"] = int(database.get("revision", 0)) + 1
            database["records"] = dict(sorted(database["records"].items()))
            self._write(database)
            if after_write:
                after_write()
            return result

    def replace(
        self,
        database: dict[str, Any],
        *,
        before_write: Callable[[], None] | None = None,
        after_write: Callable[[], None] | None = None,
    ) -> None:
        with self._exclusive_lock():
            self.learning_dir.mkdir(parents=True, exist_ok=True)
            self.mastered_dir.mkdir(parents=True, exist_ok=True)
            self.recover_incomplete_transaction()
            if before_write:
                before_write()
            database["revision"] = int(database.get("revision", 0)) + 1
            database["records"] = dict(sorted(database["records"].items()))
            self._write(database, force_all=True)
            if after_write:
                after_write()
