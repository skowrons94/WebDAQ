"""
The current module of an experiment that measures no beam current.

Not every set-up has a picoammeter. Rather than have every caller ask "is
there one?", this stands where a device would: it is never connected, never
acquiring, has no readings and no charge, and accepts every setting without
doing anything. The pages show no current for it, and a run is simply taken
without a current log.
"""

from typing import Any


class NoCurrentController:
    is_acquiring = False
    acquisition_thread = None
    settings: dict = {}
    last_error = None
    socket = None
    serial_port = None

    def __init__(self):
        self._total = 0.0

    def is_connected(self) -> bool:
        return False

    def port_exists(self) -> bool:
        return False

    def check_thread(self) -> bool:
        return True          # nothing to restart

    def get_data(self) -> float:
        return 0.0

    def get_data_array(self) -> list:
        return []

    def get_history(self, since: float = 0.0, max_points: int = 20000) -> list:
        return []

    def get_accumulated_charge(self) -> float:
        return 0.0

    def get_total_accumulated_charge(self) -> float:
        return self._total

    def set_total_accumulated_charge(self, value: float) -> None:
        self._total = float(value or 0.0)

    def get_charge_channel(self) -> int:
        return 0

    def get_setting(self, setting: str) -> Any:
        return None

    def __getattr__(self, name: str):
        # initialize, reset, disconnect, set_*, configure…: accepted, no effect.
        if name.startswith('_'):
            raise AttributeError(name)

        def _nothing(*args, **kwargs):
            return None
        return _nothing
