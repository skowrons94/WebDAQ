"""
Saving the RBD 9103 settings from the page must keep the device settings.

The page always sends the port, baudrate and high-speed mode with them, so a
save always reconnects. The reconnect clears the sample heartbeat, and the
device settings were applied only to a device reporting is_connected(): every
save dropped them, and the reconnect sent the old ones again. Seen as "bias on,
Save, and it is back to bias off" (and the same for range, filter and input).
"""

import time
import unittest
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_experiment_access import InItsOwnExperiment
from app.readers.current import rbd9103, service


class FakeSerial:
    """A serial port with an RBD 9103 on it: records commands, streams samples."""

    written = []

    def __init__(self, *args, **kwargs):
        self.is_open = True

    def write(self, data):
        FakeSerial.written.append(data)
        return len(data)

    def readline(self):
        time.sleep(0.02)
        return b'&S=,Range=002nA,+0.0072,nA\r\n' if self.is_open else b''

    def reset_input_buffer(self):
        pass

    def close(self):
        self.is_open = False


def _wait_connected(controller, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline and not controller.is_connected():
        time.sleep(0.02)
    return controller.is_connected()


class RbdSettingsSaveTests(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.make('olek', 'operator')
        self.auth = self.login('olek')
        FakeSerial.written = []
        patches = [mock.patch.object(rbd9103.serial, 'Serial', FakeSerial),
                   mock.patch.dict(service.settings, {'module_type': 'rbd9103'})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

        self.controller = rbd9103.RBD9103Controller(port='/dev/fake-rbd')
        self.controller.settings['bias'] = 'B0'
        self.controller.initialize()
        self.addCleanup(self.controller.disconnect)
        self.addCleanup(lambda: self.controller.is_acquiring and self.controller.stop_acquisition())
        p = mock.patch.object(service, 'controller', self.controller)
        p.start()
        self.addCleanup(p.stop)
        self.assertTrue(_wait_connected(self.controller), "the fake device should be sampling")
        FakeSerial.written = []

    def _save(self, body):
        res = self.client.post('/current/module_settings', json=body, headers=self.auth)
        self.assertEqual(res.status_code, 200, res.get_json())

    def _shown_bias(self):
        res = self.client.get('/current/module_settings', headers=self.auth)
        return res.get_json()['settings']['bias']

    def test_bias_on_survives_a_save_from_the_page(self):
        # Exactly what the Settings page sends.
        self._save({'port': '/dev/fake-rbd', 'baudrate': 57600, 'high_speed': False,
                    'device_settings': {'range': 'R0', 'filter': 'F032',
                                        'input_mode': 'G0', 'bias': 'B1'}})
        self.assertIn(b'&B1\n', FakeSerial.written, "bias on was never sent to the device")
        self.assertNotIn(b'&B0\n', FakeSerial.written, "the old bias was sent again")
        self.assertEqual(self.controller.settings['bias'], 'B1')
        self.assertEqual(self._shown_bias(), 'B1', "the page reloads bias off")

    def test_device_settings_alone_are_sent_without_a_reconnect(self):
        self._save({'device_settings': {'bias': 'B1', 'filter': 'F004'}})
        self.assertIn(b'&B1\n', FakeSerial.written)
        self.assertIn(b'&F004\n', FakeSerial.written)
        self.assertEqual(self._shown_bias(), 'B1')

    def test_settings_saved_while_the_device_is_silent_are_kept_for_later(self):
        self.controller.last_sample_time = 0.0          # not sampling
        with mock.patch.object(self.controller, 'last_sample_time', 0.0), \
                mock.patch.object(type(self.controller), 'is_connected', return_value=False):
            self._save({'device_settings': {'bias': 'B1'}})
        self.assertNotIn(b'&B1\n', FakeSerial.written)
        self.assertEqual(self._shown_bias(), 'B1', "the setting should be stored for the next connect")


if __name__ == '__main__':
    unittest.main()
