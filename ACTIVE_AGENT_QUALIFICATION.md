# Active-agent follow-up qualification

Obtuse, December 7, 2026. Times are CST (UTC−06:00). This qualification checks whether a scheduled follow-up reaches an agent that is busy when Agent Timer runs. All agent prompts went to disposable conversations in a disposable tmux server. Evidence is summarized. Transcripts, job metadata and pane captures stayed in the temporary test area and were deleted after the summary was made.

## Versions and environment

| Component | Version |
| --- | --- |
| Agent Timer | installed `~/.local/bin/agent-timer`, SHA-256 `b703714c8e8d3af9907a0f61e8bceaf499ba1c76f11ab6138f329c4496fd4cd0` (commit af922f6) |
| Claude Code | 2.1.337 (Opus 5.5, medium effort) |
| Codex CLI | 0.174.0 (GPT-6.2-Sol, medium reasoning) |
| tmux | 3.4 |
| at | 3.2.5-2.1ubuntu3, `atd.service` active |
| Host | Ubuntu 24.04.4 LTS, kernel 6.17.0-29, Python 3.12.3, America/Chicago, clock synchronized |

## Method

- A separate tmux server ran under a private `TMUX_TMPDIR`. `TMUX` was removed from the environment. The production server, its panes and unrelated jobs were not touched. Agent Timer used an isolated `XDG_STATE_HOME`, so production history stayed as it was.
- Each follow-up went through the installed interactive CLI (`agent-timer`, pane selection, absolute minute, message, confirmation). The real atd queue ran it. Agent Timer itself pasted and pressed Enter. The harness typed only the initial work assignment.
- Claude Code ran with `--setting-sources project,local --settings '{"disableAllHooks":true}'`, so the user's notification hooks did not fire. It used `acceptEdits`, `Bash` allowed, and a fixed `--session-id`. Codex ran with `--no-daemon --disable hooks -s workspace-write -a never`. `--no-daemon` was required: without it Codex offered to restart the shared background server used by production sessions.
- Busy work used a bounded worker, `python3 worker.py LABEL N`. It writes one timestamped tick per second, then a done file. A full tick count shows that the work was not interrupted. Claude Code refuses a foreground `sleep 75` ("Blocked: sleep …"), so the first sleep-based run finished before delivery and is counted only as an idle run.
- Each follow-up carried a unique ID and asked for a named marker file and an exact reply. Acceptance was established from the agent's own session record, not from tmux exit codes. Claude Code records `queue-operation` enqueue/dequeue/remove, `queued_command` attachments and user prompts in `~/.claude/projects/…/<session>.jsonl`. Codex records turns and user messages in its rollout JSONL. Pane frames were sampled every 250 ms, and marker timestamps came from the filesystem.
- The assignment start was timed against atd's minute so the agent was in the target state at delivery. Agent Timer pastes at :00 and sends Enter at about :02.

## Summary

- **Agent Timer behaved identically in every run.** It made one paste at :00, one Enter at :02, and no retries. Every follow-up across 21 disposable jobs reached the application exactly once. No follow-up was duplicated, corrupted, or left unsubmitted in the composer. What the receiving agent did with that Enter depends on the agent.
- **Claude Code 2.1.337 meets the preferred behavior in every scenario.** Enter while busy queues the message natively. The queued message is injected at the next tool boundary in the same turn, or starts the next turn if the current turn has no further tool boundary. Ongoing work was never interrupted.
- **Codex 0.174.0 treats Enter while working as a *steer*.** During shell or tool work, the follow-up is inserted into the running turn after it preempts the agent's current wait or poll. The underlying process keeps running and the work completed in every run. **While Codex streams a reply, the steer interrupts the stream. The partial answer is discarded and was not resumed in 2 of 2 runs.** That loses ongoing work. It is a property of Codex's Enter semantics combined with Agent Timer's single Enter. It is not a delivery fault.
- Codex has a native queue key, Tab (`composer.queue`, "tab to queue message"). In 0.174.0, paste plus Tab queued the follow-up until the end of the turn while streaming, and the story completed. On an idle composer it submitted immediately. That makes it a candidate correction. It is not implemented, pending a decision (see Recommendations).
- A usage-limit rejection leaves Codex in a model-switch menu where option 1 is highlighted. While that menu is open, a later scheduled Enter would select "Switch to gpt-6-luna". Agent Timer cannot see this state.

## Results — Claude Code 2.1.337

