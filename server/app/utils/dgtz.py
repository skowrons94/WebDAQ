"""
CAEN Digitizer Utility Module

This module provides a Python interface for CAEN digitizer boards using the
CAENDigitizer library. It handles board connection, configuration, and register
management for both DPP-PHA and DPP-PSD firmware modes.

Key Features:
- Board connection and information retrieval
- Register read/write operations
- DPP-PHA and DPP-PSD configuration file generation
- Comprehensive error handling and logging
- Test mode support for development without hardware

Author: Scientific DAQ Team
Purpose: CAEN digitizer interface for LUNA experiment
"""

import os
import time
import json
import logging
import threading
from ctypes import *
from typing import Any, Dict, Optional, Tuple

from . import caen_families, register_maps

# Configure logging
logger = logging.getLogger(__name__)

# Test mode (no hardware) is the server's own choice (TEST_FLAG), never a
# consequence of a missing library: a real server that cannot load the CAEN
# library must say so, not quietly pretend boards are there.
TEST_FLAG = str(os.getenv('TEST_FLAG', '')).strip().lower() in ('1', 'true', 'yes', 'on')

LIBRARY_ENV = 'WEBDAQ_CAEN_DIGITIZER_LIB'
libCAENDigitizer = None
LIBRARY_PATH: Optional[str] = None
LIBRARY_ERROR: Optional[str] = None


def _library_candidates():
    """Where the CAENDigitizer library is looked for, in order."""
    import sys
    import ctypes.util
    chosen = os.getenv(LIBRARY_ENV, '').strip()
    if chosen:
        return [chosen]
    found = ctypes.util.find_library('CAENDigitizer')
    if sys.platform.startswith('win'):
        names = ['CAENDigitizer.dll']
        for base in (os.getenv('ProgramFiles', r'C:\Program Files'),
                     os.getenv('ProgramFiles(x86)', r'C:\Program Files (x86)')):
            names.append(os.path.join(base, 'CAEN', 'Digitizers', 'CAENDigitizer', 'lib', 'x86_64',
                                      'CAENDigitizer.dll'))
    elif sys.platform == 'darwin':
        names = ['libCAENDigitizer.dylib', '/usr/local/lib/libCAENDigitizer.dylib']
    else:
        names = [f'/usr/lib/libCAENDigitizer.so', '/usr/lib64/libCAENDigitizer.so',
                 '/usr/local/lib/libCAENDigitizer.so', '/usr/lib/x86_64-linux-gnu/libCAENDigitizer.so',
                 'libCAENDigitizer.so']
    return ([found] if found else []) + [n for n in names if n != found]


_LAST_TRY = 0.0
_LOGGED = [False]


def load_library():
    """Load the CAEN library (once). Answers it, or None with LIBRARY_ERROR
    saying where it was looked for."""
    global libCAENDigitizer, LIBRARY_PATH, LIBRARY_ERROR
    if libCAENDigitizer is not None or TEST_FLAG:
        return libCAENDigitizer
    # Not found a moment ago: not looked for again (and logged) on every
    # diagnostics poll; once a minute, in case it was installed meanwhile.
    global _LAST_TRY
    if LIBRARY_ERROR and time.monotonic() - _LAST_TRY < 60:
        return None
    _LAST_TRY = time.monotonic()
    import sys
    loader = CDLL
    if sys.platform.startswith('win'):
        import ctypes
        loader = getattr(ctypes, 'WinDLL', CDLL)
    tried, last = [], None
    for candidate in _library_candidates():
        tried.append(candidate)
        try:
            libCAENDigitizer = loader(candidate)
            LIBRARY_PATH, LIBRARY_ERROR = candidate, None
            logger.info(f"CAEN Digitizer library loaded from {candidate}")
            return libCAENDigitizer
        except OSError as e:
            last = e
    LIBRARY_ERROR = (f"The CAEN Digitizer library (CAENDigitizer) could not be loaded; looked for "
                     f"{', '.join(tried)}{f' ({last})' if last else ''}. Install CAEN's CAENDigitizer "
                     f"library, or set {LIBRARY_ENV} to its file.")
    if not _LOGGED[0]:
        logger.error(LIBRARY_ERROR)
        _LOGGED[0] = True
    return None


