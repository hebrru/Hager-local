"""The Hager Local integration."""

from __future__ import annotations

from dataclasses import dataclass
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .api import HagerApiClient
from .const import DOMAIN, PLATFORMS
from .coordinator import HagerDataUpdateCoordinator
from .entity import emc_device_info
from .load_balancer import HagerLoadBalancer

LOGGER = logging.getLogger(__name__)
UNSUPPORTED_ENTITY_SUFFIXES: tuple[str, ...] = ()


@dataclass(slots=True)
class HagerLocalRuntimeData:
    """Runtime data for Hager Local."""

    api: HagerApiClient
    coordinator: HagerDataUpdateCoordinator
    load_balancer: HagerLoadBalancer


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the Hager Local integration."""
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Hager Local from a config entry."""
    api = HagerApiClient(hass, entry)
    coordinator = HagerDataUpdateCoordinator(hass, entry, api)
    cached_snapshot = await coordinator.async_load_cached_snapshot()
    api.prime_cached_snapshot(cached_snapshot)

    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryAuthFailed:
        raise
    except ConfigEntryNotReady:
        if cached_snapshot is None:
            raise

        LOGGER.warning(
            "Hager Local could not complete the startup refresh for %s; using cached data",
            entry.title,
        )
        coordinator.async_set_updated_data(cached_snapshot)
        hass.async_create_task(coordinator.async_refresh())

    load_balancer = HagerLoadBalancer(coordinator)
    entry.runtime_data = HagerLocalRuntimeData(api, coordinator, load_balancer)
    _async_remove_unsupported_entities(hass, entry)
    registry = dr.async_get(hass)
    registered_emcs: set[str] = set()

    @callback
    def async_register_emcs() -> None:
        # Child devices refer to Flow via via_device, so register it first.
        for emc in coordinator.data.emcs.values():
            if emc.device_id not in registered_emcs:
                info = emc_device_info(emc)
                registry.async_get_or_create(
                    config_entry_id=entry.entry_id,
                    **(info.as_dict() if hasattr(info, "as_dict") else info),
                )
                registered_emcs.add(emc.device_id)

    async_register_emcs()
    entry.async_on_unload(coordinator.async_add_listener(async_register_emcs))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload_options))
    load_balancer.async_start()
    return True


async def _async_reload_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Keep the controller running for credential and wallbox control updates."""
    runtime = entry.runtime_data
    if runtime is not None and not runtime.load_balancer.async_apply_control_options(entry.options):
        await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a Hager Local config entry."""
    load_balancer = entry.runtime_data.load_balancer
    await load_balancer.async_stop()
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        entry.runtime_data = None
    else:
        load_balancer.async_start()
    return unload_ok


def _async_remove_unsupported_entities(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove stale entities for unsupported Hager write paths."""
    registry = er.async_get(hass)
    for entity_entry in list(registry.entities.values()):
        if entity_entry.config_entry_id != entry.entry_id:
            continue
        if entity_entry.platform != DOMAIN:
            continue
        unique_id = entity_entry.unique_id or ""
        if unique_id.endswith(UNSUPPORTED_ENTITY_SUFFIXES):
            registry.async_remove(entity_entry.entity_id)
