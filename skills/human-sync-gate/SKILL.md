---
name: human-sync-gate
description: >-
  Optional project-local helper for human mental-model retention without ever
  blocking unattended runs: shows a concise <=30-line plain-language contract
  card during interactive planning sign-off, and runs a 15-second clickable
  2-question scenario check (via ask_question) plus cheat-sheet sync ONLY when
  explicitly requested by the user. Never auto-pops blocking questions during
  coding or task closeout.
---

# Human Sync Gate（可选 · 防黑盒人脑沉淀小助手）

Core principle: **Keep the human owner in control of data/state mental models without ever freezing unattended or continuous tasks.**

## Hard Non-Blocking Red Lines

1. **Strictly opt-in**: Not installed by default (`setup_project.py --with-human-sync` to install, `--remove-human-sync` to uninstall).
2. **NEVER auto-pop during coding or task closeout**: Do **not** call `ask_question` automatically when finishing implementation, running tests, or closing a task — you cannot tell whether the user stepped away from the screen. Always finish execution cleanly.
3. **Zero typing friction when explicitly invoked**: When the user asks to review/quiz, use `ask_question` (clickable choices, 15 seconds) — never dump a 400-line code walkthrough or force essay answers.
4. **Skip trivial work**: Ignore typo fixes, formatting tweaks, or 1–5 line obvious patches.

---

## Gate 1: Interactive Planning Contract Card (Non-Blocking Text)

During an interactive design/planning turn where you are **already waiting for the user to approve a plan** (e.g., right after `/grill-me`) on a non-trivial feature:

1. Include **1 concise screen (<= 30 non-empty lines, zero code class/file names like `ServiceImpl`/`Mapper.xml`)** covering only:
   - **核心数据与状态枚举**：核心实体/表/结构、中文状态名与码值（标明新增或废弃项）；
   - **对象一生流转**：5～8 行纯中文箭头，标出合法流转、拦截点与不可逆终态；
   - **绝不许破的 3 条底线**：最容易出事故或返工的不变量。
   - *(If the project uses `01-需求与设计.md`, write this into its top `### 0.1 30秒人话契约卡` section.)*
2. Wait naturally for the user's go-ahead — do not add extra blocking modal rounds if the user already gave clear approval to proceed.

---

## Gate 2: Explicit-Only 15-Second Review Quiz + Auto-Note Sync

Trigger **ONLY when the user explicitly invokes it** (e.g., “考我两题” / “过一下 `human-sync-gate`” / “帮我复习并刷速记”):

1. Do **NOT** write a long walkthrough first. Immediately call `ask_question` with **2 realistic scenario questions** (15 seconds total):
   - Focus strictly on **state transitions, enum meaning, cross-module side effects, or "what happens when step X fails / stakeholder asks Y"** — never ask syntax trivia.
   - Keep options crisp (3–4 short options each); omit `(Recommended)` on quiz items so the answer isn't leaked.
2. Right after the user clicks:
   - **Correct answer**: 1 short line confirming it — move on immediately.
   - **Wrong answer**: max **2～3 sentences** plain-language explanation + exact underlying field/enum/rule.
3. **Zero-effort auto-sedimentation**:
   - If the project has a living cheat sheet (e.g., `状态枚举速查卡.md` or `业务逻辑速记.md`), update it with **3～5 incremental lines** covering newly added enums/boundaries and any blind spot missed above, pruning superseded old rules in place.
