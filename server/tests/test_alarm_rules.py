"""
The general rule, the alarms it raises, and where their messages go.

Everything here runs on a clock the test moves and on series the test makes
up: a rule that needs "two minutes" gets two minutes in a microsecond, and
what fires is the same on every computer. Three layers are checked:

* alarm_rules.py on its own — the condition, the duration, the margin, the
  preview over a stored series;
* the alert manager with such a rule — one alarm per episode, its states,
  its repeats, what a restart keeps;
* alert_delivery.py — routing by severity, quiet hours, the mute, the flood
  guard, a transport that keeps failing.

And one thing that must never change: a rule file written before any of this
existed loads as it is and behaves as it did.
"""

import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime

from app.services import alarm_rules, alarm_sources, alarms as alarm_store, alert_delivery
from app.services.alarm_rules import CLEAR, FIRE, RETIRE, Reading, RuleError
from app.services.alerting import (BEAM_CURRENT, BOARD_FAILURE, GRAPHITE_METRIC, MEASUREMENT,
                                   STALLED_BUFFERS, AlertConfigError, AlertManager, AlertSources)

RUNNING = {'running': True, 'run_number': 7, 'run_type': 'longrun'}
STOPPED = {'running': False, 'run_number': None, 'run_type': None}


def rule_params(**given):
    return alarm_rules.clean_params(dict({'source': 'metric', 'metric': 'lab.pressure'}, **given))


def walk(params, values, step=10.0, start=0.0, context=RUNNING, state=None):
    """Feed a rule one value per step; answers [(time, verdict)] of what it said."""
    state = {} if state is None else state
    said = []
    for index, value in enumerate(values):
        now = start + index * step
        reading = None if value == 'unknown' else Reading(value, now if value is not None else None)
        verdict = alarm_rules.evaluate(params, state, reading, now, context)
        if verdict:
            said.append((now, verdict))
    return said


class ConditionTests(unittest.TestCase):
    def test_above_fires_at_once_when_no_duration_is_asked(self):
        params = rule_params(condition='above', threshold=5, seconds=0)
        self.assertEqual(walk(params, [1, 2, 6, 7, 1]), [(20.0, FIRE), (40.0, CLEAR)])

    def test_the_condition_has_to_hold_for_the_whole_duration(self):
        params = rule_params(condition='above', threshold=5, seconds=120)
        # Twelve steps of 10 s above the limit: fires at the 120th second.
        self.assertEqual(walk(params, [9] * 20), [(120.0, FIRE)])

    def test_a_dip_back_restarts_the_duration(self):
        params = rule_params(condition='above', threshold=5, seconds=60)
        values = [9] * 5 + [1] + [9] * 5      # 50 s, back, 40 s: never 60 s in a row
        self.assertEqual(walk(params, values), [])

    def test_below(self):
        params = rule_params(condition='below', threshold=0.5, seconds=20)
        self.assertEqual(walk(params, [3, 0, 0, 0, 3]), [(30.0, FIRE), (40.0, CLEAR)])

    def test_outside_a_band(self):
        params = rule_params(condition='outside', low=1, high=2, seconds=0)
        self.assertEqual(walk(params, [1.5, 0.9, 1.5, 2.1, 1.5]),
                         [(10.0, FIRE), (20.0, CLEAR), (30.0, FIRE), (40.0, CLEAR)])

    def test_equals_a_state(self):
        params = alarm_rules.clean_params({'source': 'run_state', 'condition': 'equals', 'equals': 0,
                                           'seconds': 30})
        self.assertEqual(walk(params, [1, 0, 0, 0, 0, 1]), [(40.0, FIRE), (50.0, CLEAR)])

    def test_a_margin_keeps_a_value_on_its_limit_from_flapping(self):
        without = rule_params(condition='above', threshold=5, seconds=0)
        with_margin = rule_params(condition='above', threshold=5, seconds=0, hysteresis=1)
        wobble = [4.9, 5.1, 4.9, 5.1, 4.9, 5.1, 4.9, 3.9]
        self.assertEqual(len([v for _, v in walk(without, wobble) if v == FIRE]), 3)
        # With a margin of 1 the alarm clears only at 4 or less: one episode.
        self.assertEqual(walk(with_margin, wobble), [(10.0, FIRE), (70.0, CLEAR)])

    def test_clearing_can_be_asked_to_hold_too(self):
        params = rule_params(condition='above', threshold=5, seconds=0, clear_seconds=30)
        # Back for 20 s, out again, then back for good: one alarm, cleared 30 s after.
        said = walk(params, [9, 1, 1, 9, 1, 1, 1, 1])
        self.assertEqual(said, [(0.0, FIRE), (70.0, CLEAR)])

    def test_changed_by_more_than_a_percentage_within_a_time(self):
        params = rule_params(condition='changed', percent=20, within_seconds=60, seconds=0)
        slow = [100 + i for i in range(30)]                 # 1 % per step: never 20 % in a minute
        self.assertEqual(walk(params, slow), [])
        jump = [100, 100, 100, 130, 130, 130, 130, 130, 130, 130, 130]
        said = walk(params, jump)
        self.assertEqual(said[0], (30.0, FIRE))
        # Once the old value has left the window the change is over.
        self.assertEqual(said[1], (90.0, CLEAR))

    def test_a_change_from_zero_counts_as_a_change(self):
        params = rule_params(condition='changed', percent=50, within_seconds=60, seconds=0)
        self.assertEqual(walk(params, [0, 0, 3])[0], (20.0, FIRE))

    def test_no_data_counts_from_the_last_point(self):
        params = rule_params(condition='no_data', no_data_seconds=60, seconds=0)
        state = {}
        self.assertIsNone(alarm_rules.evaluate(params, state, Reading(1.0, 100.0), 100.0, RUNNING))
        self.assertIsNone(alarm_rules.evaluate(params, state, Reading(None, None), 150.0, RUNNING))
        self.assertEqual(alarm_rules.evaluate(params, state, Reading(None, None), 160.0, RUNNING), FIRE)
        self.assertEqual(state['value'], 60.0)
        # A point arrives: over.
        self.assertEqual(alarm_rules.evaluate(params, state, Reading(2.0, 200.0), 200.0, RUNNING), CLEAR)

    def test_no_data_for_a_value_never_seen_counts_from_the_first_look(self):
        params = rule_params(condition='no_data', no_data_seconds=30, seconds=0)
        self.assertEqual(walk(params, [None, None, None, None]), [(30.0, FIRE)])

    def test_a_stale_point_is_no_data(self):
        params = rule_params(condition='no_data', no_data_seconds=60, seconds=0)
        state = {}
        # The store still answers with a point, but it is two minutes old.
        self.assertEqual(alarm_rules.evaluate(params, state, Reading(1.0, 0.0), 120.0, RUNNING), FIRE)

    def test_unknown_is_neither_good_nor_bad(self):
        params = rule_params(condition='above', threshold=5, seconds=20)
        # Could not ask in the middle of an excursion: the count goes on.
        self.assertEqual(walk(params, [9, 'unknown', 9]), [(20.0, FIRE)])
        # Could not ask while alarming: it does not clear.
        self.assertEqual(walk(params, [9, 9, 9, 'unknown', 'unknown']), [(20.0, FIRE)])
        # "Asked, nothing there" is unknown for a value condition too.
        self.assertEqual(walk(params, [9, 9, 9, None, None]), [(20.0, FIRE)])

    def test_a_rule_that_cannot_measure_remembers_since_when(self):
        params = rule_params(condition='above', threshold=5)
        state = {}
        alarm_rules.evaluate(params, state, None, 50.0, RUNNING)
        alarm_rules.evaluate(params, state, None, 80.0, RUNNING)
        self.assertEqual(state['unmeasured_since'], 50.0)
        alarm_rules.evaluate(params, state, Reading(1.0, 90.0), 90.0, RUNNING)
        self.assertIsNone(state['unmeasured_since'])


