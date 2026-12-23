#!/usr/bin/env python3
"""Plan one daily output exercise without writing, claiming or scoring a record."""

from __future__ import annotations

import argparse
import json
import random
import re
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

SKILLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SKILLS / "english-notes" / "scripts"))
import process_notes as notes
from note_store import find_repo_root

SOURCES = ("recent", "weak", "mixed")
DAYS = {"仍有困难": 1, "提示后正确": 2, "尚未验证": 3, "已接触": 4, "独立正确": 7}


def route(message: str, root: Path) -> dict:
    text = message.strip()
    match = re.match(r"^output(?=$|[\s:：])[\s:：]*", text, flags=re.I)
    if match:
        words = text[match.end():].split()
        options = {"source": "daily", "mode": "writing", "topic": ""}
        while words:
            token = words[0].lower()
            if token in SOURCES:
                options["source"] = token
            elif token in notes.LEVELS:
                options["level"] = token
            elif token == "speaking":
                options["mode"] = token
            elif token != "$english-output-practice":
                break
            words.pop(0)
        options["topic"] = " ".join(words)
        return options
    for left, right in (("`", "`"), ('"', '"'), ("'", "'"), ("“", "”"), ("‘", "’")):
        if text.startswith(left) and text.endswith(right):
            text = text[1:-1]
            break
    text = text.removeprefix("./").removeprefix(root.name + "/")
    path = Path(text)
    directory = Path("notes") / notes.DIRECTORY
    legacy_directory = Path("notes") / notes.LEGACY_DIRECTORY
    if path.is_absolute() and path.parent in (root / directory, root / legacy_directory):
        path = path.relative_to(root)
    if path.parent == legacy_directory:
        path = directory / path.name
    if path.parent != directory or re.search(r"\s", text):
        raise ValueError("非输出练习入口，不开题")
    target = root / path
    if (not notes.valid_name(path.name) or not target.is_file()
            or target.is_symlink() or target.parent.is_symlink()):
        raise ValueError("未找到有效的已完成练习，不能向此路径追加")
    return {"source": "note", "file": str(path), "mode": "writing", "topic": ""}


def progress(rows: list[dict], today: date) -> list[dict]:
    """Later passive exposure never overwrites actual production evidence."""
    latest = {}
    for row in sorted(rows, key=lambda r: r.get("at", "")):
        for key, (label, state) in row.get("points", {}).items():
            previous = latest.get(key)
            if previous and state == "已接触":
                continue
            streak = 0
            if state == "独立正确":
                streak = 1 + (previous["streak"] if previous else 0)
            days = DAYS[state] if streak <= 1 else (14 if streak == 2 else 30)
            due = datetime.fromisoformat(row["at"]).date() + timedelta(days=days)
            latest[key] = {"key": key, "title": label, "state": state, "streak": streak,
                           "due": due.isoformat(), "ready": due <= today}
    return sorted(latest.values(), key=lambda p: (not p["ready"], DAYS[p["state"]], p["due"]))


def difficulty(rows: list[dict]) -> str:
    """Adjust by one step from the last attempted level using two comparable rounds."""
    evidence = []
    for row in sorted(rows, key=lambda r: r.get("at", "")):
        states = [state for _, state in row.get("points", {}).values() if state != "已接触"]
        if states:
            evidence.append((row["level"], states))
    if not evidence:
        return "daily"
    last = evidence[-1][0]
    if len(evidence) > 1 and evidence[-2][0] == last:
        index = notes.LEVELS.index(last)
        recent = [states for _, states in evidence[-2:]]
        if all(set(states) == {"独立正确"} for states in recent):
            return notes.LEVELS[min(index + 1, len(notes.LEVELS) - 1)]
        if all("仍有困难" in states for states in recent):
            return notes.LEVELS[max(index - 1, 0)]
    return last


def read_records() -> list[dict]:
    cli = SKILLS / "english-teaching" / "scripts" / "learning_records.py"
    result = subprocess.run([sys.executable, str(cli), "list", "--status", "all"],
                            text=True, capture_output=True)
    if result.returncode:
        raise ValueError(result.stderr.strip() or result.stdout.strip() or "记录库读取失败")
    return json.loads(result.stdout)


