"""Opt-in regression test using the host's atd and a disposable tmux server."""
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import time
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'agent-timer.py'
RECEIVER = r"""
import os
import sys
import tty

tty.setraw(0)
os.write(1, b'\x1b[?2004hREADY\r\n')
with open(sys.argv[1], 'wb', buffering=0) as log:
    while True:
        log.write(os.read(0, 4096))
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
            command = shlex.join(map(str, (self.directory / 'codex', self.receiver, self.directory / session)))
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

    def schedule(self, target, clock, message='', *options):
        result = self.run_command(
            self.script, *options, input=f'{target}:0.0\n{clock}\n{message}\ny\n', check=False,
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
        _, multi = self.schedule('multi', local_time, '/multi\nline one — café\nline two\n/end')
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
        self.assertIn('Another Agent Timer job', overlap_results)
        self.assertIn('SUBMISSION_UNVERIFIED', overlap_results)
        self.assertEqual((self.directory / 'one').read_bytes(), b'\x1b[200~continue\x1b[201~\r')
        self.assertEqual((self.directory / 'multi').read_bytes(),
                         '\x1b[200~line one — café\nline two\x1b[201~\r'.encode())
        self.assertIn((self.directory / 'overlap').read_bytes(),
                      (b'\x1b[200~first\x1b[201~\r', b'\x1b[200~second\x1b[201~\r'))
        for name in ('gone', 'replacement', 'expired', 'cancelled', 'mode'):
            self.assertEqual((self.directory / name).read_bytes(), b'', name)
        self.assertFalse(log_text(cancelled))
        self.assertNotIn('agent-timer-', self.tmux('list-buffers', check=False).stdout)
        self.assertIn('CANCELLED', self.run_command(self.script, 'history').stdout)