| Case | Job | Agent state at delivery (pane + record) | Outcome | Effect on ongoing work |
| --- | --- | --- | --- | --- |
| L1 idle control | 23 | Empty composer | Direct prompt 10:00:02.263; marker 1× | n/a |
| (invalid) L3 run 1 | 24 | Idle: Claude Code refused `sleep 75`, turn ended 10:02:40 | Direct prompt 10:03:02.199; marker 1× | Counted as a second idle control |
| L3 tool executing | 25 | 75 s worker running, `esc to interrupt` | `enqueue` 10:06:02.181. Pane: `Queued · ctrl+x ctrl+s to send now`. `queued_command` injected at tool end 10:06:52.7; marker 1× | Worker 75/75 ticks. Assignment reply and follow-up reply in one turn |
| L3b repeat | 31 | 60 s worker running | `enqueue` 10:24:02.176, injected at tool end 10:24:32.07; marker 1× | 60/60 ticks |
| L2 generating | 26 | Streaming a 1,561-word story | `enqueue` 10:09:02.177. Story turn ended 10:09:23.99, then `dequeue` and new prompt 10:09:24.03; marker 1× | Story complete with end line |
| L2b repeat | 33 | Streaming a story | `enqueue` 10:29:02.178, new turn 10:29:21.99; marker 1× | Story complete |
| L4 multi-step (3 × 25 s) | 27 | Step 2 running | `enqueue` 10:13:02.178, injected at step 2→3 boundary; marker at 10:13:14.9; step 3 then ran | 25/25 ticks in each step. The follow-up was handled before step 3, not after the assignment |
| L6 multiline (3 lines) | 28 | 60 s worker running | Single `enqueue`, byte-identical to the scheduled text. Pane showed all three lines in the composer before Enter; injected at tool end; marker 1× | 60/60 ticks |
| L7 two jobs, 1 min apart | 29, 30 | 140 s worker running | `enqueue` 10:19:02.177 and 10:20:02.195. FU1 stayed in the queued area while FU2 was pasted into a clear composer. Both injected at tool end 10:20:57.1; both markers 1× | 140/140 ticks |
| L8 turn ends between paste and Enter | 32 | Paste landed 10:27:00.18 while the tool was running. Turn ended 10:27:00.79 | Draft survived the transition and was submitted as a direct prompt at 10:27:02.182; marker 1× | Worker 28/28 |

## Results — Codex CLI 0.174.0

Codex was tested after its account usage limit reset at 11:07, as the user requested.

| Case | Job | Agent state at delivery | Outcome | Effect on ongoing work |
| --- | --- | --- | --- | --- |
| C1 idle control (10:00) | 22 | Empty composer | Submitted once, then **rejected by the usage limit** (`task_complete` with an error). Codex then displayed a model-switch menu with option 1 highlighted | No work done. The session was discarded without pressing keys |
| C1b idle control | 38 | Empty composer | New turn and user message 11:20:02.237; marker 1× | n/a |
| C3 tool executing | 35 | 45 s worker running. Codex polling via `write_stdin` (55 s yield) | Poll returned early at 11:09:02.179. User message steered into the same turn at 11:09:02.183. Codex resumed waiting, then replied to both; marker 1× | Worker 45/45 |
| C2 generating | 36 | Streaming a story. Footer `tab to queue message · esc to interrupt` | User message 11:13:02.247 in the same turn. **Stream stopped mid-sentence.** No story was recorded as an assistant message. Codex then answered only the follow-up; marker 1× | **Story lost.** Not resumed |
| C2b repeat | 37 | Streaming a story | Same: stream cut at "“So". The follow-up answer followed directly; marker 1× | **Story lost** |
| C4 multi-step (3 × 25 s) | 39 | Step 2 running, Codex polling | Poll returned early at 11:22:02.194, steer at .198. Codex resumed waiting, ran step 3, then did the follow-up at the end; marker 1× | 25/25 ticks in each step |
| C6 multiline (3 lines) | 40 | 50 s worker running | One user message, byte-identical. Steered; marker 1× | 50/50 |
| C7 two jobs, 1 min apart | 41, 42 | 140 s worker running | Steers at 11:26:02.277 and 11:27:02.182, each cutting short a poll. Both markers created after the work completed | 140/140 |
| C8 turn ends near paste | 43 | Final reply rendered 11:29:59.98. Turn complete 11:30:00.026. Paste visible 11:30:00.23 | New turn at Enter 11:30:02.209; marker 1× | Worker 26/26 |

Manual evaluation of the native queue key, outside Agent Timer (named buffer, bracketed paste, then `send-keys Tab`):

| Case | State | Outcome |
| --- | --- | --- |
| C2tab | Streaming a story | Pane showed `Queued follow-up inputs`. Story completed in full (974 words, end line) at 11:17:37.67. Queued follow-up started a new turn at 11:17:37.685; marker 1× |
| CIT | Idle composer | Tab submitted immediately: turn started 11:18:38.212; marker 1× |

## Input semantics

| | Claude Code 2.1.337 | Codex 0.174.0 |
| --- | --- | --- |
| Enter, idle | Submit | Submit |
| Enter, busy | Queue (`Queued · ctrl+x ctrl+s to send now`). Delivered at the next tool boundary in the same turn, or as the next turn | **Steer**: "submitted after next tool call". In practice it preempts the current poll or wait immediately, and **interrupts streaming text** ("Model interrupted to submit steer instructions") |
| Native queue mechanism | Enter itself while busy. Up arrow edits queued messages. `ctrl+x ctrl+s` sends now | Tab (`composer.queue`) queues until the turn ends, and submits when idle. `codex queue --thread … --message …` exists as a CLI (not tested) |
| Paste while busy | Shown in the composer. `esc to interrupt` disappears from the footer while a draft exists | Shown in the composer, footer `tab to queue message · esc to interrupt` |
| Multiline bracketed paste | One message, exact bytes | One message, exact bytes |

