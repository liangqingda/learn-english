# 英语学习 Skills

这是一个面向 Codex 的个人英语学习仓库。它从真实英语输入中提取知识点，通过版本化 JSON 数据库记录重复学习、复习评分、错误模式、掌握状态和下一次复习时间。

## 语法讲解

[grammar-notes](skills/grammar-notes/SKILL.md) 把专题放在 `grammar/`。工作台「英语 → 语法讲解」按一级目录分类，`notes/grammar/` 仍是逐条复习笔记。

| 在本仓库发送 | 效果 |
| --- | --- |
| `grammar:时态与体` | 规划整个分类，递归检查已有分支，只建目录和占位 |
| `grammar:时态与体:现在完成时与一般过去时` | 单一判断写成一篇，复杂主题递归拆分 |
| `grammar/时态与体/过去进行时与一般过去时.md 补充疑问句` | 展开指定内容。占位路径可用于补全 |
| `grammar/时态与体/目录.md 只读评审` | 只报告发现。子主题目录也支持限定范围 |
| `grammar:past-continuous-background-action` | 英文记录 ID，进入复习流程 |

用 `python3 -B skills/grammar-notes/scripts/outline.py status` 查看进度和下一篇建议。生成、登记、同步及校验见[目录契约](skills/grammar-notes/references/outline.md)。

## 核心能力

- `learn-from-english`：讲解单词、短语、句子、长文本和英文错误信息，并批量保存本轮知识点。
- `practice-learning-records`：选择到期或低分记录生成练习，在一次协调写操作中保存评分、状态变化和实际错题。
- [每日英语输出](skills/daily-english-output/SKILL.md) 用两次短写作或口头留言练习表达，按实际表现安排换情境回练。
- `take-english-study-notes` 负责 `notes/` 的写入与校验，过程笔记和知识点笔记分别使用各自的版式。
- 三级状态：`learning`、`familiar`、`mastered`。
- 间隔复习：根据得分、连续高分和遗忘次数计算 `next_review_at`。
- 掌握判定：复习中同一知识点累计 3 次达到 10 分后才进入 `mastered`。
- 精简归档：知识点进入 `mastered` 后保留稳定 ID、语义 `key`、标题、讲解、代表例句、标签、掌握时间和连续满分的抽查计数 `mastered_ten_streak`；活动计数重置，评分历史单独存档，失分回落时例句与标签仍然可用。
- 掌握退出：`mastered` 记录被抽查时，连续第 3 次 10 分自动退出记录库——只删记录，笔记 md 保留（仍可用笔记路径打开该知识点的菜单，但不再有记录可写）；中间一次不到 10 分就清零重数，进入 mastered 的那次 10 分同样计入连击、记作第 1 次。
- 集中菜单：脚本按对话上下文生成菜单树 —— `initial`、`review-complete`、`learn`（教学侧）三种上下文共用同一生成器，历史试卷入口默认合并进 `menu` 输出；Skill 只负责渲染与分派。
- 数量就近展示：记录数量只标在对应菜单项末尾，不额外输出状态汇总开场。
- 相关检索与聚类：搜索优先匹配完整表达和记录标识，未命中时按词检索；`error-clusters` 按可复用模式聚类，并把无法成组的错题作为 `unclustered` 单独列出，同时给出 `tag_families`；`duplicates --threshold 0.85` 列出可合并的近义记录（体检时用 `--threshold 0.6` 放宽）。
- 重复新建预警：`batch-upsert` 预检时若同分类存在标题相似度 ≥ 0.55 或原句和非空例句都相同的记录，结果里带 `possible_duplicates`（只提示、不自动合并，由调用方核对后决定复用既有 `id` 还是保留新 `key`）；确实写重的两条用 `merge` 合并并保留复习历史。
- 进展分析：统计按日期、类别和分数段汇总，并报告到期积压、遗忘与掌握数量。
- 套题历史：每张考试试卷与多次作答保存在同一个文件中，可续答未完成 attempt 或随机重做历史试卷。
- 可配置评分：每张试卷自行定义主客观评分项、原始满分、报告满分、合格线和换算方式；四六级无听力卷报告为 710 分制，425 分合格。
- 崩溃可恢复：跨文件写入前把目标文件原始内容备份到 `learning-records/.txn/` 并写 `.txn-journal.json`；中途失败立即回滚，进程被杀时下一次写操作自动恢复并记账到 `.txn-recovery.log`。

## 目录

`grammar/目录.md` 是语法专题的最外层引导，位于 `grammar/` 下，分类目录位于 `grammar/<分类>/目录.md`。

```text
skills/                              项目 skill 的实体（.agents/skills/ 里是指向它们的软链，以目录为准）
skills/learn-from-english/           记录读写、菜单与评分的 CLI
skills/practice-learning-records/    复习、练习与套题的调度规则
skills/take-english-study-notes/     复习笔记的写入与校验
skills/daily-english-output/         每日输出的选题、查重、反馈与回练
skills/grammar-notes/                语法专题的写作与复核
grammar/                             按语法范畴组织的讲解
docs/                                规范文档的落点与写法约定（判据见 best-docs skill）
learning-records/                    学习中的规范记录
mastered-learning-records/           已掌握的规范记录
notes/               复习笔记（可读副本）
```

skill 与数据目录在仓库根平级；脚本用「向上找 `contract.json`」定位仓库根，所以 skill 目录换位置不会把数据读写到别处。

## 架构

```text
Skill / CLI
    ↓
cli.py
    ↓
service.py ── menu.py
    │         scheduler.py
    │         papers.py
    ↓
store.py ── 校验、原子替换、事务日志
    ↓
learning-records/<category>.json
mastered-learning-records/<category>.json
exam-papers/<paper_id>.json
```

实现位于 `skills/learn-from-english/scripts/learning_records_tool/`：

