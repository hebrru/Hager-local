"""Power readings and current budget for a single-phase installation."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from math import ceil, floor
from typing import Any

from .telemetry_data import finite_number

LOAD_MODE = "load_mode"
CONTRACT_KVA = "contract_kva"
LOAD_WALLBOX = "load_wallbox"
GRID_NET = "grid_net"
GRID_IMPORT = "grid_import"
GRID_EXPORT = "grid_export"
GRID_EXPORT_POSITIVE = "grid_export_positive"
FLOW_EXPORT_POSITIVE = "flow_export_positive"
CHARGE_SWITCH = "charge_switch"
CONTROL_INHIBIT = "control_inhibit"

CONTRACTS = ("6", "9", "12")
DEFAULT_CONTRACT = CONTRACTS[0]
RESERVE_VA = 500
GRID_RESERVE_VA = "grid_reserve_va"
MIN_MAINS_VOLTAGE = 207
MAX_MAINS_VOLTAGE = 253
ASSUMED_POWER_FACTOR = 0.9
FLOW_MAX_AGE = 35
METER_MAX_AGE = 15


@dataclass(frozen=True, slots=True)
class GridPower:
    """Whole-home import and export at the meter."""

    import_power: float
    export_power: float
    apparent_import: bool
    measured_at: datetime | None = field(default=None, compare=False)

    @property
    def net_import_va(self) -> float:
        """Approximate apparent import for active-power meters."""
        if self.import_power > 0:
            if self.apparent_import:
                return self.import_power
            return self.import_power / ASSUMED_POWER_FACTOR
        return -self.export_power



def reading_is_fresh(timestamp: datetime | None, now: datetime, maximum_age: int) -> bool:
    """Reject missing, stale and implausibly future timestamps."""
    return timestamp is not None and -5 <= (now - timestamp).total_seconds() <= maximum_age


def power_reading(value: Any, unit: str | None) -> tuple[float, bool] | None:
    """Convert live W/kW/VA/kVA values, rejecting energy counters."""
    number = finite_number(value)
    if number is None or unit not in ("W", "kW", "VA", "kVA"):
        return None
    factor = 1000 if unit in ("kW", "kVA") else 1
    power = number * factor
    if abs(power) > 100_000:
        return None
    return power, unit in ("VA", "kVA")


def budget_current(
    contract_kva: str,
    grid: GridPower,
    car_w: float,
    *,
    current_a: int = 0,
    reserve_va: int = RESERVE_VA,
) -> int:
    """Budget the EV against measured grid import only.

    The meter already includes every household load, PV and battery.
    Never add speculative generation or battery capacity to the budget.
    Treat active-power readings conservatively; prefer a real VA meter.
    """
    headroom = int(contract_kva) * 1000 - reserve_va - grid.net_import_va
    prospective = max(0, floor((headroom + max(0, car_w)) / MAX_MAINS_VOLTAGE))
    if headroom < 0:
        # Reduce promptly even if a fresh car-power reading is not available.
        # At minimum mains voltage each amp removes less power.
        reduction = ceil(-headroom / MIN_MAINS_VOLTAGE)
        return max(0, min(prospective, current_a - reduction))
    # Do not unnecessarily reduce a current already being drawn within the
    # measured budget. An idle/limited EV must use the prospective envelope.
    if current_a > 0 and car_w >= current_a * MIN_MAINS_VOLTAGE:
        return max(current_a, prospective)
    return prospective
