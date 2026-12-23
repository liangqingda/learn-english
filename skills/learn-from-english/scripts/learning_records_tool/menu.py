"""Centralized review-menu policy."""

from __future__ import annotations

from typing import Any

from .models import CATEGORIES, RecordError


# 只读选项：选它只是看/查，不会写规范记录或笔记。这类选择不需要回头核对
# 仓库状态（git status/diff、目录扫描），否则一次纯展示会白跑一轮发现成本。
READ_ONLY_KINDS = frozenset(
    {
        "status",
        "switch-focus",
        "error-clusters",
        "follow-up-directions",
        "explain-current-exercise",
        "paper-history",
        "historical-unanswered-paper",
    }
)


REVIEW_PATHS = (
    {
        "id": "errors-grammar",
        "icon": "🧩",
        "label": "复习错题、语法和句型",
        "categories": ("errors", "grammar"),
    },
    {
        "id": "vocabulary-phrases",
        "icon": "📚",
        "label": "复习词汇、搭配和固定表达",
        "categories": ("vocabulary", "phrases"),
    },
    {
        "id": "usage",
        "icon": "🗣️",
        "label": "复习语气、自然度和场景选择",
        "categories": ("usage",),
    },
)

# 每个方向都带 practice 标记：True 表示这一项要出题组并计分，False 表示只讲解、不出题。
# 读音要靠示范跟读来练，写出来的选择题测不到口型，所以发音与重读方向只讲解。
FOLLOW_UP_SUGGESTIONS = (
    (
        "follow-up-grammar",
        "🧩",
        "练习「{focus}」的关键语法结构",
        "follow-up-learning",
        True,
    ),
    (
        "follow-up-vocabulary",
        "📚",
        "扩展「{focus}」相关词汇和搭配",
        "follow-up-learning",
        True,
    ),
    (
        "follow-up-comparison",
        "🔄",
        "对比「{focus}」和相近表达",
        "follow-up-learning",
        True,
    ),
    (
        "follow-up-production",
        "✍️",
        "用「{focus}」做翻译和改写练习",
        "follow-up-learning",
        True,
    ),
    (
        "follow-up-pronunciation",
        "🎧",
        "辨析「{focus}」里的发音和重读",
        "follow-up-learning",
        False,
    ),
)


def counts_for(records: dict[str, dict[str, Any]]) -> dict[str, Any]:
    category_counts = {
        status: {category: 0 for category in CATEGORIES}
        for status in ("learning", "familiar", "mastered")
    }
    for record in records.values():
        category_counts[record["status"]][record["category"]] += 1
    totals = {
        status: sum(category_counts[status].values())
        for status in ("learning", "familiar", "mastered")
    }
    return {"by_status": category_counts, "totals": totals}


def _option(
    id: str,
    icon: str,
    label: str,
    group: str,
    *,
    append_count: bool = True,
    **extra: Any,
) -> dict[str, Any]:
    count = extra.get("count")
    available_count = extra.get("available_count")
    if append_count and isinstance(count, int):
        if extra.get("busy"):
            label = f"{label}（{count}，暂时无可用）"
        elif isinstance(available_count, int) and available_count != count:
            label = f"{label}（{count}，可用 {available_count}）"
        else:
            label = f"{label}（{count}）"
    return {
        "id": id,
        "icon": icon,
        "label": label,
        "group": group,
        **extra,
        "writes": str(extra.get("kind")) not in READ_ONLY_KINDS,
    }


