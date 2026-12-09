# Agent Timer

A Linux command-line utility that sends or schedules messages to existing Codex and Claude Code sessions running in tmux. Use it interactively, or from scripts and other agents through its noninteractive commands and JSON output. Useful for resuming work after usage limits reset and for handing follow-up instructions to a running agent.

## Install

Clone your repository, then run:

```sh
git clone <repository-url> agent-timer
cd agent-timer
./install.sh
```

Run as your normal user, not with `sudo`. The installer checks Python 3.8+ and invokes Agent Timer's interactive dependency setup. It prompts before using `sudo apt-get install` for missing Python, `at`, `tmux`, or `procps` packages, and before enabling and starting `atd.service` if needed. Intended for Debian/Ubuntu-derived Linux systems with systemd. Other distributions need manual package setup. Git itself must be installed before cloning.

The installer copies the executable to `~/.local/bin/agent-timer` (not a symlink), and adds that directory to common shell startup files if it is absent from the current PATH. For Bash it updates the applicable login profile and `.bashrc`; for Zsh, `.zshrc`; for Fish, a dedicated `conf.d` file. Existing startup contents are preserved (except an existing dedicated Agent Timer Fish config is replaced). Open a new terminal or SSH session after installation, or for Bash/Zsh run:

```sh
export PATH="$HOME/.local/bin:$PATH"
```

Then launch from any working directory:

```sh
agent-timer
```


## Interactive use

Start an agent in a named tmux session, e.g. `tmux new -s e2ee`, then launch Codex or Claude inside it. From another terminal on the same machine, run `agent-timer` with no arguments.

1. Select a detected agent pane.
2. Enter a send time, or `now`.
3. Enter the message. An empty line means `continue`. Use `/multi`, then lines of text, then `/end` for multiline prompts.
4. For Codex, choose the delivery mode (`queue` by default, or `steer`). Claude Code has one mode.
5. Review and confirm.

Example times: `now`, `10:06 PM`, `22:06`, `tomorrow 8 AM`, `in 30 minutes`, `45m`, `2026-12-03 14:30`. Times use the host's timezone, or the calling shell's `TZ` override if set. `at` schedules to the minute. Relative delays round up to the next whole minute when necessary, so `1m` means one to just under two minutes. Nonexistent and ambiguous daylight-saving times are rejected. A past time without an explicit date prompts before moving to tomorrow.

`now` delivers immediately in the same process. It creates no `at` job and does not need `atd`. If `at` is missing or `atd` is stopped, the interactive interface warns once and still offers `now`.

## Command-line interface

Every subcommand runs without a terminal and never prompts, except `cancel` without `--yes` (see below). Add `--json` for one JSON object on standard output.

```sh
agent-timer agents                                   # list agent panes and their input state
agent-timer send --target pumping:0.0 --message "Continue your current assignment"
agent-timer schedule --target pumping:0.0 --at "in 30 minutes" --message "Continue your current assignment"
agent-timer schedule --target %5 --at "tomorrow 8 AM" --message-file instructions.md
printf '%s\n' "Run the tests" | agent-timer send --target %5 --stdin --json
agent-timer list
agent-timer cancel 61 --yes
agent-timer history --json
agent-timer check                                    # dependency and atd setup (interactive)
```

| Command | Purpose |
| --- | --- |
| `agent-timer` | Interactive interface |
| `agent-timer send` | Deliver now. Needs tmux and ps, not `at` or `atd`. |
| `agent-timer schedule --at WHEN` | Register an `at` job. `--max-late MINUTES` (default 15; 0 disables) applies. |
| `agent-timer agents` | List recognized Codex and Claude Code panes |
| `agent-timer list` | Show pending Agent Timer jobs and other `at` jobs |
| `agent-timer cancel ID [--yes]` | Cancel a pending job. Without `--yes`, asks for confirmation. With `--json`, `--yes` is required. |
| `agent-timer history` | Show scheduled and immediate delivery logs |
| `agent-timer check` | Verify dependencies and the scheduler |

`send` and `schedule` options:

| Option | Meaning |
| --- | --- |
| `--target T` | Required. An exact pane: `SESSION:WINDOW.PANE` (for example `pumping:0.0`) or a tmux pane ID (for example `%5`). Pane IDs stay stable when windows are renumbered. |
| `--socket PATH` | tmux server socket. Default: the server tmux itself would use. `agents` accepts it too. |
| `--message TEXT`, `--message-file PATH`, `--stdin` | The message source. Exactly one is required. |
| `--mode queue\|steer\|enter` | Delivery mode. Default: `queue` for Codex, `enter` for Claude Code. |
| `--no-screen-check` | Skip the input-box safety check. Not recommended. |
| `--json` | Structured output |

