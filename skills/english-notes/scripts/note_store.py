"""Lock-protected append and replace for human-readable review notes.

Notes under ``notes/`` are a readable copy, not a canonical
data source, so they are never validated by the record store. They are still
written by several conversations at once, which makes a plain
read-modify-write cycle destructive: two sessions that both read the same
file and then write it back silently drop one round.

This module owns every note mutation and makes the whole cycle exclusive:
a single advisory ``flock`` on ``notes/.notes.lock`` covers
read, compose, and the atomic ``os.replace`` that publishes the new file.
Callers never rewrite the file themselves.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import process_notes as output
from note_icons import (
    LEAD_EMOJI_CLASS,
    apply_heading_icons,
    ensure_heading_icon,
    section_order_rank,
)


class NoteError(Exception):
    """Any refusal or failure raised by the note writer."""


NOTES_DIR_NAME = "notes"
# 归档目录：笔记挪进来后保留原分类前缀（`archived/errors-xxx.md`），
# 记录 ID、复习索引与按路径引用都不变；它不是分类，不进 `categories.json`。
MASTERED_DIR_NAME = "archived"
LOCK_FILE_NAME = ".notes.lock"
# 笔记按分类分目录存放（`notes/errors/errors-xxx.md`），目录名就是文件名前缀；
# 分类键本身由 `notes/categories.json` 定义、由 `check_note.py` 校验，
# 写入器只强制「目录名 == 文件名前缀」，不再抄一份分类表。
# slug 只允许小写 ASCII 字母、数字与连字符；中文主题要意译成英文短语（与 check_note 一致）。
SLUG_FILE_RE = re.compile(r"^[a-z0-9][a-z0-9\-]*\.md$")
# 双链方括号里只放记录 ID（分类 + `:` + key），字符集与校验器一致；
# 裸文本升级成双链时先按这个口径核对目标，写法不对的直接拒绝。
LINK_ID_PATTERN = re.compile(r"^[a-z][a-z0-9-]*:[a-z0-9][a-z0-9-]*$")
# 正文里已有的双链：只取方括号里的记录 ID，供反方向扫描判断「这一节链过它没有」。
LINK_TARGET_RE = re.compile(r"\[\[([a-z][a-z0-9-]*:[a-z0-9][a-z0-9-]*)")
# 完整双链：`[[<category>:<key>|<原文>]]`。删除收尾要把整段换回 `|` 后面的原话，
# 所以显示文字单独成组；替换用函数而不是模板串，原话里的反斜杠不会被当成转义。
# 表格单元格里的分隔符写作 `\|`（`[[id\|原文]]`），分隔符前的反斜杠要一起吃掉，
# 否则表格里的链接会漏掉——那正是引用最常出现的位置。
FULL_LINK_RE = re.compile(
    r"\[\[([a-z][a-z0-9-]*:[a-z0-9][a-z0-9-]*)\\?\|([^\[\]\n]+)\]\]"
)
# 只写了 ID 的双链：本来就不合写法，目标没了更没东西可显示，删除收尾时整段去掉。
BARE_LINK_RE = re.compile(r"\[\[([a-z][a-z0-9-]*:[a-z0-9][a-z0-9-]*)\]\]")
# 链接左边紧挨着的词、显示文字开头的词：还原时若两者是同一个，那个词只留句子自己写的那一份。
PRE_LINK_WORD_RE = re.compile(r"([A-Za-z][A-Za-z'’-]*)[^A-Za-z'’\-]*$")
LINK_HEAD_WORD_RE = re.compile(r"\s*([A-Za-z][A-Za-z'’-]*)")
DIVIDER = "---"
# 24 小时制时间戳：小时 00–23、分钟 00–59，不写上午/下午。
STAMP_PATTERN = r"\d{4}-\d{2}-\d{2} ([01]\d|2[0-3]):[0-5]\d"
# 行首装饰性 emoji 的字符类由 note_icons 统一维护：标题上的图标只做分区标识，
# 解析时一律剥掉再比对，落盘时由 `_write` 统一补齐（固定标题与日期区块也不例外）。
HEADING_RE = re.compile(
    rf"^# (?:{LEAD_EMOJI_CLASS}\s*)?"
    rf"(?P<date>\d{{4}}-\d{{2}}-\d{{2}}) (?P<time>([01]\d|2[0-3]):[0-5]\d) · (?P<kind>复习|练习|套题)$"
)
RECORD_ID_ROW_RE = re.compile(r"<tr><td>记录 ID / 试卷 ID</td><td>(.*?)</td></tr>")
UPDATED_ROW_RE = re.compile(r"<tr><td>笔记更新时间</td><td>[^<]*</td></tr>")
GENERATED_ROW_RE = re.compile(
    rf"<tr><td>笔记生成时间</td><td>({STAMP_PATTERN})</td></tr>"
)
# 记录级追踪行：目标知识点、累计复习次数与下次复习由规范记录决定，写入后自动
# 回填，不能让笔记顶部长期停在首轮手抄的旧值。目标知识点行尤其要跟着记录标题走：
# 记录扩到同族新成员后，标题是唯一能让别的笔记「裸提该成员」时被扫描到的入口，
# 这一行跟不上，扫描词表就还是旧的。
ROUND_COUNT_ROW_RE = re.compile(r"<tr><td>累计复习次数</td><td>[^<]*</td></tr>")
NEXT_REVIEW_ROW_RE = re.compile(r"<tr><td>下次复习</td><td>[^<]*</td></tr>")
TOPIC_ROW_RE = re.compile(r"<tr><td>目标知识点</td><td>[^<]*</td></tr>")
SYNCABLE_ROWS = {
    "累计复习次数": ROUND_COUNT_ROW_RE,
    "下次复习": NEXT_REVIEW_ROW_RE,
}
# 身份行只在显式的 `sync` 里跟着记录走：记录标题扩到同族新成员后，这一行不跟着改，
# 别的笔记裸提新成员时扫描词表就没有它。但 `append`/`replace` 这类顺手写入不能动它，
# 只能把不一致报成 `tracking_mismatch`，否则一篇挂错记录的笔记会被悄悄改成「对得上」。
IDENTITY_ROWS = {
    "目标知识点": TOPIC_ROW_RE,
}
# 每个带习题的小节（含 `## 本轮习题`）的表格首行：这一节写进笔记的真实时刻。
# 它只在小节首次落盘时盖章，之后重写、补题、重建索引都原样保留；讲解区的
# `复习历史` 链接文案与锚点 id 都从这个值取时间，不再拿日期区块标题当时间来源。
GENERATED_AT_FIELD = "生成时间"
GENERATED_AT_ROW_RE = re.compile(
    r"<tr><td>\s*生成时间\s*</td><td>(?P<value>[^<]*)</td></tr>"
)
GENERATED_AT_STAMP_RE = re.compile(rf"^{STAMP_PATTERN}$")
# 文件级「基础信息」折叠块：整份笔记唯一一份，只随第一个区块一起写入
BASIC_HEAD_RE = re.compile(
    rf"^## (?:{LEAD_EMOJI_CLASS}\s*)?基础信息\s*\n.*?(?=^# )", re.S | re.M
)
# 只认标题本身：创建笔记时「有没有 `## 📋 基础信息`」不能靠上面的整块正则
BASIC_HEADING_RE = re.compile(rf"^## (?:{LEAD_EMOJI_CLASS}\s*)?基础信息\s*$", re.M)
# 讲解是一个知识点唯一的一份说明，写成文件级小节，不参与轮次编号
EXPLAIN_SECTION = "讲解"
QUIZ_SECTION = "本轮习题"
EXPLAIN_HEAD_RE = re.compile(rf"^## (?:{LEAD_EMOJI_CLASS}\s*)?讲解\s*$", re.M)


CONTRACT_FILE_NAME = "contract.json"


def find_repo_root(start: Path | str = Path(__file__), fallback_parents: int = 3) -> Path:
    """仓库根：先认 ``LEARN_ENGLISH_REPO_ROOT``，再向上找 ``contract.json`` 哨兵。

    技能目录住在 ``skills/`` 下，深度不再写死；找不到哨兵时（例如被安装到家目录 skill 根）
    退回仓库内布局的深度，安装位仍需显式设置 ``LEARN_ENGLISH_REPO_ROOT``。
    """
    override = os.environ.get("LEARN_ENGLISH_REPO_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    resolved = Path(start).resolve()
    for parent in resolved.parents:
        if (parent / CONTRACT_FILE_NAME).is_file():
            return parent
    return resolved.parents[fallback_parents]


def filename_category(name: str) -> str | None:
    """文件名前缀，也就是它该待的分类目录名：`errors-out-west.md` → `errors`。

    没有连字符（如 `headquarters.md`）或前缀含数字说明缺分类前缀，返回 None。
    """
    stem = name[:-3] if name.endswith(".md") else name
    separator = stem.find("-")
    if separator <= 0:
        return None
    prefix = stem[:separator]
    return prefix if prefix.isalpha() else None


def _split_head(text: str) -> tuple[str, str]:
    """把 基础信息 折叠块与轮次区块拆开：head 只在首次写入时落地。"""
    normalized = _normalize_text(text).strip("\n")
    match = BASIC_HEAD_RE.match(normalized)
    if not match:
        return "", normalized
    return match.group(0).rstrip("\n"), normalized[match.end() :].lstrip("\n")


def _normalize_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _normalize_block(text: str) -> str:
    """Return the block as a heading first, trailing-newline terminated chunk.

    标题图标在这里就补齐，后面的重号判断、返回的 `heading` 与实际落盘内容于是都带着
    同一个图标，不会出现「文件里有 🗓、返回值里没有」这种前后不一致。
    """
    block = apply_heading_icons(_normalize_text(text).strip("\n"))
    lines = block.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines:
        raise NoteError("note block is empty")
    if not HEADING_RE.match(lines[0].strip()):
        raise NoteError(
            "note block must start with '# <YYYY-MM-DD> <HH:MM> · <复习|练习|套题>'"
        )
    for line in lines[1:]:
        if line.startswith("# "):
            raise NoteError(
                "one append must contain exactly one round block; "
                "a second level-1 heading was found"
            )
    return "\n".join(lines).rstrip("\n") + "\n"


def _block_heading(block: str) -> str:
    return block.split("\n", 1)[0].strip()


def _count_blocks(text: str) -> int:
    return sum(1 for line in _normalize_text(text).split("\n") if line.startswith("# "))


INDEX_START = "<!-- practice-index -->"
INDEX_END = "<!-- /practice-index -->"
ROUND_INDEX_START = "<!-- round-index -->"
ROUND_INDEX_END = "<!-- /round-index -->"
# 索引块的小标题：写在讲解内容之后、索引链接之前，与讲解栏目标签同为「图标 **文字**：」样式
INDEX_TITLE = "📜 **复习历史**："
# 旧版纯文本标题：重建索引时一并吞掉，避免旧笔记残留一行老标题
LEGACY_INDEX_TITLE = "复习历史："
INLINE_ANCHOR_RE = re.compile(
    r'\s*<a id="(?P<id>'
    r"practice-\d{4}-\d{2}-\d{2}-\d{4}-[0-9a-f]{8}(?:-\d{2})?"
    r"|round-\d{4}-\d{2}-\d{2}-\d{4}"
    r')"></a>$'
)
INDEX_LINE_RE = re.compile(r"^- \[[^\]]+\]\(#(?:practice|round)-[\w-]+\)$")


def _split_inline_anchor(title: str) -> tuple[str, str]:
    """标题行右侧的隐藏锚点：`## 小节 <a id="practice-…"></a>` → (`## 小节`, id)。"""
    match = INLINE_ANCHOR_RE.search(title.rstrip())
    if not match:
        return title.rstrip(), ""
    return title[: match.start()].rstrip(), match.group("id")


def _strip_practice_index(text: str) -> str:
    """去掉派生内容（标题行内的锚点与两类索引块），只留调用方真正提交的正文。

    索引块连同它插入时带的空行一起吞掉，重试同一轮才不会被派生内容算成新内容。
    """
    lines: list[str] = []
    inside = False
    for raw in _normalize_text(text).split("\n"):
        stripped = _split_inline_anchor(raw.rstrip())[0]
        marker = stripped.strip()
        if marker in (INDEX_TITLE, LEGACY_INDEX_TITLE):
            while lines and not lines[-1].strip():
                lines.pop()
            continue
        if marker in (INDEX_START, ROUND_INDEX_START):
            while lines and not lines[-1].strip():
                lines.pop()
            inside = True
            continue
        if inside:
            if marker in (INDEX_END, ROUND_INDEX_END):
                inside = False
            continue
        lines.append(stripped)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def _without_generated_at(text: str) -> str:
    """去掉 `生成时间` 行，用于判重：写入时盖章，重试的同一份内容不会因此被判成新的。"""
    return GENERATED_AT_ROW_RE.sub("", _normalize_text(text))


def _comparable(text: str) -> str:
    """Normalize a block so trivial whitespace, separators and section numbering do not register.

    ``_split_blocks`` keeps the ``---`` separator that follows a block, so a
    retried append inside a multi-round file must ignore it; otherwise the
    same round looks new and gets appended a second time under a bumped minute.
    The day's `` - 01`` / `` - 02`` suffixes and the inline anchors are derived
    too: stripping them keeps a retried round identical to the stored one.
    """
    lines = [
        _section_base(line.rstrip())[0] if line.lstrip().startswith("## ") else line.rstrip()
        for line in _strip_practice_index(text).strip("\n").split("\n")
    ]
    while lines and (not lines[-1] or lines[-1] == "---"):
        lines.pop()
    return "\n".join(lines)


def _split_blocks(text: str) -> list[tuple[str, str]]:
    """Return ``(heading, block text)`` for each level-1 block in a note."""
    lines = _normalize_text(text).split("\n")
    starts = [index for index, line in enumerate(lines) if line.startswith("# ")]
    blocks: list[tuple[str, str]] = []
    for position, start in enumerate(starts):
        end = starts[position + 1] if position + 1 < len(starts) else len(lines)
        body = "\n".join(lines[start:end])
        blocks.append((lines[start].strip(), body))
    return blocks


def _sections(text: str) -> list[tuple[str, str]]:
    """Split a round block into its ``## section`` chunks, heading included."""
    lines = _normalize_text(text).split("\n")
    starts = [index for index, line in enumerate(lines) if line.startswith("## ")]
    chunks: list[tuple[str, str]] = []
    for position, start in enumerate(starts):
        end = starts[position + 1] if position + 1 < len(starts) else len(lines)
        body = "\n".join(lines[start:end]).rstrip("\n")
        chunks.append((_section_text(lines[start]), body))
    return chunks


def _split_block_sections(
    block_lines: list[str],
) -> tuple[list[str], list[str] | None, list[list[str]]]:
    """把一个日期区块拆成 ``(前言行, 本轮习题小节块, 菜单项小节块列表)``。

    前言是区块标题（及遗留表格）到第一个 ``## `` 标题之间的行；``## 本轮习题``
    若存在必须留在区块最前，其余菜单项小节由调用方按落盘时间倒序排列（新的在前）。
    """
    starts = [index for index, line in enumerate(block_lines) if line.startswith("## ")]
    if not starts:
        return list(block_lines), None, []
    preamble = list(block_lines[: starts[0]])
    chunks: list[list[str]] = []
    for position, start in enumerate(starts):
        end = starts[position + 1] if position + 1 < len(starts) else len(block_lines)
        chunks.append(list(block_lines[start:end]))
    quiz_index = next(
        (
            index
            for index, chunk in enumerate(chunks)
            if _heading_key(chunk[0].strip()) == f"## {QUIZ_SECTION}"
        ),
        None,
    )
    quiz_chunk = chunks[quiz_index] if quiz_index is not None else None
    menu_chunks = [chunk for index, chunk in enumerate(chunks) if index != quiz_index]
    return preamble, quiz_chunk, menu_chunks


