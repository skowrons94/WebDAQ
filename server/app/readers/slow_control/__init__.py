"""
Slow control: vacuum gauges and pumps on serial ports.

    service.py    the devices of conf/slow_control.json, each read by its own
                  thread (get_manager(), start(), ports_in_use())
    routes.py     what the pages call (/slow_control/...)
    registry.py   the drivers: built in and plug-ins
    base.py       what a driver is (a plug-in derives from Driver)
    transport.py, simulators.py   the serial ports, real and simulated

What a slow-control plug-in imports:

    from app.readers.slow_control.base import Driver, ReadingSpec, ActionSpec, value
"""
