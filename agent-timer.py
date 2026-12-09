#!/usr/bin/env python3
"""Send or schedule messages to foreground Codex and Claude Code CLI sessions in tmux.

Run without arguments for the interactive interface. Subcommands provide a
noninteractive interface for scripts and agents; add --json for structured output.
Linux, Python 3.8+, tmux and procps; scheduling also needs at/atd.
"""
import argparse
from contextlib import contextmanager
import datetime as dt
import fcntl
import hashlib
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
METADATA_VERSION = 2
MAX_MESSAGE_BYTES = 65536
# Delivery modes and the single key each one sends after the paste.
MODE_KEYS = {'queue': 'Tab', 'steer': 'Enter', 'enter': 'Enter'}
AGENT_MODES = {'Codex': ('queue', 'steer'), 'Claude': ('enter',)}
MODE_HELP = {
    'queue': 'wait for the current turn to finish (submits immediately when idle)',
    'steer': 'join the running turn; can interrupt and discard a reply being written',
    'enter': 'press Enter (Claude Code queues it while busy)',
}
PROMPT_GLYPHS = {'Codex': ('›',), 'Claude': ('❯', '>')}
EXIT = {'failed': 1, 'usage': 2, 'target': 3, 'unsafe_state': 4, 'busy': 5, 'scheduler': 6}


class TimerError(Exception):
    def __init__(self, message, code='failed', stage=None):
        super().__init__(message)
        self.code = code
        self.stage = stage


def run(args, *, check=True, input=None, env=None, cwd=None, code='failed'):
    try:
        p = sp.run([str(a) for a in args], input=input, encoding='utf-8', errors='replace',
                   stdout=sp.PIPE, stderr=sp.PIPE, env=env, cwd=cwd)
    except OSError as e:
        raise TimerError(str(e), code) from e
    if check and p.returncode:
        raise TimerError(p.stderr.strip() or p.stdout.strip() or f'{args[0]} exited {p.returncode}', code)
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


def dependencies(require_scheduler=True):
    """Interactive setup. Returns True when scheduling is available.

    tmux and ps are always required. Without require_scheduler, a missing or
    stopped scheduler is reported but immediate delivery remains available.
    """
    missing = []
    for package, commands in [('at', ('at', 'atq', 'atrm')), ('tmux', ('tmux',)), ('procps', ('ps',))]:
        if not all(shutil.which(c) for c in commands):
            missing.append(package)
    if missing:
        print('Missing packages: ' + ', '.join(missing))
        if shutil.which('apt-get') and ask('Install missing packages using apt-get?'):
            admin(['apt-get', 'install', '-y'] + missing)
    if not all(shutil.which(c) for c in ('tmux', 'ps')):
        raise TimerError('tmux and ps are required; install the tmux and procps packages.')
    if not all(shutil.which(c) for c in ('at', 'atq', 'atrm')):
        if require_scheduler:
            raise TimerError('The at package is required for scheduling.', 'scheduler')
        print('[WARNING] at is not installed: scheduling is unavailable; "now" still works.')
        return False
    print('[OK] Required commands are installed')
    try:
        if not shutil.which('systemctl'):
            raise TimerError('systemctl unavailable; start and enable atd manually on this system.', 'scheduler')
        active = run(['systemctl', 'is-active', 'atd.service'], check=False).stdout.strip() == 'active'
        enabled = run(['systemctl', 'is-enabled', 'atd.service'], check=False).stdout.strip() == 'enabled'
        if not (active and enabled):
            print(f'atd.service: {"active" if active else "inactive"}, {"enabled" if enabled else "not enabled"}')
            if ask('Enable atd at boot and start it now?', default=True):
                admin(['systemctl', 'enable', '--now', 'atd.service'])
            elif not active:
                raise TimerError('atd must be running to execute scheduled jobs.', 'scheduler')
            else:
                print('[WARNING] atd will not necessarily start after a reboot.')
        if run(['systemctl', 'is-active', 'atd.service'], check=False).stdout.strip() != 'active':
            raise TimerError('atd.service is not active.', 'scheduler')
        print('[OK] atd.service is active')
        if run(['systemctl', 'is-enabled', 'atd.service'], check=False).stdout.strip() == 'enabled':
            print('[OK] atd.service is enabled at boot')
        else:
            print('[WARNING] atd.service is not enabled at boot')
        queue()
        print('[OK] Scheduler queue is accessible')
    except TimerError as e:
        if require_scheduler:
            raise
        print(f'[WARNING] {e} Scheduling is unavailable; "now" still works.')
        return False
    return True


def queue():
    if not shutil.which('atq'):
        raise TimerError('atq is not installed; the scheduler is unavailable.', 'scheduler')
    p = run(['atq'], env=dict(os.environ, LC_ALL='C'), code='scheduler')
    return {line.split()[0]: line for line in p.stdout.splitlines()
            if line.split() and line.split()[0].isdigit()}


def stamp(epoch):
    return dt.datetime.fromtimestamp(epoch).astimezone().strftime('%A, %B %d, %Y, %I:%M %p %Z')


def iso(epoch):
    return None if epoch is None else dt.datetime.fromtimestamp(epoch).astimezone().isoformat(timespec='seconds')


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
        raise ValueError('Execution time must be in the future (prefix "tomorrow" for a time that has passed today).')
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
        raise TimerError('Could not parse tmux pane identity and input state.', 'target') from e


