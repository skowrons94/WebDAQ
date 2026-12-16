"""
The RBD 9103, a single-channel picoammeter on a serial port.

What is sent to it and read from it is this file's: the port settings, the
commands ('&<command>\n'), the order they are sent in at initialisation, the
reading loop and the parsing of its standard and high-speed messages, and
what happens when the port fails (the loop ends; the module is initialised
again by /current/connect or at the next run start). Each reading
is handed to CurrentModule.add_sample(), which keeps the history, the charge,
the run's current.txt and the Graphite push (as rbd9103.current).
"""

import logging
import os
import threading
import time
from datetime import datetime
from typing import Optional

import serial

from .base import CurrentModule

logger = logging.getLogger(__name__)


# Sample units, in amperes.
_UNITS = {'pA': 1e-12, 'nA': 1e-9, 'uA': 1e-6, 'µA': 1e-6, 'mA': 1e-3}


def list_serial_ports() -> list:
    """
    Enumerate serial ports currently present on the system.

    Uses pyserial's cross-platform port scanner so the UI can offer a pick-list
    of real devices (e.g. /dev/ttyUSB0 on Linux, /dev/tty.usbserial-* on macOS,
    COMx on Windows) instead of asking the user to type a path by hand.

    Returns:
        list[dict]: one entry per port with keys 'device', 'description', 'hwid'.
                    Empty list if scanning fails.
    """
    try:
        from serial.tools import list_ports

        ports = []
        for p in list_ports.comports():
            ports.append({
                'device': p.device,
                'description': (p.description or '').strip(),
                'hwid': (p.hwid or '').strip(),
            })
        # Stable, predictable ordering for the dropdown.
        ports.sort(key=lambda x: x['device'])
        return ports
    except Exception as e:
        logger.warning(f"Failed to list serial ports: {e}")
        return []