### Targets and identity

The target must name exactly one pane that runs a recognized Codex or Claude Code foreground process. A bare session name, a pattern, or an unknown pane fails with a diagnostic. Agent Timer resolves the target to its tmux server, socket, pane ID, pane process, and agent PID and start time. It checks that identity again before the paste and before the submission key. Scheduled jobs record the identity when they are created, so a restarted agent, a respawned pane, a new tmux server, or a reboot aborts the job. Immediate and scheduled deliveries share a per-pane lock. A second delivery to the same pane while one is in progress fails with exit status 5 and sends nothing.

### Message input

`--message`, `--message-file`, and `--stdin` accept multiline text, Unicode, quotes, Markdown, indentation, tabs, and shell metacharacters. The text goes to tmux through standard input and a named buffer, never through a shell or the tmux command parser.

- File and standard-input messages must be UTF-8. Windows line endings become newlines, and one final line ending is removed, as with `$(cat file)`. Other whitespace is kept.
- A missing message source is an error. Pass `--message continue` explicitly for the interactive default. An empty or whitespace-only message is an error, not `continue`.
- Control characters other than newline and tab are rejected, including escape sequences. The limit is 65,536 bytes of UTF-8.
- `/multi` and `/end` are only for the interactive prompt.

### Delivery modes

Each delivery is one bracketed paste, a two-second pause, and one key.

| Mode | Agent | Key | Behavior (Codex 0.174.0, Claude Code 2.1.337 and 2.1.340) |
| --- | --- | --- | --- |
| `queue` | Codex (default) | Tab | When Codex is working, the message waits until the whole current turn ends, then runs once as the next turn. A reply being written finishes intact. When Codex is idle, it submits immediately. |
| `steer` | Codex | Enter | The message joins the running turn. During shell or tool work, the work continues and the message is handled in the same turn. **While Codex is writing a reply, steering interrupts it and discards the partial reply.** |
| `enter` | Claude Code (only mode) | Enter | Claude Code queues a message sent while it is working. It runs at the next tool boundary in the same turn, or as the next turn. Work is not interrupted. |

`queue` relies on Codex's default Tab binding for queueing a follow-up. A remapped keymap or a future Codex release can change it. Queueing waits for the end of the whole turn, which may be long for a multi-step task. Use `steer` when the message should influence the current turn and an interrupted reply is acceptable.

Jobs scheduled by earlier versions have no mode. They keep their original behavior: one Enter, without the input-box check.

### Safety checks

Before pasting, Agent Timer captures the pane and requires an empty agent input box. It recognizes the box from three things:

- a prompt glyph (`›` for Codex, `❯` for Claude Code) starting the input row;
- a frame around the input rows: either a horizontal rule above and below (Claude Code, and Codex when the terminal does not report its background colour), or a shaded band in one background colour with a blank shaded row above and below (Codex when the terminal reports its background colour; any shade is accepted);
- the visible terminal cursor inside that box. Codex and Claude Code hide the cursor or move it away while a menu, approval prompt, trust dialog or overlay has the keyboard. Codex also draws earlier messages and its approval dialogs in the same shade as the input box, so the frame alone is not trusted.

None of these depend on the pane size. Placeholder and suggestion text is drawn dim; anything else in the box counts as unsent text. The cursor is read before and after the capture. If it moved, or the pane is in a tmux mode such as copy mode, the box is not trusted. Delivery is refused with exit status 4 when:

- a menu, dialog, or other screen replaces the input box. This covers the Codex usage-limit model-switch menu, command approval prompts, the `/model` and `/new` menus, Claude Code permission prompts and the folder-trust dialogs;
- the input box already holds unsent text. That text is never overwritten or merged.

After the paste, the input box must still be visible and must contain text before the key is sent. Otherwise no key is sent, and the pasted text may remain as a draft.

The check reads the screen and cannot prove what the application will do with the key. A menu that opens in the milliseconds between the last check and the key is not detectable. The check depends on the current screen layouts, so a future agent release may change them. When that happens, the check refuses delivery rather than guessing; `--no-screen-check` restores the previous unchecked behavior. Agent Timer never presses Escape, dismisses menus, approves commands, switches models, clears drafts, interrupts agents, or retries.

