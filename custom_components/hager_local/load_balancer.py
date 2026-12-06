"""Apply the configured load budget through the confirmed Hager current control."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
from typing import Any

from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval

from .api import HagerApiError, HagerEmcSnapshot, HagerWallboxSnapshot
from .const import DOMAIN
from .coordinator import HagerDataUpdateCoordinator
from .current_control import (
    CurrentControlError,
    configured_current,
    current_bounds,
    current_update_pending,
    validate_live_configuration,
)
from .entity import parse_hager_datetime
from .load_balancing import (
    CHARGE_SWITCH,
    CONTRACT_KVA,
    CONTRACTS,
    CONTROL_INHIBIT,
    DEFAULT_CONTRACT,
    FLOW_MAX_AGE,
    FLOW_EXPORT_POSITIVE,
    GRID_EXPORT,
    GRID_EXPORT_POSITIVE,
    GRID_IMPORT,
    GRID_NET,
    GRID_RESERVE_VA,
    RESERVE_VA,
    LOAD_MODE,
    LOAD_WALLBOX,
    MAX_MAINS_VOLTAGE,
    METER_MAX_AGE,
    GridPower,
    budget_current,
    power_reading,
    reading_is_fresh,
)
from .telemetry_data import bounded_number, finite_number

LOGGER = logging.getLogger(__name__)
EVALUATION_INTERVAL = timedelta(seconds=2)
STABLE_HEADROOM_SECONDS = 15
RETRY_DELAY_SECONDS = 45
INCREASE_STEP_A = 2
TESLA_ZENDURE_SOLAR = "tesla_zendure_solar"


def flow_grid_reading(emc: HagerEmcSnapshot, now: datetime) -> tuple[float, datetime] | None:
    """Only reuse Flow house-meter measurements with a recent source timestamp."""
    timestamp = parse_hager_datetime(emc.live_status.get("time"))
    if timestamp is None or not reading_is_fresh(timestamp, now, FLOW_MAX_AGE):
        return None
    watts = bounded_number(emc.root_grid_power, -100_000, 100_000)
    return (watts, timestamp) if watts is not None else None


@dataclass(frozen=True, slots=True)
class LoadBalancingStatus:
    """Last evaluation, available for display without sending any commands."""

    wallbox_key: str | None = None
    state: str = "waiting"
    target_a: int | None = None
    current_a: int | None = None
    grid: GridPower | None = None


class HagerLoadBalancer:
    """Manage one single-phase wallbox per Hager Local configuration."""

    def __init__(self, coordinator: HagerDataUpdateCoordinator) -> None:
        self.coordinator = coordinator
        self.hass = coordinator.hass
        self.options = coordinator.entry.options
        self._registry = er.async_get(self.hass)
        self.signal = f"{DOMAIN}_load_balancing_{coordinator.entry.entry_id}"
        self.grid_source = (
            self.options.get(GRID_NET) or self.options.get(GRID_IMPORT) or "hager_flow"
        )
        self.status = LoadBalancingStatus(state="off" if self.mode == "off" else "waiting")
        self._stop_timer = None
        self._stop_grid_listener = None
        self._stop_coordinator_listener = None
        self._lock = asyncio.Lock()
        self._last_command_at: datetime | None = None
        self._headroom_since: datetime | None = None
        self._retry_after: dict[str, datetime] = {}
        self._paused = False
        self._switch_readback: tuple[str, datetime] | None = None

    @property
    def mode(self) -> str:
        return self.options.get(LOAD_MODE, "off")

    @property
    def contract(self) -> str:
        contract = str(self.options.get(CONTRACT_KVA, DEFAULT_CONTRACT))
        return contract if contract in CONTRACTS else DEFAULT_CONTRACT

    @property
    def reserve_va(self) -> int:
        value = bounded_number(self.options.get(GRID_RESERVE_VA), 300, 2000)
        return int(value) if value is not None else RESERVE_VA

    @callback
    def async_set_control_option(self, key: str, value: str) -> None:
        """Persist a wallbox control in the same options used by the setup form."""
        entry = self.coordinator.entry
        if self.hass.config_entries.async_update_entry(entry, options={**entry.options, key: value}):
            self.async_apply_control_options(entry.options)

    @callback
    def async_apply_control_options(self, options: Mapping[str, Any]) -> bool:
        """Apply mode and contract changes without interrupting the controller."""
        if options == self.options:
            return True
        if any(
            self.options.get(key) != options.get(key)
            for key in (self.options.keys() | options.keys()) - {LOAD_MODE, CONTRACT_KVA, GRID_RESERVE_VA}
        ):
            return False
        self.options = options
        self._headroom_since = None
        if self.mode == "off":
            self._async_stop_evaluation()
        else:
            self.async_start()
        self.status = LoadBalancingStatus(
            self._selected_wallbox(), "off" if self.mode == "off" else "waiting"
        )
        async_dispatcher_send(self.hass, self.signal)
        return True

    @callback
    def async_start(self) -> None:
        if self.mode != "off" and self._stop_timer is None:
            self._stop_timer = async_track_time_interval(
                self.hass, self._async_tick, EVALUATION_INTERVAL
            )
            meters = [
                entity_id for key in (GRID_NET, GRID_IMPORT, GRID_EXPORT)
                if (entity_id := self.options.get(key))
            ]
            if meters:
                self._stop_grid_listener = async_track_state_change_event(
                    self.hass, meters, self._async_tick
                )
            self._stop_coordinator_listener = self.coordinator.async_add_listener(
                self._on_coordinator_update
            )

    @callback
    def _on_coordinator_update(self) -> None:
        if self._stop_timer is not None and not self._lock.locked():
            self.hass.async_create_task(self._async_tick(None))

    @callback
    def _async_stop_evaluation(self) -> None:
        if self._stop_timer is not None:
            self._stop_timer()
            self._stop_timer = None
        if self._stop_grid_listener is not None:
            self._stop_grid_listener()
            self._stop_grid_listener = None
        if self._stop_coordinator_listener is not None:
            self._stop_coordinator_listener()
            self._stop_coordinator_listener = None

    async def async_stop(self) -> None:
        self._async_stop_evaluation()
        async with self._lock:
            pass

    @callback
    def _publish(self, status: LoadBalancingStatus) -> None:
        if self.status != status:
            self.status = status
            async_dispatcher_send(self.hass, self.signal)

    async def _async_tick(self, _trigger: object) -> None:
        if self._stop_timer is None or self._lock.locked():
            return
        async with self._lock:
            await self._async_evaluate(datetime.now(UTC))

    def controls_wallbox(self, wallbox_key: str) -> bool:
        """Return whether the wallbox is selected for this controller."""
        return self._selected_wallbox() == wallbox_key

    def _selected_wallbox(self) -> str | None:
        wallboxes = self.coordinator.data.wallboxes
        key = self.options.get(LOAD_WALLBOX)
        if key or len(wallboxes) != 1:
            return key if key in wallboxes else None
        return next(iter(wallboxes))

    def _meter_power(self, entity_id: str, now: datetime) -> tuple[float, bool, datetime] | None:
        state = self.hass.states.get(entity_id)
        if state is None or not reading_is_fresh(state.last_reported, now, METER_MAX_AGE):
            return None
        reading = power_reading(state.state, state.attributes.get("unit_of_measurement"))
        return (*reading, state.last_reported) if reading is not None else None

    def _grid_power(self, wallbox: HagerWallboxSnapshot, now: datetime) -> GridPower | None:
        # Prefer the explicitly selected local meter. If it is unavailable
        # or stale, fall back to Hager Flow (secondary source) rather than
        # silently stopping the load-balancing calculation.
        entity_id = self.options.get(GRID_NET)
        measurement = self._meter_power(entity_id, now) if entity_id else None
        if measurement is not None:
            watts, apparent, measured_at = measurement
            if not apparent and self.options.get(GRID_EXPORT_POSITIVE):
                watts = -watts
            return GridPower(
                max(0, watts), 0 if apparent else max(0, -watts), apparent, measured_at
            )

        emc = self.coordinator.data.emcs.get(wallbox.emc_hardware_id)
        flow_reading = flow_grid_reading(emc, now) if emc is not None else None
        flow_power, flow_time = flow_reading if flow_reading is not None else (None, None)
        if flow_power is not None and self.options.get(FLOW_EXPORT_POSITIVE):
            flow_power = -flow_power
        import_id = self.options.get(GRID_IMPORT)
        export_id = self.options.get(GRID_EXPORT)
        if import_id:
            reading = self._meter_power(import_id, now)
            if reading is None or reading[0] < 0:
                return None
            imported, apparent, measured_at = reading
        elif flow_power is None:
            return None
        else:
            imported, apparent, measured_at = max(0, flow_power), False, flow_time

        if export_id:
            reading = self._meter_power(export_id, now)
            # Missing export leaves zero export credit. Apparent export is not W.
            exported = max(0, reading[0]) if reading is not None and not reading[1] else 0
        else:
            exported = 0 if import_id else max(0, -(flow_power or 0))
        return GridPower(imported, exported, apparent, measured_at)

    @staticmethod
    def _car_power(configuration: dict[str, Any], current: int) -> float:
        measured = finite_number(configuration.get("pmPowerL1"))
        if measured is None or configuration.get("chargingActive") is not True:
            return 0
        return min(max(0, measured), current * MAX_MAINS_VOLTAGE)

    def _budget_current(self, grid: GridPower, car_w: float, current: int) -> int:
        return budget_current(
            self.contract, grid, car_w, current_a=current, reserve_va=self.reserve_va
        )

    def _fresh_after_command(self, grid: GridPower, wallbox: HagerWallboxSnapshot) -> bool:
        """Do not raise twice on a pre-command grid or charger measurement."""
        if self._last_command_at is None:
            return True
        return (
            grid.measured_at is not None
            and grid.measured_at > self._last_command_at
            and wallbox.configuration_received_at is not None
            and wallbox.configuration_received_at > self._last_command_at
        )

    async def _async_evaluate(self, now: datetime) -> None:
        options = self.options
        key = self._selected_wallbox()
        if not self.coordinator.last_update_success or key is None:
            self._headroom_since = None
            self._publish(LoadBalancingStatus(key))
            return
        wallbox = self.coordinator.data.wallboxes[key]
        if not reading_is_fresh(wallbox.configuration_received_at, now, FLOW_MAX_AGE):
            self._headroom_since = None
            self._publish(LoadBalancingStatus(key))
            return
        configuration = wallbox.properties
        try:
            validate_live_configuration(configuration)
            bounds = current_bounds(configuration)
            current = configured_current(configuration)
        except CurrentControlError:
            self._headroom_since = None
            self._publish(LoadBalancingStatus(key))
            return
        if finite_number(configuration.get("numberPhases")) != 1:
            self._headroom_since = None
            self._publish(LoadBalancingStatus(key, "unsupported_phases"))
            return

        grid = self._grid_power(wallbox, now)
        can_raise = grid is not None and self._fresh_after_command(grid, wallbox)
        target = None
        if grid is not None:
            target = min(
                bounds.maximum,
                self._budget_current(grid, self._car_power(configuration, current), current),
            )
        status = "monitoring"
        connected = configuration.get("type2Plugged") is True
        charging = configuration.get("chargingActive") is True
        if configuration.get("type2Plugged") is False and not charging:
            self._paused = False
            self._switch_readback = None
        if self.mode == "automatic":
            if self._is_inhibited(wallbox):
                self._headroom_since = None
                status = "other_controller"
            else:
                status = await self._async_manage(
                    now, wallbox, current, bounds.minimum, target, can_raise, connected or charging
                )
        else:
            self._headroom_since = None
        if grid is None and status in ("monitoring", "active"):
            status = "missing_grid"
        if self.options is options and self._stop_timer is not None:
            self._publish(LoadBalancingStatus(key, status, target, current, grid))

    async def _async_manage(
        self,
        now: datetime,
        wallbox: HagerWallboxSnapshot,
        current: int,
        minimum: int,
        target: int | None,
        can_raise: bool,
        can_pause: bool,
    ) -> str:
        switch_id = self.options.get(CHARGE_SWITCH)
        switch = self.hass.states.get(switch_id) if switch_id else None
        if self._switch_readback is not None:
            expected, deadline = self._switch_readback
            if switch is not None and switch.state == expected:
                self._paused = expected == STATE_OFF
                self._switch_readback = None
            elif now < deadline:
                return "pending"
            else:
                self._switch_readback = None
                return self._command_failed(
                    "pause" if expected == STATE_OFF else "resume",
                    TimeoutError("Charging switch did not confirm"),
                )
        if self._paused and switch is not None and switch.state == STATE_ON:
            self._paused = False

        below_minimum = target is None or target < minimum
        needs_headroom = self._paused or (target is not None and target > current)
        if below_minimum or not needs_headroom or not can_raise:
            self._headroom_since = None
        elif self._headroom_since is None:
            self._headroom_since = now

        if self._stop_timer is None or self.coordinator.entry.options != self.options:
            return "waiting"
        if below_minimum and can_pause and switch is not None and switch.state == STATE_ON:
            return await self._async_charge_switch(switch_id, turn_on=False)
        if current_update_pending(wallbox.properties):
            self._headroom_since = None
            return "pending"
        if below_minimum:
            if current > minimum:
                return await self._async_set_current(wallbox, minimum)
            if self._paused:
                return "paused"
            return "missing_grid" if target is None else "below_minimum"
        if current > target or (self._paused and current > minimum):
            return await self._async_set_current(wallbox, minimum if self._paused else target)
        if self._headroom_since is None:
            return "paused" if self._paused else "active"
        if (now - self._headroom_since).total_seconds() < STABLE_HEADROOM_SECONDS:
            return "paused" if self._paused else "active"
        if self._paused:
            if switch is not None and switch.state == STATE_OFF:
                return await self._async_charge_switch(switch_id, turn_on=True)
            return "paused"
        return await self._async_set_current(wallbox, min(target, current + INCREASE_STEP_A))

    def _can_write(self, wallbox: HagerWallboxSnapshot, target: int, live: dict[str, Any]) -> bool:
        if (
            self._stop_timer is None or self.mode != "automatic"
            or self.coordinator.entry.options != self.options or self._is_inhibited(wallbox)
            or finite_number(live.get("numberPhases")) != 1
        ):
            return False
        current = configured_current(live)
        if target <= current:
            return True
        now = datetime.now(UTC)
        grid = self._grid_power(wallbox, now)
        return (
            grid is not None and self._fresh_after_command(grid, wallbox)
            and target <= self._budget_current(grid, self._car_power(live, current), current)
        )

    def _is_inhibited(self, wallbox: HagerWallboxSnapshot) -> bool:
        if entity_id := self.options.get(CONTROL_INHIBIT):
            state = self.hass.states.get(entity_id)
            if state is None or state.state != STATE_OFF:
                return True

        # Tesla Zendure Solaire can use our number entity to drive this same
        # wallbox. Leave that controller in charge while its live mode is on.
        current_entity = self._registry.async_get_entity_id(
            "number", DOMAIN, f"{wallbox.device_id}_charge_current_limit"
        )
        if current_entity is None:
            return False
        for entry in self.hass.config_entries.async_entries(TESLA_ZENDURE_SOLAR):
            modulation = entry.options.get("modulation_mode", entry.data.get("modulation_mode"))
            target = entry.options.get("current_entity", entry.data.get("current_entity"))
            if entry.state is not ConfigEntryState.LOADED or not modulation or target != current_entity:
                continue
            entity_id = self._registry.async_get_entity_id(
                "switch", TESLA_ZENDURE_SOLAR, f"{entry.entry_id}_live_control"
            )
            switch = self.hass.states.get(entity_id) if entity_id else None
            if switch is not None and switch.state != STATE_OFF:
                return True
        return False

    async def _async_set_current(self, wallbox: HagerWallboxSnapshot, target: int) -> str:
        direction = "decrease" if target < configured_current(wallbox.properties) else "increase"
        if (retry_at := self._retry_after.get(direction)) and datetime.now(UTC) < retry_at:
            return "command_failed"
        self._headroom_since = None
        options = self.options
        try:
            await self.coordinator.api.async_set_max_charge_current(
                wallbox, target,
                can_write=lambda value, live: (
                    self.options is options and self._can_write(wallbox, value, live)
                ),
            )
        except HagerApiError as err:
            if self.options is not options:
                return "waiting"
            return self._command_failed(direction, err)
        self._last_command_at = datetime.now(UTC)
        return "active"

    async def _async_charge_switch(self, switch_id: str, *, turn_on: bool) -> str:
        direction = "resume" if turn_on else "pause"
        if (retry_at := self._retry_after.get(direction)) and datetime.now(UTC) < retry_at:
            return "command_failed"
        self._headroom_since = None
        try:
            async with asyncio.timeout(20):
                await self.hass.services.async_call(
                    "switch",
                    "turn_on" if turn_on else "turn_off",
                    {"entity_id": switch_id},
                    blocking=True,
                )
        except (HomeAssistantError, TimeoutError) as err:
            return self._command_failed(direction, err)
        self._last_command_at = datetime.now(UTC)
        self._switch_readback = (
            STATE_ON if turn_on else STATE_OFF, datetime.now(UTC) + timedelta(seconds=30)
        )
        return "pending"

    def _command_failed(self, direction: str, error: Exception) -> str:
        self._retry_after[direction] = datetime.now(UTC) + timedelta(seconds=RETRY_DELAY_SECONDS)
        LOGGER.warning("Hager load-balancing command could not complete (%s)", type(error).__name__)
        return "command_failed"
