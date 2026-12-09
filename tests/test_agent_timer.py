import contextlib
import datetime as dt
import importlib.util
import io
import json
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


RULE = '\x1b[38;5;244m' + '─' * 60 + '\x1b[39m'


def screen(*lines):
    return '\n'.join(lines)


FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'screens'
BAND = '\x1b[48;2;57;57;71m'


def cursor_at_glyph(text, agent):
    """A visible cursor just after the lowest prompt glyph, as Codex and Claude Code place it."""
    rows = text.split('\n')
    plain = [timer.OTHER_ESCAPE.sub('', timer.SGR.sub('', r)) for r in rows]
    found = [i for i, r in enumerate(plain) if r.lstrip().startswith(timer.PROMPT_GLYPHS[agent])]
    y = found[-1] if found else len(rows) - 1
    return (2, y, True)


def band_screen(*body, below='\x1b[49m  model · dir'):
    """A Codex band-style composer: shaded pad rows around the input rows."""
    return '\n'.join(('• done', '', BAND) + body + ('', below))


class InputStateTests(unittest.TestCase):
    def test_recorded_screens(self):
        cases = json.loads((FIXTURES / 'cases.json').read_text(encoding='utf-8'))
        self.assertGreaterEqual(len(cases), 20)
        for name, case in cases.items():
            text = (FIXTURES / (name + '.txt')).read_text(encoding='utf-8').rstrip('\n')
            with self.subTest(name=name, note=case['note']):
                self.assertEqual(timer.input_state(text, case['agent'], tuple(case['cursor'])), case['expected'])

    def test_recorded_dialogs_are_refused_even_with_a_visible_cursor(self):
        # Hiding the cursor is the main signal; the dialog rows themselves must not pass either.
        cases = json.loads((FIXTURES / 'cases.json').read_text(encoding='utf-8'))
        for name, rows in (('band-approval', range(25, 45)), ('band-model-menu', range(45)),
                           ('claude-trust', range(45)), ('claude-model-menu', range(45)), ('prod-overlay', [25])):
            case = cases[name]
            text = (FIXTURES / (name + '.txt')).read_text(encoding='utf-8').rstrip('\n')
            for y in rows:
                with self.subTest(name=name, y=y):
                    self.assertEqual(timer.input_state(text, case['agent'], (2, y, True)), 'absent')

    def test_history_message_is_not_the_composer(self):
        # Codex draws earlier user messages as shaded bands too; only the cursor's box counts.
        text = band_screen('\x1b[1m›\x1b[0m' + BAND + ' earlier request', below='\x1b[49m• Working (5s)')
        self.assertEqual(timer.input_state(text, 'Codex', (2, 3, True)), 'draft')
        self.assertEqual(timer.input_state(text, 'Codex', (2, 5, True)), 'absent')
        self.assertEqual(timer.input_state(text, 'Codex', (2, 3, False)), 'absent')

    def test_band_variants(self):
        glyph = '\x1b[1m›\x1b[0m'
        cases = [
            (band_screen(glyph + BAND + ' \x1b[2mAsk Codex to do anything\x1b[0m' + BAND), 'empty'),
            # 256-colour and basic background colours, and a light theme shade.
            (band_screen('\x1b[48;5;236m', '› \x1b[2mplaceholder'), 'empty'),
            ('\n'.join(('x', '\x1b[47m', '› typed', '', '\x1b[0mfooter')), 'draft'),
            ('\n'.join(('x', '\x1b[48:2::230:230:230m', '› ', '', '\x1b[0mfooter')), 'empty'),
            # True-colour text: the "2" inside 38;2;r;g;b is not the dim attribute.
            (band_screen(glyph + BAND + ' \x1b[38;2;200;200;200mtyped\x1b[39m'), 'draft'),
            (band_screen(glyph + BAND + ' first', '  second'), 'draft'),
            (band_screen(glyph + BAND + ' # Heading', '', '  - item'), 'draft'),
        ]
        for text, expected in cases:
            rows = text.split('\n')
            y = next(i for i, r in enumerate(rows) if '›' in r)
            with self.subTest(text=text[-50:]):
                self.assertEqual(timer.input_state(text, 'Codex', (2, y, True)), expected)

    def test_band_rejections(self):
        glyph = '\x1b[1m›\x1b[0m' + BAND
        cases = [
            # Clipped: the bottom edge of the box is outside the viewport.
            ('\n'.join(('x', BAND, glyph + ' text')), 2),
            # No shaded edge above the glyph.
            ('\n'.join(('x', glyph + ' text', '', '\x1b[0mfooter')), 1),
            # Shade changes inside the box (a highlighted selection row).
            ('\n'.join(('x', BAND, glyph + ' a', '\x1b[48;2;99;168;248m  b' + BAND, '', '\x1b[0mf')), 2),
            # Reverse-video glyph: a selected menu item.
            ('\n'.join(('x', BAND, '\x1b[7m› 1. Yes\x1b[27m', '', '\x1b[0mf')), 2),
            # Cursor visible but on the footer below the box.
            (band_screen(glyph + ' text'), 5),
        ]
        for text, y in cases:
            with self.subTest(text=text[-50:]):
                self.assertEqual(timer.input_state(text, 'Codex', (2, y, True)), 'absent')

    def test_ruled_input_boxes(self):
        cases = [
            ('Codex', screen('• done', RULE, '\x1b[1m›\x1b[0m \x1b[2mAsk Codex to do anything\x1b[0m', RULE,
                             '  model · dir'), 'empty'),
            ('Codex', screen(RULE, '\x1b[1m›\x1b[0m draft here', RULE), 'draft'),
            ('Codex', screen(RULE, '› first line', '  second line', RULE), 'draft'),
            ('Claude', screen(RULE, '❯ \x1b[2mTry "edit <filepath> to…"\x1b[0m', RULE), 'empty'),
            ('Claude', screen(RULE, '❯ \x1b[2mrm approval-test.txt\x1b[0m', RULE, '  ⏵⏵ auto mode'), 'empty'),
            ('Claude', screen(RULE, '❯ [Pasted text #1 +12 lines]', RULE), 'draft'),
            # Usage-limit model menu: the selection cursor is not an input box.
            ('Codex', screen('■ You’ve hit your usage limit.', '  Switch to gpt-6-luna for lower credit usage?',
                             '› 1. Switch to gpt-6-luna', '  2. Keep current model', '  enter select · esc back'),
             'absent'),
            # Claude permission dialog: one solid rule, dashed separators, and a "❯ 1. Yes" cursor.
            ('Claude', screen(RULE, ' Bash command', '╌' * 60, ' rm file', '╌' * 60, ' Do you want to proceed?',
                              ' ❯ 1. Yes', '   4. No', ' Esc to cancel'), 'absent'),
            ('Claude', screen(RULE, ' Accessing workspace:', ' ❯ No, exit', '   Yes, I trust this folder', RULE,
                              ' Enter to confirm'), 'absent'),
            ('Codex', 'plain shell prompt $', 'absent'),
        ]
        for agent, text, expected in cases:
            with self.subTest(agent=agent, expected=expected, text=text[-60:]):
                self.assertEqual(timer.input_state(text, agent, cursor_at_glyph(text, agent)), expected)

    def test_other_escape_sequences_are_ignored(self):
        text = screen(RULE, '\x1b]0;title\x07\x1b[?25l› \x1b[2;38;5;8mplaceholder\x1b[22m', RULE)
        self.assertEqual(timer.input_state(text, 'Codex', (2, 1, True)), 'empty')

    def test_pane_input_state_reads_cursor_around_capture(self):
        job = dict(socket='/test', pane='%0', agent='Codex')
        text = screen(RULE, '› ', RULE)
        for cursors, expected in ((['2 1 1 0', '2 1 1 0'], 'empty'),
                                  (['2 1 1 0', '9 1 1 0'], 'absent'),   # screen changed during capture
                                  (['2 1 1 1', '2 1 1 1'], 'absent'),   # tmux copy mode would take the keys
                                  (['2 1 0 0', '2 1 0 0'], 'absent')):  # cursor hidden
            with self.subTest(cursors=cursors), patch.object(timer, 'pane_cursor', side_effect=cursors), \
                    patch.object(timer, 'capture_screen', return_value=text):
                self.assertEqual(timer.pane_input_state(job), expected)


