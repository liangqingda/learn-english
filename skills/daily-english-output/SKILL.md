---
name: daily-english-output
description: Run a short, user-initiated English writing or speaking output session with focused feedback and a second attempt, and drill a recorded session note by asking new output questions drawn from its knowledge points.
---

# Daily English Output

## Trigger and precedence

This skill has two entries, and both are decided before the general English-input rule in the repository's `AGENTS.md`.

- **Fresh session.** The trimmed message begins with the standalone command `output`, case-insensitively, after optional leading whitespace. The token must end at the message boundary or be followed by whitespace, `:`, or `：`. Examples include `output`, `output:`, and `output: describe your morning`. Do not trigger on the token embedded in another word, later in a sentence, or solely because the user asks for an English exercise in other wording.
- **Drill on a recorded note.** The trimmed message, with optional backticks or quotes removed, is exactly one relative path to a file under `notes/daily-english-output/`; a repository-root prefix is also accepted. One path and nothing else: any other word, a second path or a question beside it does not match this entry.

Neither entry also runs `learn-from-english` for the same message. A bare note path is a practice trigger, not a file operation, so the engineering-context exemption in `AGENTS.md` does not remove it from this skill. A leading `learn:` still overrides both and explicitly requests the general learning flow.

## Session flow

1. Treat text after `output` and its optional separator as an optional topic. Before presenting a prompt, check for repetition.
   - Read the prompts in completed notes under `notes/daily-english-output/` (excluding the README) and check the current conversation for prompts already offered.
   - Compare the situation and communicative task, including paraphrases and translations. A different wording or setting alone does not make the same task fresh.
   - If no topic is supplied, choose a concrete everyday prompt that differs in situation and task where possible. If it overlaps, generate another candidate and check again before showing it.
   - If the user explicitly requests an overlapping topic, respect the request and vary the task where possible. If no history exists, proceed with a fresh prompt.
2. Ask for either 3–5 written sentences or about one minute of spoken English. For voice input, work with the transcription or audio content available in the conversation.
3. Wait for the user's first attempt. Do not provide a model answer before it.
4. Give concise, encouraging feedback. Preserve the user's meaning and voice. Correct clear errors, then highlight at most two useful improvements in grammar, vocabulary, collocation, or natural phrasing. If the response is already sound, say so and offer one optional refinement. Every correction carries the account「What an explanation owes」requires — a label such as “这里用 saying 更自然” is not an explanation.
5. Ask the user to rewrite or say it once using the error explanations. Do not provide a complete corrected version before the second attempt. Keep the second attempt as the sole action surface until the user responds or explicitly stops.
6. After the second attempt, briefly recognize what improved, explain remaining errors, and provide a corrected version of that attempt. Preserve any change of meaning and identify one reusable expression or pattern — the summary owes that pattern an entry like every other taught point. If the user declines another attempt, close without pressure.

## Drill on a recorded note

A recorded note is the source of the practice, not the practice itself: the situations it has used are already on the page, and what the learner wants now is more output built on what that note taught.

1. Read the note first: every `## 🎯 练习题目` group with its prompt and the attempts beneath it, and every entry of `## 🧠 练习小结`. The summary holds what was taught; the groups hold what was already asked and how each attempt failed.
2. Choose the points this round targets, in this order: points no earlier round in this note has drilled yet, taken in the summary's order; once every point has had a round, the points whose errors survived into the learner's second attempt. Take only as many as one situation can carry naturally — usually one to three — and never repeat a combination and kind of situation an earlier round already used.
3. Write one new prompt: a concrete situation and communicative task that differs in situation and task from every prompt in this note and from the prompts of other completed notes. The situation itself must force the target points — the message that has to be passed on, the order in which two things happened, the person being asked for something — so the prompt never names the structure or tells the learner which grammar to use. Ask for 3–5 written sentences or about one minute of spoken English, and add the Chinese translation.
4. Run the same attempt loop as the session flow: wait for the first attempt, keep feedback to clear errors, ask for the second attempt, then recognize what improved, give the corrected version of that attempt and name one reusable point. Nothing from the note is shown before the attempt, and the per-attempt limit of two improvements still applies.
5. After the second attempt, or after an explicit stop, append this round to the note the user sent. One thread stays in one file, and the learner continues by sending the same path again.

