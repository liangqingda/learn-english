#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""语法专题的目录校验、进度、登记与覆盖盘点。

按 learn-tech 的 study-notes/scripts/outline.py（ae3f851）适配。
目录契约见 ../references/outline.md。运行时只依赖本仓库与 Python 标准库。
"""
from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterator
from difflib import SequenceMatcher
from itertools import combinations
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[3]
GRAMMAR = ROOT / "grammar"
ROOT_INDEX = GRAMMAR / "目录.md"
SKIP_DIRS = {"assets"}

NAME = re.compile(r"[A-Za-z0-9_\u4e00-\u9fff-]+")
STATE_SKELETON = "🧭"   # 骨架：子篇全是占位
STATE_WIP = "🚧"        # 在建：部分子篇已成文
STATE_BUILT = "✅"      # 已成文：只看正文结构
STATE_SINGLE = "📄"     # 单篇占位

LINK_RE = re.compile(r"\[([^\]]+)\]\((grammar/[^)]+)\)")
ENTRY_RE = re.compile(r"^\s*(?:(?:[-*+]|\d+\.)\s+)?\[([^\]]+)\]\((grammar/[^)]+)\)")
LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]\s+|\d+\.\s+|\[)")
# 正文表格：表头一行 + 分隔行。成组的内容按 write.md「表格与分行对照」并排摆，
# check 只汇总没有表格的成文篇数，表格有没有用对由评审判断。
TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")
TABLE_SEP_RE = re.compile(r"^\s*\|[\s:\-|]+\|\s*$")
# 成文开头的一行简介：H1 之后、第一个二级标题之前，一句「> 学什么：…」
OPENING_RE = re.compile(r"^>\s*学什么：(.*)$")
OPENING_MAX = 40
# 正文里的图只能是纯文本：Mermaid、SVG、截图在不渲染的编辑器里读不出内容，也进不了 diff
FIGURE_FENCE_RE = re.compile(r"^(`{3,}|~{3,})\s*(mermaid|svg)\s*$", re.IGNORECASE)
FIGURE_IMAGE_RE = re.compile(r"!\[[^\]]*\]\(")
# 纯文本图一行最多 60 个半角宽（一个汉字算两个），窄屏和不换行的编辑器里都不折行
FIGURE_MAX_WIDTH = 60
# 正文图标：不设固定清单，作者按本篇需要选（判定、要点、易混、练习…都行），
# 脚本只管位置、兼职和图例三件事。母篇状态表里的 ✅🚧🧭📄 是登记状态，不走这套。
ICON_PICTO_RE = re.compile(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF]")
LEGEND_RE = re.compile(r"^>\s*图标：")
LEGEND_MIN_KINDS = 4      # 用了这么多种，读者开始猜不出含义，要补一行图例
ICON_MAX_TOTAL = 20       # 只提示密度：图标数不该压过它标示的正文
ICON_WRONG, ICON_RIGHT = "❌", "✅"
# 母篇的入口：默认是 `## 入门` 第一条，只在想从别的篇开始时才写 `入口：[篇名](grammar/…/x.md)`
ENTRY_DECL_RE = re.compile(r"^入口：\s*(.*)$")
# 母篇的四层分组：标题只写这四个词，顺序固定，空层不写
GROUPS = ["入门", "中阶", "高阶", "原理"]
BRANCH = "子主题"

# 档位预算：分组 → (正文主节数上限, 行数上限)。判据见 references/write.md「档位」一节；
# 超出上限只警告，正文是否符合档位由评审判断。
DEPTH_BUDGET = {
    "入门": (9, 450),
    "中阶": (12, 650),
    "高阶": (16, 900),
    "原理": (16, 900),
}
# 切一句话范围用的标点与分词处：只切出能认的主题词，泛词另行滤掉
SCOPE_SPLIT_RE = re.compile(r"[、，,。；;：:（）()\[\]【】《》/|\s]+")
SCOPE_CUT_RE = re.compile(r"怎么|什么|如何|哪些|各自?")
SCOPE_STOP = {"的时候", "的时候付出", "是", "有", "在", "写法", "差别", "表现", "全", "都"}
SOURCE_EVIDENCE_RE = re.compile(
    r"https?://[^\s)）]+|第\s*\d+\s*页|\bpp?\.?\s*\d+\b|未核实|"
    r"\[[^\]]+\]\([^)]*\)|\b(?:19|20)\d{2}\b")

def valid_name(name: str) -> bool:
    return bool(NAME.fullmatch(name)) and name.casefold() != "assets"


def validate_tree(domain: str | None) -> None:
    """所有命令读写前共用。索引、占位与正文不得经过软链。"""
    if GRAMMAR.is_symlink() or not GRAMMAR.is_dir():
        raise ValueError("grammar/ 必须是实际目录")
    if domain is not None and not valid_name(domain):
        raise ValueError("分类必须是 grammar/ 下的一个目录名")
    root = GRAMMAR / domain if domain else GRAMMAR
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"分类目录不存在或是软链：{root.name}")
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"目录树不能含软链：{rel(path)}")
        if path.parent == GRAMMAR and path.suffix == ".md" and path.name != "目录.md":
            raise ValueError(f"请将笔记放入分类目录：{rel(path)}")
        if not skipped(path) and (path.is_dir() or path.suffix == ".md"):
            name = path.name if path.is_dir() else path.stem
            if not valid_name(name):
                raise ValueError(f"名称不符合工作台路径格式：{rel(path)}")


def valid_link(raw: str) -> bool:
    parts = raw.split("/")
    return (len(parts) >= 3 and parts[0] == "grammar" and raw.endswith(".md")
            and all(valid_name(part) for part in parts[1:-1])
            and valid_name(parts[-1][:-3])
            and (ROOT / raw).resolve() == ROOT / raw and (ROOT / raw).is_file())


class Report:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def err(self, where, msg):
        self.errors.append(f"{where}: {msg}")

    def warn(self, where, msg):
        self.warnings.append(f"{where}: {msg}")


def rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def read_lines(path: Path, rep: Report | None = None) -> list[str]:
    """读笔记；读不了（目录、非 UTF-8、权限）报一行错并返回空，不让整次校验崩掉。"""
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        if rep is not None:
            rep.err(rel(path), f"读不了文件（{exc.__class__.__name__}）：先修这个文件")
        return []


def nonempty(lines: list[str]) -> list[str]:
    return [l for l in lines if l.strip()]


def h1_of(lines: list[str]) -> str | None:
    for line in lines:
        if line.startswith("# "):
            return line[2:].strip()
    return None


def h2s_of(lines: list[str]) -> list[str]:
    return [l[3:].strip() for l in lines if l.startswith("## ")]


def is_placeholder(lines: list[str]) -> bool:
    """占位篇：H1 + 恰好一句话，别的什么都没有。"""
    body = nonempty(lines)
    return (len(body) == 2
            and body[0].startswith("# ")
            and not body[1].lstrip().startswith(("#", "```", "~~~"))
            and not any(word in body[1] for word in ("待补", "TODO")))


def body_problem(lines: list[str]) -> str | None:
    """只确定有无正文和来源，不在这里推断知识覆盖或练习质量。"""
    if not lines or not lines[0].startswith("# ") or not lines[0][2:].strip():
        return "首行须为语法专题标题"
    fence = ""
    section = ""
    has_content = has_source = False
    for line in lines[1:]:
        text = line.strip()
        if fence:
            if text.startswith(fence) and not text.strip(fence[0]):
                fence = ""
            elif text:
                has_content = True
            continue
        opening = re.match(r"^(`{3,}|~{3,})", text)
        if opening:
            fence = opening.group(1)
        elif line.startswith("# "):
            return "正文只能有一个一级标题"
        elif line.startswith("## "):
            if section == "参考资料":
                return "参考资料只能在末尾出现一次"
            if section and not has_content:
                return f"正文主节「{section}」为空"
            title = line[3:].strip()
            if not title or (title == "参考资料" and not section):
                return "缺少有效的正文主节"
            section, has_content = title, False
        elif section == "参考资料" and (line.startswith("#") or opening):
            return "参考资料只能包含来源行，不能追加标题或代码块"
        elif text and not text.startswith("#"):
            if section == "参考资料":
                if SOURCE_EVIDENCE_RE.search(text):
                    has_source = True
                else:
                    return "参考资料只能写来源条目，补充链接、页码、版次、年份或未核实说明"
            elif text not in ("待补", "TODO"):
                has_content = True
    if fence:
        return "代码块未闭合"
    if section != "参考资料":
        return "应以 `## 参考资料` 收尾"
    if not has_source:
        return "参考资料缺少来源或未核实说明"
    return None


def is_complete(lines: list[str]) -> bool:
    """只表示正文结构成立。验证和评审需要另行核实证据。"""
    return body_problem(lines) is None


# ---------- 分类树扫描 ----------

def skipped(path: Path) -> bool:
    return path.name in SKIP_DIRS or any(p.name in SKIP_DIRS for p in path.parents)


def domain_trees(domain: Path) -> list[Path]:
    """只返回需要在分类表登记的根。下一级由父目录登记。"""
    trees = {p.parent for p in domain.rglob("目录.md")
             if p.parent != domain and p.is_file() and not skipped(p)}
    return sorted(p for p in trees if p.parent not in trees)


def loose_notes(domain: Path) -> list[Path]:
    """树外的单篇：分类根或分组目录里的 `.md`，不含分类目录与母篇。"""
    trees = set(domain_trees(domain))
    return [p for p in sorted(domain.rglob("*.md"))
            if p.name != "目录.md"
            and not skipped(p)
            and not any(parent in trees for parent in p.parents)]


def dirs_without_index(domain: Path) -> list[Path]:
    """没有母篇、却直接放着单篇的目录：要么建树，要么这些单篇登记进分类目录。"""
    out = []
    for d in sorted(p for p in domain.rglob("*") if p.is_dir() and not skipped(p)):
        if (d / "目录.md").is_file():
            continue
        if any(p.suffix == ".md" for p in d.iterdir() if p.is_file()):
            out.append(d)
    return out


def empty_dirs(domain: Path) -> list[Path]:
    """一个文件都没有的目录：通常是刚建的落点，还没开始写。"""
    return [d for d in sorted(p for p in domain.rglob("*") if p.is_dir() and not skipped(p))
            if not (d / "目录.md").is_file() and not any(d.iterdir())]


# ---------- 分类目录 ----------

def topic_path_problem(domain: Path, target: Path) -> str | None:
    """分类只登记独立单篇和母篇。已在一棵树下的子篇不能再计为同级主题。"""
    if not target.is_relative_to(domain) or ".." in target.parts or skipped(target):
        return "落点不在当前分类"
    if target == domain / "目录.md":
        return "分类目录不能登记为主题"
    if target.is_file() and target.suffix != ".md":
        return "主题落点必须是 Markdown 文件"
    for parent in target.parents:
        if parent == domain:
            break
        if parent == target.parent and target.name == "目录.md":
            continue
        if (parent / "目录.md").is_file():
            return "已有母篇的子篇或子树不能重复登记为分类主题"
    return None


def parse_index(domain: Path, rep: Report) -> list[dict]:
    """只记录主题表中的实际行号，不按整行文本替换其他章节。"""
    index = domain / "目录.md"
    if not index.exists():
        rep.err(rel(domain), "缺少分类目录 目录.md")
        return []
    lines = read_lines(index, rep)
    want_h1 = f"{domain.name} · 目录"
    if h1_of(lines) != want_h1:
        rep.err(rel(index), f"分类目录 H1 应为 「# {want_h1}」，实际是 「{h1_of(lines)}」")

    rows, in_table, seen_header, data_lines = [], False, False, 0
    for number, line in enumerate(lines):
        if line.startswith("## "):
            in_table = line.strip() == "## 主题"
            continue
        if not in_table or not line.startswith("|"):
            continue
        if set(line.replace("|", "").strip()) <= set("-: "):
            continue
        if not seen_header:
            separator = lines[number + 1] if number + 1 < len(lines) else ""
            parts = separator.strip().strip("|").split("|")
            if len(parts) != 4 or not all(re.fullmatch(r":?-{3,}:?", part.strip()) for part in parts):
                rep.err(rel(index), "主题表缺少四列分隔行")
            if [c.strip() for c in line.strip().strip("|").split("|")] != ["主题", "状态", "篇数", "落点"]:
                rep.err(rel(index), "表头应为 主题 / 状态 / 篇数 / 落点")
            seen_header = True
            continue
        data_lines += 1
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 4:
            rep.err(rel(index), f"主题表每行要 4 列：{line}")
            continue
        name, state, count, target = cells
        if not valid_name(name):
            rep.err(rel(index), f"主题名不合规：{name}")
            continue
        m = re.search(r"\]\((grammar/[^)]+)\)", target)
        if not m:
            rep.err(rel(index), f"主题「{name}」的落点列没有链接")
            continue
        path = m.group(1)
        problem = topic_path_problem(domain, ROOT / path)
        if problem:
            rep.err(rel(index), f"{problem}：{path}")
            continue
        if any(row["name"] == name or row["path"] == path for row in rows):
            rep.err(rel(index), f"主题名或落点重复：{name} {path}")
            continue
        rows.append({"name": name, "state": state, "count": count,
                     "path": path, "number": number})
    if lines.count("## 主题") != 1:
        rep.err(rel(index), "分类目录必须有且只有一个「## 主题」")
    if not seen_header:
        rep.err(rel(index), "「## 主题」表没找到，先按 references/outline.md 补表头")
    elif not rows and data_lines:
        rep.err(rel(index), "「## 主题」表的行解析不出来：每行要 4 列（主题 / 状态 / 篇数 / 落点）")
    elif not rows:
        rep.warn(rel(index), "「## 主题」表还没有主题：分类刚开始，用 register 登记第一个主题")
    return rows


def check_index_row(row: dict, domain: Path, rep: Report) -> tuple[str, int, int] | None:
    """返回 (状态, 子篇数, 已成文数)；落点不可用返回 None。"""
    idx = rel(domain / "目录.md")
    target = ROOT / row["path"]
    if not target.exists():
        rep.err(idx, f"主题「{row['name']}」落点不存在：{row['path']}")
        return None
    if target.is_dir():
        rep.err(idx, f"主题「{row['name']}」落点写成了目录 {row['path']}："
                     f"要写母篇文件 {row['path'].rstrip('/')}/目录.md")
        return None

    state = row["state"].strip()
    if target.name == "目录.md":
        subs = ordered_subs(target.parent)
        done = sum(1 for p in subs if is_complete(read_lines(p, rep)))
        todo = len(subs) - done
        actual = STATE_SKELETON if done == 0 else (STATE_BUILT if todo == 0 else STATE_WIP)
        total = len(subs)
    else:
        lines = read_lines(target, rep)
        if is_placeholder(lines):
            actual, total, done, todo = STATE_SINGLE, 1, 0, 1
        elif is_complete(lines):
            actual, total, done, todo = STATE_BUILT, 1, 1, 0
        else:
            # 半成品按「没补完」算，具体错误由 check_single 报
            actual, total, done, todo = STATE_SINGLE, 1, 0, 1

    if state != STATE_LABEL[actual]:
        rep.err(idx, f"主题「{row['name']}」状态写的是 {state}，实际是 {actual}")
    m = re.match(r"\d+", row["count"])
    if not m:
        rep.err(idx, f"主题「{row['name']}」缺少有效的篇数")
    elif int(m.group()) != total:
        rep.err(idx, f"主题「{row['name']}」篇数写的是 {m.group()}，实际 {total}")
    completed = re.search(r"(\d+)\s*篇已(?:成文|补全)", row["count"])
    if completed and int(completed.group(1)) != done:
        rep.err(idx, f"主题「{row['name']}」已成文篇数不符，实际 {done}")
    if completed is None and actual == STATE_WIP:
        rep.err(idx, "在建主题缺少已成文篇数，请运行 sync")
    return actual, total, done


def body_lines_after_h1(lines: list[str]) -> list[str]:
    """母篇去掉 H1 之后的正文行：分组直接平铺在这里，不套「子篇」一层。"""
    for i, line in enumerate(lines):
        if line.startswith("# "):
            return lines[i + 1:]
    return []


def complete_notes(tdir: Path) -> dict[Path, int]:
    """本树里已补全的子篇及其行数。"""
    return {
        p: len(read_lines(p))
        for p in sorted(tdir.glob("*.md"))
        if p.name != "目录.md" and is_complete(read_lines(p))
    }


def branch_children(tdir: Path, lines: list[str], rep: Report | None = None) -> list[Path] | None:
    """分支只收指向直属子目录的首链接。None 表示当前目录直接收笔记。"""
    index = tdir / "目录.md"
    heads = h2s_of(lines)
    if BRANCH not in heads:
        return None

    def fail(message: str) -> None:
        if rep is not None:
            rep.err(rel(index), message)

    if heads != [BRANCH]:
        fail("子主题目录只允许一个「## 子主题」，不能混入档位或其他标题")
    children: list[Path] = []
    started = False
    for line in body_lines_after_h1(lines):
        if line.strip() == f"## {BRANCH}":
            started = True
            continue
        if ENTRY_DECL_RE.match(line.strip()):
            fail("子主题目录由首条决定顺序，入口声明只能写在按档位分组的目录中")
        entry = ENTRY_RE.match(line)
        if not entry:
            if LIST_ITEM_RE.match(line):
                fail(f"子主题条目须使用仓库相对路径：{line.strip()}")
            continue
        name, raw = entry.groups()
        target = ROOT / raw
        child = target.parent
        if not started:
            fail(f"子主题条目在标题之前：{raw}")
        if (target.name != "目录.md" or child.parent != tdir or child.name in {"..", *SKIP_DIRS}
                or child.is_symlink() or target.is_symlink() or rel(target) != raw):
            fail(f"子主题必须指向直属子目录的目录.md：{raw}")
            continue
        if not target.is_file():
            fail(f"子主题目录不存在：{raw}")
            continue
        if child in children:
            fail(f"子主题重复登记：{raw}")
            continue
        if name != child.name:
            fail(f"子主题名称与目录名不一致：{name} / {child.name}")
        if not line.partition(" — ")[2].strip():
            fail(f"子主题缺少范围说明：{raw}")
        children.append(child)
    if len(children) < 2:
        fail("子主题目录至少要有两个独立子主题")
    return children


def leaf_dirs(tdir: Path) -> Iterator[Path]:
    """按每层的目录顺序遍历最终分档目录，不沿正文引用递归。"""
    children = branch_children(tdir, read_lines(tdir / "目录.md"))
    if children is None:
        yield tdir
    else:
        for child in children:
            yield from leaf_dirs(child)


def ordered_subs(tdir: Path) -> list[Path]:
    return [path for leaf in leaf_dirs(tdir) for path in ordered_leaf_notes(leaf)]


def ordered_leaf_notes(tdir: Path) -> list[Path]:
    """子篇按母篇登记顺序排列；没登记的按文件名兜底，保证不丢篇。"""
    index = tdir / "目录.md"
    order: list[Path] = []
    if index.exists():
        for line in body_lines_after_h1(read_lines(index)):
            # 显式入口仍优先。条目说明中的其它链接不改变补全顺序。
            m = LINK_RE.search(line) if ENTRY_DECL_RE.match(line.strip()) else ENTRY_RE.match(line)
            if m:
                path = ROOT / m.group(2)
                if path.is_file() and path.suffix == ".md" and path != index and path.parent == tdir and path not in order:
                    order.append(path)
    order += sorted(p for p in tdir.glob("*.md")
                    if p.name != "目录.md" and p not in order)
    return order


def parse_groups(sub_lines: list[str], index: Path, rep: Report) -> dict[str, str]:
    """按目录条目收集子篇的唯一分组。入口声明和说明里的引用不参与定档。"""
    seen: list[str] = []
    members: dict[str, str] = {}
    current: str | None = None
    for line in sub_lines:
        if line.startswith("## "):
            name = line[3:].strip()
            if name not in GROUPS:
                rep.err(rel(index),
                        f"分组「{name}」不是四层之一：只能写 ## 入门 / ## 中阶 / "
                        f"## 高阶 / ## 原理，不套一层「子篇」、不加括号后缀")
            elif name in seen:
                rep.err(rel(index), f"分组「{name}」重复出现")
            if name not in seen:
                seen.append(name)
            current = name
            continue
        entry = ENTRY_RE.match(line)
        if not entry:
            if LIST_ITEM_RE.match(line):
                rep.err(rel(index), f"子篇条目须使用仓库相对路径：{line.strip()}")
            continue
        target = entry.group(2)
        if current is None:
            rep.err(rel(index), f"子篇不在任何分组里：{target}（放进 ## 入门 / ## 中阶 / ## 高阶 / ## 原理）")
        elif target in members:
            rep.err(rel(index), f"子篇重复登记：{target}（首次在「{members[target]}」，再次在「{current}」）")
        else:
            members[target] = current
    order = [g for g in seen if g in GROUPS]
    if order != [g for g in GROUPS if g in order]:
        rep.err(rel(index),
                "分组顺序不对：应为 入门 → 中阶 → 高阶 → 原理，实际是 " + " → ".join(order))
    return members


def check_theme_dir(tdir: Path, rep: Report) -> None:
    index = tdir / "目录.md"
    if not index.exists():
        rep.err(rel(tdir), "有子文件却没有母篇 目录.md（要么建母篇，要么把这个目录里的单篇登记进分类目录）")
        return
    lines = read_lines(index, rep)
    if h1_of(lines) != f"{tdir.name} · 目录":
        rep.err(rel(index), f"H1 应为 「# {tdir.name} · 目录」，实际是 「{h1_of(lines)}」")

    children = branch_children(tdir, lines, rep)
    for folder in tdir.iterdir():
        if (folder.is_dir() and not skipped(folder) and folder not in (children or [])
                and (folder.is_symlink() or any(folder.rglob("*.md")))):
            rep.err(rel(index), f"子主题未登记：{rel(folder)}，请在上级使用「## 子主题」")
    if children is not None:
        for note in tdir.glob("*.md"):
            if note != index:
                rep.err(rel(index), f"子主题目录不能混放笔记：{note.name}")
        for child in children:
            check_theme_dir(child, rep)
        return

    sub_lines = body_lines_after_h1(lines)
    if not any(line.startswith("## ") for line in sub_lines):
        rep.err(rel(index), "缺少四层分组：子篇要放进 ## 入门 / ## 中阶 / ## 高阶 / ## 原理")
        return

    members = parse_groups(sub_lines, index, rep)
    if len(members) < 2:
        rep.warn(rel(index), f"只登记了 {len(members)} 篇子篇，少于 2 篇不值得拆")

    # 每条子篇：文件在不在、H1 与目录里的标题对不对得上（不要求条目带「 — 一句话」）
    entry_scope: dict[str, str] = {}
    for line in sub_lines:
        m = ENTRY_RE.match(line)
        if not m:
            continue
        title, target = m.groups()
        if line.partition(" — ")[2].strip():
            entry_scope[target] = line.split(" — ", 1)[1].strip()
        else:
            rep.err(rel(index), f"条目缺一句话说明：{line.strip()}")
        path = ROOT / target
        if (path.parent != tdir or path == index or path.suffix != ".md"
                or path.is_symlink() or rel(path) != target):
            rep.err(rel(index), f"子篇条目必须指向同目录的笔记，跨主题链接写在说明里：{target}")
            continue
        if not path.is_file():
            rep.err(rel(index), f"子篇「{title}」指向不存在的文件：{target}")
            continue
        child = read_lines(path)
        sub_h1 = h1_of(child)
        if sub_h1 and sub_h1.replace(" ", "") != title.replace(" ", ""):
            rep.warn(rel(path), f"H1「{sub_h1}」与目录里的标题「{title}」不一致")
        if is_placeholder(child) and target in entry_scope:
            if nonempty(child)[1].strip().removesuffix("。") != entry_scope[target].removesuffix("。"):
                rep.err(rel(path), f"占位范围与母篇不一致，核对后按 {rel(index)} 的条目同步")

    # 入口：默认就是 `## 入门` 的第一条（列表顺序即阅读顺序），不必写进目录；
    # 只有想从别的篇开始读时才写一行 `入口：[篇名](…)`，写错了才拦。
    done = complete_notes(tdir)
    if not done and "入门" not in members.values():
        rep.err(rel(index), "缺少入门任务，不能用辨析、纠错或原理代替使用入口")
    declarations = [m for line in lines if (m := ENTRY_DECL_RE.match(line.strip()))]
    if len(declarations) > 1:
        rep.err(rel(index), "只能声明一个入口")
    decl = declarations[0] if declarations else None
    entry: Path | None = None
    if decl:
        value = decl.group(1).strip()
        m = re.search(r"\[([^\]]+)\]\((grammar/[^)]+\.md)\)", value)
        if not m:
            rep.err(rel(index),
                    "「入口：」后必须是子篇链接（默认从 `## 入门` 第一篇读，不需要写这一行）")
        else:
            target = m.group(2)
            path = ROOT / target
            group = members.get(target)
            if not path.is_file():
                rep.err(rel(index), f"入口指向不存在的文件：{target}")
            elif group is None:
                rep.err(rel(index), f"入口篇未登记在「## 入门」分组：{target}")
            elif group != "入门":
                rep.err(rel(index),
                        f"入口篇在「## {group}」分组里：入口只能放进「## 入门」"
                        f"（读者第一次点进来的那篇必须是「只要求会用」的一篇）")
            else:
                entry = path
    if entry is None:
        entry = next((ROOT / target for target, group in members.items() if group == "入门"), None)

    if done and entry is None:
        rep.err(rel(index), "树里已有补全的篇，但 `## 入门` 里没有可当入口的篇："
                            "把只要求会用的那一篇放进 `## 入门`")
    elif decl and entry is not None and entry not in done:
        rep.err(rel(index), "显式入口必须指向已成文的入门篇")
    elif entry is not None and entry not in done and done:
        rep.warn(rel(index),
                 f"入口还是占位篇：{rel(entry)}（默认入口是 `## 入门` 第一篇，读者点进去只有一句话）")
    elif done and len(done) >= 2 and entry is not None:
        others = [n for p, n in done.items() if p != entry]
        if others and len(read_lines(entry)) > max(others):
            rep.warn(rel(index),
                     f"入口是树里最长的一篇：{rel(entry)}"
                     f"（{len(read_lines(entry))} 行，其它已补全篇最长 "
                     f"{max(others)} 行）——入口应是最浅的一篇，不是深挖篇")

    for p in sorted(tdir.glob("*.md")):
        if p.name == "目录.md":
            continue
        if rel(p) not in members:
            rep.err(rel(index), f"子篇未登记：{rel(p)}")
        check_sub_note(p, rep)
        if is_complete(read_lines(p)):
            check_depth_budget(p, members.get(rel(p)), rep)
            check_scope_overlap(p, tdir, entry_scope.get(rel(p), ""), rep, entry_scope)


def check_sub_note(path: Path, rep: Report) -> None:
    """子篇只能是占位或符合正文结构的笔记。"""
    lines = read_lines(path, rep)
    h1 = h1_of(lines)
    if not h1:
        rep.err(rel(path), "缺 H1：应写 「# <篇名>」")
        return
    if not lines[0].startswith("# "):
        rep.err(rel(path), "首行须为语法专题标题")
        return
    problem = body_problem(lines)
    if problem is None:
        opening = opening_problem(lines)
        if opening:
            rep.err(rel(path), opening)
        check_content_quality(path, lines, rep)
        return
    text = "\n".join(lines)
    if "TODO" in text or "待补" in text:
        rep.err(rel(path), "占位篇里出现 TODO / 待补：占位只能是一句话")
        return
    if not is_placeholder(lines):
        if h2s_of(lines):
            rep.err(rel(path), f"既不是占位也不是完整篇（{problem}）")
        else:
            left = len(nonempty(lines)) - 2
            rep.err(rel(path),
                    f"占位只能 H1 + 一句话，正文多出 {left} 行：补全就写完整篇，没开始就只留一句话")


def check_single(path: Path, rep: Report) -> None:
    check_sub_note(path, rep)


def opening_problem(lines: list[str]) -> str | None:
    """成文开头的一行简介：H1 之后一行「> 学什么：…」，说完读完能独立做什么。"""
    head: list[str] = []
    for line in lines[1:]:
        if line.strip():
            head.append(line)
        if len(head) == 3:
            break
    if not head:
        return None
    match = OPENING_RE.match(head[0].strip())
    if match is None:
        return "开头缺一行「> 学什么：…」简介（H1 之后、第一个二级标题之前），一句话说清读完能独立做什么"
    text = match.group(1).strip()
    if not text:
        return "「> 学什么：」冒号后面要写一句"
    if len(text) > OPENING_MAX:
        return f"「> 学什么：」写了 {len(text)} 字，上限 {OPENING_MAX} 字"
    rest = head[1:]
    if rest and LEGEND_RE.match(rest[0].strip()):
        rest = rest[1:]
    if rest and not rest[0].startswith("## "):
        return "「> 学什么：」只能一行，紧跟着的图例「> 图标：…」也只占一行，下一行直接进二级标题"
    return None


def has_table(lines: list[str]) -> bool:
    """正文里有 Markdown 管道表（表头一行紧接分隔行）。"""
    return any(TABLE_ROW_RE.match(line) and TABLE_SEP_RE.match(lines[index + 1])
               for index, line in enumerate(lines[:-1]))


def table_less_articles(root: Path) -> list[Path]:
    """成文正文里没有表格的篇：汇总成一条提示，不逐篇报警告（规则先于存量，逐篇报会把老篇全刷成警告）。"""
    bare = []
    for path in sorted(root.rglob("*.md")):
        if skipped(path) or not path.is_file() or path.name == "目录.md":
            continue
        lines = read_lines(path)
        if is_placeholder(lines) or not h2s_of(lines) or has_table(lines):
            continue
        bare.append(path)
    return bare


def quality_hints(lines: list[str]) -> list[str]:
    """只识别篇内的可见证据。例句是否自然、答案能否推导仍由人工复核。"""
    body = "\n".join(lines).rsplit("## 参考资料", 1)[0]
    hints = []
    if not re.search(r"[A-Za-z]+(?:['’-][A-Za-z]+)?\s+[A-Za-z]+", body):
        hints.append("未找到英文例句")
    if not re.search(r"^## .*?(练习|试试|自测|造句|挑战|迁移|应用)", body, re.M):
        hints.append("核对是否有独立练习")
    if not re.search(r"^## .*?(答案|解析|参考表达|参考解答|解答)", body, re.M):
        hints.append("核对是否有答案和理由")
    return hints


def check_content_quality(path: Path, lines: list[str], rep: Report) -> None:
    figure = figure_problem(lines)
    if figure:
        rep.err(rel(path), figure)
    for problem in icon_problems(lines):
        rep.err(rel(path), problem)
    for hint in figure_width_hints(lines) + icon_hints(lines) + quality_hints(lines):
        rep.warn(rel(path), hint)


def prose_lines(lines: list[str]) -> Iterator[str]:
    """去掉围栏里的行：纯文本图里允许画箭头和符号，不按正文图标管。"""
    fenced = False
    for line in lines:
        if re.match(r"^(`{3,}|~{3,})", line.strip()):
            fenced = not fenced
            continue
        if not fenced:
            yield line


def icon_problems(lines: list[str]) -> list[str]:
    """图标只管位置和兼职：H1、句中、参考资料三处不能放；一枚图标只担一件事。"""
    problems: list[str] = []
    in_sources = False
    section_icons: set[str] = set()
    inline_icons: set[str] = set()
    for line in prose_lines(lines):
        text = line.strip()
        if LEGEND_RE.match(text):
            continue
        if text.startswith("## "):
            in_sources = text == "## 参考资料"
        marks = ICON_PICTO_RE.findall(line)
        if not marks:
            continue
        if in_sources:
            problems.append("参考资料区不写图标")
            continue
        level = len(text) - len(text.lstrip("#")) if text.startswith("#") else 0
        if level == 1:
            problems.append("H1 要和目录里的标题对得上，不放图标：节标记写进二级标题行首")
        elif level >= 2:
            body = text.lstrip("#").strip()
            if body.startswith(tuple(marks)):
                section_icons.update(marks)
            else:
                problems.append("图标只写在标题行首、例句行首或表格格首：句中的图标挪到行首，或删掉")
        elif text.startswith("|"):
            inline_icons.update(marks)
        elif text.startswith(tuple(marks)):
            inline_icons.update(marks)
        else:
            problems.append("图标只写在标题行首、例句行首或表格格首：句中的图标挪到行首，或删掉")
    both = sorted(section_icons & inline_icons)
    if both:
        problems.append(f"「{both[0]}」既当节标记又当行首标记：一枚图标只担一件事，换一枚")
    return list(dict.fromkeys(problems))


def icon_hints(lines: list[str]) -> list[str]:
    """图标用了多少、要不要图例、❌ 有没有配 ✅——只提示，含义是否贴切仍归评审。"""
    body = list(prose_lines(lines))
    legend = any(LEGEND_RE.match(line.strip()) for line in body)
    kinds: dict[str, int] = {}
    total = 0
    for line in body:
        text = line.strip()
        if LEGEND_RE.match(text):
            continue
        marks = ICON_PICTO_RE.findall(line)
        for mark in marks:
            kinds[mark] = kinds.get(mark, 0) + 1
        total += len(marks)
    hints = []
    if len(kinds) >= LEGEND_MIN_KINDS and not legend:
        hints.append(f"用了 {len(kinds)} 种图标却没写图例：在「> 学什么：」下一行补一行 "
                     "「> 图标：🧩 判据 · 🎯 练习」，读者不必猜")
    if total > ICON_MAX_TOTAL:
        hints.append(f"图标共 {total} 处：回读一遍，删掉不承担判定的")
    if ICON_WRONG in kinds and ICON_RIGHT not in kinds:
        hints.append(f"标了 {ICON_WRONG} 却没配 {ICON_RIGHT} 的改对句：成对出现，读者才看得见两句差在哪")
    return hints


def figure_problem(lines: list[str]) -> str | None:
    """正文的图只能是纯文本图：Mermaid / SVG / 图片都读不出、也进不了 diff。"""
    for line in lines:
        text = line.strip()
        if FIGURE_FENCE_RE.match(text):
            return "正文出现非纯文本图（mermaid / svg）：改用 ```text 围栏里的纯文本图"
        if FIGURE_IMAGE_RE.search(line):
            return "正文不能贴图片：并排的内容写成表格，位置和嵌套关系写成 ```text 纯文本图"
    return None


def text_fence_blocks(lines: list[str]) -> list[list[str]]:
    """取出 ```text 围栏里的内容，一个块一组行。"""
    blocks: list[list[str]] = []
    current: list[str] | None = None
    for line in lines:
        text = line.strip()
        if current is None:
            if re.match(r"^(`{3,}|~{3,})\s*text\s*$", text, re.IGNORECASE):
                current = []
            continue
        if re.match(r"^(`{3,}|~{3,})\s*$", text):
            blocks.append(current)
            current = None
            continue
        current.append(line)
    return blocks


