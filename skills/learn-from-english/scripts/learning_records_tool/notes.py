"""删一篇复习笔记，连同它在记录库里的那条记录。

为什么删笔记也要走脚本：笔记是记录的可读副本，这两者只有 ``delete-note`` 会一起消失；
而记录那一半的写入（锁、revision、未掌握 / 已掌握拆分、原子替换）只能由 ``RecordStore``
做，任何调用方自己改 ``learning-records/*.json`` 都会绕开这套约束。

已掌握记录连续三次 10 分的自动删除**只删记录**：那条记录对应的笔记 md 原样保留，
之后仍可按笔记路径练习这个知识点（只是不再有记录可写），因此本模块不再提供
「记录删了顺手删它的笔记」这类函数。
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from .cache import invalidate
from .models import CATEGORIES, RecordError
from .service import RecordService


NOTES_DIR = "notes"
# 归档目录：里面的笔记保留原分类前缀（`archived/errors-x.md`），删除时按前缀认分类。
MASTERED_DIR_NAME = "archived"
NOTE_SUFFIX = ".md"
# 笔记写入归 take-english-study-notes 管（它自己有 notes/.notes.lock），
# 所以删除后收拾引用只触发那条命令，不在这里自己改笔记文件。
NOTE_SCRIPT = Path("skills") / "take-english-study-notes" / "scripts" / "note.py"

# 「基础信息」表里的记录行：`<tr><td>记录 ID / 试卷 ID</td><td>errors:foo</td></tr>`
# 一行取不到就当作「这篇没有记录（如试卷笔记先不认）」，不靠猜。
RECORD_ID_RE = re.compile(r"记录 ID[^<]{0,40}</td>\s*<td>\s*([^<]*?)\s*</td>")
RECORD_ID_FORMAT_RE = re.compile(r"([a-z]+):([a-z0-9]+(?:-[a-z0-9]+)*)")


def note_path_candidates(
    repo_root: Path | str, category: str, key: str
) -> tuple[Path, Path]:
    """一条记录的笔记可能在的两个位置：分类目录与归档目录。

    只读探测（删记录时报「笔记还留着」、改分类前确认没有笔记）要看全两处：
    归档只是把文件挪进 ``archived/``，文件名前缀仍是原分类，记录与它的对应关系不变。
    """
    filename = f"{category}-{key}{NOTE_SUFFIX}"
    notes_dir = Path(repo_root) / NOTES_DIR
    return notes_dir / category / filename, notes_dir / MASTERED_DIR_NAME / filename


def record_id_from_text(text: str) -> str:
    """从笔记正文里取「基础信息」表的记录 ID；取不到回空串。"""
    match = RECORD_ID_RE.search(text)
    return match.group(1).strip() if match else ""


def cleanup_links(repo_root: Path | str, record_ids: list[str]) -> dict[str, Any]:
    """删除之后把指向这些记录的双链还原成原文，返回 note.py 的结果。

    删除一边（md 或记录）之后，别处仍指着它的 `[[<category>:<key>|<原文>]]` 就点空了：
    读者跳进空处，校验器也一直报「指向的记录还没有笔记文件」或「指向不存在的记录」。
    这一步把那些链接换回它显示的那句原话，删除才算真正收尾。

    脚本缺失、跑不起来或输出读不出来时按「跳过」回报并说明原因，不翻转删除结果：
    记录和 md 已经删掉的事实，不能因为收尾步骤跑不了就变成失败。
    """
    wanted = [identifier for identifier in dict.fromkeys(record_ids) if identifier]
    if not wanted:
        return {"ok": True, "changed": False, "removed": 0, "files": [], "record_ids": []}
    script = Path(repo_root) / NOTE_SCRIPT
    if not script.is_file():
        return {"ok": None, "skipped": "note script not found", "record_ids": wanted}
    command = [sys.executable, str(script), "unlink"]
    for identifier in wanted:
        command.extend(["--record", identifier])
    try:
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError as exc:
        return {"ok": None, "skipped": f"cannot run note script: {exc}", "record_ids": wanted}
    try:
        payload = json.loads(completed.stdout or "{}")
    except json.JSONDecodeError:
        return {
            "ok": None,
            "skipped": "note script returned unreadable output",
            "record_ids": wanted,
            "output": completed.stdout.strip()[:400],
        }
    if completed.returncode != 0:
        return {
            "ok": False,
            "record_ids": wanted,
            "error": payload.get("error") or completed.stderr.strip()[:400],
        }
    return payload


class NoteDeletionService:
    """校验笔记路径、读出它的记录 ID，再按记录 ID 让记录服务删那一条。"""

    def __init__(self, repo_root: Path, records: RecordService):
        self.repo_root = Path(repo_root).resolve()
        self.notes_dir = self.repo_root / NOTES_DIR
        self.records = records

    def categories(self) -> tuple[str, ...]:
        """笔记允许的分类，只认 ``notes/categories.json``。

        删除是破坏性操作，清单读不到就**拒绝**而不是猜一套兜底值：清单缺失时
        任何猜出来的分类都可能放行一篇本不该动的笔记。
        """
        config_path = self.notes_dir / "categories.json"
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RecordError(
                f"cannot read note categories {config_path.relative_to(self.repo_root)}: {exc}"
            ) from exc
        entries = config.get("categories") if isinstance(config, dict) else None
        keys = tuple(
            entry["key"]
            for entry in entries or []
            if isinstance(entry, dict) and isinstance(entry.get("key"), str)
        )
        if not keys:
            raise RecordError(
                f"note categories list is empty: {config_path.relative_to(self.repo_root)}"
            )
        return keys

    def resolve(self, note: str) -> Path:
        """把入参收敛成 ``notes/<category>/<category>-<slug>.md``。"""
        raw = Path(note)
        path = raw if raw.is_absolute() else self.repo_root / raw
        path = path.resolve()
        if self.notes_dir not in path.parents:
            raise RecordError(f"note must live under {NOTES_DIR}/: {note}")
        if path.suffix != NOTE_SUFFIX:
            raise RecordError(f"note must be a {NOTE_SUFFIX} file: {note}")
        categories = self.categories()
        directory = path.parent.name
        if directory == MASTERED_DIR_NAME:
            # 归档目录不是分类：分类取文件名前缀
            category = path.name.split("-", 1)[0]
            if category not in categories:
                raise RecordError(
                    f"note file name must start with a known category: {path.name}"
                )
        elif directory not in categories:
            raise RecordError(
                f"note directory must be one of: {', '.join(categories)} or {MASTERED_DIR_NAME}: {note}"
            )
        else:
            category = directory
            if not path.name.startswith(f"{category}-"):
                raise RecordError(
                    f"note file name must start with `{category}-`: {path.name}"
                )
        if not path.is_file():
            raise RecordError(f"note does not exist: {note}")
        return path

    @staticmethod
    def record_category(record_id: str) -> str | None:
        """记录 ID 的分类前缀；不是 ``<五类记录分类>:<key>`` 的（如试卷 ID）返回 None。"""
        match = RECORD_ID_FORMAT_RE.fullmatch(record_id)
        if not match or match.group(1) not in CATEGORIES:
            return None
        return match.group(1)

    def _note_exists_for(self, record_id: str) -> bool:
        """这条记录自己在两处（分类目录 / 归档目录）还有没有一篇笔记。"""
        category = self.record_category(record_id)
        if category is None:
            return False
        key = record_id.split(":", 1)[1]
        return any(
            path.is_file()
            for path in note_path_candidates(self.repo_root, category, key)
        )

    def _record_target(self, path: Path, record_id: str) -> str | None:
        """确认这条记录确实属于这篇笔记；属于就回分类，不属于回 None。

        只在「分类一致 + key 与文件名对得上」时才删记录：笔记里的 ID 写错或过期时
        宁可留着记录并说明原因，也不能顺着一个错 ID 删掉别人的知识点。
        """
        category = self.record_category(record_id)
        # 分类以文件名前缀为准：归档目录（`archived/`）本身不是分类
        file_category = path.name.split("-", 1)[0]
        if category is None or category != file_category:
            return None
        # record_category 已经确认过 `<category>:<key>` 的形态，这里直接取 key
        key = record_id.split(":", 1)[1]
        if f"{category}-{key}{NOTE_SUFFIX}" != path.name:
            return None
        return category

    def delete(
        self,
        note: str,
        keep_record: bool = False,
        keep_note: bool = False,
    ) -> dict[str, Any]:
        """删掉笔记文件，再按记录 ID 删记录；记录那一半失败不掩盖笔记已删的事实。

        两个 ``keep_*`` 开关各让一边留下，所以一共有三种删法：两边都删（默认）、
        只删 md（``keep_record``）、只删记录（``keep_note``）。两个都写等于什么都不删，
        直接拒绝，省得调用方以为「勾了两个就是删两边」。

        ``keep_record`` 时不校验记录 ID 属于谁——保留是用户明确要求的，ID 对不上
        也就谈不上「误删别人的知识点」。``keep_note`` 反过来：md 不动、只有记录该走，
        所以找不到记录、记录 ID 不属于这篇笔记都报错，不让一次「只删记录」白按。
        """
        if keep_record and keep_note:
            raise RecordError(
                "cannot keep both the note and its record: nothing to delete"
            )

        path = self.resolve(note)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise RecordError(f"cannot read note {note}: {exc}") from exc
        record_id = record_id_from_text(text)
        category = self._record_target(path, record_id)
        # 只有「本来该删、因为 keep_record 才留着」的记录才算 kept：
        # 试卷笔记、没有记录 ID 的笔记回 False，调用方才知道不是「保留了一条记录」
        record_kept = keep_record and category is not None
        record: dict[str, Any] | None = None
        record_error: str | None = None

        if keep_note:
            # 只删记录：md 不动，没有「删了一半」这种中间态，失败就直接抛出去
            if category is None:
                raise RecordError(
                    f"note has no record to delete: {record_id or note}"
                )
            deleted = self.records.delete_record(record_id, missing_ok=True)
            if deleted is None:
                raise RecordError(f"record does not exist: {record_id}")
            record = {
                **deleted,
                "mastered": deleted["status"] == "mastered",
            }
            invalidate(self.repo_root)
            return {
                "note": path.relative_to(self.repo_root).as_posix(),
                "note_deleted": False,
                "record_id": record_id,
                "record": record,
                "record_kept": record_kept,
                "record_error": record_error,
                # 记录没了，别处指向它的双链就点空了：md 留着也要把引用收干净
                "link_cleanup": cleanup_links(
                    self.repo_root, [record_id] if category is not None else []
                ),
            }

        try:
            path.unlink()
        except OSError as exc:
            # 文件没删掉就什么都不算删过：记录一条都还没动，直接把原因抛出去
            raise RecordError(f"cannot delete note file {note}: {exc}") from exc
        invalidate(self.repo_root)

        if keep_record:
            # 记录按用户要求原样留着：不删、也不把「ID 与文件名对不上」报成错误
            pass
        elif category is not None:
            try:
                deleted = self.records.delete_record(record_id, missing_ok=True)
            except RecordError as exc:
                record_error = str(exc)
            else:
                if deleted is not None:
                    # file 由记录服务给出：哪份 JSON 变了不在这一层再判一次
                    record = {
                        **deleted,
                        "mastered": deleted["status"] == "mastered",
                    }
        elif self.record_category(record_id) is not None:
            # 分类是学习记录、但 key 与文件名对不上：说明这条 ID 不属于这篇笔记
            record_error = (
                "记录 ID 与笔记文件不一致，已保留记录只删笔记："
                f"{record_id}"
            )

        # 引用收尾只在目标真的点不过去时才做：ID 与文件对不上时记录还留着，
        # 它自己的笔记也许好好的，那时把别处的链接降级就是把好链接拆了。
        cleanup_target = (
            record_id
            if category is not None
            and (record_error is None or not self._note_exists_for(record_id))
            else ""
        )
        return {
            "note": path.relative_to(self.repo_root).as_posix(),
            "note_deleted": True,
            "record_id": record_id,
            "record": record,
            "record_kept": record_kept,
            "record_error": record_error,
            # md 删掉了（默认连带记录一起删）：指向它的双链一律还原成原文
            "link_cleanup": cleanup_links(self.repo_root, [cleanup_target]),
        }
