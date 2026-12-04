#!/usr/bin/env python3
"""Schedule one-time messages to foreground Codex/Claude CLI processes in tmux.
Linux, Python 3.8+, tmux, at, procps, systemd (for automatic dependency setup).
"""
import argparse
from contextlib import contextmanager
import datetime as dt
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess as sp
import sys
import time
import uuid

STATE = (Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'agent-timer').resolve()
SCRIPT = Path(__file__).resolve()
AGENTS = {'codex': 'Codex', 'claude': 'Claude', 'claude-code': 'Claude'}


class TimerError(Exception):
    pass


def run(args, *, check=True, input=None, env=None, cwd=None):
    try:
        p = sp.run([str(a) for a in args], input=input, encoding='utf-8',
                   stdout=sp.PIPE, stderr=sp.PIPE, env=env, cwd=cwd)
    except OSError as e:
        raise TimerError(str(e)) from e
    if check and p.returncode:
        raise TimerError(p.stderr.strip() or p.stdout.strip() or f'{args[0]} exited {p.returncode}')
    return p


def ask(prompt, default=False):
    while True:
        s = input(prompt + (' [Y/n]: ' if default else ' [y/N]: ')).strip().lower()
        if not s:
            return default
        if s in ('y', 'yes', 'n', 'no'):
            return s in ('y', 'yes')
        print('Enter yes or no.')


def admin(args):
    if os.geteuid() != 0:
        if not shutil.which('sudo'):
            raise TimerError('sudo is unavailable; run the dependency setup as an administrator.')
        args = ['sudo'] + args
    if sp.run(args).returncode:
        raise TimerError('Administrator command failed: ' + shlex.join(args))


def dependencies():
    missing = []
    for package, commands in [('at', ('at', 'atq', 'atrm')), ('tmux', ('tmux',)), ('procps', ('ps',))]:
        if not all(shutil.which(c) for c in commands):
            missing.append(package)
    if missing:
        print('Missing packages: ' + ', '.join(missing))
        if not shutil.which('apt-get'):
            raise TimerError('Install these packages using your distribution package manager.')
        if not ask('Install missing packages using apt-get?'):
            raise TimerError('Required dependencies are missing.')
        admin(['apt-get', 'install', '-y'] + missing)
        if not all(shutil.which(c) for c in ('at', 'atq', 'atrm', 'tmux', 'ps')):
            raise TimerError('Dependency installation did not provide all required commands.')
    print('[OK] Required commands are installed')
    if not shutil.which('systemctl'):
        raise TimerError('systemctl unavailable; start and enable atd manually on this system.')
    active = run(['systemctl', 'is-active', 'atd.service'], check=False).stdout.strip() == 'active'
    enabled = run(['systemctl', 'is-enabled', 'atd.service'], check=False).stdout.strip() == 'enabled'
    if not (active and enabled):
        print(f'atd.service: {"active" if active else "inactive"}, {"enabled" if enabled else "not enabled"}')
        if ask('Enable atd at boot and start it now?', default=True):
            admin(['systemctl', 'enable', '--now', 'atd.service'])
        elif not active:
            raise TimerError('atd must be running to execute scheduled jobs.')
        else:
            print('[WARNING] atd will not necessarily start after a reboot.')
    if run(['systemctl', 'is-active', 'atd.service'], check=False).stdout.strip() != 'active':
        raise TimerError('atd.service is not active.')
    print('[OK] atd.service is active')
    if run(['systemctl', 'is-enabled', 'atd.service'], check=False).stdout.strip() == 'enabled':
        print('[OK] atd.service is enabled at boot')
    else:
        print('[WARNING] atd.service is not enabled at boot')
    queue()
    print('[OK] Scheduler queue is accessible')


def queue():
    p = run(['atq'], env={**os.environ, 'LC_ALL': 'C'})
    return {line.split()[0]: line for line in p.stdout.splitlines()
            if line.split() and line.split()[0].isdigit()}


def stamp(epoch):
    return dt.datetime.fromtimestamp(epoch).astimezone().strftime('%A, %B %d, %Y, %I:%M %p %Z')


def wall_epoch(day, clock):
    naive = dt.datetime.combine(day, clock)
    candidates = set()
    for dst in (-1, 0, 1):
        try:
            epoch = time.mktime((*naive.timetuple()[:8], dst))
            if dt.datetime.fromtimestamp(epoch) == naive:
                candidates.add(epoch)
        except (OverflowError, ValueError, OSError):
            pass
    if not candidates:
        raise ValueError('That local time does not exist (possibly a daylight-saving transition).')
    if len(candidates) > 1:
        raise ValueError('That local time is ambiguous due to daylight saving; choose another time.')
    return candidates.pop()


