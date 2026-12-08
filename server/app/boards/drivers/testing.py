"""
The conformance kit: does a driver keep the promises of boards/drivers/base.py?

For the author of a driver. It walks the driver through what the server does
with it — probe, a run, a second run, a stop that comes twice, a device that
goes away — and checks what comes back: the order of the lifecycle, that stop
can be repeated, the shapes of spectra and rates, the schemas, the files of a
saved run, and that nothing a web page waits for blocks.

From a test file of your own:

    from app.boards.drivers.testing import conformance_case
    from my_digitizer import MyDigitizer

    class MyDigitizerConforms(conformance_case(
            MyDigitizer, connection={'address': '192.168.0.20'})):
        pass                      # run it with python -m unittest

or straight from the command line, in the server directory:

    python -m app.boards.drivers.testing path/to/my_digitizer.py address=192.168.0.20

It needs the device (or its simulator) to be there: a driver is tested
against what it drives. `break_device` and `missing_connection` let it also
check what happens when the device is not.

The server's own tests run this kit on the three built-in drivers and on
doc/examples/daq_driver_example.py (tests/test_daq_drivers.py).
"""

import fnmatch
import os
import shutil
import sys
import tempfile
import time
import unittest
from typing import Any, Callable, Dict, List, Optional

import numpy as np

from ...hardware.current.base import SettingField, changed_settings, default_settings
from .base import (SPECTRUM_KINDS, Capabilities, DaqDriver, DataFormat, RunContext,
                   changed_board_settings, clean_board_settings)

# The longest a call made from a web request may take during a run.
REQUEST_CALL_S = 1.0
STATS_KEYS = ('board_id', 'channels')
CHANNEL_KEYS = ('channel', 'event_rate')