def pane_list(socket=None, warn=None):
    """Return recognized agent panes. warn receives skipped-pane explanations."""
    if not shutil.which('tmux'):
        raise TimerError('tmux is not installed.', 'target')
    p = run(tmux_cmd(socket) + ['list-panes', '-a', '-F', FORMAT], check=False)
    if p.returncode:
        raise TimerError('Cannot list tmux panes: ' + (p.stderr.strip() or 'no tmux server running'), 'target')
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
            if warn:
                warn(f'Skipping {pane["target"]}: multiple agent types detected.')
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


def resolve_target(spec, socket=None):
    """Resolve an exact session:window.pane or %pane-id to one verified agent pane."""
    spec = (spec or '').strip()
    if not re.fullmatch(r'%\d+|.+:\d+\.\d+', spec):
        raise TimerError('Target must be an exact tmux pane: SESSION:WINDOW.PANE (for example pumping:0.0) '
                         'or a pane ID such as %5. Run "agent-timer agents" to list targets.', 'usage')
    matches = [p for p in pane_list(socket) if spec in (p['target'], p['pane'])]
    if len(matches) > 1:
        raise TimerError(f'Target {spec} is ambiguous; use the pane ID.', 'target')
    if not matches:
        listed = run(tmux_cmd(socket) + ['list-panes', '-a', '-F',
                                         '#{session_name}:#{window_index}.#{pane_index}\t#{pane_id}'], check=False)
        if any(spec in line.split('\t') for line in listed.stdout.splitlines()):
            raise TimerError(f'Pane {spec} has no recognized Codex or Claude foreground process, or is in a '
                             'tmux mode, dead, or has input disabled.', 'target')
        raise TimerError(f'No tmux pane matches {spec}.', 'target')
    return matches[0]


def verify_target(job):
    try:
        if boot_id() != job['boot_id'] or start_ticks(job['server_pid']) != job['server_ticks']:
            raise TimerError('Original tmux server is no longer running (or the host rebooted).', 'target')
        p = run(tmux_cmd(job['socket']) + ['display-message', '-p', '-t', job['pane'], FORMAT], check=False)
        if p.returncode or not p.stdout.strip():
            raise TimerError('Original tmux pane no longer exists.', 'target')
        pane = parse_pane(p.stdout.rstrip('\n'))
        for field in ('pane', 'pane_pid', 'server_pid', 'socket'):
            if pane[field] != job[field]:
                raise TimerError('Original tmux pane identity changed.', 'target')
        if start_ticks(job['pane_pid']) != job['pane_ticks']:
            raise TimerError('Original pane process exited or changed.', 'target')
        if not pane['accepts_input']:
            raise TimerError('Original pane is dead, in a tmux mode, or has input disabled.', 'target')
        matches = find_agents(job['pane_pid'], process_snapshot())
        if not any(pid == job['agent_pid'] and name == job['agent'] and ticks == job['agent_ticks']
                   for _, pid, name, ticks in matches):
            raise TimerError('Original agent is no longer running in the foreground of the pane.', 'target')
    except TimerError as e:
        if e.code == 'failed':
            e.code = 'target'
        raise


SGR = re.compile(r'\x1b\[([0-9;:]*)m')
OTHER_ESCAPE = re.compile(r'\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])')
MAX_INPUT_ROWS = 1000  # bounded in practice by the screen height


class Cell:
    __slots__ = ('ch', 'dim', 'reverse', 'bg')

    def __init__(self, ch, dim, reverse, bg):
        self.ch, self.dim, self.reverse, self.bg = ch, dim, reverse, bg


class Row:
    """One captured screen row: its cells and the background in effect where it ends."""

    def __init__(self, cells, end_bg):
        self.cells, self.end_bg = cells, end_bg
        self.text = ''.join(c.ch for c in cells)

    def blank(self):
        return not self.text.strip()


def _apply_sgr(params, state):
    """Update state (dim, reverse, bg) from one SGR parameter string.

    Extended colour parameters (38/48/58;5;n and ;2;r;g;b, or their colon forms)
    are consumed whole so that their numbers are never read as attributes.
    """
    if ':' in params and ';' not in params:
        head = params.split(':')
        if head[0] == '48':
            state['bg'] = 'x' + ':'.join(head[1:])
        return
    codes = params.split(';') if params else ['0']
    i = 0
    while i < len(codes):
        c = codes[i].split(':')[0]
        if c in ('38', '48', '58') and ':' not in codes[i]:
            kind = codes[i + 1] if i + 1 < len(codes) else ''
            width = 3 if kind == '5' else 5 if kind == '2' else 2
            if c == '48':
                state['bg'] = 'x' + ';'.join(codes[i + 1:i + width])
            i += width
            continue
        if c == '48':
            state['bg'] = 'x' + codes[i]
        elif c in ('', '0'):
            state.update(dim=False, reverse=False, bg=None)
        elif c == '2':
            state['dim'] = True
        elif c == '22':
            state['dim'] = False
        elif c == '7':
            state['reverse'] = True
        elif c == '27':
            state['reverse'] = False
        elif c == '49':
            state['bg'] = None
        elif c.isdigit() and (40 <= int(c) <= 47 or 100 <= int(c) <= 107):
            state['bg'] = c
        i += 1