def parse_time(value, now=None, confirm_past=None):
    now = time.time() if now is None else now
    today = dt.datetime.fromtimestamp(now).date()
    s = ' '.join(value.lower().strip().split())
    relative = re.fullmatch(r'(?:in\s+)?(\d+)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours)', s)
    if relative:
        count = int(relative[1])
        if not count:
            raise ValueError('Delay must be positive.')
        epoch = math.ceil((now + count * (3600 if relative[2].startswith('h') else 60)) / 60) * 60
        # at accepts local wall time, so refuse an ambiguous scheduled minute.
        local = dt.datetime.fromtimestamp(epoch)
        wall_epoch(local.date(), local.time())
        return epoch
    day = today
    explicit = False
    if s.startswith(('today ', 'tomorrow ')):
        prefix, s = s.split(' ', 1)
        day += dt.timedelta(days=int(prefix == 'tomorrow'))
        explicit = True
    else:
        dated = re.fullmatch(r'(\d{4}-\d{2}-\d{2})[ t](.+)', s)
        if dated:
            day = dt.date.fromisoformat(dated[1])
            s = dated[2]
            explicit = True
    match = re.fullmatch(r'(\d{1,2})(?::(\d{2}))?\s*(am|pm)?', s)
    if not match or (match[2] is None and match[3] is None):
        raise ValueError('Use 10:06 PM, 22:06, tomorrow 8 AM, in 30 minutes, or YYYY-MM-DD HH:MM.')
    hour, minute = int(match[1]), int(match[2] or 0)
    if match[3]:
        if not 1 <= hour <= 12:
            raise ValueError('AM/PM hours must be 1 through 12.')
        hour = hour % 12 + (12 if match[3] == 'pm' else 0)
    clock = dt.time(hour, minute)
    epoch = wall_epoch(day, clock)
    if epoch <= now and not explicit and confirm_past and confirm_past():
        epoch = wall_epoch(day + dt.timedelta(days=1), clock)
    if epoch <= now:
        raise ValueError('Execution time must be in the future.')
    return epoch


def start_ticks(pid):
    try:
        raw = Path(f'/proc/{pid}/stat').read_text()
        return raw[raw.rfind(')') + 2:].split()[19]
    except (OSError, IndexError):
        return None


def boot_id():
    return Path('/proc/sys/kernel/random/boot_id').read_text().strip()


def process_snapshot():
    rows = {}
    for line in run(['ps', '-eo', 'pid=,ppid=,pgid=,tpgid=,comm=']).stdout.splitlines():
        parts = line.split(maxsplit=4)
        if len(parts) == 5:
            pid, parent, group, fg = map(int, parts[:4])
            rows[pid] = (parent, group, fg, parts[4])
    return rows


def agent_name(pid, comm):
    if comm.lower() in AGENTS:
        return AGENTS[comm.lower()]
    try:
        argv = Path(f'/proc/{pid}/cmdline').read_bytes().decode(errors='replace').split('\0')
        first = Path(argv[0]).name.lower()
        if first in AGENTS:
            return AGENTS[first]
        if first in ('node', 'nodejs', 'bun') and len(argv) > 1:
            path = argv[1].lower()
            name = Path(path).name
            if name in ('codex', 'codex.js') or '/@openai/codex/' in path:
                return 'Codex'
            if name in ('claude', 'claude.js', 'claude-code') or '/@anthropic-ai/claude-code/' in path:
                return 'Claude'
    except (OSError, IndexError):
        pass
    return None


def find_agents(root, rows):
    children = {}
    for pid, (parent, *_rest) in rows.items():
        children.setdefault(parent, []).append(pid)
    todo, found, seen = [(root, 0)], [], set()
    while todo:
        pid, depth = todo.pop()
        if pid in seen or pid not in rows:
            continue
        seen.add(pid)
        _, group, fg, comm = rows[pid]
        if group == fg and fg > 0:
            name = agent_name(pid, comm)
            ticks = start_ticks(pid) if name else None
            if name and ticks is not None:
                found.append((depth, pid, name, ticks))
        todo.extend((child, depth + 1) for child in children.get(pid, []))
    # Prefer the deepest recognizable foreground process (often the native CLI).
    return sorted(found, reverse=True)


FORMAT = ('#{session_name}\t#{window_index}\t#{pane_index}\t#{pane_id}\t#{pane_pid}\t#{pid}\t'
          '#{pane_dead}\t#{pane_in_mode}\t#{pane_input_off}\t#{socket_path}')