| 模块 | 职责 |
| --- | --- |
| `models.py` | Schema v2、规范化 ID、字段与关系校验 |
| `store.py` | 按分类合并读取、按库分流、临时文件、`fsync` 和原子替换 |
| `service.py` | 批量写入、评分协调、查询、迁移、历史与统计 |
| `scheduler.py` | 状态转换、复习间隔和选题优先级 |
| `teaching.py` | 教学预检、批量记录、调用笔记工具及返回菜单 |
| `menu.py` | 初始与复习完成后的菜单策略、可用性和嵌套选项 |
| `papers.py` | 完整套题校验、一卷一文件、多次作答、评分和历史菜单 |
| `cli.py` | 新旧命令的兼容入口 |

`skills/learn-from-english/scripts/learning_records.py` 仍是轻量兼容入口，具体实现都在同一目录的 `learning_records_tool/` 里。

## 数据模型

学习中和已标熟记录按类别保存在 `learning-records/<category>.json`。已掌握记录按同一类别保存在 `mastered-learning-records/<category>.json`。查询、菜单和复习抽题会合并读取两个目录，所以 CLI 调用方式保持不变。

五个分类里，`vocabulary` / `phrases` / `grammar` 装知识点，`usage` 只装语用判断，`errors` 只装判不出知识类型或只剩一次性证据价值的错误。判型规则与 `source` / `example` 的取句口径只在仓库根目录 `AGENTS.md`「Exercise and dialogue error recording」维护，这里不复述。`error-clusters` 和专题菜单覆盖全部 `errors` 及含实际错例的其他分类记录。

`learning-records/` 下的每个分类文件都是一个 Schema v2 数据库片段，顶层 `category` 表示该文件只保存这一类记录。记录的 `status` 仍然保存在字段里；`learning` 和 `familiar` 留在 `learning-records/`。

`mastered-learning-records/` 下的每个分类文件参考旧版 `mastered.json`，根节点直接是数组。字段集合由 `RecordStore.MASTERED_FIELDS` 定义，包含可选的 `mistakes`。同一知识点累计第 3 次达到 10 分后才移动到对应的 mastered 分类文件。

读取归档记录时，工具会补齐复习流程需要的运行字段：`source` 使用 `explanation`，首次与最近学习时间使用 `mastered_at`，`learned_count` 为 1，`mastery_score` 为 10，`review_count` 与 `lapse_count` 为 0，`high_score_streak` 为 1，`last_reviewed_at` 使用 `mastered_at`，`next_review_at` 为空，`review_history` 为空。若已掌握记录复习失分并回到 `learning`，例句与标签仍然保留，调度从新的活动历史开始。

记录精简归档或退出库时，移出的评分事件随同一事务保存到 `learning-records/history/reviews.json`。提交记录变更时一并提交该文件。`stats` 汇总活动和归档事件，`history` 返回在库 ID 的两段历史。旧归档已丢失的逐次分数不追补。`review-round` 和 `complete-review` 都接受每轮唯一的 `round_id`，重试沿用原 ID，同一记录已有该轮评分时不再计分。组合命令省略 ID 时按提交内容判重，独立的同分轮次请显式提供不同 ID。

```json
{
  "schema_version": 2,
  "revision": 1,
  "category": "grammar",
  "records": {
    "grammar:present-perfect-experience": {
      "id": "grammar:present-perfect-experience",
      "category": "grammar",
      "status": "learning",
      "title": "现在完成时表示经历",
      "explanation": "...",
      "source": "...",
      "example": "...",
      "tags": [],
      "first_learned_at": "...",
      "last_learned_at": "...",
      "learned_count": 1,
      "mastery_score": 0,
      "review_count": 0,
      "high_score_streak": 0,
      "last_reviewed_at": null,
      "next_review_at": null,
      "lapse_count": 0,
      "mastered_at": null,
      "review_history": []
    }
  }
}
```

旧数据迁移会保留已有数量、分数和时间。旧格式没有保存逐次评分，因此 `review_history` 只从 Schema v2 启用后开始积累。

`exam-papers/<paper_id>.json` 使用独立的 Paper Schema v2。文件保存一张试卷的题目、参考答案、mastered 素材映射及全部 `attempts`；每个 attempt 独立保存增量答案、跳过项、状态和最终评分。`paper_id` 采用 `<exam_type>-YYYYMMDDTHHMMSS-<8hex>`，标题采用 `<exam_name> 模拟卷｜<主题>｜YYYY-MM-DD`。首次提交答案时创建 `in_progress` attempt，评分成功后转为 `completed`，同一试卷可以继续追加新的 attempt。

试卷通过 `answer_keys` 定义作答面，通过 `objective_items` 定义可自动判分的答案与分值，通过 `subjective_components` 定义需要人工评价的评分项。`grading_scheme` 独立保存 `raw_max_score`、`reported_max_score`、可为空的 `pass_score`、`linear/identity` 换算方式、小数精度、可选 `rounding_step`、单位和成绩说明。因此存储和菜单不依赖 CET：四六级可以把无听力 65 原始分线性报告为 710 分制，IELTS 风格练习可以配置 9 分制、0.5 Band 舍入及用户目标 Band，没有统一合格线的考试可以把 `pass_score` 设为 `null`。

## 协调写入与回滚

每个写命令执行：

```text
获取本机进程写锁
  → 读取并校验当前 revision
  → 在内存中应用整个操作
  → 校验完整结果
  → 把 learning/familiar 与 mastered 记录按目录和 category 拆分
  → 只为内容变化的分类文件写入同目录临时文件并 fsync
  → 逐个原子替换受影响的分类文件
  → 发生跨文件写入失败时尽力恢复本轮已替换的文件
```