def parse_screen(screen):
    """Parse tmux capture-pane -e output into Rows.

    tmux emits only attribute changes, so attributes carry over from one row to
    the next; the state is tracked across the whole capture.
    """
    state = {'dim': False, 'reverse': False, 'bg': None}
    rows = []
    for line in screen.split('\n'):
        line = OTHER_ESCAPE.sub(lambda m: m.group(0) if SGR.fullmatch(m.group(0)) else '', line)
        cells, pos = [], 0
        for m in SGR.finditer(line):
            cells.extend(Cell(ch, state['dim'], state['reverse'], state['bg']) for ch in line[pos:m.start()])
            _apply_sgr(m.group(1), state)
            pos = m.end()
        cells.extend(Cell(ch, state['dim'], state['reverse'], state['bg']) for ch in line[pos:])
        rows.append(Row(cells, state['bg']))
    return rows


def is_rule(plain):
    s = plain.strip()
    return len(s) >= 10 and s.startswith('─' * 10)


def _glyph_at(row, agent):
    """Return the prompt glyph that starts row, or None.

    A highlighted (reverse-video) glyph is a selection cursor in a menu, not a prompt.
    """
    stripped = row.text.lstrip(' ')
    glyph = next((g for g in PROMPT_GLYPHS[agent] if stripped.startswith(g)), None)
    if not glyph:
        return None
    start = len(row.text) - len(stripped)
    if any(c.reverse for c in row.cells[start:start + len(glyph) + 1]):
        return None
    return glyph, start


def _is_pad(row, bg):
    """A blank row drawn entirely in background bg (the edge of a band-style input box)."""
    return row.blank() and bg is not None and row.end_bg == bg and all(c.bg == bg for c in row.cells)


def _box_at(rows, g, agent):
    """Return (first_row, last_row, glyph, glyph_column) if an input box starts at row g."""
    found = _glyph_at(rows[g], agent) if g > 0 else None
    if not found:
        return None
    glyph, col = found
    head = rows[g].cells[col:col + len(glyph) + 1]
    bg = head[0].bg if all(c.bg == head[0].bg for c in head) else None
    if is_rule(rows[g - 1].text):
        frame = 'ruled'
    elif _is_pad(rows[g - 1], bg):
        frame = 'band'
    else:
        return None
    # Input rows run from the glyph to the closing rule, or, for a band, to the
    # end of the contiguous shaded rows, whose last row is blank. A band is not
    # closed at its first blank row: blank lines in a draft are drawn the same way.
    for end in range(g, min(len(rows), g + MAX_INPUT_ROWS + 2)):
        row = rows[end]
        if frame == 'band' and (row.end_bg != bg or any(c.bg != bg for c in row.cells)):
            return (g, end - 2, glyph, col) if end - 1 > g and rows[end - 1].blank() else None
        if end > g:
            if frame == 'ruled' and is_rule(row.text):
                return g, end - 1, glyph, col
            if is_rule(row.text) or _glyph_at(row, agent):
                return None
        if any(c.reverse for c in row.cells):
            return None
    return None


def find_input_box(rows, agent, cursor_row):
    """Locate the input box containing cursor_row; return (first_row, last_row, glyph, glyph_column) or None.

    The prompt glyph starts the first input row and continuation rows follow it.
    Two framings are recognized:
      * ruled: a horizontal rule directly above and below the input rows (Claude
        Code, and Codex when the terminal does not report its background colour);
      * band: the input rows share a non-default background, with a blank row of
        that background directly above and as the last shaded row below (Codex when
        the terminal reports its background colour; the shade is derived from it,
        so any colour is accepted).
    Neither depends on the pane size. The framing alone is not enough: Codex also
    draws earlier user messages in its history as shaded bands, and its approval
    and selection dialogs use the same shade. Only the box holding the cursor counts.
    """
    if not 0 <= cursor_row < len(rows):
        return None
    for g in range(cursor_row, max(-1, cursor_row - MAX_INPUT_ROWS), -1):
        box = _box_at(rows, g, agent)
        if box:
            return box if box[1] >= cursor_row else None
    return None


def input_state(screen, agent, cursor):
    """Classify the agent input box: 'empty', 'draft', or 'absent'.

    screen is tmux capture-pane -e output and cursor is (x, y, visible) for the
    same pane. The input box must contain the visible terminal cursor: Codex and
    Claude Code hide it, or keep it elsewhere, while a menu, approval prompt,
    trust dialog or overlay has the keyboard. Placeholder and suggestion text is
    drawn dim; typed or pasted text is not.
    """
    _x, y, visible = cursor
    if not visible:
        return 'absent'
    rows = parse_screen(screen)
    box = find_input_box(rows, agent, y)
    if not box:
        return 'absent'
    first, last, glyph, col = box
    typed = [c for c in rows[first].cells[col + len(glyph):] if not c.dim and not c.ch.isspace()]
    for i in range(first + 1, last + 1):
        typed.extend(c for c in rows[i].cells if not c.dim and not c.ch.isspace())
    return 'draft' if typed else 'empty'


CURSOR_FORMAT = '#{cursor_x} #{cursor_y} #{cursor_flag} #{pane_in_mode}'


def capture_screen(job):
    p = run(tmux_cmd(job['socket']) + ['capture-pane', '-e', '-p', '-t', job['pane']], check=False)
    if p.returncode:
        raise TimerError('Cannot capture the pane screen: ' + p.stderr.strip(), 'target')
    return p.stdout.rstrip('\n')


def pane_cursor(job):
    p = run(tmux_cmd(job['socket']) + ['display-message', '-p', '-t', job['pane'], CURSOR_FORMAT], check=False)
    if p.returncode:
        raise TimerError('Cannot read the pane cursor: ' + p.stderr.strip(), 'target')
    return p.stdout.strip()