def tmux_cmd(socket=None):
    # Without -u, a C-locale tmux client turns tab delimiters into underscores.
    return ['tmux', '-u'] + (['-S', socket] if socket else [])


def parse_pane(line):
    try:
        session, window, index, pane, pid, server, dead, mode, input_off, socket = line.split('\t', 9)
        if any(flag not in ('0', '1') for flag in (dead, mode, input_off)):
            raise ValueError('invalid pane flags')
        return dict(target=f'{session}:{window}.{index}', pane=pane, pane_pid=int(pid),
                    server_pid=int(server), socket=socket, accepts_input=(dead == mode == input_off == '0'))
    except ValueError as e:
        raise TimerError('Could not parse tmux pane identity and input state.') from e


def pane_list():
    p = run(tmux_cmd() + ['list-panes', '-a', '-F', FORMAT], check=False)
    if p.returncode:
        raise TimerError('Cannot list tmux panes: ' + (p.stderr.strip() or 'no tmux server running'))
    rows = process_snapshot()
    panes = []
    for line in p.stdout.splitlines():
        pane = parse_pane(line)
        if not pane.pop('accepts_input'):
            continue
        matches = find_agents(pane['pane_pid'], rows)
        if not matches:
            continue
        if len({m[2] for m in matches}) != 1:
            print(f'[WARNING] Skipping {pane["target"]}: multiple agent types detected.')
            continue
        _, pid, name, ticks = matches[0]
        server_ticks = start_ticks(pane['server_pid'])
        pane_ticks = start_ticks(pane['pane_pid'])
        if not server_ticks or not pane_ticks:
            continue
        pane.update(agent=name, agent_pid=pid, agent_ticks=ticks, server_ticks=server_ticks,
                    pane_ticks=pane_ticks, boot_id=boot_id())
        panes.append(pane)
    return panes


def verify_target(job):
    if boot_id() != job['boot_id'] or start_ticks(job['server_pid']) != job['server_ticks']:
        raise TimerError('Original tmux server is no longer running (or the host rebooted).')
    p = run(tmux_cmd(job['socket']) + ['display-message', '-p', '-t', job['pane'], FORMAT], check=False)
    if p.returncode or not p.stdout.strip():
        raise TimerError('Original tmux pane no longer exists.')
    pane = parse_pane(p.stdout.rstrip('\n'))
    for field in ('pane', 'pane_pid', 'server_pid', 'socket'):
        if pane[field] != job[field]:
            raise TimerError('Original tmux pane identity changed.')
    if start_ticks(job['pane_pid']) != job['pane_ticks']:
        raise TimerError('Original pane process exited or changed.')
    if not pane['accepts_input']:
        raise TimerError('Original pane is dead, in a tmux mode, or has input disabled.')
    matches = find_agents(job['pane_pid'], process_snapshot())
    if not any(pid == job['agent_pid'] and name == job['agent'] and ticks == job['agent_ticks']
               for _, pid, name, ticks in matches):
        raise TimerError('Original agent is no longer running in the foreground of the pane.')


def state_init():
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if STATE.stat().st_uid != os.getuid():
        raise TimerError('State directory is not owned by the current user.')
    STATE.chmod(0o700)


