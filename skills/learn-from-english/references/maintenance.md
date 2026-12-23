# 记录维护

## 合并重复记录

确认两条记录指向同一义项和机制，核对双方讲解、例句、复习历史和已有笔记。保留目标 ID，把需要保留的讲解与例句整理成完整文本，按仓库 README 的合并命令显式传入。先核对来源笔记独有内容，必要时经笔记工具补入目标并校验。合并只操作记录，逐项报告返回的 `retained_notes`。保留来源原件及其习题、故事、对话和历史，不能因已合并记录就删除笔记。仅在用户明确要求删除、且独有内容已妥善处理后，才按下文处理删除。

## 删除记录与笔记

用户明确要求删除某条知识点或某篇学习笔记时才动删除，且只走 `learning_records.py` 的 `delete-record` 与 `delete-note`。命令的三条删法、各种拒绝口径、删完的 `link_cleanup` 收尾只在仓库根目录 `AGENTS.md`「Deletion of records and notes」与 `README.md`「删除记录与笔记」维护，这里不复述。

本 skill 只补一条自己的职责：`delete-record` 同时清掉这条记录上未过期的复习领取凭据，凭据不会残留指向已删记录。

**已掌握记录自动删除**只在 `README.md`「已掌握记录自动删除」与 `skills/practice-learning-records/SKILL.md` 维护。这里只需要认得 `deleted: true` 表示该知识点已退出复习库、笔记 md 还在，并如实说明；不要替它删笔记，也不要因为记录没了就把笔记当孤儿清理。

## 更正既有讲解

只修正旧的讲解或标题、不发生新学习时，按仓库 `README.md`「更正既有讲解」调用 `correct-text`。新作答与新讲解仍走原本的记录流程。若改了标题且有对应知识点笔记，按下节同步笔记。

## 改记录标题

一条记录扩到同族新成员（`the moment` 扩到 `the instant` / `the minute`，`hardly` 扩到 `scarcely` / `barely`）时，成员必须写进标题：标题是别的笔记**裸提**这个成员时唯一的扫描入口，`note.py link-scan` 的扫描词表就取自记录 key 与标题里的英文词。标题不跟着扩，别的笔记写着 `the instant`、没有任何双链，扫描也看不见它，引用漏更新就又一次变成查不出来的问题。

```bash
python3 skills/learn-from-english/scripts/learning_records.py retitle --id "<category>:<key>" --title "the moment / the instant / the minute + 从句：一……就……"
```

- 只改标题，状态、复习次数、逐次历史、标签一律不动；返回 `previous_title`、`title`、`changed`、`status`、`file`。
- 改完必须接着 `python3 skills/take-english-study-notes/scripts/note.py sync --file <笔记>` 回填笔记的「目标知识点」行（顺手写入不会改这一行，只报 `tracking_mismatch`），再跑 `note.py check --all`：标题覆盖到的成员一旦还挂在链接外，会被报成「链接显示范围被切开」，按提示用 `relink --extend` 并回。
- 全套顺序：`retitle` → `note.py sync` → `note.py check --all` → 逐处 `relink --extend`，缺任何一步都会留下看不见的旧引用。\n