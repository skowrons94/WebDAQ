"""
Round-11 fixes to the settings-file layer and alert routing.

- A settings file saved in Latin-1 (not UTF-8) is damage like any other: set
  aside and restored from its last good copy, never an exception that stops
  startup or a page (alerts, run parameters, DAQ settings).
- Saving a destination routes rules that reach nobody to it only on its FIRST
  set-up, and never touches page-only rules or rules whose destination is
  merely switched off.
- Webhook settings keep a last good copy (.bak) and are private.
- Two requests repairing the same damaged file at once restore it once.
"""

import json
import os
import threading
import time
import unittest
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_experiment_access import InItsOwnExperiment

LATIN1 = '{"rules": [{"name": "Beam \xb5A"}]}'.encode('latin-1')


class Latin1Files(InItsOwnExperiment):
    def _damage(self, path, good):
        from app.utils import conf_files
        conf_files.save_json(path, good, indent=4)
        with open(path, 'wb') as f:
            f.write(LATIN1)

    def test_load_json_sets_aside_and_restores(self):
        from app.utils import conf_files
        path = os.path.join('conf', 'histograms.json')
        self._damage(path, {'histograms': [1]})
        self.assertEqual(conf_files.load_json(path, {}), {'histograms': [1]})
        found = conf_files.problems()
        self.assertEqual((len(found), found[0]['restored']), (1, True))
        self.assertIn('UTF-8', found[0]['reason'])
        with open(path) as f:
            self.assertEqual(json.load(f), {'histograms': [1]})

    def test_without_a_copy_the_default_is_used(self):
        from app.utils import conf_files
        path = os.path.join('conf', 'histograms.json')
        with open(path, 'wb') as f:
            f.write(LATIN1)
        self.assertEqual(conf_files.load_json(path, {'histograms': []}), {'histograms': []})
        self.assertEqual(len(conf_files.problems()), 1)

    def test_alert_rules_survive(self):
        from app.services.alerting import AlertManager, AlertSources
        good = {'rules': [{'id': 'r1', 'name': 'Boards', 'type': 'board_failure', 'enabled': True,
                           'transports': [], 'params': {}}]}
        self._damage(os.path.join('conf', 'alerts.json'), good)
        manager = AlertManager(sources=AlertSources(), transports={})
        self.assertEqual([r['name'] for r in manager.get_rules()], ['Boards', 'Run problem'])

    def test_run_parameters_survive(self):
        from app.services import run_fields
        good = {'fields': [{'key': 'target', 'label': 'Target', 'type': 'text'}]}
        self._damage(os.path.join('conf', 'run_fields.json'), good)
        self.assertEqual([f['key'] for f in run_fields.load_all()['fields']], ['target'])

    def test_daq_settings_survive(self):
        from app.utils import conf_files
        import logging
        from app.boards.manager import BoardManager
        path = os.path.join('conf', 'settings.json')
        with open(path) if os.path.exists(path) else open(os.devnull) as f:
            text = f.read()
        good = json.loads(text) if text.strip() else {'boards': [], 'run': 7}
        good['run'] = 7
        conf_files.save_json(path, good, indent=4)
        with open(path, 'wb') as f:
            f.write(LATIN1)
        manager = BoardManager.__new__(BoardManager)
        manager.logger = logging.getLogger('test')
        manager._state_file_lock = threading.Lock()
        manager.daq_state = {}
        manager.cleanup = lambda: None
        state = manager._load_or_create_state()
        self.assertEqual(state['run'], 7)


class Transport:
    def __init__(self, enabled=False, configured=False):
        self.enabled = enabled
        self.configured = configured

    def is_configured(self):
        return self.configured

    def format(self, title, lines):
        return title

    def send_message(self, message):
        return True


