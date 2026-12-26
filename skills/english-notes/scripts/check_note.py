#!/usr/bin/env python3
"""校验 notes 下的复习笔记是否符合固定模板。

用法：
    python3 skills/english-notes/scripts/check_note.py <note.md> [<note.md> ...]
    python3 skills/english-notes/scripts/check_note.py --all
    python3 skills/english-notes/scripts/check_note.py --all --fix

`--all` 校验默认 notes 目录（`$LEARN_ENGLISH_REPO_ROOT/notes`）下的全部笔记，并额外返回
`missing_notes`（还没有笔记文件的记录清单：笔记按需生成，这一项只报告、不算校验错误）与
`note_links`（笔记之间 `[[<category>:<key>|<原文>]]` 双链的现状，同样只报告）；
双链指向没有笔记文件的记录、指向自己、写在日期区块里都是 issue，`--fix` 不碰链接；
`--fix` 只修可以无争议判定的问题（行尾空格、`我的答案` 的题号前缀、区块之间缺失的 `---`、
缺失的 `笔记更新时间` 行按 `笔记生成时间` 补齐、把追踪表移进 `追踪信息` 折叠块、去掉旧版的 `## 基础信息` 标题、
删掉非套题笔记里恒为 `—` 的 `主观题得分` 行、把讲解区小节按固定顺序重排），修完再跑一次校验。成功时输出 {"ok": true, "checked": [...]}；失败时输出逐条 issue 并以退出码 1 结束。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import process_notes as output
from process_notes import cn_numeral
from note_icons import LEAD_EMOJI_CLASS, ensure_heading_icon, section_order_rank  # noqa: E402
from note_store import (  # noqa: E402
    INDEX_TITLE,
    INLINE_ANCHOR_RE,
    ROUND_INDEX_END,
    ROUND_INDEX_START,
    _join_block_lines,
    _mention_tokens,
    _split_block_sections,
    apply_practice_index,
    day_labels,
    detail_summary_parts,
    detail_summary_text,
    find_repo_root,
    generated_at,
    generated_at_by_line,
    repeated_word_before,
    section_index_labels,
    practice_anchor_id,
    round_anchor_id,
    NoteStore,
    detail_title_issue,
)

# 文件顶部「基础信息」：记录级字段，整个文件唯一一份，与单次复习无关
BASIC_ROWS = [
    "记录 ID / 试卷 ID",
    "目标知识点",
    "累计复习次数",
    "下次复习",
    "笔记生成时间",
    "笔记更新时间",
]

# 每个轮次区块「本轮信息」：只记这一轮发生过什么
ROUND_ROWS = [
    "生成时间",
    "分类 · 状态变化",
    "本轮得分",
    "题量与错题数",
]

# 只在本轮真的改了记录状态时才出现的行：旧状态与新状态相同时整行不写
STATUS_ROW = "分类 · 状态变化"

# 带习题的菜单项小节：只记这一节题组的得分与题量，得分不写入规范记录
MENU_ROWS = [
    "生成时间",
    "本轮得分",
    "题量与错题数",
]

# 只有套题笔记才写这一行：普通复习没有主观题，恒为 `—` 反而是噪音
PAPER_ONLY_ROWS = ("主观题得分",)
PAPER_KIND = "套题"
# 讲解是文件级固定小节（一个知识点只有一份），不是轮次区块
DEFAULT_EXPLAIN_SECTION = "讲解"
# 讲解按记录分类聚焦：只要求本分类最核心的那一栏，其余栏目自由取舍
DEFAULT_EXPLAIN_REQUIRED = {
    "vocabulary": "核心含义",
    "phrases": "核心含义",
    "grammar": "语法机制",
    "usage": "语气与语域",
    "errors": "错误机制",
}


def section_table_span(body: list[str], g_start: int, g_end: int) -> tuple[int, int, int] | None:
    """`##` 小节标题下那张无表头信息表的位置：(起, 止, 第一题)。没有表时返回 None。"""
    first_question = next(
        (k for k in range(g_start + 1, g_end) if QUESTION_RE.match(body[k])), g_end
    )
    open_at = next(
        (k for k in range(g_start + 1, g_end) if body[k].strip().startswith("<table")), None
    )
    if open_at is None:
        return None
    close_at = next((k for k in range(open_at + 1, g_end) if body[k].strip() == "</table>"), None)
    if close_at is None:
        return None
    return open_at, close_at, first_question


def validate_section_table(
    add,
    body: list[str],
    start: int,
    g_start: int,
    g_end: int,
    title: str,
    expected_rows: list[str],
    *,
    required: bool,
    optional_rows: tuple[str, ...] = (),
) -> tuple[dict[str, str], dict[str, int]]:
    """校验小节标题下、第一题之前那张表；返回字段 → 值。

    轮次信息表（`## 本轮习题` 之下）必填，带习题的菜单项小节为可选：
    历史小节当时没有计分口径，不强求补，新写入由模板保证带上。
    """
    span = section_table_span(body, g_start, g_end)
    if span is None:
        if required:
            add(
                start + g_start + 1,
                f"`## {title}` 之下缺少无表头信息表：先写 `<table>` … `</table>`，再写第一题",
            )
        return {}, {}
    open_at, close_at, first_question = span
    if open_at > first_question:
        add(
            start + open_at + 1,
            f"信息表必须写在 `## {title}` 之下、第一题之前，不要放到题目后面",
        )
        return {}, {}
    inner = body[open_at + 1 : close_at]
    if any(line.strip() in ("<thead>", "</thead>") or "<th>" in line for line in inner):
        add(
            start + open_at + 1,
            "信息表不允许表头：不要写 `<thead>` / `<th>`，也不要用 `| 字段 | 值 |`",
        )
    if not any(
        "<colgroup>" in line and f'width="{TEMPLATE["col_width"]}"' in line for line in inner
    ):
        add(
            start + open_at + 1,
            f"表格必须固定紧凑列宽：紧跟 `<table …>` 写 `<colgroup><col width=\"{TEMPLATE['col_width']}\"><col></colgroup>",
        )
    if body[open_at].strip() != TEMPLATE["table_tag"]:
        add(
            start + open_at + 1,
            f"表格标签必须与模板一致：`{TEMPLATE['table_tag']}`，避免渲染成整行宽而显得松散",
        )
    row_lines: list[tuple[int, str, str]] = []
    for offset, line in enumerate(inner):
        match = TABLE_ROW_RE.match(line.strip())
        if match:
            row_lines.append(
                (
                    start + open_at + offset + 2,
                    match.group(1).strip(),
                    match.group(2).strip(),
                )
            )
    rows = [row for _, row, _value in row_lines]
    # 可选行可以整行不出现（状态没变化时就不写），出现时位置仍要守在它该在的地方
    required_rows = [row for row in expected_rows if row not in optional_rows]
    if [row for row in rows if row not in optional_rows] != required_rows:
        add(
            start + open_at + 1,
            "信息表行数与顺序必须与模板一致："
            + " / ".join(str(row) for row in expected_rows)
            + "（`分类 · 状态变化` 只在本轮改了记录状态时才写）",
        )
    else:
        for row in optional_rows:
            if row not in rows:
                continue
            position = expected_rows.index(row)
            prefix = [item for item in rows[: rows.index(row)] if item not in optional_rows]
            if prefix != expected_rows[:position]:
                add(
                    start + open_at + 1,
                    f"`{row}` 的位置不对：它应紧跟 `{expected_rows[position - 1]}` 之后",
                )
    for line_no, row, value in row_lines:
        if not value:
            add(line_no, f"信息表 `{row}` 的值不能为空；未知时写 `—`")
    return (
        {row: value for _, row, value in row_lines},
        {row: line_no for line_no, row, _value in row_lines},
    )


def expected_round_rows(kind: str) -> list[str]:
    """套题在「题量与错题数」之后多一行主观题得分，其余 kind 与模板逐行一致。"""
    rows = list(TEMPLATE["round_rows"])
    if kind == PAPER_KIND:
        for row in PAPER_ONLY_ROWS:
            if row not in rows:
                anchor = "题量与错题数" if "题量与错题数" in rows else len(rows)
                rows.insert(rows.index(anchor) + 1 if isinstance(anchor, str) else anchor, row)
    return rows

QUESTION_TYPES = [
    "单项选择",
    "填空",
    "改错",
    "改写",
    "翻译",
    "语境判断",
    "造句",
    "短写作",
    "综合运用",
]

TEMPLATE_PATH = Path(__file__).resolve().parents[1] / "templates" / "review-note.md"
DEFAULT_TABLE_TAG = '<table style="border-collapse:collapse;width:auto">'
DEFAULT_COL_WIDTH = 150
DEFAULT_KINDS = ("复习", "练习", "套题")
DEFAULT_SUMMARY = "知识点讲解"
DEFAULT_ERROR_SUMMARY = "错题讲解"
DEFAULT_DETAIL_LABELS = ("考点", "为什么错", "英语的表达逻辑", "正确表达", "举一反三")
DEFAULT_UNANSWERED_LABELS = ("考点", "为什么答不出", "英语的表达逻辑", "正确表达", "举一反三")
DEFAULT_KNOWLEDGE_LABELS = ("本题知识点", "规则与机制", "英语的表达逻辑", "举一反三")
# 折叠块里承载例句的步骤：多条例句必须逐条写成缩进子项，不允许在标签行内用分隔符串接。
EXAMPLE_STEP_LABELS = ("举一反三", "正确表达")
# 承载规则 / 错因要点的步骤：一行内用分号串起多个独立要点时，必须拆成缩进子项，一条一点。
POINT_STEP_LABELS = ("本题知识点", "规则与机制", "考点", "为什么错", "为什么答不出", "英语的表达逻辑")
# 举一反三步骤至少给出的换场景例句数。
MIN_DEMO_COUNT = 2
CHAINED_EXAMPLE_RE = re.compile(
    r"／| / |；\s*可迁移\s*:?|;\s*可迁移\s*:?|；(?=\s*[A-Za-z])"
)


def parse_meta(text: str) -> dict[str, list[str]]:
    """Read the machine-readable variant block at the top of the template."""
    meta: dict[str, list[str]] = {}
    meta_match = re.search(r"<!--\s*\n?note-template-meta:(.*?)-->", text, re.S)
    if not meta_match:
        return meta
    for line in meta_match.group(1).splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        field, _, value = line.partition(":")
        parts = [part.strip() for part in value.split("|") if part.strip()]
        if parts:
            meta[field.strip()] = parts
    return meta


def load_template(path: Path | None = None) -> dict[str, object]:
    """Read the canonical note template so the validator and the template cannot drift."""
    template_path = path or TEMPLATE_PATH
    try:
        text = template_path.read_text(encoding="utf-8")
    except OSError:
        text = ""
    meta = parse_meta(text)
    tables = re.findall(r"<table.*?</table>", text, re.S)

    def rows_of(block: str) -> list[str]:
        return [
            match.group(1).strip()
            for match in re.finditer(r"<tr><td>(.*?)</td>", block)
            if match.group(1).strip()
        ]

    basic_rows = rows_of(tables[0]) if tables else []
    round_rows = rows_of(tables[1]) if len(tables) > 1 else []
    table_tag_match = re.search(r"<table[^>]*>", text)
    col_width_match = re.search(r'<col width="(\d+)"', text)
    kinds_match = re.search(r"· <([^<>|]+\|[^<>]+)>", text)
    kinds = (
        tuple(meta["kinds"])
        if "kinds" in meta
        else tuple(part.strip() for part in kinds_match.group(1).split("|"))
        if kinds_match
        else DEFAULT_KINDS
    )
    # 折叠块标题与步骤标签一律以 meta 声明为准；meta 缺失时退回常量，不从正文猜
    knowledge_summary = (meta.get("knowledge-summary") or [DEFAULT_SUMMARY])[0]
    error_summary = (meta.get("error-summary") or [DEFAULT_ERROR_SUMMARY])[0]
    summaries = (knowledge_summary, error_summary)
    return {
        "basic_rows": basic_rows or BASIC_ROWS,
        "round_rows": round_rows or ROUND_ROWS,
        "table_tag": table_tag_match.group(0) if table_tag_match else DEFAULT_TABLE_TAG,
        "col_width": int(col_width_match.group(1)) if col_width_match else DEFAULT_COL_WIDTH,
        "kinds": kinds or DEFAULT_KINDS,
        "summaries": summaries,
        "knowledge_summary": knowledge_summary,
        "error_summary": error_summary,
        "knowledge_labels": tuple(meta.get("knowledge-labels", ())) or DEFAULT_KNOWLEDGE_LABELS,
        "error_labels": tuple(meta.get("error-labels", ())) or DEFAULT_DETAIL_LABELS,
        "unanswered_labels": tuple(meta.get("unanswered-labels", ())) or DEFAULT_UNANSWERED_LABELS,
        "explain_section": (meta.get("explain-section") or [DEFAULT_EXPLAIN_SECTION])[0],
        "explain_required": {
            **DEFAULT_EXPLAIN_REQUIRED,
            **{
                key.strip(): value.strip()
                for item in meta.get("explain-required-labels", ())
                if "=" in item
                for key, value in [item.split("=", 1)]
            },
        },
    }


TEMPLATE = load_template()
KIND_PATTERN = "|".join(TEMPLATE["kinds"])
# 装饰性 emoji 的字符类：标题、讲解栏目标签前的图标不参与结构比对。
# 校验前统一剥掉，`## 🎭 场景对话` 与 `## 场景对话` 才算同一个小节，固定标题
# `## 📋 基础信息` / `## 📘 讲解` / `## 🧪 本轮习题` / `# 🗓 …` 也按不带图标解析；
# 正文里的 emoji（判定标记 ✅/⚠️/❌、正误对照）不在行首装饰位，不受影响。
LEAD_EMOJI_RE = re.compile(LEAD_EMOJI_CLASS)
SECTION_RE = re.compile(
    rf"^# (?:{LEAD_EMOJI_RE.pattern}\s*)?"
    rf"(\d{{4}}-\d{{2}}-\d{{2}}) (\d{{2}}:\d{{2}}) · ({KIND_PATTERN})\s*$"
)
QUESTION_RE = re.compile(r"^### (\d+)\. " r"(\S.*?)\s*$")
FIELD_RE = re.compile(r"^\*\*(题目|我的答案|判定)\*\*：")
VERDICT_RE = re.compile(r"^(\*\*判定\*\*：)(✅|⚠️|❌) ?(.*)$")
DETAIL_ITEM_RE = re.compile(
    r"^[-*+]\s+\*\*(本题知识点|规则与机制|考点|为什么错|为什么答不出|英语的表达逻辑|正确表达|举一反三)\*\*：(.*)$"
)
MERGED_CHOICES_RE = re.compile(r"^\s*(?:[-*]\s+)?[A-D]\.\s.*[A-D]\.\s")
MERGED_SUBITEMS_RE = re.compile(r"\(a\)[^\n]*\(b\)")
# 裸选项行：行首 A./B./C./D. 但没有 `- `/`* `/`+ ` 列表标记。相邻裸文本行会被
# Markdown 合并成同一段，渲染时选项堆在一起，必须逐条写成 `- A. …` 列表项。
BARE_CHOICE_RE = re.compile(r"^\s*[A-D]\.\s+\S")
# 带圈序号行：造句等多句答案用 ①②③… 编号；出现在题干区即视为混入的用户答案。
CIRCLED_LINE_RE = re.compile(r"^\s*[①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮]")
# 答案区带序号枚举的条目（① / (1) / 1. / (a) / a. / a)）；多条时必须逐条写成列表项，
# 软换行渲染后会并成一段。大写 A./B./C./D. 是选择题选项答案，保持裸字母，不按多句枚举处理。
ANSWER_ENUM_RE = re.compile(
    r"^\s*(?:"
    r"[①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮]"
    r"|\(\d+\)|\d+[.)、]"
    r"|\(\s*[a-d]\s*\)|[a-d][.)]"
    r")"
)
LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]\s+)")
TABLE_ROW_RE = re.compile(r"<tr>\s*<td>(.*?)</td>\s*<td>(.*?)</td>\s*</tr>")
DATE_SUFFIX_RE = re.compile(r"-\d{4}-\d{2}-\d{2}\.md$")
RECORD_CATEGORIES = ("vocabulary", "phrases", "grammar", "usage", "errors")
# 「读音点不单独成篇」的机械兜底：目标知识点只列斜杠音标、去掉音标后找不到一个英文词，
# 说明这篇讲的是读音规则本身（-ed / -s 读哪一档这类），而读音点要并入承载它的词条，
# 判据在 english-teaching「记录本轮知识点」的「发音与读音不单独立记录」。errors 不查：
# 那里允许只剩一次性证据的读音错误。
IPA_TARGET_RE = re.compile(r"/[^/\s][^/]{0,30}/")
IPA_HOST_CATEGORIES = ("vocabulary", "phrases", "grammar", "usage")
TARGET_WORD_RE = re.compile(r"[A-Za-z]{3,}")
SCORE_RE = re.compile(
    r"^(?:\d+(?:\.\d+)? / 10|\d+(?:\.\d+)? / 710(?:（无听力模拟折算分）)?|—|评分未保存（已放弃）)$"
)
COUNTS_RE = re.compile(
    r"^(?P<total>\d+) 题 / (?P<errors>\d+) 处错误(?:（另有 (?P<unanswered>\d+) 题未作答）)?$"
)
NUMBER_PREFIX_RE = re.compile(r"^\d+[.)、]\s*")
REVIEW_COUNT_RE = re.compile(r"^(\d+|—)$")
STAMP_PATTERN = r"\d{4}-\d{2}-\d{2} ([01]\d|2[0-3]):[0-5]\d"
NEXT_REVIEW_RE = re.compile(rf"^({STAMP_PATTERN}|—)$")
SUBJECTIVE_RE = re.compile(r"^(—|写作 \d+/15 · 翻译 \d+/15)$")
TIMESTAMP_RE = re.compile(rf"^{STAMP_PATTERN}$")
UPDATED_ROW_RE = re.compile(
    rf"(<tr><td>笔记更新时间</td><td>)({STAMP_PATTERN})(</td></tr>)"
)
# 记录 key / slug 只允许小写 ASCII 字母、数字与连字符：中文 key 会落成中文文件名，
# 让笔记、快照索引和看板排序都出现非 ASCII 字符。中文主题一律意译成英文短语。
NOTE_KEY_FRAGMENT = r"[a-z0-9][a-z0-9\-]*"
RECORD_ID_RE = re.compile(
    rf"^(vocabulary|phrases|grammar|usage|errors):({NOTE_KEY_FRAGMENT})$"
)
NOTE_NAME_RE = re.compile(rf"^([a-z]+)-({NOTE_KEY_FRAGMENT})\.md$")
TRANSITION_RE = re.compile(
    r"^(?P<category>vocabulary|phrases|grammar|usage|errors|paper) · "
    r"(?P<from>learning|familiar|mastered) → (?P<to>learning|familiar|mastered)$"
)
UNANSWERED_WORDS = ("未作答", "未完成", "漏答")
KNOWLEDGE_REF_RE = re.compile(r"^\*\*知识点\*\*：同\s*第\s*(\d+)\s*题")
MENU_ITEM_RE = re.compile(r"^### (\S.*?)\s*$")
QUIZ_SECTION = "本轮习题"
BASE_SECTION = "基础信息"  # 旧版追踪信息的二级标题，迁移时删掉
BASIC_SECTION = "基础信息"
ROUND_SECTION = "本轮信息"
# 固定标题的标准图标（`## 📋 基础信息` / `## 📘 讲解` / `## 🧪 本轮习题` / `# 🗓 …`）与
# 菜单项小节的关键词映射都在 `note_icons` 里维护：写入器补图标、校验器判缺失共用同一份。
ICON_FIX_NOTE = "给缺图标的标题补上图标（固定标题与菜单项小节，日期区块补 🗓）"
TRACKING_SUMMARY = "追踪信息"  # 旧版轮次折叠块的 summary，迁移时改成 ROUND_SECTION
SECTION2_RE = re.compile(
    r'^## (?!#|追踪)(\S.*?)(?:\s+<a id="(?:practice|round)-[^"]+"></a>)?\s*$'
)
SECTION_SEQ_RE = re.compile(r"^(?P<base>.+?) - (?P<seq>\d{2})$")


def split_section_seq(title: str) -> tuple[str, int | None]:
    """拆小节标题的序号后缀：同一天同一菜单项的习题从第二份起带 ` - 01`。"""
    match = SECTION_SEQ_RE.match(title.strip())
    if not match:
        return title.strip(), None
    return match.group("base").strip(), int(match.group("seq"))


def heading_without_anchor(line: str) -> str:
    """标题行去掉右侧隐藏锚点后的文本：改序号时不能把锚点当成标题的一部分。"""
    return INLINE_ANCHOR_RE.sub("", line.rstrip()).strip()


def strip_leading_emoji(text: str) -> str:
    """剥掉行首的装饰性 emoji 与其后的空格：`## 🎭 场景对话` → `## 场景对话`。"""
    prefix = ""
    body = text
    if body.startswith("## "):
        prefix, body = "## ", body[3:]
    body = body.lstrip()
    while True:
        match = LEAD_EMOJI_RE.match(body)
        if not match:
            break
        body = body[match.end() :].lstrip()
    return prefix + body


def section_key(title: str) -> str:
    """小节标题的结构比对键：去掉行首装饰性 emoji，保留 `## ` 前缀与 ` - NN` 后缀。"""
    return strip_leading_emoji(title.strip())


def heading_title(line: str) -> str:
    """`## …` 标题的比对名：剥掉行首装饰 emoji 与右侧锚点，`## 🧪 本轮习题` → `本轮习题`。

    固定标题与菜单项标题走同一个比对名，这样 `## 📋 基础信息` 与 `## 基础信息`
    是同一节，`## 🎭 场景对话` 的锚点也不会因为加不加图标而变。
    """
    match = SECTION2_RE.match(line)
    return section_key(match.group(1).strip()) if match else ""


INDEX_START = "<!-- practice-index -->"
INDEX_END = "<!-- /practice-index -->"
INDEX_ITEM_RE = re.compile(r"^- \[(?P<label>[^\]]+)\]\(#(?P<id>[^)]+)\)$")


def practice_entries(lines: list[str]) -> dict[str, list[tuple[str, str, str, str]]]:
    """菜单项 → [(展示文本, 实际锚点, 应有锚点, 行号)]，按时间倒序；行号取小节标题行。

    展示文本的时间取该小节表格里的 `生成时间`（小节真正落盘的时刻），与写入命令一致；
    同一天同一菜单项多份按时间先后补 ` - 01`、` - 02`，同一分钟落到两份时再按标题序号排，
    锚点 id 用同一个时间拼成。
    """
    stamps = generated_at_by_line(lines)
    occurrences: dict[str, list[tuple[str, str, int | None, str, str, str]]] = {}
    date = time = kind = None
    for index, line in enumerate(lines):
        heading = SECTION_RE.match(line)
        if heading:
            date, time, kind = heading.group(1), heading.group(2), heading.group(3)
            continue
        section = SECTION2_RE.match(line)
        if not section or date is None:
            continue
        title = section.group(1).strip()
        if section_key(title) == QUIZ_SECTION:
            continue
        base, seq = split_section_seq(title)
        key = section_key(base)
        # 固定标题（`## 讲解` / `## 基础信息` / `## 本轮习题`）不是菜单项小节：不挂习题锚点
        if key in (QUIZ_SECTION, DEFAULT_EXPLAIN_SECTION, BASIC_SECTION):
            continue
        anchor_match = INLINE_ANCHOR_RE.search(line.rstrip())
        anchor = anchor_match.group("id") if anchor_match else ""
        stamp = stamps.get(index) or f"{date} {time}"
        # 锚点按归一化键算：同一菜单项只在标题 emoji 上有差别时，锚点保持不变
        expected = practice_anchor_id(stamp[:10], stamp[11:], f"## {key}", seq)
        occurrences.setdefault(key, []).append(
            (stamp, kind, seq, anchor, expected, str(index + 1))
        )
    grouped: dict[str, list[tuple[str, str, str, str]]] = {}
    for key, items in occurrences.items():
        ordered = sorted(items, key=lambda item: (item[0], item[2] or 0))
        labels = section_index_labels([(stamp, kind) for stamp, kind, _seq, _a, _e, _l in ordered])
        entries = [
            (labels[position], item[3], item[4], item[5])
            for position, item in enumerate(ordered)
        ]
        entries.reverse()
        grouped[key] = entries
    return grouped


def round_entries(lines: list[str]) -> list[tuple[str, str, str, int]]:
    """每个日期区块的 `## 本轮习题` → [(展示文本, 实际锚点, 应有锚点, 行号)]，按时间倒序。"""
    raw: dict[str, tuple[str, str, str, int]] = {}
    date = time = kind = None
    for index, line in enumerate(lines):
        heading = SECTION_RE.match(line)
        if heading:
            date, time, kind = heading.group(1), heading.group(2), heading.group(3)
            continue
        section = SECTION2_RE.match(line)
        if not section or date is None:
            continue
        if section_key(section.group(1).strip()) != QUIZ_SECTION:
            continue
        anchor_match = INLINE_ANCHOR_RE.search(line.rstrip())
        anchor = anchor_match.group("id") if anchor_match else ""
        raw[f"{date} {time}"] = (
            kind,
            anchor,
            round_anchor_id(date, time),
            index + 1,
        )
    labels = day_labels(sorted((stamp, info[0]) for stamp, info in raw.items()))
    return [
        (labels[stamp], anchor, expected, line_no)
        for stamp, (_kind, anchor, expected, line_no) in sorted(raw.items(), reverse=True)
    ]


def index_block(
    lines: list[str], start: int, start_marker: str = INDEX_START, end_marker: str = INDEX_END
) -> tuple[list[tuple[str, str]], int, int] | None:
    """从 `## 小节` 后读一块索引，返回 (条目, 开始标记行号, 结束标记行号)。"""
    end = next(
        (
            index
            for index in range(start, len(lines))
            if lines[index].startswith("# ") or lines[index].startswith("## ")
        ),
        len(lines),
    )
    for index in range(start, end):
        if lines[index].strip() == start_marker:
            items: list[tuple[str, str]] = []
            cursor = index + 1
            while cursor < len(lines) and lines[cursor].strip() != end_marker:
                match = INDEX_ITEM_RE.match(lines[cursor].strip())
                if match:
                    items.append((match.group("label"), match.group("id")))
                cursor += 1
            return items, index, cursor
    return None


def index_tail_is_clean(lines: list[str], end_line: int) -> bool:
    """索引块之后到该小节结束只允许空行：索引必须落在讲解内容之后。"""
    cursor = end_line + 1
    while cursor < len(lines) and not lines[cursor].strip():
        cursor += 1
    return cursor >= len(lines) or lines[cursor].startswith("# ") or lines[cursor].startswith("## ")


def day_menu_sections(lines: list[str]) -> dict[tuple[str, str], list[tuple[str, int | None, int, str]]]:
    """同一天里每个菜单项小节的 (时间, 序号, 行号, 该节标题)：`(日期, 归一化标题)` → 列表。

    时间取小节表格里的 `生成时间`（与索引口径一致），缺省时回落到区块标题时间。
    """
    stamps = generated_at_by_line(lines)
    result: dict[tuple[str, str], list[tuple[str, int | None, int]]] = {}
    current_date: str | None = None
    current_stamp = ""
    for index, line in enumerate(lines):
        round_match = SECTION_RE.match(line)
        if round_match:
            current_date = round_match.group(1)
            current_stamp = f"{round_match.group(1)} {round_match.group(2)}"
            continue
        section = SECTION2_RE.match(line)
        if not section or current_date is None:
            continue
        title = section.group(1).strip()
        if section_key(title) == QUIZ_SECTION:
            continue
        base, seq = split_section_seq(title)
        stamp = stamps.get(index) or current_stamp
        # 键按「去掉行首 emoji」归一化，值里保留各小节自己的标题文本（`- 01` 补号要用原样标题）
        result.setdefault((current_date, section_key(base)), []).append(
            (stamp, seq, index + 1, base)
        )
    return result


def block_section_order(
    lines: list[str],
) -> list[tuple[int, list[tuple[str, int | None, int, str]]]]:
    """每个日期区块 → 正文顺序的菜单项小节 ``[(生成时间, 序号, 行号, base)]``，跳过本轮习题。

    时间取小节表格里的 `生成时间`（与 `practice_entries` 同口径），缺省时回落到区块标题时间。
    """
    stamps = generated_at_by_line(lines)
    blocks: list[tuple[int, list[tuple[str, int | None, int, str]]]] = []
    current_start: int | None = None
    current_stamp = ""
    current_entries: list[tuple[str, int | None, int, str]] = []

    def flush() -> None:
        if current_start is not None:
            blocks.append((current_start, current_entries))

    for index, line in enumerate(lines):
        round_match = SECTION_RE.match(line)
        if round_match:
            flush()
            current_start = index
            current_stamp = f"{round_match.group(1)} {round_match.group(2)}"
            current_entries = []
            continue
        section = SECTION2_RE.match(line)
        if not section or current_start is None:
            continue
        title = section.group(1).strip()
        if section_key(title) == QUIZ_SECTION:
            continue
        base, seq = split_section_seq(title)
        stamp = stamps.get(index) or current_stamp
        current_entries.append((stamp, seq, index + 1, base))
    flush()
    return blocks

LEGACY_MENU_HEADING_RE = re.compile(r"^### \d+\.\s+菜单：")
LEGACY_MENU_ITEM_RE = re.compile(r"^\d+\.\s|^菜单：")
STORY_SUMMARY = "故事原文"
DIALOGUE_SUMMARY = "场景对话原文"
STORY_SENTENCE_RE = re.compile(r"[A-Za-z][^.!?]*[.!?]")
DETAILS_SUMMARY_RE = re.compile(r"<summary>\s*([^<]+?)\s*</summary>")
STORY_TABLE_CELLS = ("故事里的位置", "当时想表达什么", "为什么不换别的表达")
STORY_TABLE_HEADER = "| " + " | ".join(STORY_TABLE_CELLS) + " |"

# 长度与节奏的参考区间：只写进 `advisories`，不参与 ok 判定。
# 这些数字是「写得够不够」的代理指标，一旦变成门槛就会被凑数：四段写透了的故事要凑到
# 五段只能注水。所以块落到区间外时由作者在回复里说明原因，而不是为了过检拆段、加句。
STORY_PARAGRAPH_RANGE = (5, 6)
STORY_SENTENCE_RANGE = (18, 28)
STORY_WORD_RANGE = (350, 550)
STORY_TABLE_ROW_RANGE = (3, 4)
DIALOGUE_TURN_RANGE = (8, 16)
# 对话首尾场景描述的词数上限：描述只搭框，写长了就变成替台词讲故事的旁白。
DIALOGUE_FRAME_OPEN_MAX_WORDS = 70
DIALOGUE_FRAME_CLOSE_MAX_WORDS = 45

# 译文弱化标记：故事译文段与对话首尾描述译文都用 <p class="noteTranslation">…</p>，
# 对话译文子项用 <span class="noteTranslation">…</span>；视觉样式由看板统一提供，笔记不写行内 style。
TRANSLATION_CLASS = "noteTranslation"
TRANSLATION_P_RE = re.compile(
    rf'^<p class="{TRANSLATION_CLASS}">.*</p>\s*$'
)
DIALOGUE_TRANSLATION_SPAN_RE = re.compile(
    rf'^<span class="{TRANSLATION_CLASS}">.*</span>\s*$'
)
CJK_RE = re.compile(r"[一-鿿]")
LATIN_RE = re.compile(r"[A-Za-z]")
DIALOGUE_SUB_BULLET_RE = re.compile(r"^(\s+)-\s+(.*)$")
DIALOGUE_TURN_RE = re.compile(r"^- \*\*[^*]+\*\*：")
# 对话正文与首尾描述之间的分割线：笔记里写 HTML `<hr>`，不与日期区块之间的 `---` 混用
DIALOGUE_DIVIDER_RE = re.compile(r"^<hr\s*/?>$", re.IGNORECASE)
DETAIL_TITLE_LINE_RE = re.compile(r"^\*\*.+\*\*\s*$")
# 英文台词行里的括号提示：全角括号一律算提示，半角括号只在括号内是中文时才算
DIALOGUE_FULLWIDTH_PAREN_RE = re.compile(r"（[^）]*）")
DIALOGUE_HALFWIDTH_CJK_PAREN_RE = re.compile(r"\([^)]*[一-鿿][^)]*\)")
# 行内代码里的括号属于语言内容本身（`have (got) to`），判台词括号前先剥掉
INLINE_CODE_RE = re.compile(r"`[^`]*`")


def check_story_translation_markup(add, line_no: int, block: dict) -> None:
    """故事块里的裸中文译文段必须独立成段并打 noteTranslation 标记。"""
    for raw in block["body"].split("\n"):
        line = raw.strip()
        if not line or line.startswith("|") or DETAIL_TITLE_LINE_RE.match(line):
            continue
        if not CJK_RE.search(line) or LATIN_RE.search(line):
            continue
        if not TRANSLATION_P_RE.match(line):
            add(
                line_no,
                f"折叠块 `{block['summary']}` 的中文译文必须独立成段并打弱化标记：写成 "
                f"`<p class=\"{TRANSLATION_CLASS}\">…</p>`，与英文段之间空一行；当前裸中文行：`{line}`",
            )


def check_dialogue_translation_markup(add, line_no: int, block: dict) -> None:
    """对话块里的缩进译文子项必须用 noteTranslation span 包裹。"""
    for raw in block["body"].split("\n"):
        match = DIALOGUE_SUB_BULLET_RE.match(raw)
        if not match:
            continue
        content = match.group(2).strip()
        if not CJK_RE.search(content):
            continue
        if not DIALOGUE_TRANSLATION_SPAN_RE.match(content):
            add(
                line_no,
                f"折叠块 `{block['summary']}` 的译文子项必须用 "
                f"`<span class=\"{TRANSLATION_CLASS}\">…</span>` 包裹；当前子项：`{content}`",
            )


def _is_dialogue_list_line(line: str) -> bool:
    return bool(DIALOGUE_TURN_RE.match(line.strip())) or bool(
        DIALOGUE_SUB_BULLET_RE.match(line)
    )


def check_dialogue_turn_without_parens(add, line_no: int, block: dict) -> None:
    """英文台词行不挂括号提示：动作与语气提示只写在下面的中文译文子项里。

    写在英文行里，读者会以为括号内容是台词的一部分。校验只拦「提示形状」的括号：
    全角括号一律算（英文里不用全角），半角括号只在括号内是中文时才算——
    `She left at six (I think).` 这类英文自身的括注属于自然口语，留给人工判断。
    行内代码里的括号属于语言内容本身（`have (got) to`），先剥掉再判，避免误伤。
    """
    for raw in block["body"].split("\n"):
        line = raw.strip()
        if not DIALOGUE_TURN_RE.match(line):
            continue
        plain = INLINE_CODE_RE.sub("", line)
        if not (
            DIALOGUE_FULLWIDTH_PAREN_RE.search(plain)
            or DIALOGUE_HALFWIDTH_CJK_PAREN_RE.search(plain)
        ):
            continue
        add(
            line_no,
            f"折叠块 `{block['summary']}` 的英文台词行不能带括号提示："
            f"动作与语气提示只写进下方中文译文子项；当前台词：`{line[:40]}`",
        )


def check_dialogue_list_tight(add, line_no: int, block: dict) -> None:
    """台词列表必须紧凑：台词与译文子项相邻，中间不留空行。

    列表项之间的空行会把列表变成松散列表（loose list），渲染器把每条台词
    自动包进 `<p>`，与笔记里其他紧凑列表的排版不一致。
    """
    lines = block["body"].split("\n")
    for index, raw in enumerate(lines):
        if raw.strip() != "":
            continue
        previous = next((line for line in reversed(lines[:index]) if line.strip()), "")
        following = next((line for line in lines[index + 1 :] if line.strip()), "")
        if not previous.strip() or not following.strip():
            continue  # 折叠块首 / 块尾的留白，不参与列表紧凑性判定
        if _is_dialogue_list_line(previous) and _is_dialogue_list_line(following):
            add(
                line_no,
                f"折叠块 `{block['summary']}` 的台词列表必须紧凑相邻：台词与译文子项之间"
                "不要留空行（空行会把列表变成松散列表，台词被渲染器自动包进 `<p>`）；"
                f"当前空行位于 `{previous.strip()[:24]}` 与 `{following.strip()[:24]}` 之间",
            )


def body_paragraphs(block_body: str) -> list[str]:
    """按空行把折叠块正文切成段：一段就是一个渲染段落或一组紧凑列表行。

    描述段、台词组、译文段各成一段；台词列表靠紧凑性检查保证一组台词不散开，
    这里只负责把它们认成独立的块，好判断谁在谁前面。
    """
    chunks: list[str] = []
    current: list[str] = []
    for raw in block_body.split("\n"):
        if raw.strip():
            current.append(raw.rstrip())
        elif current:
            chunks.append("\n".join(current))
            current = []
    if current:
        chunks.append("\n".join(current))
    return chunks


def dialogue_frame_paragraphs(block_body: str) -> list[tuple[int, str]]:
    """取回对话块的场景描述段，按出现顺序返回 `(段序号, 段文本)`。

    描述段是纯英文段落；台词组以 `- **<角色>**：` 开头，译文段以 `<p class="noteTranslation">`
    开头，表格、引用与 HTML 片段也都不算描述段。
    """
    frames: list[tuple[int, str]] = []
    for index, chunk in enumerate(body_paragraphs(block_body)):
        first = chunk.split("\n")[0].strip()
        if first.startswith(("-", "<", "|", ">", "#")):
            continue
        if not re.search(r"[A-Za-z]{3,}", chunk):
            continue
        frames.append((index, chunk))
    return frames


def check_dialogue_frame(add, line_no: int, block: dict) -> None:
    """对话块首尾各要一段英文场景描述，并各自紧跟一行中文描述译文。

    描述只搭框：开头交代谁跟谁、在哪、为什么是现在，收尾交代这场冲突留下了什么、下一步往哪走。
    台词仍要能单独读懂——描述替不了台词交代人物关系，所以两头各有词数上限，写长了就成了旁白。
    """
    chunks = body_paragraphs(block["body"])
    summary = block["summary"]
    frames = dialogue_frame_paragraphs(block["body"])
    turns = [
        index
        for index, chunk in enumerate(chunks)
        if DIALOGUE_TURN_RE.match(chunk.split("\n")[0].strip())
    ]
    if len(frames) != 2:
        if len(frames) < 2:
            add(
                line_no,
                f"折叠块 `{summary}` 的场景描述必须首尾各一段英文（当前 {len(frames)} 段）："
                "开头一段交代谁跟谁、在哪、为什么是现在，收尾一段交代这场冲突留下了什么、下一步往哪走",
            )
        else:
            add(
                line_no,
                f"折叠块 `{summary}` 的场景描述只能首尾各一段英文（当前 {len(frames)} 段）："
                "多出来的段落说明描述被写成了旁白，把该说的留给台词",
            )
        return
    (open_index, open_text), (close_index, close_text) = frames
    if turns and open_index > turns[0]:
        add(
            line_no,
            f"折叠块 `{summary}` 的开场描述要写在第一句台词之前：当前排在台词后面",
        )
    if turns and close_index < turns[-1]:
        add(
            line_no,
            f"折叠块 `{summary}` 的收尾描述要写在最后一句台词之后：当前排在台词前面",
        )
    for label, index, text, cap in (
        ("开场", open_index, open_text, DIALOGUE_FRAME_OPEN_MAX_WORDS),
        ("收尾", close_index, close_text, DIALOGUE_FRAME_CLOSE_MAX_WORDS),
    ):
        words = count_english_words(text)
        if words > cap:
            add(
                line_no,
                f"折叠块 `{summary}` 的{label}描述有 {words} 个英文词，上限 {cap} 个："
                "描述只搭框，写长了就变成替台词讲故事的旁白",
            )
        translation = chunks[index + 1] if index + 1 < len(chunks) else ""
        if not (TRANSLATION_P_RE.match(translation.strip()) and CJK_RE.search(translation)):
            add(
                line_no,
                f"折叠块 `{summary}` 的{label}描述下面必须紧跟一行中文译文：写成 "
                f'`<p class="{TRANSLATION_CLASS}">…</p>`，与英文段之间空一行',
            )
    opening_divider = chunks[open_index + 2] if open_index + 2 < len(chunks) else ""
    if not DIALOGUE_DIVIDER_RE.match(opening_divider.strip()):
        add(
            line_no,
            f"折叠块 `{summary}` 的开场译文与第一句台词之间要有一行 `<hr>` 分割线："
            "描述是场外交代，台词是场内的戏，两段不能直接相接",
        )
    closing_divider = chunks[close_index - 1] if close_index > 0 else ""
    if not DIALOGUE_DIVIDER_RE.match(closing_divider.strip()):
        add(
            line_no,
            f"折叠块 `{summary}` 的最后一句台词与收尾描述之间要有一行 `<hr>` 分割线："
            "台词收尾与场外交代靠这条线分开",
        )


def check_dialogue_frame_translation_markup(add, line_no: int, block: dict) -> None:
    """对话块里的描述译文必须独立成段并打弱化标记：裸中文行一律拦下。"""
    for raw in block["body"].split("\n"):
        line = raw.strip()
        if not line or DIALOGUE_TURN_RE.match(line) or DIALOGUE_SUB_BULLET_RE.match(raw):
            continue
        if not CJK_RE.search(line) or TRANSLATION_P_RE.match(line):
            continue
        add(
            line_no,
            f"折叠块 `{block['summary']}` 的场景描述译文必须独立成段并打弱化标记：写成 "
            f'`<p class="{TRANSLATION_CLASS}">…</p>`，与英文段之间空一行；当前裸中文行：`{line[:40]}`',
        )


def count_story_sentences(block_text: str) -> int:
    """数出英文叙事句数。

    译文行以中文句号收尾，不会被计成英文句子；缩写成「只写了两句就收工」的故事会被这条拦住。
    """
    return sum(
        1
        for match in STORY_SENTENCE_RE.findall(block_text)
        if len(re.findall(r"[A-Za-z]+", match)) >= 3
    )


def story_sentences(section_text: str) -> int:
    """数出第一个 `故事原文` 折叠块里的英文叙事句数（兼容旧调用）。"""
    blocks = details_blocks(section_text, STORY_SUMMARY)
    return count_story_sentences(blocks[0]["body"]) if blocks else 0


def details_blocks(section_text: str, base: str) -> list[dict]:
    """按出现顺序取回 summary 为 `<base>`、`<base> 1`、`<base> 2`… 的折叠块。

    同一小节只有一块时 summary 写 `<base> · 标题`，出现第二块起改成 `<base> 1 · 标题`
    / `<base> 2 · 标题`；校验逐块进行，不能只看第一块。
    """
    blocks: list[dict] = []
    for match in DETAILS_SUMMARY_RE.finditer(section_text):
        parts = detail_summary_parts(match.group(1))
        if parts is None or parts[0] != base:
            continue
        summary = match.group(1).strip()
        number, title = parts[1], parts[2]
        close = section_text.find("</details>", match.end())
        end = close if close >= 0 else len(section_text)
        blocks.append(
            {
                "number": number or 0,
                "numbered": number is not None,
                "title": title,
                "summary": summary,
                "body": section_text[match.end() : end],
                "end": close + len("</details>") if close >= 0 else len(section_text),
            }
        )
    return blocks


def check_detail_numbering(add, line_no: int, blocks: list[dict], base: str, label: str) -> None:
    """一节只有一段原文时不编号；出现第二段起按 1、2、3… 连续编号，标题照旧保留。"""
    if not blocks:
        return
    if len(blocks) == 1:
        if blocks[0]["numbered"]:
            add(
                line_no,
                f"这一节只有一段{label}，summary 写 "
                f"`<summary>{detail_summary_text(base, None, '<标题>')}</summary>`，不要编号："
                f"当前是 `{blocks[0]['summary']}`",
            )
        return
    for expected, block in enumerate(blocks, 1):
        if not block["numbered"] or block["number"] != expected:
            add(
                line_no,
                f"{label}出现多段时必须按出现顺序编号：第 {expected} 段应写 "
                f"`<summary>{detail_summary_text(base, expected, block['title'] or '<标题>')}</summary>`，"
                f"当前是 `{block['summary']}`",
            )


def check_detail_titles(add, line_no: int, blocks: list[dict], base: str, label: str) -> None:
    """每段原文都要有自己的标题：summary 写成 `<base> [n] · <标题>`。"""
    for block in blocks:
        if not block["title"]:
            add(
                line_no,
                f"{label}折叠块的 summary 必须带上标题：写 "
                f"`<summary>{detail_summary_text(base, block['number'] or None, '<标题>')}</summary>`，"
                f"当前是 `{block['summary']}`；标题与聊天里这一段的标题一致",
            )
        elif (issue := detail_title_issue(block["title"])):
            add(
                line_no,
                f"{label}折叠块的标题不合规：{issue}：`{block['summary']}`",
            )


def story_block_has_table(block_body: str) -> bool:
    """收尾三列表必须折叠在同一个 `故事原文` 块内：块内先叙事与译文，再写表格。"""
    return STORY_TABLE_HEADER in block_body


def english_narrative_paragraphs(block_body: str) -> list[str]:
    """取回故事块里的英文叙事段：跳过译文段、表格、标题行与 HTML 片段。"""
    paragraphs: list[str] = []
    for chunk in re.split(r"\n\s*\n", block_body):
        text = chunk.strip()
        if not text or text.startswith(
            ("<p class=", "|", "<summary", "<table", "<tr", "<colgroup", "<details", "<!--")
        ):
            continue
        if DETAIL_TITLE_LINE_RE.match(text):
            continue
        if not re.search(r"[A-Za-z]{3,}", text):
            continue
        paragraphs.append(text)
    return paragraphs


def count_english_words(text: str) -> int:
    """数英文词数：撇号、连字符算同一个词。"""
    return len(re.findall(r"[A-Za-z][A-Za-z'’\-]*", text))


def story_translation_paragraphs(block_body: str) -> int:
    return sum(
        1
        for line in block_body.split("\n")
        if TRANSLATION_P_RE.match(line.strip())
    )


def dialogue_turns(block_body: str) -> int:
    return sum(
        1 for line in block_body.split("\n") if DIALOGUE_TURN_RE.match(line.strip())
    )


def dialogue_translated_turns(block_body: str) -> int:
    """带 `noteTranslation` 译文的台词条数。"""
    count = 0
    for line in block_body.split("\n"):
        match = DIALOGUE_SUB_BULLET_RE.match(line)
        if match and DIALOGUE_TRANSLATION_SPAN_RE.match(match.group(2).strip()):
            count += 1
    return count


def story_table_rows(block_body: str) -> int:
    """收尾三列表的数据行数：去掉表头行与分隔行。"""
    rows = [
        line.strip()
        for line in block_body.split("\n")
        if line.strip().startswith("|")
    ]
    data = [line for line in rows if not re.match(r"^\|[\s\-:|]+\|$", line)]
    return max(len(data) - 1, 0)


def validate_menu_section(
    add, line_no: int, title: str, section_text: str, *, in_round_block: bool
) -> None:
    """校验一个菜单项小节：讲解要点（首次记在讲解之后）+ 习题或原文。

    - 文件级小节（`in_round_block=False`）：必须有 `**讲解要点**：`，正文是讲解与原文；
      场景对话 / 小故事两类纯展示小节例外：标题之下直接放原文折叠块，不写要点。
    - 日期区块内的小节：讲解已记在文件级，这里可以只放习题；两样都没有的空小节仍然报错。
    """
    lines = section_text.split("\n")
    q_positions = [k for k, line in enumerate(lines) if QUESTION_RE.match(line)]
    intro = lines[1:(q_positions[0] if q_positions else len(lines))]
    # `**讲解要点**：` 允许带行首 emoji（`📌 **讲解要点**：`），比对前先剥掉
    mfields = [
        m.group(1)
        for line in intro
        if (m := MENU_FIELD_RE.match(strip_leading_emoji(line.strip())))
    ]
    is_dialogue_section = "场景对话" in title
    is_story_section = "小故事" in title
    is_pure_display = is_dialogue_section or is_story_section
    if mfields and mfields[0] != "讲解要点":
        add(
            line_no,
            "每个菜单项的第一组字段必须是 `**讲解要点**：`，不要先写 `**举一反三**：`",
        )
    if "举一反三" in mfields:
        add(
            line_no,
            "菜单项只写一组 `**讲解要点**：`：把举一反三例句/示例写成对应要点的缩进子项，不要另起 `**举一反三**：`",
        )
    # 纯习题菜单项的文件级骨架小节：这一轮没有讲解要点，小节内只挂 `复习历史` 索引，
    # 不要求 `**讲解要点**：`；只要正文里没有习题、讲解要点或对话/故事原文即可。
    index_only_skeleton = (
        not in_round_block
        and not mfields
        and not q_positions
        and (INDEX_TITLE in section_text or "practice-index" in section_text)
    )
    if is_pure_display and "讲解要点" in mfields:
        # 历史旧笔记里这两类小节带要点属于存量写法，兼容放行、不批量迁移；只拦新写入。
        pass
    if (
        not mfields
        and (not in_round_block or not q_positions)
        and not index_only_skeleton
        and not is_pure_display
    ):
        add(line_no, "每个菜单项必须有 `**讲解要点**：`，其下用列表逐条写要点")
    if not in_round_block and q_positions:
        add(
            line_no,
            "文件级讲解区只放讲解与原文，不要写习题：带习题的菜单项在日期区块里另建同名小节，"
            "本小节只保留 `**讲解要点**：`",
        )
    if in_round_block:
        # 日期区块只放习题：讲解要点、场景对话原文、故事原文都属于文件级讲解区
        if "讲解要点" in mfields:
            add(
                line_no,
                "日期区块只放习题：`**讲解要点**：` 属于文件级讲解区（`## 讲解` 之后、"
                "所有日期区块之前），不要把讲解重复写进本轮区块",
            )
        if details_blocks(section_text, DIALOGUE_SUMMARY) or details_blocks(
            section_text, STORY_SUMMARY
        ):
            add(
                line_no,
                "日期区块只放习题：场景对话 / 小故事原文要写在文件级讲解区，"
                "不要放在日期区块里",
            )
    if not index_only_skeleton and not is_pure_display:
        points = [
            line
            for line in intro
            if STRUCTURED_LINE_RE.match(line.strip()) and not MENU_CHILD_RE.match(line)
        ]
        children = [line for line in intro if MENU_CHILD_RE.match(line)]
        if mfields[:1] == ["讲解要点"] and not points:
            add(line_no, "`**讲解要点**：` 必须用无序/有序列表逐条写要点，不要揉成一段文字")
        if points and not children:
            add(
                line_no,
                "每条讲解要点至少要有一个缩进子项写出对应的举一反三例句或示例（`  - 例句`）",
            )
        if not in_round_block:
            check_inline_demo_glosses(add, line_no, lines[1:])
    if "场景对话" in title:
        dialogue_blocks = details_blocks(section_text, DIALOGUE_SUMMARY)
        if not dialogue_blocks:
            add(
                line_no,
                "场景对话小节必须保留完整对话原文：`<details><summary>场景对话原文 · <标题></summary>` 不能省，"
                "只写讲解要点不算完成",
            )
        check_detail_numbering(add, line_no, dialogue_blocks, DIALOGUE_SUMMARY, "场景对话原文")
        check_detail_titles(add, line_no, dialogue_blocks, DIALOGUE_SUMMARY, "场景对话原文")
        dialogue_titles = [block["title"] for block in dialogue_blocks]
        if len(dialogue_titles) != len(set(dialogue_titles)):
            add(line_no, "同一场景对话小节里的各段原文标题必须互不相同")
        for block in dialogue_blocks:
            turns = [
                line
                for line in block["body"].split("\n")
                if DIALOGUE_TURN_RE.match(line.strip())
            ]
            if len(turns) < 4:
                add(
                    line_no,
                    f"折叠块 `{block['summary']}` 至少要有 4 句台词（当前 {len(turns)} 句）：对话被截断或只写了开场白，"
                    "等于这一段没有交付",
                )
            translated = dialogue_translated_turns(block["body"])
            if translated < len(turns):
                add(
                    line_no,
                    f"折叠块 `{block['summary']}` 有 {len(turns)} 句台词，只写了 {translated} 条译文："
                    "每句台词下面都要紧跟一条中文译文的缩进子项",
                )
            check_dialogue_translation_markup(add, line_no, block)
            check_dialogue_list_tight(add, line_no, block)
            check_dialogue_turn_without_parens(add, line_no, block)
            check_dialogue_frame(add, line_no, block)
            check_dialogue_frame_translation_markup(add, line_no, block)
    if "小故事" in title:
        story_blocks = details_blocks(section_text, STORY_SUMMARY)
        if not story_blocks:
            add(
                line_no,
                "小故事小节必须保留完整故事原文：`<details><summary>故事原文 · <标题></summary>` 不能省，"
                "只写讲解要点不算完成",
            )
        check_detail_numbering(add, line_no, story_blocks, STORY_SUMMARY, "故事原文")
        check_detail_titles(add, line_no, story_blocks, STORY_SUMMARY, "故事原文")
        story_titles = [block["title"] for block in story_blocks]
        if len(story_titles) != len(set(story_titles)):
            add(line_no, "同一小故事小节里的各段原文标题必须互不相同")
        for block in story_blocks:
            sentence_count = count_story_sentences(block["body"])
            if sentence_count < 8:
                add(
                    line_no,
                    f"折叠块 `{block['summary']}` 至少要有 8 句英文叙事（当前 {sentence_count} 句）："
                    "故事被截断或只写了几句，等于这一段没有交付",
                )
            if not story_block_has_table(block["body"]):
                add(
                    line_no,
                    f"折叠块 `{block['summary']}` 内必须包含收尾三列表（`{STORY_TABLE_HEADER}`）："
                    "英文叙事与译文之后把表格写进同一个 `<details>` 块，放在块外等于这一段没有交付",
                )
            paragraphs = english_narrative_paragraphs(block["body"])
            translated = story_translation_paragraphs(block["body"])
            if paragraphs and translated < len(paragraphs):
                add(
                    line_no,
                    f"折叠块 `{block['summary']}` 有 {len(paragraphs)} 段英文叙事，只写了 {translated} 段译文："
                    "每个英文段后面都要紧跟一行中文译文",
                )
            check_story_translation_markup(add, line_no, block)
        if story_blocks:
            inside_tables = sum(
                block["body"].count(STORY_TABLE_HEADER) for block in story_blocks
            )
            if section_text.count(STORY_TABLE_HEADER) > inside_tables:
                add(
                    line_no,
                    "收尾三列表必须折叠进故事原文块内：表格不要留在 `</details>` 之后",
                )
    section_opens = section_text.count("<details>")
    section_closes = section_text.count("</details>")
    if section_opens != section_closes:
        add(
            line_no,
            f"折叠块必须成对闭合：本小节 `<details>` {section_opens} 个、`</details>` {section_closes} 个，"
            "漏写闭合标签会把后面的小节整段折进上一个折叠块",
        )
    if mfields and not any(
        STRUCTURED_LINE_RE.match(line.strip()) or line.strip().startswith("<table")
        for line in intro
    ):
        add(
            line_no,
            "菜单项的讲解必须拆成有序列表、无序列表或表格逐条记录：不要把多条规则揉成一整段文字",
        )


MENU_FIELD_RE = re.compile(r"^\*\*(讲解要点|举一反三)\*\*：")
MENU_CHILD_RE = re.compile(r"^(?:\s{2,}|\t)(?:[-*] |\d+\. )")
NOTE_DIR_NAME = "notes"
NOTE_CATEGORIES = ("vocabulary", "phrases", "grammar", "usage", "errors", "paper")
# 归档目录：不是分类，不进 categories.json。笔记挪进来后保留原分类前缀（`archived/errors-x.md`），
# 记录 ID、复习索引与按路径引用的地方都不变；分类目录「目录名等于文件名前缀」的规则不适用于它。
MASTERED_DIR_NAME = "archived"
# 过程笔记目录：记录一组输出练习的完整过程（练什么一行→题面→各轮作答→讲解→本轮小结），不是知识点笔记。
# 它不在 categories.json 里，也不套轮次区块、追踪表那套模板，改用自己的布局检查：
# 首行是 `> **练什么**：…` 交代这一份练的范围，一轮练习是一个 `## 🎯 练习题目` 小节，
# 作答与小结都是它下面的 `###` 子节，每轮各有一节小结、收这一轮自己的尾。
PROCESS_NOTE_DIRS = (output.DIRECTORY,)
PROCESS_NOTE_GROUP = "练习题目"
PROCESS_NOTE_SUMMARY = "练习小结"
PROCESS_NOTE_ATTEMPTS = ("第一次作答", "第二次作答")
PROCESS_GROUP_TITLE_RE = re.compile(rf"^{PROCESS_NOTE_GROUP}(?P<num>[一二三四五六七八九十百零0-9]+)?$")
# 文件第一行的范围说明：一行引用，说清这一份练的是什么范围（不是某一轮的场合），回练时靠它认这一份。
PROCESS_SCOPE_RE = re.compile(r"^>\s*\*\*练什么\*\*：\s*\S")
_CN_NUMBERS = {cn_numeral(i): i for i in range(1, 1000)}
STRUCTURED_LINE_RE = re.compile(r"^(?:[-*] |\d+\. )")
# 紧跟在英文 demo 之后的全角括号译文：括号前一个非空白字符是英文字母 / 数字 / 句末标点 / 引号 / 闭括号
INLINE_DEMO_GLOSS_RE = re.compile(r"[A-Za-z0-9?.!\"'’)\]]\s*（[^）]*）")
# 正误对照行（❌ / ✅ / →）按「一行一个错点一个改法」单独管理，不按内嵌例句拦
CONTRAST_MARK_RE = re.compile(r"[❌✅→]")
# 行内代码只允许出现在场景对话原文 / 故事原文折叠块里：summary 以这两类标签起头
CODE_SPAN_RE = re.compile(r"`[^`\n]+`")
KEEP_CODE_SUMMARY_RE = re.compile(r"<summary>\s*(?:场景对话原文|故事原文)")


def check_code_scope(add, lines: list[str]) -> None:
    """行内代码只出现在场景对话原文 / 故事原文折叠块里，其余位置用加粗。

    这两类折叠块里，反引号标的是当轮练的那个目标表达；讲解各栏、讲解要点、讲解折叠块、小结、
    表格单元格、习题题干与讲解里一律不用代码，要突出表达本体时改用加粗。围栏代码块与 HTML 注释
    不是行内代码，跳过不判；对话与故事块里的台词、叙事、译文都不再往下分。
    """
    depth = 0
    keep: int | None = None
    fence = False
    in_comment = False
    for offset, line in enumerate(lines):
        stripped = line.strip()
        if in_comment:
            if "-->" in stripped:
                in_comment = False
            continue
        if stripped.startswith("<!--"):
            if "-->" not in stripped:
                in_comment = True
            continue
        if stripped.startswith(("```", "~~~")):
            fence = not fence
            continue
        if fence:
            continue
        if stripped.startswith("<details"):
            depth += 1
            if keep is None and KEEP_CODE_SUMMARY_RE.search(stripped):
                keep = depth
            continue
        if stripped.startswith("<summary>"):
            if depth and keep is None and KEEP_CODE_SUMMARY_RE.search(stripped):
                keep = depth
        if stripped.startswith("</details>"):
            if keep == depth:
                keep = None
            depth = max(0, depth - 1)
            continue
        if keep is not None:
            continue
        for match in CODE_SPAN_RE.finditer(line):
            span = match.group(0)
            add(
                offset + 1,
                f"行内代码只出现在场景对话原文与故事原文里：这里的 {span} 改成加粗"
                f"（**{span[1:-1]}**），其余位置不写代码",
            )


def check_inline_demo_glosses(add, base_line_no: int, body: list[str]) -> None:
    """顶层要点行内嵌两条例句 / 译法时拦下：例句下沉为缩进子项，一句一行。"""
    in_details = False
    for offset, line in enumerate(body):
        stripped = line.strip()
        if stripped.startswith("<details"):
            in_details = True
        if in_details:
            if "</details>" in stripped:
                in_details = False
            continue
        if stripped.startswith(("<tr", "|", "<table", "<colgroup", "</table", "<td")):
            continue
        if not STRUCTURED_LINE_RE.match(stripped):
            continue
        if MENU_CHILD_RE.match(line):
            continue
        if CONTRAST_MARK_RE.search(line):
            continue
        if len(INLINE_DEMO_GLOSS_RE.findall(line)) >= 2:
            add(
                base_line_no + offset + 1,
                "这条要点行内嵌了多条例句 / 译法：规则与词表留在要点行，"
                "每条例句下沉为缩进子项，一句一行（`  - I waited twenty minutes.（译文）`）",
            )


def filename_category(path: Path) -> str | None:
    """Return the `<category>` prefix of a note file name."""
    match = NOTE_NAME_RE.match(path.name)
    return match.group(1) if match else None


def check_filename(path: Path) -> list[dict]:
    """笔记必须放进与文件名前缀同名的分类目录，文件名形如 `<category>-<slug>.md`，且不带日期。

    唯一例外是归档目录 `archived/`：它不是分类，里面的笔记保留原分类前缀
    （`archived/errors-out-west.md`），所以不要求目录名等于前缀，其余规则照旧。
    """

    parent = path.parent
    if parent.name == NOTE_DIR_NAME:
        # 旧版平铺布局遗留：笔记目录根下只允许 README 与 categories.json
        if path.name.lower() == "readme.md":
            return []
        return [
            {
                "line": 1,
                "message": f"笔记必须放进分类目录：应写到 `{NOTE_DIR_NAME}/<category>/{path.name}`，当前直接放在 `{NOTE_DIR_NAME}/` 下",
            }
        ]
    if parent.parent.name != NOTE_DIR_NAME:
        return []
    issues: list[dict] = []
    if DATE_SUFFIX_RE.search(path.name):
        issues.append(
            {
                "line": 1,
                "message": f"笔记文件名不得带日期：主题相同一律复用同一文件，当前为 `{path.name}`",
            }
        )
    match = NOTE_NAME_RE.match(path.name)
    if not match:
        issues.append(
            {
                "line": 1,
                "message": f"笔记文件名必须是 `<category>-<slug>.md`：category 取 {', '.join(NOTE_CATEGORIES)} 之一，当前为 `{path.name}`",
            }
        )
        return issues
    prefix = match.group(1)
    if prefix not in NOTE_CATEGORIES:
        issues.append(
            {
                "line": 1,
                "message": f"文件名前缀只能取五类学习记录分类（{', '.join(NOTE_CATEGORIES)}），不得使用 `{prefix}` 等自造前缀：主题相同请复用既有文件",
            }
        )
    if parent.name == MASTERED_DIR_NAME:
        # 归档目录本身不承载分类，文件名前缀就是它的分类
        return issues
    if parent.name not in NOTE_CATEGORIES:
        issues.append(
            {
                "line": 1,
                "message": f"笔记所在目录只能取 {', '.join(NOTE_CATEGORIES)} 之一，或归档目录 `{MASTERED_DIR_NAME}`，不能自造 `{parent.name}`：分类目录必须与文件名前缀一致",
            }
        )
    elif parent.name != prefix:
        issues.append(
            {
                "line": 1,
                "message": f"笔记 `{path.name}` 必须放在 `{NOTE_DIR_NAME}/{prefix}/`，不能放在 `{NOTE_DIR_NAME}/{parent.name}/`：分类目录与文件名前缀必须一致",
            }
        )
    return issues


def is_process_note(path: Path) -> bool:
    """过程笔记按目录认，不按文件名认：它没有分类前缀，也不对应任何知识点记录。"""
    return path.parent.name in PROCESS_NOTE_DIRS


def parse_cn_number(text: str) -> int | None:
    if text.isascii() and text.isdigit() and 4 <= len(text) <= 9 and not text.startswith("0"):
        return int(text)
    return _CN_NUMBERS.get(text)


def check_output_versions(lines: list[str], group: int, stop: int, second: list[int], summary: int, add) -> None:
    """All line numbers are one-based, stop and summary are exclusive."""
    try:
        info = output.metadata("\n".join(lines[group:stop - 1]))
    except ValueError as exc:
        add(group, f"回练信息无效：{exc}")
        info = {}
    correct, reference = [], []
    for n in range(group + 1, stop):
        line = lines[n - 1].strip()
        if line.startswith(output.CORRECT):
            correct.append(n)
        if line.startswith(output.REFERENCE):
            reference.append(n)
    for n in correct + reference:
        if not second or not second[0] < n < summary:
            label = "完整正确版本" if n in correct else "参考版"
            add(n, f"{label}只能写在这一轮的 `### ✍️ 第二次作答` 之后、练习小结之前")
    if not second:
        return
    if len(correct) != 1:
        add(second[0], "有第二次作答时必须有且只有一份 ✨ 正确版本")
    if len(reference) > 1 or (reference and correct and reference[0] < correct[0]):
        add(second[0], "参考版只能出现一次，且排在正确版本的翻译之后")
    # Older files do not say whether the learner declined a reference.
    if info and bool(reference) != (not info.get("no_reference", False)):
        add(second[0], "参考版与 no_reference 不符，只有学习者明确拒绝时才省略参考版")
    for n, end, kind in [
        (correct[0] if correct else None, reference[0] if reference else summary, "正确版本"),
        (reference[0] if reference else None, summary, "参考版"),
    ]:
        if n is None:
            continue
        body = [line.strip() for line in lines[n:end - 1] if line.strip()]
        if (len(body) < 2 or not re.search(r"[a-zA-Z]", body[0]) or CJK_RE.search(body[0])
                or not CJK_RE.search(body[1]) or body[1].startswith("<summary>")):
            add(n, f"{kind}要先写英文，再紧跟中文翻译")
        if kind == "正确版本" and len(body) > 2:
            add(n, "正确版本只写英文和翻译，讲解放在版本之前")
        if kind == "参考版" and (len(body) < 6 or body[2:4] != ["<details>", f"<summary>{output.SUMMARY}</summary>"]
                            or body[-1] != "</details>" or body.count("<details>") != 1
                            or body.count("</details>") != 1):
            add(n, "参考版译文后要紧接一个完整且有内容的「参考版讲解」折叠块")


COMPARISON_HEAD_RE = re.compile(r"^\|\s*检查项\s*\|\s*第一次\s*\|\s*第二次\s*\|\s*$")
COMPARISON_RULE_RE = re.compile(r"^\|\s*:?-{2,}:?\s*\|\s*:?-{2,}:?\s*\|\s*:?-{2,}:?\s*\|\s*$")


def check_output_comparison_table(lines: list[str], second: list[int], stop: int, add) -> None:
    """有第二次作答就要有两稿对照表：表头固定，且排在正确版本之前。"""
    if not second:
        return
    start = second[0]
    heads = [n for n in range(start + 1, stop) if COMPARISON_HEAD_RE.match(lines[n - 1].strip())]
    if len(heads) != 1:
        add(
            start,
            "有第二次作答时要有且只有一张两稿对照表，表头写 `| 检查项 | 第一次 | 第二次 |`，"
            "放进这一轮第二次作答的反馈里",
        )
        return
    head = heads[0]
    if head >= len(lines) or not COMPARISON_RULE_RE.match(lines[head].strip()):
        add(head, "两稿对照表的表头下一行要写分隔行 `| --- | --- | --- |`")
    version = next(
        (n for n in range(start + 1, stop) if lines[n - 1].strip().startswith(output.CORRECT)), None
    )
    if version is not None and head > version:
        add(head, "两稿对照表排在 `✨ 正确版本` 之前：先看两稿差别，再读范文")


FEEDBACK_HEADINGS = ("🔍 **错误讲解**", "💡 **可选润色**")
FEEDBACK_LABELS = ("📌 **表达逻辑**", "🔍 **错误讲解**", "💡 **可选润色**")
# 三段标签的几种写法：标签名后面紧跟冒号，中间允许夹 markdown 强调符。
FEEDBACK_STEP_LABEL_RE = re.compile(
    r"^(?:条件|本句作用|原句作用|作用|改法|原句违反|原句违反了这一条|违反了这一条|原写法)"
    r"\s*[*`_]*\s*[:：]"
)


def feedback_regions(lines: list[str], heading: str) -> list[tuple[int, int]]:
    """反馈块的范围与其中的条目行：条目后面到下一个条目或块尾之间的缩进行就是它的子项。"""
    regions: list[tuple[int, int]] = []
    for index, line in enumerate(lines):
        if not line.startswith(heading):
            continue
        end = next(
            (
                n
                for n in range(index + 1, len(lines))
                if lines[n].strip() and not lines[n].startswith(("-", "  "))
            ),
            len(lines),
        )
        regions.append((index, end))
    return regions


def check_output_feedback_layout(lines: list[str], add) -> None:
    """反馈块的形状：一条更正一个条目，机制落在一层一条的缩进子项上。

    条目行只写「错句 → 改句」，两截都用纯文本。把机制压进条目行、给每层贴上
    「条件：／本句作用：／原句违反了这一条：」这类标签，是这块最常见的两种走形，
    这里按结构拦下；条目行或子项里写成代码（反引号）另由 `check_code_scope` 拦。
    """
    for index, line in enumerate(lines):
        for label in FEEDBACK_LABELS:
            head = label[:-2]  # 标签名，不带收尾的 `**`
            if not line.startswith(head):
                continue
            tail = line[len(head):]
            if tail and not tail.startswith(("**", "：", ":", "（", "(")):
                # 这是一个更长的标签名（`📌 **表达逻辑与收口**：`），不按本条算
                break
            closed = tail.startswith("**")
            tail = tail[2:] if closed else tail
            if not closed or not tail.startswith(("：", ":")):
                add(
                    index + 1,
                    f"标签行只写 `{label}：`：标签名的加粗在冒号前闭合、冒号落在加粗外面，"
                    "后面不追加括号说明、条件提示或是否采用的提示",
                )
            break

    for start, end in feedback_regions(lines, FEEDBACK_HEADINGS):
        items = [n for n in range(start + 1, end) if lines[n].startswith("- ")]
        for position, item in enumerate(items):
            stop = items[position + 1] if position + 1 < len(items) else end
            subs = [n for n in range(item + 1, stop) if lines[n].startswith("  - ")]
            if not subs:
                add(
                    item + 1,
                    "反馈的每一条都要有缩进子项：条目行只写「错句 → 改句」，"
                    "机制按一层一条写成 `  - …`",
                )
                continue
            for sub in subs:
                body = lines[sub].strip()[2:].lstrip().lstrip("*`_ ")
                if FEEDBACK_STEP_LABEL_RE.match(body):
                    add(
                        sub + 1,
                        "子项不挂「条件：／本句作用：／原句违反了这一条：」这类标签："
                        "一层判断写一句，接在上一条子项后面往下说",
                    )


FEEDBACK_BLOCK_MARKERS = (
    "🔍 **错误讲解**",
    "💡 **可选润色**",
    "📌 **表达逻辑**",
    "✨ **正确版本**",
    "🎨 **参考版**",
)


ATTEMPT_HEADINGS = ("### ✍️ 第一次作答", "### ✍️ 第二次作答")


def check_feedback_block_intro(lines: list[str], add) -> None:
    """作答小节里的块首只用固定标签：自造的小标题与导语都拦下。

    作答原文是这一节的第一段，逐字保留，不参与这里的版式检查；版本块（`✨`／`🎨`）之后
    的中文译文是整段行文，也不查。中间凡行首「两到十个汉字直接接冒号」（`交际收口：`、
    `条件：`），或者整行以冒号收尾、下一行紧跟条目列表（`需要改的有三处，先讲会让对方判断
    出错的那条：`），都算自造标签。
    """
    for index, line in enumerate(lines):
        if not line.startswith(ATTEMPT_HEADINGS):
            continue
        end = next((n for n in range(index + 1, len(lines)) if lines[n].startswith("#")), len(lines))
        passed_answer = False
        for n in range(index + 1, end):
            text = lines[n].strip()
            if not passed_answer:
                passed_answer = not text
                continue
            if text.startswith(("✨ **正确版本**", "🎨 **参考版**")):
                break
            if not text or text.startswith(("-", " ", "|", "<", "`", "#")):
                continue
            if text.startswith(FEEDBACK_BLOCK_MARKERS) or not CJK_RE.search(text):
                continue
            following = next((lines[k].strip() for k in range(n + 1, end) if lines[k].strip()), "")
            labelled = re.match(r"^[\u4e00-\u9fff]{2,10}[：:]", text)
            intro = re.search(r"[:：]$", text) and following.startswith("- ")
            if labelled or intro:
                add(
                    n + 1,
                    "反馈块的小标题只用固定标签（`🔍 **错误讲解**：`、`💡 **可选润色**：`、"
                    "`📌 **表达逻辑**：`）：不写「交际收口：」「需要改的有三处……」这类自造标签或导语，"
                    "先后顺序用条目排序表达",
                )


def feedback_item_advisories(text: str) -> list[dict]:
    """一条更正只写一条子项时报告一次：多半把词类、位置和后果并成了一段。"""
    lines = text.splitlines()
    notes: list[dict] = []
    for start, end in feedback_regions(lines, "🔍 **错误讲解**"):
        items = [n for n in range(start + 1, end) if lines[n].startswith("- ")]
        for position, item in enumerate(items):
            stop = items[position + 1] if position + 1 < len(items) else end
            subs = [n for n in range(item + 1, stop) if lines[n].startswith("  - ")]
            if len(subs) == 1:
                notes.append(
                    {
                        "line": item + 1,
                        "message": (
                            "这条更正只写了一条子项：如果它同时交代了词类、位置和后果，"
                            "按一层一条拆成并列子项再发"
                        ),
                    }
                )
    return notes


def check_process_note(path: Path, *, text: str | None = None) -> list[dict]:
    """过程笔记的布局检查：一轮一个 `## 🎯 练习题目`，作答与小结是它下面的 `###` 子节。

    小结按轮走：每一轮在自己的 `## 🎯 练习题目` 下用一节 `### 📝 练习小结` 收尾，记这一轮讲过的点，
    文件级的共用小结不存在。

    只查结构，不判断内容：讲解是否交代了机制、错因是否成立、可选改进与真错的分界对不对、
    这一轮的题面是不是真从笔记的知识点里来、小结里的条目是不是真出自这一轮，脚本都判不了，留给写作者按 skill 自查。
    这里拦的是「文件长得不像一篇过程笔记」：套知识点笔记的追踪表、把完整正确版本提前给出、
    作答或小结写成 `##`、多轮练习不编号、某轮缺小结、小结重复或不在这一轮末尾。
    """
    issues: list[dict] = []

    def add(line_no: int, message: str) -> None:
        issues.append({"line": line_no, "message": message})

    if not output.valid_name(path.name):
        add(
            1,
            "过程笔记文件名必须是 `YYYY-MM-DD-HHMM-<short-ascii-topic>.md`"
            "（例 `2026-12-18-0707-directions-to-bank.md`）：同一主题一份文件，后面再练也追加进这一份",
        )

    if text is None:
        text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    check_code_scope(add, lines)

    # 开头的范围行：一行引用交代这一份练什么，覆盖后面每一轮，而不是第一轮的场合。
    first_line_no = next((index + 1 for index, line in enumerate(lines) if line.strip()), 1)
    first_text = lines[first_line_no - 1].strip() if lines else ""
    if not PROCESS_SCOPE_RE.match(first_text):
        add(
            first_line_no,
            "文件第一行用一行引用交代这一份练什么：`> **练什么**：<话题、要交代的信息；能覆盖整份笔记，"
            "不写某一轮的场合>`，下面再接 `## 🎯 练习题目`；回练时先读这一行",
        )

    heads: list[tuple[int, int, str]] = []  # (行号, 级别, 比对名)
    for index, line in enumerate(lines):
        if not line.startswith("#"):
            continue
        level = len(line) - len(line.lstrip("#"))
        line_no = index + 1
        if level == 1:
            add(
                line_no,
                "过程笔记不加文档标题：文件以 `> **练什么**：…` 开头交代这一份练什么，再接 `## 🎯 练习题目`",
            )
            continue
        if level > 3:
            add(
                line_no,
                f"过程笔记的标题最多三级（`## 🎯 练习题目` / `### ✍️ 第一次作答` / `### 📝 练习小结`）："
                f"`{line.strip()}` 多开了一层，正文并回它所属的小节",
            )
            continue
        heads.append((line_no, level, strip_leading_emoji(re.sub(r"^#+\s*", "", line).strip())))

    h2 = [(line_no, title) for line_no, level, title in heads if level == 2]
    h3 = [(line_no, title) for line_no, level, title in heads if level == 3]
    h2_lines = [line_no for line_no, _title in h2]
    heading_lines = [line_no for line_no, _level, _title in heads]

    def group_stop(line_no: int) -> int:
        """这一轮 `## 🎯 练习题目` 到下一个 `##` 为止：作答小节都落在这段里。"""
        return next((n for n in h2_lines if n > line_no), len(lines) + 1)

    groups: list[tuple[int, int | None, str]] = []  # (行号, 序号, 标题)
    for line_no, title in h2:
        if title in PROCESS_NOTE_ATTEMPTS:
            add(
                line_no,
                f"`## {title}` 是练习题目的子节：写成 `### ✍️ {title}`，挂在这一轮 `## 🎯 练习题目` 之下",
            )
            continue
        if title == PROCESS_NOTE_SUMMARY:
            add(
                line_no,
                "`## 📝 练习小结` 是每一轮练习的子节，不是文件级小节：写成 `### 📝 练习小结`，"
                "挂在该轮 `## 🎯 练习题目` 之下，收这一轮讲过的点",
            )
            continue
        match = PROCESS_GROUP_TITLE_RE.match(title)
        if not match:
            add(
                line_no,
                f"过程笔记的 `##` 小节只有一类：`## 🎯 练习题目`（一轮题面、作答与本轮小结），"
                f"`## {title}` 不属于其中：不写基础信息、讲解要点或菜单小节",
            )
            continue
        numeral = match.group("num")
        number = parse_cn_number(numeral) if numeral else None
        if numeral and number is None:
            add(line_no, f"`## {title}` 的序号读不出第几轮：按时间顺序写成 `练习题目一`、`练习题目二`…")
            continue
        groups.append((line_no, number, title))

    if not groups:
        add(1, "缺少 `## 🎯 练习题目` 小节")
    elif len(groups) == 1:
        if groups[0][1] is not None:
            add(
                groups[0][0],
                "这份笔记只有一轮练习，标题写 `## 🎯 练习题目`，不带序号：出现第二轮时，两轮按时间顺序"
                "改写成 `## 🎯 练习题目一`、`## 🎯 练习题目二`",
            )
    else:
        for position, (line_no, number, _title) in enumerate(groups, start=1):
            if number != position:
                add(
                    line_no,
                    f"同一份笔记有多轮练习时，每轮按时间顺序连续编号（第 {position} 轮应写作 "
                    f"`## 🎯 练习题目{cn_numeral(position)}`）：不缺号、不重号，也不留没编号的一轮",
                )

    attempts_by_group: dict[int, dict[str, list[int]]] = {}
    summaries_by_group: dict[int, list[int]] = {}
    for group_line, _number, _title in groups:
        stop = group_stop(group_line)
        attempts: dict[str, list[int]] = {label: [] for label in PROCESS_NOTE_ATTEMPTS}
        summaries: list[int] = []
        for line_no, title in h3:
            if not group_line < line_no < stop:
                continue
            if title == PROCESS_NOTE_SUMMARY:
                summaries.append(line_no)
                continue
            if title not in attempts:
                add(
                    line_no,
                    f"`### {title}` 不是练习题目下的子节：只有 `### ✍️ 第一次作答`、`### ✍️ 第二次作答` "
                    f"与这一轮的 `### 📝 练习小结`",
                )
                continue
            attempts[title].append(line_no)
        attempts_by_group[group_line] = attempts
        summaries_by_group[group_line] = summaries

    for line_no, title in h3:
        if not any(g < line_no < group_stop(g) for g, _number, _t in groups):
            add(
                line_no,
                f"`### {title}` 要写在某一轮 `## 🎯 练习题目` 之下：作答与小结都是那一轮的子节",
            )

    def body_after(line_no: int) -> list[str]:
        end = next((n for n in heading_lines if n > line_no), len(lines) + 1)
        return [lines[n - 1] for n in range(line_no + 1, end)]

    for group_line, _number, _title in groups:
        stop = group_stop(group_line)
        attempts = attempts_by_group[group_line]
        first, second = attempts["第一次作答"], attempts["第二次作答"]
        inner_h3 = [line_no for line_no, _t in h3 if group_line < line_no < stop]
        prompt_end = inner_h3[0] if inner_h3 else stop
        prompt_body = [(n, lines[n - 1]) for n in range(group_line + 1, prompt_end)]
        if not any(line.strip() for _n, line in prompt_body):
            add(
                group_line,
                "这一轮 `## 🎯 练习题目` 空着：题面（英文 prompt 加一行中文译文）写在作答小节之前",
            )
        elif not any(CJK_RE.search(line) for _n, line in prompt_body):
            add(
                prompt_body[0][0],
                "题干要带中文译文：英文 prompt 下面紧接一行中文翻译，读者才知道这道题在要求什么",
            )
        else:
            prompt_lines = [line.strip() for _n, line in prompt_body if line.strip()]
            if (len(prompt_lines) != 2 or CJK_RE.search(prompt_lines[0])
                    or not re.search("[a-zA-Z]", prompt_lines[0]) or not CJK_RE.search(prompt_lines[1])):
                add(group_line, "题面先写一段英文，紧跟一段中文译文")
        if not first:
            add(
                group_line,
                "这一轮 `## 🎯 练习题目` 下缺 `### ✍️ 第一次作答`：题面、第一次作答与讲解是一轮练习的最小单位",
            )
        for extra in first[1:]:
            add(extra, "一轮练习只有一次 `### ✍️ 第一次作答`")
        for extra in second[1:]:
            add(extra, "一轮练习只有一次 `### ✍️ 第二次作答`")
        if first and second and second[0] < first[0]:
            add(second[0], "`### ✍️ 第二次作答` 写在 `### ✍️ 第一次作答` 之后：先看讲解再重写")
        if first and not any(line.strip() for line in body_after(first[0])):
            add(first[0], "`### ✍️ 第一次作答` 是空的：第一次作答的原文要逐字保留，讲解挂在它下面")
        if second and not any(line.strip() for line in body_after(second[0])):
            add(second[0], "`### ✍️ 第二次作答` 是空的：第二次作答的原文与讲解挂在它下面")

        for attempt in first + second:
            answer = next((line.strip() for line in body_after(attempt) if line.strip()), "")
            if answer.startswith(("📌", "🔍", "💡", "✨", "🎨", "<!--", "|")):
                add(attempt, "讲解、范文和两稿对照表之前要保留作答原文")
        check_output_comparison_table(lines, second, stop, add)
        summaries = summaries_by_group[group_line]
        check_output_versions(lines, group_line, stop, second, summaries[0] if summaries else stop, add)
        if not summaries:
            add(
                group_line,
                "这一轮缺 `### 📝 练习小结`：每轮练习在自己的 `## 🎯 练习题目` 下用一节小结收尾，记这一轮讲过的点",
            )
            continue
        for extra in summaries[1:]:
            add(extra, "一轮练习只有一节 `### 📝 练习小结`")
        summary_line = summaries[0]
        if inner_h3 and inner_h3[-1] != summary_line:
            add(
                summary_line,
                "`### 📝 练习小结` 放在这一轮最后：`### ✍️ 第二次作答`（有的话）之后，收这一轮的尾",
            )
        summary_body = [(n, lines[n - 1]) for n in range(summary_line + 1, group_stop(summary_line))]
        if not any(line.strip() for _n, line in summary_body):
            add(summary_line, "`### 📝 练习小结` 不能空着：逐条列出这一轮讲过的点")
        elif not any(STRUCTURED_LINE_RE.match(line) for _n, line in summary_body):
            add(
                summary_body[0][0],
                "`### 📝 练习小结` 要逐条列出讲过的点（有序 / 无序列表），不能写成整段散文",
            )

    check_output_feedback_layout(lines, add)
    check_feedback_block_intro(lines, add)

    # Each link must be inside an explanation, never in a prompt, answer or model message.
    explain_regions = []
    start = None
    for n, line in enumerate(lines + ["## "], 1):
        if line.startswith(("#", "📌", "🔍", "💡", "✨", "🎨", "<summary>", "</details>", output.META)):
            if start is not None:
                explain_regions.append((start - 1, n))
                start = None
            if (line.startswith(("🔍 **错误讲解**", "💡 **可选润色**", "### 📝 练习小结"))
                    or line == f"<summary>{output.SUMMARY}</summary>"):
                start = n
    if "[[" in text:
        check_links(
            path,
            text,
            add,
            regions=tuple(explain_regions) or ((0, 0),),
            region_message=(
                "过程笔记的引用写在某一轮已经讲到这一处的讲解里（`🔍 **错误讲解**`、`💡 **可选润色**`、"
                "`参考版讲解`、`### 📝 练习小结`）：题面保持原样，英文作答与范文里不写链接"
            ),
            forbid_dated=False,
        )
    return issues


def check(path: Path) -> list[dict]:
    issues: list[dict] = []
    if path.name.lower() == "readme.md":
        # 目录说明文件不是轮次笔记，不参与模板校验
        return issues
    if is_process_note(path):
        return check_process_note(path)
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()

    def add(line_no: int, message: str) -> None:
        issues.append({"line": line_no, "message": message})

    for issue in check_filename(path):
        add(issue["line"], issue["message"])

    check_links(path, text, add)
    check_code_scope(add, lines)

    note_category = filename_category(path)

    # 1. 一级标题只允许日期区块：记录 ID 与知识点写在追踪表格里
    for i, line in enumerate(lines):
        if re.match(r"^# ", line) and not SECTION_RE.match(line):
            add(i + 1, "一级标题只能写成 `# <YYYY-MM-DD HH:MM> · <复习|练习|套题>`：讲解是文件顶部的 `## 讲解` 小节，不是轮次区块；记录 ID 与知识点写进追踪表格")

    # 1b. 标题必须带图标：日期区块补 🗓，固定标题用固定图标，菜单项小节按关键词映射取图标。
    #     写入器落盘时已补齐；这里拦的是手写、旧笔记或其他写入路径留下的空图标。
    for i, line in enumerate(lines):
        if line.startswith("### ") or not (line.startswith("# ") or line.startswith("## ")):
            continue
        fixed = ensure_heading_icon(line)
        if fixed != line:
            add(i + 1, f"标题缺少图标：应为 `{fixed.strip()}`（`--fix` 会自动补上）")

    # 2. 区块标题
    sections = [(i + 1, m.group(1), m.group(2), m.group(3)) for i, line in enumerate(lines) if (m := SECTION_RE.match(line))]
    # 讲解是文件级小节（一个知识点只有一份），因此允许「只有基础信息 + 讲解、还没有任何复习」的笔记
    head_end = sections[0][0] - 1 if sections else len(lines)
    head = lines[:head_end]
    explain_section = str(TEMPLATE["explain_section"])
    explain_heads = [
        k
        for k, l in enumerate(head)
        if SECTION2_RE.match(l) and heading_title(l) == explain_section
    ]
    if not sections and not explain_heads:
        add(1, "缺少轮次区块标题，格式为 `# <YYYY-MM-DD HH:MM> · <复习|练习|套题>`；首次讲解写 `## 讲解` 小节")

    # 2b. 区块标题不得重复，且必须按时间倒序排列（最新一轮在最前，旧区块依次排后）
    headings = [f"{date} {time} · {kind}" for _, date, time, kind in sections]
    # 排序只比较时间戳：同一分钟的两轮（复习后再练习）用不同 kind 是合法的，
    # 不能因为 `· 复习` / `· 练习` 的字符顺序被判成乱序。
    stamps = [f"{date} {time}" for _, date, time, _kind in sections]
    for index, heading in enumerate(headings):
        if headings.count(heading) > 1 and headings.index(heading) == index:
            add(sections[index][0], f"同一日期区块标题重复出现：`# {heading}`；一轮只能有一个区块")
    for index in range(len(stamps) - 1):
        if stamps[index] < stamps[index + 1]:
            add(
                sections[index + 1][0],
                "日期区块必须按时间倒序排列：最新一轮排在最前，旧区块依次排在后面",
            )

    # 2c. 同一天同一菜单项的习题小节：只有一份时不带序号，第二份起按时间升序 ` - 01`、` - 02`
    for (_date, _key), entries in day_menu_sections(lines).items():
        ordered = sorted(entries, key=lambda item: item[0])
        if len(ordered) == 1:
            if ordered[0][1] is not None:
                add(
                    ordered[0][2],
                    f"同一菜单项当天只有一份习题时不要加序号后缀：`## {ordered[0][3]}`",
                )
            continue
        for position, (_stamp, seq, line_no, base) in enumerate(ordered, start=1):
            expected = f"{base} - {position:02d}"
            if seq is None:
                add(
                    line_no,
                    f"同一天有 {len(ordered)} 份同名习题小节，标题必须带序号：`## {expected}`",
                )
            elif seq != position:
                add(
                    line_no,
                    f"同一天同名习题小节的序号按时间从 01 连续递增：这一份应为 `## {expected}`",
                )

    # 2c-bis. 区块内菜单项小节按落盘时间倒序（新的在前），与文件级「复习历史」索引顺序一致
    for _block_start, entries in block_section_order(lines):
        for prior, current in zip(entries, entries[1:]):
            prior_key = (prior[0], prior[1] or 0)
            current_key = (current[0], current[1] or 0)
            if prior_key < current_key:
                add(
                    current[2],
                    "日期区块内的习题小节必须按落盘时间倒序排列：最新一节排在最前，旧小节依次在后（与复习历史索引一致）",
                )
                break

    # 2c-ter. 正误对照一行只讲一个错点与一个改法：两个及以上 ✅ 会让错因归属不清
    for index, line in enumerate(lines):
        if line.lstrip().startswith("|"):
            continue
        if line.count("✅") >= 2:
            add(
                index + 1,
                "一行 `❌ → ✅` 只能给一个改法：同一错点的多个正确写法各起一行；"
                "错因写在 ❌ 那一侧，不要放在 ✅ 之后，也不要用 `／` 与错因串在同一行",
            )

    # 2d. 习题锚点与文件级小节的索引（由写入命令自动维护，手写会与真实小节漂移）
    entries = practice_entries(lines)
    seen_ids: dict[str, int] = {}
    for base, items in entries.items():
        for label, anchor_id, expected_id, line_no in items:
            if not anchor_id:
                add(
                    int(line_no),
                    "习题小节标题行右侧必须挂隐藏锚点 `<a id=\"practice-…\"></a>`"
                    "（由写入命令自动生成，不要手写）",
                )
            elif anchor_id != expected_id:
                add(
                    int(line_no) + 1,
                    f"锚点与所在区块 / 小节标题不匹配：应为 `{expected_id}`；"
                    "改标题或挪区块后由写入命令重建，不要手改",
                )
            else:
                seen_ids.setdefault(anchor_id, int(line_no))
    for anchor_id, line_no in seen_ids.items():
        if sum(1 for line in lines if f'id="{anchor_id}"' in line) > 1:
            add(line_no, f"隐藏锚点重复：`{anchor_id}`；每份习题小节只能有一个锚点")

    # 2d-补：每个习题小节在讲解区都要有同名文件级小节；没有讲解要点时小节内只挂复习历史索引
    head_section_keys = {
        section_key(match.group(1).strip())
        for line in head
        if (match := SECTION2_RE.match(line))
    }
    for key, items in entries.items():
        if key not in head_section_keys:
            add(
                int(items[0][3]),
                f"「{key}」已有习题小节，讲解区需要同名文件级小节；"
                "没有讲解要点时小节内只保留复习历史索引",
            )

    # 2e. `## 讲解` 下的复习历史目录：每个日期区块的 `## 本轮习题`
    rounds = round_entries(lines)
    for label, anchor_id, expected_id, line_no in rounds:
        if not anchor_id:
            add(line_no, f"`## {QUIZ_SECTION}` 标题行右侧必须有隐藏锚点 `<a id=\"{expected_id}\"></a>`")
        elif anchor_id != expected_id:
            add(line_no, f"`## {QUIZ_SECTION}` 的锚点应为 `{expected_id}`；改动区块时间后由写入命令重建")
    explain_head = next(
        (
            index
            for index, line in enumerate(head)
            if SECTION2_RE.match(line)
            and heading_title(line) == DEFAULT_EXPLAIN_SECTION
        ),
        None,
    )
    if explain_head is not None:
        block = index_block(
            head, explain_head + 1, start_marker=ROUND_INDEX_START, end_marker=ROUND_INDEX_END
        )
        expected_rounds = [(label, expected_id) for label, _a, expected_id, _l in rounds]
        if not expected_rounds:
            if block is not None:
                add(explain_head + 1, f"`## {DEFAULT_EXPLAIN_SECTION}` 还没有任何日期区块，不要保留复习目录")
        elif block is None:
            add(
                explain_head + 1,
                f"`## {DEFAULT_EXPLAIN_SECTION}` 的讲解内容之后必须写 `{INDEX_TITLE}` + "
                "`<!-- round-index -->` … `<!-- /round-index -->`，按时间倒序列出每个日期区块的 "
                "`## 本轮习题`（新的在前）（写入命令会自动生成）",
            )
        else:
            actual_rounds, start_line, end_line = block
            if start_line == 0 or head[start_line - 1].strip() != INDEX_TITLE:
                add(
                    start_line + 1,
                    f"复习目录前一行必须单独写 `{INDEX_TITLE}`（索引放在讲解内容之后）",
                )
            if end_line >= len(head) or head[end_line].strip() != ROUND_INDEX_END:
                add(explain_head + 1, "复习目录缺少结束标记 `<!-- /round-index -->`")
            elif not index_tail_is_clean(head, end_line):
                add(
                    explain_head + 1,
                    f"复习目录必须放在讲解内容之后（小节末尾）：索引块之后不要再写讲解正文",
                )
            elif actual_rounds != expected_rounds:
                add(
                    explain_head + 1,
                    "复习目录与真实日期区块不一致：应按时间倒序列出（新的在前）"
                    + "、".join(label for label, _ in expected_rounds)
                    + "；改动区块后由写入命令重建",
                )

    in_round = False
    for index, line in enumerate(lines):
        if SECTION_RE.match(line):
            in_round = True
            continue
        stripped = line.strip()
        if stripped == INDEX_START and in_round:
            add(index + 1, "索引块只写在文件级小节里，日期区块内不要写 `<!-- practice-index -->`")
        if in_round or not stripped.startswith("## "):
            continue
        title = SECTION2_RE.match(line)
        if not title:
            continue
        base = section_key(title.group(1).strip())
        if base in (QUIZ_SECTION, DEFAULT_EXPLAIN_SECTION, BASIC_SECTION):
            continue
        block = index_block(lines, index + 1)
        expected = [
            (label, expected_id)
            for label, _anchor, expected_id, _line in entries.get(section_key(base), [])
        ]
        if not expected:
            if block is not None:
                add(index + 1, f"`{base}` 还没有任何习题小节，不要保留索引块")
            continue
        if block is None:
            add(
                index + 1,
                f"`{base}` 已经有 {len(expected)} 份习题小节，讲解内容之后必须写 `{INDEX_TITLE}` + "
                "`<!-- practice-index -->` … `<!-- /practice-index -->` 索引（写入命令会自动生成）",
            )
            continue
        actual, start_line, end_line = block
        if start_line == 0 or lines[start_line - 1].strip() != INDEX_TITLE:
            add(
                start_line + 1,
                f"`{base}` 的索引前一行必须单独写 `{INDEX_TITLE}`（索引放在讲解内容之后）",
            )
        if end_line >= len(lines) or lines[end_line].strip() != INDEX_END:
            add(index + 1, "索引块缺少结束标记 `<!-- /practice-index -->`")
            continue
        if not index_tail_is_clean(lines, end_line):
            add(index + 1, f"索引块必须放在 `{base}` 讲解内容之后（小节末尾），索引后不要再写正文")
            continue
        if actual != expected:
            add(
                index + 1,
                "索引与真实习题小节不一致：应按时间倒序列出（新的在前）"
                + "、".join(label for label, _ in expected)
                + "；改内容后由写入命令重建索引",
            )
        for label, anchor_id in actual:
            if anchor_id not in seen_ids:
                add(index + 1, f"索引条目 `{label}` 指向不存在的锚点 `#{anchor_id}`")

    # 3. 旧的错误标题格式（把日期区块写成 `## 追踪` 或降成二级标题）
    for i, line in enumerate(lines):
        if re.match(r"^## 追踪\s*$", line):
            add(i + 1, "`## 追踪` 应为无表头表格，且必须位于日期区块内")

    # 4. 区块之间必须有 --- 分隔
    if len(sections) >= 2:
        for idx in range(len(sections) - 1):
            start_next = sections[idx + 1][0]
            gap = [l.strip() for l in lines[sections[idx][0] : start_next - 1]]
            if "---" not in gap:
                add(start_next, "两个日期区块之间必须有一行 `---` 分隔")

    # 5. 文件顶部的「## 基础信息」：整个文件唯一一份、用二级标题做导航、固定展示
    base_heads = [
        k
        for k, l in enumerate(head)
        if SECTION2_RE.match(l) and heading_title(l) == BASIC_SECTION
    ]
    other_heads = [
        k
        for k, l in enumerate(head)
        if SECTION2_RE.match(l) and k not in base_heads and k not in explain_heads
    ]
    h_table = next((k for k, l in enumerate(head) if l.strip().startswith("<table")), None)
    h_table_close = next((k for k, l in enumerate(head) if l.strip() == "</table>"), None)
    if not base_heads:
        add(1, f"文件顶部必须有 `## {BASIC_SECTION}` 标题与追踪表（整个文件唯一一份）：记录 ID、目标知识点、累计复习次数、下次复习、笔记生成时间、笔记更新时间都放在这里")
    elif len(base_heads) > 1:
        add(base_heads[1] + 1, f"`## {BASIC_SECTION}` 整个文件只能出现一次：基础信息与单次复习无关，不要每轮各写一份")
    else:
        h_base = base_heads[0]
        early_heads = [k for k in other_heads if k < h_base]
        if early_heads:
            add(
                early_heads[0] + 1,
                f"`## {BASIC_SECTION}` 之前不要写其它二级标题，文件从 `## {BASIC_SECTION}` 开始",
            )
        if any(
            l.strip().startswith("<details")
            for l in head[: explain_heads[0] if explain_heads else len(head)]
        ):
            add(h_base + 1, f"`## {BASIC_SECTION}` 固定展示，不要包进 `<details>` 折叠块")
        if h_table is None or h_table_close is None or h_table_close < h_table:
            add(h_base + 1, "`## 基础信息` 下缺少无表头追踪表：必须写成 `<table>` … `</table>`，每行 `<tr><td>字段</td><td>值</td></tr>`")
        elif h_table < h_base:
            add(h_table + 1, f"追踪表必须写在 `## {BASIC_SECTION}` 之后")
        else:
            inner = head[h_table + 1 : h_table_close]
            if any(l.strip() in ("<thead>", "</thead>") or "<th>" in l for l in inner):
                add(h_table + 1, "追踪表不允许表头：不要写 `<thead>` / `<th>`，也不要用 `| 字段 | 值 |`")
            if not any("<colgroup>" in l and f'width="{TEMPLATE["col_width"]}"' in l for l in inner):
                add(
                    h_table + 1,
                    f"表格必须固定紧凑列宽：紧跟 `<table …>` 写 `<colgroup><col width=\"{TEMPLATE['col_width']}\"><col></colgroup>",
                )
            basic_lines: list[tuple[int, str, str]] = []
            for offset, line in enumerate(inner):
                match = TABLE_ROW_RE.match(line.strip())
                if match:
                    basic_lines.append((h_table + offset + 2, match.group(1).strip(), match.group(2).strip()))
            basic_rows = [row for _, row, _value in basic_lines]
            if basic_rows != TEMPLATE["basic_rows"]:
                add(
                    h_table + 1,
                    "基础信息表行数与顺序必须与模板一致：" + " / ".join(str(row) for row in TEMPLATE["basic_rows"]),
                )
            basic = dict(zip(basic_rows, [value for _, _row, value in basic_lines]))
            basic_line = {row: line_no for line_no, row, _value in basic_lines}
            for line_no, row, value in basic_lines:
                if not value:
                    add(line_no, f"基础信息 `{row}` 的值不能为空；未知时写 `—`")
            record_id = basic.get("记录 ID / 试卷 ID", "")
            if record_id:
                if note_category in RECORD_CATEGORIES:
                    match = RECORD_ID_RE.match(record_id)
                    if not match:
                        add(
                            basic_line.get("记录 ID / 试卷 ID", h_table + 1),
                            f"`记录 ID / 试卷 ID` 必须写成 `<category>:<key>`：当前为 `{record_id}`",
                        )
                    else:
                        if match.group(1) != note_category:
                            add(
                                basic_line.get("记录 ID / 试卷 ID", h_table + 1),
                                f"记录 ID 的分类 `{match.group(1)}` 与文件名前缀 `{note_category}` 不一致",
                            )
                        if f"{note_category}-{match.group(2)}.md" != path.name:
                            add(
                                basic_line.get("记录 ID / 试卷 ID", h_table + 1),
                                f"记录 ID 与文件名不一致：`{record_id}` 应对应 `{note_category}-{match.group(2)}.md`，当前为 `{path.name}`",
                            )
                elif note_category != "paper" and not RECORD_ID_RE.match(record_id):
                    add(h_table + 1, f"`记录 ID / 试卷 ID` 格式无效：`{record_id}`")
            title_value = basic.get("目标知识点", "")
            if title_value in ("", "—"):
                add(basic_line.get("目标知识点", h_table + 1), "`目标知识点` 必须写记录的 title，不能是 `—`")
            if (
                note_category in IPA_HOST_CATEGORIES
                and title_value not in ("", "—")
                and IPA_TARGET_RE.search(title_value)
                and not TARGET_WORD_RE.search(IPA_TARGET_RE.sub(" ", title_value))
            ):
                add(
                    basic_line.get("目标知识点", h_table + 1),
                    f"`目标知识点` 只列了音标、没有承载它的英文词：读音点不单独成篇，"
                    f"词尾 -ed / -s 读哪一档这类词一级音值并入承载它的词或短语记录"
                    f"（判据见 english-teaching「记录本轮知识点」的「发音与读音不单独立记录」）；"
                    f"当前为 `{title_value}`",
                )
            review_count = basic.get("累计复习次数", "")
            if review_count and not REVIEW_COUNT_RE.match(review_count):
                add(basic_line.get("累计复习次数", h_table + 1), f"`累计复习次数` 只能是数字或 `—`：当前为 `{review_count}`")
            next_review = basic.get("下次复习", "")
            if next_review and not NEXT_REVIEW_RE.match(next_review):
                add(
                    basic_line.get("下次复习", h_table + 1),
                    f"`下次复习` 必须是 `YYYY-MM-DD HH:MM` 或 `—`：当前为 `{next_review}`",
                )
            generated_at = basic.get("笔记生成时间", "")
            updated_at = basic.get("笔记更新时间", "")
            if generated_at and not TIMESTAMP_RE.match(generated_at):
                add(
                    basic_line.get("笔记生成时间", h_table + 1),
                    f"`笔记生成时间` 必须是 `YYYY-MM-DD HH:MM`：当前为 `{generated_at}`",
                )
            if updated_at and not TIMESTAMP_RE.match(updated_at):
                add(
                    basic_line.get("笔记更新时间", h_table + 1),
                    f"`笔记更新时间` 必须是 `YYYY-MM-DD HH:MM`：当前为 `{updated_at}`",
                )
            if generated_at and updated_at and TIMESTAMP_RE.match(generated_at) and TIMESTAMP_RE.match(updated_at):
                if updated_at < generated_at:
                    add(
                        basic_line.get("笔记更新时间", h_table + 1),
                        f"`笔记更新时间` 不能早于 `笔记生成时间`：{updated_at} < {generated_at}",
                    )
            if updated_at and TIMESTAMP_RE.match(updated_at) and sections:
                newest_round = max(
                    f"{date} {time}" for _, date, time, _kind in sections
                )
                if updated_at < newest_round:
                    add(
                        basic_line.get("笔记更新时间", h_table + 1),
                        f"`笔记更新时间` 不能早于最后一个日期区块的时间：{updated_at} < {newest_round}；文件改动后必须更新该字段",
                    )

    # 5b. 文件级「## 讲解」：一个知识点只有一份，紧跟基础信息表、在所有日期区块之前，固定展示
    if len(explain_heads) > 1:
        add(explain_heads[1] + 1, f"`## {explain_section}` 一个文件只能有一份：一个知识点只有一次首次讲解，复习不再重复讲解")
    if explain_heads:
        h_explain = explain_heads[0]
        if h_table_close is not None and h_explain < h_table_close:
            add(h_explain + 1, f"`## {explain_section}` 必须写在基础信息表之后")
        explain_end = next(
            (
                k
                for k in range(h_explain + 1, len(head))
                if SECTION2_RE.match(head[k]) or head[k].startswith("# ")
            ),
            len(head),
        )
        explain_body = head[h_explain + 1 : explain_end]
        if any(l.strip().startswith("<details") for l in explain_body):
            add(h_explain + 1, f"`## {explain_section}` 固定展示，不要包进 `<details>` 折叠块")
        if any(TABLE_ROW_RE.match(line.strip()) and "讲解时间" in line for line in explain_body):
            add(h_explain + 1, f"`## {explain_section}` 不是轮次区块：不写 `讲解时间`、`分类 · 状态变化` 这类本轮追踪行")
        explain_required = str(
            TEMPLATE["explain_required"].get(note_category or "", "")
        )
        label_lines = []
        empty_labels = []
        for index, line in enumerate(explain_body):
            # 派生索引标题（`📜 **复习历史**：`）不是讲解栏目标签，不参与栏目核对
            if line.strip() == INDEX_TITLE:
                continue
            # 栏目标签允许带行首 emoji（`📌 **核心含义**：`），比对前先剥掉
            match = re.match(r"^\*\*([^*]+)\*\*：\s*(.*)$", strip_leading_emoji(line.strip()))
            if not match:
                continue
            label_lines.append(match.group(1))
            if match.group(2).strip():
                continue
            following = next(
                (item.strip() for item in explain_body[index + 1 :] if item.strip()),
                "",
            )
            if not (
                STRUCTURED_LINE_RE.match(following)
                or following.startswith("<table")
                or following.startswith("|")
            ):
                empty_labels.append(match.group(1))
        structured = [
            line
            for line in explain_body
            if STRUCTURED_LINE_RE.match(line.strip())
            or line.strip().startswith("<table")
            or line.strip().startswith("|")
        ]
        if empty_labels:
            add(h_explain + 1, "讲解的小标题不能只写标签：`" + "`/`".join(empty_labels) + "` 后面必须写出内容")
        if len(label_lines) < 2:
            add(
                h_explain + 1,
                f"`## {explain_section}` 至少要有两栏 `**<栏目>**：` 分组（栏目按本记录的分类自选），当前只有 {len(label_lines)} 个",
            )
        if explain_required and explain_required not in label_lines:
            add(
                h_explain + 1,
                f"讲解必须聚焦本记录的分类 `{note_category}`：至少写一栏 `**{explain_required}**：`；其余栏目按分类自选，不必凑齐固定八项",
            )
        if not structured:
            add(h_explain + 1, "讲解必须拆成有序列表、无序列表或表格逐条记录：不要把多条结论揉成一整段文字")
        check_inline_demo_glosses(add, h_explain + 1, explain_body)
        # 标签行内直接写一句话（如 `**英文原文**：You are what you eat.`）也算有内容；
        # 只有标签后留空、内容放到下一行时才要求下面必须是列表或表格
        label_positions = [
            (index, match.group(1), match.group(2).strip())
            for index, line in enumerate(explain_body)
            if line.strip() != INDEX_TITLE
            and (match := re.match(r"^\*\*([^*]+)\*\*：\s*(.*)$", strip_leading_emoji(line.strip())))
        ]
        for position, (index, label, inline) in enumerate(label_positions):
            if inline:
                continue
            following_end = (
                label_positions[position + 1][0]
                if position + 1 < len(label_positions)
                else len(explain_body)
            )
            segment = explain_body[index + 1 : following_end]
            if not any(
                STRUCTURED_LINE_RE.match(item.strip())
                or item.strip().startswith("<table")
                or item.strip().startswith("|")
                for item in segment
            ):
                add(
                    h_explain + 1 + index + 1,
                    f"讲解小标题 `{label}` 下至少写一条列表项或表格行：讲解要点一条一行，不要只留小标题",
                )

    # 编号条目直接顶格写：`- 1.` / `* 1.` / `- 1)` 都会被 Markdown 解析成无序列表里再套一层有序列表
    for number, line in enumerate(lines, start=1):
        if re.match(r"^\s*[-*+] \d+[.)] ", line):
            add(
                number,
                "编号条目不要写成 `- 1.` / `* 1.` / `- 1)`：Markdown 会把编号解析成无序列表内嵌的有序列表；编号直接顶格写 `1.`",
            )

    # 5c. 文件级菜单讲解小节：讲解要点、场景对话/小故事原文统一放在「## 讲解」之后、所有日期区块之前
    if explain_heads:
        pre_explain = [k for k in other_heads if k < explain_heads[0]]
        if pre_explain:
            add(pre_explain[0] + 1, "文件级菜单讲解小节必须写在 `## 讲解` 之后：讲解在前，菜单讲解在后")
        menu_heads = [k for k in other_heads if k > explain_heads[0]]
        # 讲解区小节顺序固定，不随选择先后漂移：讲解型 → 场景对话 → 小故事，同档保持首次写入先后
        for prior, current in zip(menu_heads, menu_heads[1:]):
            if section_order_rank(heading_title(head[current])) < section_order_rank(
                heading_title(head[prior])
            ):
                add(
                    current + 1,
                    "讲解区小节顺序固定：讲解型小节（讲解要点 / 对比 / 词汇搭配 …）→ 场景对话 → "
                    "小故事；同一档内保持首次写入的先后（`--fix` 会自动排好）",
                )
                break
        seen_titles: dict[str, int] = {}
        for k in menu_heads:
            title = heading_title(head[k])
            if title in seen_titles:
                add(
                    k + 1,
                    f"讲解区出现了两个同名小节「{title}」：同一菜单项的原文只留一节。"
                    "重复写入的整节删掉；场景对话 / 小故事再补一段时用 `append-explain-part` "
                    "追加到既有小节，不要另起一节同名小节",
                )
            else:
                seen_titles[title] = k
            span_end = next(
                (j for j in range(k + 1, len(head)) if SECTION2_RE.match(head[j])), len(head)
            )
            validate_menu_section(
                add, k + 1, title, "\n".join(head[k:span_end]), in_round_block=False
            )
    elif other_heads:
        add(other_heads[0] + 1, "文件级菜单讲解小节必须写在 `## 讲解` 之后：先写讲解再写菜单讲解")

    # 6. 每个区块的内部结构：二级标题分组（## 本轮习题 + 每个菜单项各一组）
    for idx, (start, date, time, kind) in enumerate(sections):
        end = sections[idx + 1][0] - 1 if idx + 1 < len(sections) else len(lines)
        body = lines[start:end]

        legacy_heading = next(
            (
                k
                for k, l in enumerate(body)
                if SECTION2_RE.match(l)
                and heading_title(l) in ("追踪", "追踪信息", ROUND_SECTION, BASIC_SECTION)
            ),
            None,
        )
        if legacy_heading is not None:
            add(
                start + legacy_heading + 1,
                "本轮信息不加小标题：表格直接写在 `## 本轮习题` 之下；基础信息只在文件顶部写一次",
            )

        group_heads = [k for k, l in enumerate(body) if SECTION2_RE.match(l)]

        for k in range(0, group_heads[0] if group_heads else len(body)):
            stripped = body[k].strip()
            if not stripped:
                continue
            if stripped.startswith("<details"):
                add(
                    start + k + 1,
                    "本轮信息表固定展示，不要包进 `<details>` 折叠块；表格写进 `## 本轮习题` 之下",
                )
            elif (
                stripped.startswith("<table")
                or TABLE_ROW_RE.match(stripped)
                or stripped == "</table>"
            ):
                add(
                    start + k + 1,
                    "轮次信息表必须写在 `## 本轮习题` 之下、第一题之前：日期标题后不要再直接放表格",
                )
            else:
                add(
                    start + k + 1,
                    f"日期标题下先写本轮题组标题（`## {QUIZ_SECTION}` 或带菜单项标题的题组小节）：不要把内容挂在日期标题与这一节之间",
                )
            break

        # 本轮信息表写在 `## 本轮习题` 之下；带习题的菜单项小节各带一张三行表
        groups: list[tuple[int, str, int]] = []
        for gidx, k in enumerate(group_heads):
            title = heading_title(body[k])
            g_end = group_heads[gidx + 1] if gidx + 1 < len(group_heads) else len(body)
            groups.append((k, title, g_end))

        quiz_index = next(
            (i for i, (_, title, _) in enumerate(groups) if title == QUIZ_SECTION), None
        )
        if quiz_index is None:
            if not group_heads:  # 一个二级标题都没有时只报一次，避免重复提示
                add(start, "区块内缺少题组：既没有 `## 本轮习题`，也没有任何带标题的题组小节")
        elif quiz_index != 0:
            add(
                start + groups[quiz_index][0] + 1,
                f"`## {QUIZ_SECTION}` 必须是区块内第一个二级标题：日期标题下先写这一节，本轮信息表放在它的标题之下",
            )

        quiz_tracking: dict[str, str] = {}
        menu_trackings: dict[str, dict[str, str]] = {}
        # 轮次信息表挂在区块的第一组上：题目没有菜单项标题时用 `## 本轮习题` 兜底，
        # 题目本身带菜单项标题（如「练习「…」的关键语法结构」）时就直接挂在该标题下。
        round_group = (
            QUIZ_SECTION if quiz_index is not None else (groups[0][1] if groups else "")
        )
        for g_start, g_title, g_end in groups:
            row_line = start + g_start + 1
            if g_title == round_group:
                quiz_tracking, quiz_row_lines = validate_section_table(
                    add,
                    body,
                    start,
                    g_start,
                    g_end,
                    g_title,
                    expected_round_rows(kind),
                    required=True,
                    optional_rows=(STATUS_ROW,),
                )
                stamp_text = f"{date} {time}"
                generated_at = quiz_tracking.get("生成时间", "")
                if generated_at and not TIMESTAMP_RE.match(generated_at):
                    add(
                        quiz_row_lines.get("生成时间", row_line),
                        f"`生成时间` 必须写成 `YYYY-MM-DD HH:MM`：当前为 `{generated_at}`",
                    )
                elif generated_at and TIMESTAMP_RE.match(generated_at):
                    # 生成时间是小节真正落盘的时刻，可以晚于本轮开始时间，
                    # 但不能早于它——那说明这一行是从别处抄来的。
                    if generated_at < stamp_text:
                        add(
                            quiz_row_lines.get("生成时间", row_line),
                            f"`生成时间` 不得早于轮次标题时间 `{stamp_text}`：当前为 `{generated_at}`",
                        )
                transition = quiz_tracking.get(STATUS_ROW, "")
                if transition:
                    transition_match = TRANSITION_RE.match(transition)
                    if not transition_match:
                        add(
                            quiz_row_lines.get(STATUS_ROW, row_line),
                            "`分类 · 状态变化` 只写真实迁移，格式必须是 `<category> · <旧状态> → <新状态>`："
                            f"当前为 `{transition}`；没有改变记录状态时整行不写",
                        )
                    elif transition_match.group("from") == transition_match.group("to"):
                        add(
                            quiz_row_lines.get(STATUS_ROW, row_line),
                            f"`分类 · 状态变化` 的两端不能相同（`{transition}`）："
                            "状态没有变化的轮次整行不写，这一行只在真的改了状态时才出现",
                        )
                score = quiz_tracking.get("本轮得分", "")
                if score and not SCORE_RE.match(score):
                    add(
                        quiz_row_lines.get("本轮得分", row_line),
                        f"`本轮得分` 只能是 `x / 10`、`xxx / 710（无听力模拟折算分）` 或 `—`：当前为 `{score}`",
                    )
                counts_value = quiz_tracking.get("题量与错题数", "")
                if counts_value and not COUNTS_RE.match(counts_value):
                    add(
                        quiz_row_lines.get("题量与错题数", row_line),
                        "`题量与错题数` 必须写成 `N 题 / M 处错误`（有未作答时补 `（另有 K 题未作答）`）："
                        f"当前为 `{counts_value}`",
                    )
                subjective = quiz_tracking.get("主观题得分", "")
                if subjective and not SUBJECTIVE_RE.match(subjective):
                    add(
                        quiz_row_lines.get("主观题得分", row_line),
                        f"`主观题得分` 必须是 `写作 x/15 · 翻译 x/15` 或 `—`：当前为 `{subjective}`",
                    )
            else:
                tracking, tracking_rows = validate_section_table(
                    add, body, start, g_start, g_end, g_title, list(MENU_ROWS), required=False
                )
                if tracking.get(STATUS_ROW):
                    add(
                        tracking_rows.get(STATUS_ROW, row_line),
                        f"`{STATUS_ROW}` 只属于本轮表：菜单项小节只记这一节自己的得分与题量，"
                        "状态变化已经在轮次表里写过一次了",
                    )
                if not tracking:
                    continue
                menu_trackings[g_title] = tracking
                section_stamp = tracking.get("生成时间", "")
                if section_stamp and not TIMESTAMP_RE.match(section_stamp):
                    add(
                        tracking_rows.get("生成时间", row_line),
                        f"`生成时间` 必须写成 `YYYY-MM-DD HH:MM`：当前为 `{section_stamp}`",
                    )
                score = tracking.get("本轮得分", "")
                if score and not SCORE_RE.match(score):
                    add(
                        tracking_rows.get("本轮得分", row_line),
                        f"`本轮得分` 只能是 `x / 10`、`xxx / 710（无听力模拟折算分）` 或 `—`：当前为 `{score}`",
                    )
                counts_value = tracking.get("题量与错题数", "")
                if counts_value and not COUNTS_RE.match(counts_value):
                    add(
                        tracking_rows.get("题量与错题数", row_line),
                        "`题量与错题数` 必须写成 `N 题 / M 处错误`（有未作答时补 `（另有 K 题未作答）`）："
                        f"当前为 `{counts_value}`",
                    )

        for line_off, line in enumerate(body):
            if line.strip().startswith("| 字段 |"):
                add(start + line_off + 1, "追踪信息不再使用 Markdown 表头行，改用无表头 HTML 表格")

        # 旧写法：菜单项仍写成三级标题
        for k, line in enumerate(body):
            if MENU_ITEM_RE.match(line) and not QUESTION_RE.match(line):
                add(
                    start + k,
                    "菜单项标题必须与 `## 本轮习题` 同级：写成 `## <选项原文>`，其下再按 `### <n>. <题型>` 记录练习",
                )

        for gidx, (g_start, g_title, g_end) in enumerate(groups):
            if gidx == 0 or g_title == QUIZ_SECTION:
                continue
            line_no = start + g_start
            # 标题可以带行首图标做分区标识（`## 🎭 …`）：只在剥掉图标后的正文上查编号 / 前缀
            plain_title = strip_leading_emoji(g_title)
            if plain_title in (QUIZ_SECTION, DEFAULT_EXPLAIN_SECTION, BASIC_SECTION):
                # 固定标题不是菜单项小节：标题里带不带图标都归固定标题处理，不再按菜单小节校验
                continue
            if plain_title in ("", "—"):
                add(line_no, "菜单项必须写出用户实际选中的选项原文")
            elif plain_title == "菜单与讲解":
                add(line_no, "不允许出现非模板二级标题：`## 菜单与讲解`；菜单项标题直接写选项原文")
            elif LEGACY_MENU_ITEM_RE.match(plain_title):
                add(line_no, "菜单标题直接写选项原文：不要加编号，也不要写 `菜单：` 前缀")
            elif plain_title in QUESTION_TYPES:
                add(line_no, f"题目必须写成 `### <n>. <题型>`：`{g_title}` 缺少题号")
            if quiz_index is not None and gidx < quiz_index:
                add(line_no, "菜单项必须放在 `## 本轮习题` 之后：某道习题出现在菜单项之后")

            section_text = "\n".join(body[g_start:g_end])
            validate_menu_section(add, line_no, g_title, section_text, in_round_block=True)

        if not any(QUESTION_RE.match(line) for line in body):
            if kind == "练习":
                add(start, "练习区块必须有题目：在本轮题组小节里至少写一道 `### <n>. <题型>`")
            else:
                add(start, "区块内必须有题目：本轮实际作答的题组至少写一道 `### <n>. <题型>`")

        # 7. 逐组、逐题校验（每组题号都从 1 开始，练习与主习题共用同一套模板）
        for g_start, g_title, g_end in groups:
            q_all = [g_start + k for k, line in enumerate(body[g_start:g_end]) if QUESTION_RE.match(line)]
            errors_count = 0
            unanswered_count = 0
            if not q_all:
                # `## 本轮习题` 用来兜住没有菜单项标题的题组，它必须承载本轮实际做过的题目；
                # 题目自带菜单项标题时该轮不写 `## 本轮习题`，题组直接落在那个标题之下。
                if g_title == QUIZ_SECTION:
                    add(start, "`## 本轮习题` 内没有任何 `### <n>. <题型>` 题目")
                continue
            for order, q_pos in enumerate(q_all, start=1):
                number = int(QUESTION_RE.match(body[q_pos]).group(1))
                qtype = QUESTION_RE.match(body[q_pos]).group(2)
                if number != order:
                    add(start + q_pos + 1, f"题号必须从 1 连续递增，当前第 {order} 题的编号是 {number}")
                if qtype not in QUESTION_TYPES:
                    add(start + q_pos + 1, f"题型必须是固定集合之一：{' / '.join(QUESTION_TYPES)}；当前为 `{qtype}`")

            knowledge_by_number: dict[int, bool] = {}
            for qi, q_pos in enumerate(q_all):
                block = body[q_pos : (q_all[qi + 1] if qi + 1 < len(q_all) else g_end)]
                base_line = start + q_pos
                question_number = int(QUESTION_RE.match(body[q_pos]).group(1))

                fields = [m.group(1) for line in block if (m := FIELD_RE.match(line))]
                if fields[:3] != ["题目", "我的答案", "判定"]:
                    add(base_line, "每道题必须依次包含 `**题目**：`、`**我的答案**：`、`**判定**：` 三个字段")

                # 字段值允许跨多行：答案标签行留空、内容写成下方列表项时，把后续列表行收进答案字段；
                # 题干与判定仍只取标签行，折叠块开始后不再并入任何字段。
                field_values: dict[str, list[str]] = {}
                current_field: str | None = None
                for line in block:
                    match = re.match(r"^\*\*(题目|我的答案|判定)\*\*：\s*(.*)$", line)
                    if match:
                        current_field = match.group(1)
                        field_values.setdefault(current_field, []).append(match.group(2).strip())
                    elif line.strip() == "<details>":
                        current_field = None
                    elif current_field == "我的答案" and line.strip():
                        field_values[current_field].append(line.strip())
                question_text = " ".join(field_values.get("题目", []))
                answer_text = " ".join(field_values.get("我的答案", []))
                # 题干区（`**题目**：` 之后、`**我的答案**：` 之前）里的选项必须是列表项；
                # 裸 `A. …` 相邻行会被 Markdown 合并成一段，渲染堆在一行。
                in_stem = False
                in_answer = False
                answer_lines: list[str] = []
                for line in block:
                    field_match = FIELD_RE.match(line)
                    if field_match:
                        in_stem = field_match.group(1) == "题目"
                        in_answer = field_match.group(1) == "我的答案"
                        if in_answer:
                            answer_lines.append(line)
                        continue
                    if in_stem:
                        if BARE_CHOICE_RE.match(line):
                            add(
                                base_line,
                                "选择题选项必须逐条写成列表项（`- A. …`），裸写 `A. …` 会被渲染挤成一行",
                            )
                        if CIRCLED_LINE_RE.match(line):
                            add(
                                base_line,
                                "题干区不得混入用户答案：带 ①②③ 编号的答案句只写进 `**我的答案**`",
                            )
                    elif in_answer and line.strip():
                        answer_lines.append(line)
                # 一题多句 / 多小题答案：带序号的条目必须逐条写成列表项；裸换行是软换行，
                # 渲染后会并成同一段。至少两条枚举条目才要求列表化，单条答案不受影响。
                enum_answer_lines = [line for line in answer_lines if ANSWER_ENUM_RE.match(line)]
                if len(enum_answer_lines) >= 2:
                    for line in answer_lines:
                        if ANSWER_ENUM_RE.match(line) and not LIST_ITEM_RE.match(line):
                            add(
                                base_line,
                                "多句 / 多小题答案必须逐条写成列表项（`- ① …`），一条一行；裸换行渲染后会并成一段",
                            )
                if not question_text:
                    add(base_line, "`**题目**：` 必须写出完整题干，不能为空")
                if not answer_text:
                    add(base_line, "`**我的答案**：` 必须写出用户实际答案（未作答也要写明，如“不会”），不能为空")
                elif NUMBER_PREFIX_RE.match(answer_text):
                    add(base_line, "`**我的答案**：` 只写答案本身，去掉题号前缀与列表标记（例如 `1. B` 记为 `B`）")

                verdict_line = next((l for l in block if VERDICT_RE.match(l)), None)
                mark = ""
                verdict_text = ""
                if verdict_line is None:
                    add(base_line, "`**判定**：` 必须以 ✅ / ⚠️ / ❌ 之一开头")
                else:
                    mark = VERDICT_RE.match(verdict_line).group(2)
                    verdict_text = VERDICT_RE.match(verdict_line).group(3)
                    if mark not in ("✅", "⚠️", "❌"):
                        add(base_line, "判定标记只能是 ✅ / ⚠️ / ❌")

                details_open = sum(1 for l in block if l.strip() == "<details>")
                details_close = sum(1 for l in block if l.strip() == "</details>")
                if details_open != details_close:
                    add(base_line, "`<details>` 与 `</details>` 数量必须一致")

                blocks: list[list[str]] = []
                current: list[str] | None = None
                for line in block:
                    if line.strip() == "<details>":
                        current = []
                    elif line.strip() == "</details>" and current is not None:
                        blocks.append(current)
                        current = None
                    elif current is not None:
                        current.append(line)

                def block_summary(detail_block: list[str]) -> str:
                    for line in detail_block:
                        stripped = line.strip()
                        if stripped.startswith("<summary>"):
                            return stripped[len("<summary>") : -len("</summary>")].strip()
                    return ""

                summaries = [block_summary(detail_block) for detail_block in blocks]
                knowledge_summary = str(TEMPLATE["knowledge_summary"])
                error_summary = str(TEMPLATE["error_summary"])

                reference_line = next(
                    (line.strip() for line in block if KNOWLEDGE_REF_RE.match(line.strip())),
                    None,
                )
                merged_ref = (
                    int(KNOWLEDGE_REF_RE.match(reference_line).group(1))
                    if reference_line
                    else None
                )
                if not blocks:
                    if note_category == "paper" and merged_ref is not None:
                        if not (1 <= merged_ref < question_number) or not knowledge_by_number.get(merged_ref):
                            add(
                                base_line,
                                f"`**知识点**：同第 {merged_ref} 题` 必须指向本节内更早、且已写 `{knowledge_summary}` 的题目",
                            )
                    else:
                        add(
                            base_line,
                            f"每道题都必须有 `{knowledge_summary}` 折叠块，答对的题也要写；"
                            f"套题可按 Passage/Part 合并讲解，写成 `**知识点**：同第 <n> 题`",
                        )
                elif merged_ref is not None:
                    add(base_line, "已经写了折叠块时不要再写 `**知识点**：同第 <n> 题`")
                elif summaries[0] != knowledge_summary:
                    add(base_line, f"每题第一个折叠块必须是 `{knowledge_summary}`，当前为 `{summaries[0]}`")
                if summaries.count(knowledge_summary) > 1:
                    add(base_line, f"`{knowledge_summary}` 每题只能有一个")
                knowledge_by_number[question_number] = bool(blocks) and summaries[0] == knowledge_summary

                is_unanswered = any(word in verdict_text for word in UNANSWERED_WORDS)
                error_blocks = [summary for summary in summaries[1:] if summary != knowledge_summary]
                if is_unanswered:
                    unanswered_count += 1
                else:
                    errors_count += len(error_blocks)
                chinese_mark = {"✅": "完全正确", "⚠️": "⚠️", "❌": "❌"}.get(mark, mark)
                if mark == "✅" and error_blocks:
                    add(base_line, f"完全正确的题只写 `{knowledge_summary}`，不写 `{error_summary}`")
                elif mark in ("⚠️", "❌"):
                    if not error_blocks:
                        add(base_line, f"判定为 {chinese_mark} 的题必须再写 `{error_summary}` 折叠块")
                    elif len(error_blocks) == 1:
                        if error_blocks[0] != error_summary:
                            add(base_line, f"单个错误折叠块 summary 必须固定为 `{error_summary}`，当前为 `{error_blocks[0]}`")
                    elif len(error_blocks) > 1:
                        for i, summary in enumerate(error_blocks, start=1):
                            if summary != f"{error_summary} {i}":
                                add(
                                    base_line,
                                    f"同一题有多处错误时，summary 必须按顺序写成 `{error_summary} 1`、`2`…，当前第 {i} 个为 `{summary}`",
                                )

                knowledge_labels = list(TEMPLATE["knowledge_labels"])
                error_labels = list(TEMPLATE["unanswered_labels"]) if is_unanswered else list(TEMPLATE["error_labels"])
                for detail_block in blocks:
                    summary = block_summary(detail_block)
                    if summary == knowledge_summary:
                        expected_labels = knowledge_labels
                        hint = "知识点讲解步骤标签必须为："
                    elif is_unanswered:
                        expected_labels = error_labels
                        hint = "未作答/未完成题的步骤标签必须为："
                    else:
                        expected_labels = error_labels
                        hint = "错题讲解步骤标签必须与模板一致："
                    steps: list[dict] = []
                    for line in detail_block:
                        step_match = DETAIL_ITEM_RE.match(line)
                        if step_match:
                            steps.append({"match": step_match, "sub_items": []})
                        elif steps and LIST_ITEM_RE.match(line):
                            steps[-1]["sub_items"].append(line)
                    items = [s["match"] for s in steps]
                    labels = [m.group(1) for m in items]
                    empty_labels = [
                        m.group(1)
                        for s in steps
                        for m in [s["match"]]
                        if not m.group(2).strip() and not s["sub_items"]
                    ]
                    if empty_labels:
                        add(
                            base_line,
                            "讲解折叠块的步骤不能只写标签：`" + "`/`".join(empty_labels) + "` 后面必须写出内容",
                        )
                    for step in steps:
                        step_match = step["match"]
                        step_label = step_match.group(1)
                        inline_text = step_match.group(2).strip()
                        if step_label in EXAMPLE_STEP_LABELS and CHAINED_EXAMPLE_RE.search(inline_text):
                            add(
                                base_line,
                                f"`{step_label}` 里多条例句必须逐条写成缩进子项（`  - …`），"
                                "不要用 `／`、`/` 或 `；` 同行串接",
                            )
                        if step_label in POINT_STEP_LABELS and "；" in inline_text:
                            add(
                                base_line,
                                f"`{step_label}` 一行串了多个独立要点：每条要点拆成两个空格缩进的子项（`  - …`），"
                                "一条一点，不要用 `；` 同行串接",
                            )
                        if step_label in POINT_STEP_LABELS and inline_text and step["sub_items"]:
                            add(
                                base_line,
                                f"`{step_label}` 不要把第一条要点留在标签行、其余写成缩进子项："
                                "多个要点时标签行留空，每条要点都写成两个空格缩进的子项（`  - …`）；"
                                "只有一条要点时才写在标签行上",
                            )
                        if step_label == "举一反三":
                            if inline_text:
                                add(
                                    base_line,
                                    "`举一反三` 的例句全部写成两个空格缩进的子项（`  - …`），标签行留空，"
                                    "不要把例句跟在标签同行",
                                )
                            demo_count = len(step["sub_items"])
                            if demo_count < MIN_DEMO_COUNT:
                                add(
                                    base_line,
                                    f"`举一反三` 至少给出 {MIN_DEMO_COUNT} 条换场景例句，逐条写成缩进子项（`  - …`），"
                                    "一句一行",
                                )
                        if step_label == "正确表达" and step["sub_items"]:
                            add(
                                base_line,
                                "`正确表达` 只放本题纠正后的代表句；额外换场景例句放到同级 `举一反三` 步骤，"
                                "不要缩进挂在 `正确表达` 下面",
                            )
                    if len(steps) != len(expected_labels):
                        add(
                            base_line,
                            f"讲解折叠块必须严格为 {len(expected_labels)} 个无序列表步骤",
                        )
                    if labels != expected_labels:
                        add(base_line, hint + " / ".join(str(label) for label in expected_labels))

            group_tracking = (
                quiz_tracking if g_title == round_group else menu_trackings.get(g_title, {})
            )
            counts_value = group_tracking.get("题量与错题数", "")
            if counts_value:
                scope = "本轮" if g_title == round_group else "本小节"
                counts_match = COUNTS_RE.match(counts_value)
                if counts_match:
                    declared_total = int(counts_match.group("total"))
                    declared_errors = int(counts_match.group("errors"))
                    declared_unanswered = int(counts_match.group("unanswered") or 0)
                    if declared_total != len(q_all):
                        add(
                            start,
                            f"`题量与错题数` 的题量写成 {declared_total}，{scope}实际 {len(q_all)} 题",
                        )
                    if declared_errors != errors_count:
                        add(
                            start,
                            f"`题量与错题数` 的错误数写成 {declared_errors}，{scope}实际写出 {errors_count} 个 `{TEMPLATE['error_summary']}` 块（不含未作答）",
                        )
                    if declared_unanswered != unanswered_count:
                        add(
                            start,
                            f"`题量与错题数` 的未作答数写成 {declared_unanswered}，{scope}实际 {unanswered_count} 题未作答",
                        )

        # 8. 渲染合并检查
        for k, line in enumerate(body):
            if MERGED_CHOICES_RE.search(line):
                add(start + k + 1, "选择题选项必须在同一行只放一个（用 `- A. …` 列表项），不得挤在一行")
            if MERGED_SUBITEMS_RE.search(line):
                add(start + k + 1, "多小题的 (a)/(b) 必须逐条写成列表项，不得挤在一行")

    return issues


def repo_root() -> Path:
    """仓库根：与写入器共用同一套 sentinel 解析。"""
    return find_repo_root(Path(__file__))


def record_ids(root: Path) -> list[str]:
    """Every canonical record id, read straight from the record store's JSON files."""
    return list(_record_ids(_store_signature(root), str(root)))