def _join_block_lines(
    preamble: list[str], quiz_chunk: list[str] | None, chunks: list[list[str]]
) -> list[str]:
    """按前言 → 本轮习题小节 → 菜单项小节的顺序拼回区块行，小节之间空一行。"""
    rebuilt: list[str] = []
    preamble = [line for line in preamble]
    while preamble and not preamble[-1].strip():
        preamble.pop()
    if preamble:
        rebuilt.extend(preamble)
    ordered = ([quiz_chunk] if quiz_chunk is not None else []) + chunks
    for chunk in ordered:
        body = [line for line in chunk]
        while body and not body[-1].strip():
            body.pop()
        if rebuilt:
            rebuilt.append("")
        rebuilt.extend(body)
    return rebuilt


SECTION_SEQ_RE = re.compile(r"^(?P<base>## .+?) - (?P<seq>\d{2})$")


def _section_text(line: str) -> str:
    """行尾隐藏锚点剥掉后的标题文本，用于按标题查找小节。"""
    return _split_inline_anchor(line.rstrip())[0].strip()


# 标题行首的装饰性 emoji（`## 🎭 场景对话`、`# 🗓 …`）：比对与去重时剥掉，
# 落盘时由 `_write` 经 `note_icons` 统一补齐，调用方写不写都不影响最终文件。
LEAD_EMOJI_RE = re.compile(LEAD_EMOJI_CLASS)


def _strip_leading_emoji(text: str) -> str:
    """剥掉行首装饰性 emoji 与其后的空格，`## 🎭 场景对话` → `## 场景对话`。"""
    prefix = ""
    body = text
    for mark in ("## ", "# "):
        if body.startswith(mark):
            prefix, body = mark, body[len(mark) :]
            break
    body = body.lstrip()
    while True:
        match = LEAD_EMOJI_RE.match(body)
        if not match:
            break
        body = body[match.end() :].lstrip()
    return prefix + body


def _heading_key(title: str) -> str:
    """标题的结构比对键：去掉行尾锚点与行首 emoji，保留 `## ` 前缀与 ` - NN` 后缀。"""
    return _strip_leading_emoji(_split_inline_anchor(title.strip())[0].strip())


def _section_base(title: str) -> tuple[str, int | None]:
    """拆分小节标题的序号后缀：`## 练习… - 02` → (`## 练习…`, 2)。"""
    text = _split_inline_anchor(title.strip())[0]
    match = SECTION_SEQ_RE.match(text)
    if not match:
        return text, None
    return match.group("base").strip(), int(match.group("seq"))


def _day_menu_sections(lines: list[str], date: str) -> dict[str, list[tuple[int, int | None, str]]]:
    """同一天所有区块里的菜单项小节：归一化标题 → [(行号, 序号, 该节自己的标题)]。

    同日多次练同一个菜单时，标题靠 ` - 01`、` - 02` 区分；单份不带后缀。
    键剥掉行首装饰 emoji，值里保留各节原样标题：补号改写旧标题时沿用旧标题自己的写法。
    """
    result: dict[str, list[tuple[int, int | None, str]]] = {}
    current: str | None = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("# "):
            match = HEADING_RE.match(stripped)
            current = match.group("date") if match else None
            continue
        if current != date or not stripped.startswith("## "):
            continue
        base, seq = _section_base(stripped)
        result.setdefault(_heading_key(base), []).append((index, seq, base))
    return result


def _number_day_sections(
    block_lines: list[str], day_lines: list[str], date: str
) -> tuple[list[str], list[str], list[dict[str, str]]]:
    """同一天同一菜单项的第二份起统一编号，并给已有那份补 ` - 01`。

    返回新的区块行、改写后的既有文件行，以及每一处标题变更的记录。
    """
    day = _day_menu_sections(day_lines, date)
    renamed: list[dict[str, str]] = []
    new_block = list(block_lines)
    for index, line in enumerate(block_lines):
        stripped = line.strip()
        if not stripped.startswith("## "):
            continue
        base, seq = _section_base(stripped)
        if _heading_key(base) == f"## {QUIZ_SECTION}" or seq is not None:
            continue
        key = _heading_key(base)
        taken = day.get(key, [])
        if not taken:
            day[key] = [(index, None, base)]
            continue
        if len(taken) == 1 and taken[0][1] is None:
            position, _seq, existing_base = taken[0]
            day_lines[position] = f"{existing_base} - 01"
            renamed.append(
                {"from": existing_base, "to": f"{existing_base} - 01", "line": str(position + 1)}
            )
            taken = [(position, 1, existing_base)]
        number = max(item[1] or 1 for item in taken) + 1
        title = f"{base} - {number:02d}"
        new_block[index] = title
        renamed.append({"from": base, "to": title, "line": f"block:{index + 1}"})
        day[key] = taken + [(index, number, base)]
    return new_block, day_lines, renamed


def practice_anchor_id(date: str, time: str, base: str, seq: int | None = None) -> str:
    """每一份习题小节的稳定锚点：日期 + 时间 + 菜单项标题的短哈希。

    不展示在正文里，只给文件级小节的索引条目做跳转目标；时间落在 id 里。同一区块内
    重复练同一菜单项时两份小节的日期与时间完全相同，再拼上标题序号（` - 01`、` - 02`）
    才能各自唯一。
    """
    digest = hashlib.sha1(base.encode("utf-8")).hexdigest()[:8]
    anchor = f"practice-{date}-{time.replace(':', '')}-{digest}"
    return f"{anchor}-{seq:02d}" if seq is not None else anchor


def section_index_labels(items: list[tuple[str, str]]) -> list[str]:
    """按给定顺序给同名小节生成索引展示文本：`<date> <HH:MM> · <kind>`。

    同一天同一菜单项有多份（不同区块，或同一区块里重复练）时按顺序补 ` - 01`、` - 02`，
    一天只有一份时不带后缀。`items` 是按时间升序排好的 `(stamp, kind)`。
    """
    totals: dict[str, int] = {}
    for stamp, _kind in items:
        totals[stamp[:10]] = totals.get(stamp[:10], 0) + 1
    counters: dict[str, int] = {}
    labels: list[str] = []
    for stamp, kind in items:
        date = stamp[:10]
        counters[date] = counters.get(date, 0) + 1
        label = f"{date} {stamp[11:]} · {kind}"
        labels.append(f"{label} - {counters[date]:02d}" if totals[date] > 1 else label)
    return labels


def generated_at(text: str) -> str | None:
    """读一节表格里的 `生成时间`（`YYYY-MM-DD HH:MM`）；没有或格式不对时返回 None。"""
    match = GENERATED_AT_ROW_RE.search(_normalize_text(text))
    if not match:
        return None
    stamp = match.group("value").strip()
    return stamp if GENERATED_AT_STAMP_RE.match(stamp) else None


def _stamp_one_table(text: str, stamp: str) -> str:
    """给一节里的第一张表盖上 `生成时间`。

    落到哪一份时间由调用方决定：首次落盘传落盘时刻，重写既有小节传
    原有首次落盘时间（`overrides`）。表内已有这一行时，值一律以传入的
    `stamp` 为准，不保留调用方手写或替换正文里带来的旧值。
    """
    start = text.find("<table")
    if start == -1:
        return text
    close = "</table>"
    end = text.find(close, start)
    if end == -1:
        return text
    table = text[start : end + len(close)]
    row = f"<tr><td>{GENERATED_AT_FIELD}</td><td>{stamp}</td></tr>"
    if GENERATED_AT_ROW_RE.search(table):
        table = GENERATED_AT_ROW_RE.sub(row, table, count=1)
        return text[:start] + table + text[end + len(close) :]
    colgroup = table.find("</colgroup>")
    insert_at = table.find("\n", colgroup) + 1 if colgroup != -1 else table.find("\n") + 1
    if insert_at == 0:
        insert_at = 0
    row = f"<tr><td>{GENERATED_AT_FIELD}</td><td>{stamp}</td></tr>\n"
    table = table[:insert_at] + row + table[insert_at:]
    return text[:start] + table + text[end + len(close) :]


def fill_generated_at(
    text: str, stamp: str, overrides: dict[str, str] | None = None
) -> str:
    """给每个 `## ` 小节的第一张表盖上 `生成时间`。

    `overrides`（小节标题 → 时间）用来在重写时保留原有值：`生成时间` 只在小节首次
    落盘时盖章，之后的补题、重写、索引重建都不改它。
    """
    overrides = overrides or {}
    parts = re.split(r"(?m)^(?=## )", _normalize_text(text))
    filled: list[str] = []
    for part in parts:
        heading = part.split("\n", 1)[0].strip() if part.startswith("## ") else ""
        filled.append(_stamp_one_table(part, overrides.get(_heading_key(heading), stamp)))
    return "".join(filled)


def _now_stamp(when: datetime | None = None) -> str:
    """写入时刻的 `生成时间` 文本：小节首次落盘时盖一次，之后不再变动。"""
    return (when or datetime.now()).strftime("%Y-%m-%d %H:%M")


def generated_at_by_line(lines: list[str]) -> dict[int, str]:
    """`## 小节` 标题所在行号 → 该节的 `生成时间`；缺这一行时回落到区块标题时间。"""
    stamps: dict[int, str] = {}
    date: str | None = None
    time: str | None = None
    section_line: int | None = None
    for index, line in enumerate(lines):
        heading = HEADING_RE.match(line.strip())
        if heading:
            if section_line is not None and date and time:
                stamps.setdefault(section_line, f"{date} {time}")
            date, time = heading.group("date"), heading.group("time")
            section_line = None
            continue
        if line.startswith("## "):
            if section_line is not None and date and time:
                stamps.setdefault(section_line, f"{date} {time}")
            section_line = index
            continue
        if section_line is not None:
            match = GENERATED_AT_ROW_RE.search(line)
            if match:
                value = match.group("value").strip()
                if GENERATED_AT_STAMP_RE.match(value):
                    stamps[section_line] = value
                else:
                    stamps.setdefault(section_line, "?")
    if section_line is not None and date and time:
        stamps.setdefault(section_line, f"{date} {time}")
    return {line: value for line, value in stamps.items() if value != "?"}


def round_anchor_id(date: str, time: str) -> str:
    """日期区块里 `## 本轮习题` 的锚点；一个区块固定一份，用日期 + 时间即可唯一。"""
    return f"round-{date}-{time.replace(':', '')}"


def practice_entries(lines: list[str]) -> dict[str, list[tuple[str, str]]]:
    """菜单项 → [(索引展示文本, 锚点 id)]，按时间倒序排列（新的在前）。

    时间取该小节表格里的 `生成时间`（这一节真正写进笔记的时刻），不取日期区块标题；
    同一天同一菜单项有多份时按时间先后补 ` - 01`、` - 02`，同一分钟落到两份时再按
    标题序号区分，锚点 id 与展示文本用的是同一个时间。
    """
    stamps = generated_at_by_line(lines)
    occurrences: dict[str, list[tuple[str, str, int | None]]] = {}
    date = time = kind = None
    for index, line in enumerate(lines):
        stripped = _split_inline_anchor(line.strip())[0]
        heading = HEADING_RE.match(stripped)
        if heading:
            date, time, kind = heading.group("date"), heading.group("time"), heading.group("kind")
            continue
        if date is None or not stripped.startswith("## "):
            continue
        base, seq = _section_base(stripped)
        key = _heading_key(base)
        if key in (f"## {QUIZ_SECTION}", f"## {EXPLAIN_SECTION}", "## 基础信息"):
            continue
        stamp = stamps.get(index) or f"{date} {time}"
        occurrences.setdefault(key, []).append((stamp, kind, seq))
    grouped: dict[str, list[tuple[str, str]]] = {}
    for key, items in occurrences.items():
        ordered = sorted(items, key=lambda item: (item[0], item[2] or 0))
        labels = section_index_labels([(stamp, kind) for stamp, kind, _seq in ordered])
        entries = [
            (labels[position], practice_anchor_id(item[0][:10], item[0][11:], key, item[2]))
            for position, item in enumerate(ordered)
        ]
        entries.reverse()
        grouped[key] = entries
    return grouped


def day_labels(stamps: list[tuple[str, str]]) -> dict[str, str]:
    """索引条目的展示文本，与日期区块标题一致：`<date> <HH:MM> · <kind>`。

    `stamps` 是 ``[(<date> <HH:MM>, <kind>)]``。同一天有多条时按时间先后补 ` - 01`、` - 02`，
    否则两条同日区块在目录里分不清先后。
    """
    by_date: dict[str, list[tuple[str, str]]] = {}
    for stamp, kind in stamps:
        by_date.setdefault(stamp[:10], []).append((stamp, kind))
    labels: dict[str, str] = {}
    for date, day_stamps in by_date.items():
        ordered = sorted(day_stamps)
        for position, (stamp, kind) in enumerate(ordered, 1):
            label = f"{date} {stamp[11:]} · {kind}"
            labels[stamp] = f"{label} - {position:02d}" if len(ordered) > 1 else label
    return labels


def _round_entries(lines: list[str]) -> list[tuple[str, str]]:
    """每个日期区块的 `## 本轮习题` → [(展示文本, 锚点 id)]，按时间倒序（新的在前）。"""
    entries: dict[str, str] = {}
    date = time = kind = None
    for line in lines:
        stripped = _split_inline_anchor(line.strip())[0]
        heading = HEADING_RE.match(stripped)
        if heading:
            date, time, kind = heading.group("date"), heading.group("time"), heading.group("kind")
            continue
        if date is None or not stripped.startswith("## "):
            continue
        base, _seq = _section_base(stripped)
        if _heading_key(base) != f"## {QUIZ_SECTION}":
            continue
        entries[f"{date} {time}"] = kind
    labels = day_labels(sorted(entries.items()))
    return [
        (labels[stamp], round_anchor_id(stamp[:10], stamp[11:]))
        for stamp in sorted(entries, reverse=True)
    ]


def apply_practice_index(text: str) -> str:
    """重建隐藏锚点与两份索引块（幂等）。

    - 每个日期区块里的菜单项小节、以及 `## 本轮习题`，都在标题行右侧挂一行
      `<a id="practice-…"></a>` / `<a id="round-…"></a>`：标题本身不显示它，跳转直接落在标题上。
    - 文件级同名小节的**讲解内容之后**写 `📜 **复习历史**：` + `<!-- practice-index -->` …
      `<!-- /practice-index -->`，按时间倒序列出该菜单项的全部习题小节（新的在前）。
    - `## 讲解` 的讲解内容之后写 `📜 **复习历史**：` + `<!-- round-index -->` …
      `<!-- /round-index -->`，列出整份笔记每个日期区块的 `## 本轮习题`（新的在前）。
    """
    lines = _normalize_text(text).split("\n")
    entries = practice_entries(lines)
    stamps = generated_at_by_line(lines)
    rounds = _round_entries(lines)
    out: list[str] = []
    index = 0
    in_block = False
    pending: list[str] | None = None

    def flush_index() -> None:
        """把当前文件级小节待写的索引块落到小节末尾（讲解内容之后）。"""
        nonlocal pending
        if pending is None:
            return
        while out and not out[-1].strip():
            out.pop()
        out.extend(["", INDEX_TITLE, *pending, ""])
        pending = None

    while index < len(lines):
        line = lines[index]
        title, old_anchor = _split_inline_anchor(line)
        stripped = title.strip()
        if old_anchor and not stripped:
            # 旧版把锚点单独占一行，统一改成挂在标题右侧
            index += 1
            continue
        if stripped.startswith("# "):
            flush_index()
            in_block = True
            out.append(title)
            index += 1
            continue
        if stripped.startswith("## "):
            flush_index()
            base, seq = _section_base(stripped)
            if in_block:
                date = time = None
                for back in range(len(out) - 1, -1, -1):
                    heading = HEADING_RE.match(out[back].strip())
                    if heading:
                        date, time = heading.group("date"), heading.group("time")
                        break
                out.append(title)
                stamp = stamps.get(index)
                # `## 本轮习题` 的锚点标的是这一轮开始的时间（与区块标题一致）；
                # 只有带菜单项标题的习题小节才用表格里的 `生成时间`。
                if stamp and _heading_key(base) != f"## {QUIZ_SECTION}":
                    date, time = stamp[:10], stamp[11:]
                index += 1
                if date and time:
                    anchor = (
                        round_anchor_id(date, time)
                        if _heading_key(base) == f"## {QUIZ_SECTION}"
                        else practice_anchor_id(date, time, _heading_key(base), seq)
                    )
                    out[-1] = f'{title} <a id="{anchor}"></a>'
                continue
            out.append(title)
            index += 1
            if _heading_key(base) == f"## {EXPLAIN_SECTION}" and rounds:
                pending = [
                    ROUND_INDEX_START,
                    *[f"- [{label}](#{anchor})" for label, anchor in rounds],
                    ROUND_INDEX_END,
                ]
            elif _heading_key(base) not in (f"## {EXPLAIN_SECTION}", "## 基础信息") and _heading_key(base) in entries:
                pending = [
                    INDEX_START,
                    *[f"- [{label}](#{anchor})" for label, anchor in entries[_heading_key(base)]],
                    INDEX_END,
                ]
            continue
        marker = stripped
        if marker in (INDEX_TITLE, LEGACY_INDEX_TITLE, INDEX_START, ROUND_INDEX_START):
            # 旧索引块（标题行紧跟索引的旧位置、或已在末尾）整体吞掉，稍后按新位置重建
            while out and not out[-1].strip():
                out.pop()
            while index < len(lines) and (
                lines[index].strip()
                in (INDEX_TITLE, LEGACY_INDEX_TITLE, INDEX_START, INDEX_END, ROUND_INDEX_START, ROUND_INDEX_END)
                or INDEX_LINE_RE.match(lines[index].strip())
                or not lines[index].strip()
            ):
                index += 1
            out.append("")
            continue
        out.append(line)
        index += 1
    flush_index()
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out) + "\n"