def save(path, data):
    temp = path.with_suffix('.tmp')
    with temp.open('w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write('\n')
    temp.chmod(0o600)
    temp.replace(path)


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def read_message():
    s = input('Message [continue; /multi for multiline]: ')
    if s == '/multi':
        print('Enter message; finish with a line containing only /end:')
        lines = []
        while True:
            line = input()
            if line == '/end':
                break
            lines.append(line)
        s = '\n'.join(lines)
    elif not s:
        s = 'continue'
    if not s.strip() or any(ord(c) < 32 and c not in '\n\t' or ord(c) == 127 for c in s):
        raise TimerError('Message is empty or contains unsupported control characters.')
    return s


def schedule(max_late):
    dependencies()
    panes = pane_list()
    if not panes:
        raise TimerError('No foreground Codex or Claude processes found in this tmux server.')
    print('\nAvailable agent panes:')
    for i, p in enumerate(panes, 1):
        print(f'  {i}. {p["target"]:<25} {p["agent"]} ({p["pane"]})')
    while True:
        selection = input('Select pane (number or exact target): ').strip()
        selected = next((p for i, p in enumerate(panes, 1)
                         if selection in (str(i), p['target'], p['pane'])), None)
        if selected:
            break
        print('Invalid selection. Choose a listed pane.')
    print('\nCurrent host time: ' + stamp(time.time()))
    print('Examples: 10:06 PM | 22:06 | tomorrow 8 AM | in 30 minutes | 2026-12-03 14:30')
    while True:
        try:
            epoch = parse_time(input('Send time: '), confirm_past=lambda: ask('That time has passed. Use tomorrow?'))
            break
        except (ValueError, OverflowError, OSError) as e:
            print('Invalid time: ' + str(e))
    message = read_message()
    print(f'\nTarget:    {selected["target"]} ({selected["agent"]}, {selected["pane"]})')
    print('Execution: ' + stamp(epoch))
    print('Lateness:  ' + (f'abort if more than {max_late} minutes late' if max_late else 'no expiration'))
    print('Message:\n' + message)
    print('Note: the agent should be waiting at an empty input prompt when the job runs.')
    if not ask('Schedule this message?', default=True):
        print('Cancelled; no job created.')
        return
    verify_target(selected)
    print('[OK] Original pane and foreground agent verified')
    if epoch <= time.time():
        raise TimerError('The selected time has passed. Schedule again.')
    print('[OK] Execution time is valid')
    state_init()
    token = uuid.uuid4().hex
    path = STATE / (token + '.json')
    log = STATE / (token + '.log')
    job = dict(selected, token=token, epoch=epoch, max_late=max_late, message=message,
               created=time.time(), job_id=None)
    save(path, job)
    command = (
        'umask 077\n'
        'exec >> ' + shlex.quote(str(log)) + ' 2>&1\n'
        'printf "%s SCHEDULER_STARTED\\n" "$(date -Is)"\n'
        'exec ' + shlex.join([sys.executable, str(SCRIPT), '_deliver', str(path)]) + '\n'
    )
    timestamp = dt.datetime.fromtimestamp(epoch).strftime('%Y%m%d%H%M')
    # at saves its environment in the job. Pass only what scheduling and delivery need.
    env = {'HOME': str(Path.home()), 'LC_ALL': 'C',
           'PATH': os.pathsep.join(os.path.abspath(part) for part in os.get_exec_path())}
    if 'TZ' in os.environ:
        env['TZ'] = os.environ['TZ']
    result = run(['at', '-t', timestamp], check=False, input=command, env=env, cwd=Path.home())
    combined = result.stdout + '\n' + result.stderr
    match = re.search(r'\bjob\s+(\d+)\s+at\b', combined)
    if result.returncode or not match:
        # Retain metadata: a job may have been created even if output was unexpected.
        raise TimerError('Could not confirm at job creation; inspect atq before retrying.\n' + combined.strip())
    job['job_id'] = match[1]
    save(path, job)
    print(f'[OK] Job {job["job_id"]} successfully created')
    if job['job_id'] not in queue():
        print('[WARNING] Job is no longer in the queue; it may have already run. Check history.')
    else:
        print('[OK] Job verified in scheduler queue')
    print('Log: ' + str(log))


def log_status(text):
    print(dt.datetime.now().astimezone().isoformat(timespec='seconds') + ' ' + text, flush=True)


@contextmanager
def log_failure(status, step):
    try:
        yield
    except TimerError as e:
        log_status(f'{status}: {step}: {e}')
        raise


def deliver(path):
    log_status('DELIVERY_STARTED')
    job = load(path)
    if job.get('cancelled'):
        raise TimerError('Job was cancelled.')
    now = time.time()
    if now < job['epoch'] - 2:
        raise TimerError('Refusing to execute before scheduled time.')
    if job['max_late'] and now > job['epoch'] + job['max_late'] * 60:
        raise TimerError('Job exceeded its maximum lateness.')
    lock_path = path.parent / f'pane-{int(job["server_pid"])}-{int(job["pane"][1:])}.lock'
    # Keep the inode so concurrent jobs always lock the same file.
    with lock_path.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise TimerError('Another Agent Timer job is delivering to this pane.') from e
        deliver_to_pane(job)


def deliver_to_pane(job):
    with log_failure('TARGET_VERIFICATION_FAILED', 'initial check'):
        verify_target(job)
    log_status(f'TARGET_VERIFIED: {job["target"]} {job["agent"]} PID {job["agent_pid"]}')
    base = tmux_cmd(job['socket'])
    # Pass the message over stdin, never through the shell or tmux command parser.
    buffer = 'agent-timer-' + job['token']
    with log_failure('INJECTION_FAILED', 'load tmux buffer'):
        run(base + ['load-buffer', '-b', buffer, '-'], input=job['message'])
    try:
        with log_failure('TARGET_VERIFICATION_FAILED', 'before paste'):
            verify_target(job)
        with log_failure('INJECTION_FAILED', 'paste tmux buffer'):
            run(base + ['paste-buffer', '-p', '-r', '-b', buffer, '-t', job['pane']])
        log_status('MESSAGE_INJECTED: tmux accepted the paste request.')
    finally:
        cleanup = run(base + ['delete-buffer', '-b', buffer], check=False)
        if cleanup.returncode:
            log_status('BUFFER_CLEANUP_FAILED: ' + cleanup.stderr.strip())
    time.sleep(2)
    with log_failure('TARGET_VERIFICATION_FAILED', 'before Enter'):
        verify_target(job)
    log_status('SUBMISSION_ATTEMPTED: sending one Enter.')
    with log_failure('SUBMISSION_FAILED', 'send Enter'):
        run(base + ['send-keys', '-t', job['pane'], 'Enter'])
    log_status('SUBMISSION_UNVERIFIED: tmux accepted Enter; application confirmation unavailable.')


def records():
    found = []
    for path in STATE.glob('*.json'):
        try:
            found.append((path, load(path)))
        except (OSError, ValueError) as e:
            print(f'[WARNING] Cannot read {path}: {e}', file=sys.stderr)
    return sorted(found, key=lambda item: item[1]['created'], reverse=True)


def list_jobs():
    queued = queue()
    owned = [(p, j) for p, j in records() if j.get('job_id') in queued and not j.get('cancelled')]
    if not owned:
        print('No queued agent-timer jobs.')
    for _, job in owned:
        preview = job['message'].splitlines()[0][:70]
        print(f'{job["job_id"]:>5}  {stamp(job["epoch"])}  {job["target"]} ({job["agent"]})  {preview}')
    known = {j['job_id'] for _, j in owned}
    other = [line for jid, line in queued.items() if jid not in known]
    if other:
        print('\nOther at jobs (not managed by agent-timer):')
        print('\n'.join(other))


def cancel(job_id):
    state_init()
    if job_id not in queue():
        raise TimerError('Job is not in the at queue.')
    for path, job in records():
        if job.get('job_id') == job_id and not job.get('cancelled'):
            if not ask(f'Cancel job {job_id} for {job["target"]} at {stamp(job["epoch"])}?'):
                return
            run(['atrm', job_id])
            if job_id in queue():
                raise TimerError('Job is still queued after atrm.')
            job['cancelled'] = time.time()
            save(path, job)
            print(f'[OK] Job {job_id} is no longer queued (already-running jobs cannot be recalled).')
            return
    raise TimerError('Job is not managed by agent-timer; use atrm directly if intended.')


def history():
    found = records()
    if not found:
        print('No agent-timer history.')
    for path, job in found:
        print(f'\nJob {job.get("job_id") or "unconfirmed"} | {stamp(job["epoch"])} | {job["target"]} ({job["agent"]})')
        if job.get('job_id'):
            print(f'SCHEDULED: at accepted job {job["job_id"]}.')
        log = path.with_suffix('.log')
        if log.exists():
            print(log.read_text(errors='replace').rstrip())
        elif job.get('cancelled'):
            print('CANCELLED')
        else:
            print('No execution log yet (queued, removed externally, or not started).')


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--max-late', type=int, default=15, metavar='MINUTES',
                        help='abort if execution is more than this many minutes late (default 15; 0 disables)')
    parser.add_argument('command', nargs='?', default='schedule', choices=['schedule', 'check', 'list', 'cancel', 'history', '_deliver'])
    parser.add_argument('argument', nargs='?')
    args = parser.parse_args()
    if args.max_late < 0:
        parser.error('--max-late must be nonnegative')
    if args.command in ('cancel', '_deliver') and not args.argument:
        parser.error(f'{args.command} requires an argument')
    if args.command not in ('cancel', '_deliver') and args.argument is not None:
        parser.error('Unexpected argument')
    try:
        if args.command == 'schedule':
            schedule(args.max_late)
        elif args.command == 'check':
            dependencies()
        elif args.command == 'list':
            list_jobs()
        elif args.command == 'cancel':
            cancel(args.argument)
        elif args.command == 'history':
            history()
        elif args.command == '_deliver':
            deliver(Path(args.argument))
    except (TimerError, OSError, ValueError, KeyError, TypeError, KeyboardInterrupt, EOFError) as e:
        if args.command == '_deliver':
            status = 'ABORTED' if isinstance(e, (TimerError, KeyboardInterrupt)) else 'EXECUTION_FAILED'
            log_status(f'{status}: {e}')
        else:
            print('\n[ERROR] ' + (str(e) or 'Cancelled.'), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