def display_width(text: str) -> int:
    """按渲染宽度算：全角字符占两格。"""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def figure_width_hints(lines: list[str]) -> list[str]:
    """图太宽会在窄屏上折行，折了就说不清标签压的是哪一截。"""
    for block in text_fence_blocks(lines):
        widest = max((display_width(line.rstrip()) for line in block), default=0)
        if widest > FIGURE_MAX_WIDTH:
            return [f"纯文本图有一行宽 {widest} 格（上限 {FIGURE_MAX_WIDTH}）："
                    "把句子拆成两段画，或去掉多余的分隔线"]
    return []


def scope_sentence(path: Path) -> str:
    """占位篇的那一句话范围（H1 之后第一行正文）。"""
    body = nonempty(read_lines(path))
    return body[1] if len(body) >= 2 else ""


def scope_terms(text: str) -> list[str]:
    """把一句话范围切成人能认的主题词：先按标点切，再在「怎么 / 什么 / 如何」处断。"""
    terms: list[str] = []
    for frag in SCOPE_SPLIT_RE.split(text):
        for piece in SCOPE_CUT_RE.split(frag):
            piece = piece.strip(" —`「」『』“”'\"·")
            if len(piece) < 2 or piece in SCOPE_STOP or piece in terms:
                continue
            terms.append(piece)
    return terms