def _store_signature(root: Path) -> tuple[tuple[str, int, int], ...]:
    """记录库的指纹：一次 `check --all` 里每篇笔记都要查断链，缓存靠它判断记录库有没有改过。"""
    signature: list[tuple[str, int, int]] = []
    for folder in ("learning-records", "mastered-learning-records"):
        directory = root / folder
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.json")):
            try:
                stat = path.stat()
            except OSError:
                continue
            signature.append((str(path), stat.st_mtime_ns, stat.st_size))
    return tuple(signature)


@lru_cache(maxsize=8)
def _record_ids(signature: tuple[tuple[str, int, int], ...], root: str) -> tuple[str, ...]:
    """`record_ids` 的缓存版本：整库 JSON 只解析一次，记录库一改指纹就换掉旧缓存。"""
    ids: list[str] = []
    for folder in ("learning-records", "mastered-learning-records"):
        directory = Path(root) / folder
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            records = data.get("records", []) if isinstance(data, dict) else data
            if isinstance(records, dict):
                # 记录库把记录存成 id → 记录 的映射，键就是稳定 id
                ids.extend(str(key) for key in records)
                continue
            if not isinstance(records, list):
                continue
            for record in records:
                if isinstance(record, dict) and record.get("id"):
                    ids.append(str(record["id"]))
    return tuple(ids)