def _split_head_and_rounds(text: str) -> tuple[str, str]:
    """Split a note into its file-level head and the region holding date blocks.

    The head is everything above the first level-1 heading (``## 基础信息`` and
    ``## 讲解``). The rounds region keeps every date block in file order, so a
    caller can insert or reorder blocks without touching the head.
    """
    lines = _normalize_text(text).split("\n")
    for index, line in enumerate(lines):
        if line.startswith("# "):
            head = "\n".join(lines[:index]).rstrip("\n")
            rounds = "\n".join(lines[index:]).rstrip("\n")
            return head, rounds
    return "\n".join(lines).rstrip("\n"), ""


def _strip_trailing_dividers(rounds: str) -> str:
    """Drop separators left at the very end of the rounds region."""
    lines = rounds.rstrip("\n").split("\n")
    while lines and (not lines[-1].strip() or lines[-1].strip() == DIVIDER):
        lines.pop()
    return "\n".join(lines).rstrip("\n")


DETAIL_BASES = ("场景对话原文", "故事原文")
# 纯展示小节标题关键词：这两类小节不写讲解要点，标题之下直接放原文折叠块。
DETAIL_SECTION_KEYWORDS = ("场景对话", "小故事")
DETAIL_SUMMARY_RE = re.compile(r"<summary>\s*([^<]+?)\s*</summary>")
# 原文折叠块的 summary 写法：`<base>`、`<base> 2`、`<base> · 标题`、`<base> 2 · 标题`。
# 标题是这一段原文自己的名字（如「五点十五分的卷帘门」），编号只在该节有多段原文时出现。
DETAIL_SUMMARY_PARTS_RE = re.compile(
    r"^(?P<base>场景对话原文|故事原文)"
    r"(?:\s+(?P<number>\d+))?"
    r"(?:\s*·\s*(?P<title>.*?))?"
    r"\s*$"
)
DETAIL_TITLE_MIN = 4
DETAIL_TITLE_MAX = 16
DETAIL_TITLE_RE = re.compile(r"^[\u4e00-\u9fff]{4,16}$")


def detail_summary_parts(summary: str) -> tuple[str, int | None, str] | None:
    """拆开原文折叠块的 summary，返回 ``(base, 编号或 None, 标题)``。

    不是原文折叠块（既不是场景对话原文也不是故事原文）时返回 ``None``；
    编号缺省时返回 ``None``，标题缺省时返回空字符串。
    """
    match = DETAIL_SUMMARY_PARTS_RE.match(summary.strip())
    if not match:
        return None
    number = match.group("number")
    return (
        match.group("base"),
        int(number) if number else None,
        (match.group("title") or "").strip(),
    )


def detail_title_issue(title: str) -> str | None:
    """Return the first violated scene-title rule, if any."""
    if len(title) > DETAIL_TITLE_MAX:
        return f"标题太长，最多 {DETAIL_TITLE_MAX} 个中文字符"
    if len(title) < DETAIL_TITLE_MIN:
        return f"标题太短，至少 {DETAIL_TITLE_MIN} 个中文字符"
    if not DETAIL_TITLE_RE.fullmatch(title):
        return "标题必须只含中文字符，不能带标点"
    if title.startswith(("场景对话", "小故事")):
        return "标题不能使用「场景对话」或「小故事」这类泛称前缀"
    return None

ROUND_BLOCK_EXPLAINED = (
    "日期区块只放习题：`{title}` 写的是讲解内容（讲解要点 / 场景对话原文 / 故事原文），"
    "必须放在文件级讲解区（`## 讲解` 之后、所有日期区块之前）；日期区块里的同名小节只写 "
    "`### <n>. <题型>` 习题，不重复讲解"
)
ROUND_BLOCK_EMPTY = (
    "日期区块里的菜单项小节只放习题：`{title}` 里没有 `### <n>. <题型>` 题目，"
    "等于这一节没有交付内容；讲解要点写进文件级讲解区，习题写进本轮区块"
)


def _check_round_sections(block: str) -> None:
    """Refuse explanation content inside a round block.

    The split between the file-level explanation area and the dated round
    blocks was a rule that only the docs enforced once, so menu follow-ups kept
    landing in ``# <date> · 复习`` blocks; validating it at the write path (and
    in ``check_note.py``) is the only guard that actually holds.
    """
    for title, body in _sections(block):
        if _heading_key(title) == f"## {QUIZ_SECTION}":
            continue
        if "**讲解要点**" in body or any(
            f"<summary>{base}" in body for base in DETAIL_BASES
        ):
            raise NoteError(ROUND_BLOCK_EXPLAINED.format(title=title))
        if not re.search(r"^### \d+\.", body, re.M):
            raise NoteError(ROUND_BLOCK_EMPTY.format(title=title))


def detail_summary_text(base: str, number: int | None, title: str) -> str:
    """按 ``<base> [n] [· 标题]`` 拼回 summary 正文（不含标签）。"""
    head = f"{base} {number}" if number else base
    return f"{head} · {title}" if title else head


def _require_detail_titles(text: str) -> None:
    """每段原文折叠块都必须带标题：`<base> [n] · <标题>`。

    聊天里这一段的标题与折叠块 summary 用的是同一个标题，漏写标题会让笔记里多段原文
    只剩编号、彼此无法区分，所以写入路径直接拒绝。
    """
    for match in DETAIL_SUMMARY_RE.finditer(text):
        parts = detail_summary_parts(match.group(1))
        if parts is None:
            continue
        base, number, title = parts
        summary = match.group(1).strip()
        if not title:
            raise NoteError(
                f"原文折叠块的 summary 必须带上标题：第 {base} 段应写 "
                f"`<summary>{detail_summary_text(base, number, '<标题>')}</summary>`，"
                f"当前是 `<summary>{summary}</summary>`"
            )
        if (issue := detail_title_issue(title)):
            raise NoteError(
                f"原文折叠块的标题不合规：{issue}；当前是 `{summary}`"
            )


def _reject_points_in_detail_section(heading: str, body: str) -> None:
    """场景对话 / 小故事小节不写讲解要点：新写入直接拒绝，存量旧笔记兼容放行。"""
    if any(keyword in heading for keyword in DETAIL_SECTION_KEYWORDS):
        if "**讲解要点**" in body:
            raise NoteError(
                "场景对话 / 小故事小节不写 `**讲解要点**：`：知识点规则已在顶部 `## 讲解` "
                "讲过，标题之下直接放原文折叠块；补充点上提到顶部讲解栏目"
            )


def _normalize_detail_summaries(text: str) -> str:
    """同一小节里只剩一段原文时不编号，出现第二段起按 1、2、3… 编号。

    旧的单段原文写的是 ``<summary>故事原文 · 标题</summary>``，追加第二段时它要变成
    ``故事原文 1 · 标题``，否则校验器会把两段都判成编号错位；标题原样保留。
    """
    for base in DETAIL_BASES:
        while True:
            current = [
                match
                for match in DETAIL_SUMMARY_RE.finditer(text)
                if (parts := detail_summary_parts(match.group(1)))
                and parts[0] == base
            ]
            if len(current) < 2:
                break
            wrong = next(
                (
                    (index, match)
                    for index, match in enumerate(current, 1)
                    if detail_summary_parts(match.group(1))[1] != index
                ),
                None,
            )
            if wrong is None:
                break
            index, match = wrong
            _base, _number, title = detail_summary_parts(match.group(1))
            replacement = (
                f"<summary>{detail_summary_text(base, index, title)}</summary>"
            )
            text = text[: match.start()] + replacement + text[match.end() :]
    return text


def _link_markup(identifier: str, label: str, *, in_table: bool) -> str:
    r"""双链的写法：`[[<id>|<原文>]]`——`|` 后面是读者看到的原话，不是记录 ID。

    表格单元格里分隔符写成 `\|`，否则竖线会把单元格截成两格。
    """
    separator = r"\|" if in_table else "|"
    return f"[[{identifier}{separator}{label}]]"


def _sits_in_table(body: str, index: int) -> bool:
    """`index` 落在表格行里：从这一行开头到该位置，去掉缩进后以 `|` 起头。"""
    line_start = body.rfind("\n", 0, index) + 1
    return body[line_start:index].lstrip().startswith("|")


def _insert_link(body: str, text: str, identifier: str) -> tuple[str, int, bool]:
    r"""把一处提法本身换成双链，返回「新正文、替换条数、是否早就链过」。

    被引的那一段文字由双链顶替，而且原话留在 `|` 后面当显示文字：
    `` `go off` `` 换成 ``[[phrases:go-off|go off]]``，读者看到的还是 `go off`，句子其余文字一字不动。
    带反引号的写法连反引号一起替换（显示文字取反引号里的原文），不留下把链接包进代码的 `` `[[…]]` ``；
    加粗的写法把链接写进加粗里（``**go off**`` 换成 ``**[[phrases:go-off|go off]]**``），加粗不丢；
    其余按裸文本定位，两侧不能是 ASCII 字母数字，避免把别的词里的一段当成提法。
    表格单元格里的分隔符写作 `\|`。
    同一处提法只换一次——一个链接能跳过去就够了，换两遍只是噪音。
    """
    if f"[[{identifier}|" in body or f"[[{identifier}\\|" in body:
        return body, 0, True
    wrapped = f"`{text}`"
    if wrapped in body:
        index = body.index(wrapped)
        markup = _link_markup(identifier, text, in_table=_sits_in_table(body, index))
        return body[:index] + markup + body[index + len(wrapped):], 1, False
    pattern = re.compile(rf"(?<![0-9A-Za-z]){re.escape(text)}(?![0-9A-Za-z])")
    match = pattern.search(body)
    if match is None:
        return body, 0, False
    markup = _link_markup(identifier, text, in_table=_sits_in_table(body, match.start()))
    return body[:match.start()] + markup + body[match.end():], 1, False


EXTEND_TAIL_RE = re.compile(r"(\s*/\s*)([^|，。；\n]+)")


def _extend_link_display(body: str, text: str, identifier: str) -> tuple[str, int, str]:
    """把一条已有的双链连同链接外的尾巴并成一条，返回「新正文、替换条数、状态」。

    目标是这条记录自己扩大了讲解范围（`hardly` 扩成 `hardly / scarcely / barely`），
    结果引用处只链了一半、另一半还挂在链接外：`[[id|hardly / scarcely ... when]] / barely ... when ...`。
    这时 `_insert_link` 按「这一节已经链过该目标」停手，链接外那半截就永远补不进去。
    本函数只认这一种形态：`[[id|…]]` 紧跟 ` / ` 加一段尾巴，且调用方给的原文**包含这段合并里
    出现的每个英文词**（`hardly / scarcely ... when` 与 `barely ... when ...` 合起来是
    hardly、scarcely、when、barely，原文必须一个不少）。并长不是拼字符串——两截共用
    `... when ...` 这个框架，最终显示文字由调用方按原话给出。拼不上时状态是 `shape-mismatch`
    （有链接但不是这个形态，或原文漏了某一截里的词），没有链接时是 `not-found`。
    """
    wanted = _normalize_text(text).strip()
    if not wanted:
        return body, 0, "not-found"
    shown = {word.lower() for word in re.findall(r"[A-Za-z]{2,}", wanted)}
    pattern = re.compile(rf"\[\[{re.escape(identifier)}\\?\|([^\]\n]*)\]\]")
    for match in pattern.finditer(body):
        tail = EXTEND_TAIL_RE.match(body, match.end())
        if tail is None:
            continue
        head = match.group(1).strip()
        raw_extra = tail.group(2)
        extra = raw_extra.strip()
        merged = {word.lower() for word in re.findall(r"[A-Za-z]{2,}", f"{head} {extra}")}
        if not merged or not merged <= shown or len(wanted) <= len(head):
            continue
        markup = _link_markup(identifier, wanted, in_table=_sits_in_table(body, match.start()))
        # 尾巴末尾的空格属于正文排版（表格里是 `... when ... |`），并长时原样留着
        trailing = raw_extra[len(raw_extra.rstrip()):]
        return body[: match.start()] + markup + trailing + body[tail.end():], 1, "extended"
    if f"[[{identifier}|" in body or f"[[{identifier}\\|" in body:
        return body, 0, "shape-mismatch"
    return body, 0, "not-found"


MENTION_TOKEN_RE = re.compile(r"[A-Za-z]{5,}")
MENTION_TITLE_ROW_RE = re.compile(r"<tr><td>目标知识点</td><td>(.*?)</td></tr>", re.S)
MENTION_TITLE_EN_RE = re.compile(r"^[^：:（(\u4e00-\u9fff]*")
MENTION_PHRASE_SPLIT_RE = re.compile(r"\s*(?:/|\+|·|\||,|，|\.\.\.|…)\s*")
MENTION_PHRASE_MAX_WORDS = 5
MENTION_LINES_SHOWN = 20
MENTION_TOKEN_STOP = {
    "about", "after", "before", "because", "clause", "clauses", "complete",
    "could", "every", "first", "immediate", "inversion", "little", "missing",
    "other", "practice", "review", "second", "sequence", "should", "their",
    "there", "these", "third", "those", "which", "where", "while", "would",
}


def _mention_normalize(value: str) -> str:
    """匹配前的归一：大小写、弯撇号、连续空白都压平，`can't` 换个撇号不算另一个表达。"""
    return re.sub(r"\s+", " ", value.replace("’", "'").replace("‘", "'")).strip().lower()