def check_depth_budget(path: Path, group: str | None, rep: Report) -> None:
    """按母篇的分组提示体量超限，篇幅本身不决定档位。"""
    budget = DEPTH_BUDGET.get(group or "")
    if budget is None:
        return
    max_sections, max_lines = budget
    lines = read_lines(path)
    sections = [h for h in h2s_of(lines) if h != "参考资料"]
    if len(sections) > max_sections:
        rep.warn(rel(path),
                 f"在「## {group}」档却写了 {len(sections)} 个主节（上限 {max_sections}）："
                 "对照本档任务检查是否有重复或偏题的内容")
    if len(lines) > max_lines:
        rep.warn(rel(path),
                 f"在「## {group}」档却写了 {len(lines)} 行（上限 {max_lines}）："
                 "对照本档任务检查是否有重复或偏题的内容")


def check_scope_overlap(path: Path, tdir: Path, own_scope: str, rep: Report,
                        sibling_scope: dict[str, str] | None = None) -> None:
    """同目录有专门讲 X 的篇，本篇的二级标题却把 X 当一节的主题：本篇越界，或兄弟篇选题重复。

    X 取兄弟篇的**标题**；占位篇只有标题可用，已补全篇再加上母篇给它写的那一句话范围
    （补全后一句话仍在，是它对自己边界的承诺）。X 已经写进本篇自己的范围或标题时跳过——
    同一主题在入门篇里作为一句基本用法出现是允许的。
    """
    lines = read_lines(path)
    heads = [h for h in h2s_of(lines) if h != "参考资料"]
    if not heads:
        return
    own = own_scope + (h1_of(lines) or "")
    for other in sorted(tdir.glob("*.md")):
        if other == path or other.name == "目录.md":
            continue
        other_lines = read_lines(other)
        title = (h1_of(other_lines) or other.stem).strip()
        terms = scope_terms(title) + [title]
        if not is_placeholder(other_lines) and sibling_scope:
            scope = sibling_scope.get(rel(other), "")
            if scope:
                terms += scope_terms(scope) + [scope]
        for term in terms:
            if len(term) < 2 or term in own:
                continue
            if any(term in h for h in heads):
                rep.warn(rel(path),
                         f"二级标题里出现「{term}」，而同目录的《{title}》专门讲这个："
                         "对照两篇的任务核实是否重复，保留本篇需要的部分")
                break