class WhenItAppliesTests(unittest.TestCase):
    def test_only_during_a_run(self):
        params = rule_params(condition='below', threshold=1, seconds=0, applies='run')
        self.assertEqual(walk(params, [0, 0], context=STOPPED), [])
        self.assertEqual(walk(params, [0, 0], context=RUNNING), [(0.0, FIRE)])

    def test_only_outside_a_run(self):
        params = rule_params(condition='below', threshold=1, seconds=0, applies='no_run')
        self.assertEqual(walk(params, [0], context=RUNNING), [])
        self.assertEqual(walk(params, [0], context=STOPPED), [(0.0, FIRE)])

    def test_only_for_some_run_types(self):
        params = rule_params(condition='below', threshold=1, seconds=0, applies='run_types',
                             run_types=['longrun', 'scan'])
        self.assertEqual(walk(params, [0], context=dict(RUNNING, run_type='background')), [])
        self.assertEqual(walk(params, [0], context=dict(RUNNING, run_type='scan')), [(0.0, FIRE)])
        self.assertEqual(walk(params, [0], context=STOPPED), [])

    def test_the_end_of_the_run_ends_a_run_only_alarm_without_a_recovery(self):
        params = rule_params(condition='below', threshold=1, seconds=0, applies='run')
        state = {}
        self.assertEqual(walk(params, [0], state=state), [(0.0, FIRE)])
        self.assertEqual(alarm_rules.evaluate(params, state, Reading(0, 10), 10, STOPPED), RETIRE)
        self.assertFalse(state['latched'])
        # And the next run starts with a clean count.
        self.assertEqual(alarm_rules.evaluate(params, state, Reading(0, 20), 20, RUNNING), FIRE)


class RuleCheckingTests(unittest.TestCase):
    def test_what_is_missing_gets_its_default(self):
        params = alarm_rules.clean_params({'source': 'beam_current'})
        self.assertEqual(params['condition'], 'above')
        self.assertEqual(params['seconds'], 60)
        self.assertEqual(params['applies'], 'always')

    def test_nonsense_is_refused_in_words(self):
        for given, sentence in [
            ({'source': 'the weather'}, 'Choose what to watch'),
            ({'source': 'metric'}, 'Choose the value'),
            ({'source': 'metric', 'metric': 'a b'}, 'spaces'),
            ({'source': 'metric', 'metric': 'a', 'condition': 'sideways'}, 'condition'),
            ({'source': 'metric', 'metric': 'a', 'threshold': 'high'}, 'number'),
            ({'source': 'metric', 'metric': 'a', 'threshold': float('nan')}, 'number'),
            ({'source': 'metric', 'metric': 'a', 'threshold': True}, 'number'),
            ({'source': 'metric', 'metric': 'a', 'condition': 'outside', 'low': 2, 'high': 1}, 'below the upper'),
            ({'source': 'metric', 'metric': 'a', 'condition': 'outside', 'low': 1, 'high': 2,
              'hysteresis': 0.6}, 'never clear'),
            ({'source': 'metric', 'metric': 'a', 'condition': 'changed', 'percent': 0}, 'more than 0'),
            ({'source': 'metric', 'metric': 'a', 'seconds': -5}, 'between'),
            ({'source': 'metric', 'metric': 'a', 'seconds': 10 ** 9}, 'week'),
            ({'source': 'metric', 'metric': 'a', 'hysteresis': -1}, 'negative'),
            ({'source': 'metric', 'metric': 'a', 'applies': 'run_types'}, 'run type'),
            ({'source': 'metric', 'metric': 'a', 'applies': 'sometimes'}, 'applies'),
            ({'source': 'metric', 'metric': 'a', 'colour': 'red'}, "no setting called 'colour'"),
            ({'source': 'metric', 'metric': 'a', 'message': 'x' * 501}, '500'),
            ({'source': 'channel_rate', 'board': '0'}, 'channel'),
            ({'source': 'channel_rate', 'board': '', 'channel': 1}, 'board'),
            ({'source': 'run_state', 'condition': 'above'}, 'cannot be watched'),
            ({'source': 'run_state', 'condition': 'equals', 'equals': 5}, 'one of'),
            ({'source': 'disk_free', 'measure': 'furlongs'}, 'measured in'),
            ('a string', 'object'),
        ]:
            with self.assertRaises(RuleError, msg=given) as refused:
                alarm_rules.clean_params(given)
            self.assertIn(sentence, str(refused.exception), given)

    def test_a_margin_is_dropped_where_it_means_nothing(self):
        params = rule_params(condition='no_data', hysteresis=3)
        self.assertEqual(params['hysteresis'], 0.0)

    def test_every_ready_made_rule_is_a_rule(self):
        self.assertEqual({t['key'] for t in alarm_rules.TEMPLATES},
                         {'rate_zero', 'disk_full', 'no_beam', 'board_disconnected', 'long_run'})
        for template in alarm_rules.TEMPLATES:
            params = alarm_rules.clean_params(template['rule']['params'])
            self.assertIn(template['rule']['severity'], alarm_rules.SEVERITIES)
            self.assertIn(params['condition'], alarm_rules.SOURCES[params['source']]['conditions'])

    def test_the_message_template(self):
        params = rule_params(condition='above', threshold=5, unit='mbar', seconds=120)
        fields = alarm_rules.message_fields('Pressure', 'critical', params, 7.25, 42, 130)
        text = alarm_rules.render_message(
            '{name}: {value} {unit} in run {run} ({condition}, for {duration}) [{severity}] {nonsense} {',
            fields)
        self.assertEqual(text, 'Pressure: 7.25 mbar in run 42 (above 5 mbar, for 2 min) [critical] '
                               '{nonsense} {')
        # Without a run the sentence still reads.
        self.assertIn('run none', alarm_rules.render_message(
            'run {run}', alarm_rules.message_fields('P', 'info', params, 1, None, 0)))

    def test_a_template_cannot_reach_into_the_program(self):
        self.assertEqual(alarm_rules.render_message('{value.__class__} {0} {value!r}', {'value': 1}),
                         '{value.__class__} {0} {value!r}')

    def test_the_default_message_says_what_and_how_long(self):
        params = rule_params(condition='below', threshold=2, unit='V', seconds=60)
        lines = alarm_rules.default_lines(params, 1.5, 65)
        self.assertEqual(lines[0], 'Lab.pressure is 1.5 V, below 2 V')
        self.assertEqual(lines[1], 'It has been so for 65 s')
        silent = rule_params(condition='no_data', no_data_seconds=300)
        self.assertEqual(alarm_rules.default_lines(silent, 600, 0)[0], 'Lab.pressure has sent no data for 10 min')