def missing_notes(root: Path) -> list[str]:
    """Records with no note file yet: notes are written on demand, so this is a report, not an error."""
    notes_dir = root / NOTE_DIR_NAME
    missing: list[str] = []
    for identifier in dict.fromkeys(record_ids(root)):
        # 分类目录里的正常位置、归档目录，加上尚未迁移的旧式平铺位置，任一处存在就算有笔记
        if note_file_present(notes_dir, identifier):
            continue
        missing.append(identifier)
    return missing


def missing_notes_sample(absent: list[str], limit: int = 50) -> list[str]:
    """按分类轮流取样：`errors` 占多数时，光按字母序截断会让其他分类一条都看不到。"""
    buckets: dict[str, list[str]] = {}
    for identifier in absent:
        buckets.setdefault(identifier.partition(":")[0], []).append(identifier)
    sample: list[str] = []
    while len(sample) < limit and any(buckets.values()):
        for category in sorted(buckets):
            if len(sample) >= limit:
                break
            if buckets[category]:
                sample.append(buckets[category].pop(0))
    return sample


def missing_notes_report(root: Path) -> dict[str, Any]:
    """`missing_notes` payload for `--all`: a report, never a validation error."""
    absent = missing_notes(root)
    by_category: dict[str, int] = {}
    for identifier in absent:
        category = identifier.partition(":")[0]
        by_category[category] = by_category.get(category, 0) + 1
    return {
        "count": len(absent),
        "by_category": dict(sorted(by_category.items())),
        "records": missing_notes_sample(absent),
        "truncated": len(absent) > 50,
        "note": "笔记按需生成：这些记录还没有笔记文件，不构成校验错误；records 按分类轮流取样，最多 50 条",
    }