class FirstSetUpRouting(InItsOwnExperiment):
    def _manager(self, rules, **transports):
        from app.services.alerting import AlertManager, AlertSources
        manager = AlertManager(sources=AlertSources(), transports=transports)
        manager.rules = rules
        return manager

    @staticmethod
    def _rule(name, transports, enabled=True):
        return {'id': name, 'name': name, 'type': 'board_failure', 'enabled': enabled,
                'transports': transports, 'params': {}}

    def test_only_the_rule_that_reached_nobody_is_routed(self):
        telegram, email, zulip = Transport(), Transport(), Transport(enabled=False, configured=True)
        manager = self._manager([self._rule('default', ['telegram']),     # names nothing set up
                                 self._rule('page only', []),             # page-only on purpose
                                 self._rule('zulip off', ['zulip'])],     # set up, switched off
                                telegram=telegram, email=email, zulip=zulip)
        before, ready = manager.configured_transports(), manager.delivering_transports()
        email.enabled = email.configured = True                          # the first set-up
        self.assertEqual(manager.route_orphans_to('email', before, ready), ['default'])
        by_name = {r['name']: r['transports'] for r in manager.rules}
        self.assertEqual(by_name, {'default': ['telegram', 'email'], 'page only': [], 'zulip off': ['zulip']})

    def test_a_second_save_routes_nothing(self):
        telegram, email = Transport(), Transport(enabled=True, configured=True)
        manager = self._manager([self._rule('default', ['telegram'])], telegram=telegram, email=email)
        before = manager.configured_transports()                         # email already set up
        self.assertEqual(manager.route_orphans_to('email', before, manager.delivering_transports()), [])
        self.assertEqual(manager.rules[0]['transports'], ['telegram'])

    def test_saved_first_then_switched_on_as_the_page_does(self):
        # r12 review: the page saves a destination (off) and switches it on
        # in a second request; by then it counts as set up.
        telegram, email = Transport(), Transport(enabled=False, configured=False)
        manager = self._manager([self._rule('default', ['telegram'])], telegram=telegram, email=email)
        before, ready = manager.configured_transports(), manager.delivering_transports()
        email.configured = True                                          # Save: set up, still off
        self.assertEqual(manager.route_orphans_to('email', before, ready), [])
        before, ready = manager.configured_transports(), manager.delivering_transports()
        email.enabled = True                                             # the switch
        self.assertEqual(manager.route_orphans_to('email', before, ready), ['default'])
        self.assertEqual(manager.rules[0]['transports'], ['telegram', 'email'])

    def test_a_save_of_a_destination_already_delivering_routes_nothing(self):
        telegram, email = Transport(), Transport(enabled=True, configured=True)
        manager = self._manager([self._rule('default', ['telegram'])], telegram=telegram, email=email)
        before, ready = manager.configured_transports(), manager.delivering_transports()
        self.assertEqual(manager.route_orphans_to('email', before, ready), [])

    def test_the_routes_pass_what_was_set_up_before(self):
        from app.routes import notifications
        with open(notifications.__file__, encoding='utf-8') as f:
            source = f.read()
        self.assertEqual(source.count("route_orphans_to("), source.count("configured_transports()"))
        self.assertEqual(source.count("route_orphans_to("), source.count("delivering_transports()"))
        self.assertNotIn("route_orphans_to('email')", source)


class WebhookSettings(InItsOwnExperiment):
    def test_a_save_keeps_a_private_last_good_copy(self):
        from app.services.webhook_notifier import WebhookNotifier
        path = os.path.join('conf', 'webhook.json')
        notifier = WebhookNotifier(path=path)
        notifier.enabled = True
        notifier._save()
        with open(path + '.bak') as f:
            self.assertEqual(json.load(f)['enabled'], True)
        if os.name == 'posix':
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)


class OneRepairAtATime(InItsOwnExperiment):
    def test_two_readers_of_a_damaged_file_restore_it_once(self):
        from app.utils import conf_files
        path = os.path.join('conf', 'histograms.json')
        conf_files.save_json(path, {'histograms': [1]})
        with open(path, 'w') as f:
            f.write('{"histograms": [')
        real = conf_files.set_aside

        def slow(*a, **k):
            time.sleep(0.2)            # the window in which a second reader came in
            return real(*a, **k)

        results = []
        with mock.patch.object(conf_files, 'set_aside', side_effect=slow):
            threads = [threading.Thread(target=lambda: results.append(conf_files.load_json(path, {})))
                       for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(results, [{'histograms': [1]}] * 2)
        self.assertEqual(len(conf_files.problems()), 1)
        with open(path) as f:
            self.assertEqual(json.load(f), {'histograms': [1]})



class Peek(InItsOwnExperiment):
    """A reader that is not the file's owner reads without repairing it."""
    def test_a_damaged_file_is_read_from_its_last_good_copy_and_left_alone(self):
        import glob
        from app.utils import conf_files
        path = os.path.join('conf', 'peeked.json')
        conf_files.save_json(path, {'running': True})
        with open(path, 'w') as f:
            f.write('{"running": ')
        before = len(conf_files.problems())
        self.assertEqual(conf_files.peek(path), {'running': True})
        with open(path) as f:
            self.assertEqual(f.read(), '{"running": ')               # not repaired
        self.assertEqual(glob.glob(path + '.unreadable-*'), [])
        self.assertEqual(len(conf_files.problems()), before)
        os.remove(path + '.bak')
        self.assertEqual(conf_files.peek(path, {}), {})


if __name__ == '__main__':
    unittest.main()
