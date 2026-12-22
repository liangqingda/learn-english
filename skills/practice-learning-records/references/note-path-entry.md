> 本文件是 `skills/practice-learning-records/SKILL.md` 的分支参考（从笔记相对路径进入）。只在用户整条消息只是一条复习笔记相对路径时读取。
> 这一入口只定位知识点并给菜单，不出题；出题、评分、写笔记的共用步骤只在 `SKILL.md` 的「开展普通复习」「评分与协调记录」「生成本轮学习笔记」维护一份，这里不重复。

## 从笔记相对路径打开知识点的菜单

用户消息（去掉首尾空白、可带反引号或引号）整条只是一条复习笔记的相对路径，形如
`notes/errors/errors-before-begin-gerund-or-clause.md`（也接受带仓库根前缀的写法、迁移前的平铺写法
`notes/errors-before-begin-gerund-or-clause.md`（按文件名前缀解析到同一个笔记文件），以及归档路径
`notes/archived/errors-before-begin-gerund-or-clause.md`）时，只做两件事：定位它对应的知识点，然后展示脚本生成的后续菜单。

这一轮**不出题、不判分、不领取 claim、不写笔记**，也不要把这条路径当成文件操作或查询去回答。它仍是复习触发，不走
`AGENTS.md` 的工程语境豁免；要做到「直接看到菜单」，而不是先看到一组题再等作答。

1. 先跑 `python3 skills/take-english-study-notes/scripts/note.py sections --file <path>` 取 `record_id`。
   文件不存在、不在 `notes/` 下、是 `README.md`、或返回不出 `record_id` 时，如实说明定位不到知识点，
   并给出可用路径提示（`python3 skills/take-english-study-notes/scripts/note.py list` 的输出），不要猜记录、不要凭空造知识点。
2. 用返回的 `record_id` 取 `title` 作为菜单焦点：`learning_records.py list --category <category> --status all --brief` 按 id 精确筛出
   `title`、`status`（口径见 `SKILL.md`「数据边界」）；要确认记录→笔记的对应关系再跑
   `learning_records.py snapshot --record <record_id>`（命中缓存时可能滞后于刚建的笔记，
   `record_file: null` 不代表文件不存在，以用户给的路径和第 1 步的 `record_id` 为准）。这些查询都不增加学习或复习次数。
3. 展示这个知识点自己的菜单：焦点用第 2 步取到的 `title`，记录用第 1 步的 `record_id`：

   ```bash
   python3 skills/learn-from-english/scripts/learning_records.py menu --context review-complete --focus "<title>" --pinned-record "<record_id>"
   ```

   这一份菜单只装该知识点自己的动作：复习这一条知识点、5 个跟进方向、场景对话、小故事；复习库级别的入口
   为什么不在这里，见仓库根目录 `AGENTS.md` 的英语学习菜单一节。脚本已按这个范围生成，不要自己补回。
   记录已不在库中时改用下一节的命令。
   不加 `--has-answer-errors`（本轮没有任何作答），也不加 `--current-exercise-explained`。
   严格按返回的 `options` 顺序与 `label` 原文平铺展示（单一知识点的菜单不显示 `Popular Menus` / `Other Menus` 分组标题，判据见仓库根目录 `AGENTS.md` 的英语学习菜单一节；编号与 emoji 规则同那一节），不自行增加、删除、改名、重排或估算数量。
4. 回复只给两样东西：一行标题点明知识点（用第 2 步取到的 `title`），紧跟第 3 步生成的菜单。不列笔记路径、
   `record_id`、分类状态、复习次数这类表格，也不单独声明“本轮没有出题、没有计分”——菜单里没有题面已经说明了这一点；
   同理不要泄露任何题面或答案方向。菜单项被选中后按「处理数字选择」正常分派（`pinned-review`、`follow-up-learning`、
   `scenario-dialogue`、`focus-story` 等各自开启自己的动作）。
5. 这一轮不产生笔记区块：不写日期区块、不更新 `累计复习次数` / `下次复习`，也不做笔记校验。

## 菜单之后的追问

这一轮仍然只出菜单、不写笔记；用户接着发来的如果不是数字或数字路径，而是追问（“这里没看懂”“为什么是这种语气”“再举几个例子”），就按 `SKILL.md`「追问与答疑」处理，流程与判据只在那一节维护。菜单没有被选中，不追加题组，也不把追问当成又一条笔记路径重新定位。

## 记录已不在库中时

已掌握记录连续三次 10 分后记录被自动删除，笔记 md 保留（这是设计好的状态，不是数据损坏）。只有第 2 步带 `--status all` 也没查到这条记录时才走这一节；用户再发这条笔记路径时：

- 照旧只给菜单：第 2 步查不到记录，就从笔记正文取焦点——`## 讲解` 的栏目标题、或 `记录 ID` 行之后的 `目标知识点` 值；
  仍然跑 `menu --context review-complete --focus "<焦点>" --focus-only`（记录没了就没有可 pin 的对象），不报「定位不到知识点」，
  也不凭空补一份记录里没有的讲解。
- 仍然**不领取 claim**、不出题、不写 `review` 段、不写笔记区块：没有记录可写，硬写会报 `record does not exist`。
- 回复照第 4 步只给标题与菜单，只多一句该知识点已退出复习库（记录已删）、笔记保留、之后这条路径只用来打开菜单、
  不再更新记录——这是对第 4 步的唯一增补，不要顺势展开状态表格。
- 想继续练这个知识点时，由用户在菜单里选跟进方向（`follow-up-learning`）、场景对话或小故事，按那些项自己的规则执行；
  不因为「记录没了」就自动生成题组。