A message that starts with `/` (Codex and Claude Code commands) or `!` (Claude Code shell mode) is interpreted by the agent as such.

### JSON output and exit status

With `--json`, standard output holds exactly one JSON object, including on errors and usage mistakes. Progress lines go to standard error only without `--json`. Every object has `ok` and `operation`; failures add `error` with `code`, `message`, and `stage`.

| Operation | Main fields |
| --- | --- |
| `agents` | `agents[]`: `target`, `pane`, `socket`, `agent`, `agent_pid`, `input_state` (`empty`, `draft`, `absent`, `unknown`), `modes`, `default_mode` |
| `send` | `delivery_id`, `kind: immediate`, `target{}`, `agent`, `mode`, `key`, `started`, `finished`, `stage`, `verification`, `application_acceptance`, `message_chars`, `log` |
| `schedule` | `job_id`, `token`, `kind: scheduled`, `target{}`, `mode`, `requested_time`, `scheduled_for` (ISO 8601 with offset), `timezone`, `max_late_minutes`, `verification: scheduler_accepted`, `in_queue` |
| `list` | `jobs[]`: `job_id`, `target{}`, `mode`, `scheduled_for`, `max_late_minutes`, `message_chars`; `other_at_jobs[]` |
| `cancel` | `job_id`, `cancelled`, `target{}`, `scheduled_for` |
| `history` | `records[]`: `id`, `kind`, `job_id`, `target{}`, `mode`, `created`, `scheduled_for`, `result`, `stages[]` (`time`, `stage`, `detail`), `log` |

Message text is never included in JSON output. A scheduling success means `at` accepted and queued the job, not that it was delivered. A delivery success (`stage: SUBMISSION_UNVERIFIED`, `verification: tmux_accepted_key`) means tmux accepted the paste and the key. `application_acceptance` is always `unverified`: confirm in the agent pane or its session records.

| Exit | Meaning |
| --- | --- |
| 0 | Success |
| 1 | Other failure (tmux command failed, unexpected error) |
| 2 | Usage error: missing, conflicting or invalid arguments, bad message, `--yes` required |
| 3 | Target not found, ambiguous, not an agent, or identity changed |
| 4 | Unsafe agent screen state; nothing or only the paste was sent |
| 5 | Another delivery to the same pane is in progress |
| 6 | Scheduler (`at`, `atq`, `atd`) unavailable or did not confirm the job |

### Use from scripts and agents

```sh
# Pick the Codex pane in the "pumping" session and queue a follow-up.
pane=$(agent-timer agents --json | python3 -c 'import json,sys
print(next(a["pane"] for a in json.load(sys.stdin)["agents"] if a["target"].startswith("pumping:")))')
agent-timer send --target "$pane" --message-file next-steps.md --json

# Resume after a usage limit resets, and keep the job ID for cancellation.
job=$(agent-timer schedule --target "$pane" --at "11:10 AM" --message continue --json |
      python3 -c 'import json,sys; print(json.load(sys.stdin)["job_id"])')
agent-timer cancel "$job" --yes
```

An agent running inside one pane can message another pane with `send`. Do not target the pane you are running in.

### Immediate versus scheduled delivery

| | `send` / interactive `now` | `schedule` / interactive time |
| --- | --- | --- |
| Needs | tmux, ps | tmux, ps, `at`, a running `atd` |
| Record | `history` as an immediate delivery `now-…`. The JSON keeps a digest and length of the message, not its text. | `list` and `history` by `at` job ID. The private metadata keeps the text until delivery. |
| Lateness | Not applicable | Aborts when later than `--max-late` |
| Result | Returned by the command | In `history` and the job log |

The machine must be awake when a scheduled job runs, and the original tmux server, pane, and foreground agent must still exist. SSH may disconnect.

### Busy agents and known hazards

- Queue and steer results were qualified on idle, generating, streaming, and tool-running agents. See `PROGRAMMATIC_CLI_QUALIFICATION.md`, `ACTIVE_AGENT_QUALIFICATION.md` and, for the shaded Codex input box, `COMPOSER_RECOGNITION_QUALIFICATION.md`.
- After a usage limit, Codex can open a model-switch menu. The safety check refuses delivery while it is open; the job then aborts and is not retried. Check the pane before relying on a follow-up job.
- Agent Timer does not detect a usage limit that has not opened a menu. A message delivered then is rejected by the agent.
- Codex's own `codex queue --thread` command queues to a thread ID without keystrokes. tmux panes do not expose which thread a Codex process is showing, so Agent Timer does not use it.