class RBD9103Controller(CurrentModule):
    key = 'rbd9103'
    label = 'RBD 9103'
    single_channel = True
    graphite_metric = 'rbd9103.current'

    def __init__(self,
                 port: str = '',
                 baudrate: int = 57600,
                 high_speed: bool = False,
                 graphite_host: str = 'localhost',
                 graphite_port: int = 2003):
        """`baudrate` is not used: the speed follows `high_speed` (_speed).
        `graphite_host`: where a controller used on its own pushes; the
        server points carbon_target at the one of Settings → Monitoring."""
        super().__init__()
        self.logger = logging.getLogger(__name__ + '.RBD9103Controller')

        # Serial configuration
        self.port_name = port
        self.serial_port: Optional[serial.Serial] = None
        self.connection_timeout = 1.0
        self._partial = b''  # the start of a line a read timeout cut
        if graphite_host:
            self.carbon_target = lambda: (graphite_host, graphite_port)

        # Health tracking: a real connection is one where samples actually
        # arrive AND parse correctly. Opening /dev/ttyUSB* succeeds even when
        # no device is on the other end, so 'serial_port.is_open' alone is not
        # enough to call ourselves connected (last_sample_time, data_timeout).
        self._speed(high_speed)

        self.current_range = "AUTO"
        self.current_stability = "S"

        # Device settings (conf/rbd9103.json)
        self.settings = {}
        self.load_settings()

        self.logger.info(f"RBD 9103 controller initialized for device at {port}")

    def set_port(self, port: str) -> None:
        """
        Update the serial port device path.

        Args:
            port: New serial port path
        """
        old_port = self.port_name
        self.port_name = port
        # Wipe the heartbeat so stale samples from the previous port can't keep
        # is_connected() reporting True after a port switch.
        self.last_sample_time = 0.0
        self.logger.info(f"RBD 9103 port changed from {old_port} to {port}")

    def set_baudrate(self, baudrate: int) -> None:
        """
        Update the serial baudrate.

        Args:
            baudrate: New baudrate (typically 57600 or 230400)
        """
        old_baudrate = self.baudrate
        self.baudrate = baudrate
        self.last_sample_time = 0.0
        self.logger.info(f"RBD 9103 baudrate changed from {old_baudrate} to {baudrate}")

    def set_high_speed(self, enable: bool) -> None:
        """
        Enable or disable high-speed mode.

        Args:
            enable: True for high-speed mode (230400 baud), False for standard (57600 baud)
        """
        self._speed(enable)
        self.logger.info(f"RBD 9103 high-speed mode {'enabled' if enable else 'disabled'}")

    def _speed(self, high_speed: bool) -> None:
        """The baud rate and the reading interval of a speed mode: high speed
        is 230400 baud, 10 samples a second; standard 57600, 2."""
        self.high_speed = bool(high_speed)
        self.baudrate = 230400 if high_speed else 57600
        self.sample_interval_s = 0.1 if high_speed else 0.5      # seconds between measurements
        self.data_timeout = max(3.0, 6 * self.acquisition_interval)
        self.last_sample_time = 0.0

    def port_exists(self) -> bool:
        """
        Check whether the configured serial device file actually exists.

        This is independent of whether we have opened it: it answers the
        question "is /dev/ttyUSBn present at all?" so the UI can distinguish a
        missing/unplugged device from one that is present but not yet producing
        valid samples (see is_connected()).

        Returns:
            bool: True if the configured port path exists on the filesystem.
        """
        try:
            if os.name == 'nt':
                # A COM port is not a file that can be looked for: ask the
                # system which ports it has.
                from serial.tools import list_ports
                wanted = str(self.port_name).upper().replace('\\\\.\\', '')
                return any(str(p.device).upper() == wanted for p in list_ports.comports())
            return os.path.exists(self.port_name)
        except Exception as e:
            self.logger.warning(f"Error checking if RBD 9103 port exists: {e}")
            return False

    def is_connected(self) -> bool:
        """
        Check if the RBD 9103 is connected AND actively producing valid samples.

        A bare 'serial_port.is_open' is not enough: opening /dev/ttyUSB* on
        Linux succeeds whenever the device file exists, even with no real
        device attached, the wrong device attached, or a silent/garbled line.
        We additionally require that a parseable sample has arrived within the
        data timeout window, so wrong-port and dead-device situations report
        as disconnected.

        Returns:
            bool: True if the port is open, acquisition is running, and a
                  recent valid sample has been received.
        """
        if not self.serial_port or not self.is_acquiring:
            return False

        try:
            if not self.serial_port.is_open:
                return False
        except Exception as e:
            self.logger.warning(f"Error checking connection status: {e}")
            return False

        if self.last_sample_time <= 0:
            return False
        return (time.time() - self.last_sample_time) < self.data_timeout

    def load_settings(self) -> None:
        """
        Load RBD 9103 configuration settings from file or create defaults.
        """
        settings_file = 'conf/rbd9103.json'

        try:
            os.makedirs('conf', exist_ok=True)

            # Through the shared settings-file layer: a damaged file is set
            # aside, listed on the page and its last good copy restored.
            from ...utils.conf_files import load_object
            try:
                stored = load_object(settings_file, what='the RBD 9103 settings')
            except ValueError:                   # none, or damaged with no good copy: the defaults
                stored = None
            if stored:
                self.settings = stored
                self.logger.info("RBD 9103 settings loaded from configuration file")
            else:
                # Create default settings based on RBD 9103 commands
                self.settings = {
                    'range': 'R0',           # R0=Auto range
                    'filter': 'F032',        # Filter setting (32 samples)
                    'input_mode': 'G0',      # G0=Normal input
                    'bias': 'B0',            # B0=Bias off
                    'sample_rate': 'I1000',  # Standard speed: I1000 = 1 Hz, High speed: i0100 = 10 Hz
                    'high_speed': False      # Standard speed mode by default
                }
                self.write_settings()
                self.logger.info("Default RBD 9103 settings created")

        except Exception as e:
            self.logger.error(f"Failed to load RBD 9103 settings: {e}")
            self.settings = {'range': 'R0', 'filter': 'F032', 'input_mode': 'G0', 'bias': 'B0'}

    def write_settings(self) -> None:
        """
        Save current RBD 9103 settings to configuration file.
        """
        try:
            os.makedirs('conf', exist_ok=True)
            from ...utils.conf_files import save_json
            save_json('conf/rbd9103.json', self.settings, indent=2)
            self.logger.debug("RBD 9103 settings saved to configuration file")

        except Exception as e:
            self.logger.error(f"Failed to save RBD 9103 settings: {e}")

    def _create_message(self, command: str) -> bytes:
        """
        Convert command string to bytes for RBD 9103 protocol.
        All messages must start with '&' and end with newline.

        Args:
            command: Command string (e.g., 'R0', 'F032', 'I1000')

        Returns:
            bytes: Formatted message for serial transmission
        """
        return bytes(f'&{command}\n', 'utf-8')

    def connect(self) -> None:
        """
        Establish serial connection to the RBD 9103 device.
        """
        try:
            self.logger.info(f"Connecting to RBD 9103 at {self.port_name} ({self.baudrate} baud)")
            self.serial_port = self._open(self.baudrate)
            if not self._answers(self.serial_port):
                self._switch_device_speed()
            self.logger.info("Successfully connected to RBD 9103 device")

        except serial.SerialException as e:
            error_msg = f"Failed to connect to RBD 9103: {e}"
            self.logger.error(error_msg)
            if self.serial_port:
                try:
                    self.serial_port.close()
                except:
                    pass
                self.serial_port = None
            raise

        except Exception as e:
            error_msg = f"Unexpected error connecting to RBD 9103: {e}"
            self.logger.error(error_msg)
            if self.serial_port:
                try:
                    self.serial_port.close()
                except:
                    pass
                self.serial_port = None
            raise

    def _open(self, baudrate: int):
        options = dict(port=self.port_name, baudrate=baudrate, bytesize=serial.EIGHTBITS,
                       parity=serial.PARITY_NONE, stopbits=serial.STOPBITS_ONE, xonxoff=False,
                       timeout=self.connection_timeout,
                       # A wedged USB-serial adapter must not hold a write for good.
                       write_timeout=self.connection_timeout)
        # Exclusive, as slow control opens its ports: two programs (or a gauge
        # and this picoammeter) never share one line. Windows ports are
        # exclusive anyway; an old pyserial without the option opens it as before.
        try:
            return serial.Serial(exclusive=True, **options)
        except TypeError:
            return serial.Serial(**options)

    def _answers(self, port) -> bool:
        """Whether the 9103 talks at this port's speed: its answer to &Q, or a
        sample of a sampling still going."""
        # read(), not readline(): at the wrong speed the line is garbage with no
        # end of line, and readline() would wait as long as it keeps coming.
        received = b''
        try:
            if hasattr(port, 'reset_input_buffer'):
                port.reset_input_buffer()
            port.write(self._create_message('Q'))
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline and len(received) < 4096:
                received += port.read(max(1, getattr(port, 'in_waiting', 0) or 0))
                text = received.decode('ascii', errors='ignore')
                if any(word in text for word in ('RBD', 'ID=', 'Range=')):
                    return True
        except Exception as e:                  # closed meanwhile, unplugged: no answer
            self.logger.debug(f"RBD 9103 query at {getattr(port, 'baudrate', '?')} baud: {e}")
        return False

    def _switch_device_speed(self) -> None:
        """The 9103 keeps the speed it last had and changes it only on &UF
        (230.4k) or &US (57.6k), sent at its present speed (user guide, 'U')."""
        wanted, other = self.baudrate, 57600 if self.baudrate == 230400 else 230400
        port, self.serial_port = self.serial_port, None
        port.close()
        port = self._open(other)
        try:
            if not self._answers(port):
                self.last_error = f"no answer at {wanted} or {other} baud"
                return
            port.reset_input_buffer()
            port.write(self._create_message('UF' if self.high_speed else 'US'))
            time.sleep(0.3)
            # A 9103 without the option answers "&U, Mode=S" and "&A,Failed: Parm".
            if b'Failed' in port.read(max(1, port.in_waiting)):
                self.last_error = "this RBD 9103 has no high-speed option: turn high speed off"
                self.logger.warning(f"RBD 9103 at {self.port_name}: {self.last_error}")
                return
        finally:
            port.close()
            port = self._open(wanted)
            self.serial_port = port
        if self._answers(port):
            self.logger.info(f"RBD 9103 switched to {self.baudrate} baud")
        else:
            self.last_error = (f"no answer at {self.baudrate} baud after switching"
                               + (": does this 9103 have the high-speed option?" if self.high_speed else ""))

    def disconnect(self) -> None:
        """
        Disconnect from the RBD 9103 device and stop data acquisition.
        """
        try:
            if self.is_acquiring:
                self.stop_acquisition()

            if self.serial_port and self.serial_port.is_open:
                self.serial_port.close()
                self.serial_port = None
                self.last_sample_time = 0.0
                self.logger.info("Disconnected from RBD 9103 device")

        except Exception as e:
            self.logger.warning(f"Error during RBD 9103 disconnection: {e}")

    def _send_command(self, command: str) -> bool:
        """
        Send a command to the RBD 9103 device.

        Args:
            command: Command string to send

        Returns:
            bool: True if command sent successfully, False otherwise
        """
        if not self.serial_port or not self.serial_port.is_open:
            self.logger.error("RBD 9103 device not connected")
            return False

        try:
            message = self._create_message(command)
            self.serial_port.write(message)
            self.logger.debug(f"RBD 9103 command sent: {command}")
            return True

        except serial.SerialException as e:
            self.logger.error(f"RBD 9103 serial error during command '{command}': {e}")
            return False

        except Exception as e:
            self.logger.error(f"Error sending RBD 9103 command '{command}': {e}")
            return False

    def set_range(self, range_code: str) -> bool:
        """
        Set the measurement range.

        Args:
            range_code: Range code (e.g., 'R0' for auto, 'R1' for 20nA, etc.)

        Returns:
            bool: True if successful
        """
        if self._send_command(range_code):
            self.settings['range'] = range_code
            self.write_settings()
            self.logger.info(f"RBD 9103 range set to {range_code}")
            return True
        return False

    def set_filter(self, filter_code: str) -> bool:
        """
        Set the measurement filter.

        Args:
            filter_code: Filter code (e.g., 'F032' for 32 samples averaging)

        Returns:
            bool: True if successful
        """
        if self._send_command(filter_code):
            self.settings['filter'] = filter_code
            self.write_settings()
            self.logger.info(f"RBD 9103 filter set to {filter_code}")
            return True
        return False

    def set_input_mode(self, mode_code: str) -> bool:
        """
        Set the input mode.

        Args:
            mode_code: Input mode code (e.g., 'G0' for normal input)

        Returns:
            bool: True if successful
        """
        if self._send_command(mode_code):
            self.settings['input_mode'] = mode_code
            self.write_settings()
            self.logger.info(f"RBD 9103 input mode set to {mode_code}")
            return True
        return False

    def set_bias(self, bias_code: str) -> bool:
        """
        Set the bias voltage.

        Args:
            bias_code: Bias code (e.g., 'B0' for bias off)

        Returns:
            bool: True if successful
        """
        if self._send_command(bias_code):
            self.settings['bias'] = bias_code
            self.write_settings()
            self.logger.info(f"RBD 9103 bias set to {bias_code}")
            return True
        return False

    def initialize(self) -> None:
        """
        Initialize RBD 9103 device with current settings and start acquisition.
        """
        self.last_error = None
        try:
            self.logger.info("Initializing RBD 9103 device")
            if self.settings.get('high_speed') != self.high_speed:     # what the page shows
                self.settings['high_speed'] = self.high_speed
                self.write_settings()

            # Connect to device
            self.connect()

            # Only proceed if connection was successful
            if not self.serial_port or not self.serial_port.is_open:
                self.logger.warning("RBD 9103 connection failed, skipping initialization")
                return

            # Apply device settings
            self.set_range(self.settings.get('range', 'R0'))
            self.set_filter(self.settings.get('filter', 'F032'))
            self.set_input_mode(self.settings.get('input_mode', 'G0'))
            self.set_bias(self.settings.get('bias', 'B0'))

            # Start sampling
            # High speed needs the lowercase command (its stop is i0000 too).
            sample_rate = 'i0100' if self.high_speed else self.settings.get('sample_rate', 'I1000')
            self._send_command(sample_rate)

            # Start data acquisition thread only if connected
            if self.serial_port and self.serial_port.is_open:
                self.start_acquisition()
                self.logger.info("RBD 9103 device initialized successfully")
            else:
                self.logger.warning("RBD 9103 device not connected, acquisition not started")

        except Exception as e:
            self.logger.error(f"Failed to initialize RBD 9103 device: {e}")
            self.last_error = str(e)
            # Ensure we don't leave the device in a broken state
            self.is_acquiring = False
            if self.serial_port and self.serial_port.is_open:
                try:
                    self.serial_port.close()
                except:
                    pass

    def start_acquisition(self) -> None:
        """
        Start continuous data acquisition in a separate thread.
        """
        if not self.is_acquiring:
            self.logger.info("Starting RBD 9103 data acquisition")

            self.is_acquiring = True
            self._partial = b''
            self._thread = threading.Thread(
                target=self._acquisition_loop,
                daemon=True,
                name="RBD9103-Acquisition"
            )
            self._thread.start()

            self.logger.info("RBD 9103 data acquisition started")

    def stop_acquisition(self) -> None:
        """
        Stop continuous data acquisition and clean up.
        """
        if self.is_acquiring:
            self.logger.info("Stopping RBD 9103 data acquisition")

            # Stop sampling on device
            if self.serial_port and self.serial_port.is_open:
                stop_cmd = 'i0000' if self.high_speed else 'I0000'
                self._send_command(stop_cmd)

            self.is_acquiring = False

            # Wait for acquisition thread to finish
            if self._thread and self._thread.is_alive():
                self._thread.join(timeout=5)

            self.logger.info("RBD 9103 data acquisition stopped")

    def _parse_standard_speed_sample(self, msg: str):
        """
        Parse standard speed sample message from format like:
            S=,Range=002nA,+0.0072,nA

        Returns:
            (stability, range, value_in_amps) or None if invalid
        """
        try:
            msg = msg.strip()
            parts = [p.strip() for p in msg.split(',') if p.strip()]
            if len(parts) < 4:
                return None

            # Stability can be blank or something like 'S=S' or 'S=U'
            stability_part = parts[0]
            stability = stability_part.replace('S=', '').strip() or None

            # Range (e.g., "Range=002nA")
            range_part = parts[1]
            if not range_part.startswith("Range="):
                return None
            range_str = range_part.replace("Range=", "").strip()

            # Value and unit
            value_str = parts[2]
            unit_str = parts[3]

            # Only a known unit: a line cut by a read timeout ends in "u",
            # which read as amperes made 38 uA into 38 A.
            multiplier = _UNITS.get(unit_str)
            if multiplier is None:
                return None
            value_num = float(value_str)
            value_amps = value_num * multiplier
            return (stability, range_str, value_amps)

        except Exception as e:
            self.logger.warning(f"Error parsing standard speed sample: {e}, msg: {msg}")
            return None

    def _parse_high_speed_sample(self, msg: str) -> list:
        """
        Parse high-speed sample message (10 samples per message).
        Format: &s,stability,range,val1,val2,...,val10,unit

        Args:
            msg: Message string from device

        Returns:
            list: List of (stability, range, value_amps) tuples
        """
        results = []
        start = msg.find('&s')
        if start < 0:
            return results

        try:
            # s=,Range=002nA,v1,...,v10,nA (user guide, "Parsing the high-speed sample message")
            parts = [p.strip() for p in msg[start + 1:].strip().split(',')]

            if len(parts) >= 4 and parts[1].startswith('Range='):
                stability = parts[0][2:] or None
                range_str = parts[1][len('Range='):]
                multiplier = _UNITS.get(parts[-1])  # the last element is the unit
                if multiplier is None:
                    return results

                for i in range(2, len(parts) - 1):
                    try:
                        value_amps = float(parts[i]) * multiplier
                        results.append((stability, range_str, value_amps))
                    except ValueError:
                        continue

        except Exception as e:
            self.logger.warning(f"Error parsing high-speed sample: {e}, msg: {msg}")

        return results

    def _acquisition_loop(self) -> None:
        """
        Main data acquisition loop running in separate thread.
        """
        self.logger.debug("RBD 9103 acquisition loop started")

        while self.is_acquiring:
            try:
                if self.serial_port and self.serial_port.is_open:
                    # At most a line, within the timeout: at a wrong speed the
                    # garbage has no end of line and readline() would not return.
                    port = self.serial_port
                    read = getattr(port, 'read_until', None)
                    raw = read(b'\n', 512) if read else port.readline()
                    for line in self._complete_lines(raw):
                        self.logger.debug(f"RBD 9103 received: {line}")

                        # Parse based on speed mode
                        if self.high_speed:
                            samples = self._parse_high_speed_sample(line)
                            for sample in samples:
                                self._process_sample(*sample)
                        else:
                            sample = self._parse_standard_speed_sample(line)
                            if sample:
                                self._process_sample(*sample)

                time.sleep(0.01)  # Small delay to prevent busy-waiting

            except serial.SerialException as e:
                self.logger.error(f"RBD 9103 serial error in acquisition loop: {e}")
                self.is_acquiring = False
                break

            except Exception as e:
                self.logger.error(f"Error in RBD 9103 acquisition loop: {e}")
                time.sleep(self.acquisition_interval)

        self.logger.debug("RBD 9103 acquisition loop stopped")

    def _complete_lines(self, raw: bytes) -> list:
        """The whole lines read so far. A read that timed out mid-line keeps
        its part for the next read, so no sample is parsed from half a line."""
        data = self._partial + raw
        *lines, self._partial = data.split(b'\n')
        if len(self._partial) > 1024:  # garbage without an end of line
            self._partial = b''
        return [t for t in (x.decode('utf-8', errors='ignore').strip() for x in lines) if t]

    def _process_sample(self, stability: str, range_str: str, value_amps: float) -> None:
        """One parsed sample, in amperes."""
        try:
            timestamp = datetime.now().timestamp()
            self.current_range = range_str
            self.current_stability = stability
            # Also the heartbeat of is_connected(): only valid parsed samples
            # count, so a stream of garbage on the line still reports as
            # disconnected.
            self.add_sample(value_amps * 1e6, timestamp)       # A -> µA
        except Exception as e:
            self.logger.warning(f"Error processing RBD 9103 sample: {e}")

    def reset(self) -> None:
        """
        Reset the RBD 9103 connection and reinitialize.
        """
        self.logger.info("Resetting RBD 9103 controller")

        try:
            if self.is_acquiring:
                self.stop_acquisition()
                time.sleep(0.5)

            self.disconnect()
            time.sleep(0.5)

            self.initialize()

            self.logger.info("RBD 9103 controller reset successfully")

        except Exception as e:
            self.logger.error(f"Failed to reset RBD 9103 controller: {e}")
