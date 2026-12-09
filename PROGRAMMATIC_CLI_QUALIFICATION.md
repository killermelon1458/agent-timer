# Agent Timer programmatic CLI, immediate delivery and delivery modes: qualification

Obtuse, December 8, 2026. Times are CST (UTC−06:00) unless marked UTC. Evidence is in `evidence/programmatic-cli-2026-12-08/`, with the test directory shown as `$TEST` and the home directory as `~`. It contains no job metadata, credentials, or production transcripts.

## Summary

- Agent Timer now delivers immediately (`agent-timer send`, or `now` at the interactive time prompt) as well as on a schedule. Immediate delivery runs the same delivery engine in the calling process and needs neither `at` nor `atd`.
- A complete noninteractive interface lives in the same executable: `send`, `schedule`, `agents`, `list`, `cancel --yes`, and `history`. Every command offers `--json` and documented exit statuses. Messages come from `--message`, `--message-file`, or `--stdin`.
- Codex has two modes. `queue` (default) sends Tab and waits for the current turn to finish; `steer` sends Enter and joins the running turn. Claude Code keeps its qualified Enter behavior. Jobs scheduled by earlier versions keep their original Enter-only sequence.
- A new input-box check refuses delivery when a menu, dialog, or unsent draft replaces or occupies the agent's input box. It refused the Codex `/model` menu, a Claude Code permission prompt, and drafts in both agents, and left each state untouched.
- Codex's native `codex queue` command works and is menu- and draft-safe, but it needs a thread ID, and tmux panes do not reveal which thread a Codex process is showing. A thread inferred from open files delivered a message to a hidden conversation after `/new`. It was not adopted.
- All 26 automated tests passed against the installed executable, including both live atd tests. Live qualification used disposable tmux sessions and disposable Codex and Claude Code conversations only.

## Versions and environment

| Item | Value |
| --- | --- |
| Agent Timer | Code commits `571e3d4`, `3095f86`, `6d3141d`; installed SHA-256 `6602138f8ff58bbd3a6ec7800b096c85a83389ff059a0911856ce66a3c88b053` |
| Codex CLI | 0.174.0, TUI started with `--no-daemon --disable hooks` |
| Claude Code | 2.1.340 (updated from 2.1.337 since the previous report), started with hooks disabled |
| tmux / at / Python | 3.4 / 3.2.5 / 3.12.3 |
| Test isolation | Disposable tmux server via `TMUX_TMPDIR`, `TMUX` unset, isolated `XDG_STATE_HOME`, real host atd |

The Codex account reported 19% of its weekly allowance left at the start, so Codex test turns were kept short.

## Discovery

- **Existing code.** The delivery path (`deliver_to_pane`), identity verification, per-pane lock, time parser, and `at` spooling were reused unchanged in behavior. The scheduling body moved into `create_job`, and the delivery body into one engine called by all four paths. Nothing in the repository or on the host already provided immediate or programmatic delivery. Agent Notify sends Pushover notifications and does not write to agents.
- **Old CLI.** `agent-timer schedule` was an undocumented alias for the interactive interface. It is now the noninteractive scheduling command, and the interactive interface remains `agent-timer` with no arguments, as the README always documented. `--max-late`, `list`, `cancel`, `history`, and `check` keep their meaning.
- **Codex input semantics.** Earlier qualification (`ACTIVE_AGENT_QUALIFICATION.md`) established Enter as steer and Tab as queue in Codex 0.174.0.

## Native Codex queue investigation

`codex queue --thread <id> --message <text>` was tested against a disposable TUI (`codex-queue-investigation.txt`).

| Test | Result |
| --- | --- |
| Idle | The TUI started the queued turn within seconds (`turn_trigger: queue`). |
| `/new` worktree menu open | Turn ran; the menu stayed open and unchanged. |
| Unsent draft in the composer | Turn ran; the draft was kept. |
| Queued during a story turn | Story finished (301 words); queued turn started right after. |
| Queued to the old thread after `/new` | Ran as a background turn in the old conversation while the TUI showed the new, empty one. |

The interface is more robust than keystrokes against menus and drafts, and it gives an application-level acknowledgement. Its weakness is target identity. Agent Timer must map a pane to a thread. The only available signals are internal: open rollout files and `thread-writer-locks` in `/proc/<pid>/fd`, and Codex's SQLite state. After `/new`, the TUI kept the old thread's rollout and lock open, and the new thread had a lock but no rollout. The obvious mapping chose the wrong thread, and the message was answered where the user could not see it. Production TUIs held two to four locks each (root thread plus subagent threads). A mapping that rejects ambiguity was considered, but it would rest on undocumented files and still could not prove which thread is on screen. It would weaken the pane identity guarantee, so Queue mode uses Codex's own Tab key in the verified pane instead. Revisit this if Codex exposes the active thread of a TUI process.

## Interactive-state hazards

The screens of both agents were captured with styling (`tmux capture-pane -e`). In every normal state, including busy states, the input box is a prompt glyph (`›` for Codex, `❯` for Claude Code) on the line directly after a full horizontal rule (`─`) and before another. Placeholder text and Claude's prompt suggestions are drawn dim (SGR 2); typed or pasted text is not. Menus and dialogs replace that structure.