class PreviewTests(unittest.TestCase):
    """"With the last 24 hours this rule would have fired N times"."""

    def series(self, values, step=30.0):
        return [(index * step, value) for index, value in enumerate(values)]

    def test_it_counts_the_episodes_not_the_points(self):
        params = rule_params(condition='above', threshold=5, seconds=60)
        values = [1] * 20 + [9] * 10 + [1] * 20 + [9] * 10 + [1] * 20 + [9] + [1] * 20
        result = alarm_rules.preview(params, self.series(values), 0.0, len(values) * 30.0)
        # Two excursions of five minutes; the single point is too short.
        self.assertEqual(result['fired'], 2)
        self.assertEqual(len(result['episodes']), 2)
        self.assertEqual(result['episodes'][0]['start'], 20 * 30.0 + 60.0)
        self.assertEqual(result['episodes'][0]['end'], 30 * 30.0)
        self.assertFalse(result['active_at_end'])
        self.assertEqual(result['points'], len(values))

    def test_it_agrees_with_the_watcher_step_for_step(self):
        params = rule_params(condition='above', threshold=5, seconds=90, hysteresis=1, clear_seconds=60)
        import random
        chooser = random.Random(7)
        values = [chooser.choice([3, 4.5, 5.5, 7]) for _ in range(400)]
        watched = [v for _, v in walk(params, values, step=30.0) if v == FIRE]
        result = alarm_rules.preview(params, self.series(values), 0.0, 400 * 30.0, step=30.0)
        self.assertEqual(result['fired'], len(watched))
        self.assertGreater(result['fired'], 0)

    def test_a_gap_in_the_series_is_no_data(self):
        params = rule_params(condition='no_data', no_data_seconds=300, seconds=0)
        points = [(t, 1.0) for t in range(0, 3600, 30)] + [(t, 1.0) for t in range(7200, 9000, 30)]
        result = alarm_rules.preview(params, points, 0.0, 9000.0)
        self.assertEqual(result['fired'], 1)
        self.assertAlmostEqual(result['episodes'][0]['start'], 3570 + 300, delta=80)
        self.assertEqual(result['episodes'][0]['end'], 7200.0)

    def test_a_gap_is_not_a_low_value(self):
        params = rule_params(condition='below', threshold=5, seconds=0)
        points = [(0.0, 9.0), (30.0, 9.0), (3600.0, 9.0)]
        self.assertEqual(alarm_rules.preview(params, points, 0.0, 3600.0)['fired'], 0)

    def test_a_run_only_rule_is_tried_on_the_runs_only(self):
        params = rule_params(condition='below', threshold=1, seconds=60, applies='run')
        values = [0.0] * 240                         # zero for two hours
        runs = [{'start': 600.0, 'end': 1800.0, 'run_number': 1, 'run_type': 'longrun'},
                {'start': 3600.0, 'end': 5400.0, 'run_number': 2, 'run_type': 'background'}]
        result = alarm_rules.preview(params, self.series(values), 0.0, 7200.0, runs)
        self.assertEqual(result['fired'], 2)
        self.assertEqual([e['end'] for e in result['episodes']], [1800.0, 5400.0])
        typed = rule_params(condition='below', threshold=1, seconds=60, applies='run_types',
                            run_types=['background'])
        self.assertEqual(alarm_rules.preview(typed, self.series(values), 0.0, 7200.0, runs)['fired'], 1)

    def test_a_long_run_is_found_from_the_runs_alone(self):
        params = alarm_rules.clean_params({'source': 'run_duration', 'condition': 'above',
                                           'threshold': 60, 'seconds': 0, 'applies': 'run'})
        runs = [{'start': 0.0, 'end': 1800.0, 'run_number': 1, 'run_type': 'scan'},
                {'start': 3600.0, 'end': 3600.0 + 3 * 3600.0, 'run_number': 2, 'run_type': 'longrun'}]
        result = alarm_rules.preview(params, None, 0.0, 6 * 3600.0, runs)
        self.assertEqual(result['fired'], 1)
        self.assertAlmostEqual(result['episodes'][0]['start'], 3600.0 + 3600.0, delta=61)
        self.assertIsNone(result['points'])

    def test_an_alarm_still_on_at_the_end_is_said_to_be(self):
        params = rule_params(condition='above', threshold=5, seconds=0)
        result = alarm_rules.preview(params, self.series([1, 1, 9, 9, 9]), 0.0, 150.0)
        self.assertEqual(result['fired'], 1)
        self.assertTrue(result['active_at_end'])

    def test_an_empty_series_fires_nothing_for_a_value_rule(self):
        self.assertEqual(alarm_rules.preview(rule_params(), [], 0.0, 86400.0)['fired'], 0)

    def test_a_day_of_one_second_data_stays_cheap(self):
        params = rule_params(condition='above', threshold=5, seconds=10)
        result = alarm_rules.preview(params, [(t, 1.0) for t in range(0, 86400, 10)], 0.0, 86400.0)
        self.assertEqual(result['fired'], 0)


# ── The manager ──────────────────────────────────────────────────────────────

class FakeTransport:
    def __init__(self, name, works=True):
        self.name = name
        self.works = works
        self.messages = []
        self.alerts = []
        self.last_error = ''

    def format(self, title, lines):
        return f"{title}: " + ' | '.join(lines)

    def send_message(self, message):
        self.messages.append(message)
        if not self.works:
            self.last_error = 'the line is dead'
        return self.works


class ManagerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='webdaq-alarms-')
        self.cwd = os.getcwd()
        os.chdir(self.tmp)
        # The history is one object for the process: start it empty, here.
        from app.services import alert_log
        alert_log._log = None
        self.addCleanup(setattr, alert_log, '_log', None)
        # 12:00 local time on a fixed day, so that quiet hours can be reasoned about.
        self.now = datetime(2026, 3, 14, 12, 0, 0).timestamp()
        self.running = True
        self.run = 42
        self.run_type = 'longrun'
        self.value = 1.0
        self.readable = True
        self.logged = []
        self.acted = []
        self.telegram = FakeTransport('telegram')
        self.email = FakeTransport('email')
        self.mgr = self.manager()
        self.mgr.rules = []

    def manager(self):
        sources = AlertSources(
            board_diagnostics=lambda: {},
            is_running=lambda: self.running,
            run_number=lambda: self.run,
            beam_current=lambda: None,
            metric_value=lambda path: None,
            run_type=lambda: self.run_type,
            read=lambda params, now: (Reading(self.value, now if self.value is not None else None)
                                      if self.readable else None))
        return AlertManager(sources=sources,
                            transports={'telegram': self.telegram, 'email': self.email},
                            clock=lambda: self.now,
                            logbook=self._log, run_action=self._act)

    def _log(self, alarm):
        self.logged.append(dict(alarm))
        return alarm.get('logbook_entry') or f"entry-{alarm['id']}"

    def _act(self, action, alarm):
        self.acted.append((action, alarm['id']))
        return 'Run 42 was stopped.' if action == 'stop_run' else 'Run 42 was flagged bad.'

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def add(self, **rule):
        params = dict({'source': 'metric', 'metric': 'lab.pressure', 'condition': 'above',
                       'threshold': 5, 'seconds': 0, 'poll_seconds': 2}, **rule.pop('params', {}))
        return self.mgr.add_rule(dict({'type': MEASUREMENT, 'name': 'Pressure',
                                       'transports': ['telegram'], 'params': params}, **rule))

    def tick(self, seconds=10.0, value='same'):
        if value != 'same':
            self.value = value
        self.now += seconds
        return self.mgr.evaluate()

    def active(self):
        return self.mgr.list_alarms()['active']

    def history(self):
        return self.mgr.list_alarms()['history']