def pane_input_state(job):
    """Classify the pane's input box using its screen and terminal cursor.

    The cursor is read before and after the capture; if it moved, or the pane
    is in a tmux mode (copy mode would consume keys), the box is not trusted.
    """
    before = pane_cursor(job)
    screen = capture_screen(job)
    after = pane_cursor(job)
    try:
        x, y, flag, in_mode = (int(v) for v in after.split())
    except ValueError:
        return 'absent'
    if before != after or in_mode:
        return 'absent'
    return input_state(screen, job['agent'], (x, y, bool(flag)))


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


def validate_message(s):
    if not s.strip():
        raise TimerError('Message is empty.', 'usage')
    bad = [c for c in s if (ord(c) < 32 and c not in '\n\t') or ord(c) == 127]
    if bad:
        raise TimerError('Message contains unsupported control characters (only newline and tab are allowed).',
                         'usage')
    if len(s.encode('utf-8')) > MAX_MESSAGE_BYTES:
        raise TimerError(f'Message exceeds {MAX_MESSAGE_BYTES} bytes.', 'usage')
    return s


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
    try:
        return validate_message(s)
    except TimerError as e:
        raise TimerError('Message is empty or contains unsupported control characters.', e.code) from None


def program_message(args):
    """Read exactly one programmatic message source. Never prompts."""
    sources = [name for name, value in (('--message', args.message), ('--message-file', args.message_file),
                                        ('--stdin', args.stdin or None)) if value is not None]
    if not sources:
        raise TimerError('A message is required: use --message TEXT, --message-file PATH, or --stdin '
                         '(use --message continue for the interactive default).', 'usage')
    if len(sources) > 1:
        raise TimerError('Use only one of ' + ', '.join(sources) + '.', 'usage')
    if args.message is not None:
        text = args.message
    else:
        try:
            raw = sys.stdin.buffer.read(MAX_MESSAGE_BYTES + 3) if args.stdin else \
                Path(args.message_file).read_bytes()
        except OSError as e:
            raise TimerError(f'Cannot read message: {e}', 'usage') from e
        try:
            text = raw.decode('utf-8')
        except UnicodeDecodeError as e:
            raise TimerError('Message input is not valid UTF-8.', 'usage') from e
        # Treat CRLF files like LF files, and drop the single final line ending
        # that files and here-documents normally carry.
        text = text.replace('\r\n', '\n')
        if text.endswith('\n'):
            text = text[:-1]
    return validate_message(text)


def choose_mode(agent, requested):
    allowed = AGENT_MODES[agent]
    if requested is None:
        return allowed[0]
    if requested not in allowed:
        if agent == 'Claude':
            raise TimerError('Claude Code supports only its default Enter delivery (it queues messages itself '
                             'while busy); omit --mode or use --mode enter.', 'usage')
        raise TimerError('Codex supports --mode queue (default) or --mode steer.', 'usage')
    return requested


def new_record(selected, message, mode, kind, **extra):
    token = uuid.uuid4().hex
    record = dict(selected, token=token, message=message, mode=mode, kind=kind, version=METADATA_VERSION,
                  created=time.time(), job_id=None,
                  message_sha256=hashlib.sha256(message.encode('utf-8')).hexdigest(),
                  message_chars=len(message))
    record.update(extra)
    return record


def target_info(job):
    return {k: job.get(k) for k in ('target', 'pane', 'socket', 'server_pid', 'pane_pid', 'agent', 'agent_pid')}


def create_job(selected, epoch, message, mode, max_late, screen_check=True, requested=None):
    """Register an at job. Success means at accepted it, not that it was delivered."""
    verify_target(selected)
    if epoch <= time.time():
        raise TimerError('The selected time has passed. Schedule again.', 'usage')
    queue()
    state_init()
    job = new_record(selected, message, mode, 'scheduled', epoch=epoch, max_late=max_late,
                     screen_check=screen_check, requested_time=requested)
    path = STATE / (job['token'] + '.json')
    log = path.with_suffix('.log')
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
        raise TimerError('Could not confirm at job creation; inspect atq before retrying.\n' + combined.strip(),
                         'scheduler')
    job['job_id'] = match[1]
    save(path, job)
    job['_queued'] = job['job_id'] in queue()
    job['_log'] = str(log)
    return job


class Log:
    """Append timestamped delivery stages to a stream and optionally echo them."""

    def __init__(self, stream, echo=None):
        self.stream, self.echo, self.stages = stream, echo, []

    def __call__(self, text):
        line = dt.datetime.now().astimezone().isoformat(timespec='seconds') + ' ' + text
        self.stages.append(line)
        self.stream.write(line + '\n')
        self.stream.flush()
        if self.echo:
            self.echo.write(line + '\n')
            self.echo.flush()


def log_status(text):
    print(dt.datetime.now().astimezone().isoformat(timespec='seconds') + ' ' + text, flush=True)


@contextmanager
def log_failure(log, status, step):
    try:
        yield
    except TimerError as e:
        log(f'{status}: {step}: {e}')
        if e.stage is None:
            e.stage = status
        raise


@contextmanager
def pane_lock(job, directory=None):
    if directory is None:
        state_init()
        directory = STATE
    lock_path = directory / f'pane-{int(job["server_pid"])}-{int(job["pane"][1:])}.lock'
    # Keep the inode so concurrent deliveries always lock the same file.
    with lock_path.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise TimerError('Another Agent Timer delivery is in progress for this pane.', 'busy',
                             'ABORTED') from e
        yield


