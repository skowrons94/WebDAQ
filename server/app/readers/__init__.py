"""
The readers domain: everything that reads a value that is not a board.

    current/        the beam current: the charge source and the other current
                    monitors (TetrAMM, RBD 9103, a Graphite value, simulated,
                    none, plug-ins), the run's charge and current.txt
    slow_control/   gauges and pumps on serial ports
    sink.py         stats.csv columns of the readings marked for it

Plug-ins of every kind are found and loaded by app/core/plugins.py.

What other packages use (importing this package starts nothing; the first
call that needs the beam current starts it):

    charge_source()        the CurrentModule the run's charge is integrated from
    current_monitors()     the other current monitors (monitors.Monitors)
    current_settings()     conf/current.json as the beam current uses it
    current_started()      whether this process has started the beam current
    demo_mode_changed(on)  follow demo mode with the current module
    slow_control()         the slow-control manager (slow_control.service.Manager)

readers learn about runs only through app.runs: the run-state listener (the
charge, stored with runs.records.set_charge) and the recordings of a saved run
(runs.controller.add_recording, for current.txt).
"""
import sys


def _current():
    from .current import service
    return service


def charge_source():
    return _current().controller


def current_monitors():
    return _current().monitors


def current_settings() -> dict:
    return _current().settings


def current_started() -> bool:
    return 'app.readers.current.service' in sys.modules


def demo_mode_changed(enabled: bool) -> None:
    _current().demo_mode_changed(enabled)


def slow_control():
    from .slow_control import service
    return service.get_manager()
