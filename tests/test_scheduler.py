"""Opt-in regression test using the host's atd and a disposable tmux server."""
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'agent-timer.py'
# Simulated agent: records raw input and draws a Codex-style input box (a prompt
# glyph between two rules, with a dim placeholder) so the input-box check applies.
RECEIVER = r"""
import os
import sys
import tty

tty.setraw(0)
RULE = '\u2500' * 40
BAND = '\x1b[48;2;57;57;71m'
STYLE = os.environ.get('RECEIVER_STYLE', 'rules')


def draw(text):
    # Draw a Codex-style input box, ruled or shaded, and park the cursor at the end
    # of the input text as Codex does.
    lines = text.split('\n') if text else ['\x1b[2mAsk anything\x1b[22m']
    body = '\x1b[K\r\n  '.join(lines)
    if STYLE == 'band':
        frame = BAND + '\x1b[K\r\n\u203a ' + body + '\x1b[K\r\n\x1b[K\r\n\x1b[49mfooter\r\n'
    else:
        frame = RULE + '\r\n\u203a ' + body + '\r\n' + RULE + '\r\n'
    row = 3 + len(lines) - 1
    col = 3 + (len(lines[-1]) if text else 0)
    os.write(1, ('\x1b[?2004h\x1b[0m\x1b[2J\x1b[HREADY\r\n' + frame + f'\x1b[{row};{col}H').encode())


draw('')
text = ''
with open(sys.argv[1], 'wb', buffering=0) as log:
    while True:
        data = os.read(0, 4096)
        log.write(data)
        chunk = data.decode('utf-8', 'replace')
        if chunk in ('\r', '\t'):
            text = ''
        else:
            text += chunk.replace('\x1b[200~', '').replace('\x1b[201~', '')
        draw(text)
"""