def check_links(rep: Report, root: Path) -> None:
    for path in sorted(root.rglob("*.md")):
        if skipped(path) or not path.is_file():
            continue
        for m in LINK_RE.finditer(path.read_text(encoding="utf-8", errors="ignore")):
            if not valid_link(m.group(2)):
                rep.err(rel(path), f"死链：{m.group(2)}")


GRAMMAR_INDEX_H1 = "grammar · 目录"
GRAMMAR_INDEX_GROUP = "## 分类"


def grammar_domains() -> list[Path]:
    """grammar/ 下已有领域目录的一级分类，按目录名排序。"""
    if not GRAMMAR.is_dir():
        return []
    return sorted(p for p in GRAMMAR.iterdir()
                  if p.is_dir() and not skipped(p) and (p / "目录.md").is_file())


def check_root_index(rep: Report) -> None:
    """grammar/ 根引导目录：每个语法分类一行，指向该分类的目录。"""
    live = grammar_domains()
    if not live:
        return
    if not ROOT_INDEX.is_file():
        rep.err(rel(GRAMMAR), "缺少根引导目录 grammar/目录.md：每个语法分类一行，链接到 grammar/<分类>/目录.md")
        return
    lines = read_lines(ROOT_INDEX, rep)
    if h1_of(lines) != GRAMMAR_INDEX_H1:
        rep.err(rel(ROOT_INDEX), f"根引导目录 H1 应为 「# {GRAMMAR_INDEX_H1}」，实际是 「{h1_of(lines)}」")
    listed: dict[str, str] = {}
    in_group = False
    for number, text in enumerate(lines[1:], start=2):
        if text.startswith("## "):
            in_group = text.strip() == GRAMMAR_INDEX_GROUP
            continue
        if not in_group or not text.strip():
            continue
        entry = ENTRY_RE.match(text)
        if entry is None:
            rep.err(f"{rel(ROOT_INDEX)}:{number}",
                    "「## 分类」里每条写成 - [分类](grammar/<分类>/目录.md) — 一句话")
            continue
        target = entry.group(2)
        if not target.startswith("grammar/") or not target.endswith("/目录.md") \
                or target.count("/") != 2:
            rep.err(f"{rel(ROOT_INDEX)}:{number}",
                    f"分类条目要指向 grammar/<分类>/目录.md，实际是 {target}")
            continue
        name = target.split("/")[1]
        if entry.group(1) != name:
            rep.err(f"{rel(ROOT_INDEX)}:{number}",
                    f"条目标题「{entry.group(1)}」与路径里的分类「{name}」不一致")
        if name in listed:
            rep.err(f"{rel(ROOT_INDEX)}:{number}", f"分类「{name}」重复登记")
        listed[name] = target
        if " — " not in text:
            rep.warn(f"{rel(ROOT_INDEX)}:{number}", "条目缺「 — 」后的一句话说明")
        elif not valid_link(target):
            rep.err(f"{rel(ROOT_INDEX)}:{number}", f"分类目录不存在或不是有效链接：{target}")
    for domain in live:
        if domain.name not in listed:
            rep.err(rel(ROOT_INDEX), f"分类「{domain.name}」没登记进根引导目录 grammar/目录.md")
    for name in listed:
        if not (GRAMMAR / name).is_dir():
            rep.err(rel(ROOT_INDEX), f"登记了不存在的分类「{name}」")