def library_status() -> Dict[str, Any]:
    """For the Boards page and the diagnostics."""
    if TEST_FLAG:
        return {'loaded': False, 'test_mode': True, 'path': None, 'error': None}
    load_library()
    return {'loaded': libCAENDigitizer is not None, 'test_mode': False,
            'path': LIBRARY_PATH, 'error': LIBRARY_ERROR}


def _library():
    """The library, or a clear error when it is missing (never test mode)."""
    lib = load_library()
    if lib is None:
        raise RuntimeError(LIBRARY_ERROR or 'The CAEN Digitizer library is not loaded.')
    return lib


if not TEST_FLAG:
    load_library()


# A call into the library on a link whose USB or optical connection hangs
# (seen: a V1718 dropping off USB, the kernel stuck in its hub code) never
# returns. Each call is therefore waited for at most CALL_TIMEOUT_S, in a
# thread; the link is then marked hung and every further call on it fails at
# once, until the stuck call returns. A hung board costs one thread, not the
# server: the pages and the start of the server go on.
CALL_TIMEOUT_S = 10.0
_hung: Dict[Tuple[int, int], str] = {}      # (link type, link number) -> the call that hangs
_hung_lock = threading.Lock()


class LinkHung(RuntimeError):
    """The board's link did not answer: the call was given up."""


def hung_message(link: Tuple[int, int], what: str) -> str:
    kind = {0: 'USB', 1: 'optical', 5: 'A4818'}.get(link[0], 'CAEN')
    return (f"The {kind} link {link[1]} does not answer ({what} hangs). "
            f"Plug its cable out and in, or restart the computer.")


def hung_links() -> Dict[Tuple[int, int], str]:
    with _hung_lock:
        return dict(_hung)


def _on_link(link: Tuple[int, int], what: str, call):
    """call() for a board on `link`, waited for at most CALL_TIMEOUT_S."""
    with _hung_lock:
        if link in _hung:
            raise LinkHung(hung_message(link, _hung[link]))
    done = threading.Event()
    box: Dict[str, Any] = {}

    def run():
        try:
            box['value'] = call()
        except BaseException as e:          # noqa: BLE001 — handed to the caller
            box['error'] = e
        finally:
            with _hung_lock:
                done.set()
                if _hung.pop(link, None) is not None:
                    logger.warning(f"CAEN link {link[1]} answers again.")

    threading.Thread(target=run, name=f'caen-{what}', daemon=True).start()
    if not done.wait(CALL_TIMEOUT_S):
        with _hung_lock:
            if not done.is_set():
                _hung[link] = what
                message = hung_message(link, what)
                logger.error(message)
                raise LinkHung(message)
    if 'error' in box:
        raise box['error']
    return box.get('value')


def check_error_code(code: int) -> None:
    """
    Check if the code returned by a CAEN Digitizer library function indicates an error.
    
    Args:
        code: Return code from CAEN library function
        
    Raises:
        RuntimeError: If the error code indicates a failure
    """
    if code != 0:
        error_msg = f'CAENDigitizer returned error code {code}'
        logger.error(error_msg)
        raise RuntimeError(error_msg)


def struct2dict(struct) -> Dict:
    """
    Convert a ctypes Structure to a Python dictionary.
    
    Args:
        struct: ctypes Structure object
        
    Returns:
        dict: Dictionary representation of the structure
    """
    return dict((field, getattr(struct, field)) for field, _ in struct._fields_)