WRITTEN_ONLY = re.compile(
    r"标点|问号|逗号|句号|撇号|连字符|大小写|大写|小写|拼写|空格|缩写符号"
    r"|\b(?:punctuation|spelling|apostrophe|question-mark|capitaliz(?:e|ed|ation)|hyphen)\b",
    re.I,
)


def speakable(point: dict) -> bool:
    fields = [point.get("id", point.get("key", "")), point["title"], *point.get("tags", [])]
    return not WRITTEN_ONLY.search(" ".join(fields))


def from_records(source: str, records: list[dict], excluded: set[str]) -> list[dict]:
    pool = [r for r in records if r["id"] not in excluded and r["status"] != "mastered"]
    if source == "recent":
        pool.sort(key=lambda r: r.get("last_learned_at") or "", reverse=True)
    elif source == "weak":
        # A score of zero before any review is not evidence of failure.
        pool = [r for r in pool if r["lapse_count"] or
                (r["review_count"] and r["mastery_score"] < 7)]
        pool.sort(key=lambda r: (-r["lapse_count"], r["mastery_score"], -r["review_count"]))
    elif source == "mixed":
        random.shuffle(pool)
        pool = list({r["category"]: r for r in pool}.values())
    return [{"key": r["id"], "title": r["title"], "example": r["example"]} for r in pool[:3]]


def plan(message: str, root: Path, today: date, *, records=None) -> dict:
    options = route(message, root)
    if options["source"] == "note":
        from check_note import check_process_note
        note_path = root / options["file"]
        issues = check_process_note(note_path)
        if issues:
            raise ValueError("指定文件不是已完成的有效输出笔记，先修复：" + issues[0]["message"])
    rows = list(notes.history(root))
    source = options["source"]
    local = [r for r in rows if r["file"] == options["file"]] if source == "note" else rows
    if source == "note" and not local:
        raise ValueError("指定文件没有已完成的练习")
    level = options.get("level") or difficulty(local)
    if source == "note":
        options["mode"] = local[-1].get("mode", "writing")
    points = progress(local, today)
    oral = options["mode"] == "speaking"
    eligible = [p for p in points if not oral or speakable(p)]
    ready = [p for p in eligible if p["ready"]]
    targets = []
    if source in SOURCES:
        if source == "weak":
            targets = [p for p in ready if p["state"] == "仍有困难"][:3]
        exclude = {p["key"] for p in points if not p["ready"]} | {p["key"] for p in targets}
        if len(targets) < 3:
            candidates = read_records() if records is None else records
            if oral:
                candidates = [item for item in candidates if speakable(item)]
            pool = from_records(source, candidates, exclude)
            targets.extend(pool[:3 - len(targets)])
    elif source == "note":
        # An explicit return to this file can bring practice forward.
        targets = ready[:3] or sorted(eligible, key=lambda p: p["due"])[:3]
    elif not options["topic"]:
        targets = ready[:1]
    history = [{k: row[k] for k in ("file", "round", "scene", "task", "prompt") if k in row}
               for row in rows]
    result = {**options, "level": level, "targets": targets, "history": history}
    if source == "note":
        result["progress"] = points
        result["untracked_rounds"] = [row["round"] for row in local if "points" not in row]
        if not targets:
            result["fallback"] = "从原笔记小结选点，不推断掌握程度"
    elif source in SOURCES and not targets:
        result["fallback"] = "没有符合条件的记录，出生活题"
    return result


def check(root: Path, scene: str, task: str, prompt: str) -> dict:
    if not notes.SLUG.fullmatch(scene) or not notes.SLUG.fullmatch(task) or not prompt.strip():
        raise ValueError("需提供有效的 scene、task 和英文题面")
    candidate = {"scene": scene, "task": task, "prompt": prompt}
    matches = []
    for row in notes.history(root):
        reason = notes.collision(row, candidate)
        if reason:
            matches.append({"reason": reason, "file": row["file"], "round": row["round"]})
    return {"ok": not matches, "matches": matches}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("plan").add_argument("message")
    probe = commands.add_parser("check")
    for name in ("scene", "task", "prompt"):
        probe.add_argument("--" + name, required=True)
    args = parser.parse_args()
    root = find_repo_root(Path(__file__))
    try:
        if args.command == "plan":
            result = plan(args.message, root, date.today())
        else:
            result = check(root, args.scene, args.task, args.prompt)
    except (ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