Extra keystrokes are not neutral. Claude Code's strings include "Press up to edit queued messages, Enter to send them now", and Codex binds Tab, Esc and edit keys to queue operations. Repeated Enter, Esc, or retries could interrupt or reorder work. The single Enter is correct.

## Idle compared with active delivery

- Idle: both agents start a new turn at Enter, so the behavior matches the earlier qualification.
- Active, Claude Code: the message is accepted at Enter, held natively, and applied at the next safe point. Work is not lost. The follow-up may be handled *before* the remaining steps of a multi-step assignment (L4), not strictly after the assignment.
- Active, Codex: the message is accepted at Enter as a steer within the same turn. Tool work survives. In-flight model output does not survive.

## Production observation (read-only)

The user's own Agent Timer jobs 21 and 34 targeted the Codex session in `pumping:0.0` at 11:10 and 11:11. No input was sent by this qualification. Only timestamps, record types and message lengths were read.
- Job 21 started a turn at 11:10:02.198, with one user message of 2,879 characters (2,880 scheduled; it looks like Codex dropped a trailing newline).
- Job 34 was recorded once at 11:11:02.257 as a 1,920-character steer into that running turn, between tool calls. No abort or new turn was recorded, and tool calls continued at 11:11:07.

This matches C3/C7. The user was sent an agent-notify notification at 11:09:38, after C3 passed and before job 21 fired.

## Limitations of Agent Timer compared with the receiving agents

- Agent Timer delivered correctly every time. It cannot observe application acceptance, and it still reports `SUBMISSION_UNVERIFIED`. The meaning of its Enter is defined by the receiving agent's state: submit, queue, or steer.
- Agent Timer cannot detect a menu or modal opened by a usage-limit rejection or an approval request. An Enter in that state acts on the menu (C1).
- The Codex streaming interruption comes from Codex's input design. Agent Timer can only avoid it by choosing a different submit key, which is agent- and version-specific.
- Timing results are at one-second resolution around a 2 s paste→Enter gap. Larger messages (the 2.9k-character production prompt) were observed only in the read-only production case.
- Not tested: approval prompts, `/review` or compaction turns (Codex: "Steer messages aren't supported during /review"), a user draft already in the composer, other Codex keymaps or versions, and `codex queue`.

## Recommendations (not implemented)

No change was made to Agent Timer's behavior. Options, in order of preference:

1. **Opt-in Codex queue mode.** For example, `agent-timer --submit queue`, which submits Codex jobs with Tab instead of Enter. Benefit: on 0.174 it never interrupts an in-flight answer, and it still submits when idle. Trade-offs:
   - Delivery waits until the end of the whole current turn, which can be long for autonomous turns. Steering arrives sooner.
   - Tab depends on Codex's default keymap (`tui.keymap.composer.queue`) and on version.
   - Tab may complete a slash-command or file popup if the message triggers one.
   - It must be requalified for menus and approval prompts.
   - Default Enter should remain, because it works well for Claude Code and for Codex tool work.
2. **Documentation now.** State that Codex follow-ups sent while Codex is writing a reply can discard that reply, and that Claude Code queues safely. State that a usage-limit menu can capture the Enter. This was done in README.md.
3. **Evaluate `codex queue --thread`.** It is a native, application-level queue with an explicit thread ID instead of keystrokes. It may provide real acknowledgement, but it requires a different delivery path and untested coordination with an attached TUI.
4. Not recommended: scraping the pane for `esc to interrupt` and choosing keys from it, repeated Enter, Esc, or automatic retries. These are fragile and can interrupt or duplicate work.

## Cleanup

The disposable tmux server, both test agents, the isolated state, temporary work directories and the two disposable Codex sessions (`codex delete --force <uuid>`) were removed, as was the disposable Claude transcript directory. The test prompts remain in Claude Code's shared prompt history file, which was not edited because production sessions write to it. No test jobs remain in `atq`. Production tmux sessions, the installed executable, and production Agent Timer state were not modified. The evidence directory `evidence/active-agent-2026-12-07/` holds the condensed transcripts, delivery logs, filesystem timestamps and pane excerpts, with the test path shown as `$TEST`.

## Follow-up (December 8, 2026)

Recommendation 1 was implemented as the default Codex `queue` mode, together with an input-box safety check that refuses menus such as the usage-limit model-switch menu. Recommendation 3 was evaluated: `codex queue` works but cannot be tied to a tmux pane reliably. See `PROGRAMMATIC_CLI_QUALIFICATION.md`.
