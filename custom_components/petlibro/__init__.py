import logging

from homeassistant.core import HomeAssistant
from homeassistant.const import Platform
from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntry
from .devices import Device
from .devices.feeders.feeder import Feeder
from .devices.feeders.air_smart_feeder import AirSmartFeeder
from .devices.feeders.granary_smart_feeder import GranarySmartFeeder
from .devices.feeders.granary_smart_camera_feeder import GranarySmartCameraFeeder
from .devices.feeders.one_rfid_smart_feeder import OneRFIDSmartFeeder
from .devices.feeders.polar_wet_food_feeder import PolarWetFoodFeeder
from .devices.feeders.space_smart_feeder import SpaceSmartFeeder
from .devices.fountains.dockstream_smart_fountain import DockstreamSmartFountain
from .devices.fountains.dockstream_smart_rfid_fountain import DockstreamSmartRFIDFountain
from .devices.fountains.dockstream_2_smart_cordless_fountain import Dockstream2SmartCordlessFountain
from .devices.fountains.dockstream_2_smart_fountain import Dockstream2SmartFountain
from .devices.litterboxes.luma_smart_litter_box import LumaSmartLitterBox
from .const import DOMAIN, CONF_EMAIL, CONF_PASSWORD, PLATFORMS
from .hub import PetLibroHub
from .services import async_setup_services, async_unload_services

_LOGGER = logging.getLogger(__name__)

type PetLibroConfigEntry = ConfigEntry[PetLibroHub]

# All device types currently support the same set of platforms
DEFAULT_PLATFORMS = (
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.TEXT,
    Platform.UPDATE,
)

PLATFORMS_BY_TYPE = {
    cls: DEFAULT_PLATFORMS
    for cls in [
        Feeder,
        AirSmartFeeder,
        GranarySmartFeeder,
        GranarySmartCameraFeeder,
        OneRFIDSmartFeeder,
        PolarWetFoodFeeder,
        SpaceSmartFeeder,
        DockstreamSmartFountain,
        DockstreamSmartRFIDFountain,
        Dockstream2SmartCordlessFountain,
        Dockstream2SmartFountain,
        LumaSmartLitterBox,
    ]
}


def get_platforms_for_devices(devices: list[Device]) -> set[Platform]:
    """Get platforms for devices."""
    return {
        platform
        for device in devices
        for device_type, platforms in PLATFORMS_BY_TYPE.items()
        if isinstance(device, device_type)
        for platform in platforms
    }


def _remove_replaced_entities(hass: HomeAssistant, hub: PetLibroHub) -> None:
    """Remove registry entries for entities that a newer entity replaced.

    The Dockstream 2 fountains' "Turn On/Off Indicator" buttons became a single
    indicator switch; without this the old buttons linger as unavailable.
    """
    registry = er.async_get(hass)
    for device in hub.devices.values():
        if not isinstance(device, (Dockstream2SmartCordlessFountain, Dockstream2SmartFountain)):
            continue
        for key in ("light_on", "light_off"):
            entity_id = registry.async_get_entity_id(
                Platform.BUTTON, DOMAIN, f"{device.serial}-{key}"
            )
            if entity_id:
                _LOGGER.debug("Removing replaced entity %s", entity_id)
                registry.async_remove(entity_id)


async def async_setup_entry(hass: HomeAssistant, entry: PetLibroConfigEntry) -> bool:
    """Set up platform from a ConfigEntry."""
    email = entry.data.get(CONF_EMAIL)
    password = entry.data.get(CONF_PASSWORD)

    if not email or not password:
        _LOGGER.error("Email or password is missing in the configuration entry.")
        return False

    hub: PetLibroHub | None = None
    try:
        hub = PetLibroHub(hass, entry)
        entry.runtime_data = hub

        # Also store in hass.data for backward compatibility with services
        hass.data.setdefault(DOMAIN, {})[entry.entry_id] = hub

        await hub._initialize_helpers()
        await hub.load_member()
        await hub.load_devices()
        await hub.load_pets()
        await hub.coordinator.async_config_entry_first_refresh()
        _remove_replaced_entities(hass, hub)
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

        await async_setup_services(hass)

        # Real-time push; degrades to polling on its own if unavailable.
        # Started last so that nothing after it can fail and leak a session.
        await hub.async_start_mqtt()

        _LOGGER.info("Successfully set up PetLibro integration for %s", email)
        return True

    except Exception as err:
        _LOGGER.warning("PetLibro setup failed, will retry: %s", err)
        # HA does not call async_unload_entry for a setup that raised, so
        # anything we started (notably the MQTT session) must be torn down
        # here, or every retry leaves another live client behind.
        if hub is not None:
            try:
                await hub.async_unload()
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Error cleaning up after failed setup", exc_info=True)
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        raise ConfigEntryNotReady(f"PetLibro setup failed: {err}") from err


async def async_unload_entry(hass: HomeAssistant, entry: PetLibroConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unload_ok:
        await entry.runtime_data.async_unload()
        hass.data[DOMAIN].pop(entry.entry_id, None)
        await async_unload_services(hass)
        _LOGGER.info("Successfully unloaded PetLibro entry for %s", entry.data.get(CONF_EMAIL))
    else:
        _LOGGER.error("Failed to unload PetLibro entry for %s", entry.data.get(CONF_EMAIL))

    return unload_ok


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: PetLibroConfigEntry, device_entry: DeviceEntry
) -> bool:
    """Remove a config entry from a device."""
    hub = entry.runtime_data

    return not any(
        identifier
        for identifier in device_entry.identifiers
        if identifier[0] == DOMAIN
        for device in hub.devices.values()
        if device.serial == identifier[1]
    )