def deliver(path, log=None):
    """Scheduled entry point (atd)."""
    log = log or log_status
    log('DELIVERY_STARTED')
    job = load(path)
    if job.get('cancelled'):
        raise TimerError('Job was cancelled.')
    now = time.time()
    if now < job['epoch'] - 2:
        raise TimerError('Refusing to execute before scheduled time.')
    if job['max_late'] and now > job['epoch'] + job['max_late'] * 60:
        raise TimerError('Job exceeded its maximum lateness.')
    with pane_lock(job, path.parent):
        deliver_to_pane(job, log)


def deliver_to_pane(job, log=None):
    """Canonical delivery engine shared by scheduled and immediate deliveries."""
    log = log or log_status
    legacy = 'mode' not in job
    # Jobs written before delivery modes existed keep their original Enter-only sequence.
    mode = 'enter' if legacy else job['mode']
    key = MODE_KEYS[mode]
    check = not legacy and job.get('screen_check', True)
    with log_failure(log, 'TARGET_VERIFICATION_FAILED', 'initial check'):
        verify_target(job)
    log(f'TARGET_VERIFIED: {job["target"]} {job["agent"]} PID {job["agent_pid"]}'
        + ('' if legacy else f' mode {mode}'))
    if check:
        state = pane_input_state(job)
        if state != 'empty':
            reason = ('the input box already contains unsent text' if state == 'draft' else
                      'no agent input box is visible (a menu, dialog, or unrecognized screen may be open)')
            log(f'UNSAFE_INPUT_STATE: before paste: {reason}.')
            raise TimerError(f'Refusing to deliver: {reason}.', 'unsafe_state', 'UNSAFE_INPUT_STATE')
        log('INPUT_READY: empty agent input box visible.')
    base = tmux_cmd(job['socket'])
    # Pass the message over stdin, never through the shell or tmux command parser.
    buffer = 'agent-timer-' + job['token']
    with log_failure(log, 'INJECTION_FAILED', 'load tmux buffer'):
        run(base + ['load-buffer', '-b', buffer, '-'], input=job['message'])
    try:
        with log_failure(log, 'TARGET_VERIFICATION_FAILED', 'before paste'):
            verify_target(job)
        with log_failure(log, 'INJECTION_FAILED', 'paste tmux buffer'):
            run(base + ['paste-buffer', '-p', '-r', '-b', buffer, '-t', job['pane']])
        log('MESSAGE_INJECTED: tmux accepted the paste request.')
    finally:
        cleanup = run(base + ['delete-buffer', '-b', buffer], check=False)
        if cleanup.returncode:
            log('BUFFER_CLEANUP_FAILED: ' + cleanup.stderr.strip())
    time.sleep(2)
    with log_failure(log, 'TARGET_VERIFICATION_FAILED', f'before {key}'):
        verify_target(job)
    if check:
        state = pane_input_state(job)
        if state != 'draft':
            reason = ('the pasted text is not visible in the input box' if state == 'empty' else
                      'the agent input box is no longer visible (a menu or dialog may have opened)')
            log(f'UNSAFE_INPUT_STATE: before submission key: {reason}; no key sent.')
            raise TimerError(f'Refusing to submit: {reason}. Inspect the pane; the text may remain as a draft.',
                             'unsafe_state', 'UNSAFE_INPUT_STATE')
    log(f'SUBMISSION_ATTEMPTED: sending one {key}.')
    with log_failure(log, 'SUBMISSION_FAILED', f'send {key}'):
        run(base + ['send-keys', '-t', job['pane'], key])
    log(f'SUBMISSION_UNVERIFIED: tmux accepted {key}; application confirmation unavailable.')
    return 'SUBMISSION_UNVERIFIED'


def send_now(selected, message, mode, screen_check=True, echo=None):
    """Immediate delivery through the shared engine. No at job or atd is involved."""
    state_init()
    record = new_record(selected, message, mode, 'immediate', epoch=time.time(), max_late=0,
                        screen_check=screen_check)
    record['delivery_id'] = 'now-' + record['token'][:12]
    path = STATE / (record['token'] + '.json')
    # Immediate records keep only a digest of the message, not its text.
    stored = dict(record, message=None)
    save(path, stored)
    with path.with_suffix('.log').open('a', encoding='utf-8') as stream:
        log = Log(stream, echo)
        log(f'IMMEDIATE_DELIVERY_STARTED: {record["delivery_id"]}')
        try:
            with pane_lock(record):
                stage = deliver_to_pane(record, log)
            error = None
        except (TimerError, KeyboardInterrupt) as e:
            log(f'ABORTED: {e}')
            stage, error = getattr(e, 'stage', None) or 'ABORTED', e
        except Exception as e:  # noqa: BLE001 - recorded, then re-raised
            log(f'EXECUTION_FAILED: {e}')
            stage, error = 'EXECUTION_FAILED', e
    stored.update(finished=time.time(), result=stage)
    save(path, stored)
    record.update(result=stage, finished=stored['finished'], _log=str(path.with_suffix('.log')),
                  _stages=log.stages)
    if error:
        if not isinstance(error, TimerError):
            error = TimerError(str(error))
        error.record = record
        raise error
    return record


# --- Records, listing, cancellation, history -------------------------------------------------

def records():
    found = []
    if not STATE.is_dir():
        return found
    for path in STATE.glob('*.json'):
        try:
            found.append((path, load(path)))
        except (OSError, ValueError) as e:
            print(f'[WARNING] Cannot read {path}: {e}', file=sys.stderr)
    return sorted(found, key=lambda item: item[1].get('created', 0), reverse=True)