# ---------------------------------------------------------------------------
# 跨笔记引用：`[[<category>:<key>|<原文>]]`
# ---------------------------------------------------------------------------

# 双链是「记录 ID + `|` + 原文提法」：`[[phrases:go-off|go off]]`，渲染出来读者看到的是 `|` 后面那截，
# 所以只写 ID 不行——那样正文里会露出一串 `phrases:go-off`。表格单元格里的分隔符写作 `\|`，否则会截断单元格。
# ID 段仍是分类 + `:` + key，字符集与记录仓库一致；比这个宽（带路径、带空格）的写法渲染层拆不开。
LINK_RE = re.compile(r"\[\[([^\[\]\n]*)\]\]")
LINK_ID_RE = re.compile(r"^[a-z][a-z0-9-]*:[a-z0-9][a-z0-9-]*$")
LINK_SPLIT_RE = re.compile(r"^(.*?)(?:\\)?\|(.*)$")
# 正文里的裸记录 ID：前面不是 `[`、后面不是 `]`，否则 `[[errors:x]]` 的里层也会被算成一条
BARE_ID_RE = re.compile(r"(?<!\[)\b([a-z][a-z0-9-]*:[a-z0-9][a-z0-9-]*)\b(?!\])")


def link_targets(text: str) -> list[tuple[int, str]]:
    """正文里每个 `[[…]]` 落在哪一行、方括号里原样写了什么（不去空格：多一个空格就是写法错）。"""
    found: list[tuple[int, str]] = []
    for index, line in enumerate(text.split("\n"), start=1):
        for match in LINK_RE.finditer(line):
            found.append((index, match.group(1)))
    return found