def run_check(domain_filter: str | None) -> int:
    rep = Report()
    key = domain_filter
    domains = [GRAMMAR / key] if key else sorted(
        p for p in GRAMMAR.iterdir() if p.is_dir() and p.name not in SKIP_DIRS)
    for domain in domains:
        if not domain.exists():
            rep.err(rel(domain), "分类目录不存在")
            continue
        if not any(domain.iterdir()):
            continue  # 空分类不校验
        rows = parse_index(domain, rep)
        registered: set[str] = set()
        for row in rows:
            registered.add(row["path"])
            check_index_row(row, domain, rep)
        for tdir in domain_trees(domain):
            check_theme_dir(tdir, rep)
            if f"{rel(tdir)}/目录.md" not in registered:
                rep.err(rel(tdir), "主题没登记进分类目录")
        for note in loose_notes(domain):
            check_single(note, rep)
            if rel(note) not in registered:
                rep.err(rel(note), "单篇没登记进分类目录")
        for d in dirs_without_index(domain):
            inside = [p for p in d.iterdir() if p.is_file() and p.suffix == ".md"]
            if any(rel(p) not in registered for p in inside):
                rep.err(rel(d),
                        "有子文件却没有母篇 目录.md（要么建母篇，要么把这个目录里的单篇登记进分类目录）")
        empties = empty_dirs(domain)
        if empties:
            names = "、".join(rel(p) for p in empties[:5])
            more = " 等" if len(empties) > 5 else ""
            rep.warn(rel(domain),
                     f"{len(empties)} 个空目录还没有母篇（未开始）：{names}{more}")

    root = GRAMMAR / key if key else GRAMMAR
    check_root_index(rep)
    check_links(rep, root)
    bare = table_less_articles(root)

    for w in rep.warnings:
        print(f"警告  {w}")
    if bare:
        print(f"提示  {len(bare)} 篇成文正文没有表格：步骤、形式与判据并排摆能省字，"
              "补全或改写时顺手加上（判据见 skills/english-grammar/references/write.md「表格与分行对照」）")
    for e in rep.errors:
        print(f"错误  {e}")
    if rep.errors:
        print(f"\n❌ {len(rep.errors)} 个错误、{len(rep.warnings)} 个警告")
        return 1
    print(f"✅ 结构校验通过（{len(rep.warnings)} 个警告）")
    return 0


