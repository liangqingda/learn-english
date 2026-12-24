"""Generate the repo-root ``contract.json`` for external tools (my-dashboard).

The contract declares which scripts and subcommands the outside tool may call.
Script paths and subcommands are derived from the repo's real skill skeleton,
so a skill directory rename only has to be recorded here once; the checked-in
``contract.json`` stays in sync through the test in
``english-teaching/tests/test_rule_invariants.py``.

Usage:
    python3 skills/english-notes/scripts/contract_export.py          # 打印 JSON
    python3 skills/english-notes/scripts/contract_export.py --write   # 回写 contract.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

CONTRACT_FILE = "contract.json"
SKILLS_DIR = "skills"

# 外部工具调用的命令：技能目录、入口脚本、子命令。
NOTE_SKILL_DIR = "english-notes"
NOTE_SCRIPT = "note.py"
RECORD_SKILL_DIR = "english-teaching"
RECORD_SCRIPT = "learning_records.py"


def _repo_root() -> Path:
    """向上找 ``contract.json`` 哨兵：测试不跟着技能目录的深度走。"""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / CONTRACT_FILE).is_file():
            return parent
    raise RuntimeError("contract.json 哨兵未找到（仓库根目录）")


def _note_command(subcommand: str) -> dict[str, object]:
    return {
        "script": f"{SKILLS_DIR}/{NOTE_SKILL_DIR}/scripts/{NOTE_SCRIPT}",
        "args": [subcommand],
    }


def _record_command(subcommand: str) -> dict[str, object]:
    return {
        "script": f"{SKILLS_DIR}/{RECORD_SKILL_DIR}/scripts/{RECORD_SCRIPT}",
        "args": [subcommand],
    }


def build_contract(root: Path) -> dict[str, object]:
    """组装契约内容：骨架字段 + 五条命令声明。"""
    commands = {
        "writeNote": _note_command("write"),
        "deleteNote": _record_command("delete-note"),
        "deleteRecord": _record_command("delete-record"),
        "masterNote": _note_command("master"),
        "restoreNote": _note_command("restore"),
    }

    # 生成的契约本身不能指向不存在的脚本：否则外部工具按声明调只会空手而归。
    for command in commands.values():
        if not (root / command["script"]).is_file():
            raise FileNotFoundError(root / command["script"])

    return {
        "contractVersion": 5,
        "python": "python3",
        "skillsDir": SKILLS_DIR,
        "grammarDir": "grammar",
        "notesDir": "notes",
        "recordsDir": "learning-records",
        "masteredRecordsDir": "mastered-learning-records",
        "categoriesFile": "notes/categories.json",
        "commands": commands,
    }


def render_contract_text(root: Path) -> str:
    return json.dumps(build_contract(root), ensure_ascii=False, indent=2) + "\n"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write",
        action="store_true",
        help="回写仓库根的 contract.json，默认只打印到标准输出",
    )
    args = parser.parse_args(argv[1:])

    root = _repo_root()
    text = render_contract_text(root)
    if args.write:
        (root / CONTRACT_FILE).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