def job_summary(path, job):
    log = path.with_suffix('.log')
    lines = log.read_text(errors='replace').splitlines() if log.exists() else []
    stages = []
    for line in lines:
        parts = line.split(' ', 1)
        if len(parts) == 2:
            name = parts[1].split(':', 1)[0].split(' ', 1)[0]
            if re.fullmatch(r'[A-Z_]+', name):
                stages.append(dict(time=parts[0], stage=name, detail=parts[1][len(name):].lstrip(': ').strip()))
    kind = job.get('kind', 'scheduled')
    result = job.get('result') or (stages[-1]['stage'] if stages else None) or ('CANCELLED' if job.get('cancelled') else
                                                  'SCHEDULED' if job.get('job_id') else 'UNCONFIRMED')
    return dict(
        id=job.get('delivery_id') or job.get('job_id'), kind=kind, job_id=job.get('job_id'),
        token=job.get('token'), target=target_info(job),
        mode=job.get('mode', 'enter (legacy)' if kind == 'scheduled' and 'mode' not in job else None),
        created=iso(job.get('created')), scheduled_for=iso(job['epoch']) if kind == 'scheduled' else None,
        requested_time=job.get('requested_time'), max_late_minutes=job.get('max_late'),
        cancelled=iso(job['cancelled']) if isinstance(job.get('cancelled'), (int, float)) else
        bool(job.get('cancelled')) or None,
        message_chars=job.get('message_chars', len(job.get('message') or '') or None),
        result=result, stages=stages, log=str(log),
    )


def pending_jobs():
    queued = queue()
    owned = [(p, j) for p, j in records()
             if j.get('job_id') in queued and not j.get('cancelled') and j.get('kind', 'scheduled') == 'scheduled']
    known = {j['job_id'] for _, j in owned}
    return owned, [line for jid, line in queued.items() if jid not in known]


def list_jobs(as_json=False):
    owned, other = pending_jobs()
    if as_json:
        return dict(jobs=[dict(job_id=j['job_id'], target=target_info(j), mode=j.get('mode', 'enter (legacy)'),
                               scheduled_for=iso(j['epoch']), max_late_minutes=j['max_late'],
                               message_chars=len(j['message'])) for _, j in owned],
                    other_at_jobs=[line.split()[0] for line in other])
    if not owned:
        print('No queued agent-timer jobs.')
    for _, job in owned:
        preview = job['message'].splitlines()[0][:70]
        mode = job.get('mode', 'enter')
        print(f'{job["job_id"]:>5}  {stamp(job["epoch"])}  {job["target"]} ({job["agent"]}, {mode})  {preview}')
    if other:
        print('\nOther at jobs (not managed by agent-timer):')
        print('\n'.join(other))
    return None


def cancel(job_id, yes=False, interactive=True):
    state_init()
    if job_id not in queue():
        raise TimerError('Job is not in the at queue.', 'usage')
    for path, job in records():
        if job.get('job_id') == job_id and not job.get('cancelled'):
            if not yes:
                if not interactive:
                    raise TimerError('Confirmation required: add --yes.', 'usage')
                if not ask(f'Cancel job {job_id} for {job["target"]} at {stamp(job["epoch"])}?'):
                    return None
            run(['atrm', job_id], code='scheduler')
            if job_id in queue():
                raise TimerError('Job is still queued after atrm.', 'scheduler')
            job['cancelled'] = time.time()
            save(path, job)
            return job
    raise TimerError('Job is not managed by agent-timer; use atrm directly if intended.', 'usage')


def history(as_json=False):
    found = records()
    if as_json:
        return dict(records=[job_summary(path, job) for path, job in found])
    if not found:
        print('No agent-timer history.')
    for path, job in found:
        kind = job.get('kind', 'scheduled')
        mode = job.get('mode', 'enter')
        if kind == 'immediate':
            print(f'\nImmediate delivery {job.get("delivery_id")} | {stamp(job["created"])} | '
                  f'{job["target"]} ({job["agent"]}, {mode})')
        else:
            print(f'\nJob {job.get("job_id") or "unconfirmed"} | {stamp(job["epoch"])} | '
                  f'{job["target"]} ({job["agent"]}, {mode})')
            if job.get('job_id'):
                print(f'SCHEDULED: at accepted job {job["job_id"]}.')
        log = path.with_suffix('.log')
        if log.exists():
            print(log.read_text(errors='replace').rstrip())
        elif job.get('cancelled'):
            print('CANCELLED')
        else:
            print('No execution log yet (queued, removed externally, or not started).')
    return None


# --- Interactive interface --------------------------------------------------------------------

