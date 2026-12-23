"""从标准输入创建一个新主题的多层目录和占位篇。已有主题用 outline.py 增量维护。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import outline


def unique_pairs(items: list[tuple]) -> dict:
    result = {}
    seen = set()
    for key, value in items:
        if key.casefold() in seen:
            raise ValueError(f"重复键：{key}")
        seen.add(key.casefold())
        result[key] = value
    return result


def name_of(value: str) -> str:
    if not outline.valid_name(value) or value == "目录":
        raise ValueError(f"名称不合法：{value}")
    return value


def scope_of(value: object) -> str:
    if (not isinstance(value, str) or len(value.splitlines()) != 1 or not value.strip()
            or value.lstrip().startswith(("#", "```", "~~~"))
            or any(s in value for s in ("TODO", "待补", "]("))):
        raise ValueError("请用一行纯文本写清任务和验收结果")
    return value.strip()


def render(folder: Path, plan: dict, files: dict[Path, str]) -> None:
    """每一级只接受直属子主题，或四档下的单篇。先在内存核完整棵树。"""
    if not isinstance(plan, dict) or not plan:
        raise ValueError(f"{folder} 缺少分支或任务")
    lines = [f"# {folder.name} · 目录"]
    if set(plan) == {outline.BRANCH}:
        branches = plan[outline.BRANCH]
        if not isinstance(branches, dict) or len(branches) < 2:
            raise ValueError(f"{folder} 至少需要两个独立子主题")
        lines.extend(["", f"## {outline.BRANCH}", ""])
        for name, child in branches.items():
            if not isinstance(child, dict) or set(child) != {"范围", "目录"}:
                raise ValueError(f"{name} 需要范围和目录")
            destination = folder / name_of(name)
            lines.append(f"- [{name}]({destination}/目录.md) — {scope_of(child['范围'])}")
            render(destination, child["目录"], files)
    else:
        if "入门" not in plan or set(plan) - set(outline.GROUPS):
            raise ValueError(f"{folder} 必须有入门，且不能混排导航和分档")
        titles = set()
        for group in outline.GROUPS:
            if group not in plan:
                continue
            tasks = plan[group]
            if not isinstance(tasks, dict) or not tasks:
                raise ValueError(f"{folder} 的 {group} 缺任务")
            lines.extend(["", f"## {group}", ""])
            for name, scope in tasks.items():
                if name.casefold() in titles:
                    raise ValueError(f"{folder} 重复登记：{name}")
                titles.add(name.casefold())
                path = folder / f"{name_of(name)}.md"
                description = scope_of(scope)
                lines.append(f"- [{name}]({path}) — {description}")
                files[path] = f"# {name}\n\n{description}\n"
        if len(titles) < 2:
            raise ValueError(f"{folder} 只有一个任务，优先保留单篇")
    files[folder / "目录.md"] = "\n".join(lines) + "\n"


def create(domain: str, theme: str, plan: dict) -> None:
    outline.validate_tree(domain)
    folder = outline.GRAMMAR / domain
    target = folder / name_of(theme)
    rows = outline.validated_rows(folder)
    if rows is None:
        raise ValueError("请先修复分类目录")
    if (target.exists() or (folder / f"{theme}.md").exists()
            or any(r["name"].casefold() == theme.casefold() for r in rows)):
        raise ValueError("主题已存在，请按现有目录增补，或核对单篇升级方案")
    files = {}
    relative = target.relative_to(outline.ROOT)
    render(relative, plan, files)
    with TemporaryDirectory(dir=folder, prefix=".grammar-") as tmp:
        staging = Path(tmp) / theme
        for path, text in files.items():
            article = staging / path.relative_to(relative)
            article.parent.mkdir(parents=True, exist_ok=True)
            article.write_text(text, encoding="utf-8")
        if target.exists() or target.is_symlink():
            raise ValueError("目标已变化，请重新核对")
        staging.rename(target)
    print(f"已创建 {relative}/目录.md，待登记 {sum(p.name != '目录.md' for p in files)} 篇")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--domain", required=True)
    parser.add_argument("--theme", required=True)
    args = parser.parse_args()
    try:
        create(args.domain, args.theme, json.load(sys.stdin, object_pairs_hook=unique_pairs))
    except (ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
