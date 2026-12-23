"""Shared format for daily output notes. No record writes or scheduling here."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

DIRECTORY = "english-output-practice"
# The skill and process-note directory were renamed together. Keep accepting the
# old directory in user-supplied paths and canonicalize it before any read/write.
LEGACY_DIRECTORY = "daily-english-output"
PROCESS_DIRECTORIES = (DIRECTORY, LEGACY_DIRECTORY)
FILENAME = re.compile(r"\d{4}-\d{2}-\d{2}-\d{4}-[a-z0-9]+(?:-[a-z0-9]+)*\.md")
HEADING = "## 🎯 练习题目"
ROUND = re.compile(r"^## (?:🎯 )?练习题目[一二三四五六七八九十百零\d]*[ \t]*$", re.M)
META = "<!-- output "
LEVELS = ("basic", "daily", "advanced", "challenge", "reply")
STATES = ("已接触", "提示后正确", "独立正确", "仍有困难", "尚未验证")
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
POINT = re.compile(r"(?:[a-z][a-z0-9-]*:)?[a-z0-9]+(?:-[a-z0-9]+)*")
CORRECT = "✨ **正确版本**："
REFERENCE = "🎨 **参考版**："
SUMMARY = "参考版讲解"


def valid_name(name: str) -> bool:
    if not FILENAME.fullmatch(name):
        return False
    try:
        datetime.strptime(name[:15], "%Y-%m-%d-%H%M")
    except ValueError:
        return False
    return True


def files(root: Path):
    directory = root / "notes" / DIRECTORY
    if directory.is_symlink():
        raise ValueError("过程笔记目录不能是软链")
    for path in sorted(directory.glob("*.md")):
        if not path.is_symlink() and path.is_file() and valid_name(path.name):
            yield path


def cn_numeral(value: int) -> str:
    digits = "零一二三四五六七八九"
    if value >= 1000:
        return str(value)
    if value >= 100:
        hundreds, rest = divmod(value, 100)
        return digits[hundreds] + "百" + (
            ("零" if rest < 10 else "一" if rest < 20 else "") + cn_numeral(rest) if rest else ""
        )
    if value < 10:
        return digits[value]
    tens, ones = divmod(value, 10)
    return ("" if tens == 1 else digits[tens]) + "十" + (digits[ones] if ones else "")


def split_rounds(text: str) -> list[str]:
    return [block.strip() for block in ROUND.split(text)[1:]]


def prompt_of(block: str) -> str:
    return block.split("### ", 1)[0].strip().split("\n", 1)[0].strip()


def metadata(block: str) -> dict:
    """Read the optional historical annotation. Don't guess ability from prose."""
    entries = [line.strip() for line in block.splitlines() if line.strip().startswith("<!-- output")]
    if not entries:
        return {}
    line = entries[0]
    if len(entries) != 1 or not line.startswith(META) or not line.endswith(" -->"):
        raise ValueError("每轮只能有一行 <!-- output {...} -->")
    if block.strip().splitlines()[-1].strip() != line or "--" in line[len(META):-4]:
        raise ValueError("output 信息单独放在本轮小结末尾，内容不能含 --")
    data = json.loads(line[len(META):-4])
    if not isinstance(data, dict):
        raise ValueError("output 信息应为对象")
    for field in ("scene", "task"):
        if not isinstance(data.get(field), str) or not SLUG.fullmatch(data[field]):
            raise ValueError(f"{field} 应是小写英文、数字、连字符组成的短名")
    if data.get("level") not in LEVELS or data.get("mode", "writing") not in ("writing", "speaking"):
        raise ValueError("output 的 level 或 mode 不在约定范围")
    if not isinstance(data.get("at"), str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?", data["at"]):
        raise ValueError("at 用本地时间 YYYY-MM-DDTHH:MM[:SS]")
    datetime.fromisoformat(data["at"])
    needs = data.get("needs")
    if (not isinstance(needs, list) or not needs
            or not all(isinstance(item, str) and item.strip() for item in needs)
            or len(set(needs)) != len(needs)):
        raise ValueError("needs 要逐项列出不重复的交际要求")
    points = data.get("points")
    if not isinstance(points, dict) or not points:
        raise ValueError("points 至少记录一个实际接触或练过的点")
    for key, item in points.items():
        if (not POINT.fullmatch(key) or not isinstance(item, list) or len(item) != 2
                or not isinstance(item[0], str) or not item[0].strip() or item[1] not in STATES):
            raise ValueError(f"points 中的 {key} 要给出 [名称, 状态]")
        if item[1] == "提示后正确" and not re.search(r"^### (?:✍️ )?第二次作答[ \t]*$", block, re.M):
            raise ValueError("仅有首次作答不能记为提示后正确")
    if type(data.get("no_reference", False)) is not bool:
        raise ValueError("no_reference 只能用布尔值")
    return data


def task_signature(prompt: str) -> str:
    """Catch copied instructions even when names/pronouns or setting change."""
    # A shared length-only closing ("Write 3–5 sentences.") is not the task.
    closing = re.split(r"(?<=[.!?])\s+", prompt.strip())[-1]
    instruction = closing.rsplit("—", 1)[-1].casefold()
    if re.match(r"^(write|say|speak|record|send|reply)\b", instruction) and not re.search(
        r"\b(ask|tell|offer|explain|confirm|suggest|propose|request|describe|include|mention)\b",
        instruction,
    ):
        instruction = prompt.casefold()
    words = re.findall(r"[a-z0-9]+", instruction)
    return " ".join(w for w in words if w not in {"him", "her", "them", "his", "their", "he", "she", "they"})


def collision(old: dict, new: dict) -> str | None:
    """Reuse of either key or a copied instruction is a conflict across threads."""
    if old.get("task") and old["task"] == new["task"]:
        return "交际任务已用过"
    if old.get("scene") and old["scene"] == new["scene"]:
        return "情境已用过"
    signature = task_signature(new["prompt"])
    if signature and task_signature(old["prompt"]) == signature:
        return "题面指令重复"
    return None


def history(root: Path):
    for path in files(root):
        for index, block in enumerate(split_rounds(path.read_text(encoding="utf-8")), 1):
            try:
                info = metadata(block)
            except ValueError as exc:
                raise ValueError(f"{path.name} 第 {index} 轮：{exc}") from exc
            completed = bool(re.search(r"^### (?:✍️ )?第一次作答\s+[^#\s]", block, re.M)
                             and re.search(r"^### (?:📝 )?练习小结\s+[^#<\s]", block, re.M))
            yield {**info, "file": str(path.relative_to(root)), "round": index,
                   "prompt": prompt_of(block), "completed": completed}