def link_spans(text: str) -> list[tuple[int, int, str]]:
    """同 `link_targets`，但多给一个行内起始列——检查「前一个词」时要看链接左边写了什么。"""
    spans: list[tuple[int, int, str]] = []
    for index, line in enumerate(text.split("\n"), start=1):
        for match in LINK_RE.finditer(line):
            spans.append((index, match.start(), match.group(1)))
    return spans


def split_link(inner: str) -> tuple[str, str | None]:
    r"""把 `[[…]]` 里的内容拆成记录 ID 与显示文字；没有 `|` 时显示文字是 None。

    分隔符可以是 `|`，也可以是表格里为保住单元格而写的 `\|`——两者语义相同，
    第一个分隔符之前是 ID，之后原样是读者要看到的那段文字。
    """
    match = LINK_SPLIT_RE.match(inner)
    if match is None:
        return inner, None
    return match.group(1), match.group(2)


def note_record_id(path: Path) -> str | None:
    """文件名反推记录 ID：`<category>-<key>.md` → `<category>:<key>`。"""
    category = filename_category(path)
    if not category:
        return None
    prefix = f"{category}-"
    if not path.stem.startswith(prefix):
        return None
    return f"{category}:{path.stem[len(prefix):]}"


def note_file_present(notes_dir: Path, identifier: str) -> bool:
    """这条记录的笔记在不在：分类目录、归档目录、尚未迁移的平铺位置，任一处存在就算。"""
    category, _, key = identifier.partition(":")
    if not category or not key:
        return False
    name = f"{category}-{key}.md"
    return (
        (notes_dir / category / name).is_file()
        or (notes_dir / MASTERED_DIR_NAME / name).is_file()
        or (notes_dir / name).is_file()
    )