def audit_directories(row: dict) -> Iterator[tuple[str, Path]]:
    """审查标识沿用主题名，在后面加上实际子主题路径。"""
    name, target = row["name"], ROOT / row["path"]
    if target.name != "目录.md":
        yield name, target
        return
    for leaf in leaf_dirs(target.parent):
        suffix = leaf.relative_to(target.parent)
        yield (Path(name) / suffix).as_posix(), leaf / "目录.md"


def audit_entries(target: Path) -> Iterator[tuple[Path, str, str]]:
    """产出分档目录内的笔记路径、档位和范围。独立单篇没有固定分组。"""
    if target.name != "目录.md":
        lines = read_lines(target)
        scope = note_audit_scope(lines)
        yield target, "单篇", scope
        return
    group = ""
    for line in body_lines_after_h1(read_lines(target)):
        if line.startswith("## "):
            group = line[3:].strip()
        entry = ENTRY_RE.match(line)
        if entry:
            yield ROOT / entry.group(2), group, line.partition(" — ")[2].strip()


AUDIT_GENERIC_HEADINGS = {
    "判断", "规则", "用法", "说明", "练习", "答案", "参考答案", "参考解答",
    "解析", "练习与答案", "参考资料", "小结", "总结", "常见错误", "延伸练习",
}


def note_audit_scope(lines: list[str]) -> str:
    """为没有母篇范围的一篇文章提取审计线索，优先取开头正文。"""
    body = body_lines_after_h1(lines)
    intro: list[str] = []
    for line in body:
        if line.startswith("## "):
            break
        if line.strip():
            intro.append(line.strip())
    if intro:
        return " ".join(intro)
    headings = [h for h in h2s_of(lines)[:-1] if h not in AUDIT_GENERIC_HEADINGS]
    return "、".join(headings)


# 相似只是线索。按连续字对检索中文，不要求作者给标识符加反引号。
AUDIT_ALIASES = {"进行式": "进行时", "完成式": "完成时", "关系子句": "关系从句",
                 "定语从句": "关系从句", "被动语态": "被动式", "主谓一致性": "主谓一致"}
AUDIT_BREAK = re.compile(
    r"[与和及的或并、，。]|核对|检查|验证|对照|区分|选择|根据|判断|定位|改变|推导|是否|依据|观察|解释|分别|对比|比较")
AUDIT_COMMON = set("确认 结果 任务 条件 一个 一次 变化 练习 句子 例句 表达 语境 说明 改写 "
                   "理由 英语 语法 中文 英文 使用 答案".split())


def audit_text(text: str) -> str:
    for src, dst in AUDIT_ALIASES.items():
        text = text.replace(src, dst)
    return AUDIT_BREAK.sub(" ", text.casefold())


def audit_terms(text: str) -> set[str]:
    terms = set(re.findall(r"[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*", text))
    terms = {t for t in terms if len(t) >= 2}
    for word in re.findall(r"[\u3400-\u9fff]+", text):
        terms.update(word[i:i + 2] for i in range(len(word) - 1))
    return terms - AUDIT_COMMON


class AuditEntry(NamedTuple):
    topic: str
    group: str
    scope: str


def audit_clues(postings: dict[str, list[Path]], domains: dict[Path, str]) -> dict[tuple[Path, Path], set[str]]:
    """倒排表只展开低频词。限制常用词的组合数，小分类保留足够的样本。"""
    sizes = Counter(domains.values())
    clues = defaultdict(set)
    for term, owners in postings.items():
        if len(owners) < 2:
            continue
        local = defaultdict(list)
        for path in owners:
            local[domains[path]].append(path)
        # 域内频率始终按本分类计算，保证 --all 增加跨域比较时不改变原有候选。
        for domain, paths in local.items():
            if len(paths) <= max(12, sizes[domain] ** 0.5):
                for pair in combinations(sorted(paths), 2):
                    clues[pair].add(term)
        if len(local) > 1 and len(owners) <= max(12, len(domains) ** 0.5):
            for a, b in combinations(sorted(owners), 2):
                if domains[a] != domains[b]:
                    clues[a, b].add(term)
    return clues


def audit_matches(entries: dict[Path, AuditEntry], selected: set[str]) -> Iterator[str]:
    """按路径去重。保留同目录候选，筛选分支时也查它在分支外的交叉项。"""
    exact, postings = defaultdict(list), defaultdict(list)
    titles, descriptions, normalized = {}, {}, {}
    domains = {p: p.relative_to(GRAMMAR).parts[0] for p in entries}
    for path, entry in entries.items():
        # 引用同一主讲篇的两篇笔记未必在讲相同的任务。
        scope = LINK_RE.sub("", entry.scope)
        for label, text in (("同名", path.stem), ("同范围", scope)):
            key = re.sub(r"[\W_]+", "", text).casefold()
            if key:
                exact[f"{label} {key}"].append(path)
        for token in re.findall(r"`([^`\n]+)`", scope):
            if len(token.strip()) >= 4:
                exact["共同术语 " + token.strip().casefold()].append(path)
        title, description = audit_text(path.stem), audit_text(scope)
        normalized[path] = title + " " + description
        titles[path], descriptions[path] = audit_terms(title), audit_terms(description)
        for term in titles[path] | descriptions[path]:
            postings[term].append(path)

    pairs = {}
    for label, owners in exact.items():
        for pair in combinations(sorted(set(owners)), 2):
            pairs.setdefault(pair, label)
    for (a, b), shared in audit_clues(postings, domains).items():
        if (a, b) in pairs:
            continue
        if entries[a].topic == entries[b].topic:
            # 同一小节的常用词在全库可能很常见，保留已由稀有词召回的上下文。
            shared = (titles[a] | descriptions[a]) & (titles[b] | descriptions[b])
        in_scope = shared & descriptions[a] & descriptions[b]
        in_title = shared & (titles[a] | titles[b])
        identifiers = {t for t in shared if t.isascii() and len(t) >= 4}
        # 跨档位经常复用同一对象，需要更多共用的任务信息才提示。
        if entries[a].group != entries[b].group and len(in_scope) < 6:
            continue
        same_title = shared & titles[a] & titles[b]
        if not ((same_title and len(in_scope) >= 3)
                or (len(in_scope) >= 5 and (in_title or len(in_scope) >= 7))
                or (identifiers and len(in_scope) >= 2 and len(shared) >= 3)):
            continue
        # 连在一起的多个字对往往只是一个词，合并后再要求独立线索。
        matcher = SequenceMatcher(None, normalized[a], normalized[b], autojunk=False)
        phrases = {part for i, _, n in matcher.get_matching_blocks() if n >= 2
                   for part in normalized[a][i:i+n].split() if audit_terms(part) & shared}
        if len(phrases) >= 3 or (len(phrases) >= 2 and (identifiers or len(in_scope) >= 5)):
            terms = sorted(phrases, key=lambda t: (-len(t), t))
            pairs[a, b] = "相近用语 " + "、".join(terms[:5])
    for (a, b), reason in sorted(pairs.items()):
        left, right = entries[a], entries[b]
        if left.topic not in selected and right.topic not in selected:
            continue
        kind = "同目录" if left.topic == right.topic else "跨主题"
        if domains[a] != domains[b]:
            kind = "跨分类"
        yield f"{kind}候选  {reason}（{left.group} / {right.group}）：{rel(a)}、{rel(b)}"