def _mention_phrases(title: str) -> set[str]:
    """标题 `：` 之前的英文表达整段就是提法，不再按字母数设门槛。

    `a dash of`、`a little bit`、`go off` 的核心词都不到 5 个字母，靠单词门槛取词会整批漏掉，
    而且漏了不报错；标题前缀本来就是这个表达的原文，直接整段拿来扫才不会静默失败。
    只要求成得了「短语」：2 个词以上（单个 `up`、`off` 仍交给单词门槛，否则扫到全库），
    最多 5 个词（再长就不是会被别人裸提的表达，而是句子）。`...`、`/`、`+` 处切开，
    所以 `the moment / the instant` 得到两条而不是一条拼起来的怪词。
    """
    prefix = _mention_normalize(MENTION_TITLE_EN_RE.match(title).group(0))
    phrases: set[str] = set()
    for segment in MENTION_PHRASE_SPLIT_RE.split(prefix):
        words = re.findall(r"[a-z][a-z'-]*", segment)
        if 2 <= len(words) <= MENTION_PHRASE_MAX_WORDS:
            phrases.add(" ".join(words))
    return phrases


def _mention_tokens(text: str) -> set[str]:
    """这篇笔记自己的「核心提法」：记录 key 与目标知识点里的英文词，外加标题里的英文短语。

    两档合起来用：单词取 5 个字母以上、去掉 inversion / clause 这类结构性泛词，
    hardly、scarcely、moment、bearer 这类词就在这一档；两词以上的表达走 `_mention_phrases`，
    短词短语（a dash of、go off）不会被字母数门槛吃掉。
    """
    identifier = NoteStore._file_record_id(text) or ""
    key = identifier.split(":", 1)[1] if ":" in identifier else ""
    title_match = MENTION_TITLE_ROW_RE.search(text)
    title = title_match.group(1) if title_match else ""
    raw = _mention_normalize(f"{key.replace('-', ' ')} {title}")
    words = {word for word in MENTION_TOKEN_RE.findall(raw)} - MENTION_TOKEN_STOP
    return words | _mention_phrases(title)


def _mention_strength(token: str) -> str:
    """候选的强度：整条表达出现过是 `phrase`，只命中表达里的一个词是 `word`。

    判据不同：`phrase` 说明这一节真的在讲、在用它，必须看正文再落判；
    `word` 只说明有一个同形词出现，往往是 minutes、touch 这类通用词或另一层含义。
    不分档时两种候选长得一样，读的人凭候选里那一行样例判，真正该链的那一节会被样例里的噪声词带走。
    """
    return "phrase" if " " in token else "word"


def _strongest_mention_token(line: str, tokens) -> str | None:
    """一行同时命中整条表达和它里面的词时，报整条的那个：短的往往是同一处的残片。"""
    lowered = _mention_normalize(line)
    hits = [
        token
        for token in tokens
        if re.search(rf"(?<![0-9a-z]){re.escape(token)}(?![0-9a-z])", lowered)
    ]
    if not hits:
        return None
    return max(hits, key=lambda item: (item.count(" "), len(item)))


def _explain_area_bounds(lines: list[str]) -> tuple[int, int]:
    """Return the file-level explanation region: after ``## 讲解``, before the first date block.

    ``end`` is the index of the first level-1 heading (or ``len(lines)``), which
    is exactly where a new file-level menu section may be inserted.
    """
    first_round = next(
        (index for index, line in enumerate(lines) if line.startswith("# ")), len(lines)
    )
    explain_start = next(
        (index for index, line in enumerate(lines[:first_round]) if EXPLAIN_HEAD_RE.match(line)),
        None,
    )
    if explain_start is None:
        return first_round, first_round
    return explain_start, first_round


def _explain_section_rank(line: str) -> int:
    """一个 `## ` 标题在讲解区固定顺序里的档位（讲解型 0、场景对话 1、小故事 2）。"""
    base, _seq = _section_base(_heading_key(line))
    return section_order_rank(base[3:].strip())


def _explain_insert_index(
    lines: list[str], explain_start: int, area_end: int, rank: int
) -> int:
    """按固定档位算插入位置：同档小节之后、更高档小节之前。

    讲解区的小节顺序不随选择先后漂移——讲解型在最前，场景对话其次，小故事最后；
    同一档内保持首次写入的先后，所以新小节只在「第一个更高档小节」之前落位。
    """
    for index in range(explain_start + 1, area_end):
        if lines[index].startswith("## ") and _explain_section_rank(lines[index]) > rank:
            return index
    return area_end


def _ensure_file_section(lines: list[str], base: str) -> list[str]:
    """补上习题小节对应的文件级标题小节（讲解区骨架）。

    一个带习题的菜单项即使这一轮没有讲解要点，讲解区（``## 讲解`` 之后、日期区块之前）
    也应该有同名 ``## 小节``：小节内没有讲解正文，只由索引重建挂上 ``复习历史`` 索引。
    讲解区里已有同名小节时原样返回；标题比对先剥行首装饰 emoji。
    """
    explain_start, area_end = _explain_area_bounds(lines)
    if explain_start is None or area_end <= explain_start:
        return lines
    key = _heading_key(base)
    for index in range(explain_start + 1, area_end):
        if _heading_key(lines[index]) == key:
            return lines
    insert_at = _explain_insert_index(
        lines, explain_start, area_end, section_order_rank(_heading_key(base)[3:].strip())
    )
    prefix = lines[:insert_at]
    while prefix and not prefix[-1].strip():
        prefix.pop()
    return prefix + ["", base, ""] + lines[insert_at:]


def _next_free_heading(heading: str, existing: list[str]) -> str:
    """Give the incoming block a heading that keeps the file's headings unique.

    Blocks are ordered newest-first, so the incoming round belongs at the top;
    its timestamp must still be newer than every existing round, otherwise the
    newest-first order and the ``笔记更新时间`` stamp would both drift. Two rounds
    can legitimately finish within the same minute (concurrent conversations,
    or a review followed by a practice), so the timestamp is moved to
    ``max(existing)+1min`` until it is both unique and monotonic.
    """
    match = HEADING_RE.match(heading)
    if not match:
        raise NoteError(f"note heading is invalid: {heading}")
    requested = datetime.strptime(
        f"{match.group('date')} {match.group('time')}", "%Y-%m-%d %H:%M"
    )
    latest = requested
    for existing_heading in existing:
        other = HEADING_RE.match(existing_heading.strip())
        if not other:
            continue
        stamp = datetime.strptime(
            f"{other.group('date')} {other.group('time')}", "%Y-%m-%d %H:%M"
        )
        if stamp > latest:
            latest = stamp
    candidate_stamp = max(requested, latest)
    taken = {item.strip() for item in existing}
    # 判重按剥掉图标后的标题比：`# 🗓 …` 与 `# …` 是同一轮，只比字面会让同一分钟落两份；
    # 同一分钟的不同 kind（复习后再练习）仍是两个合法的区块
    taken_keys = {_heading_key(item.strip()) for item in existing}
    # 改时间戳只换时间，调用方写在标题上的装饰图标原样保留（`# 🗓 2026-… · 复习`）
    icon = ""
    if lead := re.match(rf"^# ({LEAD_EMOJI_CLASS})\s*", heading):
        icon = f"{lead.group(1)} "
    while True:
        candidate = (
            f"# {icon}{candidate_stamp.strftime('%Y-%m-%d %H:%M')} · {match.group('kind')}"
        )
        if candidate not in taken and _heading_key(candidate) not in taken_keys:
            return candidate
        candidate_stamp += timedelta(minutes=1)


def _swap_heading(block: str, heading: str) -> str:
    body = block.split("\n", 1)
    return heading if len(body) == 1 else f"{heading}\n{body[1]}"


def _bump_updated_at(text: str, when: datetime) -> str:
    """Rewrite the file-level `笔记更新时间` whenever the note file changes.

    Every append, block replace, or section insert edits the file, so the field
    must show that moment; leaving it at the first write made the stamp look
    like the note never changed. The stamp never goes below the newest round
    heading, which keeps it monotonic even when a block is saved under a
    bumped minute.
    """
    normalized = _normalize_text(text)
    if not UPDATED_ROW_RE.search(normalized):
        return normalized
    latest = when
    for pattern in (GENERATED_ROW_RE, HEADING_RE):
        for line in normalized.split("\n"):
            match = pattern.match(line.strip())
            if not match:
                continue
            stamp_text = (
                f"{match.group('date')} {match.group('time')}"
                if pattern is HEADING_RE
                else match.group(1)
            )
            stamp = datetime.strptime(stamp_text, "%Y-%m-%d %H:%M")
            if stamp > latest:
                latest = stamp
    return UPDATED_ROW_RE.sub(
        f"<tr><td>笔记更新时间</td><td>{latest.strftime('%Y-%m-%d %H:%M')}</td></tr>",
        normalized,
        count=1,
    )


HEADING_KIND_RE = re.compile(
    rf"^# (?:{LEAD_EMOJI_CLASS}\s*)?{STAMP_PATTERN} · (?P<kind>复习|练习|套题)$"
)


def repeated_word_before(before: str, label: str) -> str | None:
    """链接左边紧挨着的词又被显示文字写了一遍时，返回那个词。

    `at [[phrases:at-meals-no-article|at breakfast]]` 渲染出来是「at at breakfast」：
    显示文字应当是句中那一段原文，句子已经写出来的 `at` 不能再包进链接里。
    只看同一行、同一单元格——换行与表格竖线（`|`）都是边界，竖线另一侧的词不算「紧挨着」，
    读者看到的本来就是两段。中文标签、纯标点不参与判断。
    """
    tail = before.rsplit("\n", 1)[-1]
    tail = re.split(r"(?<!\\)\|", tail)[-1]
    left = PRE_LINK_WORD_RE.search(tail)
    head = LINK_HEAD_WORD_RE.match(label)
    if not left or not head:
        return None
    if left.group(1).lower() != head.group(1).lower():
        return None
    return left.group(1)


def _drop_repeated_head(restored_before: str, original: str) -> str:
    """把原话开头的词去掉一个，当它和链接左边紧挨着的词是同一个。

    这种链接本来就写多了一层：`… at [[phrases:at-meals-no-article|at breakfast]]` 渲染出来
    是「at at breakfast」。目标删掉、`|` 后面那句原话放回去时，重复的那个词让给句子自己
    （句子里已经写着），只补它没写过的那半，否则还原出来的句子也带着双词。
    """
    repeated = repeated_word_before(restored_before, original)
    if repeated is None:
        return original
    return original[LINK_HEAD_WORD_RE.match(original).end():].lstrip()


def _degrade_links(text: str, targets: set[str]) -> tuple[str, int]:
    """把指向 ``targets`` 的双链还原成原文，返回新正文与还原处数。

    链接只是一层跳转，句子本来就是按 ``|`` 后面的原话写的：目标没了，把这层去掉，
    意思一点不丢，读者也不会点进一篇不存在的笔记。只写了 ID 的 ``[[id]]`` 本来就不合
    写法，删掉后没有可显示的原话，整段去掉。

    整篇都处理，包括日期区块：那里的链接同样会让校验一直红着，而「保留一个指向已删目标的
    链接」比改一处历史区块更糟。这是历史区块唯一允许被改的情况。
    """
    count = 0
    pieces: list[str] = []
    cursor = 0
    for match in FULL_LINK_RE.finditer(text):
        before = text[cursor:match.start()]
        cursor = match.end()
        if match.group(1) not in targets:
            pieces.append(before + match.group(0))
            continue
        count += 1
        pieces.append(before)
        pieces.append(_drop_repeated_head("".join(pieces[-3:]), match.group(2)))
    pieces.append(text[cursor:])
    text = "".join(pieces)

    def drop(match: re.Match[str]) -> str:
        nonlocal count
        if match.group(1) not in targets:
            return match.group(0)
        count += 1
        return ""

    text = BARE_LINK_RE.sub(drop, text)
    return text, count


def _sync_basic_rows(
    text: str, values: dict[str, str], *, include_identity: bool = False
) -> tuple[str, list[str]]:
    """Rewrite record-level rows of the file-level ``## 基础信息`` table.

    Only the rows the canonical record owns are touched, and only inside the head
    region before the first dated block: the per-round tables look similar and must
    never be rewritten. 累计复习次数 / 下次复习 每次都回填；身份行「目标知识点」只在
    ``include_identity`` 时改，因为顺手写入不能把一篇挂错记录的笔记悄悄改成对得上。
    """
    lines = _normalize_text(text).split("\n")
    first_block = next(
        (index for index, line in enumerate(lines) if line.startswith("# ")), len(lines)
    )
    changed: list[str] = []
    rows = {**SYNCABLE_ROWS, **(IDENTITY_ROWS if include_identity else {})}
    for field, pattern in rows.items():
        wanted = values.get(field)
        if wanted is None:
            continue
        for index in range(first_block):
            if not pattern.search(lines[index]):
                continue
            row = f"<tr><td>{field}</td><td>{wanted}</td></tr>"
            if lines[index].strip() != row:
                lines[index] = row
                changed.append(field)
            break
    return "\n".join(lines), changed


def _status_of(report: dict[str, Any]) -> str:
    """校验报告 → 写入状态三态：通过 / 未通过 / 校验器不可用。"""
    if report.get("ok") is True:
        return "valid"
    return "unverified" if report.get("ok") is None else "invalid"


def _note_index(text: str) -> dict[str, Any]:
    """Index one note without the records snapshot cache: file-level id + blocks' sections."""
    normalized = _normalize_text(text)
    record = RECORD_ID_ROW_RE.search(normalized)
    blocks: list[dict[str, Any]] = []
    explain_sections: list[str] = []
    current: dict[str, Any] | None = None
    chunk: list[str] = []
    for line in normalized.split("\n"):
        if line.startswith("# "):
            if current is not None:
                block_match = RECORD_ID_ROW_RE.search("\n".join(chunk))
                current["record_id"] = (
                    block_match.group(1).strip() if block_match else None
                )
            match = HEADING_KIND_RE.match(line.strip())
            current = {
                "heading": line.strip(),
                "kind": match.group("kind") if match else None,
                "sections": [],
                "record_id": None,
            }
            blocks.append(current)
            chunk = [line]
        elif current is not None:
            chunk.append(line)
            if line.startswith("## "):
                current["sections"].append(_section_text(line))
        elif line.startswith("## ") and _heading_key(line) != "## 基础信息":
            # 文件级讲解区：`## 讲解` 与只讲解、不带习题的菜单小节
            explain_sections.append(_section_text(line))
    if current is not None:
        block_match = RECORD_ID_ROW_RE.search("\n".join(chunk))
        current["record_id"] = block_match.group(1).strip() if block_match else None
    return {
        "record_id": record.group(1).strip() if record else None,
        "blocks": blocks,
        "explain_sections": explain_sections,
    }