class MessageTests(unittest.TestCase):
    def args(self, **values):
        base = dict(message=None, message_file=None, stdin=False)
        base.update(values)
        return timer.argparse.Namespace(**base)

    def test_sources(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        text = '# Title\n\n  indented "quotes" $(not run) `x` café ✓\n\ttab\n'
        path = Path(directory.name) / 'm.md'
        path.write_bytes(text.replace('\n', '\r\n').encode())
        self.assertEqual(timer.program_message(self.args(message_file=str(path))), text[:-1])
        self.assertEqual(timer.program_message(self.args(message='a\nb ')), 'a\nb ')
        fake = io.TextIOWrapper(io.BytesIO(text.encode()), encoding='utf-8')
        with patch.object(timer.sys, 'stdin', fake):
            self.assertEqual(timer.program_message(self.args(stdin=True)), text[:-1])

    def test_invalid_sources(self):
        for values, pattern in (({}, 'message is required'), ({'message': 'a', 'stdin': True}, 'only one'),
                                ({'message': ''}, 'empty'), ({'message': '  \n'}, 'empty'),
                                ({'message': 'a\x1b[201~b'}, 'control'), ({'message': 'a\rb'}, 'control'),
                                ({'message': 'x' * 70000}, 'exceeds'),
                                ({'message_file': '/nonexistent/agent-timer'}, 'Cannot read')):
            with self.subTest(values=values), self.assertRaisesRegex(timer.TimerError, '(?i)' + pattern) as cm:
                timer.program_message(self.args(**values))
            self.assertEqual(cm.exception.code, 'usage')

    def test_modes(self):
        self.assertEqual(timer.choose_mode('Codex', None), 'queue')
        self.assertEqual(timer.choose_mode('Codex', 'steer'), 'steer')
        self.assertEqual(timer.choose_mode('Claude', None), 'enter')
        for agent, mode in (('Claude', 'queue'), ('Claude', 'steer'), ('Codex', 'enter')):
            with self.subTest(agent=agent, mode=mode), self.assertRaises(timer.TimerError):
                timer.choose_mode(agent, mode)


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.job = dict(pane='%0', socket='/test', server_pid=42, target='fixture:0.0', agent='Codex',
                        agent_pid=123, token='test', message='hello', mode='queue', screen_check=True)
        self.output = io.StringIO()

    def run_engine(self, states, run_effect=None):
        with patch.object(timer, 'verify_target'), patch.object(timer, 'pane_input_state', side_effect=states), \
                patch.object(timer, 'run', side_effect=run_effect) as run, patch.object(timer.time, 'sleep'), \
                contextlib.redirect_stdout(self.output):
            try:
                timer.deliver_to_pane(self.job)
            finally:
                self.commands = [call.args[0][4:] for call in run.call_args_list]

    def test_queue_sends_tab_after_checks(self):
        self.run_engine(['empty', 'draft'])
        self.assertEqual([c[0] for c in self.commands], ['load-buffer', 'paste-buffer', 'delete-buffer', 'send-keys'])
        self.assertEqual(self.commands[-1][-1], 'Tab')
        self.assertIn('INPUT_READY', self.output.getvalue())

    def test_steer_and_claude_send_enter(self):
        for agent, mode in (('Codex', 'steer'), ('Claude', 'enter')):
            with self.subTest(mode=mode):
                self.job.update(agent=agent, mode=mode)
                self.run_engine(['empty', 'draft'])
                self.assertEqual(self.commands[-1][-1], 'Enter')

    def test_unsafe_state_before_paste_touches_nothing(self):
        for state in ('absent', 'draft'):
            with self.subTest(state=state), self.assertRaises(timer.TimerError) as cm:
                self.run_engine([state])
            self.assertEqual(cm.exception.code, 'unsafe_state')
            self.assertEqual(self.commands, [])

    def test_unsafe_state_after_paste_sends_no_key(self):
        for state in ('absent', 'empty'):
            with self.subTest(state=state), self.assertRaises(timer.TimerError):
                self.run_engine(['empty', state])
            self.assertNotIn('send-keys', [c[0] for c in self.commands])
            self.assertIn('no key sent', self.output.getvalue())

    def test_legacy_job_keeps_enter_without_screen_check(self):
        for key in ('mode', 'screen_check'):
            self.job.pop(key)
        self.run_engine([])
        self.assertEqual(self.commands[-1][-1], 'Enter')

    def test_screen_check_can_be_disabled(self):
        self.job['screen_check'] = False
        self.run_engine([])
        self.assertEqual(self.commands[-1][-1], 'Tab')


class CliTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        patcher = patch.object(timer, 'STATE', Path(directory.name) / 'agent-timer')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.pane = dict(target='s:0.0', pane='%3', socket='/sock', server_pid=1, pane_pid=2, agent='Codex',
                         agent_pid=3, agent_ticks='9', server_ticks='8', pane_ticks='7', boot_id='b')

    def call(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                patch.object(timer.sys, 'argv', ['agent-timer', *argv]):
            try:
                code = timer.main(list(argv))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_usage_errors(self):
        self.assertEqual(self.call('schedule')[0], 2)
        code, out, _ = self.call('send', '--json', '--target', 's:0.0')
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out)['error']['code'], 'usage')
        code, out, _ = self.call('send', '--json', '--target', 's:0.0', '--message', 'a', '--stdin')
        self.assertEqual((code, json.loads(out)['ok']), (2, False))
        code, out, _ = self.call('send', '--json', '--target', 'pumping', '--message', 'a')
        self.assertEqual((code, json.loads(out)['error']['code']), (2, 'usage'))
        code, out, _ = self.call('schedule', '--json', '--target', 's:0.0', '--at', 'now', '--message', 'a')
        self.assertIn('send', json.loads(out)['error']['message'])

    def test_send_never_touches_scheduler_and_records_history(self):
        with patch.object(timer, 'pane_list', return_value=[self.pane]), \
                patch.object(timer, 'queue', side_effect=AssertionError('scheduler used')), \
                patch.object(timer, 'deliver_to_pane', return_value='SUBMISSION_UNVERIFIED') as engine:
            code, out, err = self.call('send', '--json', '--target', '%3', '--message', 'secret text')
        self.assertEqual(code, 0, out + err)
        result = json.loads(out)
        self.assertEqual((result['ok'], result['mode'], result['key'], result['application_acceptance']),
                         (True, 'queue', 'Tab', 'unverified'))
        self.assertEqual(engine.call_args.args[0]['message'], 'secret text')
        stored = next(timer.STATE.glob('*.json')).read_text()
        self.assertNotIn('secret text', stored)
        with patch.object(timer, 'queue', return_value={}):
            history = json.loads(self.call('history', '--json')[1])
            listing = json.loads(self.call('list', '--json')[1])
        self.assertEqual(history['records'][0]['kind'], 'immediate')
        self.assertEqual(history['records'][0]['result'], 'SUBMISSION_UNVERIFIED')
        self.assertEqual(listing['jobs'], [])

    def test_send_failure_maps_exit_status(self):
        error = timer.TimerError('Refusing', 'unsafe_state', 'UNSAFE_INPUT_STATE')
        with patch.object(timer, 'pane_list', return_value=[self.pane]), \
                patch.object(timer, 'deliver_to_pane', side_effect=error):
            code, out, _ = self.call('send', '--json', '--target', 's:0.0', '--message', 'x')
        result = json.loads(out)
        self.assertEqual((code, result['ok'], result['stage'], result['error']['code']),
                         (4, False, 'UNSAFE_INPUT_STATE', 'unsafe_state'))

    def test_ambiguous_and_missing_targets(self):
        other = dict(self.pane, pane='%4')
        with patch.object(timer, 'pane_list', return_value=[self.pane, other]):
            with self.assertRaisesRegex(timer.TimerError, 'ambiguous'):
                timer.resolve_target('s:0.0')
        with patch.object(timer, 'pane_list', return_value=[]), \
                patch.object(timer, 'run', return_value=timer.sp.CompletedProcess([], 0, 'x:0.0\t%9\n', '')):
            with self.assertRaisesRegex(timer.TimerError, 'No tmux pane'):
                timer.resolve_target('s:0.0')
            with self.assertRaisesRegex(timer.TimerError, 'no recognized'):
                timer.resolve_target('%9')

    def test_cancel_json_requires_yes(self):
        with patch.object(timer, 'queue', return_value={'7': '7 line'}):
            timer.state_init()
            timer.save(timer.STATE / 'a.json', dict(self.pane, job_id='7', created=1, epoch=2, message='m'))
            code, out, _ = self.call('cancel', '7', '--json')
        self.assertEqual((code, json.loads(out)['error']['code']), (2, 'usage'))
