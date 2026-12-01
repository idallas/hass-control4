"""Platform for Control4 Covers (blinds/shades)."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.cover import (
	CoverDeviceClass,
	CoverEntity,
	CoverEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from pyControl4.blind import C4Blind
from pyControl4.relay import C4Relay

from . import Control4Entity
from .const import (
	CONF_DIRECTOR,
	CONF_DIRECTOR_ALL_ITEMS,
	CONTROL4_ENTITY_TYPE,
	DOMAIN,
)
from .director_utils import director_get_entry_variables

_LOGGER = logging.getLogger(__name__)

# Substrings commonly found in Control4 proxy identifiers for window coverings
_COVER_PROXY_SUBSTRINGS = (
	"shade",
	"blind",
	"windowcover",
	"curtain",
	"drap",
)

# Combined relay+contact garage door driver ("Garage Door (Sensor)").
# The same item also gets a binary_sensor entity for its contact state.
CONTROL4_GARAGE_DOOR_PROXY = "relaycontact_garagedoor_c4"


async def async_setup_entry(
	hass: HomeAssistant,
	entry: ConfigEntry,
	async_add_entities: AddEntitiesCallback,
) -> None:
	"""Set up Control4 covers from a config entry."""
	entry_data = hass.data[DOMAIN][entry.entry_id]
	all_items: list[dict[str, Any]] = entry_data[CONF_DIRECTOR_ALL_ITEMS]

	# Build quick lookup by id for parent data
	items_by_id = {item.get("id"): item for item in all_items if "id" in item}

	def _is_cover_proxy(proxy_value: str | None) -> bool:
		if not proxy_value or not isinstance(proxy_value, str):
			return False
		p = proxy_value.lower()
		return any(s in p for s in _COVER_PROXY_SUBSTRINGS)

	# Identify cover entities via proxy type heuristics
	cover_items: list[dict[str, Any]] = [
		item
		for item in all_items
		if item.get("type") == CONTROL4_ENTITY_TYPE
		and item.get("id")
		and (
			_is_cover_proxy(item.get("proxy"))
			or item.get("proxy") == CONTROL4_GARAGE_DOOR_PROXY
		)
	]

	entity_list: list[CoverEntity] = []

	for item in cover_items:
		try:
			item_name = str(item["name"])
			item_id = item["id"]
			item_area = item.get("roomName")
			item_parent_id = item["parentId"]

			item_manufacturer = None
			item_device_name = None
			item_model = None

			parent = items_by_id.get(item_parent_id)
			if parent:
				item_manufacturer = parent.get("manufacturer")
				item_device_name = parent.get("name")
				item_model = parent.get("model")
		except KeyError:
			_LOGGER.exception(
				"Unknown device properties received from Control4: %s",
				item,
			)
			continue

		item_attributes = await director_get_entry_variables(hass, entry, item_id)

		entity_class = (
			Control4GarageDoor
			if item.get("proxy") == CONTROL4_GARAGE_DOOR_PROXY
			else Control4Cover
		)
		entity_list.append(
			entity_class(
				entry_data,
				entry,
				item_name,
				item_id,
				item_device_name,
				item_manufacturer,
				item_model,
				item_parent_id,
				item_area,
				item_attributes,
			)
		)

	async_add_entities(entity_list, True)


class Control4Cover(Control4Entity, CoverEntity):  # type: ignore[misc]
	"""Control4 cover (blinds/shades) entity."""
	_attr_assumed_state = True
	_attr_supported_features = (
		CoverEntityFeature.OPEN
		| CoverEntityFeature.CLOSE
		| CoverEntityFeature.STOP
	)

	def create_api_object(self) -> C4Blind:
		"""Create a pyControl4 device object.
		This exists so the director token used is always the latest one,
		without needing to re-init the entire entity.
		"""
		return C4Blind(self.entry_data[CONF_DIRECTOR], self._idx)

	async def async_added_to_hass(self):
		await super().async_added_to_hass()

	@property
	def current_cover_position(self) -> int | None:  # type: ignore[override]
		"""Unknown in stateless mode to keep both buttons enabled."""
		return None

	@property
	def is_closed(self) -> bool | None:  # type: ignore[override]
		"""Unknown in stateless mode to keep both buttons enabled."""
		return None

	async def async_open_cover(self, **kwargs: Any) -> None:
		"""Open the cover."""
		c4_blind = self.create_api_object()
		await c4_blind.open()

	async def async_close_cover(self, **kwargs: Any) -> None:
		"""Close the cover."""
		c4_blind = self.create_api_object()
		await c4_blind.close()

	async def async_set_cover_position(self, **kwargs: Any) -> None:
		"""No-op in stateless mode (no position slider)."""
		return

	async def async_stop_cover(self, **kwargs: Any) -> None:
		"""Stop the cover."""
		c4_blind = self.create_api_object()
		await c4_blind.stop()


class Control4GarageDoor(Control4Entity, CoverEntity):  # type: ignore[misc]
	"""Control4 garage door (combined relay+contact driver).

	The item's OPEN/CLOSE commands actuate the door; its RelayState
	variable reflects the contact sensor (1 = closed, matching the
	binary_sensor platform's convention for this proxy).
	"""

	_attr_device_class = CoverDeviceClass.GARAGE
	_attr_supported_features = (
		CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE
	)

	def create_api_object(self) -> C4Relay:
		"""Create a pyControl4 device object.

		This exists so the director token used is always the latest one,
		without needing to re-init the entire entity.
		"""
		return C4Relay(self.entry_data[CONF_DIRECTOR], self._idx)

	@property
	def is_closed(self) -> bool | None:  # type: ignore[override]
		"""Return whether the garage door is closed."""
		if "RelayState" in self._extra_state_attributes:
			return bool(self._extra_state_attributes["RelayState"])
		return None

	async def _update_callback(self, device, message):
		"""Update state attributes in hass after receiving a Websocket update for our item id/parent device id."""
		# Message will be False when a Websocket disconnect is detected
		if message is False:
			self._attr_available = False
		elif message["evtName"] == "OnDataToUI":
			self._attr_available = True
			data = message["data"]
			if "relay_state" in data:
				current_state = data["relay_state"].pop("current_state")
				if current_state == "CLOSED":
					self._extra_state_attributes["RelayState"] = 1
				elif current_state == "OPENED":
					self._extra_state_attributes["RelayState"] = 0
				else:
					_LOGGER.error("Unknown relay state %s", current_state)
				await self._data_to_extra_state_attributes(data["relay_state"])
			elif "RelayState" in data:
				# State refresh after a Websocket reconnection
				self._extra_state_attributes["RelayState"] = data["RelayState"]
		self.async_write_ha_state()

	async def async_open_cover(self, **kwargs: Any) -> None:
		"""Open the garage door."""
		await self.create_api_object().open()

	async def async_close_cover(self, **kwargs: Any) -> None:
		"""Close the garage door."""
		await self.create_api_object().close()

	@property
	def device_info(self):  # type: ignore[override]
		"""Return no device info: the item's parent is a room, not a device."""
		return None