class BoardInfo(Structure):
    """
    ctypes Structure representing CAEN digitizer board information.
    Maps directly to the CAEN_DGTZ_BoardInfo_t structure.
    """
    _fields_ = [
        ("ModelName", c_char * 12),        # Board model name
        ("Model", c_uint32),               # Board model number
        ("Channels", c_uint32),            # Number of channels
        ("FormFactor", c_uint32),          # Form factor (desktop/NIM/VME)
        ("FamilyCode", c_uint32),          # Digitizer family code
        ("ROC_FirmwareRel", c_char * 20),  # ROC firmware release
        ("AMC_FirmwareRel", c_char * 40),  # AMC firmware release
        ("SerialNumber", c_uint32),        # Board serial number
        ("MezzanineSerNum", (c_char * 8) * 4),  # Mezzanine serial numbers
        ("PCB_Revision", c_uint32),        # PCB revision
        ("ADC_NBits", c_uint32),           # ADC resolution in bits
        ("SAMCorrectionDataLoaded", c_uint32),  # SAM correction status
        ("CommHandle", c_int),             # Communication handle
        ("VMEHandle", c_int),              # VME handle
        ("License", c_char * 999),         # License information
    ]


class Digitizer:
    """
    CAEN Digitizer interface class.
    
    Provides methods for connecting to, configuring, and communicating with
    CAEN digitizer boards. Supports both hardware and test modes.
    """
    
    def __init__(self, link_type: int, link_num: int, board_id: int, vme_address: int):
        """
        Initialize digitizer connection parameters.
        
        Args:
            link_type: Connection type (0=USB, 1=Optical, 5=A4818)
            link_num: Link number for the connection
            board_id: Board identifier
            vme_address: VME address (for VME boards)
        """
        self.logger = logging.getLogger(__name__ + '.Digitizer')
        
        # Connection parameters
        self._link_type = link_type
        self._link_num = link_num
        self._board_id = board_id
        self._vme_address = vme_address
        
        # Connection state
        self._connected = False
        self.__handle = c_int()
        
        self.logger.debug(f"Digitizer initialized: LinkType={link_type}, LinkNum={link_num}, "
                         f"BoardID={board_id}, VMEAddress=0x{vme_address:X}")
    
    def open(self) -> None:
        """
        Open connection to the digitizer board.
        
        Raises:
            RuntimeError: If connection fails
        """
        self.logger.info("Connecting to CAEN digitizer board")
        self.logger.info(f"Link Type: {self._link_type}")
        self.logger.info(f"Link Number: {self._link_num}")
        self.logger.info(f"Board ID: {self._board_id}")
        self.logger.info(f"VME Address: 0x{self._vme_address:X}")
        
        if TEST_FLAG:
            self.logger.warning("Running in test mode - simulating connection")
            self._connected = True
            return
        
        if not self._connected:
            try:
                lib, handle = _library(), c_int()
                code = self._call('opening the board', lambda: lib.CAEN_DGTZ_OpenDigitizer(
                    c_long(self._link_type), c_int(self._link_num), c_int(self._board_id),
                    c_uint32(self._vme_address), byref(handle)))
                self.__handle = handle
                check_error_code(code)
                self._connected = True
                self.logger.info("Successfully connected to digitizer board")
                
            except Exception as e:
                self.logger.error(f"Failed to connect to digitizer: {e}")
                raise
    
    def close(self) -> None:
        """
        Close connection to the digitizer board.
        """
        if TEST_FLAG:
            self.logger.info("Test mode - simulating disconnection")
            self._connected = False
            return
        
        if self._connected:
            try:
                lib, handle = _library(), self.__handle
                code = self._call('closing the board', lambda: lib.CAEN_DGTZ_CloseDigitizer(handle))
                check_error_code(code)
                self._connected = False
                self.logger.info("Digitizer disconnected successfully")
                
            except Exception as e:
                self.logger.error(f"Error during digitizer disconnection: {e}")
                # Set as disconnected anyway
                self._connected = False
    
    def _call(self, what: str, call):
        """A library call on this board's link, given up when the link hangs."""
        return _on_link((self._link_type, self._link_num), what, call)

    def get_connected(self) -> bool:
        """
        Check if the digitizer is connected.
        
        Returns:
            bool: True if connected, False otherwise
        """
        if not self._connected:
            return False
        with _hung_lock:
            return (self._link_type, self._link_num) not in _hung
    
    def get_handle(self) -> c_int:
        """
        Get the internal handle for the digitizer connection.
        
        Returns:
            c_int: CAEN library handle
        """
        return self.__handle
    
    def get_info(self) -> Dict[str, any]:
        """
        Retrieve digitizer board information.
        
        Returns:
            dict: Board information including model, channels, firmware, etc.
        """
        if TEST_FLAG:
            self.logger.info("Test mode - returning simulated board info")
            return {
                "ModelName": "DT5724",
                "Model": 0x5724,
                "Channels": 8,
                "FormFactor": 0,
                "FamilyCode": 0,
                "ROC_FirmwareRel": "2.0.0",
                "AMC_FirmwareRel": "2.0.0",
                "SerialNumber": 12345
            }
        
        try:
            info = BoardInfo()
            lib, handle = _library(), self.get_handle()
            code = self._call('reading the board info', lambda: lib.CAEN_DGTZ_GetInfo(handle, byref(info)))
            check_error_code(code)
            
            # Convert structure to dictionary and decode strings
            info_dict = struct2dict(info)
            info_dict["ModelName"] = info_dict["ModelName"].decode('utf-8').rstrip('\x00')
            info_dict["ROC_FirmwareRel"] = info_dict["ROC_FirmwareRel"].decode('utf-8').rstrip('\x00')
            info_dict["AMC_FirmwareRel"] = info_dict["AMC_FirmwareRel"].decode('utf-8').rstrip('\x00')
            
            self.logger.info("Board information retrieved successfully")
            self.logger.debug(f"Board info: {info_dict}")
            
            return info_dict
            
        except Exception as e:
            self.logger.error(f"Failed to get board information: {e}")
            raise
    
    def write_register(self, address: int, data: int) -> None:
        """
        Write data to a digitizer register.
        
        Args:
            address: Register address
            data: Data to write
        """
        if TEST_FLAG:
            self.logger.debug(f"Test mode - simulating register write: 0x{address:X} = 0x{data:X}")
            return
        
        try:
            lib, handle = _library(), self.get_handle()
            code = self._call(f'writing 0x{address:X}', lambda: lib.CAEN_DGTZ_WriteRegister(
                handle, c_uint32(address), c_uint32(data)))
            check_error_code(code)
            self.logger.debug(f"Register write: 0x{address:X} = 0x{data:X}")
            
        except Exception as e:
            self.logger.error(f"Failed to write register 0x{address:X}: {e}")
            raise
    
    def read_register(self, address: int) -> int:
        """
        Read data from a digitizer register.
        
        Args:
            address: Register address
            
        Returns:
            int: Register value
        """
        if TEST_FLAG:
            # Return a predictable test value
            test_value = (address & 0xFFFF) ^ 0x1234
            self.logger.debug(f"Test mode - simulating register read: 0x{address:X} = 0x{test_value:X}")
            return test_value
        
        try:
            data = c_uint32()
            lib, handle = _library(), self.get_handle()
            code = self._call(f'reading 0x{address:X}', lambda: lib.CAEN_DGTZ_ReadRegister(
                handle, c_uint32(address), byref(data)))
            check_error_code(code)
            
            value = data.value
            self.logger.debug(f"Register read: 0x{address:X} = 0x{value:X}")
            return value
            
        except Exception as e:
            self.logger.error(f"Failed to read register 0x{address:X}: {e}")
            raise
    
    def reset(self) -> None:
        """Software reset (CAEN_DGTZ_Reset): every register to its default."""
        if not TEST_FLAG:
            lib, handle = _library(), self.get_handle()
            check_error_code(self._call('the reset', lambda: lib.CAEN_DGTZ_Reset(handle)))

    def set_board_id(self) -> None:
        """
        Set the board ID in the hardware register.
        """
        try:
            self.write_register(0xEF08, self._board_id)
            self.logger.info(f"Board ID set to {self._board_id}")
            
        except Exception as e:
            self.logger.error(f"Failed to set board ID: {e}")
            raise
    
    def read_pha(self, file_name: str) -> None:
        """
        Read the DPP-PHA configuration from the digitizer into a JSON file.

        The registers kept depend on the board's family and firmware
        (utils/register_maps.py): x725/x730 (UM5678 rev5), x724/x781/x782
        (UM6769 rev4) or their legacy firmware (UM5407 rev3).
        """
        self.logger.info(f"Reading DPP-PHA configuration to {file_name}")
        self._read_configuration(file_name, "DPP-PHA")

    def read_psd(self, file_name: str) -> None:
        """
        Read the DPP-PSD configuration from the digitizer into a JSON file:
        x725/x730 (UM4380 rev7) or x720 (UM4855 rev1), see utils/register_maps.py.
        """
        self.logger.info(f"Reading DPP-PSD configuration to {file_name}")
        self._read_configuration(file_name, "DPP-PSD")

    def _read_configuration(self, file_name: str, firmware_type: str) -> None:
        """
        Read the board's registers and save them as its register dump.

        This dump is not just a report: caendaq replays every register in it
        back to the board at configure time. So it holds R/W acquisition
        settings only (utils/register_maps.py says which, per family). Keys
        are reg_<address in hex> for every channel.
        """
        try:
            info = self.get_info()
            model = str(info.get("ModelName", ""))
            amc = str(info.get("AMC_FirmwareRel", ""))
            family = caen_families.family(model)
            registers = register_maps.register_map(model, firmware_type, amc)
            channels = int(info.get("Channels") or 0) or 1
            every = register_maps.addresses(registers, channels, family)

            # A write-only register cannot be read: keep what the file had.
            previous: Dict[str, Any] = {}
            try:
                with open(file_name) as f:
                    previous = register_maps.normalise_keys(json.load(f).get("registers") or {})
            except (OSError, ValueError, AttributeError):
                pass

            reg_list: Dict[str, Any] = {}
            for address, name, channel in every:
                base = address & 0xF0FF if address < register_maps.PER_CHANNEL_LIMIT else address
                key = register_maps.key(address)
                if base in register_maps.WRITE_ONLY:
                    kept = previous.get(key, {}).get("value")
                    value = int(kept, 16) if kept else register_maps.WRITE_ONLY[base]
                elif TEST_FLAG:
                    value = ((address & 0xFFFF) ^ 0x1234)
                else:
                    try:
                        value = self.read_register(address)
                    except LinkHung:
                        raise   # not a file of skipped registers
                    except Exception as e:
                        self.logger.warning(f"Failed to read register 0x{address:X}: {e}")
                        continue
                    if value == 0xFFFFFFFF:
                        self.logger.warning(f"Register 0x{address:X} reads 0xFFFFFFFF, skipping")
                        continue
                reg_list[key] = {
                    "name": name,
                    "channel": channel,
                    "address": f"0x{address:04X}",
                    "value": f"0x{value:X}",
                }
                if base in register_maps.WRITE_ONLY:
                    reg_list[key]["write_only"] = True

            dgtz: Dict[str, Any] = {"dgtzs": {
                "BoardName": model,
                "Model": str(info.get("Model", "")),
                "NbChannels": str(channels),
                "SerialNumber": str(info.get("SerialNumber", "")),
                "LinkNb": str(self._link_num),
                "BoardNb": str(self._board_id),
                "ConnectionType": str(self._link_type),
                # So the board's entry can be rebuilt from this file alone
                # when settings.json is lost (boards/settings.py, _boards_from_register_files).
                "VMEAddress": f"{int(getattr(self, '_vme_address', 0) or 0):X}",
                "Firmware": str(info.get("ROC_FirmwareRel", "")),
                "AMCFirmware": amc,
                "Manual": caen_families.manual(model, firmware_type, amc) or "",
            }, "registers": reg_list}

            with open(file_name, 'w') as f:
                json.dump(dgtz, f, indent=2, ensure_ascii=False)
            self.logger.info(f"{firmware_type} configuration saved to {file_name} "
                             f"({len(reg_list)} registers, {family or 'unknown family'})")

        except Exception as e:
            self.logger.error(f"Failed to read {firmware_type} configuration: {e}")
            raise


# Maintain backward compatibility with the original class name
digitizer = Digitizer