class MeasurementRuleTests(ManagerCase):
    def test_one_alarm_per_episode_with_its_message(self):
        self.add(params={'seconds': 60, 'unit': 'mbar'})
        self.assertEqual(self.tick(value=1), [])
        self.tick(value=9)
        for _ in range(5):
            self.assertEqual(self.tick(), [])          # not yet a minute
        sent = self.tick()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]['severity'], 'warning')
        self.assertEqual(sent[0]['lines'][0], 'Lab.pressure is 9 mbar, above 5 mbar')
        self.assertIn('During run 42', sent[0]['lines'][-1])
        for _ in range(20):
            self.assertEqual(self.tick(), [])          # still high: said once
        self.assertEqual(len(self.telegram.messages), 1)
        cleared = self.tick(value=1)
        self.assertTrue(cleared[0]['recovery'])
        self.assertIn('back to normal', cleared[0]['title'])
        self.assertEqual(len(self.telegram.messages), 2)

    def test_the_persons_own_message_with_the_value_and_the_run(self):
        self.add(params={'message': 'Pressure at {value} {unit} in run {run}!', 'unit': 'mbar'})
        sent = self.tick(value=7.5)
        self.assertEqual(sent[0]['lines'][0], 'Pressure at 7.5 mbar in run 42!')

    def test_flapping_is_one_alarm_with_a_margin_and_a_clear_time(self):
        self.add(params={'seconds': 20, 'hysteresis': 1, 'clear_seconds': 30})
        wobble = [5.2, 4.8, 5.3, 4.7, 5.4, 4.6] * 10
        sent = []
        self.tick(value=5.5)
        self.tick()
        sent += self.tick()
        for value in wobble:
            sent += self.tick(value=value)
        self.assertEqual(len(sent), 1)
        self.assertEqual(len(self.active()), 1)
        self.assertEqual(len(self.history()), 0)

    def test_without_them_a_flapping_value_still_cannot_flood(self):
        """The floor under everything: the same rule is not announced twice
        within a minute, whatever its settings."""
        self.add()
        for index in range(30):
            self.tick(seconds=2, value=9 if index % 2 == 0 else 1)
        alerts = [m for m in self.telegram.messages if 'back to normal' not in m]
        self.assertLessEqual(len(alerts), 2)

    def test_no_data(self):
        self.add(params={'condition': 'no_data', 'no_data_seconds': 60})
        self.tick(value=1.0)
        self.value = None
        for _ in range(5):
            self.assertEqual(self.tick(), [])
        sent = self.tick()
        self.assertEqual(sent[0]['lines'][0], 'Lab.pressure has sent no data for 60 s')
        cleared = self.tick(value=2.0)
        self.assertEqual(cleared[0]['lines'][0], 'Lab.pressure is sending data again')

    def test_a_source_that_cannot_be_asked_raises_nothing_and_says_so(self):
        rule = self.add()
        self.readable = False
        for _ in range(10):
            self.assertEqual(self.tick(value=99), [])
        status = [r for r in self.mgr.get_status()['rules'] if r['id'] == rule['id']][0]
        self.assertTrue(status['unmeasured'])
        self.assertEqual(status['severity'], 'warning')

    def test_it_is_not_read_more_often_than_asked(self):
        asked = []
        self.mgr.sources._read = lambda params, now: asked.append(now) or Reading(1.0, now)
        self.add(params={'poll_seconds': 30})
        for _ in range(12):
            self.tick(seconds=5)
        self.assertEqual(len(asked), 2)

    def test_only_during_runs_of_a_type(self):
        self.add(params={'applies': 'run_types', 'run_types': ['longrun']})
        self.run_type = 'background'
        self.assertEqual(self.tick(value=9), [])
        self.run_type = 'longrun'
        self.assertEqual(len(self.tick()), 1)
        # The run ends: the alarm ends with it, with no "back to normal".
        self.running = False
        self.assertEqual(self.tick(), [])
        self.assertEqual(self.active(), [])
        self.assertEqual(self.history()[0]['clear_reason'], 'it no longer applies')
        self.assertEqual(len(self.telegram.messages), 1)

    def test_a_rule_is_refused_with_the_rule_builders_words(self):
        with self.assertRaises(AlertConfigError) as refused:
            self.add(params={'condition': 'outside', 'low': 3, 'high': 1})
        self.assertIn('lower limit', str(refused.exception))
        with self.assertRaises(AlertConfigError):
            self.add(severity='catastrophic')
        with self.assertRaises(AlertConfigError):
            self.add(repeat_seconds=-1)
        with self.assertRaises(AlertConfigError):
            self.add(on_critical='explode')
        with self.assertRaises(AlertConfigError):
            self.add(name='x' * 200)

    def test_a_rule_without_a_name_is_named_after_what_it_watches(self):
        rule = self.mgr.add_rule({'type': MEASUREMENT, 'params': {'source': 'disk_free', 'condition': 'below',
                                                                  'threshold': 10}})
        self.assertEqual(rule['name'], 'Free disk space')

    def test_the_rule_survives_a_restart_as_it_was_saved(self):
        saved = self.add(severity='critical', repeat_seconds=600, on_critical='stop_run',
                         params={'hysteresis': 0.5, 'message': 'Über 5 µA'})
        again = self.manager().get_rules()
        # With the Run problem rule every set of rules has (round 16, M11).
        self.assertEqual([r for r in again if r['type'] != 'run_problem'], [saved])


class AlarmStateTests(ManagerCase):
    def test_active_then_acknowledged_then_cleared(self):
        self.add(severity='critical')
        self.tick(value=9)
        alarm = self.active()[0]
        self.assertEqual((alarm['state'], alarm['severity'], alarm['run_number']), ('active', 'critical', 42))
        self.assertEqual(alarm['started_at'], self.now)

        self.now += 180
        taken = self.mgr.acknowledge(alarm['id'], 'oleg', 'venting the line')
        self.assertEqual((taken['state'], taken['acknowledged_by'], taken['comment']),
                         ('acknowledged', 'oleg', 'venting the line'))
        # Acknowledged is not over: it stays on the list until the value is back.
        self.assertEqual(self.active()[0]['state'], 'acknowledged')

        self.tick(seconds=240, value=1)
        self.assertEqual(self.active(), [])
        over = self.history()[0]
        self.assertEqual((over['state'], over['acknowledged_by']), ('cleared', 'oleg'))
        self.assertEqual(over['cleared_at'], self.now)
        self.assertEqual(alarm_store.story(over),
                         'started 12:00, acknowledged by oleg at 12:03, cleared 12:07')

    def test_an_alarm_nobody_took_says_so(self):
        self.add()
        self.tick(value=9)
        self.tick(seconds=300, value=1)
        self.assertEqual(alarm_store.story(self.history()[0]),
                         'started 12:00, cleared 12:05, not acknowledged by anyone')

    def test_an_alarm_that_is_over_cannot_be_acknowledged(self):
        self.add()
        self.tick(value=9)
        alarm = self.active()[0]
        self.tick(value=1)
        self.assertIsNone(self.mgr.acknowledge(alarm['id'], 'oleg'))
        self.assertIsNone(self.mgr.acknowledge('no-such-alarm', 'oleg'))

    def test_a_second_acknowledgement_keeps_the_first_name(self):
        self.add()
        self.tick(value=9)
        alarm = self.active()[0]
        self.mgr.acknowledge(alarm['id'], 'oleg')
        again = self.mgr.acknowledge(alarm['id'], 'olga', 'I am on it too')
        self.assertEqual((again['acknowledged_by'], again['comment']), ('oleg', 'I am on it too'))

    def test_it_repeats_while_active_and_stops_when_acknowledged(self):
        self.add(repeat_seconds=300)
        self.tick(value=9)
        self.assertEqual(len(self.telegram.messages), 1)
        for _ in range(29):
            self.tick()                               # 290 s: not yet
        self.assertEqual(len(self.telegram.messages), 1)
        self.tick()
        self.assertEqual(len(self.telegram.messages), 2)
        self.assertIn('still active', self.telegram.messages[1])
        self.assertIn('Still active after 5 min; nobody has acknowledged it.', self.telegram.messages[1])
        for _ in range(30):
            self.tick()
        self.assertEqual(len(self.telegram.messages), 3)
        self.assertEqual(self.active()[0]['notifications'], 3)

        self.mgr.acknowledge(self.active()[0]['id'], 'oleg')
        for _ in range(100):
            self.tick()
        self.assertEqual(len(self.telegram.messages), 3)
        # The record goes on: still listed, and its end is still written.
        self.assertEqual(len(self.active()), 1)
        self.tick(value=1)
        self.assertEqual(self.history()[0]['state'], 'cleared')

    def test_repeats_do_not_bury_the_history(self):
        from app.services.alert_log import get_alert_log
        self.add(repeat_seconds=60)
        self.tick(value=9)
        for _ in range(60):
            self.tick()
        events = get_alert_log().events
        self.assertEqual(len([e for e in events if e['rule_type'] == MEASUREMENT]), 1)

    def test_a_rule_that_never_repeats_says_it_once(self):
        self.add()
        self.tick(value=9)
        for _ in range(500):
            self.tick(seconds=60)
        self.assertEqual(len(self.telegram.messages), 1)

    def test_the_shortest_repeat_is_a_minute(self):
        self.assertEqual(self.add(repeat_seconds=5)['repeat_seconds'], 60)

    def test_a_restart_keeps_the_alarm_and_does_not_announce_it_again(self):
        self.add(repeat_seconds=0)
        self.tick(value=9)
        alarm = self.active()[0]
        self.mgr.acknowledge(alarm['id'], 'oleg')

        self.mgr = self.manager()                      # the server restarts
        self.assertEqual(self.active()[0]['acknowledged_by'], 'oleg')
        for _ in range(10):
            self.assertEqual(self.tick(), [])          # still high: nothing new
        self.assertEqual(len(self.telegram.messages), 1)
        cleared = self.tick(value=1)                   # and it still clears, with its message
        self.assertTrue(cleared[0]['recovery'])
        self.assertEqual(self.history()[0]['id'], alarm['id'])

    def test_switching_the_rule_off_ends_its_alarm(self):
        rule = self.add()
        self.tick(value=9)
        self.mgr.update_rule(rule['id'], {'enabled': False})
        self.tick()
        self.assertEqual(self.active(), [])
        self.assertIn(self.history()[0]['clear_reason'], ('its rule was switched off', 'it no longer applies'))

    def test_deleting_the_rule_ends_its_alarm(self):
        rule = self.add()
        self.tick(value=9)
        self.mgr.delete_rule(rule['id'])
        self.tick()
        self.assertEqual(self.active(), [])
        self.assertEqual(self.history()[0]['clear_reason'], 'its rule was deleted')

    def test_alarms_are_listed_gravest_first(self):
        self.add(name='A warning')
        self.add(name='Something critical', severity='critical')
        self.add(name='For information', severity='info')
        self.tick(value=9)
        self.assertEqual([a['severity'] for a in self.active()], ['critical', 'warning', 'info'])
        summary = self.mgr.summary()
        self.assertEqual(summary['counts'], {'info': 1, 'warning': 1, 'critical': 1})
        self.assertEqual(summary['unacknowledged'], 3)

    def test_the_older_rule_types_raise_alarms_too(self):
        self.mgr.add_rule({'type': BOARD_FAILURE, 'transports': ['telegram']})
        self.mgr.board_failure('3', 'PLL lock lost', run_number=42)
        alarm = self.active()[0]
        self.assertEqual((alarm['subject'], alarm['severity'], alarm['rule_type']), ('3', 'critical', BOARD_FAILURE))
        # It belongs to its run: over when the run is.
        self.running = False
        self.tick()
        self.assertEqual(self.active(), [])
        self.assertEqual(self.history()[0]['clear_reason'], 'the run ended')

    def test_a_board_that_stalls_and_comes_back_is_one_cleared_alarm(self):
        diagnostics = {'0': {'buffers_read': 10}}
        self.mgr.sources.board_diagnostics = lambda: diagnostics
        self.mgr.add_rule({'type': STALLED_BUFFERS, 'transports': ['telegram'], 'params': {'seconds': 30}})
        for _ in range(5):
            self.tick()
        self.assertEqual(self.active()[0]['title'], 'Board stopped producing data')
        diagnostics['0'] = {'buffers_read': 11}
        self.tick()
        self.assertEqual(self.active(), [])
        self.assertEqual(self.history()[0]['clear_reason'], '')

    def test_the_history_is_bounded(self):
        store = alarm_store.AlarmStore(max_history=5)
        for index in range(12):
            store.raise_alarm({'id': f'r{index}', 'type': MEASUREMENT, 'name': 'x'}, '', 't', [], 'info', index)
            store.clear(f'r{index}', '', index + 0.5)
        self.assertEqual(len(store.list_history(100)), 5)
        self.assertEqual(store.list_history(100)[0]['rule_id'], 'r11')

    def test_an_unreadable_alarm_file_does_not_stop_the_watcher(self):
        os.makedirs('conf', exist_ok=True)
        with open('conf/alarms.json', 'w', encoding='utf-8') as f:
            f.write('{ not json')
        self.mgr = self.manager()
        self.add()
        self.assertEqual(len(self.tick(value=9)), 1)


