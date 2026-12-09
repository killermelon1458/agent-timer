# Agent Timer Codex composer recognition: qualification

Obtuse, December 8, 2026. Times are CST (UTC−06:00). Evidence is in `evidence/composer-recognition-2026-12-08/`, with the test directory shown as `$TEST`. Recorded screens are in `tests/fixtures/screens/`. Earlier reports are unchanged: [QUALIFICATION.md](QUALIFICATION.md), [ACTIVE_AGENT_QUALIFICATION.md](ACTIVE_AGENT_QUALIFICATION.md), [PROGRAMMATIC_CLI_QUALIFICATION.md](PROGRAMMATIC_CLI_QUALIFICATION.md).

## Summary

The Agent Auto Stop qualification (`/home/obtuse/git/agent-auto-stop/QUALIFICATION.md`, Stage C) recorded Agent Timer refusing a running Codex pane with exit status 4: `no agent input box is visible`. That Codex had a normal composer.

The cause was the screen check, not the Codex state. Codex 0.174.0 has two composer layouts, and the check recognized only one of them:

| Layout | When Codex draws it | Before this change |
|---|---|---|
| Ruled: horizontal rules above and below the prompt row. | The terminal does not report its background colour. Earlier qualification used detached tmux servers, which do not report it. | Recognized |
| Band: a shaded block with blank shaded rows above and below the prompt row, and no rules. The shade is derived from the reported colour. | The terminal reports its background colour, as attached tmux clients normally do. | Refused |

This explains why terminal size made no difference. Every production Codex pane on Obtuse used the band layout.

The check now recognizes either frame. In both cases the visible terminal cursor must be inside the input box. Claude Code is unchanged in practice: it uses the ruled layout and also keeps its cursor in the input box. There is no exception for Agent Auto Stop or any other target.

After installation, read-only `agents` listings of the production tmux server reported `input: empty` for five Codex panes and six Claude Code panes. The Agent Auto Stop pane read `absent`. That is correct: it had a Codex "Copy whole response" picker open, with the cursor hidden and Enter bound to copying. It will read `empty` when that picker is closed. No production pane received input.

## Investigation

Disposable Codex 0.174.0 and Claude Code 2.1.340 ran on an isolated tmux 3.4 server in a scratch directory. One Codex pane ran detached, which produced the ruled layout. A second ran with an explicit tmux `window-style` background, which reproduced the band layout. That layout matched the production captures byte for byte in structure.

| Codex layout signal (`capture-pane -e`) | Ruled | Band |
|---|---|---|
| Rows framing the prompt row | `────` rules | Blank rows in the shade, e.g. `48;2;57;57;71` |
| Prompt row | `›` followed by dim placeholder text | `›` in the same shade, followed by dim placeholder text |
| Continuation rows of a draft | Unshaded, indented | Shaded, indented. **Blank draft lines are blank shaded rows.** |
| Terminal cursor | Visible, on the input text | Visible, on the input text |

Further findings:

- tmux emits only attribute changes, so a background set on one row carries over to the next. The parser now tracks state across the whole capture.
- **History.** Codex draws earlier user messages in its history as shaded bands identical to the composer. A screen-only check therefore picks an old message on an approval screen. This is pinned by the `band-approval` fixture.
- **Approval dialogs.** The approval dialog is drawn in the composer shade, and its highlighted `› 1. Yes, proceed (y)` row uses a second shade.
- **Cursor across states.**
  - Hidden: Codex and Claude Code approval prompts, `/model` menus, trust dialogs, and the production copy picker.
  - Inside the input box: idle, reasoning, tool running, after an answer, and with the slash-command popup open.
- **Placeholder vs typed text.** Placeholder text is dim and typed text is not. The old parser split SGR parameters naively and read the `2` in `38;2;r;g;b` (true-colour foreground) as dim. Coloured text could therefore have been mistaken for placeholder text. The new parser consumes extended colour parameters whole.

## Implementation

All changes are in `agent-timer.py`, and the delivery engine itself is unchanged:

- **`parse_screen`.** Builds rows of cells with dim, reverse-video and background attributes, carried across rows. 256-colour, true-colour, colon-form and basic backgrounds are recognized.
- **`find_input_box` and `_box_at`.** The prompt glyph starts the input row and must not be in reverse video, which marks a menu selection. The frame is one of:
  - **Ruled:** a rule directly above and below the input rows.
  - **Band:** a blank row in the glyph's shade directly above. The input rows continue to the end of the contiguous shaded rows, whose last row must be blank. This keeps blank draft lines inside the box.
  - **Rejected frames:** a change of shade, a rule or second prompt row inside the box, or a box cut off by the screen edge.
  - **Cursor:** only the box containing the cursor row counts.
- **`input_state(screen, agent, cursor)`.** The cursor is now required. A hidden cursor or no box gives `absent`; any non-dim character in the box gives `draft`; otherwise `empty`.
- **`pane_input_state`.** Reads cursor position, visibility and `pane_in_mode` with `display-message` before and after the capture. A cursor that moved during the capture, or a pane in a tmux mode such as copy mode, is not trusted.
- **`deliver_to_pane`** keeps the existing rules:
  - Identity is verified before the paste, before the key and at the start.
  - The input box must be `empty` before the paste and `draft` before the key; otherwise no key is sent.
  - One key, no retries. `--no-screen-check` and the legacy-job behaviour are unchanged.

The recognizer depends on neither the pane size nor the shade's colour, and the rules are not required.

## Tests

`tests/fixtures/screens/` holds 21 sanitized `capture-pane -e` screens, and `cases.json` records each one's cursor, size and expected state. Paths are replaced with `/tmp/fixture`. In the two production screens, transcript and footer rows are redacted; only the composer rows are kept verbatim.

| Fixture | Expected |
|---|---|
| Codex band: idle (110×45); after an answer; active turn reasoning, running a tool, with the draft cleared; after closing a menu | empty |
| Codex band: one-line draft, multiline draft, Markdown draft with blank lines, draft during an active turn, slash-command popup | draft |
| Codex band: command approval prompt, `/model` menu | absent |
| Codex ruled, idle | empty |
| Production Codex 58×26, active work (redacted) | empty |
| Production Codex 58×26, copy picker open (redacted) | absent |
| Claude Code: idle, after closing a menu | empty |
| Claude Code: draft | draft |
| Claude Code: `/model` menu, folder trust dialog | absent |

Unit tests also cover:

- Every dialog row with a cursor forced visible.
- A history band with the cursor elsewhere.
- Band variants: 256-colour, basic and colon-form backgrounds, and true-colour text.
- Clipped boxes, a missing upper edge, a change of shade, a reverse-video glyph, and a cursor on the footer.
- The earlier ruled and dialog cases.
- `pane_input_state` with a moved cursor, copy mode and a hidden cursor.

The live suite's fake receiver now parks its cursor like Codex does. One session draws the ruled layout and the others draw the band layout.

| Run | Result |
|---|---|
| Unit suite | 30/30 OK |
| Full suite with `AGENT_TIMER_AT_TEST=1`, real atd, source tree | 32/32 OK (70.4 s) |
| Full suite against the installed executable (`AGENT_TIMER_TEST_BIN`) | 32/32 OK (110.3 s) |

## Live qualification

All cases used the public CLI with isolated state, against the disposable server only.

| Case | Command | Exit | Observed in the pane | Receipt evidence |
|---|---|---|---|---|
| B1 band, idle | `send`, queue (Tab) | 0 | Replied `AT-B1 OK` | Message in rollout, new turn |
| B2a band, approval prompt open | `send --mode steer --message-file` | 4 | Nothing typed; the prompt still waited | — |
| B2b band, `sleep 30` running after operator approval | `send --mode steer --message-file` (Markdown, blank lines, bullets) | 0 | Shown inline in the running turn. The command completed and `b2.txt` was created. Final reply `DONE-B2 STEER-B2`. | Rollout user message mid-turn (22:14:00, turn 22:13:45–22:14:26), byte-identical to the file (175 characters) |
| B3 band, same running turn | `send`, queue (Tab) | 0 | Listed under "Queued follow-up inputs", then ran after the turn: `AT-B3 QUEUED` | Rollout user message at 22:14:26, next turn |
| B4 band, scheduled | `schedule --at 22:15`, real atd job 91 | 0 | `AT-B4 SCHEDULED` | Rollout user message at 22:15:02 |
| R1 ruled Codex, idle | `send`, queue | 0 | `AT-R1 OK` | — |
| C1 Claude Code, idle | `send`, Enter | 0 | `AT-C1 OK (no tools)` | — |
| M1 band, `/model` menu open | `send` | 4 | Menu untouched | — |
| M2 band, unsent operator draft | `send` | 4 | Draft untouched | — |
| M3 band, tmux copy mode | `send` | 3 | Refused at target resolution | — |
| Sizes 58×26, 80×24, 200×60, 110×45 | `agents` | 0 | Band composer `empty` at all four sizes; a draft at 58×26 read `draft` | — |
| I1 installed executable, band | `send`, steer | 0 | `AT-I1 INSTALLED` | — |