def record_store_root(note_path: Path) -> Path | None:
    """从笔记路径往上找既在 `notes/` 里、又有记录库的那一层；找不到返回 None。

    单独拷出来的笔记和测试用的临时目录都没有记录库，这时只查不依赖记录库的规则（写法、日期区块），
    不把「查不到记录」当成断链——那是校验环境的缺失，不是笔记的错。
    """
    for parent in note_path.resolve().parents:
        if not (parent / NOTE_DIR_NAME).is_dir():
            continue
        for folder in ("learning-records", "mastered-learning-records"):
            if (parent / folder).is_dir():
                return parent
    return None


def check_links(
    path: Path,
    text: str,
    add,
    *,
    region: tuple[int, int] | None = None,
    regions: tuple[tuple[int, int], ...] | None = None,
    region_message: str = "",
    forbid_dated: bool = True,
) -> None:
    """双链的硬错误：写法不对、断链、指向自己、写在日期区块里、落在允许的小节之外。

    `region` / `regions` 是左开右闭的行号区间：过程笔记靠它们把引用关在每一轮已经讲到那一处的
    讲解里（不含题面、作答与范文）；过程笔记没有日期区块，传 `forbid_dated=False`。
    """
    found = link_spans(text)
    if not found:
        return
    allowed = tuple(regions or (() if region is None else (region,)))
    lines = text.split("\n")
    root = record_store_root(path)
    notes_dir = root / NOTE_DIR_NAME if root is not None else None
    known = set(record_ids(root)) if root is not None else set()
    own_id = note_record_id(path)
    dated_line = next(
        (index for index, line in enumerate(text.split("\n"), start=1) if SECTION_RE.match(line)),
        None,
    )
    for line_no, start, inner in found:
        if allowed and not any(start_of < line_no < end_of for start_of, end_of in allowed):
            add(line_no, region_message)
            continue
        target, label = split_link(inner)
        if label is None or not label.strip():
            add(
                line_no,
                f"双链要写成 `[[<category>:<key>|<原文>]]`：`|` 后面写这一处的原话"
                f"（如 `[[phrases:go-off|go off]]`），只写 ID 会让读者看到一串编号（当前 `[[{inner}]]`）",
            )
            continue
        if not LINK_ID_RE.match(target):
            add(
                line_no,
                f"双链要写成 `[[<category>:<key>|<原文>]]`：`|` 前面原样放记录 ID，不带路径或空格（当前 `[[{inner}]]`）",
            )
            continue
        if forbid_dated and dated_line is not None and line_no >= dated_line:
            add(line_no, "日期区块不写链接：双链只放在 `## 📘 讲解` 里讲这一点的条目内，历史区块不再改写")
            continue
        if own_id is not None and target == own_id:
            add(line_no, f"笔记不能链接到自己：`[[{target}]]` 指向的就是本篇")
            continue
        repeated = repeated_word_before(lines[line_no - 1][:start], label)
        if repeated is not None:
            add(
                line_no,
                f"双链把前一个词又写了一遍：左边已经有 `{repeated}`，`[[{target}|{label.strip()}]]` 渲染成"
                f"「{repeated} {label.strip()}」，同一个词出现两次；让链接往前挪、把那个 `{repeated}` 一起包进来"
                f"（整句里只留一处），或者把显示文字收窄成链接真正多出来的那一段"
                f"（`[[{target}|{label.strip()[len(repeated):].strip()}]]`）",
            )
            continue
        if notes_dir is None:
            continue
        if target not in known:
            add(line_no, f"双链指向不存在的记录：`[[{target}|…]]`（记录库里没有这个 ID；跑 `note.py unlink --record {target}` 把引用还原成原文）")
        elif not note_file_present(notes_dir, target):
            add(line_no, f"双链指向的记录还没有笔记文件：`[[{target}|…]]`（先把那篇笔记写出来，或跑 `note.py unlink --record {target}` 把引用还原成原文）")