class LogbookAndRunTests(ManagerCase):
    def test_an_alarm_is_written_to_the_logbook_and_finished_there(self):
        self.add(severity='critical')
        self.tick(value=9)
        self.assertEqual(len(self.logged), 1)
        alarm = self.active()[0]
        self.assertEqual(alarm['logbook_entry'], f"entry-{alarm['id']}")
        subject, text = alarm_store.logbook_text(self.logged[0])
        self.assertEqual(subject, 'Alarm: Pressure')
        self.assertIn('Started 12:00, still active.', text)

        self.now += 120
        self.mgr.acknowledge(alarm['id'], 'ana', 'known leak')
        self.tick(seconds=300, value=1)
        self.assertEqual(len(self.logged), 3)
        # Every later write is to the same entry.
        self.assertEqual({entry['logbook_entry'] for entry in self.logged[1:]}, {alarm['logbook_entry']})
        _, text = alarm_store.logbook_text(self.logged[-1])
        self.assertIn('Started 12:00, acknowledged by ana at 12:02, cleared 12:07.', text)
        self.assertIn('Comment: known leak', text)
        self.assertIn('Severity: critical.', text)
        self.assertEqual(text.lower().count('run 42'), 1)

    def test_an_informative_alarm_is_not_worth_a_logbook_entry(self):
        self.add(severity='info')
        self.tick(value=9)
        self.tick(value=1)
        self.assertEqual(self.logged, [])

    def test_the_logbook_entries_can_be_switched_off(self):
        self.mgr.delivery.set_settings({'logbook': False})
        self.add(severity='critical')
        self.tick(value=9)
        self.assertEqual(self.logged, [])

    def test_a_logbook_that_fails_does_not_cost_the_alarm(self):
        def broken(alarm):
            raise RuntimeError('database is locked')
        self.mgr._logbook = broken
        self.add()
        self.assertEqual(len(self.tick(value=9)), 1)
        self.assertEqual(len(self.active()), 1)

    def test_a_critical_alarm_can_stop_the_run(self):
        self.add(severity='critical', on_critical='stop_run')
        self.tick(value=9)
        alarm = self.active()[0]
        self.assertEqual(self.acted, [('stop_run', alarm['id'])])
        self.assertEqual(alarm['action'], 'Run 42 was stopped.')
        self.assertIn('Run 42 was stopped.', alarm_store.logbook_text(self.logged[-1])[1])
        # Once per alarm, not once per pass.
        for _ in range(10):
            self.tick()
        self.assertEqual(len(self.acted), 1)

    def test_or_only_mark_it(self):
        self.add(severity='critical', on_critical='mark_run')
        self.tick(value=9)
        self.assertEqual(self.acted[0][0], 'mark_run')

    def test_only_a_critical_alarm_may_touch_the_run(self):
        rule = self.add(severity='warning', on_critical='stop_run')
        self.assertEqual(rule['on_critical'], 'none')
        self.tick(value=9)
        self.assertEqual(self.acted, [])

    def test_with_no_run_going_there_is_nothing_to_stop(self):
        self.running = False
        self.add(severity='critical', on_critical='stop_run')
        self.tick(value=9)
        self.assertEqual(len(self.active()), 1)
        self.assertEqual(self.acted, [])

    def test_a_stop_that_fails_is_written_down_not_raised(self):
        def cannot(action, alarm):
            raise RuntimeError('the boards did not answer')
        self.mgr._run_action = cannot
        self.add(severity='critical', on_critical='stop_run')
        self.assertEqual(len(self.tick(value=9)), 1)
        self.assertIn('could not', self.active()[0]['action'])


