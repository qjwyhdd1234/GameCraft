# GameCraft Core Architecture Principles

This file defines the mandatory architectural principles and anti-regression constraints for GameCraft (`game-agent-studio`). All backend, runtime, voice, and frontend changes must preserve these invariants.

## 16 Core Principles

1. **Model-First Comprehension**: Send verbatim user input, history, explicit references, active task state, and real capabilities directly to the model. Do not run pre-model intent classifiers or rewrite user text.
2. **Deterministic Host Boundaries**: The host provides typed authorization, tool execution, read-back verification, receipts, recovery, and undo. It never guesses creative intent or fabricates default plans.
3. **Invariant Tool Surface per Context**: Given identical project state, mode, explicit permissions, selection, and connection status, the first model request must expose the exact same tool set and permissions regardless of phrasing.
4. **No Pre-Model Business Side Effects**: Natural-language input must never switch editors, pop business approvals, pick templates, or mutate project state before the model sees it.
5. **Typed Operation-Level Authorization**: Check permissions only after the model proposes a concrete tool call with concrete arguments. Bind approvals to user, project, session, tool, argument digest, target version, and expiry.
6. **Zero Writes in Read-Only / Preview Mode**: Explicit `ask` or `previewOnly` modes reject every mutating operation inside the execution lock, even if the model attempts a write.
7. **Single Unified Submission Path**: HTTP `/api/chat/turn`, WebSocket `/ws/chat/{session_id}`, and accepted voice utterances must share the same `orchestrator.run_turn` execution and authorization boundary.
8. **Single Result Summarizer**: All turn exits (`final`, `finish`, `clarify`, `propose`, failure, exception, cancel, timeout, budget exhaustion) pass through one pure result-summarization function.
9. **Four Separate State Dimensions**: Keep `conversationStatus`, `mutationStatus`, `goalCoverage`, and `undoable` strictly independent. Do not conflate dialogue completion with verified mutation or full goal satisfaction.
10. **Honest Evidence & No Fake Assistant Text**: Assistant messages contain only model-authored prose (empty string is valid). System receipts, tool errors, approvals, and verification summaries travel separately and never impersonate the model.
11. **Independent Undo Eligibility**: Any verified, reversible, non-`unknown` mutation stays undoable across `completed`, `partial`, `waiting_user`, `cancelled`, and `blocked` states until undone or superseded by target conflict.
12. **Persistent Cross-Turn Tasks**: Track tasks (`Session -> Task -> Turn -> Operation`) independently of conversational confirmation keywords. Unmatched phrasing never discards an active task; only explicit cancellation or project switch isolates it.
13. **Deterministic Stop & Free-Text Steering**: Hardware/UI stop buttons send an explicit `cancel` control event that halts dispatch immediately without waiting on the model. Free-text steering notes are never intercepted by stop-word regexes.
14. **Explicit Scope for Rules & Skills**: Auto-inject only user-enabled global rules, current project rules, and explicitly selected active-editor rules. Never force-load domain rules from keywords in `user_text`; let the model discover skills on demand via `skills.search` / `skills.read`.
15. **Reconcile Unknown Outcomes Before Retry**: When a mutation outcome is `unknown` (e.g., disconnect mid-flight), freeze dependent writes and reconcile actual state before retrying. Replay of processed `requestId`s must never repeat writes.
16. **Minimal Latency on Basic Paths**: Ordinary Q&A and copywriting complete in a single model request without mandatory planners, classifiers, or critic loops.

## Anti-Regression Constraints

- **Authorization signatures are typed-only**: Permission functions (`authz.*`, `check_write`, `authorize_operation`) must NEVER accept `user_text`, `prompt`, or `assistant_text`. Tool argument payloads are treated purely as data to validate.
- **Same context = same tools**: Varying natural-language wording in tests must produce identical first-request tool lists, permissions, attachments, and pre-call side effects.
- **No keyword-based business branching**: Do not move keyword tables from Python into the frontend, prompts, config JSON, small classifiers, or skills to drive routing, approvals, tool selection, or rule injection. Conventional parsing remains allowed only for wire protocols, path validation, explicit UI commands, audio/VAD/wake detection, and non-decisional search.
- **No verbal auto-grant of high-risk permissions**: Ambient voice fillers or short affirmations (e.g., "嗯", "好的") must never approve high-risk operations or bypass explicit UI/approval checks.
- **Verify and record changes**: Whenever migrating or removing legacy classifiers, convert internal classifier assertions to external behavior assertions and record the mapping. Do not weaken checks or fake passing outputs.

## Dual-AI Parallel Development & Continuous Merge Protocol

When two AI agents (e.g., Codex and Antigravity) develop GameCraft concurrently on the same machine, follow these mandatory rules to guarantee zero file conflicts, continuous delivery, and host stability:

1. **Git Worktree Physical Isolation**: Keep the primary checkout on its assigned track and run the second agent in an independent `git worktree` (sharing the single `.git` object store). Each worktree must use an isolated Python virtual environment (or read-only shared env without concurrent `pip install`) and separate temporary build directories so neither agent corrupts the other's working tree or imports.
2. **Strict Zero-Overlap File Ownership Matrix**: Before editing, declare explicit, mutually exclusive file ownership per track:
   - **Runtime Kernel Track**: `backend/gas/agent/runtime/**`, `backend/gas/api_stage2_ui.py` (when assigned), `frontend/**`, `golden_benchmark.py`.
   - **Extension Engines & Peripheral Routes Track**: New isolated engine modules (e.g., `backend/gas/engines/portable2d/budget_audit.py`), new dedicated FastAPI routers (e.g., `backend/gas/api_stage3_pipelines.py`), dedicated unit tests, and minimal 2–4 line router mount edits in `backend/gas/app.py`.
   - Neither agent may edit files owned by the other track. Shared entrypoints (`app.py`, `AGENTS.md`) receive only minimal append-only/mount-only edits coordinated by the task brief.
3. **Micro-Milestone "First-Done, First-Merge"**: Never block waiting for the other agent to finish a large batch. As soon as a self-contained slice passes its targeted tests, integrate it immediately with `git fetch && git rebase github/main && git push github HEAD:main`. Resolve any trivial mount-point conflict at rebase time rather than deferring huge merges.
4. **16GB RAM & Disk Protection Guardrails**: Run backend tests in a single serial process (`python -m unittest ...`), avoiding parallel test runners, multiple concurrent Electron/Vite builds, or lingering dev servers. After any packaging/build verification, remove temporary `dist/` and `build/` artifacts that are not intentionally tracked.
