"""A vacuum that 'cleans' a segment for a while, then drives home.

YAML:  vacuum:
         - platform: fake_vacuum

Each room takes its own time (SEGMENT_SECONDS, all above a minute, so the
room queue measures them). To play a mop wash in the middle of a room:

    action: vacuum.send_command
    target: {entity_id: vacuum.fake_robi}
    data: {command: wash_mops}

Like Valetudo/Dreame it then reports "paused" for a second, returning,
docked for WASH_SECONDS, and goes on cleaning the rest of the room.

It also keeps two plain states like a Valetudo robot: sensor.fake_robi_area
(m² of the current cleaning job, from 0 with every new job) and
sensor.fake_robi_dock_status ("cleaning" while the station washes the mops,
then "drying"/"idle"). Rooms sent while the station washes are ignored.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.components.vacuum import (
    Segment,
    StateVacuumEntity,
    VacuumActivity,
    VacuumEntityFeature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

CLEAN_SECONDS = 90  # a room without its own time
RETURN_SECONDS = 8
WASH_SECONDS = 30
AREA_PER_SECOND = 0.1  # m²
AREA_SENSOR = "sensor.fake_robi_area"
DOCK_SENSOR = "sensor.fake_robi_dock_status"
SEGMENT_SECONDS = {"1": 90, "2": 150, "3": 70, "4": 80, "5": 120}
SEGMENTS = [
    Segment("1", "Küche"),
    Segment("2", "Wohnzimmer"),
    Segment("3", "Flur"),
    Segment("4", "Bad"),
    Segment("5", "Schlafzimmer"),
]


async def async_setup_platform(hass: HomeAssistant, config, add_entities, discovery_info=None) -> None:
    add_entities([FakeVacuum()])


class FakeVacuum(StateVacuumEntity):
    _attr_name = "Fake Robi"
    _attr_unique_id = "fake_vacuum_robi"
    _attr_supported_features = (
        VacuumEntityFeature.CLEAN_AREA
        | VacuumEntityFeature.START
        | VacuumEntityFeature.PAUSE
        | VacuumEntityFeature.STOP
        | VacuumEntityFeature.RETURN_HOME
        | VacuumEntityFeature.STATE
        | VacuumEntityFeature.SEND_COMMAND
    )
    _attr_activity = VacuumActivity.DOCKED

    def __init__(self) -> None:
        self._timer = None
        self._dock_timer = None
        self._area_timer = None
        self.cleaning_segments: list[str] = []
        self._remaining: float = 0
        self._ends_at = dt_util.utcnow()
        self._area = 0.0
        self._dock = "idle"

    async def async_added_to_hass(self) -> None:
        self._publish()

    def _publish(self) -> None:
        self.hass.states.async_set(
            AREA_SENSOR,
            str(round(self._area, 1)),
            {"unit_of_measurement": "m²", "device_class": "area", "friendly_name": "Fake Robi Area"},
        )
        self.hass.states.async_set(DOCK_SENSOR, self._dock, {"friendly_name": "Fake Robi Dock"})

    def _set_dock(self, state: str, then: str | None = None, seconds: float = WASH_SECONDS) -> None:
        if self._dock_timer:
            self._dock_timer()
            self._dock_timer = None
        self._dock = state
        self._publish()
        if then is not None:

            @callback
            def _next(_now=None) -> None:
                self._dock_timer = None
                self._set_dock(then)

            self._dock_timer = async_call_later(self.hass, seconds, _next)

    @callback
    def _tick_area(self, _now=None) -> None:
        self._area_timer = None
        if self._attr_activity == VacuumActivity.CLEANING:
            self._area += 5 * AREA_PER_SECOND
            self._publish()
            self._area_timer = async_call_later(self.hass, 5, self._tick_area)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"cleaning_segments": self.cleaning_segments}

    def _cancel(self) -> None:
        if self._timer:
            self._timer()
            self._timer = None

    def _set(self, activity: VacuumActivity) -> None:
        self._attr_activity = activity
        self.async_write_ha_state()
        if activity == VacuumActivity.CLEANING and self._area_timer is None:
            self._area_timer = async_call_later(self.hass, 5, self._tick_area)

    def _schedule(self, seconds: float, action) -> None:
        self._cancel()
        self._timer = async_call_later(self.hass, seconds, action)

    @callback
    def _finish_cleaning(self, _now=None) -> None:
        # Schedule before writing the state: a listener may send the next
        # room from inside the state write.
        self.cleaning_segments = []
        self._schedule(RETURN_SECONDS, self._docked)
        self._set(VacuumActivity.RETURNING)

    @callback
    def _docked(self, _now=None) -> None:
        self._timer = None
        self._set(VacuumActivity.DOCKED)
        # The station washes the mops after every job, then dries them.
        self._set_dock("cleaning", then="drying")

    async def async_get_segments(self) -> list[Segment]:
        return SEGMENTS

    def _clean_for(self, seconds: float) -> None:
        self._ends_at = dt_util.utcnow() + timedelta(seconds=seconds)
        self._set(VacuumActivity.CLEANING)
        self._schedule(seconds, self._finish_cleaning)

    def _left(self) -> float:
        return max((self._ends_at - dt_util.utcnow()).total_seconds(), 1)

    async def async_clean_segments(self, segment_ids: list[str], **kwargs: Any) -> None:
        if self._dock == "cleaning":
            # Like a Dreame robot: ignored while the station washes.
            return
        self._set_dock("idle")
        self._area = 0.0
        self._publish()
        self.cleaning_segments = list(segment_ids)
        self._clean_for(sum(SEGMENT_SECONDS.get(s, CLEAN_SECONDS) for s in segment_ids))

    async def async_start(self) -> None:
        if self._attr_activity == VacuumActivity.PAUSED and self.cleaning_segments:
            self._clean_for(self._remaining or CLEAN_SECONDS)

    async def async_pause(self) -> None:
        if self._attr_activity == VacuumActivity.CLEANING:
            self._remaining = self._left()
            self._cancel()
            self._set(VacuumActivity.PAUSED)

    async def async_send_command(
        self, command: str, params: dict[str, Any] | list[Any] | None = None, **kwargs: Any
    ) -> None:
        if command != "wash_mops" or self._attr_activity != VacuumActivity.CLEANING:
            return
        self._remaining = self._left()
        self._schedule(1, self._off_to_wash)
        self._set(VacuumActivity.PAUSED)

    @callback
    def _off_to_wash(self, _now=None) -> None:
        self._schedule(RETURN_SECONDS, self._washing)
        self._set(VacuumActivity.RETURNING)

    @callback
    def _washing(self, _now=None) -> None:
        self._schedule(WASH_SECONDS, self._wash_done)
        self._set(VacuumActivity.DOCKED)
        self._set_dock("cleaning")

    @callback
    def _wash_done(self, _now=None) -> None:
        self._set_dock("idle")
        self._clean_for(self._remaining)

    async def async_stop(self, **kwargs: Any) -> None:
        self._cancel()
        self.cleaning_segments = []
        self._set(VacuumActivity.IDLE)

    async def async_return_to_base(self, **kwargs: Any) -> None:
        self.cleaning_segments = []
        self._schedule(RETURN_SECONDS, self._docked)
        self._set(VacuumActivity.RETURNING)