## Process note layout

One practice thread, one file: a note gathers the rounds that drill one topic — the same knowledge points coming back in situations that differ from round to round — and every later round appends to that file.

```text
> **练什么**：这一份练什么        one line at the top: the scope, in Chinese
## 🎯 练习题目                    one round; 练习题目一 / 二 … from the second round on
prompt + Chinese translation
### ✍️ 第一次作答                 the attempt, then 🔍 错误讲解
### ✍️ 第二次作答                 when provided: the attempt, 🔍 错误讲解, ✨ 正确版本
## 🎯 练习题目二                  the next round, appended below
## 🧠 练习小结                    one shared summary, last
```

- The first line states what this file practices: the topic and the kind of information every round has to get across, in one Chinese sentence. It is not a round's situation — that lives in the round's own prompt, and later rounds deliberately take different ones, so a line written around the first prompt stops being true as soon as the second round arrives. When a round widens the scope, widen this line with it. A drill reads it, together with the prompts, to know what this file is about.
- Heading levels carry the structure: a round is `##`, its attempts are `###`; nothing goes deeper, and the file has no title heading.
- Numbering: a file with one round writes `## 🎯 练习题目`; from the second round on, every round is numbered in time order `## 🎯 练习题目一`, `## 🎯 练习题目二`, … and the first one is renamed when the second arrives. Rounds are appended chronologically, newest at the bottom.
- One `## 🧠 练习小结` closes the file and is shared by every round: new knowledge points are added to that section, never to a second summary.
- `✨ **正确版本**：` follows that round's own second attempt; the first attempt gets error explanations and local corrections only.
- `🔍 **错误讲解**：`, `📌 **表达逻辑**：` and `✨ **正确版本**：` stay bold labels inside the attempt section and never become headings.

## Session notes and learning records

Record every completed round in a process note under `notes/daily-english-output/`. A fresh session creates the file with a date-and-time name in `YYYY-MM-DD-HHMM-<short-ascii-topic>.md` form; a drill appends its round to the note the user sent. Write after the user's second attempt, or after they explicitly stop following feedback. Include the prompt, both attempts verbatim when provided, and error explanations for each attempt. Omit a complete corrected version for the first attempt. Include the complete corrected version after the second attempt when provided. Explain each substantive correction with the original wording, replacement, and the account「What an explanation owes」requires. Distinguish clear errors from optional naturalness improvements and flag corrections that depend on intended meaning. Include a brief outcome for the round. If the user stops before submitting an attempt, add no round to the file, and create no file for a fresh session.

Keep process notes separate from reusable knowledge records. Do not turn the whole draft into a knowledge record. When an attempt reveals a reusable learning point or a genuine error in this explicit practice, follow `AGENTS.md` and `learn-from-english` rules to search and upsert only the substantive knowledge point in its owning category. A single mistake can require multiple categorized records. Do not duplicate those records in the process-note directory, and do not record ordinary conversation errors as study errors. The process note may mention the correction and link to the resulting knowledge-point record when available.

Keep process notes in `notes/daily-english-output/`, separate from the category folders used for knowledge-point review notes.

## Style

Use accessible English appropriate to the user's level, with brief Chinese explanations when useful. Focus on communication and one or two high-value changes rather than exhaustive correction. A drill prompt is still one output task, not a grammar drill: the learner writes to communicate, and the target points come back because the situation needs them. Do not add the general English-learning menu to an unanswered output exercise.

## What an explanation owes

Output practice hands the learner knowledge points of several kinds, and every one of them owes an account that lets them use it again. A corrected sentence is not the explanation, and the rule's name is not the explanation either.

- Every corrected point carries two parts: what the item is and what job it does in this sentence or exchange, then how the learner's version fails under that condition. The difference has to follow from the account, never from a verdict such as “不自然” or “这样更地道”.
- The kind of item decides what the account must contain. The table below illustrates the kinds that keep recurring and does not fix the boundary: a kind it never lists is explained by the same principle — class, role or function, and the condition that decides it.
- Depth follows `AGENTS.md`「Explaining from the mechanism」; how many points get this treatment is fixed by the session flow's limit, never by how much room an account needs.

