"""
Commands to slow-control devices (the Manager's part that sends): one at a
time across all devices, each checked against its interlocks on the last
readings with its port held, sent once, never retried, and followed by a
read; and Connect, one more try at a device another computer held.
"""

import logging
import threading
from typing import Any, Dict, Optional

from . import daqmx, interlocks, transport
from .base import DeviceError, DeviceRefused, check_params

logger = logging.getLogger(__name__)

# Held while a command is checked and sent (see act).
_commands = threading.Lock()
# A trip waits this much longer for the port: a power cycle (at most 10 s) ends first.
PROTECTIVE_EXTRA_S = 15.0


class Commands:
    """Mixed into service.Manager."""

    def act(self, device_id: str, action: str, params: Dict[str, Any], who: str = '',
            confirm: Optional[str] = None, protective: bool = False) -> Dict[str, Any]:
        """`protective`: a trip releasing a relay (protection.py): no typed
        name, no interlock (closing is always allowed)."""
        device = self.get(device_id)
        if device is None:
            raise service.SlowControlError('No such device.', 404)
        spec = self._specs(device).action(action)
        if spec is None:
            raise service.SlowControlError(f'{device["label"]} has no action "{str(action)[:30]}".', 404)
        try:
            values = check_params(spec, params or {})
        except DeviceRefused as e:
            raise service.SlowControlError(str(e))
        # A dangerous command names what it is for (the device, or the valve
        # or relay of a chassis), as the page asks the person to type it: a
        # script or a stale page cannot send it by mistake.
        target = self.confirm_word(device, spec)
        if not protective and spec.danger and ' '.join(str(confirm or '').split()).casefold() != \
                ' '.join(target.split()).casefold():
            what = 'the device name' if target == device['label'] else f'"{target}"'
            raise service.SlowControlError(f'{spec.label} needs {what} as confirmation: send '
                                   f'"confirm": "{target}".', 400, 'confirm')
        if not device['enabled']:
            raise service.SlowControlError(f'Reading is off for {device["label"]}. Switch it on first.', 409)
        if not protective:
            held = self.guard.blocks(device_id, action)
            if held:
                raise service.SlowControlError(held, 409, 'tripped')
        else:
            # A trip only releases a relay: checked on the setup as it is now.
            from .protection import safe_actions
            if action not in safe_actions((device.get('config') or {}).get('outputs') or []):
                raise service.SlowControlError(f'{action} does not release a relay: not sent by a trip.', 409)
        port = device['port']
        if protective:
            # A trip judges no interlock: it does not wait for the queue of
            # people's commands, only for the port, long enough for a power cycle.
            return self._act_held(device_id, action, values, who, spec, port, protective)
        # One command at a time across devices: an interlock reading another
        # device must not pass while a command to that device is under way.
        if not _commands.acquire(timeout=service.PORT_WAIT_S):
            raise service.SlowControlError('Another command is being sent. Nothing was sent.', 409)
        try:
            return self._act_held(device_id, action, values, who, spec, port, protective)
        finally:
            _commands.release()

    def connect(self, device_id: str, take_over: bool = False) -> Dict[str, Any]:
        """One more try at a device held by another computer (a cDAQ reserved
        elsewhere): one attempt; it stays "in use elsewhere" if still held.
        `take_over`: a cDAQ is taken from the other computer (once). Nothing
        is written to it either way."""
        device = self.get(device_id)
        if device is None:
            raise service.SlowControlError('No such device.', 404)
        if not device['enabled']:
            raise service.SlowControlError(f'Reading is off for {device["label"]}. Switch it on first.', 409)
        if take_over:
            if not daqmx.handles(device['port']):
                raise service.SlowControlError(f'{device["label"]} is not a chassis: nothing to take over.', 400)
            daqmx.allow_take_over(device['port'])
        rt = self.runtime.setdefault(device_id, service._Runtime())
        rt.busy = rt.released = False
        with service._port_for_request(device['port']):
            self.poll(device_id)
        with self.lock:
            if self.running:
                self._start_device(device)
            return self.describe(device)

    def release(self, device_id: str) -> Dict[str, Any]:
        """Give a chassis back so another computer can reserve it: reading
        stops, the reservation is dropped, nothing is written. Connect or Take
        over reserves it again."""
        device = self.get(device_id)
        if device is None:
            raise service.SlowControlError('No such device.', 404)
        port = device['port']
        if not daqmx.handles(port):
            raise service.SlowControlError(f'{device["label"]} is not a chassis: nothing to release.', 400)
        rt = self.runtime.setdefault(device_id, service._Runtime())
        with self.lock:
            rt.busy = True              # the reading loop leaves it alone from now
            thread = self._signal_stop(device_id)
        self._join([thread])
        if not _commands.acquire(timeout=service.PORT_WAIT_S):
            raise service.SlowControlError('A command is being sent. Try again.', 409)
        try:
            with transport.port_lock(port):
                if transport.references(port):
                    raise service.SlowControlError(f'{device["label"]} is still in use. Try again.', 409)
                daqmx.release(port)
        except (service.SlowControlError, DeviceError) as e:
            rt.busy = False             # still ours: read as before
            with self.lock:
                if self.running and device['enabled']:
                    self._start_device(device)
            raise e if isinstance(e, service.SlowControlError) else \
                service.SlowControlError(f'{device["label"]} not released: {e}', 502)
        finally:
            _commands.release()
        self.forget_readings(device_id)
        rt.released = True
        rt.error = 'Released: another computer may reserve it. Connect or Take over to take it back.'
        with self.lock:
            if self.running and device['enabled']:
                self._start_device(device)      # waits for Connect
            return self.describe(device)

    def confirm_word(self, device: Dict[str, Any], spec) -> str:
        if getattr(spec, 'reading', ''):
            return self.reading_label(device, spec.reading, next(
                (r.label for r in self._specs(device).readings() if r.id == spec.reading), device['label']))
        return device['label']

    def _act_held(self, device_id: str, action: str, values: Dict[str, float], who: str, spec,
                  port: str, protective: bool = False) -> Dict[str, Any]:
        wait = service.PORT_WAIT_S + (PROTECTIVE_EXTRA_S if protective else 0)
        with service._port_for_request(port, wait):
            # The device as it is now: a setup changed since the request came
            # in is the one used, or the command is refused.
            device = self.get(device_id)
            rt = self.runtime.get(device_id)
            if device is None or device['port'] != port or self._specs(device).action(action) != spec:
                raise service.SlowControlError('The device changed meanwhile: nothing was sent. Try again.', 409)
            if not device['enabled']:
                raise service.SlowControlError(f'Reading is off for {device["label"]}. Nothing was sent.', 409)
            # Checked here, with the port held: the last read is the one that counts.
            if rt is None or not rt.connected or self._stale(device):
                raise service.SlowControlError(f'{device["label"]} has not answered recently: nothing was sent.', 409)
            # Interlocks, on the last readings: one that cannot be checked refuses.
            refusal = None if protective else interlocks.refusal(self, device, self._specs(device).requirements(action))
            if refusal:
                raise service.SlowControlError(f'{spec.label} refused: {refusal} Nothing was sent.', 409, 'interlock')
            # The trips again, here: a danger that came while the command waited
            # for the port (a power cycle, a read) refuses it as well.
            held = None if protective else self.guard.blocks(device_id, action)
            if held:
                raise service.SlowControlError(f'{held} Nothing was sent.', 409, 'tripped')
            try:
                link = transport.acquire(port, self._settings(device))
            except DeviceError as e:
                raise service.SlowControlError(f'{device["label"]}: {e}. Nothing was sent.', 409)
            driver = self._driver_on(device, link)
            if action.endswith('_cycle'):
                # Before switching on again: the "on" rules and the trips, on the
                # readings as they are after the wait (the vacuum may have gone).
                on = action[:-len('_cycle')] + '_on'
                driver.before_on = lambda: (interlocks.refusal(self, device, self._specs(device).requirements(on))
                                            or self.guard.blocks(device_id, on))
            try:
                said = driver.act(action, values)
            except DeviceRefused as e:
                result = {'ok': False, 'message': f'{device["label"]} refused: {e}'}
                # A power cycle stopped half way wrote its "off": read again, so
                # what comes next (a trip, an interlock) sees it.
                if action.endswith('_cycle'):
                    try:
                        self.poll(device_id)
                    except Exception:
                        logger.exception(f"slow control: {device['label']}: reading after {action} failed")
            except Exception as e:
                # Not retried: whether it arrived is unknown, and a second
                # start or stop is not what was asked. What may be left on the
                # line is thrown away, and no command goes until a read succeeds.
                if not isinstance(e, (DeviceError, OSError)):
                    logger.exception(f"slow control: {device['label']}: {action} failed")
                link.discard_input()
                rt.connected = False
                result = {'ok': False, 'message': f'{device["label"]} did not answer the command ({e}). '
                                                  'Check its state before trying again.'}
            else:
                result = {'ok': True, 'message': said}
                # Read again before the port is given back: the next command's
                # interlocks see what this one did, not the reading before it.
                try:
                    self.poll(device_id)
                except Exception:
                    logger.exception(f"slow control: {device['label']}: reading after {action} failed")
            finally:
                transport.release(port)
        rt.last_action = {'action': action, 'label': spec.label, 'by': who, 'at': self.clock(), **result}
        return result


from . import service  # noqa: E402  (service imports this module first)