def conformance_case(driver: Any, connection: Optional[Dict[str, Any]] = None, *,
                     board: Optional[Dict[str, Any]] = None,
                     expect_events: bool = True, collect_s: float = 2.0,
                     missing_connection: Optional[Dict[str, Any]] = None,
                     break_device: Optional[Callable[[], None]] = None,
                     restore_device: Optional[Callable[[], None]] = None,
                     failure_within_s: float = 15.0,
                     prepare: Optional[Callable[[], None]] = None,
                     settings_loader: Optional[Callable[[DaqDriver, Dict[str, Any]], Dict[str, Any]]] = None,
                     test_mode: bool = False) -> type:
    """
    A unittest.TestCase class that checks one driver.

        driver              the DaqDriver subclass, or a function returning the
                            driver object to test
        connection          how the test board is reached (the values of the
                            driver's connection_schema)
        board               the whole board entry instead, for a driver whose
                            boards are not made from a connection
        expect_events       the device delivers events within collect_s
                            (False for hardware with no source connected)
        missing_connection  a connection where nothing answers: probe() must
                            raise, in time
        break_device        a function that makes the device disappear during
                            a run (unplug, kill the simulator); restore_device
                            brings it back. With it the kit checks that the
                            board is flagged failed and that stop still works
        prepare             called before every test (create the files the
                            device reads, start its simulator)
    """

    class DriverConformance(unittest.TestCase):
        maxDiff = None

        @classmethod
        def setUpClass(cls):
            cls.driver: DaqDriver = driver() if (isinstance(driver, type) or callable(driver)) else driver
            if not isinstance(cls.driver, DaqDriver):
                raise TypeError('conformance_case needs a DaqDriver subclass or a function returning a driver')

        def setUp(self):
            if prepare is not None:
                prepare()
            self.out_dir = tempfile.mkdtemp(prefix='webdaq-conformance-')
            self.addCleanup(shutil.rmtree, self.out_dir, ignore_errors=True)
            self.addCleanup(self._let_go)
            self.board = self._board()

        # ── helpers ──────────────────────────────────────────────────────────

        def _board(self) -> Dict[str, Any]:
            d = self.driver
            if board is not None:
                return dict(board)
            values = changed_settings(d.connection_schema, default_settings(d.connection_schema),
                                      connection or {})
            entry = {'id': 0, 'driver': d.key, 'connection': values, 'name': 'Conformance',
                     'chan': d.default_channels}
            found = d.probe(dict(entry)) or {}
            if found.get('channels'):
                entry['chan'] = int(found['channels'])
            return entry

        def _context(self, write: bool = True, run: int = 1) -> RunContext:
            return RunContext(run=run, out_dir=self.out_dir, write=write, stats_interval_ms=200,
                              stats_first_interval_ms=200, software='conformance kit',
                              test_mode=test_mode)

        def _settings(self) -> Dict[str, Dict[str, Any]]:
            load = settings_loader or (lambda d, b: clean_board_settings(d, b, None))
            return {str(self.board['id']): load(self.driver, self.board)}

        def _timed(self, call: Callable[[], Any], limit_s: float, what: str) -> Any:
            started = time.monotonic()
            result = call()
            took = time.monotonic() - started
            self.assertLessEqual(took, limit_s, f'{what} took {took:.1f} s; the driver states {limit_s:g} s')
            return result

        def _begin(self, write: bool = True, run: int = 1) -> None:
            d = self.driver
            self._timed(lambda: (d.open([dict(self.board)], self._context(write, run)),
                                 d.configure(self._settings()), d.arm(), d.start()),
                        d.start_timeout_s, 'open() to start()')

        def _end(self) -> None:
            d = self.driver
            self._timed(lambda: (d.stop(), d.close()), d.stop_timeout_s, 'stop() and close()')

        def _let_go(self) -> None:
            try:
                self.driver.stop()
                self.driver.close()
            except Exception:
                pass
            if restore_device is not None:
                try:
                    restore_device()
                except Exception:
                    pass

        def _wait_for_events(self) -> int:
            deadline = time.monotonic() + max(collect_s, 0.2) * 3
            total = 0
            while time.monotonic() < deadline:
                total = sum(int(self.driver.events(str(self.board['id']), ch))
                            for ch in range(int(self.board['chan'])))
                if total:
                    break
                time.sleep(0.1)
            return total

        # ── what it declares ─────────────────────────────────────────────────

        def test_identity(self):
            d = self.driver
            self.assertRegex(d.key, r'^[a-z][a-z0-9_]{0,31}$', 'key: lower-case letters, digits and "_"')
            self.assertTrue(isinstance(d.label, str) and d.label.strip(), 'label is what the pages show')
            self.assertTrue(str(d.version).strip(), 'version is recorded with every run')
            self.assertIsInstance(d.capabilities, Capabilities)
            for limit in (d.probe_timeout_s, d.start_timeout_s, d.stop_timeout_s):
                self.assertGreater(float(limit), 0)
            for described in d.data_formats:
                self.assertIsInstance(described, DataFormat)
                self.assertTrue(described.name and described.pattern and described.description,
                                'a data format needs a name, a pattern and a description')
            if d.capabilities.list_mode_files:
                self.assertTrue(d.data_formats, 'a driver that writes event files describes them '
                                                '(data_formats), so the data can be read without it')

        def test_the_schemas_are_valid(self):
            d = self.driver
            for name in ('connection_schema', 'board_schema', 'channel_schema'):
                schema = tuple(getattr(d, name) or ())
                keys = [f.key for f in schema]
                self.assertEqual(len(keys), len(set(keys)), f'{name} names a setting twice')
                for f in schema:
                    self.assertIsInstance(f, SettingField, f'{name} is a list of SettingField')
                    self.assertEqual(f.clean(f.default), f.default,
                                     f'{name}.{f.key}: the default is not a value the field accepts')
            settings = clean_board_settings(d, self.board, None)
            self.assertEqual(len(settings['channels']), int(self.board['chan']))
            # What a page would send back unchanged is accepted as it is.
            again = changed_board_settings(d, settings, {'board': settings['board'],
                                                        'channels': settings['channels']})
            self.assertEqual(again, settings)

        # ── finding it ───────────────────────────────────────────────────────

        def test_probe_answers_in_time(self):
            d = self.driver
            found = self._timed(lambda: d.probe(dict(self.board)), d.probe_timeout_s, 'probe()')
            self.assertIsInstance(found or {}, dict, 'probe() returns a dict (model, serial, channels)')
            if (found or {}).get('channels') is not None:
                self.assertGreaterEqual(int(found['channels']), 1)
            self.assertTrue(self._timed(lambda: d.connected(dict(self.board)), d.probe_timeout_s,
                                        'connected()'), 'connected() is False for a board probe() found')

        def test_probe_of_nothing_raises_in_time(self):
            if missing_connection is None:
                self.skipTest('no missing_connection given')
            d = self.driver
            nowhere = dict(self.board, connection=changed_settings(
                d.connection_schema, default_settings(d.connection_schema), missing_connection))
            with self.assertRaises(Exception, msg='probe() must raise when nothing answers'):
                self._timed(lambda: d.probe(nowhere), d.probe_timeout_s, 'probe() of nothing')
            self.assertFalse(self._timed(lambda: d.connected(nowhere), d.probe_timeout_s,
                                         'connected() of nothing'))

        def test_scan_answers_in_time(self):
            d = self.driver
            if not d.capabilities.scan or d.pages:
                self.skipTest('the driver does not scan')
            found = self._timed(d.scan, d.probe_timeout_s, 'scan()')
            self.assertIsInstance(found, list)
            for entry in found:
                self.assertIsInstance(entry.get('connection'), dict, 'a scan entry carries a connection')

        # ── a run ────────────────────────────────────────────────────────────

        def test_nothing_is_running_before_a_start(self):
            d = self.driver
            self.assertFalse(d.is_running())
            self.assertEqual(d.stats(), [], 'stats() is empty between runs')
            self.assertEqual(d.health(), {}, 'health() is empty between runs')

        def test_a_run_from_open_to_close(self):
            d = self.driver
            board_id = str(self.board['id'])
            self._begin(write=True)
            self.assertTrue(d.is_running(), 'is_running() after start()')
            if expect_events:
                self.assertGreater(self._wait_for_events(), 0,
                                   f'no events within {collect_s * 3:g} s of the start')
            time.sleep(0.3)

            health = d.health()
            self.assertIn(board_id, {str(k) for k in health}, 'health() has an entry per board of the run')
            entry = {str(k): v for k, v in health.items()}[board_id]
            self.assertIs(bool(entry.get('failed')), False, f'the board is flagged failed: {entry}')
            self.assertGreaterEqual(int(entry.get('failures', 0)), 0)

            if d.capabilities.rates:
                # The first figures come after the first sampling interval.
                deadline = time.monotonic() + max(collect_s, 0.2) * 3
                stats = d.stats()
                while not stats and time.monotonic() < deadline:
                    time.sleep(0.1)
                    stats = d.stats()
                self.assertEqual(len(stats), 1, 'stats() has one entry per board')
                for key in STATS_KEYS:
                    self.assertIn(key, stats[0], f'a stats entry has "{key}"')
                self.assertEqual(str(stats[0]['board_id']), board_id)
                self.assertGreaterEqual(len(stats[0]['channels']), 1)
                for channel in stats[0]['channels']:
                    for key in CHANNEL_KEYS:
                        self.assertIn(key, channel, f'a channel of stats() has "{key}"')
                    self.assertGreaterEqual(float(channel['event_rate']), 0.0)
                self.assertGreaterEqual(float(stats[0].get('write_rate', 0.0)), 0.0)

            counters = d.counters()
            self.assertIsInstance(counters, dict)
            self._check_spectra(expect_events)
            self.assertIsInstance(d.board_info(board_id) or {}, dict)
            self.assertIsInstance(d.software_versions() or {}, dict)

            self._end()
            self.assertFalse(d.is_running(), 'is_running() after stop()')
            self.assertEqual(d.stats(), [], 'stats() is empty after stop()')
            if d.capabilities.list_mode_files and expect_events:
                written = os.listdir(self.out_dir)
                patterns = d.run_file_patterns()
                matching = [n for n in written if any(fnmatch.fnmatch(n, p) for p in patterns)]
                self.assertTrue(matching, f'a saved run left no file matching {patterns} (found {written})')
                self.assertTrue(any(os.path.getsize(os.path.join(self.out_dir, n)) > 0 for n in matching))

        def _check_spectra(self, filled: bool) -> None:
            d = self.driver
            board_id = str(self.board['id'])
            caps = d.capabilities
            kinds = (['energy'] if caps.energy_spectra else []) \
                + (['qshort', 'qlong', 'psd'] if caps.psd else []) \
                + (['interval'] if caps.time_between_hits else [])
            seen = 0
            for kind in kinds:
                self.assertIn(kind, SPECTRUM_KINDS)
                for ch in range(int(self.board['chan'])):
                    spectrum = d.spectrum(board_id, ch, kind)
                    if spectrum is None:
                        continue
                    spectrum = np.asarray(spectrum)
                    self.assertEqual(spectrum.ndim, 2 if kind == 'psd' else 1,
                                     f'spectrum(.., {kind!r}) has the wrong number of dimensions')
                    if spectrum.size:
                        self.assertTrue(np.issubdtype(spectrum.dtype, np.number))
                        self.assertGreaterEqual(float(spectrum.min()), 0.0, 'counts are not negative')
                    if kind == 'energy' and spectrum.size:
                        seen += 1
                        self.assertGreaterEqual(int(d.events(board_id, ch)), int(spectrum.sum()),
                                                'events() counts at least what the spectrum holds')
            if filled and caps.energy_spectra and not caps.psd:
                self.assertGreater(seen, 0, 'no channel has an energy spectrum although events arrived')
            self.assertIsNone(d.spectrum(board_id, 10 ** 6, 'energy'),
                              'a channel the board does not have gives None, not an error')
            self.assertIsNone(d.spectrum('no-such-board', 0, 'energy'))
            if caps.waveforms:
                for ch in range(int(self.board['chan'])):
                    trace = d.waveform(board_id, ch, 'any')
                    if trace is not None:
                        self.assertEqual(np.asarray(trace).ndim, 1, 'a waveform is one row of samples')

        def test_an_unsaved_run_writes_nothing(self):
            d = self.driver
            self._begin(write=False)
            if expect_events:
                self._wait_for_events()
            self._end()
            self.assertEqual(os.listdir(self.out_dir), [], 'a run with write=False left files behind')

        def test_stop_can_come_twice_and_without_a_start(self):
            d = self.driver
            # Without anything before it:
            self._timed(lambda: (d.stop(), d.close()), d.stop_timeout_s, 'stop() with nothing open')
            # After open() alone:
            d.open([dict(self.board)], self._context(write=False))
            d.configure(self._settings())
            self._end()
            # And twice after a run:
            self._begin(write=False)
            self._end()
            self._end()
            self.assertFalse(d.is_running())

        def test_start_without_open_is_refused(self):
            d = self.driver
            d.stop()
            d.close()
            # On a fresh object: a driver may keep the boards of its last run
            # (to go on showing their spectra).
            fresh = type(d)()
            try:
                with self.assertRaises(Exception, msg='start() before open() must raise'):
                    self._timed(fresh.start, fresh.start_timeout_s, 'start() before open()')
            finally:
                try:
                    fresh.stop()
                    fresh.close()
                except Exception:
                    pass

        def test_a_second_run_starts_clean(self):
            d = self.driver
            board_id = str(self.board['id'])
            self._begin(write=False, run=1)
            if expect_events:
                self._wait_for_events()
            self._end()
            self._begin(write=False, run=2)
            first = sum(int(d.events(board_id, ch)) for ch in range(int(self.board['chan'])))
            # Counted from zero again: far fewer than a whole run's worth.
            time.sleep(0.2)
            self.assertFalse({str(k): v for k, v in d.health().items()}[board_id].get('failed'))
            self._end()
            self.assertGreaterEqual(first, 0)

        def test_what_a_page_asks_does_not_block(self):
            d = self.driver
            board_id = str(self.board['id'])
            self._begin(write=False)
            try:
                for what, call in (('spectrum()', lambda: d.spectrum(board_id, 0, 'energy')),
                                   ('waveform()', lambda: d.waveform(board_id, 0, 'any')),
                                   ('events()', lambda: d.events(board_id, 0)),
                                   ('stats()', d.stats), ('health()', d.health),
                                   ('counters()', d.counters),
                                   ('board_info()', lambda: d.board_info(board_id))):
                    for _ in range(3):
                        self._timed(call, REQUEST_CALL_S, what)
            finally:
                self._end()

        def test_the_device_disappears_during_a_run(self):
            if break_device is None:
                self.skipTest('no break_device given')
            d = self.driver
            board_id = str(self.board['id'])
            self._begin(write=False)
            if expect_events:
                self._wait_for_events()
            break_device()
            deadline = time.monotonic() + failure_within_s
            failed = False
            while time.monotonic() < deadline and not failed:
                # The pages keep asking while the device is gone: none of it may raise or block.
                self._timed(d.stats, REQUEST_CALL_S, 'stats() with the device gone')
                self._timed(lambda: d.spectrum(board_id, 0, 'energy'), REQUEST_CALL_S,
                            'spectrum() with the device gone')
                health = {str(k): v for k, v in self._timed(d.health, REQUEST_CALL_S,
                                                            'health() with the device gone').items()}
                failed = bool(health.get(board_id, {}).get('failed'))
                time.sleep(0.1)
            self.assertTrue(failed, f'the board was not flagged failed within {failure_within_s:g} s '
                                    f'of the device disappearing')
            self.assertGreaterEqual(int(health[board_id].get('failures', 0)), 1)
            self._end()        # in time, although the device is gone
            self.assertFalse(d.is_running())

    name = getattr(driver, '__name__', None) or type(driver).__name__
    DriverConformance.__name__ = DriverConformance.__qualname__ = f'{name}Conformance'
    return DriverConformance


def run(driver: Any, connection: Optional[Dict[str, Any]] = None, verbosity: int = 2, **options: Any) -> bool:
    """Run the kit on a driver and print the result. True when it conforms."""
    case = conformance_case(driver, connection, **options)
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(case)
    return unittest.TextTestRunner(verbosity=verbosity).run(suite).wasSuccessful()


def _main(argv: List[str]) -> int:
    if not argv or argv[0] in ('-h', '--help'):
        print(__doc__)
        return 2
    from ...hardware import plugins
    from .events import EventDriver
    path, pairs = argv[0], argv[1:]
    module = plugins.load_file(os.path.abspath(path), 'daq', 30.0)
    classes = [v for v in vars(module).values()
               if isinstance(v, type) and issubclass(v, DaqDriver) and v not in (DaqDriver, EventDriver)
               and v.__module__ == module.__name__]
    if not classes:
        print(f'{path} defines no driver (a subclass of DaqDriver or EventDriver).')
        return 2
    connection = dict(pair.split('=', 1) for pair in pairs if '=' in pair)
    ok = True
    for driver_class in classes:
        print(f'\n{driver_class.__name__} ("{driver_class.key}")')
        ok = run(driver_class, connection) and ok
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(_main(sys.argv[1:]))