@unittest.skipUnless(os.environ.get('AGENT_TIMER_AT_TEST') == '1', 'requires live tmux and atd')
class SchedulerTest(unittest.TestCase):
    def run_command(self, *args, input=None, check=True, env=None):
        return subprocess.run(
            [str(arg) for arg in args], input=input, encoding='utf-8', capture_output=True,
            check=check, env=env or self.env, cwd=self.directory, timeout=15,
        )

    def tmux(self, *args, check=True):
        return self.run_command('tmux', '-u', *args, check=check)

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='agent-timer-test-')
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.state = self.directory / 'state' / 'agent-timer'
        self.script = Path(os.environ.get('AGENT_TIMER_TEST_BIN', SCRIPT)).resolve()
        self.env = {**os.environ, 'TMUX_TMPDIR': str(self.directory),
                    'XDG_STATE_HOME': str(self.state.parent), 'LC_ALL': 'C',
                    'LANG': 'C', 'TERM': 'dumb', 'AGENT_TIMER_TEST_SECRET': 'not-for-at'}
        self.env.pop('TMUX', None)
        self.env.pop('LC_CTYPE', None)
        self.env.pop('LANGUAGE', None)
        self.jobs = []
        self.addCleanup(self.cleanup_jobs)
        self.addCleanup(self.tmux, 'kill-server', check=False)
        (self.directory / 'codex').symlink_to('/usr/bin/python3')
        self.receiver = self.directory / 'receiver.py'
        self.receiver.write_text(RECEIVER)
        for session in ('one', 'multi', 'gone', 'replacement', 'expired', 'cancelled', 'mode', 'overlap'):
            style = 'rules' if session == 'one' else 'band'
            command = 'RECEIVER_STYLE=%s exec %s' % (style, shlex.join(map(str, (
                self.directory / 'codex', self.receiver, self.directory / session))))
            self.tmux('-f', '/dev/null', 'new-session', '-d', '-s', session, command)
        self.assertTrue(self.wait_until(lambda: (self.directory / 'overlap').exists(), time.time() + 5))

    def cleanup_jobs(self):
        queued = {line.split()[0] for line in self.run_command('atq').stdout.splitlines()}
        for job, _ in self.jobs:
            if job in queued:
                self.run_command('atrm', job, check=False)

    @staticmethod
    def wait_until(predicate, deadline):
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.2)
        return bool(predicate())

    def schedule(self, target, clock, message='', *options, mode='steer'):
        result = self.run_command(
            self.script, *options, input=f'{target}:0.0\n{clock}\n{message}\n{mode}\ny\n', check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        job = re.search(r'Job (\d+) successfully created', result.stdout)[1]
        record = next(path for path in self.state.glob('*.json')
                      if json.loads(path.read_text())['job_id'] == job)
        self.jobs.append((job, record))
        return job, record

    def test_delivery_and_safe_aborts(self):
        epoch = math.ceil((time.time() + 60) / 60) * 60
        local_time = dt.datetime.fromtimestamp(epoch).strftime('%Y-%m-%d %H:%M')
        single_job, single = self.schedule('one', '1m')
        deadline = max(epoch, json.loads(single.read_text())['epoch']) + 25
        spooled = self.run_command('at', '-c', single_job).stdout
        self.assertIn('LC_ALL=C', spooled)
        self.assertNotIn('AGENT_TIMER_TEST_SECRET', spooled)
        self.assertNotIn('\nTMUX=', spooled)
        _, multi = self.schedule('multi', local_time, '/multi\nline one — café\nline two\n/end', mode='')
        _, gone = self.schedule('gone', local_time)
        _, replacement = self.schedule('replacement', local_time)
        _, mode = self.schedule('mode', local_time)
        _, overlap_a = self.schedule('overlap', local_time, 'first')
        _, overlap_b = self.schedule('overlap', local_time, 'second')
        _, expired = self.schedule('expired', local_time, '', '--max-late', '1')
        cancel_id, cancelled = self.schedule('cancelled', local_time)
        self.tmux('kill-session', '-t', '=gone')
        self.tmux('respawn-pane', '-k', '-t', 'replacement:0.0', 'sleep 300')
        self.tmux('copy-mode', '-t', 'mode:0.0')
        # Adjust only this fixture's recorded deadline to exercise the real atd late path in one minute.
        record = json.loads(expired.read_text())
        record['epoch'] -= 180
        expired.write_text(json.dumps(record))
        self.run_command(self.script, 'cancel', cancel_id, input='y\n')
        listing = self.run_command(self.script, 'list').stdout
        self.assertNotIn('cancelled:0.0', listing)
        self.assertTrue(json.loads(cancelled.read_text())['cancelled'])

        def log_text(path):
            log = path.with_suffix('.log')
            return log.read_text() if log.exists() else ''

        status = {single: 'SUBMISSION_UNVERIFIED', multi: 'SUBMISSION_UNVERIFIED',
                  gone: 'TARGET_VERIFICATION_FAILED', replacement: 'TARGET_VERIFICATION_FAILED',
                  mode: 'TARGET_VERIFICATION_FAILED', expired: 'maximum lateness'}
        self.assertTrue(self.wait_until(
            lambda: all(marker in log_text(path) for path, marker in status.items())
            and all(log_text(path) for path in (overlap_a, overlap_b)), deadline),
            {path.name: log_text(path) for path in (*status, overlap_a, overlap_b)})
        for path in status:
            self.assertIn('SCHEDULER_STARTED', log_text(path))
        overlap_results = log_text(overlap_a) + log_text(overlap_b)
        self.assertIn('Another Agent Timer delivery', overlap_results)
        self.assertIn('SUBMISSION_UNVERIFIED', overlap_results)
        self.assertEqual((self.directory / 'one').read_bytes(), b'\x1b[200~continue\x1b[201~\r')
        self.assertEqual((self.directory / 'multi').read_bytes(),
                         '\x1b[200~line one — café\nline two\x1b[201~\t'.encode())
        self.assertIn((self.directory / 'overlap').read_bytes(),
                      (b'\x1b[200~first\x1b[201~\r', b'\x1b[200~second\x1b[201~\r'))
        for name in ('gone', 'replacement', 'expired', 'cancelled', 'mode'):
            self.assertEqual((self.directory / name).read_bytes(), b'', name)
        self.assertFalse(log_text(cancelled))
        self.assertNotIn('agent-timer-', self.tmux('list-buffers', check=False).stdout)
        self.assertIn('CANCELLED', self.run_command(self.script, 'history').stdout)

    def test_noninteractive_cli(self):
        """Programmatic send and schedule through the public CLI, without a terminal."""
        def cli(*args, input=None, env=None):
            return self.run_command(self.script, *args, input=input, check=False, env=env)

        agents = json.loads(cli('agents', '--json').stdout)
        self.assertTrue(agents['ok'])
        by_target = {a['target']: a for a in agents['agents']}
        self.assertEqual(by_target['one:0.0']['input_state'], 'empty')
        self.assertEqual(by_target['one:0.0']['default_mode'], 'queue')
        # Immediate delivery with at/atq absent from PATH: tmux, ps and python only.
        bare = self.directory / 'bare-bin'
        bare.mkdir()
        for name in ('tmux', 'ps', 'python3'):
            (bare / name).symlink_to(shutil.which(name))
        bare_env = {**self.env, 'PATH': str(bare)}
        message = 'line one — café "q" $(x)\n\tindented ✓'
        result = cli('send', '--json', '--target', 'one:0.0', '--stdin', input=message + '\n', env=bare_env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        sent = json.loads(result.stdout)
        self.assertEqual((sent['ok'], sent['kind'], sent['mode'], sent['stage']),
                         (True, 'immediate', 'queue', 'SUBMISSION_UNVERIFIED'))
        self.assertNotIn('café', result.stdout)
        self.assertEqual((self.directory / 'one').read_bytes(),
                         ('\x1b[200~' + message + '\x1b[201~\t').encode())
        # File source with steer mode; the trailing newline of the file is dropped.
        message_file = self.directory / 'message.md'
        message_file.write_text('# Heading\n\n- item\n')
        result = cli('send', '--target', '%' + by_target['multi:0.0']['pane'][1:], '--mode', 'steer',
                     '--message-file', message_file)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.directory / 'multi').read_bytes(), b'\x1b[200~# Heading\n\n- item\x1b[201~\r')
        # Unsafe state: unsent text in the input box is never overwritten.
        self.tmux('send-keys', '-t', 'gone:0.0', '-l', 'draft')
        self.assertTrue(self.wait_until(lambda: (self.directory / 'gone').read_bytes() == b'draft', time.time() + 5))
        result = cli('send', '--json', '--target', 'gone:0.0', '--message', 'x')
        self.assertEqual(result.returncode, 4, result.stdout)
        self.assertEqual(json.loads(result.stdout)['stage'], 'UNSAFE_INPUT_STATE')
        self.assertEqual((self.directory / 'gone').read_bytes(), b'draft')
        # Invalid targets fail without sending anything.
        for target, code in (('nosuch:0.0', 3), ('%999', 3), ('one', 2)):
            result = cli('send', '--json', '--target', target, '--message', 'x')
            self.assertEqual(result.returncode, code, (target, result.stdout))
            self.assertFalse(json.loads(result.stdout)['ok'])
        # Scheduled job through the CLI, listed and cancelled noninteractively.
        result = cli('schedule', '--json', '--target', 'cancelled:0.0', '--at', 'in 5 minutes',
                     '--message', 'later')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        job = json.loads(result.stdout)
        self.jobs.append((job['job_id'], None))
        self.assertEqual((job['verification'], job['mode'], job['in_queue']), ('scheduler_accepted', 'queue', True))
        listed = json.loads(cli('list', '--json').stdout)
        self.assertIn(job['job_id'], [j['job_id'] for j in listed['jobs']])
        self.assertEqual(cli('cancel', job['job_id'], '--json').returncode, 2)
        cancelled = json.loads(cli('cancel', job['job_id'], '--yes', '--json').stdout)
        self.assertTrue(cancelled['cancelled'])
        history = json.loads(cli('history', '--json').stdout)
        kinds = {r['kind'] for r in history['records']}
        self.assertEqual(kinds, {'immediate', 'scheduled'})
        self.assertEqual((self.directory / 'cancelled').read_bytes(), b'')