class NoteStore:
    """Exclusive, atomic access to the notes directory."""

    def __init__(self, repo_root: Path, checker_path: Path | None = None):
        self.repo_root = Path(repo_root).resolve()
        self.notes_dir = self.repo_root / NOTES_DIR_NAME
        self.lock_path = self.notes_dir / LOCK_FILE_NAME
        if checker_path is not None:
            self.checker_path = Path(checker_path).resolve()
        else:
            self.checker_path = self._default_checker()

    def _default_checker(self) -> Path:
        """Prefer the validator in the repo's own english-notes skill, then the installed one."""
        repo_candidate = self.repo_root / "skills" / "english-notes" / "scripts" / "check_note.py"
        if repo_candidate.is_file():
            return repo_candidate
        installed = Path(__file__).resolve().parent / "check_note.py"
        return installed if installed.is_file() else repo_candidate

    # -- path handling ---------------------------------------------------
    def resolve(self, path: str) -> Path:
        """Resolve a note path to ``<notes>/<category>/<category>-<slug>.md``.

        Accepts the canonical relative form, an absolute path, a bare file
        name, and the pre-directory form ``notes/<name>.md``:
        the category directory is always derived from the file name prefix, so
        an old flat path keeps working and the file is moved into its category
        directory the first time it is touched.
        """
        raw = Path(path).expanduser()
        if raw.is_symlink():
            raise NoteError("refusing to write through a symbolic link")
        notes_dir = self.notes_dir.resolve()
        if raw.parent.name in output.PROCESS_DIRECTORIES:
            supplied = raw if raw.is_absolute() else self.repo_root / raw
            supplied_dir = self.notes_dir / raw.parent.name
            target = self.notes_dir / output.DIRECTORY / supplied.name
            if (supplied.parent != supplied_dir or supplied.parent.is_symlink()
                    or supplied.is_symlink()
                    or target.parent.is_symlink() or target.is_symlink()
                    or not output.valid_name(target.name) or (target.exists() and not target.is_file())):
                raise NoteError("invalid daily output note path")
            return target
        if raw.is_absolute():
            candidate = raw.resolve()
        elif raw.parent == Path("."):
            candidate = self.notes_dir / raw.name
        else:
            candidate = (self.repo_root / raw).resolve()
        if candidate.is_symlink():
            raise NoteError("refusing to write through a symbolic link")
        if not SLUG_FILE_RE.match(candidate.name):
            raise NoteError(
                "note file name must look like <category>-<slug>.md "
                "(lowercase letters, digits, and hyphens only)"
            )
        category = filename_category(candidate.name)
        if category is None:
            raise NoteError(
                "note file name must start with a `<category>-` prefix, "
                "e.g. errors-out-west.md"
            )
        parent = candidate.parent
        if parent.name and parent.parent == notes_dir:
            if parent.name == MASTERED_DIR_NAME:
                # 已归档：就地读写，不再搬回分类目录
                target = candidate
            elif parent.name != category:
                raise NoteError(
                    f"note {candidate.name} belongs in {NOTES_DIR_NAME}/{category}/, "
                    f"not {NOTES_DIR_NAME}/{parent.name}/"
                )
            else:
                target = candidate
        elif parent == notes_dir:
            # 旧版平铺路径：落到分类目录里（若旧文件还在，稍后随写入迁移）
            target = notes_dir / category / candidate.name
        else:
            raise NoteError(
                f"note path must live under {NOTES_DIR_NAME}/<category>/: {path}"
            )
        if target.is_symlink():
            raise NoteError("refusing to write through a symbolic link")
        if target.exists() and not target.is_file():
            raise NoteError(f"note path is not a regular file: {path}")
        archived = notes_dir / MASTERED_DIR_NAME / candidate.name
        legacy = notes_dir / candidate.name
        if target.parent.name != MASTERED_DIR_NAME:
            # 同一篇已归档：只认归档目录那一份，防止写入在分类目录里另起一份副本
            if archived.is_file() and not archived.is_symlink():
                if target.exists():
                    raise NoteError(
                        f"note {candidate.name} exists twice "
                        f"({self.relative(target)} and {self.relative(archived)}); "
                        "remove one of them first"
                    )
                return archived
            if not target.exists() and legacy.is_file() and not legacy.is_symlink():
                # 一次性升级：旧平铺文件在第一次被引用时移进分类目录。
                # 另一个会话可能刚移过，取不到旧文件就当作已迁移。
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.replace(legacy, target)
                except FileNotFoundError:
                    pass
        return target

    def relative(self, target: Path) -> str:
        """Path relative to the note directory, keeping the directory it really lives in."""
        notes_dir = self.notes_dir.resolve()
        parts = [NOTES_DIR_NAME]
        if target.parent.parent == notes_dir:
            parts.append(target.parent.name)
        return "/".join([*parts, target.name])

    # -- locking and atomic publication ---------------------------------
    @contextmanager
    def _exclusive_lock(self):
        """Cross-process exclusive lock, POSIX ``flock`` with a Windows fallback.

        Imported lazily so the rest of the CLI still works where ``fcntl`` is
        missing; without any lock available, refuse to write rather than risk
        silently dropping another session's round.
        """
        self.notes_dir.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+", encoding="utf-8") as handle:
            release = self._lock_handle(handle)
            try:
                yield
            finally:
                release()

    @staticmethod
    def _lock_handle(handle: Any) -> Any:
        # POSIX 分支有并发用例覆盖；Windows 分支只在无 fcntl 的平台走到，
        # 本机（macOS）验不到这条分支，改动时需手工确认。
        try:
            import fcntl
        except ImportError:  # pragma: no cover - Windows only
            try:
                import msvcrt
            except ImportError as exc:
                raise NoteError(
                    "this platform provides no file locking; refusing to write notes"
                ) from exc
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)

            def unlock() -> None:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

            return unlock
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)

        def unlock() -> None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

        return unlock

    @staticmethod
    def _read(path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""
        except OSError as exc:
            raise NoteError(f"cannot read note {path}: {exc}") from exc

    def _write(self, path: Path, text: str) -> None:
        """落盘前补齐标题图标，再重建习题 / 复习索引块，最后原子替换。

        所有写入都经过这里，所以调用方漏写图标也不会留下没图标的标题；
        写入器与校验器共用 `note_icons` 的映射，两边不会挑出不同的图标。
        """
        if path.parent.name == output.DIRECTORY:
            raise NoteError("use output-round or write for daily output notes")
        self._publish(path, apply_practice_index(apply_heading_icons(text)))

    def _publish(self, path: Path, text: str) -> None:
        """原文照写，不动索引块：回滚成写入前的版本时用它。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary_name, mode)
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

    # -- public operations ----------------------------------------------
    def find_note_for_record(self, record_id: str) -> str | None:
        for entry in self.list_notes(record_id):
            if entry["record_id"] == record_id:
                return entry["file"]
        return None

    def append(self, path: str, content: str) -> dict[str, Any]:
        target = self.resolve(path)
        head, raw_block = _split_head(content)
        block = _normalize_block(raw_block)
        _check_round_sections(block)
        block = fill_generated_at(block, _now_stamp())
        declared = RECORD_ID_ROW_RE.search(content)
        if declared and not target.exists():
            tracked = self.find_note_for_record(declared.group(1).strip())
            if tracked and tracked != self.relative(target):
                raise NoteError(
                    f"record {declared.group(1).strip()} already has a note at {tracked}; "
                    f"append to that file instead of creating {self.relative(target)}"
                )
        requested_heading = _block_heading(block)
        with self._exclusive_lock():
            existing = self._read(target)
            if declared and not existing.strip():
                tracked = self.find_note_for_record(declared.group(1).strip())
                if tracked and tracked != self.relative(target):
                    raise NoteError(
                        f"record {declared.group(1).strip()} already has a note at {tracked}; "
                        f"append to that file instead of creating {self.relative(target)}"
                    )
            existing_blocks = _split_blocks(existing)
            headings = [item[0] for item in existing_blocks]
            if requested_heading in headings:
                written = next(
                    item for item in existing_blocks if item[0] == requested_heading
                )
                if _comparable(_without_generated_at(written[1])) == _comparable(
                    _without_generated_at(block)
                ):
                    return {
                        "ok": True,
                        "appended": False,
                        "duplicate": True,
                        "heading_adjusted": False,
                        "requested_heading": requested_heading,
                        "hint": (
                            "this round is already saved with identical content; do not "
                            "append again and do not rewrite it"
                        ),
                        "file": self.relative(target),
                        "heading": requested_heading,
                        "blocks": _count_blocks(existing),
                    }
            heading = _next_free_heading(requested_heading, headings)
            adjusted = heading != requested_heading
            if adjusted:
                block = _swap_heading(block, heading)
            match = HEADING_RE.match(heading)
            heading_stamp = datetime.strptime(
                f"{match.group('date')} {match.group('time')}", "%Y-%m-%d %H:%M"
            )
            block = fill_generated_at(block, _now_stamp(max(datetime.now(), heading_stamp)))
            body = _normalize_text(existing).rstrip("\n")
            block_date = HEADING_RE.match(_block_heading(block)).group("date")
            numbered_block, day_lines, renamed = _number_day_sections(
                block.split("\n"), body.split("\n"), block_date
            )
            block = "\n".join(numbered_block).rstrip("\n") + "\n"
            body = "\n".join(day_lines)
            # 新一轮按时间倒序插在最前：最新一轮紧跟文件级讲解区（`## 讲解` 与只讲解的菜单小节），
            # 旧区块整体原样保留在下方，不重排、不改写别的会话已经写下的内容。
            if not body.strip():
                if not head:
                    raise NoteError(
                        "a new note must start with the file-level `## 基础信息` section "
                        "(记录 ID / 试卷 ID、目标知识点、累计复习次数、下次复习、笔记生成时间、笔记更新时间)"
                    )
                composed = f"{head}\n\n{block}"
            elif not existing_blocks:
                # 只有文件级 `## 基础信息` 与 `## 讲解` 时，本轮区块直接接在讲解之后
                composed = f"{body}\n\n{block}"
            else:
                head_text, rounds_text = _split_head_and_rounds(body)
                rounds_text = _strip_trailing_dividers(rounds_text)
                prefix = f"{head_text}\n\n" if head_text.strip() else ""
                composed = f"{prefix}{block}\n\n{DIVIDER}\n\n{rounds_text}"
            composed = _bump_updated_at(composed, datetime.now())
            self._write(target, composed)
            blocks = _count_blocks(composed)
        return {
            "ok": True,
            "appended": True,
            "duplicate": False,
            "heading_adjusted": adjusted,
            "requested_heading": requested_heading,
            "hint": (
                f"{requested_heading} is already taken or would break the newest-first order; "
                f"this block was saved as {heading} instead, with both rounds kept"
                if adjusted
                else None
            ),
            "file": self.relative(target),
            "heading": heading,
            "blocks": blocks,
            "section_renamed": renamed,
            "bytes": len(composed.encode("utf-8")),
        }

    def write_explanation(
        self, path: str, content: str, *, update: bool = False
    ) -> dict[str, Any]:
        """Create a note whose only content is 基础信息 + 文件级 `## 讲解`.

        A knowledge point has exactly one explanation, so it cannot be appended
        as a dated round: it lives directly under the file header, and every
        later review round is added below it by :meth:`append`.
        """
        target = self.resolve(path)
        normalized = _normalize_text(content).strip("\n")
        if normalized.startswith("# ") or "\n# " in normalized:
            raise NoteError(
                "an explanation note cannot contain a date heading; reviews are "
                "added later as `# <date> <time> · 复习` blocks"
            )
        if not EXPLAIN_HEAD_RE.search(normalized):
            raise NoteError(
                f"an explanation note must contain a file-level `## {EXPLAIN_SECTION}` section"
            )
        if not BASIC_HEADING_RE.search(normalized) and not target.exists():
            raise NoteError(
                "an explanation note must start with the file-level `## 基础信息` section"
            )
        declared = RECORD_ID_ROW_RE.search(content)
        if declared:
            tracked = self.find_note_for_record(declared.group(1).strip())
            if tracked and tracked != self.relative(target):
                raise NoteError(
                    f"record {declared.group(1).strip()} already has a note at {tracked}; "
                    f"write the explanation into that file instead of creating {self.relative(target)}"
                )
        with self._exclusive_lock():
            existing = self._read(target)
            if declared and not existing.strip():
                tracked = self.find_note_for_record(declared.group(1).strip())
                if tracked and tracked != self.relative(target):
                    raise NoteError(
                        f"record {declared.group(1).strip()} already has a note at {tracked}; "
                        f"write the explanation into that file instead of creating {self.relative(target)}"
                    )
            if existing.strip() and update:
                return self._rewrite_explanation(target, normalized)
            if existing.strip():
                if EXPLAIN_HEAD_RE.search(_normalize_text(existing)):
                    return {
                        "ok": True,
                        "appended": False,
                        "duplicate": True,
                        "hint": (
                            "this note already has an `## 讲解` section; a knowledge point "
                            "keeps exactly one explanation, so do not write a second one"
                        ),
                        "file": self.relative(target),
                    }
                raise NoteError(
                    f"note already exists without an `## {EXPLAIN_SECTION}` section: "
                    f"{self.relative(target)}; append a round block instead of overwriting it"
                )
            composed = _bump_updated_at(f"{normalized}\n", datetime.now())
            self._write(target, composed)
        return {
            "ok": True,
            "appended": True,
            "duplicate": False,
            "explanation": True,
            "file": self.relative(target),
            "bytes": len(composed.encode("utf-8")),
        }

    def _rewrite_explanation(self, target: Path, content: str) -> dict[str, Any]:
        """Rewrite the existing `## 讲解` section only, leaving every other line intact."""
        existing = _normalize_text(self._read(target))
        lines = existing.split("\n")
        start = next(
            (index for index, line in enumerate(lines) if EXPLAIN_HEAD_RE.match(line)),
            None,
        )
        if start is None:
            # 旧笔记（尤其历史补建、只追加过复习区块的）可能没有讲解小节：
            # 补一份插在基础信息表之后、所有日期区块之前，不覆盖任何已有内容。
            return self._insert_explanation(target, lines, content)
        end = next(
            (
                index
                for index in range(start + 1, len(lines))
                if lines[index].startswith("# ") or lines[index].startswith("## ")
            ),
            len(lines),
        )
        declared = RECORD_ID_ROW_RE.search(content)
        if declared:
            kept = self._file_record_id(existing)
            if kept and kept != declared.group(1).strip():
                raise NoteError(
                    f"this note tracks {kept}; refusing to overwrite it with {declared.group(1).strip()}"
                )
        new_lines = _normalize_text(content).strip("\n").split("\n")
        head_index = next(
            (index for index, line in enumerate(new_lines) if EXPLAIN_HEAD_RE.match(line)),
            None,
        )
        if head_index is None:
            raise NoteError(f"replacement content must contain `## {EXPLAIN_SECTION}`")
        body = new_lines[head_index:]
        tail = lines[end:]
        while body and not body[-1].strip():
            body.pop()
        while tail and not tail[0].strip():
            tail.pop(0)
        composed = "\n".join(lines[:start] + body + ([""] + tail if tail else []))
        composed = _bump_updated_at(composed.rstrip("\n") + "\n", datetime.now())
        self._write(target, composed)
        return {
            "ok": True,
            "appended": False,
            "updated": True,
            "explanation": True,
            "file": self.relative(target),
            "bytes": len(composed.encode("utf-8")),
        }

    def _insert_explanation(
        self, target: Path, lines: list[str], content: str
    ) -> dict[str, Any]:
        """Insert the missing `## 讲解` section without touching any other line.

        Historical notes were often created by review rounds only, so they carry
        `## 基础信息` plus dated blocks and no explanation. The section belongs
        right after the basic-info table and before every dated block.
        """
        new_lines = _normalize_text(content).strip("\n").split("\n")
        head_index = next(
            (index for index, line in enumerate(new_lines) if EXPLAIN_HEAD_RE.match(line)),
            None,
        )
        if head_index is None:
            raise NoteError(f"replacement content must contain `## {EXPLAIN_SECTION}`")
        body = new_lines[head_index:]
        while body and not body[-1].strip():
            body.pop()
        declared = RECORD_ID_ROW_RE.search(content)
        if declared:
            kept = self._file_record_id("\n".join(lines))
            if kept and kept != declared.group(1).strip():
                raise NoteError(
                    f"this note tracks {kept}; refusing to insert an explanation for "
                    f"{declared.group(1).strip()} into it"
                )
        # 只在第一个日期区块之前找基础信息表的结尾，避免把讲解插进某一轮区块
        block_start = next(
            (index for index, line in enumerate(lines) if line.startswith("# ")),
            len(lines),
        )
        insert_at = next(
            (
                index + 1
                for index, line in enumerate(lines[:block_start])
                if line.strip() == "</table>"
            ),
            None,
        )
        if insert_at is None:
            insert_at = block_start
        prefix = lines[:insert_at]
        suffix = lines[insert_at:]
        while suffix and not suffix[0].strip():
            suffix.pop(0)
        composed = "\n".join(prefix + ["", *body, ""] + suffix)
        composed = _bump_updated_at(composed.rstrip("\n") + "\n", datetime.now())
        self._write(target, composed)
        return {
            "ok": True,
            "appended": False,
            "updated": False,
            "inserted": True,
            "explanation": True,
            "file": self.relative(target),
            "bytes": len(composed.encode("utf-8")),
        }

    def replace_block(
        self,
        path: str,
        heading: str,
        content: str,
        allow_drop: tuple[str, ...] = (),
        allow_sections: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        target = self.resolve(path)
        # 替换只针对轮次区块；模型若顺手带了文件级基础信息头，直接忽略避免重复
        _head, raw_block = _split_head(content)
        block = _normalize_block(raw_block)
        _check_round_sections(block)
        wanted = _normalize_text(heading).strip()
        # 标题上的分区图标是装饰：比对前两边都补齐，调用方写不写图标都能对上新旧区块
        if ensure_heading_icon(_block_heading(block)) != ensure_heading_icon(wanted):
            raise NoteError(
                "replacement block must keep the original heading line unchanged"
            )
        with self._exclusive_lock():
            existing = _normalize_text(self._read(target))
            if not existing:
                raise NoteError(f"note does not exist: {self.relative(target)}")
            lines = existing.split("\n")
            matches = [
                index
                for index, line in enumerate(lines)
                if _heading_key(line) == _heading_key(wanted)
            ]
            if not matches:
                raise NoteError(f"heading not found in note: {wanted}")
            if len(matches) > 1:
                raise NoteError(
                    f"heading appears {len(matches)} times; refusing an ambiguous replace: {wanted}"
                )
            start = matches[0]
            end = next(
                (
                    index
                    for index in range(start + 1, len(lines))
                    if lines[index].startswith("# ")
                ),
                len(lines),
            )
            # 替换是整块覆盖，而同一个区块会被多个会话持续追加小节，
            # 所以锁内把「旧有但新内容没带上」的小节原样保留在替换内容之后，
            # 区块内倒序由校验器 --fix 归一化；只有调用方显式列出的小节才允许真的删掉。
            existing_sections = _sections("\n".join(lines[start:end]))
            keep_stamps = {
                _heading_key(section_heading): stamp
                for section_heading, body in existing_sections
                if (stamp := generated_at(body))
            }
            block = fill_generated_at(block, _now_stamp(), keep_stamps)
            replacement_sections = {_heading_key(heading) for heading, _ in _sections(block)}
            drop_keys = {_heading_key(title) for title in allow_drop}
            preserved = [
                (section_heading, body)
                for section_heading, body in existing_sections
                if _heading_key(section_heading) not in replacement_sections
                and _heading_key(section_heading) not in drop_keys
            ]
            tail = lines[end:]
            before = lines[:start]
            # Keep the divider that separated the replaced block from the next one.
            while tail and not tail[0].strip():
                tail.pop(0)
            replacement = block.split("\n")[:-1]
            for _section_heading, body in preserved:
                replacement = replacement + ["", *body.split("\n")]
            if tail:
                replacement = replacement + ["", DIVIDER, ""] + tail
            # 一次替换只允许改一个小节：改多个小节意味着在别人的小节里动刀，
            # 必须由调用方逐个用 --rewrite-section 声明（批量迁移才这么做），
            # 否则一次范围写宽的替换会静默吃掉整段内容。
            new_sections = {heading_text: body_text for heading_text, body_text in _sections("\n".join(replacement))}
            modified = [
                heading_text
                for heading_text, body_text in existing_sections
                if heading_text in new_sections
                and _comparable(new_sections[heading_text]) != _comparable(body_text)
            ]
            undeclared = [
                heading_text
                for heading_text in modified
                if heading_text not in allow_sections
            ]
            if len(undeclared) > 1:
                raise NoteError(
                    "replacement would rewrite "
                    f"{len(undeclared)} sections at once: "
                    + ", ".join(undeclared)
                    + "; 一次只改一个小节，要批量迁移请对每个小节显式加 --rewrite-section"
                )
            composed = "\n".join(before + replacement).rstrip("\n") + "\n"
            composed = _bump_updated_at(composed, datetime.now())
            self._write(target, composed)
            blocks = _count_blocks(composed)
        return {
            "ok": True,
            "replaced": True,
            "file": self.relative(target),
            "heading": wanted,
            "blocks": blocks,
            "modified_sections": modified,
            "preserved_sections": [section_heading for section_heading, _ in preserved],
            "bytes": len(composed.encode("utf-8")),
        }

    def append_section(
        self, path: str, heading: str, content: str
    ) -> dict[str, Any]:
        """Insert one ``## section`` (a menu follow-up) into an existing round block.

        Menus keep adding sections to the same date block from several
        conversations. Rebuilding the whole block to add one section is what
        used to drop another session's work, so adding a section gets its own
        lock-protected operation: the existing block is read under the lock,
        the new section is appended to it, and nothing else is touched.
        """
        target = self.resolve(path)
        section = _normalize_text(content).strip("\n")
        if not section:
            raise NoteError("note section is empty")
        section = fill_generated_at(section, _now_stamp())
        section = apply_heading_icons(section)
        first = section.split("\n")[0].strip()
        if not first.startswith("## "):
            raise NoteError("a note section must start with a '## ' heading")
        for line in section.split("\n")[1:]:
            if line.startswith("# "):
                raise NoteError(
                    "a note section cannot contain a level-1 heading; "
                    "sections are added inside an existing round block"
                )
        _check_round_sections(section)
        section_heading = first
        incoming_base, incoming_seq = _section_base(section_heading)
        wanted = _normalize_text(heading).strip()
        with self._exclusive_lock():
            existing = _normalize_text(self._read(target))
            if not existing:
                raise NoteError(f"note does not exist: {self.relative(target)}")
            lines = existing.split("\n")
            # 讲解区补一个同名文件级骨架小节：没有讲解要点时小节内只保留复习历史索引。
            lines = _ensure_file_section(lines, incoming_base)
            matches = [
                index
                for index, line in enumerate(lines)
                if _heading_key(line) == _heading_key(wanted)
            ]
            if not matches:
                raise NoteError(f"heading not found in note: {wanted}")
            if len(matches) > 1:
                raise NoteError(
                    f"heading appears {len(matches)} times; refusing an ambiguous append: {wanted}"
                )
            start = matches[0]
            end = next(
                (
                    index
                    for index in range(start + 1, len(lines))
                    if lines[index].startswith("# ")
                ),
                len(lines),
            )
            block_lines = lines[start:end]
            for existing_heading, body in _sections("\n".join(block_lines)):
                if _heading_key(_section_base(existing_heading)[0]) != _heading_key(incoming_base):
                    continue
                if _comparable(_without_generated_at(body)) == _comparable(
                    _without_generated_at(section)
                ):
                    return {
                        "ok": True,
                        "appended_section": False,
                        "duplicate": True,
                        "file": self.relative(target),
                        "heading": wanted,
                        "section": section_heading,
                        "hint": "this section is already in the block; do not append it again",
                    }
                # 同一区块里重复练同一菜单项：交给 _number_day_sections 编号成
                # `## <标题> - 01` / ` - 02`，两轮各自一张得分表，不再并进同一个小节。
                continue
            renamed: list[dict[str, str]] = []
            date_match = HEADING_RE.match(lines[start].strip())
            if date_match and incoming_seq is None:
                numbered_section, lines, renamed = _number_day_sections(
                    section.split("\n"), lines, date_match.group("date")
                )
                section = "\n".join(numbered_section).rstrip("\n") + "\n"
                section_heading = numbered_section[0].strip()
            # 区块内小节按落盘时间倒序：新小节插在 `## 本轮习题`（若有）之后、
            # 既有菜单项小节之前，与文件级小节的「复习历史」索引顺序一致（新的在前）。
            preamble, quiz_chunk, menu_chunks = _split_block_sections(lines[start:end])
            new_chunk = [line.rstrip() for line in section.split("\n")]
            while new_chunk and not new_chunk[0].strip():
                new_chunk.pop(0)
            while new_chunk and not new_chunk[-1].strip():
                new_chunk.pop()
            rebuilt = _join_block_lines(preamble, quiz_chunk, [new_chunk, *menu_chunks])
            block_end = end
            while end > start + 1 and not lines[end - 1].strip():
                end -= 1
            tail = lines[block_end:]
            body = rebuilt
            if tail:
                body = body + ["", DIVIDER, ""] + tail
            composed = "\n".join(lines[:start] + body).rstrip("\n") + "\n"
            composed = _bump_updated_at(composed, datetime.now())
            self._write(target, composed)
            blocks = _count_blocks(composed)
        return {
            "ok": True,
            "appended_section": True,
            "duplicate": False,
            "file": self.relative(target),
            "heading": wanted,
            "section": section_heading,
            "section_renamed": renamed,
            "blocks": blocks,
            "bytes": len(composed.encode("utf-8")),
        }

    def append_part(
        self, path: str, heading: str, section_heading: str, content: str
    ) -> dict[str, Any]:
        """在已有 ``## section`` 的末尾追加一段正文（不新建小节）。

        日期区块里的小节只放习题，所以这里只在某一个小节里补写题目；同一菜单项再选一次
        应当另建带序号的同标题小节（` - 01` / ` - 02`），不并节；
        讲解要点、故事 / 对话原文再选一次时走 ``append_explain_part``，追加到文件级
        讲解区里的同名小节（那里才会把 ``故事原文`` 自动改成 ``故事原文 1`` 再编号）。
        新增小节用 ``append_section``，这里只往既有小节末尾补一段，别的小节一字不动。
        """
        part = _normalize_text(content).strip("\n")
        if not part:
            raise NoteError("note section part is empty")
        for line in part.split("\n"):
            if line.startswith("# "):
                raise NoteError(
                    "a section part cannot contain a level-1 heading; "
                    "new sections go through append-section"
                )
            if line.startswith("## "):
                raise NoteError(
                    "a section part cannot start a new '## section'; "
                    "use append-section for a new section"
                )
        if "**讲解要点**" in part or any(
            f"<summary>{base}" in part for base in DETAIL_BASES
        ):
            raise NoteError(
                ROUND_BLOCK_EXPLAINED.format(title=_normalize_text(section_heading).strip())
            )
        wanted_block = _normalize_text(heading).strip()
        wanted_section = _normalize_text(section_heading).strip()
        if not wanted_section.startswith("## "):
            raise NoteError("section heading must start with '## '")
        target = self.resolve(path)
        with self._exclusive_lock():
            existing = _normalize_text(self._read(target))
            if not existing:
                raise NoteError(f"note does not exist: {self.relative(target)}")
            lines = existing.split("\n")
            matches = [
                index
                for index, line in enumerate(lines)
                if _heading_key(line) == _heading_key(wanted_block)
            ]
            if not matches:
                raise NoteError(f"heading not found in note: {wanted_block}")
            if len(matches) > 1:
                raise NoteError(
                    f"heading appears {len(matches)} times; refusing an ambiguous append: {wanted_block}"
                )
            start = matches[0]
            end = next(
                (
                    index
                    for index in range(start + 1, len(lines))
                    if lines[index].startswith("# ")
                ),
                len(lines),
            )
            section_start = next(
                (
                    index
                    for index in range(start + 1, end)
                    if _heading_key(_section_text(lines[index])) == _heading_key(wanted_section)
                ),
                None,
            )
            if section_start is None:
                raise NoteError(
                    f"section not found in block {wanted_block}: {wanted_section}; "
                    "use append-section to add it first"
                )
            section_end = next(
                (
                    index
                    for index in range(section_start + 1, end)
                    if lines[index].startswith("## ")
                ),
                end,
            )
            while section_end > section_start + 1 and not lines[section_end - 1].strip():
                section_end -= 1
            before = lines[:section_end]
            after = lines[section_end:]
            merged = "\n".join(before[section_start:] + ["", *part.split("\n")])
            merged = _normalize_detail_summaries(merged)
            spacer = [""] if after and after[0].strip() else []
            composed = "\n".join(
                before[:section_start] + merged.split("\n") + spacer + after
            ).rstrip("\n") + "\n"
            composed = _bump_updated_at(composed, datetime.now())
            self._write(target, composed)
            blocks = _count_blocks(composed)
        return {
            "ok": True,
            "appended_part": True,
            "file": self.relative(target),
            "heading": wanted_block,
            "section": wanted_section,
            "blocks": blocks,
            "bytes": len(composed.encode("utf-8")),
        }

    def append_explain_section(
        self, path: str, content: str, *, rewrite: bool = False
    ) -> dict[str, Any]:
        """在文件级讲解区（``## 讲解`` 之后、所有日期区块之前）追加一个 ``## 小节``。

        菜单项的讲解要点只在第一轮写一次，重复选择同一项时不再新建小节；
        已存在同名小节时返回 ``duplicate``，调用方据此停止重复记录。
        ``rewrite=True`` 时改成就地替换这个同名小节（用于修正首轮写错的内容），
        别的小节一字不动。
        """
        target = self.resolve(path)
        section = _normalize_text(content).strip("\n")
        if not section:
            raise NoteError("note section is empty")
        section = apply_heading_icons(section)
        first = section.split("\n")[0].strip()
        if not first.startswith("## "):
            raise NoteError("a note section must start with a '## ' heading")
        for line in section.split("\n")[1:]:
            if line.startswith("# "):
                raise NoteError(
                    "a note section cannot contain a level-1 heading; date blocks own those"
                )
        _require_detail_titles(section)
        _reject_points_in_detail_section(first, section)
        with self._exclusive_lock():
            existing = _normalize_text(self._read(target))
            if not existing:
                raise NoteError(f"note does not exist: {self.relative(target)}")
            lines = existing.split("\n")
            explain_start, area_end = _explain_area_bounds(lines)
            if area_end <= explain_start:
                raise NoteError(
                    f"note has no `## {EXPLAIN_SECTION}` section: write the explanation first, "
                    "then file-level menu sections go after it"
                )
            for index in range(explain_start + 1, area_end):
                if _heading_key(lines[index]) == _heading_key(first):
                    if rewrite:
                        return self._rewrite_explain_section(
                            target, lines, index, area_end, section, first
                        )
                    return {
                        "ok": True,
                        "appended_section": False,
                        "duplicate": True,
                        "exists": True,
                        "file": self.relative(target),
                        "section": first,
                        "hint": (
                            "this menu item is already explained in the file-level area; "
                            "do not record it a second time"
                        ),
                    }
            insert_at = _explain_insert_index(
                lines,
                explain_start,
                area_end,
                section_order_rank(_heading_key(first)[3:].strip()),
            )
            head = lines[:insert_at]
            while head and not head[-1].strip():
                head.pop()
            tail = lines[insert_at:]
            composed = "\n".join(head + ["", *section.split("\n")] + ([""] + tail if tail else []))
            composed = _bump_updated_at(composed.rstrip("\n") + "\n", datetime.now())
            self._write(target, composed)
            blocks = _count_blocks(composed)
        return {
            "ok": True,
            "appended_section": True,
            "duplicate": False,
            "file": self.relative(target),
            "section": first,
            "blocks": blocks,
            "bytes": len(composed.encode("utf-8")),
        }

    def _rewrite_explain_section(
        self,
        target: Path,
        lines: list[str],
        section_start: int,
        area_end: int,
        section: str,
        first: str,
    ) -> dict[str, Any]:
        """就地替换讲解区的一个同名小节，尾部空行与后续小节保持原样。"""
        section_end = next(
            (
                index
                for index in range(section_start + 1, area_end)
                if lines[index].startswith("## ")
            ),
            area_end,
        )
        while section_end > section_start + 1 and not lines[section_end - 1].strip():
            section_end -= 1
        original = "\n".join(lines[section_start:section_end])
        replacement = _normalize_text(section)
        _require_detail_titles(replacement)
        _reject_points_in_detail_section(first, replacement)
        dropped = []
        for base in DETAIL_BASES:
            kept = original.count(f"<summary>{base}")
            now = replacement.count(f"<summary>{base}")
            if now < kept:
                dropped.append(f"{base}（{kept} 段 → {now} 段）")
        if dropped:
            raise NoteError(
                f"重写 `{first}` 会丢掉已有的原文折叠块：{'、'.join(dropped)}。"
                "`--rewrite` 是整节替换，新小节必须把原有原文全部带上；"
                "只想再补一段原文时用 append-explain-part"
            )
        merged = _normalize_detail_summaries(replacement)
        after = lines[section_end:]
        spacer = [""] if after and after[0].strip() else []
        composed = "\n".join(
            lines[:section_start] + merged.split("\n") + spacer + after
        ).rstrip("\n") + "\n"
        composed = _bump_updated_at(composed, datetime.now())
        self._write(target, composed)
        return {
            "ok": True,
            "appended_section": False,
            "rewritten": True,
            "duplicate": False,
            "file": self.relative(target),
            "section": first,
            "blocks": _count_blocks(composed),
            "bytes": len(composed.encode("utf-8")),
        }

    def append_explain_part(
        self, path: str, section_heading: str, content: str
    ) -> dict[str, Any]:
        """往文件级小节末尾追加一段原文（同一菜单项第二次生成的故事 / 对话）。

        小节里出现第二段原文时，第一段的 summary 自动从 ``故事原文`` 改成
        ``故事原文 1``，其余段落按顺序编号。
        """
        part = _normalize_text(content).strip("\n")
        if not part:
            raise NoteError("note section part is empty")
        for line in part.split("\n"):
            if line.startswith("# "):
                raise NoteError(
                    "a section part cannot contain a level-1 heading; "
                    "date blocks go through append"
                )
            if line.startswith("## "):
                raise NoteError(
                    "a section part cannot start a new '## section'; "
                    "use append-explain-section for a new section"
                )
        wanted = _normalize_text(section_heading).strip()
        if not wanted.startswith("## "):
            raise NoteError("section heading must start with '## '")
        _require_detail_titles(part)
        _reject_points_in_detail_section(wanted, part)
        target = self.resolve(path)
        with self._exclusive_lock():
            existing = _normalize_text(self._read(target))
            if not existing:
                raise NoteError(f"note does not exist: {self.relative(target)}")
            lines = existing.split("\n")
            explain_start, area_end = _explain_area_bounds(lines)
            section_start = next(
                (
                    index
                    for index in range(explain_start + 1, area_end)
                    if _heading_key(_section_text(lines[index])) == _heading_key(wanted)
                ),
                None,
            )
            if section_start is None:
                raise NoteError(
                    f"section not found in the file-level explanation area: {wanted}; "
                    "use append-explain-section to add it first"
                )
            section_end = next(
                (
                    index
                    for index in range(section_start + 1, area_end)
                    if lines[index].startswith("## ")
                ),
                area_end,
            )
            while section_end > section_start + 1 and not lines[section_end - 1].strip():
                section_end -= 1
            merged = "\n".join(lines[section_start:section_end] + ["", *part.split("\n")])
            merged = _normalize_detail_summaries(merged)
            after = lines[section_end:]
            spacer = [""] if after and after[0].strip() else []
            composed = "\n".join(
                lines[:section_start] + merged.split("\n") + spacer + after
            ).rstrip("\n") + "\n"
            composed = _bump_updated_at(composed, datetime.now())
            self._write(target, composed)
            blocks = _count_blocks(composed)
        return {
            "ok": True,
            "appended_part": True,
            "file": self.relative(target),
            "section": wanted,
            "blocks": blocks,
            "bytes": len(composed.encode("utf-8")),
        }

    def relink(
        self,
        path: str,
        section_heading: str,
        links: list[tuple[str, str]],
        *,
        extend: bool = False,
    ) -> dict[str, Any]:
        """把讲解区指定小节里的一处提法换成双链 `[[<category>:<key>|<原文>]]`。

        这是补引用，不是重写小节：被引的那一段文字由链接顶替，原话留在 `|` 后面当显示文字，
        前后不加「见」、不加括注；小节里的表格、要点、例句其余文字都不动，所以目标笔记刚建立时
        可以随时补，不必走 `--rewrite` 整节替换。复合提法只传目标覆盖的那一段
        （`the moment / the instant + 从句` 传 `the moment`），其余成员照旧留在正文里。
        四种写法会被拒：目标不是 `<category>:<key>`、目标记录还没有笔记（读者点不过去）、
        链接到自己、小节落在日期区块里（历史留档不再改写）；同一节里已经链过同一个目标时
        按「已有」回报，不重复替换。

        ``extend=True`` 走的是另一件事：目标笔记扩大了讲解范围（`hardly` 扩成
        `hardly / scarcely / barely`）后，引用处的显示文字只覆盖了一半、另一半还挂在链接外
        （`[[id|hardly / scarcely ... when]] / barely ... when ...`）。这时按「已经链过」停手
        就永远补不上，所以 `--extend` 把那条链接连同后面的尾巴并成一条
        （`[[id|hardly / scarcely / barely ... when ...]]`）：整处只留一个链接，显示文字覆盖原话。
        """
        wanted = _normalize_text(section_heading).strip()
        if not wanted.startswith("## "):
            raise NoteError("section heading must start with '## '")
        requests = [(text.strip(), identifier.strip()) for text, identifier in links]
        if not requests:
            raise NoteError('relink needs at least one --link "<原文>=<category:key>"')
        for text, identifier in requests:
            if not text:
                raise NoteError('--link 的原文不能为空，写成 "<原文>=<category:key>"')
            if not LINK_ID_PATTERN.match(identifier):
                raise NoteError(
                    f"--link 的目标要写成 `<category>:<key>`，方括号里原样放记录 ID（当前 {identifier!r}）"
                )
        target = self.resolve(path)
        with self._exclusive_lock():
            existing = _normalize_text(self._read(target))
            if not existing:
                raise NoteError(f"note does not exist: {self.relative(target)}")
            own_id = self._file_record_id(existing)
            for _text, identifier in requests:
                if identifier == own_id:
                    raise NoteError(f"笔记不能链接到自己：{identifier}")
                if self.find_note_for_record(identifier) is None:
                    raise NoteError(
                        f"目标记录还没有笔记文件：{identifier}；"
                        "双链只在对方有笔记、且关系符合判据时才写，先写那篇笔记或用文字说明"
                    )
            lines = existing.split("\n")
            explain_start, area_end = _explain_area_bounds(lines)
            section_start = next(
                (
                    index
                    # `## 讲解` 本身也算落点：跨笔记引用本来就写在讲解的条目里
                    for index in range(explain_start, area_end)
                    if _heading_key(_section_text(lines[index])) == _heading_key(wanted)
                ),
                None,
            )
            if section_start is None:
                raise NoteError(
                    f"`{wanted}` 不在文件级讲解区：双链只写在 `## 讲解` 与它之后、"
                    "第一个日期区块之前的小节里；日期区块是历史留档，不再改写"
                )
            section_end = next(
                (
                    index
                    for index in range(section_start + 1, area_end)
                    if lines[index].startswith("## ")
                ),
                area_end,
            )
            body = "\n".join(lines[section_start:section_end])
            results: list[dict[str, Any]] = []
            for text, identifier in requests:
                if extend:
                    body, count, status = _extend_link_display(body, text, identifier)
                else:
                    body, count, already = _insert_link(body, text, identifier)
                    if count:
                        status = "relinked"
                    elif already:
                        status = "already-linked"
                    else:
                        status = "not-found"
                results.append(
                    {
                        "text": text,
                        "id": identifier,
                        "inserted": count,
                        "status": status,
                    }
                )
            total = sum(item["inserted"] for item in results)
            if not total:
                return {
                    "ok": True,
                    "relinked": 0,
                    "changed": False,
                    "file": self.relative(target),
                    "section": lines[section_start].strip(),
                    "results": results,
                    "hint": (
                        "这一节里没有找到要补链接的原文，或同一个目标已经链过；"
                        "原文要与笔记里写的完全一致（复合提法只传目标覆盖的那一段；带加粗或反引号的写法连标记一起换成链接）。"
                        "如果是目标笔记扩大了范围、链接外还挂着同一提法的另一半，"
                        '改用 `--extend --link "<完整原文>=<id>"` 把那条链接并长'
                    ),
                }
            composed = "\n".join(lines[:section_start] + body.split("\n") + lines[section_end:])
            composed = _bump_updated_at(composed.rstrip("\n") + "\n", datetime.now())
            self._write(target, composed)
            blocks = _count_blocks(composed)
        return {
            "ok": True,
            "relinked": total,
            "changed": True,
            "file": self.relative(target),
            "section": lines[section_start].strip(),
            "results": results,
            "blocks": blocks,
            "bytes": len(composed.encode("utf-8")),
        }

    def unlink_targets(self, record_ids: list[str]) -> dict[str, Any]:
        """把指向这些记录的双链还原成原文：删除知识点之后的收尾步骤。

        删除一边（笔记 md 或记录）之后，别处仍指着它的 `[[<category>:<key>|<原文>]]`
        就成了一条点不过去的链接：读者跳进空处，校验器也一直报「指向的记录还没有笔记文件」
        或「指向不存在的记录」。所以删除的调用方在自己那边删完之后调这一步，把整篇范围内的
        这类链接换回它显示的那句原话（口径见 `_degrade_links`）。

        不变的是别处笔记的正文结构与结论：只动链接这一层括号，句子、例句、表格都原样留着，
        所以这一步可以在删除后重复跑——已经还原过的地方找不到链接，返回 `changed: false`。
        """
        wanted: list[str] = []
        for identifier in record_ids:
            identifier = identifier.strip()
            if not identifier:
                continue
            if not LINK_ID_PATTERN.match(identifier):
                raise NoteError(
                    "unlink 的目标要写成 `<category>:<key>`，方括号里放的就是记录 ID"
                    f"（当前 {identifier!r}）"
                )
            if identifier not in wanted:
                wanted.append(identifier)
        if not wanted:
            raise NoteError("unlink needs at least one --record <category:key>")
        targets = set(wanted)
        changed: list[dict[str, Any]] = []
        removed = 0
        with self._exclusive_lock():
            for path in self._note_paths():
                text = self._read(path)
                if not text:
                    continue
                restored, count = _degrade_links(text, targets)
                if not count:
                    continue
                if path.parent.name == output.DIRECTORY:
                    self._publish(path, restored)
                else:
                    self._write(path, _bump_updated_at(restored, datetime.now()))
                changed.append({"file": self.relative(path), "links_removed": count})
                removed += count
        return {
            "ok": True,
            "record_ids": wanted,
            "removed": removed,
            "files": changed,
            "changed": bool(changed),
        }

    def mention_audit(self, path: str) -> dict[str, Any]:
        """列出别的笔记讲解区里还没加双链的同族提法（只读，不改任何文件）。

        讲解一落盘（新建或重写），这篇笔记讲的表达就可能还有别处在用纯文本提它：
        同族对照表、易混辨析、举例里的 `scarcely ... when`。人靠记性去跑 grep 早晚会漏，
        所以这一步交给命令：按本记录 key 与标题里的提法扫其它笔记的讲解区，
        跳过已经链过本记录的小节、跳过已经链过本记录的行，把剩下的按**小节**聚合成候选。
        一行里链的是别的记录不算链过本记录——`[[pull-out|pull out]] / pull in` 这种
        对照表写法只有半行带链接，整行跳掉就把后半截提法永久藏了起来。
        聚合就是为了让读的人按「一节判断一次」来落判：一个高频表达在某节命中二十行，
        那是二十处同样的判断，不是二十件事。列出的是候选，不是结论——每条要落判。
        """
        target = self.resolve(path)
        existing = self._read(target)
        if not existing.strip():
            raise NoteError(f"note does not exist: {self.relative(target)}")
        own_id = self._file_record_id(existing) or ""
        tokens = _mention_tokens(existing)
        pending: dict[tuple[str, str], dict[str, Any]] = {}
        if own_id and tokens:
            for other in self._note_paths():
                if other.resolve() == target.resolve():
                    continue
                try:
                    text = other.read_text(encoding="utf-8")
                except OSError:
                    continue
                if not text.strip():
                    continue
                lines = text.split("\n")
                start, end = _explain_area_bounds(lines)
                if start >= end:
                    continue
                section = lines[start].strip()
                linked_sections: set[str] = set()
                scanned: list[tuple[int, str, str, bool]] = []
                in_details = False
                for index in range(start, end):
                    line = lines[index]
                    if line.startswith("## "):
                        section = line.strip()
                    if f"[[{own_id}" in line:
                        linked_sections.add(_heading_key(section))
                    scanned.append((index, section, line, in_details))
                    if "<details" in line:
                        in_details = True
                    if "</details>" in line:
                        in_details = False
                for index, section, line, quoted in scanned:
                    # 跳过的是「已经链过本记录」的行，不是所有带双链的行：一行里链了
                    # `pull out`、又在同一行裸提 `pull in`（对照表里最常见的写法），
                    # 整行跳掉就等于这条提法永远看不见
                    if quoted or _heading_key(section) in linked_sections:
                        continue
                    # 小节标题本身不是提法：`## 扩展「a little bit …」` 里出现表达只是这一节的标签
                    if line.startswith("#"):
                        continue
                    if f"[[{own_id}" in line:
                        continue
                    hit = _strongest_mention_token(line, tokens)
                    if hit is None:
                        continue
                    key = (self.relative(other), section)
                    entry = pending.get(key)
                    if entry is None:
                        pending[key] = {
                            "file": key[0],
                            "section": section,
                            "line": index + 1,
                            "lines": [index + 1],
                            "hits": 1,
                            "token": hit,
                            "strength": _mention_strength(hit),
                            "phrase_hits": 1 if _mention_strength(hit) == "phrase" else 0,
                            "text": line.strip()[:160],
                        }
                        continue
                    entry["hits"] += 1
                    if _mention_strength(hit) == "phrase":
                        entry["phrase_hits"] += 1
                        # 小节里先出现的是只有分钟、touch 这类同形词的行时，token 停在 word 档；
                        # 后面真的写出整条表达要把它顶上来，否则这一节永远看起来像噪声
                        if entry["strength"] == "word":
                            entry["token"] = hit
                            entry["strength"] = "phrase"
                            entry["line"] = index + 1
                            entry["text"] = line.strip()[:160]
                    if len(entry["lines"]) < MENTION_LINES_SHOWN:
                        entry["lines"].append(index + 1)
        candidates = sorted(pending.values(), key=lambda item: (item["file"], item["line"]))
        result: dict[str, Any] = {
            "ok": True,
            "file": self.relative(target),
            "record": own_id,
            "tokens": sorted(tokens),
            "count": len(candidates),
            "hits": sum(item["hits"] for item in candidates),
            "candidates": candidates,
        }
        if pending:
            result["hint"] = (
                "这些是其它笔记讲解区里还没加双链的提法，按小节聚合：`hits` 是该节命中行数，"
                "`lines` 是前几行行号，一节判断一次即可。`strength` 分两档：`phrase` 表示整条表达"
                "在这一节里以纯文本出现过，必须打开该节看正文再落判，不能凭 `text` 那一行样例"
                "（它可能只是同节里另一个词的行）；`word` 表示只命中了表达里的一个词，"
                "才允许按同形词或另一层含义不链。逐条落判，符合判据的用 "
                'note.py relink --section "<小节>" --link "<原文>=<category:key>" 补链，'
                "不符合的在回复里说明不链的理由，不要留着不处理"
            )
        return result

    def outbound_mentions(self, path: str) -> dict[str, Any]:
        """反方向：本篇讲解区里用纯文本提到别的记录、却还没加双链的那些。

        `mention_audit` 只从「别的笔记提到本记录」这一侧扫，所以新写的一篇讲解
        在易混对照里列出 a dash of、a pinch of 时，除非有人记得回头再查一遍，
        没有任何命令会报出来——那一侧就是静默失败。这里把词表倒过来用：拿每个
        已有笔记的核心提法当词表扫本篇讲解区，跳过已经链过该记录的行与小节，
        按「小节 + 目标记录」聚合。列出的是候选，不是结论，每条要落判。
        """
        target = self.resolve(path)
        existing = self._read(target)
        if not existing.strip():
            raise NoteError(f"note does not exist: {self.relative(target)}")
        own_id = self._file_record_id(existing) or ""
        vocabulary: dict[str, str] = {}
        for other in self._note_paths():
            if other.resolve() == target.resolve():
                continue
            try:
                text = other.read_text(encoding="utf-8")
            except OSError:
                continue
            identifier = self._file_record_id(text) or ""
            if not identifier or identifier == own_id:
                continue
            for token in _mention_tokens(text):
                vocabulary.setdefault(token, identifier)
        lines = existing.split("\n")
        start, end = _explain_area_bounds(lines)
        pending: dict[tuple[str, str], dict[str, Any]] = {}
        if vocabulary and start < end:
            # 只跳过「这一节已经链过的那条记录」，不能因为本节有别处的双链就整节不看：
            # 一节里链了 a dash of 之后又裸提 a pinch of，正是最容易漏的情形
            linked: dict[str, set[str]] = {}
            section = lines[start].strip()
            for index in range(start, end):
                line = lines[index]
                if line.startswith("## "):
                    section = line.strip()
                for identifier in LINK_TARGET_RE.findall(line):
                    linked.setdefault(_heading_key(section), set()).add(identifier)
            in_details = False
            for index in range(start, end):
                line = lines[index]
                if line.startswith("## "):
                    section = line.strip()
                quoted = in_details
                if "<details" in line:
                    in_details = True
                if "</details>" in line:
                    in_details = False
                if quoted:
                    # 同样只跳折叠原文块，不跳「这一行已经有双链」：链的是别的记录时，
                    # 同一行里裸提本记录仍在等着落判（是否已链由下面的 linked 判定）
                    continue
                # 小节标题本身不是提法，只是这一节的标签
                if line.startswith("#"):
                    continue
                token = _strongest_mention_token(line, vocabulary)
                if token is None:
                    continue
                identifier = vocabulary[token]
                if identifier in linked.get(_heading_key(section), set()):
                    continue
                entry = pending.get((section, identifier))
                if entry is None:
                    pending[(section, identifier)] = {
                        "section": section,
                        "id": identifier,
                        "token": token,
                        "strength": _mention_strength(token),
                        "phrase_hits": 1 if _mention_strength(token) == "phrase" else 0,
                        "line": index + 1,
                        "lines": [index + 1],
                        "hits": 1,
                        "text": line.strip()[:160],
                    }
                    continue
                entry["hits"] += 1
                if _mention_strength(token) == "phrase":
                    entry["phrase_hits"] += 1
                    if entry["strength"] == "word":
                        entry["token"] = token
                        entry["strength"] = "phrase"
                        entry["line"] = index + 1
                        entry["text"] = line.strip()[:160]
                if len(entry["lines"]) < MENTION_LINES_SHOWN:
                    entry["lines"].append(index + 1)
        candidates = sorted(pending.values(), key=lambda item: item["line"])
        result: dict[str, Any] = {
            "ok": True,
            "file": self.relative(target),
            "record": own_id,
            "direction": "outbound",
            "vocabulary": len(vocabulary),
            "count": len(candidates),
            "hits": sum(item["hits"] for item in candidates),
            "candidates": candidates,
        }
        if candidates:
            result["hint"] = (
                "这是反方向：本篇讲解区里提到的其它记录还没加双链，按「小节 + 目标记录」聚合。"
                "`strength` 为 `phrase` 的表示整条表达在本篇里以纯文本出现过，必须补链或说明为何不链；"
                "`word` 表示只命中表达里的一个词，才允许按同形词不链。"
                '逐条落判，符合判据的用 note.py relink --section "<小节>" --link "<原文>=<id>" 补链；'
                "不符合的（另一层含义、目标还没有笔记、同节已经链过）在回复里说明不链的理由"
            )
        return result

    def sync_basic_info(
        self, path: str, values: dict[str, str], *, include_identity: bool = False
    ) -> dict[str, Any]:
        """Refresh the record-level rows of the file-level ``基础信息`` table.

        ``append``/``replace`` keep only the dated round block, so the head
        table would otherwise stay at the values copied when the note was
        created. The canonical values come from the record store; this method
        is the only supported way to bring them up to date.

        ``include_identity`` 让「目标知识点」行也一起回填，只给显式的 `sync`
        命令用：记录标题扩到同族新成员后，笔记这一行必须跟着改，否则别的笔记
        裸提新成员时扫描词表里没有它。顺手写入（append / replace）保持原样，
        只把不一致报成校验结果。
        """
        target = self.resolve(path)
        with self._exclusive_lock():
            existing = self._read(target)
            if not existing.strip():
                raise NoteError(f"note does not exist: {self.relative(target)}")
            composed, changed = _sync_basic_rows(
                existing, values, include_identity=include_identity
            )
            if changed:
                composed = _bump_updated_at(composed.rstrip("\n") + "\n", datetime.now())
                self._write(target, composed)
        return {
            "ok": True,
            "file": self.relative(target),
            "synced": changed,
            "bytes": len(composed.encode("utf-8")) if changed else None,
        }

    def _note_paths(self) -> list[Path]:
        """Every note file: one level of category directories plus any not-yet-migrated flat file."""
        paths: list[Path] = []
        try:
            directories = [
                entry
                for entry in sorted(self.notes_dir.iterdir())
                if entry.is_dir() and not entry.is_symlink()
            ]
        except OSError:
            directories = []
        for directory in directories:
            paths.extend(
                path
                for path in directory.glob("*.md")
                if path.is_file() and path.name.lower() != "readme.md"
            )
        for path in self.notes_dir.glob("*.md"):
            if path.is_file() and path.name.lower() != "readme.md":
                paths.append(path)
        return sorted(paths)

    def list_notes(self, record_id: str | None = None) -> list[dict[str, Any]]:
        """List note blocks, optionally filtered by the record id they track.

        Cheap path first: a snapshot entry is only trusted while the file's
        ``size``/``mtime`` still match, so a file edited outside this tool
        falls back to a real parse instead of returning a stale heading list.
        """
        if not self.notes_dir.is_dir():
            return []
        entries: list[dict[str, Any]] = []
        for path in self._note_paths():
            relative = self.relative(path)
            text = path.read_text(encoding="utf-8")
            blocks = [
                (
                    heading,
                    (lambda m: m.group(1).strip() if m else None)(
                        RECORD_ID_ROW_RE.search(block)
                    ),
                )
                for heading, block in _split_blocks(text)
            ]
            file_record = self._file_record_id(text)
            if not blocks and file_record is not None:
                # 只有「基础信息 + 讲解」、还没有任何复习轮次的笔记：按文件级记录 ID 计入索引
                if record_id is None or file_record == record_id:
                    entries.append(
                        {"file": relative, "heading": None, "record_id": file_record}
                    )
            for heading, block_record in blocks:
                # 区块内的记录 ID 行优先于文件级，与真实解析同口径
                tracked = block_record if block_record is not None else file_record
                if record_id is not None and tracked != record_id:
                    continue
                entries.append(
                    {"file": relative, "heading": heading, "record_id": tracked}
                )
        return entries

    @staticmethod
    def _file_record_id(text: str) -> str | None:
        # 记录 ID 在文件顶部的「基础信息」里，不在任何轮次区块内
        match = RECORD_ID_ROW_RE.search(text)
        return match.group(1).strip() if match else None

    def sections(self, path: str, *, heading: str | None = None) -> dict[str, Any]:
        """Read-only index of a note's round blocks and their `##` sections.

        Answers "does this section already exist?" from the cached index, so a
        caller never has to compose a full section and discover the conflict
        only when the write is rejected.
        """
        target = self.resolve(path)
        if target.parent.name == output.DIRECTORY:
            raw = target.read_bytes() if target.is_file() else None
            text = raw.decode("utf-8") if raw is not None else ""
            blocks = [
                {"heading": title, "sections": re.findall(r"^### .+$", body, re.M)}
                for title, body in zip(output.ROUND.findall(text), output.split_rounds(text))
                if heading is None or title == heading
            ]
            return {"file": self.relative(target), "record_id": None, "blocks": blocks,
                    "block_count": len(blocks), "explain_sections": [], "exists": raw is not None,
                    "sha256": hashlib.sha256(raw).hexdigest() if raw is not None else None}
        if not target.is_file():
            raise NoteError(f"note does not exist: {self.relative(target)}")
        relative = self.relative(target)
        entry = _note_index(target.read_text(encoding="utf-8"))
        blocks = [
            {
                "heading": block["heading"],
                "sections": list(block["sections"]),
            }
            for block in entry["blocks"]
            if heading is None or block["heading"] == heading
        ]
        return {
            "file": relative,
            "record_id": entry["record_id"],
            "explain_sections": entry["explain_sections"],
            "blocks": blocks,
            "block_count": len(entry["blocks"]),
        }

    def _save_output(self, target: Path, content: str) -> dict[str, Any]:
        # Check in memory against the real target path, before publishing any bytes.
        from check_note import check_process_note

        issues = check_process_note(target, text=content)
        if not issues:
            self._publish(target, content)
        return {"file": self.relative(target), "ok": not issues, "written": not issues,
                "check": {"ok": not issues, "issues": issues},
                "note_status": "invalid" if issues else "valid"}

    def output_round(self, path: str, content: str, *, new: bool = False,
                     scope: str | None = None) -> dict[str, Any]:
        """Atomically create or append exactly one unnumbered output round."""
        if Path(path).parent.name != output.DIRECTORY:
            raise NoteError("output-round requires notes/english-output-practice/")
        target = self.resolve(path)
        if scope is not None and (not scope.strip() or len(scope.splitlines()) != 1):
            raise NoteError("scope must be one nonempty line")
        content = content.strip()
        blocks = output.split_rounds(content)
        if not content.startswith(output.HEADING + "\n") or len(blocks) != 1:
            raise NoteError("supply one round beginning with " + output.HEADING)
        block = blocks[0]
        try:
            info = output.metadata(block)
        except ValueError as exc:
            raise NoteError(str(exc)) from exc
        if not info:
            raise NoteError("output-round requires <!-- output {...} -->")
        with self._exclusive_lock():
            previous = self._read(target)
            existing = output.split_rounds(previous)
            for index, saved in enumerate(existing, 1):
                if saved == block:
                    return {"ok": True, "file": self.relative(target), "duplicate": True,
                            "written": False, "round": index}
            if new:
                if target.exists() or scope is None:
                    raise NoteError("new output note needs --scope and an unused file name")
                previous = "> **练什么**：" + scope.strip()
            elif not existing:
                raise NoteError("output note does not exist or has no rounds")
            elif scope is not None:
                previous = "> **练什么**：" + scope.strip() + "\n" + previous.partition("\n")[2]
            try:
                candidate = {**info, "prompt": output.prompt_of(block)}
                for row in output.history(self.repo_root):
                    reason = output.collision(row, candidate)
                    if reason:
                        raise NoteError(f"{reason}：{row['file']} 第 {row['round']} 轮")
            except ValueError as exc:
                raise NoteError(str(exc)) from exc
            if len(existing) == 1:
                previous = output.ROUND.sub(output.HEADING + "一", previous, count=1)
            number = len(existing) + 1
            title = output.HEADING + (output.cn_numeral(number) if existing else "")
            result = self._save_output(target, previous.rstrip("\n") + "\n\n" + title + "\n\n" + block + "\n")
            if result["written"]:
                result["round"] = number
            return result

    def write_entire(
        self, path: str, content: str, *, expected_sha256: str | None = None
    ) -> dict[str, Any]:
        """用 `content` 整篇替换一篇笔记，校验不过就回滚到写入前的正文。

        给「整篇编辑」的外部调用方用（编辑器里改的是全文，没有块可合并）：
        候选文本先原子写到目标文件上，再让校验器看一遍；`ok` 为 false 时立刻
        回滚成写入前的正文（文件原本不存在就删掉），所以仓库里不会留下被拒的版本。
        校验器不可用（`ok` 为 None）时照写，并把 `note_status` 标成 `unverified`。
        """
        target = self.resolve(path)
        with self._exclusive_lock():
            existed = target.exists()
            if expected_sha256 is not None:
                current = hashlib.sha256(target.read_bytes()).hexdigest() if existed else None
                if current != expected_sha256:
                    return {"ok": False, "written": False, "code": "ECONFLICT",
                            "error": "笔记已修改或删除，请先复制草稿，再退出编辑并刷新。"}
            if target.parent.name == output.DIRECTORY:
                return self._save_output(target, content)
            previous = self._read(target)
            candidate = _normalize_text(content)
            if candidate != previous:
                candidate = _bump_updated_at(candidate.rstrip("\n") + "\n", datetime.now())
            self._write(target, candidate)
            try:
                report = self._validator_report(target)
            except (NoteError, OSError):
                if existed:
                    self._publish(target, previous)
                else:
                    target.unlink(missing_ok=True)
                raise
            if report.get("ok") is False:
                if existed:
                    self._publish(target, previous)
                else:
                    target.unlink(missing_ok=True)
                return {
                    "ok": False,
                    "file": self.relative(target),
                    "written": False,
                    "check": report,
                    "note_status": "invalid",
                    "hint": "校验未通过，正文已回滚到保存前的版本",
                }
        return {
            "ok": True,
            "file": self.relative(target),
            "written": True,
            "check": report,
            "note_status": _status_of(report),
        }

    def _validator_report(self, target: Path, *, fix: bool = False) -> dict[str, Any]:
        checker = self.checker_path
        if not checker.is_file():
            return {"ok": None, "skipped": "validator script not found", "issues": []}
        try:
            completed = subprocess.run(
                [sys.executable, str(checker), str(target), *(["--fix"] if fix else [])],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            raise NoteError(f"cannot run note validator: {exc}") from exc
        try:
            return json.loads(completed.stdout or "{}")
        except json.JSONDecodeError:
            raise NoteError(
                f"note validator returned unreadable output: {completed.stdout.strip()}"
            ) from None

    def check(self, path: str, *, fix: bool = False) -> dict[str, Any]:
        return self._validator_report(self.resolve(path), fix=fix)

    def apply_safe_fixes(self, path: str, fixer) -> list[str]:
        """Apply a checker-provided safe rewrite under the shared note lock."""
        target = self.resolve(path)
        with self._exclusive_lock():
            before = self._read(target)
            after, fixes = fixer(before)
            if fixes:
                self._publish(target, after)
            return fixes

    def set_mastered(self, path: str, mastered: bool = True) -> dict[str, Any]:
        """把一篇笔记挪进 / 挪出归档目录 `notes/archived/`。

        只挪文件、不改正文：文件名保留原分类前缀（`archived/errors-xxx.md`），
        记录 ID、复习索引与按路径引用都不变。目标位置已有同名文件时拒绝，
        不覆盖另一份笔记；已经在目标位置时按「没有移动」返回，重复点也不出错。
        """
        target = self.resolve(path)
        category = filename_category(target.name)
        if category is None:
            raise NoteError(f"note file name has no category prefix: {target.name}")
        wanted_dir = self.notes_dir / (MASTERED_DIR_NAME if mastered else category)
        wanted = wanted_dir / target.name
        with self._exclusive_lock():
            if target.parent == wanted_dir:
                return {
                    "ok": True,
                    "moved": False,
                    "mastered": mastered,
                    "file": self.relative(target),
                }
            if not target.is_file():
                raise NoteError(f"note does not exist: {self.relative(target)}")
            if wanted.exists():
                raise NoteError(
                    f"cannot move {self.relative(target)}: "
                    f"{self.relative(wanted)} already exists"
                )
            wanted_dir.mkdir(parents=True, exist_ok=True)
            os.replace(target, wanted)
            for directory in {target.parent, wanted.parent}:
                descriptor = os.open(directory, os.O_RDONLY)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
        return {
            "ok": True,
            "moved": True,
            "mastered": mastered,
            "from": self.relative(target),
            "file": self.relative(wanted),
        }
