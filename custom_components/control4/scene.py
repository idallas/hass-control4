"""Platform for Control4 Advanced Lighting Scenes."""
from __future__ import annotations

import json
import logging
from typing import Any

from homeassistant.components.scene import Scene
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_CONTROLLER_UNIQUE_ID,
    CONF_DIRECTOR,
    CONF_DIRECTOR_ALL_ITEMS,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

# Composer Pro's "Advanced Lighting" agent. Lighting scenes are not Control4
# items of their own - they live inside this agent, which is why they never show
# up in the item list that the other platforms enumerate. The agent item exposes
# ACTIVATE_SCENE / DEACTIVATE_SCENE / TOGGLE_SCENE, each taking a SCENE_ID, and
# advertises the scene list at the URI below.
CONTROL4_ADV_LIGHTING_PROXY = "control4_agent_adv_lighting"
ADV_LIGHTING_AGENT_URI = "/api/v1/agents/advanced_lighting"
ACTIVATE_SCENE_COMMAND = "ACTIVATE_SCENE"


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up Control4 lighting scenes from a config entry."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    director = entry_data[CONF_DIRECTOR]
    director_all_items = entry_data[CONF_DIRECTOR_ALL_ITEMS]

    agent_id = next(
        (
            item["id"]
            for item in director_all_items
            if item.get("proxy") == CONTROL4_ADV_LIGHTING_PROXY and item.get("id")
        ),
        None,
    )
    if agent_id is None:
        _LOGGER.debug(
            "No Advanced Lighting agent found on this Control4 system, "
            "lighting scenes will not be set up"
        )
        return

    try:
        scenes = json.loads(await director.send_get_request(ADV_LIGHTING_AGENT_URI))
    except Exception:  # noqa: BLE001 - never block setup of other platforms
        _LOGGER.exception("Failed to retrieve Control4 lighting scenes")
        return

    entity_list = []
    for scene in scenes:
        scene_id = scene.get("scene_id")
        scene_name = scene.get("name")
        # scene_id 0 is valid, so check for None explicitly.
        if scene_id is None or not scene_name:
            _LOGGER.warning("Skipping malformed Control4 lighting scene: %s", scene)
            continue
        entity_list.append(
            Control4Scene(entry_data, entry, agent_id, int(scene_id), str(scene_name))
        )

    _LOGGER.debug("Adding %s Control4 lighting scenes", len(entity_list))
    async_add_entities(entity_list)


class Control4Scene(Scene):  # type: ignore[misc]
    """A lighting scene from the Control4 Advanced Lighting agent."""

    _attr_should_poll = False
    # The scene name from Composer is the whole name. Without this, HA prefixes
    # the device name, giving voice-hostile names like
    # "Control4 Advanced Lighting Conversation".
    _attr_has_entity_name = False

    def __init__(
        self,
        entry_data: dict,
        entry: ConfigEntry,
        agent_id: int,
        scene_id: int,
        name: str,
    ) -> None:
        """Initialize a Control4 lighting scene."""
        super().__init__()
        self.entry = entry
        self.entry_data = entry_data
        self._agent_id = agent_id
        self._scene_id = scene_id
        self._attr_name = name
        self._controller_unique_id = entry_data[CONF_CONTROLLER_UNIQUE_ID]
        # Namespaced deliberately: scene ids are numbered independently of
        # Control4 item ids, so a bare id would collide with another entity.
        self._attr_unique_id = (
            f"{self._controller_unique_id}_adv_lighting_scene_{scene_id}"
        )

    @property
    def device_info(self) -> DeviceInfo:
        """Group all lighting scenes under the Advanced Lighting agent."""
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self._controller_unique_id}_adv_lighting")},
            manufacturer="Control4",
            model="Advanced Lighting",
            name="Control4 Advanced Lighting",
            via_device=(DOMAIN, self._controller_unique_id),
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the Control4 identifiers behind this scene."""
        return {"scene id": self._scene_id, "agent item id": self._agent_id}

    async def async_activate(self, **kwargs: Any) -> None:
        """Activate the lighting scene on the Control4 controller."""
        await self.entry_data[CONF_DIRECTOR].send_post_request(
            f"/api/v1/items/{self._agent_id}/commands",
            ACTIVATE_SCENE_COMMAND,
            {"SCENE_ID": self._scene_id},
        )