def link_advisories(path: Path) -> list[dict]:
    """正文里残留的裸记录 ID 逐条列出；只报告，不参与 `ok`。

    引用的唯一形态是有笔记目标的双链：目标已有笔记的应当写成 `[[…]]`，还没有笔记的连 ID 都不该留，
    因为读者点不过去、也没人维护。两者都不阻断 `ok`，因为改写正文里的引用要人来判断。
    """
    if not path.is_file():
        return []
    root = record_store_root(path)
    if root is None:
        return []
    text = path.read_text(encoding="utf-8")
    notes_dir = root / NOTE_DIR_NAME
    known = set(record_ids(root))
    own_id = note_record_id(path)
    notes: list[dict] = []
    seen: set[str] = set()
    for line_no, line in enumerate(text.split("\n"), start=1):
        if is_process_note(path) and line.strip().startswith(output.META) and line.rstrip().endswith(" -->"):
            # Machine-readable point identifiers in metadata are not prose links.
            continue
        for match in BARE_ID_RE.finditer(line):
            target = match.group(1)
            if target in seen or target == own_id or target not in known:
                continue
            seen.add(target)
            if note_file_present(notes_dir, target):
                message = (
                    f"正文不要留裸记录 ID：`{target}` 已经有笔记，改写成双链 `[[{target}|原文]]`，读者点一下就过去"
                )
            else:
                message = (
                    f"正文不要留裸记录 ID：`{target}` 还没有笔记，删掉这串 ID；"
                    "目标有了笔记、且确实符合判据时再写成 `[[<category>:<key>|<原文>]]`"
                )
            notes.append(
                {
                    "line": line_no,
                    "metric": "跨笔记引用",
                    "value": target,
                    "message": message,
                }
            )
    return notes


DISPLAY_SPLIT_STOP = {
    "about", "after", "before", "because", "clause", "clauses", "complete",
    "could", "every", "first", "immediate", "inversion", "little", "missing",
    "other", "practice", "review", "second", "sequence", "should", "their",
    "there", "these", "third", "those", "which", "where", "while", "would",
}
TITLE_ROW_RE = re.compile(r"<tr><td>目标知识点</td><td>(.*?)</td></tr>", re.S)
SPLIT_TAIL_RE = re.compile(r"(\s*/\s*)([^|，。；\n]+)")


def note_path_for(notes_dir: Path, identifier: str) -> Path | None:
    """这条记录的笔记落在哪：分类目录、归档目录、尚未迁移的平铺位置依次找。"""
    category, _, key = identifier.partition(":")
    if not category or not key:
        return None
    name = f"{category}-{key}.md"
    for candidate in (
        notes_dir / category / name,
        notes_dir / MASTERED_DIR_NAME / name,
        notes_dir / name,
    ):
        if candidate.is_file():
            return candidate
    return None


def title_members(note_path: Path) -> set[str]:
    """目标笔记「目标知识点」行里的英文成员：链接显示文字应当覆盖的那一段。"""
    try:
        text = note_path.read_text(encoding="utf-8")
    except OSError:
        return set()
    match = TITLE_ROW_RE.search(text)
    if not match:
        return set()
    return {
        word.lower()
        for word in re.findall(r"[A-Za-z]{5,}", match.group(1))
        if word.lower() not in DISPLAY_SPLIT_STOP
    }


def split_display_advisories(path: Path) -> list[dict]:
    """链接显示范围被切开：链接外还挂着目标标题里的成员。只报告，不参与 `ok`。

    `[[phrases:the-moment-clause|the moment]] / the instant + 从句` 不算问题——目标标题只有
    the moment，the instant 本来就不属于它。判据只看目标笔记的「目标知识点」行：链接外的成员
    出现在那一行里，说明同一条提法被切成「链接 + 纯文本」两半（`hardly / scarcely ... when]]
    / barely ... when ...`），应当用 `relink --extend` 并回一条链接。目标笔记扩大讲解范围后，
    引用处正是这样一步步落后的，所以这条要跟着每次写入报一次。
    """
    if not path.is_file():
        return []
    root = record_store_root(path)
    if root is None:
        return []
    text = path.read_text(encoding="utf-8")
    notes_dir = root / NOTE_DIR_NAME
    dated_line = next(
        (index for index, line in enumerate(text.split("\n"), start=1) if SECTION_RE.match(line)),
        None,
    )
    notes: list[dict] = []
    for line_no, line in enumerate(text.split("\n"), start=1):
        if dated_line is not None and line_no >= dated_line:
            break
        for match in LINK_RE.finditer(line):
            target, label = split_link(match.group(1))
            if label is None or not LINK_ID_RE.match(target):
                continue
            tail = SPLIT_TAIL_RE.match(line, match.end())
            if tail is None:
                continue
            target_path = note_path_for(notes_dir, target)
            if target_path is None:
                continue
            shown = label.lower()
            extra = tail.group(2).strip()
            split = [
                token
                for token in sorted(title_members(target_path))
                if token in extra.lower() and token not in shown
            ]
            if not split:
                continue
            notes.append(
                {
                    "line": line_no,
                    "metric": "跨笔记引用",
                    "value": target,
                    "message": (
                        f"链接显示范围被切开：`[[{target}|{label}]]` 后面还挂着 "
                        f"`{extra}`，而目标笔记的目标知识点已经覆盖 "
                        f"{'、'.join('`' + token + '`' for token in split)}。"
                        f'用 `relink --extend --link "<完整原文>={target}"` 并成一条链接；'
                        "若这半截指向的其实是另一条记录，就把它接到那条记录上"
                    ),
                }
            )
    return notes


def display_scope_advisories(path: Path) -> list[dict]:
    """链接显示文字覆盖过宽：链接里写了目标笔记没讲过的成员。只报告，不参与 `ok`。

    `split_display_advisories` 管「该链的没链进来」，这条管反方向：显示文字替目标笔记
    把范围写大了。目标只讲 `the moment` 时把显示文字写成 `the moment / the instant`，
    读者点进去找不到 `the instant` 的那一段——而且反过来会让目标扩讲解范围后「并长」
    看起来已经完成，真正的缺口被这层假覆盖挡住。
    判据同样只看目标笔记的「目标知识点」行：显示文字里的英文成员一个都不许落在那一行之外。
    那一行一个成员都没有时（标题是中文、或只有 `go off` 这类短语）无法判断，直接跳过。
    """
    if not path.is_file():
        return []
    root = record_store_root(path)
    if root is None:
        return []
    text = path.read_text(encoding="utf-8")
    notes_dir = root / NOTE_DIR_NAME
    dated_line = next(
        (index for index, line in enumerate(text.split("\n"), start=1) if SECTION_RE.match(line)),
        None,
    )
    notes: list[dict] = []
    for line_no, line in enumerate(text.split("\n"), start=1):
        if dated_line is not None and line_no >= dated_line:
            break
        for match in LINK_RE.finditer(line):
            target, label = split_link(match.group(1))
            if label is None or not LINK_ID_RE.match(target):
                continue
            target_path = note_path_for(notes_dir, target)
            if target_path is None:
                continue
            members = title_members(target_path)
            if not members:
                continue
            shown = {
                word.lower()
                for word in re.findall(r"[A-Za-z]{5,}", label)
                if word.lower() not in DISPLAY_SPLIT_STOP
            }
            extra = sorted(shown - members)
            if not extra:
                continue
            notes.append(
                {
                    "line": line_no,
                    "metric": "跨笔记引用",
                    "value": target,
                    "message": (
                        f"链接显示范围覆盖过宽：`[[{target}|{label}]]` 里的 "
                        f"{'、'.join('`' + token + '`' for token in extra)} 不在目标笔记的"
                        f"目标知识点里，那一篇没有讲过它。显示文字只写目标真正覆盖的那一段"
                        "（其余成员留在正文里当普通文字），或先让目标笔记把它讲进来再并长"
                    ),
                }
            )
    return notes


def link_report(root: Path) -> dict:
    """`--all` 的引用现状：哪篇链到哪篇、正文里还有多少裸记录 ID。只报告，不参与 `ok`。"""
    notes_dir = root / NOTE_DIR_NAME
    known = set(record_ids(root))
    edges: list[str] = []
    bare_ids = 0
    if notes_dir.is_dir():
        for path in all_note_paths(root):
            if not path.is_file() or is_process_note(path):
                continue
            text = path.read_text(encoding="utf-8")
            source = note_record_id(path) or path.stem
            # 只报 ID 边：`|` 后面是给读者看的原文，不参与「谁链到谁」的统计
            edges.extend(
                f"{source} → {split_link(inner)[0]}"
                for _line_no, inner in link_targets(text)
            )
            # 只数真记录 ID：表格样式里的 `border-collapse:collapse` 形状相同，但不在记录库里
            bare_ids += sum(
                1 for match in BARE_ID_RE.finditer(text) if match.group(1) in known and match.group(1) != source
            )
    return {
        "count": len(edges),
        "links": edges[:50],
        "truncated": len(edges) > 50,
        "bare_ids": bare_ids,
        "note": (
            "双链只有指向已有笔记的记录才成立；bare_ids 是正文里残留的裸记录 ID 条数，"
            "每条都会以 `跨笔记引用` 提示列出，按目标有没有笔记分别改成双链或删掉"
        ),
    }


def advisories(path: Path) -> list[dict]:
    """长度与节奏的体检报告：只报告，不参与 `ok` 判定。

    句数、词数、段数、轮数、表格行数是「写得够不够」的代理指标，一旦当成门槛就会被凑数：
    四段写透了的故事要凑到五段只能注水，三句话就够的对话会被人为拉长。所以这里只把实测值
    与参考区间并排列出来，落到区间外由作者在回复里说明原因，而不是为了过检拆段、加句。
    """
    if not path.is_file():
        return []
    text = path.read_text(encoding="utf-8")
    notes: list[dict] = []
    for base in (STORY_SUMMARY, DIALOGUE_SUMMARY):
        for block in details_blocks(text, base):
            body = block["body"]
            paragraphs = english_narrative_paragraphs(body) if base == STORY_SUMMARY else []
            if base == STORY_SUMMARY:
                metrics = (
                    ("段数", len(paragraphs), STORY_PARAGRAPH_RANGE),
                    ("句数", count_story_sentences(body), STORY_SENTENCE_RANGE),
                    ("词数", count_english_words(" ".join(paragraphs)), STORY_WORD_RANGE),
                    ("表格数据行", story_table_rows(body), STORY_TABLE_ROW_RANGE),
                )
            else:
                metrics = (("轮数", dialogue_turns(body), DIALOGUE_TURN_RANGE),)
            for metric, value, (low, high) in metrics:
                if low <= value <= high:
                    continue
                notes.append(
                    {
                        "section": block["summary"],
                        "metric": metric,
                        "value": value,
                        "range": [low, high],
                        "message": (
                            f"`{block['summary']}` 的{metric}为 {value}，参考区间 {low}–{high}："
                            "落在区间外不算错，但要在回复里说明这一段为什么更短或更长"
                            "（例如两个节拍合在一段里交代完了）"
                        ),
                    }
                )
    notes.extend(summary_only_sections(text))
    notes.extend(feedback_item_advisories(text))
    notes.extend(mention_token_advisories(text))
    notes.extend(link_advisories(path))
    notes.extend(split_display_advisories(path))
    notes.extend(display_scope_advisories(path))
    return notes


def mention_token_advisories(text: str) -> list[dict]:
    """扫描提法为空时报告一次：这条记录在别的笔记里被裸提，反向补链永远查不到。

    `mention_audit` / `link-scan` 靠记录 key 与「目标知识点」里的英文提法去找裸提；词表为空时
    它一声不响地返回 0 条，缺链接从此没人发现——这是取词层的静默失败，不是「没有需要链接的地方」。
    这里只把「词表为空」这个事实摆出来，不判断该不该链接；标题按 `英文短语：中文说明` 写的记录
    自然有词表，纯中文标题的记录才会命中。
    """
    if _mention_tokens(text):
        return []
    return [
        {
            "section": "## 📋 基础信息",
            "metric": "扫描提法",
            "value": 0,
            "message": (
                "「目标知识点」里没有可扫的英文提法，`mention_audit` / `link-scan` 会永远返回 0 条，"
                "别的笔记裸提这个表达时查不出来；把标题写成 `英文短语：中文说明` 即可让表达进入词表"
            ),
        }
    ]


def summary_only_sections(text: str) -> list[dict]:
    """文件级讲解型小节只剩 `**讲解要点**` 时给出体检项：摘要顶替了正文。

    校验器看不到聊天，无法知道这一轮展示了几块正文，只能判断一个代理事实：摘要之前有没有
    正文块。骨架小节（纯习题、没有要点）、`## 讲解`、场景对话与小故事三类不参与；日期区块里
    带锚点的习题小节也不参与。历史笔记里的存量写法只报告、不升级成 issue，否则没补正文的旧
    笔记会一直卡住 `ok`，而正文内容已经无法据实重建。
    """
    sections: list[tuple[str, list[str]]] = []
    title: str | None = None
    body: list[str] = []
    for line in text.split("\n"):
        if line.startswith("## "):
            if title is not None:
                sections.append((title, body))
            title, body = line, []
        elif title is not None:
            body.append(line)
    if title is not None:
        sections.append((title, body))

    notes: list[dict] = []
    for raw_title, body in sections:
        if INLINE_ANCHOR_RE.search(raw_title):
            continue
        name = heading_title(raw_title.rstrip())
        if name in {"讲解", "基础信息", "本轮习题"}:
            continue
        display = heading_without_anchor(raw_title)
        if "场景对话" in name or "小故事" in name:
            continue
        if "**讲解要点**" not in "\n".join(body):
            continue
        summary_at = next(k for k, l in enumerate(body) if "**讲解要点**" in l)
        before = body[:summary_at]
        if any(line.strip() for line in before):
            continue
        notes.append(
            {
                "section": display,
                "metric": "讲解正文块",
                "value": 0,
                "message": (
                    f"`{display}` 的 `**讲解要点**` 之前没有任何正文块：这一节可能是摘要顶替正文。"
                    "聊天里展示过表格 / 清单 / 正误对照时，先把正文补齐再留摘要；"
                    "本轮只出题、确实没有讲解正文时，这条不算错，可忽略"
                ),
            }
        )
    return notes