任一输入无效时不会开始写入。存储层使用本机独占文件锁协调多个写进程，单个分类文件通过临时文件替换保证原子更新；多个分类文件无法由文件系统一次提交，因此中途失败时执行尽力回滚。若回滚本身失败，命令必须报告可能残留的部分变更，调用方不得声称本轮已完整保存或完整撤销。服务层不执行 Git 提交；仓库内容的提交由调用它的 agent 按 `AGENTS.md` 单独完成。

## 常用命令

### 每日英语输出

发 `output` 开新题，发一条原过程笔记路径可以继续练。指定来源、口语、职场和难度的写法见[选题与回练](skills/daily-english-output/references/practice.md)。

```bash
python3 skills/daily-english-output/scripts/output.py plan "output: mixed speaking"
python3 skills/daily-english-output/scripts/output.py check --scene <情境短名> --task <任务短名> --prompt "<英文题面>"
```

`plan` 返回渠道、难度、候选目标和历史题面。两个命令都不写记录。新开、追加、重试和补讲的 `note.py` 参数见[过程笔记与保存](skills/daily-english-output/references/process-note.md)。

### 更正既有讲解

`python3 skills/learn-from-english/scripts/learning_records.py correct-text --input -` 从标准输入接收按已有记录 ID 索引的 JSON 对象。每条只可提供非空 `title` 或 `explanation`，也可以同时提供两者。返回 `changed` 列出改动字段。找不到记录或字段无效时整批拒绝，不增加学习次数、不改复习安排。已存在对应知识点笔记时，按[记录维护](skills/learn-from-english/references/maintenance.md)同步标题并核对讲解。

### 批量学习记录

```bash
python3 skills/learn-from-english/scripts/learning_records.py batch-upsert \
  --input new-records.json
```

输入可以是数组或 `{"records":[...]}`。只有相同 ID 会增加学习次数、合并标签、补空字段。明确传入 `supplement: true` 才会将新的讲解附加到原文，已有例句和原句保留。结果含 `match_reason`、`similarity`、`enriched_fields`。不同 ID 只提示 `possible_duplicates`，普通写入会直接保存新 ID。

- `batch-upsert --dry-run --input -` 预检整批，返回 `revision` 和每条的匹配结果。核对后用 `--expected-revision <revision>` 替代 `--dry-run` 提交。版本变化则拒绝写入。
- `learn-round --dry-run --input -` 接收包含 `records` 数组的对象，数组有 1 至 4 条不同 ID 的记录。每条预检结果提供笔记基础信息所需的 `tracking`。正式运行 `learn-round --input -` 时在对象顶层提供预检的 `expected_revision`，可附 `notes` 和 `menu`。前者按 ID 映射到包含基础信息表与讲解的完整 Markdown，后者含 `focus`、可选主记录 `id`（默认第一条）和 `grammar_explained`。记录批量提交后按 ID 调用 `note.py explain --check`，不覆盖已有讲解。返回 `records`、`notes`、可选 `menu`。若 `failures` 非空，退出码为 1，记录已保存，只重做失败步骤。
- `mistakes` 按在库知识点的实际错例次数降序返回来源分布和最近一次错例。错例含 `at`、`origin`、`source`、`example`，复习和试卷自动标记 `review`、`paper`，单独批次按 AGENTS.md 指定 `--error-origin`。普通讲解不累计错例，不推算旧记录的错误次数。

单条兼容命令仍可使用：

```bash
python3 skills/learn-from-english/scripts/learning_records.py upsert \
  --category grammar \
  --key present-perfect-experience \
  --title "现在完成时表示经历" \
  --explanation "..." \
  --source "..." \
  --example "..."
```

### 评分与错题协调写入

```bash
python3 skills/learn-from-english/scripts/learning_records.py complete-review \
  --input review-result.json
```

输入包含目标 `id`、`score` 和 `errors` 数组；`errors` 里每条可带 `category`，指明这条错误该落进哪个知识分类（缺省仍是 `errors`）。评分、状态转换、下次复习时间、历史事件和错误记录在一次加锁的协调写操作中处理；错题复用同一分类的相同 ID，匹配规则同批量学习记录。输入校验失败时不会写入；跨文件写入中途失败时执行尽力回滚，并由调用方明确告知用户本轮评分和记录未保存以及回滚结果。

旧的 `review` 与 `familiar-review` 命令仍可使用，但不能同时写入错题。

### 合并重复记录

```bash
python3 skills/learn-from-english/scripts/learning_records.py merge \
  --target errors:existing-record \
  --source errors:duplicate-record \
  --title "优化后的标题" \
  --explanation "优化后的说明"
```

`merge` 只允许合并同一 category 的记录，会保留标签、学习次数、复习次数和历史事件，删除来源记录，并按合并后的最低掌握分重新确定当前状态。合并会清理来源领取凭据、保留来源笔记并返回 `retained_notes`。

### 重新归类记录

```bash
python3 skills/learn-from-english/scripts/learning_records.py recategorize \
  --id usage:while-for-duration --category grammar
```

`recategorize` 把一条归错桶的记录搬到另一个分类（`--key` 可一并换键，默认沿用原 key）：状态、掌握分、复习次数与逐次历史、标签全部原样带走，不新建空白记录再补历史，旧 ID 上的复习领取凭据同时作废。它不动笔记：分类一变，笔记目录、文件名前缀和必写栏都要跟着变，所以目标路径或原路径只要有笔记文件就拒绝写入，需先自行处理那篇笔记。目标 ID 已存在时同样拒绝，这种情况通常该做的是 `merge`。

### 删除记录与笔记

```bash
python3 skills/learn-from-english/scripts/learning_records.py delete-record \
  --id errors:obsolete-pattern
python3 skills/learn-from-english/scripts/learning_records.py delete-note \
  --note notes/errors/errors-obsolete-pattern.md
```