| 知识点类型 | 讲解要交代的内容 |
| --- | --- |
| 词义、词形 | 语境中的义项与边界、与易混词或易混词性的差别、拼写与词形变化 |
| 短语、搭配 | 整体含义、能搭配什么与不能搭配什么、可替换说法、能否从字面推断 |
| 语法结构 | 成分名称与它在句中的角色、由什么条件决定、换一个形式会怎样 |
| 时态、语态、语气 | 时间或语气指向（含虚拟语气）、与句中其他动作或假设的关系、为什么这里用这个形式 |
| 语用、语域 | 这句话在场合中的效果（礼貌、正式度、语气强弱），与另一种说法的差别 |

## Process note format

Write explanations, correction reasons and outcomes in Simplified Chinese. Keep English attempts and corrected versions in English. Follow the visual conventions in `skills/take-english-study-notes/references/note-format.md` (视觉标识) and the Chinese explanation style of `templates/review-note.md` in that skill. Process notes remain in `notes/daily-english-output/` and omit the 基础信息 section and knowledge-record tracking fields.

Below that scope line, write `## 🎯 练习题目`. Immediately after each attempt, write `🔍 **错误讲解**：` followed by one correction per bullet and a Chinese reason that carries the account「What an explanation owes」requires for that kind of item, rather than only the replacement or the rule's name. Use `📌 **表达逻辑**：` when meaning or context needs clarification. Only after that round's second attempt, write `✨ **正确版本**：` followed by the corrected English and its Chinese translation. For the first attempt, provide error explanations and local corrections only. These labels stay in the attempt section without separate headings. Preserve the user's original attempts verbatim and distinguish optional refinements from errors. Include a Chinese translation for each round's prompt.

Put the knowledge-point list directly under `## 🧠 练习小结` without an additional summary label.

`note.py check --all` knows this directory: it validates the round groups, the attempt sub-sections, the numbering of several rounds, the single shared summary and where `✨ **正确版本**` may appear, instead of the knowledge-note template, so a process note no longer reports missing 基础信息 / round blocks. What it cannot judge is whether an entry explains anything, whether a correction's reason holds, whether an optional refinement was really optional, or whether this round's prompt really came from the note's knowledge points — those stay with the writer.

## Summary coverage

The final `## 🧠 练习小结` is a reusable Chinese knowledge summary of the whole note, and its unit of coverage is **a point actually taught**, not a category of knowledge. Review every round's attempts, corrections, corrected versions and the takeaway you named in the chat.

- The summary accumulates across rounds. A point a later round exercises again extends its existing entry (a fresher example, a sharper condition) instead of opening a second one, and a point first taught in a later round gets its own new entry.
- An entry links to the review note of its point whenever that note exists: the mention itself becomes `[[<category>:<key>|<原文>]]`, by the criterion, format and one-way direction that `skills/take-english-study-notes/references/note-format.md`「跨笔记引用」owns. A point whose note does not exist yet stays plain text.
- Parity runs both ways, round by round. Every point the chat explained — including a judgement attached to an optional refinement, such as which of two correct phrasings this speaker would reach for and why — gets an entry here, carrying the account「What an explanation owes」requires. In the other direction, no entry may assert something no round ever explained: this note records the sessions, it is not a place to add teaching the learner never saw. A round that teaches nothing new leaves the section as it is.
- A point that was only named, or skipped as too obvious, is not a taught point: explain it in the chat first, or leave it out of both.
- One entry per knowledge point: merge repeats, even when several corrections landed on the same expression.
- An optional refinement keeps that status in the note too. What it owes is the condition that makes the better wording work, not a claim that the learner was wrong.
- Give a new English example with a Chinese translation when it helps the reader reuse the point.

The note checker cannot see whether an entry really explains anything; it can only see that the section is a list. Parity with what was taught is the writer's own check, and the gap this rule closes is the one where an example survived in the note while the reason behind it stayed in the chat. This pushes nothing extra into the chat: feedback there stays short and focused, and the note is where the full set of taught points lives.
