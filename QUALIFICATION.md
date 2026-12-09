# Agent Timer failure investigation and qualification

Obtuse, December 4, 2026. Times in this report are CST (UTC−06:00) unless marked otherwise. Evidence is summarized without private job files, transcript contents, or scheduler environment dumps.

## Original failure

Agent Timer job 2 targeted the Codex process in `nut-guardian:0.0`. It asked to send `continue` one minute after the limit reset shown in the pane.

| Time | Evidence |
| --- | --- |
| 14:29:42 | The job metadata records its creation, job ID 2, the original pane and process identities, and a 15-minute lateness limit. |
| 15:41 | The retained Codex usage-limit message advertised this reset time. Actual account status at that instant was not recorded by Agent Timer. |
| 15:42:00 | The job was due. The atd journal shows the login session opening and closing. Agent Timer recorded `START` followed immediately by `ABORTED: not enough values to unpack (expected 7, got 1)`. |
| After 15:42 | The job was absent from the queue. The original rollout had no new records around execution. No local scheduler mailbox or mail log was present. |

The installed executable matched the archived source. The exception occurred in the initial tmux pane verification before its first success marker. The original path could reach neither paste nor Enter. Codex received no prompt from this job, so the job did not test whether the usage limit had cleared.

## Root cause and reproduction

The original verifier split tmux output into seven tab-delimited fields. The scheduling code ran `at` with `LC_ALL=C`, which was stored and applied to the execution environment. On tmux 3.4, a C-locale client outside tmux returned exit status zero but replaced the tabs with underscores. The parser received one field and aborted. With an inherited `TMUX` value, the same test retained the delimiters. The original job's spool and full launch environment were unavailable after execution. The error, its location, and the C-locale behavior were reproduced with the same executable and scheduler.

- Original installed jobs 3–5 reached a disposable raw tty with an inherited `TMUX` value. Job 3 supplied exactly a bracketed `continue` followed by one carriage return.
- Jobs 4 and 5 ran at the same minute against the same disposable pane. The receiver recorded both bracketed pastes before either Enter. Those jobs had no coordination around the paste and submission sequence.
- Original installed job 6 was queued from outside tmux and ran at 17:01:00. It produced the exact job 2 exception and wrote zero bytes to its disposable receiver. A read-only probe also recorded the underscore output with `LC_ALL=C` and no `TMUX`, and tab-delimited output with `tmux -u`.

## Corrections

- Force UTF-8 tmux output with `-u` and decode command I/O consistently. Report malformed formats as target verification failures.
- Keep boot ID, server PID and start time, pane ID and root process identity, socket, and the original recognized agent's foreground PID and start time checks. An agent that leaves its foreground group fails closed. A newly selected process is never substituted for a saved PID. Also reject panes in tmux modes, dead panes, and panes with input disabled.
- Hold a per-pane lock within the job state directory from verification through Enter. If timed jobs overlap on that pane, one aborts without an automatic retry. Separate panes can receive concurrent jobs.
- Send the paste through a named buffer via stdin, request bracketed paste, remove the buffer, allow two seconds for the application to process the paste, recheck identity, then send one Enter. Logs distinguish scheduler launch, delivery start, verification failure, paste, submission attempt, tmux acknowledgement, abort, and execution failure. History retains the scheduler acceptance record.
- Limit the environment copied into the at spool to home, executable search path, timezone override, and a fixed parser locale. The scheduler command uses the resolved interpreter, executable and metadata paths, explicit socket, a stable home working directory, and a private log. A failed setup before the shell can open its log still requires investigation through atd or scheduler mail.

## Host and verification

The host ran Ubuntu 24.04 LTS with Python 3.12.3, tmux 3.4, at 3.2.5, Codex CLI 0.174.0 and Claude Code 2.1.337. The operator account was `obtuse` (UID 1000). The host timezone was America/Chicago, NTP was active and the system clock synchronized. The atd systemd service was active and enabled. The latest system configuration snapshot was dated 2026-12-04 12:12 CST. The source was supplied as a ZIP extraction without Git history. The archived files went into a local baseline commit before the correction.

