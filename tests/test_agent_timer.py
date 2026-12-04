import contextlib
import datetime as dt
import importlib.util
import io
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    'agent_timer', Path(__file__).resolve().parents[1] / 'agent-timer.py'
)
timer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(timer)


class TimeTests(unittest.TestCase):
    def setUp(self):
        self.tz = os.environ.get('TZ')
        os.environ['TZ'] = 'America/Chicago'
        time.tzset()
        self.addCleanup(self.restore_timezone)
        self.now = dt.datetime(2026, 12, 4, 14, 29, 42).timestamp()

    def restore_timezone(self):
        if self.tz is None:
            os.environ.pop('TZ', None)
        else:
            os.environ['TZ'] = self.tz
        time.tzset()

    def test_absolute_and_relative(self):
        cases = {
            '3:42 PM': (4, 15, 42),
            '15:42': (4, 15, 42),
            'today 12 PM': None,
            'tomorrow 12 AM': (5, 0, 0),
            'tomorrow 12 PM': (5, 12, 0),
            '2026-12-04T15:42': (4, 15, 42),
            'in 1 minute': (4, 14, 31),
            '1h': (4, 15, 30),
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                if expected is None:
                    with self.assertRaises(ValueError):
                        timer.parse_time(value, self.now)
                else:
                    self.assertEqual(
                        timer.parse_time(value, self.now),
                        dt.datetime(2026, 12, *expected).timestamp(),
                    )

    def test_past_confirmation_and_invalid_times(self):
        self.assertEqual(
            timer.parse_time('8 AM', self.now, confirm_past=lambda: True),
            dt.datetime(2026, 12, 5, 8).timestamp(),
        )
        with self.assertRaises(ValueError):
            timer.parse_time('8 AM', self.now, confirm_past=lambda: False)
        for value in ('0 AM', '13 PM', '22:60', '0m', '8', '2027-03-14 02:30', '2027-11-07 01:30'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                timer.parse_time(value, self.now)


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'test.json'
        self.job = dict(epoch=time.time(), max_late=15, pane='%0', socket='/test', server_pid=42,
                        target='fixture:0.0', agent='Codex', agent_pid=123,
                        token='test', message='one\ntwo')
        self.output = io.StringIO()

    def deliver(self):
        timer.save(self.path, self.job)
        with contextlib.redirect_stdout(self.output), patch.object(timer.time, 'sleep'):
            return timer.deliver(self.path)

    def test_cancelled_early_and_expired_do_not_verify_or_inject(self):
        for updates, detail in (({'cancelled': True}, 'cancelled'),
                                ({'epoch': time.time() + 60}, 'before scheduled time'),
                                ({'epoch': time.time() - 1000}, 'maximum lateness')):
            with self.subTest(detail=detail), patch.object(timer, 'verify_target') as verify, \
                    patch.object(timer, 'run') as run:
                original = self.job.copy()
                self.job.update(updates)
                with self.assertRaisesRegex(timer.TimerError, detail):
                    self.deliver()
                verify.assert_not_called()
                run.assert_not_called()
                self.job = original

    def test_failure_after_paste_never_sends_enter(self):
        error = timer.TimerError('original agent left the foreground')
        with patch.object(timer, 'verify_target', side_effect=[None, None, error]), \
                patch.object(timer, 'run') as run, self.assertRaisesRegex(timer.TimerError, 'foreground'):
            self.deliver()
        commands = [call.args[0][4] for call in run.call_args_list]
        self.assertEqual(commands, ['load-buffer', 'paste-buffer', 'delete-buffer'])
        self.assertIn('MESSAGE_INJECTED', self.output.getvalue())
        self.assertIn('TARGET_VERIFICATION_FAILED: before Enter', self.output.getvalue())
        self.assertNotIn('SUBMISSION_ATTEMPTED', self.output.getvalue())

    def test_failed_paste_cleans_buffer(self):
        with patch.object(timer, 'verify_target'), \
                patch.object(timer, 'run', side_effect=[
                    None, timer.TimerError('paste error'), timer.sp.CompletedProcess([], 0)
                ]) as run, \
                self.assertRaisesRegex(timer.TimerError, 'paste error'):
            self.deliver()
        self.assertIn('delete-buffer', run.call_args.args[0])
        self.assertIn('INJECTION_FAILED: paste tmux buffer', self.output.getvalue())
        self.assertNotIn('SUBMISSION_ATTEMPTED', self.output.getvalue())

    def test_enter_failure_reports_attempt_without_confirmation(self):
        with patch.object(timer, 'verify_target'), \
                patch.object(timer, 'run', side_effect=[
                    None, None, timer.sp.CompletedProcess([], 0), timer.TimerError('input error')
                ]), \
                self.assertRaisesRegex(timer.TimerError, 'input error'):
            self.deliver()
        self.assertIn('SUBMISSION_ATTEMPTED', self.output.getvalue())
        self.assertIn('SUBMISSION_FAILED', self.output.getvalue())
        self.assertNotIn('SUBMISSION_UNVERIFIED', self.output.getvalue())

    def test_pane_format_error_is_actionable(self):
        with self.assertRaisesRegex(timer.TimerError, 'parse tmux pane identity'):
            timer.parse_pane('session_0_0_%0_123_456_/socket')

    def test_default_and_multiline_messages(self):
        with patch('builtins.input', return_value=''):
            self.assertEqual(timer.read_message(), 'continue')
        with patch('builtins.input', side_effect=['/multi', 'one', '', 'two', '/end']), \
                contextlib.redirect_stdout(self.output):
            self.assertEqual(timer.read_message(), 'one\n\ntwo')
