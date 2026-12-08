"""
The boards domain: the drivers, the board list and its settings files, whether
the boards answer, registers written to a board, and the acquisition that runs
every board of a run through its driver.

What other packages use:

    get_manager()        the board list and the next run's fields (BoardManager):
                         get_boards(), get_board_info(id), get_run_number(), get_save_data(),
                         is_running(), set_running_state(), add_run_state_listener(),
                         check_board_connectivity(), snapshot_run_registers(), ...
    get_acquisition()    the run's boards through their drivers: configure(), start(), stop(),
                         stats(), board_health(), board_diagnostics(), board_info_all(), ...
    get_spy_manager()    the run's histograms and traces for the pages
    board_kind(board)    which driver a board belongs to: the one place that asks
    driver_for(board)    its driver, for what it offers (capabilities, publishes_rates ...)
    settings_path(board) where a board's settings file is
    clock_domains(boards)  which boards share a time base
    run_refusal(boards), mixed_notice(boards)   mixing drivers in one run
    rate_target(), webdaq_version(), boards_phrase()
    BoardConfigError, DriverError

Imported function by function: importing this package starts nothing.
"""
from .drivers.base import DriverError, settings_path
from .drivers.registry import board_kind, driver_for
from .manager import BoardConfigError


def _test_flag() -> bool:
    from ..services import demo
    return demo.test_flag()


def get_manager():
    from .manager import get_manager as manager
    return manager(test_flag=_test_flag())


def get_acquisition():
    from .acquisition import get_acquisition as acquisition
    return acquisition(test_flag=_test_flag())


def get_spy_manager():
    from .spy import get_spy_manager as spy
    return spy(test_flag=_test_flag())


def clock_domains(boards):
    from .acquisition import Acquisition
    return Acquisition.clock_domains(boards)


def run_refusal(boards):
    from .acquisition import run_refusal as refusal
    return refusal(boards)


def mixed_notice(boards):
    from .acquisition import mixed_notice as notice
    return notice(boards)


def rate_target():
    from .acquisition import rate_target as target
    return target()


def boards_phrase(names) -> str:
    from .acquisition import boards_phrase as phrase
    return phrase(names)


def webdaq_version() -> str:
    from .acquisition import webdaq_version as version
    return version()


__all__ = ['BoardConfigError', 'DriverError', 'board_kind', 'boards_phrase', 'clock_domains', 'driver_for', 'get_acquisition',
           'get_manager', 'get_spy_manager', 'mixed_notice', 'rate_target', 'run_refusal', 'settings_path',
           'webdaq_version']
