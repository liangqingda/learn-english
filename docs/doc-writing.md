# 规范文档怎么写：本项目落点

通用写法（一条规则删掉例子仍成立、三种内容类型、改文档的四条检查、跟代码走还是进 `docs/`）见 `best-docs` skill。
本文件只写本仓库各文档面的位置与改完检查，不重复判据。

## 各文档面放什么

| 文档 | 放什么 | 不放什么 |
| --- | --- | --- |
| `AGENTS.md` | 必须照做的行为硬约束：回复格式与归属行、英语触发规则、笔记写入与删除、自检轮次、提交约定；场景对话与小故事的篇幅、冷读判据（这两个是唯一 owner，`references/` 与 `templates/` 只写「按 AGENTS.md 执行」） | 判据的完整推理过程、具体命令参数、笔记版式机制（归 `note-format.md`） |
| `skills/<skill>/SKILL.md` | 该 skill 的流程判据：何时触发、按什么决策、落到哪一步 | 别的 skill 的职责、本 skill 用不到的例子 |
| `skills/<skill>/references/` | 细则：格式模板、失败恢复矩阵、笔记版式 | 入口级的触发条件 |
| `README.md` | 可验证契约：命令、字段、数据模型、校验器行为 | 判据的抽象重述 |
| `docs/` | 多个 skill 或多个目录协作才需要遵守的约定 | 单个 skill 自己的规格 |

名单来源：各目录的实际内容，不在本文维护清单；新增或删除文档面时改上表，不要另起一份快照。

## 一条规则该落哪

分层归属（通用判据 → 对应 skill；跨 agent 通用 → `~/AGENTS.md`；豆包专属 → `~/Doubao/AGENTS.md`；只在本仓库成立 → 本仓库）见 `~/AGENTS.md` 与 `best-docs`，本文不展开。

**优先级：本仓库文档高于任何全局文件。** 英语学习、练习与复习规则只在本仓库维护（`AGENTS.md`、`docs/`、`skills/`）；`~/AGENTS.md`、`~/Doubao/AGENTS.md` 不再写这类规则，出现冲突以本仓库为准。

确认落在本仓库之后，按顺序问，第一个答「是」就停在那层：

1. 只在某一个 skill 的流程里成立 → 写进那个 skill 的 `SKILL.md`。
2. 多个 skill 都要遵守（笔记版式、记录写入协调、回复格式）→ 写进 `AGENTS.md` 或 `docs/`，skill 里写「见 `AGENTS.md` 的……口径」。
3. 校验器按字面匹配的闭集（`categories.json` 的分类键、菜单 `kind`、命令名、题型名、字段标签）→ 原样列出；闭集本身就是规则，不是例子。
4. 拿不准有没有第二个 skill 依赖 → 先搜一遍 `skills/`，没有就写进该 skill。

## 改完检查

写法本身按 `best-docs` 的四条检查过一遍。本仓库另加三项：

1. 查第二份：同一句规则是否已在别的 skill 或 `AGENTS.md` 里解释过；有就留最源头那份，其余改成引用。
2. 查闭集同步：动了分类键、菜单 `kind`、命令名或题型名时，校验器与本文提到的名单是否一致。
3. 跑校验：改到笔记版式或模板时跑 `python3 skills/take-english-study-notes/scripts/note.py check --all`；改到某个 skill 的脚本时跑该 skill 的 `tests/`（目前 `learn-from-english`、`take-english-study-notes` 有）。