def run_audit(domain_name: str | None, theme: str | None = None) -> int:
    """None 对应显式 --all，限定分类时不读取其他分类的目录。"""
    key = domain_name
    if key is None and theme is not None:
        print("错误  --theme 需要指定 --domain")
        return 1
    if key is not None and (not key or key in (".", "..", "assets")
                            or Path(key).name != key or not (GRAMMAR / key).is_dir()):
        print(f"错误  分类目录不存在：{domain_name}")
        return 1
    if run_check(key):
        return 1
    domains = [GRAMMAR / key] if key else sorted(p for p in GRAMMAR.glob("*") if p.is_dir() and not skipped(p))
    leaves = []
    for domain in domains:
        if not (domain / "目录.md").is_file():
            continue
        for row in parse_index(domain, Report()):
            for name, path in audit_directories(row):
                leaves.append((name if key else f"{domain.name}/{name}", path))
    selected = {name for name, _ in leaves
                if theme is None or name == theme or name.startswith(theme + "/")}
    if theme is not None and not selected:
        print(f"错误  未登记主题：{theme}")
        return 1

    groups = [*GROUPS, "单篇"]
    print(f"\n{key or '全库'}  正文结构合格数 / 规划篇数")
    print(("主题" if key else "分类") + " | " + " | ".join(groups))
    total, done = Counter(), Counter()
    entries = {}
    evidence = []
    tasks = []
    summaries = {}
    for name, target in leaves:
        label = name if theme is not None else name.partition("/")[0]
        for path, group, scope in audit_entries(target):
            entries[path] = AuditEntry(name, group, scope)
            if name not in selected:
                continue
            counts, ready = summaries.setdefault(label, (Counter(), Counter()))
            counts[group] += 1
            lines = read_lines(path)
            complete = is_complete(lines)
            if theme is not None:
                tasks.append(f"{group}  {'正文' if complete else '占位'}  {rel(path)} — {scope or '范围待核对'}")
            if complete:
                ready[group] += 1
                end = max(i for i, line in enumerate(lines) if line.startswith("## ") and line[3:].strip() == "参考资料")
                hint = "，".join(quality_hints(lines)) or "有例句和练习线索"
                if any("未核实" in line for line in lines[end:]):
                    hint += "，来源未核实"
                evidence.append(f"{rel(path)}（{group}，{hint}）")
    for label, (counts, ready) in summaries.items():
        total.update(counts)
        done.update(ready)
        print(label + " | " + " | ".join(f"{ready[g]}/{counts[g]}" if counts[g] else "—" for g in groups))

    n, completed = sum(total.values()), sum(done.values())
    print(f"共 {n} 篇，正文 {completed} 篇，占位 {n - completed} 篇")
    for task in tasks:
        print(task)
    for item in evidence:
        print(f"正文待复核  {item}")
    for match in audit_matches(entries, selected):
        print(match)
    print("脚本只区分已规划与已成文。已验证需核实任务证据，已评审需复核本档练习和两轮结论。相似条目只供复查。")
    return 0


def cell(text: str, width: int) -> str:
    """按显示宽度补空格（中文算 2 列）。"""
    w = sum(2 if ord(c) > 0x2E80 else 1 for c in text)
    return text + " " * max(0, width - w)


def validated_rows(domain: Path) -> list[dict] | None:
    """先查实际结构，允许索引计数过期。损坏的分支不能从进度中被静默扣除。"""
    rep = Report()
    rows = parse_index(domain, rep)
    registered = {r["path"] for r in rows}
    for path in [*loose_notes(domain), *(d / "目录.md" for d in domain_trees(domain))]:
        if rel(path) not in registered:
            rep.err(rel(path), "主题未登记")
    check_links(rep, domain)
    for row in rows:
        target = ROOT / row["path"]
        if not target.is_file():
            rep.err(rel(domain), f"落点不可用：{row['path']}")
        elif target.name == "目录.md":
            check_theme_dir(target.parent, rep)
        else:
            check_single(target, rep)
    for problem in rep.errors:
        print(f"错误  {problem}")
    return None if rep.errors else rows


def run_status(domain_filter: str | None) -> int:
    key = domain_filter
    domains = [GRAMMAR / key] if key else sorted(
        p for p in GRAMMAR.iterdir() if p.is_dir() and p.name not in SKIP_DIRS)
    for domain in domains:
        if not domain.exists() or not any(domain.iterdir()):
            continue
        rows = validated_rows(domain)
        if rows is None:
            return 1
        print(f"\n# {domain.name}")
        print(cell("主题", 26) + cell("状态", 6) + cell("成文/规划", 12) + "下一篇建议")
        first_todo = None
        for row in rows:
            target = ROOT / row["path"]
            if target.name == "目录.md":
                subs = ordered_subs(target.parent)
                done = [p for p in subs if is_complete(read_lines(p))]
                state = STATE_SKELETON if not done else (STATE_BUILT if len(done) == len(subs) else STATE_WIP)
                # 建议顺序跟母篇登记顺序走（入口分组在最前），不按文件名字典序：
                todo = [p for p in subs if p not in done]
                nxt = rel(todo[0]) if todo else "—"
                if todo and first_todo is None:
                    first_todo = nxt
                print(cell(row["name"], 26) + cell(state, 6) + cell(f"{len(done)}/{len(subs)}", 12) + nxt)
            else:
                done = is_complete(read_lines(target))
                state = STATE_BUILT if done else STATE_SINGLE
                print(cell(row["name"], 26) + cell(state, 6)
                      + cell("1/1" if done else "0/1", 12) + ("—" if done else rel(target)))
                if not done and first_todo is None:
                    first_todo = rel(target)
        empties = empty_dirs(domain)
        if empties:
            print(f"\n另有 {len(empties)} 个空目录还没建母篇（未开始）")
        print(f"\n建议下一篇：{first_todo or ('已登记笔记均已成文' if rows else '尚未登记主题')}")
        print("成文仅表示正文结构合格，验证与评审需另查证据。")
    return 0


STATE_LABEL = {STATE_SKELETON: "🧭 骨架", STATE_WIP: "🚧 在建",
               STATE_BUILT: "✅ 已成文", STATE_SINGLE: "📄 占位"}


def measure(target: Path) -> tuple[str, str]:
    """按磁盘实际内容量出 (状态 emoji, 篇数文本)，口径与 check 一致。"""
    if target.name == "目录.md":
        subs = ordered_subs(target.parent)
        done = sum(1 for p in subs if is_complete(read_lines(p)))
        if not subs:
            return STATE_SKELETON, "0 子篇"
        if done == 0:
            return STATE_SKELETON, f"{len(subs)} 子篇"
        if done == len(subs):
            return STATE_BUILT, f"{len(subs)} 子篇"
        return STATE_WIP, f"{len(subs)} 子篇（{done} 篇已成文）"
    return (STATE_BUILT if is_complete(read_lines(target)) else STATE_SINGLE), "1"


def theme_row(theme: str, target: Path) -> str:
    state, count = measure(target)
    return f"| {theme} | {STATE_LABEL[state]} | {count} | [{theme}]({rel(target)}) |"


def resolve_target(raw_path: str, domain_name: str) -> tuple[Path | None, str]:
    """把 --path 归一成仓库内的落点文件；返回 (路径, 错误说明)。"""
    target = Path(raw_path)
    if ".." in target.parts or (ROOT / target).resolve() != ROOT / target:
        return None, "落点不能经过上级路径或软链"
    if target.is_absolute():
        try:
            target = target.resolve().relative_to(ROOT)
        except ValueError:
            return None, f"路径不在仓库内：{raw_path}"
    target = ROOT / target
    try:
        target.resolve().relative_to(ROOT.resolve())
    except ValueError:
        return None, f"路径不在仓库内：{raw_path}"
    if not target.exists():
        return None, f"落点不存在：{raw_path}（先建文件再登记）"
    if target.is_dir():
        return None, (f"落点必须是文件，不是目录：{raw_path}"
                      f"（母篇写 {raw_path.rstrip('/')}/目录.md）")
    target_rel = rel(target)
    if not valid_link(target_rel) or not target_rel.startswith(f"grammar/{domain_name}/"):
        return None, f"落点不在 grammar/{domain_name}/ 下：{target_rel}"
    problem = topic_path_problem(GRAMMAR / domain_name, target)
    if problem:
        return None, f"{problem}：{target_rel}"
    return target, ""