Agent Timer's results all report `verification: tmux_accepted_key` and `application_acceptance: unverified`. That is accurate: Agent Timer confirms terminal injection only. Receipt and processing were confirmed separately, by the replies in the pane and by user-message records in the disposable thread's rollout file.

## Supported interface states

| Agent and state | Result |
|---|---|
| Codex 0.174.0, band or ruled layout, idle | Delivered |
| Codex 0.174.0, band or ruled layout, active turn (reasoning or running a tool) | Queue waits for the turn, steer joins it. Earlier reports cover generating and streaming in the ruled layout; the screens are the same in the band layout. |
| Codex: approval, `/model` or other selection menu, slash popup with text, copy picker, existing draft, tmux mode | Refused |
| Claude Code 2.1.340, idle or busy | Delivered with Enter, as before |
| Claude Code: permission or trust dialog, menu, existing draft | Refused |

## Stronger state primitives evaluated

| Primitive | Usefulness | Decision |
|---|---|---|
| tmux cursor position, visibility and `pane_in_mode` | Version-independent terminal facts that separate the composer from overlays. | Adopted |
| Codex rollout JSONL user-message records | Strong receipt confirmation: B2b–B4 show the steered or queued text arriving, with timing relative to `task_started` and `task_complete`. Finding the pane's rollout relies on open file descriptors under `/proc`, which is an internal detail. Old threads stay open after `/new` (PROGRAMMATIC_CLI_QUALIFICATION.md), so the mapping can be ambiguous. | Documented as a possible later receipt check, opt-in and Codex-only. Not adopted. |
| Codex footer hints (`esc to interrupt`, `tab to queue message`) | Indicate an active turn and that Tab will queue. These are display text and change between releases. | Not adopted |
| `codex queue --thread` (SQLite queue) | Menu-safe and draft-safe, but needs the same pane-to-thread mapping. | Unchanged: not adopted |
| Claude Code transcripts and hooks | Could confirm receipt, but hooks need per-user configuration. | Not adopted |

## Remaining limitations

- **Screen-based.** Recognition depends on the two current Codex layouts and the Claude Code layout. A future release that changes the frame, or hides the cursor in the composer, will be refused rather than misdelivered. `--no-screen-check` remains the override, used after inspecting the pane.
- **Overlay timing.** An overlay that opens between the final check and the key cannot be detected.
- **Visible cursor in a dialog.** A dialog that kept a visible cursor and drew a framed prompt-glyph input inside it could be accepted. No such dialog exists in the tested versions.
- **Not exercised live in the band layout:** steer during visible streaming, the usage-limit menu, and `/new` and compaction screens. The usage-limit menu is covered by its recorded ruled layout, and it has no framed input row.
- **Codex approval prompts.** Only the escalation prompt was exercised. Other approval kinds were not.
- **Receipt.** Delivery results still do not confirm receipt.
- **Test prompts in histories.** Test prompts remain in the shared Codex and Claude Code prompt histories.

## Cleanup and safety

- **Scope.** Agent Notify and Agent Auto Stop were read only. The production tmux server was used only for `capture-pane` and `display-message`, and for read-only `agents` listings. No production pane received input.
- **Scheduled jobs.** atd was not changed, and no jobs remain queued.
- **Disposable resources.** The tmux server, Codex threads, Claude Code project and scratch files were removed after qualification. So were the trust entries the disposable folders added to `~/.codex/config.toml` and `~/.claude.json`. Older trust entries left by earlier qualification runs' disposable folders were removed too: one in `~/.codex/config.toml` and three in `~/.claude.json`.
