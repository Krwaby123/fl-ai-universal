---
name: human-sync-gate
description: >-
  Enforces zero-willpower human mental-model retention at two natural workflow
  gates: pre-coding contract sign-off and pre-closeout 15-second clickable
  scenario check (via ask_question) plus automatic cheat-sheet sync. Use when
  finishing design or planning before coding any non-trivial feature, when
  wrapping up or closing a feature/handoff/release, or when refreshing project
  enum and business quick-reference notes. Skip for trivial 1-line or typo edits.
---

# Human Sync Gate（双路口零意志力人脑沉淀）

Core principle: **Never rely on post-launch voluntary studying, 400-line code walkthroughs, or typing essays.** Piggyback human mental-model building directly onto the two moments the user already approves anyway, using <= 15-second clickable multiple-choice decisions (`ask_question`).

## Anti-Procrastination Red Lines

1. **No standalone homework**: Never suggest "let's schedule a 15-minute review after launch".
2. **No wall-of-text lectures**: Never dump long summaries before asking questions; human brains skim and forget passive text.
3. **Zero typing friction**: Always use `ask_question` (clickable choices) for contract sign-off and closeout checks — never force free-text essay answers.
4. **Skip trivial work**: Do not trigger on typo fixes, formatting, pure log tweaks, or 1–5 line obvious patches.

---

## Gate 1: Pre-Coding 30-Second Human Contract Card

Trigger right after requirement alignment (`/grill-me` or design draft) and **before writing implementation code** for any non-trivial feature (new state, schema, API contract, gameplay loop, or cross-module side effect):

1. Output **1 concise screen (<= 30 non-empty lines, zero code class/file names like `ServiceImpl`/`Mapper.xml`)** covering only:
   - **核心数据与状态枚举**：核心实体/表/结构、中文状态名与码值（标明新增或废弃项）；
   - **对象一生流转**：5～8 行纯中文箭头，标出合法流转、拦截点与不可逆终态；
   - **绝不许破的 3 条底线**：最容易出事故或返工的不变量。
   - *(If the project uses `01-需求与设计.md`, write this directly into its top `### 0.1 30秒人话契约卡` section.)*
2. Immediately call `ask_question` with **1～2 high-signal contract sign-off choices** (e.g. choosing a status transition rule, edge-case failure behavior, or enum boundary) so the user actively owns the contract before coding begins.
3. **Optional old-debt warmup ("借壳还债")**: If this task modifies an existing module with known tricky old rules, add at most **1 extra 10-second clickable warmup question** on that existing rule.

---

## Gate 2: Pre-Closeout 15-Second Sanity Check + Auto-Note Sync

Trigger right before closing a task, writing `04-变更记录.md` / updating task ledger, or handing off for testing/release:

1. Do **NOT** write a long walkthrough first. Immediately call `ask_question` with **2 realistic scenario questions** (15 seconds total):
   - Focus strictly on **state transitions, enum meaning, cross-module side effects, or "what happens when step X fails / stakeholder asks Y"** — never ask syntax trivia or exact line numbers.
   - Keep options crisp (3–4 short options each); do NOT leak the answer with "(Recommended)" when quizzing — place options naturally and omit "(Recommended)" on quiz items.
2. Right after the user clicks:
   - **Correct answer**: 1 short line confirming it — move on immediately.
   - **Wrong answer**: max **2～3 sentences** plain-language explanation + exact underlying field/enum/rule (instant error-correction memory).
3. **Zero-effort auto-sedimentation**:
   - If the project has a living cheat sheet (e.g. `状态枚举速查卡.md` or `业务逻辑速记.md`), automatically update it with **3～5 incremental lines** covering newly added enums/boundaries and any blind spot missed above, and **prune or overwrite superseded old rules** in place.
   - Let the user confirm with a glance at the diff instead of manually writing notes.