def all_note_paths(root: Path | None = None) -> list[Path]:
    """Every note file: one level of directories (categories plus `archived/`), plus any flat file still awaiting migration."""
    notes_dir = (root or repo_root()) / NOTE_DIR_NAME
    paths: list[Path] = []
    if notes_dir.is_dir():
        for directory in sorted(notes_dir.iterdir()):
            if not directory.is_dir() or directory.is_symlink():
                continue
            paths.extend(
                path
                for path in directory.glob("*.md")
                if path.is_file() and path.name.lower() != "readme.md"
            )
        paths.extend(
            path
            for path in notes_dir.glob("*.md")
            if path.is_file() and path.name.lower() != "readme.md"
        )
    return sorted(paths)


def move_round_tables_under_quiz(lines: list[str]) -> tuple[list[str], bool]:
    """把日期标题下、`## 本轮习题` 之前的轮次信息表移到该标题之下。

    表格内容一字不动，只换位置：旧版把表挂在日期标题后，新版要求先写
    `## 本轮习题`，表紧跟在这个标题之下、第一题之前。
    """
    output: list[str] = []
    changed = False
    index = 0
    while index < len(lines):
        line = lines[index]
        output.append(line)
        if not SECTION_RE.match(line):
            index += 1
            continue
        probe = index + 1
        while probe < len(lines) and not lines[probe].strip():
            probe += 1
        if probe >= len(lines) or not lines[probe].strip().startswith("<table"):
            index += 1
            continue
        close = probe
        while close < len(lines) and lines[close].strip() != "</table>":
            close += 1
        if close >= len(lines):
            index += 1
            continue
        after = close + 1
        while after < len(lines) and not lines[after].strip():
            after += 1
        section = SECTION2_RE.match(lines[after]) if after < len(lines) else None
        if not section or section_key(section.group(1)) != QUIZ_SECTION:
            index += 1
            continue
        table_block = lines[probe : close + 1]
        output.extend(["", lines[after], ""])
        output.extend(table_block)
        output.append("")
        changed = True
        index = after + 1
        while index < len(lines) and not lines[index].strip():
            index += 1
    return output, changed


def reorder_block_sections(lines: list[str]) -> tuple[list[str], bool]:
    """区块内菜单项小节按落盘时间倒序重排（新的在前）；`## 本轮习题` 固定留在最前。

    只调换小节先后，题干、答案、判定与讲解一字不动；同一分钟落到两份时保持原有相对顺序。
    """
    first = next((index for index, line in enumerate(lines) if SECTION_RE.match(line)), None)
    if first is None:
        return lines, False
    output: list[str] = list(lines[:first])
    index = first
    changed = False
    while index < len(lines):
        if not SECTION_RE.match(lines[index]):
            output.append(lines[index])
            index += 1
            continue
        block_end = next(
            (i for i in range(index + 1, len(lines)) if lines[i].startswith("# ")), len(lines)
        )
        block = lines[index:block_end]
        heading = SECTION_RE.match(block[0])
        fallback = f"{heading.group(1)} {heading.group(2)}"
        preamble, quiz_chunk, menu_chunks = _split_block_sections(block)

        def chunk_key(chunk: list[str]) -> tuple[str, int]:
            stamp = generated_at("\n".join(chunk)) or fallback
            _base, seq = split_section_seq(heading_without_anchor(chunk[0]))
            return (stamp, seq or 0)

        ordered = sorted(menu_chunks, key=chunk_key, reverse=True)
        if menu_chunks != ordered:
            changed = True
        output.extend(_join_block_lines(preamble, quiz_chunk, ordered))
        index = block_end
    return output, changed


def reorder_explain_sections(lines: list[str]) -> tuple[list[str], bool]:
    """讲解区小节按固定档位重排：讲解型 → 场景对话 → 小故事，同档保持原有相对顺序。

    只换小节先后，正文一字不动；`## 讲解` 自身（含它的复习历史索引）与日期区块
    不参与重排。文件里还没有任何讲解区小节时原样返回。
    """
    first_round = next(
        (index for index, line in enumerate(lines) if SECTION_RE.match(line)), len(lines)
    )
    explain_start = next(
        (
            index
            for index in range(first_round)
            if SECTION2_RE.match(lines[index])
            and heading_title(lines[index]) == DEFAULT_EXPLAIN_SECTION
        ),
        None,
    )
    if explain_start is None:
        return lines, False
    starts = [
        index
        for index in range(explain_start + 1, first_round)
        if lines[index].startswith("## ")
    ]
    if not starts:
        return lines, False
    chunks = [
        lines[start : starts[position + 1] if position + 1 < len(starts) else first_round]
        for position, start in enumerate(starts)
    ]
    ordered = sorted(chunks, key=lambda chunk: section_order_rank(heading_title(chunk[0])))
    if ordered == chunks:
        return lines, False

    rebuilt = list(lines[: starts[0]])
    while rebuilt and not rebuilt[-1].strip():
        rebuilt.pop()
    for chunk in ordered:
        body = list(chunk)
        while body and not body[-1].strip():
            body.pop()
        rebuilt.extend([""] + body)
    rebuilt.append("")
    return rebuilt + list(lines[first_round:]), True


def _with_heading_icon(line: str) -> str:
    """给缺图标的标题补图标：`## 讲解` → `## 📘 讲解`、`# 2026-… · 复习` → `# 🗓 …`。

    固定标题与菜单项小节同一套：固定标题取固定图标，菜单项小节按 `note_icons`
    的关键词映射取图标。已带图标的原样返回，所以重复跑 `--fix` 是幂等的；
    `### ` 题目行与正文不受影响。
    """
    return ensure_heading_icon(line)


def apply_safe_fixes(text: str) -> tuple[str, list[str]]:
    """只修无争议项；任何会改变语义或版式取舍的问题都留给调用方。"""
    fixes: list[str] = []
    lines = text.splitlines()
    cleaned = [line.rstrip() for line in lines]
    if cleaned != lines:
        fixes.append("去掉行尾空格")
        lines = cleaned

    rewritten: list[str] = []
    changed = False
    for line in lines:
        match = re.match(r"^(\*\*我的答案\*\*：)(\d+[.)、]\s*)(\S.*)$", line)
        if match:
            rewritten.append(f"{match.group(1)}{match.group(3)}")
            changed = True
        else:
            rewritten.append(line)
    if changed:
        fixes.append("去掉 `我的答案` 的题号前缀")
        lines = rewritten

    migrated: list[str] = []
    added_updated = False
    for index, line in enumerate(lines):
        migrated.append(line)
        stamp = re.match(
            rf"<tr><td>笔记生成时间</td><td>({STAMP_PATTERN})</td></tr>", line.strip()
        )
        if not stamp:
            continue
        following = lines[index + 1].strip() if index + 1 < len(lines) else ""
        if following.startswith("<tr><td>笔记更新时间</td>"):
            continue
        migrated.append(f"<tr><td>笔记更新时间</td><td>{stamp.group(1)}</td></tr>")
        added_updated = True
    if added_updated:
        fixes.append("补齐缺失的 `笔记更新时间` 行（按 `笔记生成时间` 迁移）")
        lines = migrated

    # 每轮信息不加小标题：`## 本轮信息` 直接删掉，表格紧跟日期标题
    untitled: list[str] = []
    untitled_any = False
    for line in lines:
        if line.strip() == f"## {ROUND_SECTION}":
            untitled_any = True
            if untitled and not untitled[-1].strip():
                untitled.pop()
            continue
        untitled.append(line)
    if untitled_any:
        fixes.append("去掉每轮多余的 `## 本轮信息` 标题，让表格直接跟在日期标题后")
        lines = untitled

    # 只压缩「日期标题后」与「表格后」的连续空行（删标题迁移的副产物），不动正文里的空行
    compact: list[str] = []
    compact_any = False
    for line in lines:
        if not line.strip() and compact and not compact[-1].strip():
            anchor = next((l for l in reversed(compact) if l.strip()), "")
            if SECTION_RE.match(anchor) or anchor.strip() == "</table>":
                compact_any = True
                continue
        compact.append(line)
    if compact_any:
        fixes.append("把连续空行压缩成一行")
        lines = compact

    # 讲解迁移：旧版把讲解写成 `# … · 讲解` 轮次区块；讲解一个知识点只有一份，改为文件级 `## 讲解` 小节
    legacy_explain = [
        k
        for k, line in enumerate(lines)
        if re.match(rf"^# {STAMP_PATTERN} · 讲解$", line.strip())
    ]
    if legacy_explain and not any(
        SECTION2_RE.match(line) and heading_title(line) == str(TEMPLATE["explain_section"])
        for line in lines
    ):
        body_lines: list[str] = []
        remove: set[int] = set()
        for k in legacy_explain:
            end = next((i for i in range(k + 1, len(lines)) if lines[i].startswith("# ")), len(lines))
            for line in lines[k + 1 : end]:
                stripped = line.strip()
                if stripped.startswith("<table") or stripped.startswith("<colgroup>") or stripped == "</table>":
                    continue
                if TABLE_ROW_RE.match(stripped):
                    continue
                if stripped == f"## {TEMPLATE['explain_section']}正文":
                    continue
                body_lines.append(line)
            remove.update(range(k, end))
        while body_lines and not body_lines[0].strip():
            body_lines.pop(0)
        while body_lines and not body_lines[-1].strip():
            body_lines.pop()
        kept = [line for index, line in enumerate(lines) if index not in remove]
        while kept and not kept[-1].strip():
            kept.pop()
        if kept and kept[-1].strip() == "---":
            kept.pop()
            while kept and not kept[-1].strip():
                kept.pop()
        table_close = next((index for index, line in enumerate(kept) if line.strip() == "</table>"), None)
        if table_close is not None and body_lines:
            kept[table_close + 1 : table_close + 1] = ["", f"## {TEMPLATE['explain_section']}", "", *body_lines]
            fixes.append(f"把 `# … · 讲解` 轮次区块迁移为文件级 `## {TEMPLATE['explain_section']}` 小节")
            lines = kept

    # 讲解正文不需要二级标题：清掉旧版迁移残留的 `## 讲解正文`
    legacy_heading_indexes = [
        index
        for index, line in enumerate(lines)
        if line.strip() == f"## {TEMPLATE['explain_section']}正文"
    ]
    if legacy_heading_indexes:
        drop: set[int] = set(legacy_heading_indexes)
        for index in legacy_heading_indexes:
            if index + 1 < len(lines) and not lines[index + 1].strip():
                drop.add(index + 1)
        lines = [line for index, line in enumerate(lines) if index not in drop]
        fixes.append(f"删掉讲解正文里多余的 `## {TEMPLATE['explain_section']}正文` 标题")

    # 结构迁移：记录级字段上移到文件顶部唯一一份「基础信息」，每轮只留本轮字段并补 `生成时间`
    headings = [k for k, line in enumerate(lines) if line.startswith("# ") and SECTION_RE.match(line)]
    head_text = "\n".join(lines[: headings[0]]) if headings else "\n".join(lines)
    migrated_split = False
    has_file_head = bool(
        re.search(
            rf"^## (?:{LEAD_EMOJI_RE.pattern}\s*)?{re.escape(BASIC_SECTION)}\s*$",
            head_text,
            re.M,
        )
        or f"<summary>{BASIC_SECTION}</summary>" in head_text
    )
    if headings and not has_file_head:
        blocks = [
            (h, headings[n + 1] if n + 1 < len(headings) else len(lines)) for n, h in enumerate(headings)
        ]
        basic: dict[str, str] = {}
        stamps: list[str] = []
        for h, end in blocks:
            match = SECTION_RE.match(lines[h])
            stamps.append(f"{match.group(1)} {match.group(2)}")
            for k in range(h + 1, end):
                row = TABLE_ROW_RE.match(lines[k].strip())
                if not row:
                    continue
                field = row.group(1).strip()
                value = row.group(2).strip()
                if field in ("累计复习次数", "下次复习", "笔记更新时间"):
                    basic[field] = value
                elif field in BASIC_ROWS and field not in basic:
                    basic[field] = value
        basic.setdefault("笔记生成时间", stamps[0])
        basic.setdefault("笔记更新时间", stamps[-1])
        rebuilt: list[str] = []
        for h, end in blocks:
            match = SECTION_RE.match(lines[h])
            stamp = f"{match.group(1)} {match.group(2)}"
            rebuilt.append(lines[h])
            inserted_time = False
            for k in range(h + 1, end):
                line = lines[k]
                if line.strip() == f"<summary>{TRACKING_SUMMARY}</summary>":
                    rebuilt.append(f"<summary>{ROUND_SECTION}</summary>")
                    continue
                row = TABLE_ROW_RE.match(line.strip())
                if row and row.group(1).strip() in BASIC_ROWS:
                    continue
                rebuilt.append(line)
                if not inserted_time and "<colgroup>" in line:
                    rebuilt.append(f"<tr><td>生成时间</td><td>{stamp}</td></tr>")
                    inserted_time = True
        head_lines = [
            f"<details>",
            f"<summary>{BASIC_SECTION}</summary>",
            "",
            TEMPLATE["table_tag"],
            f'<colgroup><col width="{TEMPLATE["col_width"]}"><col></colgroup>',
        ]
        for field in TEMPLATE["basic_rows"]:
            head_lines.append(f"<tr><td>{field}</td><td>{basic.get(field, '—')}</td></tr>")
        head_lines.extend(["</table>", "</details>", ""])
        prefix = list(lines[: headings[0]])
        while prefix and not prefix[-1].strip():
            prefix.pop()
        if prefix:
            prefix.append("")
        lines = prefix + head_lines + rebuilt
        migrated_split = True
    if migrated_split:
        fixes.append(
            f"把记录级字段上移到文件顶部唯一一份 `{BASIC_SECTION}` 折叠块，并把每轮追踪信息改为 `{ROUND_SECTION}` 且补 `生成时间` 行"
        )

    # 折叠块写法 → 二级标题固定展示：基础信息与本轮信息都不再收起
    promoted: list[str] = []
    promoted_any = False
    index = 0
    summaries = {
        "基础信息": BASIC_SECTION,
        "本轮信息": ROUND_SECTION,
        "追踪信息": ROUND_SECTION,
    }
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        is_summary = stripped.startswith("<summary>") and stripped.endswith("</summary>")
        if (
            stripped == "<details>"
            and index + 1 < len(lines)
            and lines[index + 1].strip().startswith("<summary>")
        ):
            inner = lines[index + 1].strip()[len("<summary>") : -len("</summary>")].strip()
            if inner in summaries:
                promoted.extend([f"## {summaries[inner]}", ""])
                promoted_any = True
                index += 2
                while index < len(lines) and not lines[index].strip():
                    index += 1
                continue
        if stripped == "</details>":
            last = next((l for l in reversed(promoted) if l.strip()), "")
            if last.strip() == "</table>":
                promoted_any = True
                index += 1
                continue
        promoted.append(line)
        index += 1
    if promoted_any:
        fixes.append(f"把 `基础信息` / `本轮信息` 从折叠块改为二级标题固定展示")
        lines = promoted

    joined = "\n".join(lines)
    if "</table>\n\n</details>" in joined:
        lines = joined.replace("</table>\n\n</details>", "</table>\n</details>").split("\n")
        fixes.append("收紧追踪表与 `</details>` 之间的空行")

    pruned: list[str] = []
    current_kind = ""
    pruned_any = False
    for line in lines:
        heading = SECTION_RE.match(line)
        if heading:
            current_kind = heading.group(3)
        if current_kind != PAPER_KIND and re.match(
            r"<tr><td>主观题得分</td><td>—</td></tr>", line.strip()
        ):
            pruned_any = True
            continue
        pruned.append(line)
    if pruned_any:
        fixes.append("删掉非套题笔记里恒为 `—` 的 `主观题得分` 行")
        lines = pruned

    # 轮次信息表写进 `## 本轮习题` 之下：旧的「日期标题 → 表格 → 本节标题」顺序就地换位
    moved, moved_any = move_round_tables_under_quiz(lines)
    if moved_any:
        fixes.append(f"把日期标题下的轮次信息表移到 `## {QUIZ_SECTION}` 之下")
        lines = moved

    # 区块内菜单项小节按落盘时间倒序：最新一节排在最前，与文件级「复习历史」索引一致
    reordered, reorder_any = reorder_block_sections(lines)
    if reorder_any:
        fixes.append("把日期区块内的习题小节按落盘时间倒序重排（最新一节在最前）")
        lines = reordered

    # 讲解区小节按固定档位重排：讲解型 → 场景对话 → 小故事，同档保持首次写入先后
    explain_ordered, explain_reorder_any = reorder_explain_sections(lines)
    if explain_reorder_any:
        fixes.append("把讲解区的小节按固定顺序重排（讲解型 → 场景对话 → 小故事）")
        lines = explain_ordered

    # `笔记更新时间` 必须反映最后一次写入：早于最后一个日期区块时抬到该区块时间
    newest_round = None
    for line in lines:
        match = SECTION_RE.match(line)
        if match:
            stamp = f"{match.group(1)} {match.group(2)}"
            if newest_round is None or stamp > newest_round:
                newest_round = stamp
    if newest_round:
        bumped = False
        for index, line in enumerate(lines):
            row = UPDATED_ROW_RE.match(line.strip())
            if not row or row.group(2) >= newest_round:
                continue
            lines[index] = f"{row.group(1)}{newest_round}{row.group(3)}"
            bumped = True
        if bumped:
            fixes.append("把过期的 `笔记更新时间` 抬到最后一个日期区块的时间")

    output: list[str] = []
    inserted = False
    removed_leading = False
    seen_heading = False
    for line in lines:
        if line.startswith("# ") and SECTION_RE.match(line) and output:
            while output and not output[-1].strip():
                output.pop()
            last = output[-1].strip() if output else ""
            if not seen_heading:
                # 第一个日期区块前只有文件级「基础信息」，不需要 `---` 分隔
                if last == "---":
                    output.pop()
                    while output and not output[-1].strip():
                        output.pop()
                    removed_leading = True
                output.append("")
            elif last != "---":
                output.extend(["", "---", ""])
                inserted = True
            else:
                output.append("")
            seen_heading = True
        output.append(line)
    if inserted:
        fixes.append("补上区块之间缺失的 `---` 分隔")
    if removed_leading:
        fixes.append("删掉基础信息与第一个日期区块之间多余的 `---` 分隔")

    # 同一天同一菜单项的习题小节：单份去后缀，多份按时间升序补 01、02…
    seq_entries = day_menu_sections(output)
    seq_changed = False
    for (_date, _key), entries in seq_entries.items():
        ordered = sorted(entries, key=lambda item: item[0])
        for position, (_stamp, seq, line_no, base) in enumerate(ordered, start=1):
            wanted_title = (
                f"## {base}" if len(ordered) == 1 else f"## {base} - {position:02d}"
            )
            if heading_without_anchor(output[line_no - 1]) != wanted_title:
                output[line_no - 1] = wanted_title
                seq_changed = True
    if seq_changed:
        fixes.append("同一天同一菜单项的习题小节按轮次补 ` - 01`、` - 02` 序号（单份不带后缀）")

    indexed = apply_practice_index("\n".join(output).rstrip("\n") + "\n")
    if indexed != "\n".join(output).rstrip("\n") + "\n":
        fixes.append("按真实习题小节重建隐藏锚点与文件级索引块")
        output = indexed.rstrip("\n").split("\n")

    # 标题补标准图标：日期区块 🗓、固定标题 📋/📘/🧪、菜单项小节按关键词映射取图标
    iconed = [_with_heading_icon(line) for line in output]
    if iconed != output:
        fixes.append(ICON_FIX_NOTE)
        output = iconed

    result = "\n".join(output)
    if text.endswith("\n") or not text:
        result += "\n"
    return result, fixes


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(add_help=True, description="校验复习笔记格式")
    parser.add_argument("paths", nargs="*", help="要校验的笔记文件")
    parser.add_argument("--all", action="store_true", help="校验默认 notes 目录下的全部笔记")
    parser.add_argument("--fix", action="store_true", help="修复无争议问题后再校验")
    args = parser.parse_args(argv[1:])

    paths = [Path(item) for item in args.paths]
    if args.all or not paths:
        paths = paths or all_note_paths()
    if not paths:
        if args.all:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "checked": [],
                        "issues": [],
                        "advisories": [],
                        "missing_notes": missing_notes_report(repo_root()),
                        "note_links": link_report(repo_root()),
                    },
                    ensure_ascii=False,
                )
            )
            return 0
        print(__doc__)
        return 2

    report: dict = {"ok": True, "checked": [], "issues": [], "advisories": []}
    if args.fix:
        report["fixed"] = []
    fixer_store = NoteStore(repo_root()) if args.fix else None
    if args.all:
        report["missing_notes"] = missing_notes_report(repo_root())
        report["note_links"] = link_report(repo_root())
    for path in paths:
        if not path.is_file():
            report["ok"] = False
            report["issues"].append({"file": str(path), "line": 0, "message": "文件不存在"})
            continue
        if args.fix and not is_process_note(path):
            fixes = fixer_store.apply_safe_fixes(path, apply_safe_fixes)
            if fixes:
                report["fixed"].append({"file": str(path), "fixes": fixes})
        report["checked"].append(str(path))
        for issue in check(path):
            report["ok"] = False
            report["issues"].append({"file": str(path), **issue})
        if is_process_note(path):
            # 篇幅 / 节奏与提法审计都是给知识点笔记的：过程笔记没有记录 ID，套上去只会全年飘红；
            # 只剩裸记录 ID 这一条体检对它同样成立——引用写不成双链时也不该留 ID 占位。
            report["advisories"].extend(
                {"file": str(path), **item} for item in link_advisories(path)
            )
            continue
        report["advisories"].extend(
            {"file": str(path), **item} for item in advisories(path)
        )
    if report["advisories"]:
        report["advisory_count"] = len(report["advisories"])
        report["advisory_note"] = (
            "advisories 是体检报告（篇幅、节奏与正文块数）：参考区间与块数提示都不是门槛，"
            "落在区间外或多出一条「摘要顶替正文」提示都不影响 ok，但要在回复里说明原因"
        )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