class DeliveryTests(ManagerCase):
    def route(self, name, **route):
        self.mgr.delivery.set_settings({'transports': {name: route}})

    def stored_events(self):
        from app.services.alert_log import get_alert_log
        return get_alert_log().events

    def test_severities_are_routed(self):
        self.route('telegram', severities=['info', 'warning', 'critical'])
        self.route('email', severities=['critical'])
        self.add(name='Small', severity='warning', transports=['telegram', 'email'])
        sent = self.tick(value=9)
        self.assertEqual(sent[0]['results'], {'telegram': True})
        self.assertEqual(len(self.email.messages), 0)
        self.add(name='Grave', severity='critical', transports=['telegram', 'email'])
        self.tick(seconds=10)
        self.assertEqual(len(self.email.messages), 1)
        self.assertIn('Grave', self.email.messages[0])

    def test_why_a_message_was_not_sent_is_kept_with_the_event(self):
        self.route('email', severities=['critical'])
        self.add(severity='warning', transports=['telegram', 'email'])
        self.tick(value=9)
        event = [e for e in self.stored_events() if e['rule_type'] == MEASUREMENT][-1]
        self.assertEqual(event['deliveries'], {'telegram': True})
        self.assertEqual(event['skipped'], {'email': 'not for this severity'})
        self.assertEqual(event['severity'], 'warning')
        self.assertEqual(event['alarm_id'], self.active()[0]['id'])

    def test_quiet_hours_hold_everything_but_the_critical(self):
        self.route('telegram', quiet={'enabled': True, 'start': '11:00', 'end': '13:00'})
        self.add(name='Small', severity='warning')
        self.add(name='Grave', severity='critical')
        self.tick(value=9)                               # 12:00: inside
        self.assertEqual(len(self.telegram.messages), 1)
        self.assertIn('Grave', self.telegram.messages[0])
        # Both alarms are on all the same.
        self.assertEqual(len(self.active()), 2)

    def test_quiet_hours_can_hold_the_critical_too(self):
        self.route('telegram', quiet={'enabled': True, 'start': '11:00', 'end': '13:00',
                                      'except_critical': False})
        self.add(severity='critical')
        self.tick(value=9)
        self.assertEqual(self.telegram.messages, [])

    def test_quiet_hours_pass_midnight(self):
        quiet = {'enabled': True, 'start': '22:00', 'end': '07:00'}
        at = lambda hour, minute=0: datetime(2026, 3, 14, hour, minute).timestamp()   # noqa: E731
        self.assertTrue(alert_delivery.in_quiet_hours(quiet, at(23)))
        self.assertTrue(alert_delivery.in_quiet_hours(quiet, at(3)))
        self.assertTrue(alert_delivery.in_quiet_hours(quiet, at(6, 59)))
        self.assertFalse(alert_delivery.in_quiet_hours(quiet, at(7)))
        self.assertFalse(alert_delivery.in_quiet_hours(quiet, at(12)))
        self.assertFalse(alert_delivery.in_quiet_hours(quiet, at(21, 59)))
        self.assertFalse(alert_delivery.in_quiet_hours(dict(quiet, enabled=False), at(23)))
        self.assertFalse(alert_delivery.in_quiet_hours({'enabled': True, 'start': '08:00', 'end': '08:00'}, at(8)))

    def test_outside_the_quiet_hours_everything_goes(self):
        self.route('telegram', quiet={'enabled': True, 'start': '22:00', 'end': '07:00'})
        self.add(severity='info')
        self.tick(value=9)
        self.assertEqual(len(self.telegram.messages), 1)

    def test_a_mute_for_an_hour_holds_the_messages_not_the_alarms(self):
        self.add(severity='critical', repeat_seconds=600)
        mute = self.mgr.mute('oleg', minutes=60, reason='changing the target')
        self.assertEqual((mute['by'], mute['reason']), ('oleg', 'changing the target'))
        self.assertEqual(mute['until'], self.now + 3600)
        self.tick(value=9)
        self.assertEqual(self.telegram.messages, [])
        self.assertEqual(len(self.active()), 1)
        self.assertEqual(self.mgr.summary()['mute']['by'], 'oleg')
        self.assertEqual(self.stored_events()[-1]['skipped'], {'telegram': 'muted'})

        # The hour passes: the repeat of the alarm that is still on gets through.
        for _ in range(6):
            self.tick(seconds=600)
        self.assertIsNone(self.mgr.mute_state())
        self.assertEqual(len(self.telegram.messages), 1)
        self.assertIn('still active', self.telegram.messages[0])

    def test_a_mute_until_the_run_ends(self):
        self.add()
        self.mgr.mute('oleg', until_run_end=True)
        self.tick(value=9)
        self.assertEqual(self.telegram.messages, [])
        self.assertEqual(self.mgr.mute_state()['run_number'], 42)
        self.running = False
        self.tick()
        self.assertIsNone(self.mgr.mute_state())
        self.assertEqual(self.telegram.messages, [])
        # The alarm is still on; what happens from now on is said again.
        self.running = True
        self.run = 43
        self.tick(seconds=120, value=1)
        self.assertEqual(len(self.telegram.messages), 1)
        self.assertIn('back to normal', self.telegram.messages[0])

    def test_a_mute_until_the_run_ends_also_ends_when_another_run_is_going(self):
        self.mgr.mute('oleg', until_run_end=True)
        self.run = 43                                   # stopped and started between two looks
        self.assertIsNone(self.mgr.mute_state())

    def test_a_mute_until_the_run_ends_needs_a_run(self):
        self.running = False
        with self.assertRaises(alert_delivery.DeliveryError):
            self.mgr.mute('oleg', until_run_end=True)

    def test_a_mute_needs_a_sensible_time(self):
        for minutes in (None, 0, -5, 'an hour', True, 10 ** 9):
            with self.assertRaises(alert_delivery.DeliveryError, msg=minutes):
                self.mgr.mute('oleg', minutes=minutes)

    def test_a_mute_survives_a_restart_and_can_be_lifted(self):
        self.mgr.mute('oleg', minutes=30)
        self.mgr = self.manager()
        self.assertEqual(self.mgr.mute_state()['by'], 'oleg')
        self.assertTrue(self.mgr.delivery.unmute())
        self.assertIsNone(self.manager().mute_state())

    def test_the_flood_guard_then_one_line_about_the_rest(self):
        self.route('telegram', max_per_hour=5)
        for index in range(12):
            self.add(name=f'Rule {index}')
        self.tick(value=9)
        self.assertEqual(len(self.telegram.messages), 5)
        self.assertEqual(self.mgr.delivery.health()['telegram']['suppressed'], 7)
        self.assertEqual(len(self.active()), 12)       # every alarm is on, said or not
        skipped = [e['skipped'].get('telegram') for e in self.stored_events()]
        self.assertEqual(skipped.count('too many messages this hour'), 7)

        for _ in range(10):
            self.tick(seconds=300)                      # 50 minutes: still within the hour
        self.assertEqual(len(self.telegram.messages), 5)
        self.tick(seconds=700)                          # past the hour
        self.assertEqual(len(self.telegram.messages), 6)
        self.assertIn('7 more alarms not sent', self.telegram.messages[5])
        self.assertEqual(self.mgr.delivery.health()['telegram']['suppressed'], 0)
        self.tick(seconds=10)
        self.assertEqual(len(self.telegram.messages), 6)    # said once

    def test_a_transport_that_keeps_failing_turns_amber(self):
        self.telegram.works = False
        for index in range(3):
            self.add(name=f'Rule {index}')
        sent = self.tick(value=9)
        self.assertEqual([alert['results'] for alert in sent], [{'telegram': False}] * 3)
        health = self.mgr.delivery.health()['telegram']
        self.assertTrue(health['failing'])
        self.assertEqual((health['failures'], health['last_error']), (3, 'the line is dead'))
        self.assertEqual(self.mgr.summary()['failing_transports'], ['telegram'])
        self.assertTrue(self.mgr.get_status()['transports_health']['telegram']['failing'])
        # One message that gets through, and it is healthy again.
        self.telegram.works = True
        self.add(name='One more')
        self.tick()
        self.assertFalse(self.mgr.delivery.health()['telegram']['failing'])

    def test_two_failures_are_not_yet_amber(self):
        self.telegram.works = False
        self.add(name='A')
        self.add(name='B')
        self.tick(value=9)
        self.assertFalse(self.mgr.delivery.health()['telegram']['failing'])

    def test_a_transport_that_raises_never_reaches_the_watcher(self):
        def explode(message):
            raise OSError('socket closed')
        self.telegram.send_message = explode
        self.add(transports=['telegram', 'email'])
        sent = self.tick(value=9)
        self.assertEqual(sent[0]['results'], {'telegram': False, 'email': True})
        self.assertEqual(self.mgr.delivery.health()['telegram']['last_error'], 'socket closed')

    def test_a_transport_that_is_switched_off_is_not_a_failing_one(self):
        self.telegram.enabled = False
        self.add()
        sent = self.tick(value=9)
        self.assertEqual(sent[0]['results'], {'telegram': False})
        self.assertEqual(self.telegram.messages, [])
        self.assertEqual(self.mgr.delivery.health()['telegram']['failures'], 0)

    def test_routing_is_checked(self):
        for given in ({'transports': {'pigeon': {}}},
                      {'transports': {'telegram': {'severities': ['loud']}}},
                      {'transports': {'telegram': {'max_per_hour': 0}}},
                      {'transports': {'telegram': {'max_per_hour': 2.5}}},
                      {'transports': {'telegram': {'quiet': {'start': '25:00'}}}},
                      {'transports': {'telegram': {'quiet': 'at night'}}},
                      {'transports': 'all'}, {'logbook': 'yes'}):
            with self.assertRaises(alert_delivery.DeliveryError, msg=given):
                self.mgr.delivery.set_settings(given)

    def test_routing_survives_a_restart(self):
        self.route('email', severities=['critical'], max_per_hour=7,
                   quiet={'enabled': True, 'start': '23:30', 'end': '06:15'})
        route = self.manager().delivery.get_settings()['transports']['email']
        self.assertEqual(route, {'severities': ['critical'], 'max_per_hour': 7,
                                 'quiet': {'enabled': True, 'start': '23:30', 'end': '06:15',
                                           'except_critical': True}})
        # What was not set is as it was: every severity, no quiet hours.
        self.assertEqual(self.manager().delivery.get_settings()['transports']['telegram']['severities'],
                         ['info', 'warning', 'critical'])