`delete-record` 只删记录（未掌握、已掌握都认），笔记文件保持不动，返回 `id` / `category` / `status` / `file`（改动的那份分类 JSON）；同名笔记还在时额外回 `note_file`，提醒它已经成了指向空记录的孤儿。`delete-note` 删一篇笔记，并顺着笔记「基础信息」里的 `记录 ID` 把那条记录一并删掉：`--note` 取仓库相对路径 `notes/<category>/<category>-<slug>.md`，目录不在笔记分类里、前缀与目录不一致、文件不存在都直接拒绝；md 本身删不掉（权限、占用）时报错退出，
记录一条都不动。记录那一半只在「记录 ID 的分类等于笔记分类、且 key 与文件名对得上」时才删——ID 写错或过期时保留记录并返回 `record_error`，不顺着一个错 ID 删掉别的知识点；`paper` 分类的套题笔记只删笔记文件（试卷本身不在这里删）。两者都走记录库的同一套事务写入（锁、revision、未掌握 / 已掌握拆分、原子替换），返回值里的 `record.file` 指出这次改了哪份 JSON，供调用方提交；服务层照旧不执行 Git 提交。笔记分类只认 `notes/categories.json`：清单缺失或为空时 `delete-note` 直接拒绝，不猜兜底分类。记录那一半失败时默认仍以 `note_deleted: true` 退出 0（md 已经删了，原因在 `record_error`），加 `--strict` 则让它以退出码 1 收场，供按退出码判断的调用方使用。两个 `--keep-*` 开关让一边留下，所以一共有三种删法：`--keep-record` 只删 md（记录原样留在库里，`record_kept: true` 表示确实保留了一条本来会被删掉的记录，没有记录 ID 的笔记为 `false`，那个知识点之后仍可继续复习、只是不再有笔记做它的可读副本）；`--keep-note` 只删记录（md 原样留着，记录 ID 不属于这篇笔记或库里已经没有这条记录都直接报错，不让一次「只删记录」白按）；两个一起写等于什么都不删，拒绝执行。


### 已掌握记录自动删除

`mastered` 记录被抽查（`complete-review` / `review-round` 的 `review` 段）时，`RecordService.complete_review` 自己维护 `mastered_ten_streak`：本次 10 分 +1，否则清零；连击达到 `MASTERED_AUTO_DELETE_TEN_COUNT`（3）就把记录从 `mastered-learning-records/` 删除。**只删记录，笔记 md 原样保留**：之后仍可用笔记路径打开这个知识点的菜单，只是不出题、不再更新记录（见 `skills/practice-learning-records/references/note-path-entry.md` 的「记录已不在库中时」）。

- 计数存在 `mastered_ten_streak`，已列进 `RecordStore.MASTERED_FIELDS`：否则每次写入都被精简归档掉，连击永远数不到第 3 次。
- 存量迁移：旧口径入档时计数记 0，新口径记 1。`learning_records.py backfill-mastered-streak` 把库里计数仍为 0 的 mastered 记录一次补成 1，只补 0、重复执行不再累加，先跑 `--dry-run` 预览条数。
- 进 mastered 的那次 10 分也计入连击，记为第 1 次；所以入档后再连做 2 轮满分（合计连续 3 次 10 分）就会退出记录库。掉出 mastered（分数 < 10）当场丢弃该字段并报 0，重新掌握后要重新连击。
- 返回 `deleted: true`，带 `deleted_record`（`id` / `category` / `key` / `title` / `ten_streak` / `file`），没有 `note` 字段：自动删除不碰文件，所以也不会出现 `note_error`。
- `review-round` 命中时跳过笔记写入（记录已不在库，追踪行无从取），返回 `note_skipped: {"reason": "record-auto-deleted", "record": ...}`；笔记文件留在原处，`delete-record` / 自动删除都不得顺手删它。
- 该行为不区分分类：`errors` 分类里被复习到掌握的错误记录同样适用。

### 菜单和选题

```bash
python3 skills/learn-from-english/scripts/learning_records.py menu --context initial
python3 skills/learn-from-english/scripts/learning_records.py menu \
  --context review-complete --focus "present perfect"
python3 skills/learn-from-english/scripts/learning_records.py menu \
  --context review-complete --focus "present perfect" \
  --pinned-record "grammar:present-perfect-example"
python3 skills/learn-from-english/scripts/learning_records.py menu \
  --context review-complete --focus "present perfect" --focus-only

python3 skills/learn-from-english/scripts/learning_records.py next-review \
  --path errors-grammar --claim-owner <conversation-owner>
python3 skills/learn-from-english/scripts/learning_records.py next-review \
  --id "grammar:present-perfect-example" --claim-owner <conversation-owner>
python3 skills/learn-from-english/scripts/learning_records.py next-review \
  --mastered --random --claim-owner <conversation-owner>
python3 skills/learn-from-english/scripts/learning_records.py release-claim \
  --id <record-id> --claim-owner <owner> --claim-token <token>
python3 skills/learn-from-english/scripts/learning_records.py mastered-list
```

教学菜单可重复传入 `--also <id>` 列出最多三个同轮知识点。`switch-focus` 按 action 打开单点菜单。组合复习菜单支持 `pinned_record` 和 `focus_only`。