def annotate_writes(options: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mark every option (and child) with ``writes`` so a caller can tell
    a display-only selection from one that will persist something."""
    for option in options:
        kind = option.get("kind")
        if isinstance(kind, str):
            option["writes"] = kind not in READ_ONLY_KINDS
        for child in option.get("children", []) or []:
            child_kind = child.get("kind")
            if isinstance(child_kind, str):
                child["writes"] = child_kind not in READ_ONLY_KINDS
    return options


def _focus_label(focus: str | None) -> str:
    cleaned = (focus or "").strip()
    return cleaned or "当前英语"


def _follow_up_target(focus: str | None, *, initial: bool = False) -> str:
    if initial and not (focus or "").strip():
        return "本轮复习重点"
    return _focus_label(focus)


def _availability_fields(
    availability_counts: dict[str, Any] | None,
    *,
    status: str | None = None,
    categories: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    if availability_counts is None:
        return {}
    if status is not None:
        available = int(availability_counts.get("by_status", {}).get(status, 0))
        claimed = int(availability_counts.get("claimed_by_status", {}).get(status, 0))
    else:
        available = sum(
            int(availability_counts.get("by_category", {}).get(category, 0))
            for category in categories
        )
        claimed = sum(
            int(availability_counts.get("claimed_by_category", {}).get(category, 0))
            for category in categories
        )
    busy = available == 0 and claimed > 0
    return {
        "available_count": available,
        "claimed_count": claimed,
        "busy": busy,
        "disabled": busy,
    }


def _initial_focus(
    focus: str | None,
    active_paths: list[dict[str, Any]],
    counts: dict[str, Any],
) -> str:
    cleaned = (focus or "").strip()
    if cleaned:
        return cleaned
    if active_paths:
        return "；".join(path["label"].removeprefix("复习") for path in active_paths)
    statuses = []
    if counts["totals"]["familiar"]:
        statuses.append("已标熟")
    if counts["totals"]["mastered"]:
        statuses.append("已掌握")
    return "、".join(statuses) + "的知识点"


def _follow_up_group(focus: str | None, *, initial: bool = False) -> dict[str, Any]:
    """五个跟进方向挂在同一个导航父项下。

    不再按 focus 哈希抽 2 个：候选项只有 5 个，连续取 2 只可能凑出 5 种组合，
    同一条记录反复复习时看起来就是「永远这两项」，其余方向永远见不到。
    """
    target = _follow_up_target(focus, initial=initial)
    children = [
        _option(
            option_id,
            icon,
            label.format(focus=target),
            "other",
            kind=kind,
            practice=practice,
            focus=target,
            parent_id="follow-up-directions",
        )
        for option_id, icon, label, kind, practice in FOLLOW_UP_SUGGESTIONS
    ]
    return _option(
        "follow-up-directions",
        "🧭",
        f"展开 {len(children)} 个跟进方向",
        "other",
        kind="follow-up-directions",
        focus=target,
        children=children,
    )


def _scenario_option(focus: str | None, *, initial: bool = False) -> dict[str, Any]:
    target = _follow_up_target(focus, initial=initial)
    label = (
        "看一套在咖啡店与朋友讨论近况的完整场景对话"
        if initial and not (focus or "").strip()
        else f"看一套围绕「{target}」的完整场景对话"
    )
    return _option(
        "scenario-dialogue",
        "🎭",
        label,
        "other",
        kind="scenario-dialogue",
        focus=target,
    )


def _story_option(focus: str | None, *, initial: bool = False) -> dict[str, Any]:
    target = _follow_up_target(focus, initial=initial)
    label = (
        "读一个在日常生活里展开的小故事"
        if initial and not (focus or "").strip()
        else f"读一个围绕「{target}」的小故事"
    )
    return _option(
        "focus-story",
        "📖",
        label,
        "other",
        kind="focus-story",
        focus=target,
    )


def _with_dynamic_other_options(
    popular_options: list[dict[str, Any]],
    focus: str | None,
    *,
    initial: bool = False,
) -> list[dict[str, Any]]:
    options = list(popular_options)
    options.append(_follow_up_group(focus, initial=initial))
    options.append(_scenario_option(focus, initial=initial))
    options.append(_story_option(focus, initial=initial))
    return options


def _knowledge_point_options(
    focus: str | None,
    *,
    pinned_record: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Menu scoped to one knowledge point: only that record's own next actions.

    The note-path entry opens this one, because a library-wide draw (random
    review, familiar, mastered, exam paper) answers a question the user did not
    ask when they pointed at a single note.
    """
    options: list[dict[str, Any]] = []
    if pinned_record is not None:
        target = _focus_label(focus or pinned_record.get("title"))
        options.append(
            _option(
                "pinned-review",
                "▶️",
                f"复习「{target}」这一条知识点",
                "popular",
                append_count=False,
                kind="pinned-review",
                focus=target,
                record_id=pinned_record["id"],
                action={"command": "next-review", "id": pinned_record["id"]},
            )
        )
    options.append(_follow_up_group(focus))
    options.append(_scenario_option(focus))
    options.append(_story_option(focus))
    return options


def _initial_options(
    counts: dict[str, Any],
    error_count: int,
    *,
    focus: str | None = None,
    availability_counts: dict[str, Any] | None = None,
    paper_options: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    learning_counts = counts["by_status"]["learning"]
    active = []
    for path in REVIEW_PATHS:
        count = sum(learning_counts[category] for category in path["categories"])
        if count:
            categories = list(path["categories"])
            active.append(
                {
                    **path,
                    "categories": categories,
                    "count": count,
                    **_availability_fields(
                        availability_counts, categories=path["categories"]
                    ),
                }
            )
    options: list[dict[str, Any]] = list(paper_options or [])
    if len(active) > 1:
        active = sorted(active, key=lambda item: (item["count"], item["id"]))
        mixed_id = "mixed+" + "+".join(item["id"] for item in active)
        mixed_categories = [
            category for item in active for category in item["categories"]
        ]
        children = [
            _option(
                group="other",
                kind="review-path",
                parent_id=mixed_id,
                action={"command": "next-review", "path": item["id"]},
                **item,
            )
            for item in active
        ]
        options.append(
            _option(
                mixed_id,
                "🎯",
                "综合复习低分知识点",
                "popular",
                kind="review-path",
                categories=mixed_categories,
                count=sum(item["count"] for item in active),
                children=children,
                action={"command": "next-review", "path": mixed_id},
                **_availability_fields(
                    availability_counts, categories=mixed_categories
                ),
            )
        )
    elif active:
        options.append(
            _option(
                group="popular",
                kind="review-path",
                action={"command": "next-review", "path": active[0]["id"]},
                **active[0],
            )
        )
    if counts["totals"]["familiar"]:
        options.append(
            _option(
                "familiar-review",
                "🔁",
                "复习已标熟的知识点",
                "popular",
                kind="familiar-review",
                count=counts["totals"]["familiar"],
                action={"command": "next-review", "status": "familiar"},
                **_availability_fields(availability_counts, status="familiar"),
            )
        )
    if counts["totals"]["mastered"]:
        options.append(
            _option(
                "mastered-review",
                "🏆",
                "复习已掌握的知识点",
                "popular",
                kind="mastered-review",
                count=counts["totals"]["mastered"],
                action={"command": "next-review", "status": "mastered", "random": True},
                **_availability_fields(availability_counts, status="mastered"),
            )
        )
    if counts["totals"]["mastered"]:
        options.append(
            _option(
                "mastered-exam-paper",
                "📝",
                f"基于 {counts['totals']['mastered']} 个已掌握知识点生成完整英语考试套题",
                "popular",
                append_count=False,
                kind="mastered-exam-paper",
                count=counts["totals"]["mastered"],
                action={"command": "mastered-list"},
            )
        )
    options.append(
        _option(
            "learning-progress",
            "📊",
            "查看学习进度与复习统计",
            "other",
            kind="status",
            action={"command": "stats", "period": "30d"},
        )
    )
    if error_count >= 2:
        options.append(
            _option(
                "error-clusters",
                "🗂️",
                f"同类错题专题复习（基于 {error_count} 条错题）",
                "other",
                append_count=False,
                kind="error-clusters",
                count=error_count,
                action={"command": "error-clusters", "minimum_size": 2},
            )
        )
    target = _initial_focus(focus, active, counts)
    return _with_dynamic_other_options(options, target, initial=True)


def _follow_up_options(
    counts: dict[str, Any],
    *,
    show_error_explanation: bool,
    focus: str | None,
    availability_counts: dict[str, Any] | None,
    paper_options: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    learning_count = counts["totals"]["learning"]
    familiar_count = counts["totals"]["familiar"]
    mastered_count = counts["totals"]["mastered"]
    options: list[dict[str, Any]] = []
    if show_error_explanation:
        options.append(
            _option(
                "explain-current-exercise",
                "🔍",
                "讲解错题",
                "popular",
                kind="explain-current-exercise",
            )
        )
    options.extend(paper_options or [])
    if learning_count:
        options.append(
            _option(
                "continue-review",
                "▶️",
                "继续复习，从复习库随机抽一个知识点",
                "popular",
                kind="continue-review",
                count=learning_count,
                action={"command": "next-review", "random": True},
                **_availability_fields(availability_counts, status="learning"),
            )
        )
    if familiar_count:
        options.append(
            _option(
                "familiar-review",
                "🔁",
                "复习已标熟的知识点",
                "popular",
                kind="familiar-review",
                count=familiar_count,
                action={"command": "next-review", "status": "familiar"},
                **_availability_fields(availability_counts, status="familiar"),
            )
        )
    if mastered_count:
        options.append(
            _option(
                "mastered-review",
                "🏆",
                "复习已掌握的知识点",
                "popular",
                kind="mastered-review",
                count=mastered_count,
                action={"command": "next-review", "status": "mastered", "random": True},
                **_availability_fields(availability_counts, status="mastered"),
            )
        )
    if mastered_count:
        options.append(
            _option(
                "mastered-exam-paper",
                "📝",
                f"基于 {mastered_count} 个已掌握知识点生成完整英语考试套题",
                "popular",
                append_count=False,
                kind="mastered-exam-paper",
                count=mastered_count,
                action={"command": "mastered-list"},
            )
        )
    return _with_dynamic_other_options(options, focus)


def _learn_options(
    counts: dict[str, Any],
    focus: str | None,
    *,
    grammar_explained: bool,
    availability_counts: dict[str, Any] | None,
    paper_options: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Menu for the teaching flow: every option continues from the same focus."""
    target = _focus_label(focus)
    options: list[dict[str, Any]] = list(paper_options or [])
    if counts["totals"]["learning"]:
        options.append(
            _option(
                "continue-review",
                "▶️",
                "继续复习，从复习库随机抽一个知识点",
                "popular",
                kind="continue-review",
                count=counts["totals"]["learning"],
                action={"command": "next-review", "random": True},
                **_availability_fields(availability_counts, status="learning"),
            )
        )
    suggestions = [
        suggestion
        for suggestion in FOLLOW_UP_SUGGESTIONS
        if not (grammar_explained and suggestion[0] == "follow-up-grammar")
    ]
    options.extend(
        _option(
            option_id,
            icon,
            label.format(focus=target),
            "other",
            kind=kind,
            practice=practice,
            focus=target,
        )
        for option_id, icon, label, kind, practice in suggestions
    )
    options.append(_scenario_option(focus))
    options.append(_story_option(focus))
    options.append(
        _option(
            "learning-progress",
            "📊",
            "查看学习进度与复习统计",
            "other",
            kind="status",
            action={"command": "stats", "period": "30d"},
        )
    )
    return options


def build_menu(
    records: dict[str, dict[str, Any]],
    context: str,
    *,
    focus: str | None = None,
    current_exercise_explained: bool = False,
    has_answer_errors: bool = False,
    grammar_explained: bool = False,
    availability_counts: dict[str, Any] | None = None,
    paper_options: list[dict[str, Any]] | None = None,
    focus_only: bool = False,
    pinned_record: dict[str, Any] | None = None,
    alternatives: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if context not in {"initial", "review-complete", "learn"}:
        raise RecordError(f"invalid menu context: {context}")
    counts = counts_for(records)
    if not records and not (focus_only or pinned_record or (focus and focus.strip())):
        options = _with_dynamic_other_options(
            [
                *(paper_options or []),
                _option(
                    "status",
                    "📊",
                    "查看当前学习记录状态",
                    "popular",
                    kind="status",
                    action={
                        "command": "summary",
                        "include_familiar": True,
                        "include_mastered": True,
                    },
                )
            ],
            "咖啡店点单和日常寒暄",
        )
        options.insert(
            1,
            _option("starter-practice", "📝", "做一组日常英语基础练习", "other", kind="starter-practice"),
        )
        return {"state": "empty", "context": context, "counts": counts, "options": options}
    if focus_only or pinned_record is not None:
        options = _knowledge_point_options(focus, pinned_record=pinned_record)
    elif context == "initial":
        options = _initial_options(
            counts,
            sum(1 for r in records.values() if r["category"] == "errors" or r.get("mistakes")),
            focus=focus,
            availability_counts=availability_counts,
            paper_options=paper_options,
        )
    elif context == "learn":
        options = _learn_options(
            counts,
            focus,
            grammar_explained=grammar_explained,
            availability_counts=availability_counts,
            paper_options=paper_options,
        )
        for icon, record in zip(("🎯", "📍", "🔎"), alternatives or []):
            options.append(_option(
                "switch-" + record["id"], icon, f"切换到「{record['title']}」", "other",
                kind="switch-focus", focus=record["title"], record_id=record["id"],
                action={"command": "menu", "context": "review-complete",
                        "pinned_record": record["id"], "focus": record["title"]},
            ))
    else:
        options = _follow_up_options(
            counts,
            show_error_explanation=(
                context == "review-complete"
                and has_answer_errors
                and not current_exercise_explained
            ),
            focus=focus,
            availability_counts=availability_counts,
            paper_options=paper_options,
        )
    return {"state": "ready", "context": context, "counts": counts, "options": options}
