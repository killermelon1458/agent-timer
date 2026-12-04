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

Example times: `10:06 PM`, `22:06`, `tomorrow 8 AM`, `in 30 minutes`, `45m`, `2026-12-03 14:30`. Times use the host's local timezone. A past time without an explicit date prompts before moving to tomorrow.

| Command | Purpose |
| --- | --- |
| `agent-timer` | Schedule a message interactively |
| `agent-timer list` | Show pending jobs |
| `agent-timer cancel 7` | Cancel job 7 (after confirmation) |
| `agent-timer history` | Inspect execution logs |
| `agent-timer check` | Verify dependencies and scheduler |
| `agent-timer --max-late 60` | Allow execution up to 60 minutes late |
| `agent-timer --max-late 0` | Disable lateness limit (default 15 minutes) |

The machine must be awake and the original tmux server, pane, and foreground agent must still exist. SSH may disconnect. The script verifies process identity before delivery and before Enter; it cannot prove that the agent is idle or that the prompt was accepted. Keep the input field empty. Jobs are one-time and do not retry automatically. State and message logs are private local files under `${XDG_STATE_HOME:-$HOME/.local/state}/agent-timer/`; do not commit or share them.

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
└── .gitignore
```

The installer and CLI are independent of agent-specific repositories. No credentials or scheduled job state belong in Git.