菜单 option 以 `kind` 决定分派，并为 CLI 操作提供结构化 `action`；调用方不得从 label 或 ID 猜行为。`menu --pinned-record <id>`（或单独的 `--focus-only`）生成只属于一个知识点的菜单：`pinned-review` 加 5 个跟进方向、场景对话与小故事，复习这一条时按 `next-review --id <id>` 抽题（记录自身的状态与分类决定选取，已掌握的那条也能定点复习）；`--focus-only` 用于记录已退出复习库的笔记，菜单里没有可 pin 的对象，只剩其余三项。`scenario-dialogue` 与 `focus-story` 不计分、不写 `errors`，但会把完整原文写入笔记，因此 `writes` 为 `true`。有习题的练习项（`starter-practice`、`practice: true` 的 `follow-up-learning`、`error-cluster-review`、`error-cluster-review-unclustered`）同样按 0 至 10 计分并输出得分行与判定表格，但得分只写 `notes/` 的笔记：不调用 `complete-review`，不改分数、状态、复习次数与下次复习，因此笔记里不写 `分类 · 状态变化` 这一行（状态没变就不写）。`follow-up-directions` 是只读的导航父项，把 5 个跟进方向作为 `children` 一次列全（不再按 focus 哈希抽 2 个），选中子项仍按 `follow-up-learning` 分派；每个方向带 `practice` 字段，`true` 出题组并计分，`false` 只讲解、不出题。`action.status` 固定映射为 `next-review --status <value>`，`action.random: true` 映射为 `--random`。综合复习项与跟进方向项都可以带 `children`，顶层编号为 `1`，子项编号为 `1-1`。菜单还会报告 `available_count`、`claimed_count`、`busy` 和 `disabled`，避免把暂时都被领取的记录显示成可立即抽取。

选题先考虑是否到期，再考虑到期时间、掌握分、遗忘次数和稳定 ID。普通继续复习按低分与遗忘次数加权；已掌握复习使用随机抽查。完整套题入口使用 `mastered-list` 返回已掌握素材。

普通复习题组、领取凭据和失败后待重试的写入 payload 只保留在当前对话，不写入学习记录或 session 文件。抽题时为当前对话生成 `claim-owner`，并保留返回的 claim token；`complete-review` payload 携带 `claim_owner` 与 `claim_token`，保存成功时校验并释放领取。未作答练习是当前回复的唯一操作入口。保存失败时保留原 payload 和领取凭据，仅提供重试或放弃；恢复操作优先于尚未展示的练习，保存成功或明确放弃后才出题。放弃或退出题组时调用 `release-claim`。上下文丢失后不能恢复普通题组，领取等待自动过期。

完整试卷在首次展示前通过 `paper-create` 保存。`paper-submit` 按试卷自己的 `answer_keys` 增量保存答案，`paper-get` 可在上下文丢失后恢复进行中 attempt，`paper-list --status completed --random` 支持随机重做历史试卷。`paper-complete` 自动计算客观题原始分、合并通用 `subjective_scores`，再按该卷的 `grading_scheme` 生成报告分和通过判定；结果不改变 mastered 记录的复习状态。

当前 CET profile 仍保留 57 个官方题位，其中听力 25 题只保留位置、不生成内容，实际可作答 32 项。写作、阅读、翻译合计 65 原始分并线性报告为 710 分制，报告分达到 425 判定通过；成绩说明必须标注“无听力模拟折算分，不是官方成绩”。

### 考试试卷历史

```bash
python3 skills/learn-from-english/scripts/learning_records.py paper-create --input paper.json
python3 skills/learn-from-english/scripts/learning_records.py paper-list --status unanswered
python3 skills/learn-from-english/scripts/learning_records.py paper-list --status completed --random
python3 skills/learn-from-english/scripts/learning_records.py paper-get \
  --paper-id <paper-id> --attempt-id <attempt-id>
python3 skills/learn-from-english/scripts/learning_records.py paper-submit --input answers.json
python3 skills/learn-from-english/scripts/learning_records.py paper-complete --input grading.json
python3 skills/learn-from-english/scripts/learning_records.py paper-menu
```

`paper-menu` 返回未作答试卷树、进行中 attempt 树和随机重做入口，供两个英语技能统一插入 `Popular Menus`。`paper-complete` 在同一写锁下协调保存 completed attempt 和用户实际展示且已解释的错误；任一步失败时恢复试卷与学习记录文件。放弃失败的评分保存只丢弃待提交评分，不删除已经增量保存的答案。

### 复习笔记

`notes/` 下的 Markdown 笔记是可读副本，按分类分目录存放
（`notes/<category>/<category>-<slug>.md`，目录名与文件名前缀一致），也只能通过脚本写入。
讲解写成文件级的 `## 讲解` 小节（紧跟 `## 基础信息`、在所有日期区块之前，一个知识点只有一份），同一知识点的复习继续追加到同一个文件：

```bash
python3 skills/take-english-study-notes/scripts/note.py append \
  --file notes/errors/errors-back-west-spacing.md \
  --content-file - --check <<'EOF'
# 2026-11-07 21:30 · 复习
…本轮区块全文…
EOF
python3 skills/take-english-study-notes/scripts/note.py replace \
  --file notes/errors/errors-back-west-spacing.md \
  --heading "# 2026-11-07 21:30 · 复习" \
  --content-file - <<'EOF'
# 2026-11-07 21:30 · 复习
…修正后的本轮区块全文…
EOF
```

`write` 给整篇编辑的调用方（如外部编辑器的「保存」）：`--file <笔记>` + `--content-file -` 接全文，候选正文先原子落盘再交给校验器，**校验不过就立刻回滚成保存前的正文并返回 `check.issues`**（进程退出码 1，`written: false`），仓库里不会留下被拒的稿子；`note_status` 为 `unverified` 表示校验器不可用、正文照写。它不做块合并，也不替你重排轮次——需要改某一块仍用 `append` / `replace`。