def check_promotion(old: dict, target: Path, rep: Report) -> None:
    """同名单篇升级时，旧正文仍须在场，并已经逐字复制到一个登记过的子篇。"""
    source = ROOT / old["path"]
    if target.name != "目录.md" or source.name == "目录.md":
        return
    if not source.is_file():
        rep.err(old["path"], "升级前须保留原正文或占位，无法核对继承篇")
        return
    lines = read_lines(source, rep)
    if is_placeholder(lines) and old["state"].startswith(STATE_SINGLE):
        return
    if not is_complete(lines):
        rep.err(old["path"], "原正文不完整，先核对原件再升级")
        return
    original = source.read_bytes()
    children = ordered_subs(target.parent)
    if not any(not p.is_symlink() and not p.samefile(source) and p.read_bytes() == original
               for p in children):
        rep.err(rel(target), "缺少与原正文完全一致的独立子篇，旧登记保持不变")


def save_index(index: Path, original: bytes, lines: list[str]) -> None:
    """保留原换行约定。若解析期间原件已改变，放弃写入。"""
    newline = "\r\n" if b"\r\n" in original else "\n"
    text = newline.join(lines) + (newline if original.endswith(b"\n") else "")
    with NamedTemporaryFile(dir=index.parent, delete=False) as tmp:
        tmp.write(text.encode("utf-8"))
    draft = Path(tmp.name)
    try:
        if index.is_symlink() or index.read_bytes() != original:
            raise ValueError("分类目录已变化，请重新核对后再执行")
        draft.chmod(index.stat().st_mode & 0o777)
        draft.replace(index)
    finally:
        draft.unlink(missing_ok=True)


def update_row(line: str, target: Path, old_path: str | None = None) -> str:
    """只更新状态和篇数。迁移登记时另改首个链接，保留显示标题和备注。"""
    state, count = measure(target)
    cells = line.split("|")
    cells[2:4] = [f" {STATE_LABEL[state]} ", f" {count} "]
    if old_path is not None:
        cells[4] = cells[4].replace(f"]({old_path})", f"]({rel(target)})", 1)
    return "|".join(cells)


def run_register(domain_name: str, theme: str, raw_path: str,
                 after_theme: str | None = None) -> int:
    domain = GRAMMAR / domain_name
    index = domain / "目录.md"
    if not index.exists():
        print(f"错误  分类目录不存在：{rel(index)}（新建分类先自己建这张表）")
        return 1
    target, problem = resolve_target(raw_path, domain_name)
    if target is None:
        print(f"错误  {problem}")
        return 1
    if not valid_name(theme):
        print(f"错误  主题名含非法字符：{theme}")
        return 1

    original = index.read_bytes()
    rep = Report()
    rows = parse_index(domain, rep)
    target_rel = rel(target)
    if target.name == "目录.md":
        check_theme_dir(target.parent, rep)
        if not any(ENTRY_RE.match(line) for line in read_lines(target)):
            rep.err(target_rel, "先创建子篇再登记主题")
        previous = next((row for row in rows if row["name"] == theme), None)
        if previous:
            check_promotion(previous, target, rep)
    else:
        check_single(target, rep)
    if rep.errors:
        for problem in rep.errors:
            print(f"错误  {problem}")
        return 1
    for row in rows:
        if row["name"] == theme and row["path"] == target_rel:
            print(f"已登记  主题「{theme}」→ {row['path']}，不重复插入")
            return 0
        if row["path"] == target_rel and row["name"] != theme:
            print(f"已登记  {target_rel} 已在主题「{row['name']}」名下，不重复插入")
            return 1

    lines = original.decode("utf-8").splitlines()
    for row in rows:
        if row["name"] != theme:
            continue
        i = row["number"]
        lines[i] = update_row(lines[i], target, row["path"])
        save_index(index, original, lines)
        print(f"已更新  主题「{theme}」：{row['path']} → {target_rel}")
        print(f"下一步：python3 skills/english-grammar/scripts/outline.py check --domain {domain_name}")
        return 0

    line = theme_row(theme, target)
    anchor = next((row for row in rows if row["name"] == after_theme), None)
    if after_theme is not None and anchor is None:
        print(f"错误  没有主题「{after_theme}」，无法按学习顺序定位插入位置")
        return 1
    in_table, last_row = False, None
    for i, text in enumerate(lines):
        if text.startswith("## "):
            in_table = text.strip() == "## 主题"
            continue
        # 表头与 `|---|` 分隔行也算表的一部分：新行必须追加在分隔行之后，
        # 否则第一行主题会插到表头与分隔行之间，整张表渲染不成表格。
        if in_table and text.startswith("|"):
            last_row = i
    if last_row is None:
        print("错误  「## 主题」表没找到，先按 references/outline.md 补表头")
        return 1
    insert_at = anchor["number"] + 1 if anchor is not None else last_row + 1
    lines.insert(insert_at, line)
    save_index(index, original, lines)
    print(f"已登记  {line}")
    print(f"下一步：python3 skills/english-grammar/scripts/outline.py check --domain {domain_name}")
    return 0


def run_deregister(domain_name: str, theme: str) -> int:
    domain = GRAMMAR / domain_name
    index = domain / "目录.md"
    if not index.exists():
        print(f"错误  分类目录不存在：{rel(index)}")
        return 1
    original = index.read_bytes()
    rep = Report()
    rows = parse_index(domain, rep)
    hit = next((r for r in rows if r["name"] == theme), None)
    if rep.errors:
        print("错误  " + "\n".join(rep.errors))
        return 1
    if hit is None:
        print(f"错误  主题「{theme}」没登记过，不用移除")
        return 1
    lines = original.decode("utf-8").splitlines()
    del lines[hit["number"]]
    save_index(index, original, lines)
    print(f"已移除  主题「{theme}」→ {hit['path']}")
    print(f"下一步：python3 skills/english-grammar/scripts/outline.py check --domain {domain_name}")
    return 0


def run_sync(domain_name: str) -> int:
    """按磁盘重算所有已登记主题的状态与篇数，只改这两列，不动顺序与落点。"""
    domain = GRAMMAR / domain_name
    index = domain / "目录.md"
    if not index.exists():
        print(f"错误  分类目录不存在：{rel(index)}")
        return 1
    original = index.read_bytes()
    rows = validated_rows(domain)
    if rows is None:
        return 1
    lines = original.decode("utf-8").splitlines()
    changed = 0
    for row in rows:
        i = row["number"]
        new_line = update_row(lines[i], ROOT / row["path"])
        if new_line != lines[i]:
            lines[i] = new_line
            changed += 1
            print(f"已同步  主题「{row['name']}」")
    if changed:
        save_index(index, original, lines)
    print(f"已检查 {len(rows)} 个主题，{changed} 行有变化")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="grammar/ 树的校验、进度与登记")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("check", "status"):
        p = sub.add_parser(name)
        p.add_argument("--domain", help="只处理某个分类，如 时态与体")
    p = sub.add_parser("audit", help="只读盘点分档进度、正文与疑似重叠")
    scope = p.add_mutually_exclusive_group(required=True)
    scope.add_argument("--domain", help="分类目录名")
    scope.add_argument("--all", action="store_true", help="按分类汇总并比较全库任务")
    p.add_argument("--theme", help="主题名或 主题/子主题，保留有关的跨主题候选")
    p = sub.add_parser("sync", help="按磁盘重算分类目录的状态与篇数，只改这两列")
    p.add_argument("--domain", required=True, help="分类目录名，如 时态与体")
    for name, help_text in (("register", "往分类目录的「## 主题」表里加一行或改一行"),
                            ("deregister", "从分类目录的「## 主题」表里移除一行")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--domain", required=True, help="分类目录名，如 时态与体")
        p.add_argument("--theme", required=True, help="主题名，如 过去时")
        if name == "register":
            p.add_argument("--path", required=True, help="落点，仓库相对路径或绝对路径")
            p.add_argument("--after", help="按学习顺序插在该主题行之后；省略时追加到表末")
    args = parser.parse_args()
    try:
        validate_tree(args.domain)
    except ValueError as error:
        parser.error(str(error))
    if args.cmd == "check":
        return run_check(args.domain)
    if args.cmd == "status":
        return run_status(args.domain)
    if args.cmd == "audit":
        return run_audit(args.domain, args.theme)
    if args.cmd == "sync":
        return run_sync(args.domain)
    if args.cmd == "deregister":
        return run_deregister(args.domain, args.theme)
    return run_register(args.domain, args.theme, args.path, args.after)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ValueError as error:
        sys.exit(str(error))
    except BrokenPipeError:          # 接 head / less 时提前关管道，不算失败
        sys.exit(0)