def interactive(max_late):
    scheduler = dependencies(require_scheduler=False)
    panes = pane_list(warn=lambda text: print('[WARNING] ' + text))
    if not panes:
        raise TimerError('No foreground Codex or Claude processes found in this tmux server.', 'target')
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
    print('Examples: now | 10:06 PM | 22:06 | tomorrow 8 AM | in 30 minutes | 2026-12-03 14:30')
    while True:
        value = input('Send time: ')
        if value.strip().lower() == 'now':
            epoch = None
            break
        try:
            epoch = parse_time(value, confirm_past=lambda: ask('That time has passed. Use tomorrow?'))
        except (ValueError, OverflowError, OSError) as e:
            print('Invalid time: ' + str(e))
            continue
        if not scheduler:
            print('Scheduling is unavailable on this host (see the warnings above). Enter "now" or fix atd.')
            continue
        break
    message = read_message()
    modes = AGENT_MODES[selected['agent']]
    if len(modes) == 1:
        mode = modes[0]
    else:
        print('\nDelivery mode:')
        for i, name in enumerate(modes, 1):
            print(f'  {i}. {name:<6} {MODE_HELP[name]}' + (' (default)' if i == 1 else ''))
        while True:
            s = input(f'Mode [{modes[0]}]: ').strip().lower()
            mode = modes[0] if not s else next((m for i, m in enumerate(modes, 1) if s in (str(i), m)), None)
            if mode:
                break
            print('Choose ' + ' or '.join(modes) + '.')
    print(f'\nTarget:    {selected["target"]} ({selected["agent"]}, {selected["pane"]})')
    print('Execution: ' + ('now' if epoch is None else stamp(epoch)))
    print(f'Mode:      {mode}: {MODE_HELP[mode]}')
    if epoch is not None:
        print('Lateness:  ' + (f'abort if more than {max_late} minutes late' if max_late else 'no expiration'))
    print('Message:\n' + message)
    print('Delivery is refused if the agent shows a menu, a dialog, or unsent text instead of an empty input box.')
    if epoch is None:
        if not ask('Send this message now?', default=True):
            print('Cancelled; nothing sent.')
            return
        verify_target(selected)
        print('[OK] Original pane and foreground agent verified')
        result = send_now(selected, message, mode, echo=sys.stdout)
        print(f'[OK] Delivery {result["delivery_id"]}: {MODE_KEYS[mode]} sent. Check the agent pane to '
              'confirm it accepted the message.')
        return
    if not ask('Schedule this message?', default=True):
        print('Cancelled; no job created.')
        return
    job = create_job(selected, epoch, message, mode, max_late)
    print('[OK] Original pane and foreground agent verified')
    print('[OK] Execution time is valid')
    print(f'[OK] Job {job["job_id"]} successfully created')
    if not job['_queued']:
        print('[WARNING] Job is no longer in the queue; it may have already run. Check history.')
    else:
        print('[OK] Job verified in scheduler queue')
    print('Log: ' + job['_log'])


# --- Noninteractive commands ------------------------------------------------------------------

def emit(args, data, human):
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    elif human:
        print(human)


def cmd_agents(args):
    warnings = []
    panes = pane_list(args.socket, warn=warnings.append)
    out = []
    for p in panes:
        try:
            state = pane_input_state(p)
        except TimerError:
            state = 'unknown'
        out.append(dict(target=p['target'], pane=p['pane'], socket=p['socket'], agent=p['agent'],
                        agent_pid=p['agent_pid'], input_state=state, modes=list(AGENT_MODES[p['agent']]),
                        default_mode=AGENT_MODES[p['agent']][0]))
    if args.json:
        emit(args, dict(ok=True, operation='agents', agents=out, warnings=warnings), None)
        return 0
    for text in warnings:
        print('[WARNING] ' + text, file=sys.stderr)
    if not out:
        print('No foreground Codex or Claude processes found in this tmux server.')
    for a in out:
        print(f'{a["target"]:<25} {a["pane"]:<6} {a["agent"]:<7} PID {a["agent_pid"]:<8} input: {a["input_state"]:<7}'
              f' modes: {", ".join(a["modes"])}')
    return 0


def delivery_result(record, operation):
    return dict(ok=record.get('result') == 'SUBMISSION_UNVERIFIED', operation=operation,
                delivery_id=record['delivery_id'], kind='immediate', target=target_info(record),
                agent=record['agent'], mode=record['mode'], key=MODE_KEYS[record['mode']],
                started=iso(record['created']), finished=iso(record.get('finished')),
                stage=record.get('result'),
                verification='tmux_accepted_key' if record.get('result') == 'SUBMISSION_UNVERIFIED' else 'none',
                application_acceptance='unverified', message_chars=record['message_chars'],
                log=record.get('_log'))


def cmd_send(args):
    message = program_message(args)
    selected = resolve_target(args.target, args.socket)
    mode = choose_mode(selected['agent'], args.mode)
    echo = None if args.json else sys.stderr
    record = send_now(selected, message, mode, screen_check=not args.no_screen_check, echo=echo)
    emit(args, delivery_result(record, 'send'),
         f'Delivery {record["delivery_id"]}: {MODE_KEYS[mode]} sent to {record["target"]} ({record["agent"]}, '
         f'{mode}). Application acceptance is not verified; check the agent.')
    return 0


def cmd_schedule(args):
    if args.at.strip().lower() == 'now':
        raise TimerError('Use "agent-timer send" for immediate delivery.', 'usage')
    try:
        epoch = parse_time(args.at)
    except (ValueError, OverflowError, OSError) as e:
        raise TimerError(f'Invalid --at time: {e}', 'usage') from e
    message = program_message(args)
    selected = resolve_target(args.target, args.socket)
    mode = choose_mode(selected['agent'], args.mode)
    max_late = args.max_late if args.sub_max_late is None else args.sub_max_late
    if max_late < 0:
        raise TimerError('--max-late must be nonnegative.', 'usage')
    job = create_job(selected, epoch, message, mode, max_late, screen_check=not args.no_screen_check,
                     requested=args.at)
    emit(args, dict(ok=True, operation='schedule', job_id=job['job_id'], token=job['token'], kind='scheduled',
                    target=target_info(job), agent=job['agent'], mode=mode, key=MODE_KEYS[mode],
                    requested_time=args.at, scheduled_for=iso(epoch),
                    timezone=dt.datetime.fromtimestamp(epoch).astimezone().tzname(),
                    max_late_minutes=max_late, verification='scheduler_accepted',
                    in_queue=job['_queued'], message_chars=job['message_chars'], log=job['_log']),
         f'Job {job["job_id"]} scheduled for {stamp(epoch)} to {job["target"]} ({job["agent"]}, {mode}).'
         + ('' if job['_queued'] else ' Warning: no longer in queue; check history.'))
    return 0