区块走标准输入，不落中间文件；确需文件时用 `mktemp` 生成唯一路径，**不要**用 `/tmp/note-block.md` 这类固定路径，否则并行会话会互相覆盖内容源。`append` 在 `notes/.notes.lock` 上取排他锁，锁内完成“读现有文件 → 追加 `---` 分隔 → `os.replace` 原子替换”，因此多个会话同时写同一个笔记文件不会互相覆盖。判重按「标题 + 正文」：同标题同内容返回 `appended: false, duplicate: true`（不要重试）；同标题但内容不同不会丢内容，命令会把时间顺延到不冲突且保持升序的分钟并返回 `heading_adjusted: true` 与新的 `heading`。同一轮里隔天再练同一菜单项时，题组仍写进文件最新那个日期区块（不按今天的日期新建区块，区块标题保持本轮开始那天），日期标题不变；同一天存在多个区块、或同一区块里同一菜单项被选中第二次时，小节标题按该天的顺序自动编号（`## <选项原文> - 01`、` - 02`，单份不带后缀），一节一表、题号各从 1 起。每份带习题的菜单项小节（含 `## 本轮习题`）在自己的标题下先写三行表 `生成时间` / `本轮得分` / `题量与错题数`：`生成时间` 由写入脚本按实际落盘时刻自动盖章（可以晚于轮次标题时间，但不允许更早，后续重写原样保留），它是这一节真实发生时间的唯一来源。小节还会自动带上派生内容：标题行右侧挂一个隐藏锚点 `<a id="practice-<date>-<HHMM>-<8 hex>"></a>`（日期与时间取自该节的 `生成时间`；同一菜单项当天有多份小节时末尾再拼 ` - 01` / ` - 02` 序号；渲染时不可见，点击直接落在标题上），文件级同名小节的讲解内容之后放一行 `复习历史：` + 一块 `<!-- practice-index -->` … `<!-- /practice-index -->` 索引块，按时间倒序列出该菜单项全部习题小节的链接（新的在前）；`## 讲解` 的讲解内容之后另有一行 `复习历史：` + 一块 `<!-- round-index -->` … `<!-- /round-index -->` 复习目录，列出每个日期区块的 `## 本轮习题`（各自也在标题行右侧带 `round-` 锚点）。习题索引条目的时间取自该小节的 `生成时间`（`<日期> <HH:MM> · <复习|练习|套题>`），所以点开链接能看到这一节真正写在几点；`round-index` 里 `## 本轮习题` 的条目仍与日期区块标题同口径。同一天同一菜单项有多份时在末尾按时间先后补 ` - 01`、` - 02`。这些都在每次写入和 `check --all --fix` 时按真实小节重建，不要手写。`append-section` 用同一把锁把单个 `## <菜单项>` 小节插到既有区块最前（`## 本轮习题` 之后、既有小节之前，区块内小节按落盘时间倒序、新的在前），区块其余内容一字不动，因此给已有区块补一节不需要整块重写；`append-part` 是它的小粒度版本：只往某个既有小节的末尾补一段（故意给同一个小节多补几道 `### <n>. <题型>` 题时用；同一菜单项再选一次应当用 `append-section` 新建带序号的同标题小节，不再并节；故事 / 对话原文的第二次生成走 `append-explain-part`，写进文件级讲解区并按 `故事原文 2 · <标题>`、`场景对话原文 2 · <标题>` 编号（每段原文都必须带标题，缺标题会被写入命令拒绝），不新建小节；`replace` 只用于修正本轮自己写错的区块，一次只允许改一个小节（批量迁移逐节加 `--rewrite-section`，返回 `modified_sections`），并在锁内自动保留新内容没有带上的既有小节（返回 `preserved_sections`），只有 `--drop-section` 显式列出的小节才允许真的删除。

`skills/take-english-study-notes/scripts/note.py` 是复习笔记的统一入口，写入与校验都在 `take-english-study-notes` 内完成（`note_store.py` 负责锁与原子替换，`check_note.py` 负责校验），不需要安装其他 skill 才能写。唯一跨 skill 依赖是只读的记录事实：追踪表比对通过 `learning_records.py record-tracking --id <id>` 取回期望值（按 `$LEARN_ENGLISH_CLI`、仓库内同级目录、安装位依次查找），取不到时返回 `tracking_skipped` 而不阻断写入。写入命令会自己完成三件事：撞上已有笔记时拒绝另建文件并给出应复用的路径；校验不过时自动执行可安全修复项再复检（`auto_fixed`）；把追踪表与规范记录逐字段比对，不一致时返回 `tracking_mismatch` 与 `tracking_expected`，其中记录直接拥有的 `累计复习次数` / `下次复习` 会按记录值自动回填（`basic_info_synced`），其余字段仍需调用方修正；已有笔记顶部停在旧值时用 `note.py sync --file <笔记>` 就地修复。本地体检用 `note.py check --all`。笔记里的双链 `[[<category>:<key>|<原文>]]`（`|` 后是这一处原话，表格里写成 `\|`）只允许指向**已经有笔记文件**的记录，断链、指向自己、写在日期区块里都算 issue；正文里残留的裸记录 ID 一律在 `advisories` 里以 `跨笔记引用` 列出——目标已有笔记的改写成双链，还没有笔记的删掉（目标没有笔记就不写引用）。目标笔记后来才建立时，用 `note.py relink --section "<小节>" --link "<原文>=<category:key>"` 把讲解区那一处提法本身换成双链（原话放进 `|` 后面当显示文字，前后不加「见」、不加括注，句子其余文字不动，也不整节重写）。讲解落盘后 `explain` 的返回里带 `mention_audit`，`note.py link-scan --file <笔记>` 也能单独列出别的笔记讲解区里还没加双链的同族提法（跳过同节已链、折叠原文块与已经链过本记录的行；一行里链的是别的记录不算链过，裸提照样报出），列出的每一条都要落判：符合判据的补链，不符合的说明不链的理由；反方向由 `explain`、`append-explain-section` 返回里的 `link_audit`（或 `note.py link-scan --file <笔记> --outbound`）报出——本篇讲解提到别的记录却留成纯文本时，那一侧没有别的检查会看到。`--check` 结果放进 `check` 字段，并用 `check_ok` / `note_status` 区分写入与合规：`valid` 通过，`invalid` 表示写入成功但校验未过（进程退出码 1），`unverified` 表示校验器不可用。笔记格式的唯一规则来源是 `skills/take-english-study-notes/references/note-format.md`（追加与改写细则在 `note-format-append.md`，校验与迁移在 `note-format-validation.md`），版式以 `templates/review-note.md` 为准。一轮有作答的复习用 `learning_records.py review-round` 一次完成评分、写笔记、校验与后续菜单，不必逐条调用。日期区块里第一个二级标题就是该轮题组标题：没有菜单项标题的题组用兜底标题 `## 本轮习题`，题目自带菜单项标题时直接用那个标题，本轮信息表就挂在它的标题之下、第一题之前（`生成时间` / 本轮得分 / 题量与错题数；`分类 · 状态变化` 只在这轮真的改了记录状态时才插进 `生成时间` 之后，没改就整行不写）；同一区块里另有带习题的菜单项小节时，那些小节各写一张三行表（`生成时间` / `本轮得分` / `题量与错题数`），永远不带 `分类 · 状态变化`。有习题的菜单项一律 0 至 10 计分，得分只写笔记；`分类 · 状态变化` 只在这轮真的改了记录状态时出现，练习轮次和状态没动的轮次整行不写。