- The original absolute PM time executed at the exact intended minute. The time tests cover 12 AM and PM, date and clock formats, relative rounding, past-time confirmation, invalid inputs, and daylight-saving gaps and ambiguity.
- The corrected source scheduled a multiline Codex prompt (job 7) and a single-line Claude prompt (job 8) in disposable, idle sessions. Both ran through atd at 17:02:00. The logs showed a paste and one Enter at 17:02:02. Each agent displayed the exact requested response once, independently establishing application submission.
- The supported installer ran twice in a temporary home. Both installed copies matched the corrected source. The opt-in real-atd regression suite uses that installed executable, a disposable tmux server and isolated state.
- All nine tests passed including the live scheduler test (109.045 seconds). The receiver measured exactly one bracketed paste and one Enter for the default `continue` and for a Unicode multiline prompt. The real queue test also covered concurrent jobs to different panes, a same-pane overlap, closed and replaced targets, copy mode, cancellation, and an expired delivery simulated by aging the disposable metadata before its real atd run. It checked that a synthetic secret environment variable and `TMUX` were absent from the spool.
- The normal installer then updated `~/.local/bin/agent-timer`. The installed copy and source had identical SHA-256 `b703714c8e8d3af9907a0f61e8bceaf499ba1c76f11ab6138f329c4496fd4cd0`. The original metadata and log hashes were unchanged, and the queue was empty before and after the update. `check`, `history`, and `list` worked from `/tmp`. The installer needed no dependency changes, service restart, or shell configuration changes.

## Live acceptance in nut-guardian

The target was the existing tmux server PID 41209 on `/tmp/tmux-1000/default`, session `nut-guardian`, window `@2` (index 0), pane `%2` (index 0), pane shell PID 1164899 on `/dev/pts/9`, and foreground Codex PID 1169495. The pane displayed an idle composer with no work or approval indicator, its recorded reset time had passed, and no job for the target was queued.

| Time | Observation |
| --- | --- |
| 17:04:13 | From `/tmp` and outside tmux, the installed interactive CLI scheduled exactly one `continue` as job 18, due 17:06. The job was verified in `atq`. |
| 17:06:00 | The atd journal recorded job launch. The queue showed the job running. The delivery log recorded scheduler start, target verification, and paste. The pane showed the composer change. |
| 17:06:02 | The utility sent one Enter. The job left the queue, the pane displayed active work, and Codex recorded a new turn and exactly one user message equal to `continue`. |
| 17:06:06 onward | Codex recorded new tool calls, including activity related to Guardian. No new usage-limit rejection was observed. The original foreground Codex process remained alive and was left running. |

The final job qualified the installed CLI, the real atd scheduler, and prompt submission and resumption in the existing agent. No manual input or additional messages were sent to `nut-guardian`. The two disposable tmux servers were closed after testing.

## Troubleshooting

1. Run `agent-timer check`, `agent-timer list`, `atq`, and `agent-timer history`. A scheduler ID confirms acceptance. An absent ID in `atq` is not evidence of delivery.
2. Check `journalctl -u atd --since 'YYYY-MM-DD HH:MM'` for the scheduler session, and look for scheduler mail if the log is missing or stops at launch.
3. Read the matching JSON and log in `${XDG_STATE_HOME:-$HOME/.local/state}/agent-timer/` locally. Use the recorded socket and pane ID with `tmux -u -S <socket> display-message -p -t <pane> '#{pane_id} #{pane_pid} #{pane_in_mode} #{pane_input_off}'`. Check the process with `ps -o pid,ppid,pgid,tpgid,comm -p <pid>`. Avoid publishing job metadata or pasted text.
4. Inspect the agent UI or its locally recorded events for the prompt and a new turn. A successful tmux write is not an application acknowledgement. Check for a pending draft or an existing turn before trying again.

Codex and Claude Code lack a shared stable application-level acknowledgement interface for terminal keystrokes. Pane text can be a draft, echo, historical output, a menu, or a usage-limit notice. Version-specific rollout or pane evidence is appropriate for qualification, while the utility reports only what it can establish from tmux. The two-second delay and single Enter were verified with the installed agent versions. There is no portable promise that future versions or busy prompts will behave identically.

The follow-up qualification for agents that are busy when a job runs is in `ACTIVE_AGENT_QUALIFICATION.md` (December 7, 2026). It replaces the statement above that busy prompts were untested, for Claude Code 2.1.337 and Codex 0.174.0.

The programmatic interface, immediate delivery, Codex queue and steer modes, and the input-box safety check are qualified in `PROGRAMMATIC_CLI_QUALIFICATION.md` (December 8, 2026).