class SendingOffTheWatcherThreadTests(unittest.TestCase):
    """With the real arrangement — a queue and a thread per transport — a
    transport that takes its time does not hold whoever asked."""

    def test_a_slow_transport_does_not_block_the_caller(self):
        import threading
        import time
        release = threading.Event()
        sent = []

        class Slow:
            def send_message(self, message):
                release.wait(5)
                sent.append(message)
                return True

        tmp = tempfile.mkdtemp(prefix='webdaq-delivery-')
        try:
            delivery = alert_delivery.Delivery(lambda: {'slow': Slow()}, path=os.path.join(tmp, 'd.json'))
            done = []
            started = time.monotonic()
            results, skipped = delivery.send(['slow'], {'severity': 'critical', 'title': 'T', 'lines': []},
                                             lambda name, ok: done.append((name, ok)))
            self.assertLess(time.monotonic() - started, 0.5)
            self.assertEqual((results, skipped, sent), ({}, {}, []))
            self.assertEqual(delivery.health()['slow']['waiting'], 1)
            release.set()
            self.assertTrue(delivery.wait_idle())
            self.assertEqual((sent, done), (['T\n\n'], [('slow', True)]))
        finally:
            release.set()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_a_queue_that_is_full_counts_as_a_failure_instead_of_growing(self):
        import threading
        release = threading.Event()

        class Stuck:
            def send_message(self, message):
                release.wait(10)
                return True

        tmp = tempfile.mkdtemp(prefix='webdaq-delivery-')
        try:
            delivery = alert_delivery.Delivery(lambda: {'stuck': Stuck()}, path=os.path.join(tmp, 'd.json'))
            delivery.set_settings({'transports': {'stuck': {'max_per_hour': 1000}}})
            refused = 0
            for _ in range(alert_delivery._QUEUE_SIZE + 20):
                results, _ = delivery.send(['stuck'], {'severity': 'critical', 'title': 'T', 'lines': []})
                refused += results.get('stuck') is False
            self.assertGreaterEqual(refused, 18)
            self.assertIn('waiting', delivery.health()['stuck']['last_error'])
        finally:
            release.set()
            shutil.rmtree(tmp, ignore_errors=True)


class RuleFilesFromBeforeTests(unittest.TestCase):
    """conf/alerts.json as it is in an experiment today: four rule types, two
    transports, none of the newer fields."""

    TODAY = {
        "notify_recovery": False,
        "rules": [
            {"id": "5f0c1a2b3c4d", "type": "board_failure", "name": "Board failure",
             "enabled": True, "transports": ["telegram", "zulip"], "params": {}},
            {"id": "0a1b2c3d4e5f", "type": "stalled_buffers", "name": "Board stopped producing data",
             "enabled": True, "transports": ["telegram"], "params": {"seconds": 90}},
            {"id": "aa11bb22cc33", "type": "beam_current", "name": "Beam lost",
             "enabled": True, "transports": ["zulip"],
             "params": {"comparison": "below", "threshold": 0.5, "seconds": 120, "during_run_only": True}},
            {"id": "dd44ee55ff66", "type": "graphite_metric", "name": "Terminal voltage",
             "enabled": False, "transports": ["telegram"],
             "params": {"metric": "accelerator.terminal_voltage", "comparison": "above",
                        "threshold": 395.0, "seconds": 30, "poll_seconds": 30, "during_run_only": False}},
        ],
    }

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='webdaq-old-rules-')
        self.cwd = os.getcwd()
        os.chdir(self.tmp)
        os.makedirs('conf')
        with open('conf/alerts.json', 'w') as f:
            json.dump(self.TODAY, f, indent=4)
        self.now = 1000.0
        self.current = 5.0
        self.telegram, self.zulip = FakeTransport('telegram'), FakeTransport('zulip')
        self.mgr = AlertManager(
            sources=AlertSources(board_diagnostics=lambda: {'0': {'buffers_read': 3}},
                                 is_running=lambda: True, run_number=lambda: 12,
                                 beam_current=lambda: self.current, metric_value=lambda path: 400.0),
            transports={'telegram': self.telegram, 'zulip': self.zulip}, clock=lambda: self.now)

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_every_rule_loads_with_what_it_said(self):
        self.assertEqual(self.mgr.rejected_rules, [])
        self.assertEqual(self.mgr.load_error, '')
        self.assertFalse(self.mgr.notify_recovery)
        loaded = self.mgr.get_rules()
        # And the Run problem rule (round 16, M11), sent where the board failures go.
        self.assertEqual(len(loaded), 5)
        self.assertEqual((loaded[4]['id'], loaded[4]['transports']), ('run_problem', loaded[0]['transports']))
        for before, after in zip(self.TODAY['rules'], loaded):
            for key in ('id', 'type', 'name', 'enabled', 'transports', 'params'):
                self.assertEqual(after[key], before[key], (before['name'], key))

    def test_what_they_did_not_say_is_how_they_always_behaved(self):
        by_type = {rule['type']: rule for rule in self.mgr.get_rules()}
        self.assertEqual({kind: rule['severity'] for kind, rule in by_type.items()},
                         {BOARD_FAILURE: 'critical', STALLED_BUFFERS: 'critical',
                          BEAM_CURRENT: 'warning', GRAPHITE_METRIC: 'warning', 'run_problem': 'critical'})
        for rule in by_type.values():
            self.assertEqual((rule['repeat_seconds'], rule['on_critical']), (0, 'none'))

    def test_loading_does_not_rewrite_the_file(self):
        with open('conf/alerts.json') as f:
            self.assertEqual(json.load(f), self.TODAY)

    def test_they_fire_as_before(self):
        self.current = 0.1
        sent = []
        for _ in range(14):
            self.now += 10
            sent += self.mgr.evaluate()
        self.assertEqual([alert['type'] for alert in sent], [STALLED_BUFFERS, BEAM_CURRENT])
        self.assertEqual(len(self.telegram.messages), 1)
        self.assertEqual(len(self.zulip.messages), 1)
        self.assertIn('Beam current is 0.1 µA, below 0.5 µA', self.zulip.messages[0])
        # Said once, with no routing file anywhere: nothing repeats, nothing is held back.
        for _ in range(200):
            self.now += 10
            self.mgr.evaluate()
        self.assertEqual(len(self.telegram.messages) + len(self.zulip.messages), 2)
        self.assertFalse(os.path.exists('conf/alert_delivery.json'))

    def test_saving_one_keeps_the_others_and_adds_the_new_fields(self):
        self.mgr.update_rule('aa11bb22cc33', {'severity': 'critical', 'repeat_seconds': 300})
        with open('conf/alerts.json', encoding='utf-8') as f:
            stored = json.load(f)
        self.assertEqual([r['id'] for r in stored['rules']], [r['id'] for r in self.TODAY['rules']] + ['run_problem'])
        self.assertEqual(stored['rules'][2]['severity'], 'critical')
        self.assertEqual(stored['rules'][3]['params'], self.TODAY['rules'][3]['params'])
        again = AlertManager(sources=self.mgr.sources, transports={}, clock=lambda: self.now)
        self.assertEqual(again.get_rules(), self.mgr.get_rules())

    def test_a_file_with_a_windows_byte_order_mark_loads(self):
        with open('conf/alerts.json', 'w', encoding='utf-8-sig') as f:
            json.dump(self.TODAY, f)
        again = AlertManager(sources=self.mgr.sources, transports={}, clock=lambda: self.now)
        self.assertEqual(len(again.get_rules()), 5)
        self.assertEqual(again.load_error, '')

    def test_an_alert_log_from_before_still_reads(self):
        from app.services.alert_log import AlertLog
        with open('conf/alert_log.json', 'w') as f:
            json.dump({'events': [{'id': 'abc', 'at': 5.0, 'kind': 'alert', 'title': 'Board failure',
                                   'lines': ['Board 0: PLL'], 'rule_id': '5f0c1a2b3c4d',
                                   'rule_type': 'board_failure', 'subject': '0', 'run_number': 3,
                                   'deliveries': {'telegram': True}, 'seen': False}]}, f)
        log = AlertLog()
        self.assertEqual(log.summary()['unseen'], 1)
        self.assertTrue(log.set_deliveries('abc', {'zulip': False}, {'email': 'muted'}))
        self.assertEqual(log.list_events()[0]['deliveries'], {'telegram': True, 'zulip': False})
        self.assertEqual(log.list_events()[0]['skipped'], {'email': 'muted'})


