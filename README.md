# Agent Timer

A Linux command-line utility for scheduling one-time messages to existing Codex and Claude Code sessions running in tmux. Useful for resuming work after usage limits reset.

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

## Usage

Start an agent in a named tmux session, e.g. `tmux new -s e2ee`, then launch Codex or Claude inside it. From another terminal on the same machine, run `agent-timer`. Select a detected agent pane, enter the send time, enter the message (empty means `continue`), and confirm. Use `/multi` followed by lines of text and `/end` for multiline prompts.

Example times: `10:06 PM`, `22:06`, `tomorrow 8 AM`, `in 30 minutes`, `45m`, `2026-12-03 14:30`. Times use the host's timezone, or the calling shell's `TZ` override if set. `at` schedules to the minute. Relative delays round up to the next whole minute when necessary, so `1m` means one to just under two minutes. Nonexistent and ambiguous daylight-saving times are rejected. A past time without an explicit date prompts before moving to tomorrow.

| Command | Purpose |
| --- | --- |
| `agent-timer` | Schedule a message interactively |
| `agent-timer list` | Show pending jobs |
| `agent-timer cancel 7` | Cancel job 7 (after confirmation) |
| `agent-timer history` | Inspect execution logs |
| `agent-timer check` | Verify dependencies and scheduler |
| `agent-timer --max-late 60` | Allow execution up to 60 minutes late |
| `agent-timer --max-late 0` | Disable lateness limit (default 15 minutes) |

The machine must be awake and the original tmux server, pane, and foreground agent must still exist. SSH may disconnect. The script rechecks the original process identities before paste and before Enter. It aborts for a dead pane, a pane in tmux copy mode or another tmux mode, or a pane with input disabled. An empty input prompt is safest. See Busy agents below for delivery while an agent is working. Agent Timer cannot detect an application menu, existing draft, or usage limit.

Agent Timer uses a named tmux buffer and requests bracketed paste. It waits two seconds, rechecks the target, and sends one Enter. Multiline messages depend on the application handling bracketed paste. A job aborts if another Agent Timer job in the same state directory is already delivering to that pane. Jobs run once without automatic retries.

### Busy agents

Agent Timer always sends one paste and one Enter. What that Enter does depends on the receiving agent's state. Tested with Claude Code 2.1.337 and Codex 0.174.0 (see `ACTIVE_AGENT_QUALIFICATION.md`):

- **Claude Code** queues a message submitted while it is working. The message is delivered at the next tool boundary in the same turn, or as the next turn. Ongoing work was not interrupted.
- **Codex** treats Enter while working as a steer. During shell or tool work, the message joins the running turn and the work continues. **While Codex is writing a reply, the steer interrupts it and the partial reply is discarded.** If losing an in-progress answer matters, schedule Codex follow-ups for when the agent should be idle.
- If a Codex message hits a usage limit, Codex may open a model-switch menu. A later scheduled Enter would select the highlighted option. Check the pane after a limit before relying on a second job.

## Troubleshooting

Run `agent-timer check` to inspect scheduler prerequisites, `agent-timer list` and `atq` for queued jobs, and `agent-timer history` for the execution record. On systemd hosts, `journalctl -u atd --since '30 minutes ago'` can confirm when atd opened the job session. Private metadata and logs live under `${XDG_STATE_HOME:-$HOME/.local/state}/agent-timer/`. Keep that directory outside Git.

| Record | Meaning |
| --- | --- |
| `SCHEDULED` | `at` returned a job ID. |
| `SCHEDULER_STARTED` | The scheduler shell opened the log and reached the launch command. |
| `DELIVERY_STARTED` | The Agent Timer process started. |
| `TARGET_VERIFICATION_FAILED` | The identity or pane input check failed. The record identifies which stage stopped. |
| `INJECTION_FAILED` | Loading or pasting the tmux buffer failed. |
| `MESSAGE_INJECTED` | tmux accepted the paste request. |
| `SUBMISSION_ATTEMPTED` | Agent Timer issued one Enter. |
| `SUBMISSION_FAILED` | tmux reported an error sending Enter. |
| `SUBMISSION_UNVERIFIED` | tmux accepted Enter. Inspect the agent pane or its session log for confirmation. |
| `ABORTED` or `EXECUTION_FAILED` | The run stopped on a safety check or an execution error. See the reason in the same log. |

Codex and Claude Code do not share a version-independent prompt acknowledgement that Agent Timer can query. A successful tmux command can coexist with a usage limit, menu, or unsubmitted draft. Check the receiving pane and its agent records before rescheduling. If the log ends after `MESSAGE_INJECTED`, check for a draft before typing anything. Older logs may use `SUBMITTED` for tmux acknowledgement only. An older `not enough values to unpack` error can indicate tmux changed the pane format under the scheduler's locale. Update the installed executable, then inspect the pane before scheduling again.

## Update

```sh
cd /path/to/agent-timer
git pull --ff-only
./install.sh
```

Rerunning replaces the installed executable in place. The clone can be moved or deleted after installation. Pending jobs use the installed executable at delivery time, so avoid incompatible upgrades until pending jobs are finished. The installer does not cancel jobs or reset history.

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
├── evidence/
├── tests/
└── .gitignore
```

The installer and CLI are independent of agent-specific repositories. No credentials or scheduled job state belong in Git.

Run the unit suite with `python3 -m unittest discover -s tests -v`. On a Linux host with working tmux and atd, opt into the live regression suite with `AGENT_TIMER_AT_TEST=1 python3 -m unittest discover -s tests -v`. Set `AGENT_TIMER_TEST_BIN` to the installed executable's absolute path to qualify that copy. The live suite uses a disposable tmux server and temporary state.
