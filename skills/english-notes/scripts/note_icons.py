"""笔记标题图标：唯一映射来源。

笔记里每一层标题都带一个分区图标（`## 📋 基础信息`、`## 🎭 场景对话`、
`# 🗓 2026-12-05 16:02 · 复习`）。图标只做分区标识，解析时一律剥掉再比对，
但落盘时不允许缺失：缺图标的标题会被校验器判错，`--fix` 与写入器都按本模块补齐。

映射分两层：固定标题用 `FIXED_HEADING_ICONS`；菜单项小节按标题关键词取
`SECTION_ICON_RULES` 里第一个命中的图标，都不命中时退回 `FALLBACK_SECTION_ICON`，
保证任何标题都能拿到一个稳定的图标，而不是悄悄留空。

同一份关键词规则还决定讲解区小节的先后：`section_order_rank` 给出档位，
写入器按档位插入、校验器按档位判序，两边共用一套判定。
"""

from __future__ import annotations

import re

# 行首装饰性 emoji 的字符类：比对时剥掉，落盘时必须有。
LEAD_EMOJI_CLASS = (
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2190-\u21FF\uFE0F\u200D]+"
)
LEAD_EMOJI_RE = re.compile(LEAD_EMOJI_CLASS)
INLINE_ANCHOR_RE = re.compile(r'\s*<a id="[^"]+"></a>\s*$')
SECTION_SEQ_SUFFIX_RE = re.compile(r" - \d{2}$")
BLOCK_HEADING_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2} (?:[01]\d|2[0-3]):[0-5]\d · (?:复习|练习|套题)$"
)

# 固定标题的标准图标：文件级导航、讲解区、兜底题组、日期区块。
FIXED_HEADING_ICONS = {"基础信息": "📋", "讲解": "📘", "本轮习题": "🧪"}
BLOCK_ICON = "🗓"

# 菜单项小节：按标题里出现的关键词取图标，顺序即优先级（更具体的语义排在前面）。
SECTION_ICON_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("场景对话",), "🎭"),
    (("小故事",), "📖"),
    (("发音", "重读", "连读"), "🎧"),
    (("对比", "相近"), "🔄"),
    (("翻译", "改写", "造句"), "✍️"),
    (("语法", "结构"), "🧩"),
    (("词汇", "搭配"), "📚"),
    (("错题",), "🔍"),
)
FALLBACK_SECTION_ICON = "🗂"

# 讲解区小节的固定排序档位：讲解型（讲解要点 / 对比 / 词汇搭配 / 语法……）→ 场景对话 → 小故事。
# 只定档位、不定条目：同一档内保持首次写入的先后，档位由标题关键词判定，新菜单项自动落进对应档。
SECTION_ORDER_RULES: tuple[tuple[tuple[str, ...], int], ...] = (
    (("场景对话",), 1),
    (("小故事",), 2),
)
FALLBACK_SECTION_ORDER_RANK = 0


def section_order_rank(name: str) -> int:
    """讲解区小节在固定顺序里的档位：讲解型 0、场景对话 1、小故事 2。"""
    for keywords, rank in SECTION_ORDER_RULES:
        if any(keyword in name for keyword in keywords):
            return rank
    return FALLBACK_SECTION_ORDER_RANK


def section_icon(name: str) -> str:
    """给一个不带图标、不带序号的小节标题正文选图标。"""
    if name in FIXED_HEADING_ICONS:
        return FIXED_HEADING_ICONS[name]
    for keywords, icon in SECTION_ICON_RULES:
        if any(keyword in name for keyword in keywords):
            return icon
    return FALLBACK_SECTION_ICON


def has_leading_icon(text: str) -> bool:
    return bool(LEAD_EMOJI_RE.match(text.lstrip()))


def ensure_heading_icon(line: str) -> str:
    """给标题行补图标；已带图标、或不是标题行时原样返回（幂等）。

    只处理 `# ` 与 `## ` 两级标题，`### ` 题目行与正文一律不动；右侧隐藏锚点
    与 ` - NN` 序号都留在原位，图标只插在标题正文之前。
    """
    stripped = line.rstrip()
    if stripped.startswith("## ") and not stripped.startswith("### "):
        body = stripped[3:].strip()
        anchor = ""
        if match := INLINE_ANCHOR_RE.search(body):
            anchor = body[match.start() :].rstrip()
            body = body[: match.start()].strip()
        suffix = ""
        if match := SECTION_SEQ_SUFFIX_RE.search(body):
            suffix = body[match.start() :]
            body = body[: match.start()].strip()
        if not body or has_leading_icon(body):
            return line
        return f"## {section_icon(body)} {body}{suffix}{anchor}"
    if stripped.startswith("# ") and not stripped.startswith("## "):
        body = stripped[2:].strip()
        if has_leading_icon(body) or not BLOCK_HEADING_RE.match(body):
            return line
        return f"# {BLOCK_ICON} {body}"
    return line


def apply_heading_icons(text: str) -> str:
    """给整段文本里所有标题行补图标，其余行原样保留。"""
    return "\n".join(ensure_heading_icon(line) for line in text.split("\n"))