| State | Observed screen | Classification |
| --- | --- | --- |
| Codex idle, Codex busy (working, queued follow-ups listed above the box) | glyph between rules, dim placeholder | empty |
| Codex or Claude draft | glyph between rules, normal text | draft |
| Codex `/model` menu, `/new` menu, usage-limit model-switch menu (from the earlier report) | numbered list with `›` selection cursor, `enter select · esc back`, no rules around it | absent |
| Claude `/model` menu | list, `Enter to save · Esc to cancel` | absent |
| Claude folder-trust dialog | `❯ No, exit` cursor, one rule | absent |
| Claude permission prompt | one solid rule, dashed `╌` separators, `❯ 1. Yes` cursor | absent |
| Claude busy with queued message | `❯ Press up to edit queued messages` (dim) between rules | empty |

The engine requires `empty` before pasting and `draft` after the paste, immediately before the key. Without both, it sends no key and reports `UNSAFE_INPUT_STATE` (exit 4). This is a positive check: it accepts only the one recognized input-box layout and refuses everything else, so a menu that Agent Timer has never seen is refused too. Its limits:

- It reads the screen. A future agent release can change the layout; the check would then refuse valid deliveries, and `--no-screen-check` is the documented override.
- A dialog that opens in the milliseconds between the final check and the key cannot be detected.
- It does not detect a usage limit that has not opened a menu.
- Messages beginning with `/` or `!` are commands to the agent.
- Legacy jobs skip the check to keep their original behavior.

Right after startup, Codex dropped one manually typed prompt although its input box was already drawn. The post-paste check covers this case: if the pasted text does not appear in the input box, no key is sent.

## Implementation

- **One engine.** `deliver_to_pane` runs identity verification, the input-box check, buffer load and paste, the two-second pause, re-verification, the second check, and the mode's key. Scheduled jobs call it from `_deliver` under atd. `send` and interactive `now` call it through `send_now`. Both take the same per-pane lock in the state directory.
- **Target resolution.** `resolve_target` accepts only `SESSION:WINDOW.PANE` or `%ID`, matched exactly against recognized agent panes. Anything else is an error: tmux's own prefix matching resolved `cl` to a session named `cltrust` during testing, which is why bare names are rejected. `--socket` selects another tmux server.
- **Persistence.** Scheduled metadata gains `version: 2`, `mode`, `screen_check`, `requested_time`, a message digest and length. Immediate deliveries write a record with `kind: immediate`, an ID `now-<12 hex>`, the digest and length but no message text, and a log with `IMMEDIATE_DELIVERY_STARTED`. Records without `mode` are treated as legacy.
- **Dependencies.** The interactive interface treats a missing `at` or stopped `atd` as a warning. `send` never calls `at`, `atq`, or `systemctl`. `check` and the installer still perform the full setup.
- **Output.** `--json` prints exactly one object for success, failure, and argument errors. Exit statuses: 0 success, 1 other failure, 2 usage, 3 target, 4 unsafe state, 5 pane busy, 6 scheduler.
- **No retries.** A refused or failed delivery is reported once. Nothing is retried, interrupted, dismissed, or cleared.

## Automated tests

`python3 -m unittest discover -s tests -v` runs 24 unit tests. They cover time parsing, the original delivery failure paths, input-box classification on captured Codex and Claude screens (including the usage-limit menu, permission prompt and trust dialog), message sources and validation, mode selection, Tab/Enter selection, refusal before paste and before the key, legacy jobs, JSON errors and exit statuses, immediate delivery without the scheduler, history without message text, ambiguous and missing targets, and `cancel --json` without `--yes`.

The opt-in live suite (`AGENT_TIMER_AT_TEST=1`) uses real atd and a disposable tmux server with a simulated agent that draws a Codex-style input box. It is simulated application behavior, not agent qualification. `test_delivery_and_safe_aborts` now schedules through the interactive interface with steer and queue modes, and still covers Unicode multiline text, the spool environment, copy mode, closed and replaced panes, same-pane overlap, lateness, and cancellation. `test_noninteractive_cli` covers `agents --json`, `send --stdin` with `at` absent from PATH, `send --message-file --mode steer` by pane ID, refusal of a draft, invalid targets, `schedule --json`, `list --json`, `cancel --json` with and without `--yes`, and `history --json`. Exact bytes received are asserted for every delivery.

All 26 tests passed against the source and against the installed executable (`installed-test-suite.txt`, 82.5 seconds).

## Live qualification with real agents

All deliveries used the public CLI or the interactive interface. Outcomes come from the Codex rollout and Claude Code transcript, the agent's reply, and files the agent created (`codex-timeline.txt`, `claude-timeline.txt`, `agent-timer-logs.txt`, `cli-results.txt`, `screens.txt`).

### Codex 0.174.0