def cmd_list(args):
    data = list_jobs(as_json=args.json)
    if args.json:
        emit(args, dict(ok=True, operation='list', **data), None)
    return 0


def cmd_cancel(args):
    job = cancel(args.job_id, yes=args.yes, interactive=not args.json)
    if job is None:
        emit(args, dict(ok=False, operation='cancel', job_id=args.job_id, cancelled=False),
             'Not cancelled.')
        return 1
    emit(args, dict(ok=True, operation='cancel', job_id=args.job_id, cancelled=True, target=target_info(job),
                    scheduled_for=iso(job['epoch'])),
         f'[OK] Job {args.job_id} is no longer queued (already-running jobs cannot be recalled).')
    return 0


def cmd_history(args):
    data = history(as_json=args.json)
    if args.json:
        emit(args, dict(ok=True, operation='history', **data), None)
    return 0


class Parser(argparse.ArgumentParser):
    def error(self, message):
        if '--json' in sys.argv[1:]:
            print(json.dumps(dict(ok=False, operation=self.prog.split()[-1],
                                  error=dict(code='usage', message=message)), indent=2))
            sys.exit(EXIT['usage'])
        super().error(message)


def build_parser():
    parser = Parser(prog='agent-timer', description=__doc__,
                    formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--max-late', type=int, default=15, metavar='MINUTES',
                        help='abort a scheduled job more than this many minutes late (default 15; 0 disables)')
    sub = parser.add_subparsers(dest='command', parser_class=Parser,
                                metavar='{send,schedule,agents,list,cancel,history,check}')

    def common(p, target=False, message=False):
        p.add_argument('--json', action='store_true', help='print one JSON object on stdout')
        if target:
            p.add_argument('--target', required=True,
                           help='exact pane: SESSION:WINDOW.PANE or pane ID such as %%5')
            p.add_argument('--socket', help='tmux server socket path (default: tmux default server)')
            p.add_argument('--mode', choices=['queue', 'steer', 'enter'],
                           help='Codex: queue (default) or steer; Claude Code: enter (default)')
            p.add_argument('--no-screen-check', action='store_true',
                           help='skip the input-box safety check (not recommended)')
        if message:
            g = p.add_argument_group('message source (exactly one)')
            g.add_argument('--message', help='message text')
            g.add_argument('--message-file', metavar='PATH', help='read the message from a UTF-8 file')
            g.add_argument('--stdin', action='store_true', help='read the message from standard input')

    common(sub.add_parser('send', help='deliver a message now (no at/atd needed)'), True, True)
    p = sub.add_parser('schedule', help='schedule a message with at')
    common(p, True, True)
    p.add_argument('--at', required=True, metavar='WHEN', help='e.g. "in 30 minutes", 22:06, "tomorrow 8 AM"')
    p.add_argument('--max-late', dest='sub_max_late', type=int, metavar='MINUTES')
    p = sub.add_parser('agents', help='list agent panes')
    common(p)
    p.add_argument('--socket', help='tmux server socket path')
    common(sub.add_parser('list', help='show pending jobs'))
    p = sub.add_parser('cancel', help='cancel a pending job')
    common(p)
    p.add_argument('job_id')
    p.add_argument('--yes', action='store_true', help='cancel without asking')
    common(sub.add_parser('history', help='show delivery logs'))
    sub.add_parser('check', help='verify dependencies and the scheduler (interactive setup)')
    p = sub.add_parser('_deliver')
    p.add_argument('path')
    return parser


def main(argv=None):
    os.umask(0o077)
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.max_late < 0:
        parser.error('--max-late must be nonnegative')
    command = args.command
    args.json = getattr(args, 'json', False)
    handlers = dict(send=cmd_send, schedule=cmd_schedule, agents=cmd_agents, list=cmd_list,
                    cancel=cmd_cancel, history=cmd_history)
    try:
        if command is None:
            interactive(args.max_late)
            return 0
        if command == 'check':
            dependencies()
            return 0
        if command == '_deliver':
            deliver(Path(args.path))
            return 0
        return handlers[command](args)
    except (TimerError, OSError, ValueError, KeyError, TypeError, KeyboardInterrupt, EOFError) as e:
        if command == '_deliver':
            status = 'ABORTED' if isinstance(e, (TimerError, KeyboardInterrupt)) else 'EXECUTION_FAILED'
            log_status(f'{status}: {e}')
            return 1
        code = e.code if isinstance(e, TimerError) else ('usage' if isinstance(e, EOFError) else 'failed')
        message = str(e) or 'Cancelled.'
        if args.json:
            data = dict(ok=False, operation=command, error=dict(code=code, message=message,
                                                              stage=getattr(e, 'stage', None)))
            record = getattr(e, 'record', None)
            if record:
                data.update(delivery_result(record, command))
                data['ok'] = False
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            print('\n[ERROR] ' + message, file=sys.stderr)
        return EXIT.get(code, 1)


if __name__ == '__main__':
    sys.exit(main())