## Troubleshooting

Run `agent-timer check` to inspect scheduler prerequisites, `agent-timer agents` for detected panes and their input state, `agent-timer list` and `atq` for queued jobs, and `agent-timer history` for the execution record. On systemd hosts, `journalctl -u atd --since '30 minutes ago'` can confirm when atd opened the job session. Private metadata and logs live under `${XDG_STATE_HOME:-$HOME/.local/state}/agent-timer/`. Keep that directory outside Git.

| Record | Meaning |
| --- | --- |
| `SCHEDULED` | `at` returned a job ID. |
| `SCHEDULER_STARTED` | The scheduler shell opened the log and reached the launch command. |
| `DELIVERY_STARTED` | The scheduled Agent Timer process started. |
| `IMMEDIATE_DELIVERY_STARTED` | An immediate delivery (`send` or `now`) started. |
| `TARGET_VERIFIED` | Identity checks passed. Newer records also name the delivery mode. |
| `TARGET_VERIFICATION_FAILED` | The identity or pane input check failed. The record identifies which stage stopped. |
| `INPUT_READY` | An empty agent input box was visible before the paste. |
| `UNSAFE_INPUT_STATE` | A menu, dialog, unrecognized screen, or unsent text was found. The record says whether this was before the paste or before the key. |
| `INJECTION_FAILED` | Loading or pasting the tmux buffer failed. |
| `MESSAGE_INJECTED` | tmux accepted the paste request. |
| `SUBMISSION_ATTEMPTED` | Agent Timer issued one Tab or Enter. |
| `SUBMISSION_FAILED` | tmux reported an error sending the key. |
| `SUBMISSION_UNVERIFIED` | tmux accepted the key. Inspect the agent pane or its session log for confirmation. |
| `ABORTED` or `EXECUTION_FAILED` | The run stopped on a safety check or an execution error. See the reason in the same log. |

Codex and Claude Code do not share a version-independent prompt acknowledgement that Agent Timer can query. A successful tmux command can coexist with a usage limit or an agent that ignored the key. Check the receiving pane and its agent records before sending again. If a log shows `UNSAFE_INPUT_STATE: before submission key` or ends after `MESSAGE_INJECTED`, the text may remain as a draft. Look at the pane before typing anything. If every delivery to an agent reports `no agent input box is visible` while the pane shows a normal prompt, a new agent release may have changed its layout. Report it, and use `--no-screen-check` only after checking the pane yourself. Older logs may use `SUBMITTED` for tmux acknowledgement only. An older `not enough values to unpack` error can indicate tmux changed the pane format under the scheduler's locale. Update the installed executable, then inspect the pane before scheduling again.

## Update

```sh
cd /path/to/agent-timer
git pull --ff-only
./install.sh
```

Rerunning replaces the installed executable in place. The clone can be moved or deleted after installation. Pending jobs use the installed executable at delivery time. Jobs created by earlier versions keep their original Enter-only delivery after an update. The installer does not cancel jobs or reset history.

## Uninstall

Run `agent-timer list` and cancel outstanding Agent Timer jobs first. Then remove `~/.local/bin/agent-timer`. Optionally remove its state directory after saving any wanted history. The installer leaves shared packages, `atd.service`, and general PATH configuration intact; they may be used by other tools.

## Repository layout

```text
agent-timer/
├── agent-timer.py
├── install.sh
├── README.md
├── QUALIFICATION.md
├── ACTIVE_AGENT_QUALIFICATION.md
├── PROGRAMMATIC_CLI_QUALIFICATION.md
├── COMPOSER_RECOGNITION_QUALIFICATION.md
├── evidence/
├── tests/
│   └── fixtures/screens/   recorded terminal screens for the input-box check
└── .gitignore
```

The installer and CLI are independent of agent-specific repositories. No credentials or scheduled job state belong in Git.

Run the unit suite with `python3 -m unittest discover -s tests -v`. On a Linux host with working tmux and atd, opt into the live regression suite with `AGENT_TIMER_AT_TEST=1 python3 -m unittest discover -s tests -v`. Set `AGENT_TIMER_TEST_BIN` to the installed executable's absolute path to qualify that copy. The live suite uses a disposable tmux server and temporary state.