class LiveSourceTests(unittest.TestCase):
    """The readers behind the sources, with the services replaced by values."""

    def sources(self, **given):
        base = dict(board_diagnostics=lambda: {}, is_running=lambda: True, run_number=lambda: 1,
                    beam_current=lambda: 2.5, metric_value=lambda path: None)
        base.update(given)
        return AlertSources(**base)

    def read(self, sources, now=1000.0, **params):
        return alarm_sources.read(alarm_rules.clean_params(params), now, sources)

    def test_rates(self):
        boards = [{'webdaq_id': '0', 'board_id': 31, 'channels': [
                      {'channel': 0, 'event_rate': 100.0, 'pileup_rate': 1.0},
                      {'channel': 1, 'event_rate': 50.0, 'pileup_rate': 2.0}]},
                  {'webdaq_id': '1', 'board_id': 32, 'channels': [{'channel': 0, 'event_rate': 7.0}]}]
        sources = self.sources(rates=lambda: boards)
        self.assertEqual(self.read(sources, source='board_rate').value, 157.0)
        self.assertEqual(self.read(sources, source='board_rate', board='0').value, 150.0)
        self.assertEqual(self.read(sources, source='board_rate', board='0', rate='pileup_rate').value, 3.0)
        self.assertEqual(self.read(sources, source='channel_rate', board='0', channel=1).value, 50.0)
        # A board that is not there, or no run: nothing to say, not zero.
        self.assertIsNone(self.read(sources, source='board_rate', board='9').value)
        self.assertIsNone(self.read(self.sources(rates=lambda: []), source='board_rate').value)

    def test_the_run(self):
        started = 1000.0 - 90 * 60
        sources = self.sources(run_started_at=lambda: started)
        self.assertEqual(self.read(sources, source='run_state', condition='equals').value, 1.0)
        self.assertEqual(self.read(sources, source='run_duration').value, 90.0)
        stopped = self.sources(is_running=lambda: False, run_started_at=lambda: started)
        self.assertEqual(self.read(stopped, source='run_state', condition='equals').value, 0.0)
        self.assertEqual(self.read(stopped, source='run_duration').value, 0.0)

    def test_the_beam_current(self):
        self.assertEqual(self.read(self.sources(), source='beam_current'), Reading(2.5, 1000.0))
        self.assertEqual(self.read(self.sources(beam_current=lambda: None), source='beam_current'),
                         Reading(None, None))

    def test_the_disk(self):
        reading = self.read(self.sources(), source='disk_free', condition='below')
        self.assertTrue(0 <= reading.value <= 100)
        gigabytes = self.read(self.sources(), source='disk_free', condition='below', measure='gigabytes')
        self.assertGreater(gigabytes.value, 0)
        self.assertIsNone(self.read(self.sources(), source='disk_free', condition='below',
                                    path=os.path.join('no', 'such', 'folder')))

    def test_the_time_since_the_last_event(self):
        counters = {'0': {'buffers_read': 5}, '1': {'buffers_read': 9}}
        sources = self.sources(board_diagnostics=lambda: counters)
        self.assertEqual(self.read(sources, now=100.0, source='since_last_event').value, 0.0)
        self.assertEqual(self.read(sources, now=130.0, source='since_last_event').value, 30.0)
        counters['1'] = {'buffers_read': 10}
        self.assertEqual(self.read(sources, now=140.0, source='since_last_event').value, 0.0)
        self.assertEqual(self.read(sources, now=200.0, source='since_last_event').value, 60.0)
        # A build that reports no counter cannot answer.
        blind = self.sources(board_diagnostics=lambda: {'0': {'buffers_read': None}})
        self.assertIsNone(self.read(blind, source='since_last_event'))

    def test_the_time_since_the_last_backup(self):
        sources = self.sources(last_backup_at=lambda: 1000.0 - 36 * 3600)
        self.assertEqual(self.read(sources, source='since_last_backup').value, 36.0)
        self.assertIsNone(self.read(self.sources(last_backup_at=lambda: None), source='since_last_backup'))

    def test_board_links(self):
        links = {'0': {'connected': True}, '1': {'connected': False}, '2': {'connected': False}}
        sources = self.sources(board_connectivity=lambda: links)
        self.assertEqual(self.read(sources, source='board_link').value, 2.0)
        self.assertEqual(self.read(sources, source='board_link', board='0').value, 0.0)
        self.assertEqual(self.read(sources, source='board_link', board='1').value, 1.0)
        self.assertIsNone(self.read(sources, source='board_link', board='7'))
        self.assertIsNone(self.read(self.sources(board_connectivity=lambda: None), source='board_link'))

    def test_a_reader_that_raises_is_unknown(self):
        def broken():
            raise RuntimeError('caendaq is gone')
        self.assertIsNone(self.sources(rates=broken).read(alarm_rules.clean_params({'source': 'board_rate'}), 1.0))

    def test_a_metric_is_read_from_the_built_in_store_and_previewed_from_it(self):
        import time
        from app.services import metric_store, metrics
        tmp = tempfile.mkdtemp(prefix='webdaq-alarm-store-')
        cwd = os.getcwd()
        os.chdir(tmp)
        os.makedirs('conf')
        metric_store.close_store()
        try:
            now = int(time.time())
            points = [('lab.pressure', 9.0 if 1200 <= age <= 1800 else 1.0, now - age)
                      for age in range(3600, 0, -10)]
            self.assertEqual(metrics.write_builtin(points), len(points))
            self.assertTrue(metric_store.get_store().flush())

            reading = alarm_sources.live_metric_reading('lab.pressure')
            self.assertEqual(reading.value, 1.0)
            self.assertAlmostEqual(reading.at, now - 10, delta=15)
            self.assertEqual(alarm_sources.live_metric_reading('lab.nothing'), Reading(None, None))

            params = alarm_rules.clean_params({'source': 'metric', 'metric': 'lab.pressure',
                                               'condition': 'above', 'threshold': 5, 'seconds': 60})
            series = alarm_sources.history(params, now - 86400, now)
            self.assertGreater(len(series), 200)
            result = alarm_rules.preview(params, series, now - 86400, now)
            self.assertEqual(result['fired'], 1)
            self.assertAlmostEqual(result['episodes'][0]['start'], now - 1800 + 60, delta=30)
        finally:
            metric_store.close_store()
            os.chdir(cwd)
            shutil.rmtree(tmp, ignore_errors=True)

    def test_a_source_without_a_past_says_so(self):
        with self.assertRaises(alarm_sources.NoHistory) as refused:
            alarm_sources.history(alarm_rules.clean_params({'source': 'disk_free', 'condition': 'below'}), 0, 1)
        self.assertIn('watched from the moment you save it', str(refused.exception))


if __name__ == '__main__':
    unittest.main()