| Case | Path | Outcome |
| --- | --- | --- |
| C1 idle, queue | `send` | Tab submitted at once; one turn, `AT-Q1 OK`. |
| C2 queue during thinking | `send` | Story turn finished with its end line; follow-up ran once as the next turn. |
| C3, C4 queue during a streaming reply | `send` | In C4 the send happened with reply text visible and Codex working (`• When…`). The 401-word story completed, no `turn_aborted`, and the follow-up ran once afterwards. |
| C5 queue during a 25 s shell command | `send` | Codex listed it under "Queued follow-up inputs". The command finished, then the follow-up ran once. |
| C6 two concurrent sends | two `send` processes | One delivered (exit 0), one refused with exit 5 and never reached Codex. The queued messages ran in order, once each. |
| C7 steer during a 20 s command | `send --mode steer` | Message recorded inside the running turn; the command completed and the requested marker file was created. |
| C8 `/model` menu open | `send` | Refused, exit 4. Menu unchanged before and after. |
| C9 unsent draft | `send --mode steer` | Refused, exit 4. Draft kept. |
| J1 idle, J2 busy | `schedule`, atd jobs 55 and 56 | J1 at 19:41 started a 75 s command; J2 at 19:42 arrived during it and ran once after the turn. |
| I1 interactive `now` | real terminal | Default queue mode, multiline message, one Tab, `AT-I1 OK`. |

Steering during a streaming reply was not repeated; the truncation result stands from `ACTIVE_AGENT_QUALIFICATION.md` (2 of 2 runs) and is documented as the cost of `steer`.

### Claude Code 2.1.340

| Case | Path | Outcome |
| --- | --- | --- |
| S1 permission prompt (`❯ 1. Yes`) | `send` | Refused, exit 4. Prompt unchanged, command not approved (the file it would delete still existed). |
| L1 idle | `send` | One prompt, `AT-L1 OK`. |
| J3, J4 scheduled | atd jobs 57 and 58 | Delivered. Claude Code refused the 75 s `sleep`, so J4 reached an idle agent; its multiline Unicode text was recorded exactly. |
| L6 busy, immediate | `send` during an 80 s worker | `enqueue` at 01:44:09 UTC; worker wrote all 80 ticks; injected at the tool boundary and run once (marker file created). |
| J5 busy, scheduled | atd job 59 during a 60 s worker | Same pattern: enqueue at 19:46:02, worker complete (60/60), run once. |
| B1/B2 turn ending during delivery | two `send` | B2 was pasted while B1's turn ran; the turn ended before Enter; B2 ran once as a normal prompt. |
| J6 agent restarted after scheduling | atd job 60 | Aborted: `Original tmux pane identity changed.` Nothing delivered. |
| I2 interactive with `at` missing | real terminal, PATH without `at` | Warned once, refused `in 5 minutes`, delivered `now`. |
| Closed pane, non-agent pane | `send` | Exit 3, nothing sent. |

### Compatibility

The previous installed executable (SHA-256 `b703714c…fd4cd0`) scheduled atd job 61 against the disposable Claude pane. The new version was then installed with `./install.sh`. At 19:54 the new code delivered the old-format job: its log shows `TARGET_VERIFIED` without a mode, no input-box check, one Enter, and Claude answered `AT-LEGACY OK` once. `history` read the seven production records (results `SUBMISSION_UNVERIFIED`, `ABORTED`, `CANCELLED`) read-only.

## Installation

The supported installer (`./install.sh`) replaced `~/.local/bin/agent-timer`. The installed file and `agent-timer.py` at commit `6d3141d` have identical SHA-256 `6602138f…3c88b053`. From `/tmp`, `agent-timer --help` lists the new commands, `history` and `list` work on production state, and `agent-timer` with no arguments started the interactive interface (run in a disposable tmux window against the disposable server, then interrupted at the pane prompt). No jobs were pending in production before or after installation. No production tmux session, agent, atd setting or service was stopped, restarted or sent input. Production panes were not used for testing.

## Limitations and open items

- Application acceptance is still not verified by Agent Timer. `SUBMISSION_UNVERIFIED` means tmux accepted the paste and the key.
- The input-box check depends on the current Codex and Claude Code layouts; see the hazards section.
- Queue mode depends on Codex's default Tab binding and waits for the whole turn.
- Codex approval prompts (`-a untrusted`) were not exercised live; the check treats any screen without the input box as unsafe. Claude Code permission prompts were.
- The usage-limit model-switch menu was not reproduced today; its recorded layout is covered by unit tests and by the general rule that a missing input box is refused.
- Steering during a streaming Codex reply was qualified only in the earlier report.
- Very tall pasted messages in a short pane may push the input box's top rule off screen; the check then refuses to send the key.

## Cleanup

The disposable tmux server, both disposable Codex threads and both disposable Claude Code projects were removed after testing; see the commit containing this report. The test prompts remain in the shared Codex and Claude Code prompt histories, which were not edited.

## Follow-up (December 8, 2026): shaded Codex composer

The input-box check described here recognized only the ruled composer that Codex draws when the terminal does not report its background colour. Attached terminals get a shaded composer with no rules, which was refused. [COMPOSER_RECOGNITION_QUALIFICATION.md](COMPOSER_RECOGNITION_QUALIFICATION.md) covers the fix: either frame is accepted, and the visible cursor must be inside the input box.