### 查询和统计

```bash
python3 skills/learn-from-english/scripts/learning_records.py list --category grammar
python3 skills/learn-from-english/scripts/learning_records.py list \
  --category grammar --status all --brief
python3 skills/learn-from-english/scripts/learning_records.py search \
  --query "present perfect"
python3 skills/learn-from-english/scripts/learning_records.py search \
  --query "article" --status learning --status familiar
python3 skills/learn-from-english/scripts/learning_records.py summary \
  --include-familiar \
  --include-mastered
python3 skills/learn-from-english/scripts/learning_records.py history \
  --id grammar:present-perfect-experience
python3 skills/learn-from-english/scripts/learning_records.py stats --period 30d
python3 skills/learn-from-english/scripts/learning_records.py error-clusters
python3 skills/learn-from-english/scripts/learning_records.py error-cluster-get \
  --id <cluster-id>
python3 skills/learn-from-english/scripts/learning_records.py error-cluster-get \
  --unclustered --limit 8
python3 skills/learn-from-english/scripts/learning_records.py familiar-list --brief
python3 skills/learn-from-english/scripts/learning_records.py snapshot --record "<record-id>"
python3 skills/learn-from-english/scripts/learning_records.py snapshot --notes
python3 skills/take-english-study-notes/scripts/note.py sections \
  --file "notes/<category>/<category>-<slug>.md" --section "## <section title>"
```

`search --query "<核心表达>" --brief --limit 5` 只取前五条摘要。支持中文、ID、历史 key 和英文词界。完整表达未命中时要求首个有效词和至少一个其他有效词同时命中，返回 `matched_tokens`。省略 `--limit` 时完整匹配全部返回，按词兜底最多 15 条。`search` 默认检索全部状态，按相关度排序，并返回 `matched_fields`、`snippet` 和 `relevance`；调用方可以用重复的 `--status` 限制范围。`list` 的 `--status` 默认只列 `learning`，传 `--status all` 可一次查 learning / familiar / mastered；`familiar-list` / `mastered-list` 仍按各自状态只查一类。`stats` 在基础总数与事件之外返回 `snapshot_totals`、`daily`、`by_category`、`score_distribution`、`due_backlog`、`mastered_random_pool`、`lapse_count` 和 `mastery_count`；其中 `due_backlog` 只统计仍需调度的 learning/familiar 记录，已掌握记录作为随机抽查池单列。

`error-clusters` 默认返回**精简**结果：`clusters`（id / label / count / record_ids）与 `options`（脚本生成的错题专题菜单项，含未归类入口）、`unclustered_count`、`tag_families`（最多 12 条）+ `tag_family_total`，不再内联全部记录（`errors` 记录上百条时输出从 230 KB 降到 17 KB 量级）。需要某一类的完整材料时用 `error-cluster-get` 取回精简字段（id / title / explanation / source / example / tags / mistakes），它的 `--minimum-size` 必须与 `error-clusters` 一致，否则拿到的 cluster id 可能对不上；它不自动合并记录，也不改变多个规范记录的分数。`list` / `familiar-list` / `mastered-list` 加 `--brief` 可省略 `review_history` 与调度时间戳。

`snapshot` 是一次拿齐“仓库现在到哪了”的只读入口：`git_head`、笔记文件清单、每个文件的**轮次区块与 `##` 小节标题索引**、`record_files`（记录 ID → 笔记文件，记录已改名也能定位）。结果缓存在 `.cache/snapshot.json`，默认 30 分钟有效（`--max-age` 可改，`--refresh` 强制重建），命中时带 `source: cache` 与 `age_seconds`；`live_git_head` 与 `head_drift` 给出一次实时 HEAD 比对，`head_drift: true` 表示工作树已被别的会话推进，只读展示可继续，写入前再 `--refresh`。笔记写入已独立到 `take-english-study-notes`，不再刷新这份快照；写前确认目标区块用 `skills/take-english-study-notes/scripts/note.py sections`，需要新的仓库索引时再跑 `snapshot --refresh`。缓存只是加速层：读索引前会比对文件的 `size` 与 `mtime`，不一致就回退到真实解析，删掉缓存文件也永远安全。菜单 option 现在带 `writes`：`false` 的项（学习进度、错题聚类、剖析当前题、历史试卷导航等）只展示内容，不做仓库核对；场景对话和小故事会写笔记，校验器只在写入路径运行。

