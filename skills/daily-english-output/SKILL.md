---
name: daily-english-output
description: Run a short, user-initiated English writing or speaking output session with focused feedback and a second attempt.
---

# Daily English Output

## Trigger and precedence

This skill starts only when the user's message begins with the standalone command `output`, case-insensitively, after optional leading whitespace. The token must end at the message boundary or be followed by whitespace, `:`, or `：`. Examples include `output`, `output:`, and `output: describe your morning`. Do not trigger on the token embedded in another word, later in a sentence, or solely because the user asks for an English exercise in other wording.

Check this trigger before the general English-input rule in the repository's `AGENTS.md`. When it matches, route the message here and do not also invoke `learn-from-english` for the same message. A leading `learn:` continues to override this route and explicitly requests the general learning flow.

## Session flow

1. Treat text after `output` and its optional separator as an optional topic. Before presenting a prompt, check for repetition.
   - Read the prompts in completed notes under `notes/daily-english-output/` (excluding the README) and check the current conversation for prompts already offered.
   - Compare the situation and communicative task, including paraphrases and translations. A different wording or setting alone does not make the same task fresh.
   - If no topic is supplied, choose a concrete everyday prompt that differs in situation and task where possible. If it overlaps, generate another candidate and check again before showing it.
   - If the user explicitly requests an overlapping topic, respect the request and vary the task where possible. If no history exists, proceed with a fresh prompt.
2. Ask for either 3–5 written sentences or about one minute of spoken English. For voice input, work with the transcription or audio content available in the conversation.
3. Wait for the user's first attempt. Do not provide a model answer before it.
4. Give concise, encouraging feedback. Preserve the user's meaning and voice. Correct clear errors, then highlight at most two useful improvements in grammar, vocabulary, collocation, or natural phrasing. If the response is already sound, say so and offer one optional refinement. Every correction carries its mechanism — what class the form belongs to, which slot it fills, and why the learner's version cannot fill it — per the repository's `AGENTS.md` section “Explaining from the mechanism”; a label such as “use the participle here” is not an explanation.
5. Ask the user to rewrite or say it once using the error explanations. Do not provide a complete corrected version before the second attempt. Keep the second attempt as the sole action surface until the user responds or explicitly stops.
6. After the second attempt, briefly recognize what improved, explain remaining errors, and provide a corrected version of that attempt. Preserve any change of meaning and identify one reusable expression or pattern. If the user declines another attempt, close without pressure.

## Session notes and learning records

Save each completed output-practice session as one Markdown process note in `notes/daily-english-output/`. Use a date-and-time filename in `YYYY-MM-DD-HHMM-<short-ascii-topic>.md` form so multiple sessions on the same day remain distinct. Create the note after the user's second attempt, or after they explicitly stop following feedback. Include the prompt, both attempts verbatim when provided, and error explanations for each attempt. Omit a complete corrected version for the first attempt. Include the complete corrected version after the second attempt when provided. Explain each substantive correction with the original wording, replacement, and reason. Distinguish clear errors from optional naturalness improvements and flag corrections that depend on intended meaning. Include a brief outcome. If the user stops before submitting an attempt, do not create a note for that incomplete session.

Keep process notes separate from reusable knowledge records. Do not turn the whole draft into a knowledge record. When an attempt reveals a reusable learning point or a genuine error in this explicit practice, follow `AGENTS.md` and `learn-from-english` rules to search and upsert only the substantive knowledge point in its owning category. A single mistake can require multiple categorized records. Do not duplicate those records in the process-note directory, and do not record ordinary conversation errors as study errors. The process note may mention the correction and link to the resulting knowledge-point record when available.

Keep process notes in `notes/daily-english-output/`, separate from the category folders used for knowledge-point review notes.

## Style

Use accessible English appropriate to the user's level, with brief Chinese explanations when useful. Focus on communication and one or two high-value changes rather than exhaustive correction. Do not add the general English-learning menu to an unanswered output exercise.

## Grammar in corrections

Output practice runs into grammar more often than into any single word, and a corrected sentence is not a grammar lesson. When a correction turns on structure, the chat feedback and the note's 错误讲解 both owe the grammar itself.

- Name the constituent and its role in this sentence with the grammatical term, then say what that role does there: a present-participle phrase as post-modifier to the noun before it (中文讲解写「现在分词短语作后置定语，修饰 message」), a time adverbial clause standing before the main clause. A bare replacement, or “这样写更自然”, leaves the learner unable to build the next sentence.
- When a rule governs the sentence, state what the rule turns on — which element conditions which — so the sentence becomes an instance of the rule rather than the whole lesson.
- Depth and wording follow `AGENTS.md`「Explaining from the mechanism」; this section decides what counts as taught, that rule decides how far the account must go.

## Process note format

Write explanations, correction reasons and outcomes in Simplified Chinese. Keep English attempts and corrected versions in English. Follow the visual conventions in `skills/take-english-study-notes/references/note-format.md` (视觉标识) and the Chinese explanation style of `templates/review-note.md` in that skill. Process notes remain in `notes/daily-english-output/` and omit the 基础信息 section and knowledge-record tracking fields.

Start directly with the first section heading. Do not add a document title or H1 heading. Use these section headings in order

- `## 🎯 练习题目`
- `## ✍️ 第一次作答`
- `## ✍️ 第二次作答` when provided
- `## 🧠 练习小结`

Immediately after each attempt, write `🔍 **错误讲解**：` followed by one correction per bullet and a Chinese reason that states the mechanism — what class the form belongs to, where it sits in the clause, and why the original fails — rather than only the replacement or the rule's name. Use `📌 **表达逻辑**：` when meaning or context needs clarification. Only after the second attempt, write `✨ **正确版本**：` followed by the corrected English and its Chinese translation. For the first attempt, provide error explanations and local corrections only. These labels stay in the attempt section without separate headings. Preserve the user's original attempts verbatim and distinguish optional refinements from errors. Include a Chinese translation for the prompt.

Put the knowledge-point list directly under `## 🧠 练习小结` without an additional summary label.

## Summary coverage

The final `## 🧠 练习小结` is a reusable Chinese knowledge summary of the whole session. Review both attempts, the corrections and the corrected versions. Cover each distinct transferable point actually taught, including grammar, collocations, word meaning and contextual distinctions where relevant. Merge repeated points. For each point, state the rule and the mechanism behind it in Chinese and give a new English example with a Chinese translation when useful. Keep the chat feedback focused while preserving the full set of learned points in the note. Omit unrelated material and avoid treating optional refinements as errors.