`sections` 是写笔记前的只读体检：返回该文件讲解区已有的 `##` 小节（`explain_sections`）与全部轮次标题、每个轮次下的 `##` 小节标题，`--heading` 只看一个轮次；带 `--section "## ..."` 时额外返回 `has_section`，据此决定 `append-explain-section`（讲解区新建）、`append-explain-part`（讲解区再补一段原文）、`append-section`（日期区块新建带习题的菜单项）、`append-part`（日期区块既有小节补一段）还是 `replace --rewrite-section`，不必拼好整段内容再被拒。它同样走缓存索引，文件被外部改动时自动回真实解析。正常的一轮复习不需要先跑它：`review-round` 会自己判断小节是否已存在；这条命令留给单写和排查用。

### 校验、修复和迁移

```bash
python3 skills/learn-from-english/scripts/learning_records.py validate
python3 skills/learn-from-english/scripts/learning_records.py repair --dry-run
python3 skills/learn-from-english/scripts/learning_records.py repair
python3 skills/learn-from-english/scripts/learning_records.py migrate-v2 --dry-run
python3 skills/learn-from-english/scripts/learning_records.py backfill-mastered-streak --dry-run
```

`validate` 检查 Schema 版本、规范化 ID、字段类型、ISO 时区时间、状态关系、分数范围、标签重复、复习计数和时间先后关系。`repair` 只处理无歧义问题，并支持预览。`backfill-mastered-streak` 是一次性迁移：把旧口径下进 mastered 时计数为 0 的记录补成 1（入档那次 10 分记作第 1 次连击），只补 0、重复执行不再累加；计数本来就非 0 的旧记录不在这条命令范围内。

## 外部工具契约（`contract.json`）

仓库根的 `contract.json` 声明外部工具（目前是 `my-dashboard` 的英语页与复习库页）依赖的那几件事。
表里任何一项变了都要同时把 `contractVersion` +1，外部工具才不会拿着旧口径继续读：

| 字段 | 值 | 含义 |
| --- | --- | --- |
| `contractVersion` | `5` | 契约版本；其余字段任一变化都要 +1 |
| `python` | `python3` | 调用下面三个脚本命令的解释器 |
| `grammarDir` | `grammar` | 语法讲解目录（仅读） |
| `notesDir` | `notes` | 笔记目录（相对仓库根） |
| `recordsDir` | `learning-records` | 学习中的记录目录（仅读） |
| `masteredRecordsDir` | `mastered-learning-records` | 已掌握的记录目录（仅读） |
| `categoriesFile` | `notes/categories.json` | 分类清单唯一来源 |
| `commands.writeNote` | `skills/take-english-study-notes/scripts/note.py write` | 整篇写入。传入 `--expected-sha256` 时在锁内核对原文件哈希，文件变化或消失则返回 `ECONFLICT` 并以 3 退出 |
| `commands.deleteNote` | `skills/learn-from-english/scripts/learning_records.py delete-note` | 删笔记连同它的记录 |
| `commands.deleteRecord` | `skills/learn-from-english/scripts/learning_records.py delete-record` | 只删记录，笔记文件不动 |

外部工具只在开发期按本机路径读这套数据，生产构建用构建期快照，不依赖本仓库存在。
`contract.json` 不是说明文档：`skills/learn-from-english/tests/test_rule_invariants.py` 里的
`RepoContractTest` 会核对它声明的目录与命令真实存在、骨架字段与仓库实际一致，写歪了就测试失败。

## 目录结构

```text
.
├── AGENTS.md
├── contract.json
├── learning-records/
│   ├── errors.json
│   ├── grammar.json
│   ├── phrases.json
│   ├── usage.json
│   └── vocabulary.json
├── mastered-learning-records/
│   ├── errors.json
│   ├── grammar.json
│   ├── phrases.json
│   ├── usage.json
│   └── vocabulary.json
├── exam-papers/
│   └── <paper_id>.json
├── notes/
│   ├── categories.json
│   ├── daily-english-output/
│   ├── README.md
│   └── <category>/
│       └── <category>-<slug>.md
├── skills/daily-english-output/
│   ├── SKILL.md
│   ├── agents/openai.yaml
│   ├── references/
│   ├── scripts/output.py
│   └── tests/
├── skills/learn-from-english/
│   ├── SKILL.md
│   ├── agents/openai.yaml
│   ├── scripts/
│   │   ├── learning_records.py
│   │   └── learning_records_tool/
│   └── tests/
├── skills/practice-learning-records/
│   ├── SKILL.md
│   ├── references/
│   │   ├── exam-papers.md
│   │   ├── error-explanation.md
│   │   ├── failure-recovery.md
│   │   └── knowledge-recording.md
│   └── agents/openai.yaml
└── skills/take-english-study-notes/
    ├── SKILL.md
    ├── references/
    │   ├── note-format.md
    │   ├── note-format-append.md
    │   └── note-format-validation.md
    ├── templates/review-note.md
    ├── scripts/check_note.py
    ├── scripts/note.py
    ├── scripts/process_notes.py
    └── agents/openai.yaml
```

## 测试

```bash
python3 -m unittest discover -s skills/daily-english-output/tests -v
python3 -m unittest discover -s skills/take-english-study-notes/tests -v
python3 skills/take-english-study-notes/scripts/note.py check --all
python3 -m unittest discover -s skills/learn-from-english/tests -v
python3 skills/learn-from-english/scripts/learning_records.py validate
python3 -m compileall -q skills/learn-from-english/scripts skills/learn-from-english/tests
git diff --check
```

测试覆盖批量校验与协调回滚、重复学习、评分与错题写入、状态转换、评分历史、间隔调度、上下文化菜单、旧数据迁移、校验修复、故障注入、CLI 兼容、`contract.json` 与实际骨架一致和服务层不介入 Git。这些检查只在本地按上面的命令手动跑，仓库不带远端自动校验。
