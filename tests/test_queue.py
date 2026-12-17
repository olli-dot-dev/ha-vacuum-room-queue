"""Tests for driving the vacuum through the room queue."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.vacuum_room_queue.const import (
    CONF_AREA_SENSOR,
    CONF_AREAS,
    CONF_DOCK_EVERY,
    CONF_DOCK_SENSOR,
    CONF_EARLY_FINISH,
    CONF_METHOD,
    CONF_SCRIPT,
    CONF_START_TIMEOUT,
    CONF_VACUUM,
    DEFAULT_START_TIMEOUT_MINUTES,
    DISPATCH_GRACE_SECONDS,
    DOCK_SETTLE_SECONDS,
    DOCK_WAIT_SECONDS,
    DOMAIN,
    METHOD_SCRIPT,
)

from .conftest import SENSOR, VACUUM, Vacuum

START_TIMEOUT_SECONDS = DEFAULT_START_TIMEOUT_MINUTES * 60


async def call(hass: HomeAssistant, service: str, **data: Any) -> None:
    await hass.services.async_call(
        DOMAIN, service, {"entity_id": SENSOR, **data}, blocking=True
    )
    await hass.async_block_till_done()


async def wait(hass: HomeAssistant, seconds: float) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


async def report(hass: HomeAssistant, vacuum: Vacuum, activity: str) -> None:
    vacuum.set(activity)
    await hass.async_block_till_done()


def attrs(hass: HomeAssistant) -> dict[str, Any]:
    state = hass.states.get(SENSOR)
    assert state is not None
    return dict(state.attributes)


def status(hass: HomeAssistant) -> str:
    state = hass.states.get(SENSOR)
    assert state is not None
    return state.state


@pytest.mark.usefixtures("loaded")
async def test_sensor_lists_mapped_rooms(
    hass: HomeAssistant, areas: dict[str, str]
) -> None:
    assert status(hass) == "idle"
    # Bath has no segments, so it is not offered.
    assert attrs(hass)["rooms"] == [
        {"id": areas["Kitchen"], "name": "Kitchen"},
        {"id": areas["Living"], "name": "Living"},
        {"id": areas["Hall"], "name": "Hall"},
    ]
    assert attrs(hass)["vacuum_entity_id"] == VACUUM
    assert attrs(hass)["rooms_hint"] is None


@pytest.mark.usefixtures("loaded")
async def test_full_run_with_changes_while_cleaning(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    kitchen, living, hall = areas["Kitchen"], areas["Living"], areas["Hall"]
    await call(hass, "set_queue", areas=[kitchen, living])
    await call(hass, "start")
    assert vacuum.cleaned() == [kitchen]
    assert status(hass) == "running"
    assert attrs(hass)["current_area"] == kitchen
    assert attrs(hass)["queue"] == [living]

    await report(hass, vacuum, "cleaning")
    await wait(hass, DISPATCH_GRACE_SECONDS + 1)

    # While cleaning the kitchen: reorder and add a room.
    await call(hass, "add_area", area_id=hall, position=0)
    assert attrs(hass)["queue"] == [hall, living]

    await report(hass, vacuum, "returning")
    assert vacuum.cleaned() == [kitchen, hall]
    assert attrs(hass)["current_area"] == hall
    assert attrs(hass)["done"] == [kitchen]

    # Stale "returning" states right after the dispatch are ignored.
    await report(hass, vacuum, "docked")
    assert attrs(hass)["current_area"] == hall

    await report(hass, vacuum, "cleaning")
    await wait(hass, DISPATCH_GRACE_SECONDS + 1)
    await call(hass, "remove_area", area_id=living)
    await report(hass, vacuum, "returning")

    assert vacuum.cleaned() == [kitchen, hall]
    assert status(hass) == "idle"
    assert attrs(hass)["current_area"] is None
    assert attrs(hass)["done"] == [kitchen, hall]
    # Returning already, nobody needs to send it home.
    assert vacuum.calls["return_to_base"] == []


@pytest.mark.usefixtures("loaded")
async def test_idle_after_last_room_sends_vacuum_home(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    await call(hass, "start", areas=[areas["Kitchen"]])
    await report(hass, vacuum, "cleaning")
    await wait(hass, DISPATCH_GRACE_SECONDS + 1)
    await report(hass, vacuum, "idle")
    assert status(hass) == "idle"
    assert len(vacuum.calls["return_to_base"]) == 1


@pytest.mark.usefixtures("loaded")
async def test_already_cleaning_robot_is_judged_after_grace(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    kitchen, living = areas["Kitchen"], areas["Living"]
    await call(hass, "start", areas=[kitchen, living])
    await report(hass, vacuum, "cleaning")
    await wait(hass, DISPATCH_GRACE_SECONDS + 1)

    # Skipping sends the next room; the state stays "cleaning".
    await call(hass, "skip")
    assert vacuum.cleaned() == [kitchen, living]
    await wait(hass, DISPATCH_GRACE_SECONDS + 1)
    await wait(hass, START_TIMEOUT_SECONDS + 1)
    assert status(hass) == "running"

    await report(hass, vacuum, "returning")
    assert status(hass) == "idle"
    # Skipped rooms are not done.
    assert attrs(hass)["done"] == [living]


@pytest.mark.usefixtures("loaded")
async def test_robot_that_does_not_start(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    await call(hass, "start", areas=[areas["Kitchen"]])
    await wait(hass, START_TIMEOUT_SECONDS + 1)
    assert status(hass) == "error"
    assert attrs(hass)["error"] == "did_not_start"

    # Retry sends the same room again.
    await call(hass, "start")
    assert vacuum.cleaned() == [areas["Kitchen"]] * 2
    await report(hass, vacuum, "cleaning")
    assert status(hass) == "running"
    assert attrs(hass)["error"] is None


@pytest.mark.usefixtures("loaded")
async def test_late_start_recovers_from_error(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    await call(hass, "start", areas=[areas["Kitchen"]])
    await wait(hass, START_TIMEOUT_SECONDS + 1)
    await report(hass, vacuum, "cleaning")
    assert status(hass) == "running"


@pytest.mark.usefixtures("loaded")
async def test_pause_resume_and_vacuum_error(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    await call(hass, "start", areas=[areas["Kitchen"], areas["Hall"]])
    await report(hass, vacuum, "cleaning")
    await call(hass, "pause")
    assert status(hass) == "paused"
    assert len(vacuum.calls["pause"]) == 1
    await report(hass, vacuum, "paused")

    await call(hass, "start")
    assert len(vacuum.calls["start"]) == 1
    assert status(hass) == "running"

    await report(hass, vacuum, "error")
    assert status(hass) == "error"
    assert attrs(hass)["error"] == "vacuum_error"
    # Fixed on the robot itself and resumed there.
    await report(hass, vacuum, "cleaning")
    assert status(hass) == "running"

    # Paused in the vendor app.
    await report(hass, vacuum, "paused")
    assert status(hass) == "paused"


@pytest.mark.usefixtures("loaded")
async def test_docked_while_paused_ends_the_run(
    hass: HomeAssistant,
    vacuum: Vacuum,
    areas: dict[str, str],
    freezer: FrozenDateTimeFactory,
) -> None:
    await call(hass, "start", areas=[areas["Kitchen"], areas["Hall"]])
    await report(hass, vacuum, "cleaning")
    await report(hass, vacuum, "paused")
    # Paused in the app for a while, then sent home there.
    await _pass(hass, freezer, 1)
    await report(hass, vacuum, "returning")
    assert status(hass) == "paused"
    await report(hass, vacuum, "docked")
    assert status(hass) == "idle"
    assert attrs(hass)["queue"] == [areas["Kitchen"], areas["Hall"]]


@pytest.mark.usefixtures("loaded")
async def test_stop_puts_room_back(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    await call(hass, "start", areas=[areas["Kitchen"], areas["Hall"]])
    await report(hass, vacuum, "cleaning")
    await call(hass, "stop")
    assert status(hass) == "idle"
    assert attrs(hass)["queue"] == [areas["Kitchen"], areas["Hall"]]
    assert len(vacuum.calls["return_to_base"]) == 1
    # The robot driving home does not finish anything.
    await wait(hass, DISPATCH_GRACE_SECONDS + 1)
    await report(hass, vacuum, "returning")
    assert vacuum.cleaned() == [areas["Kitchen"]]


@pytest.mark.usefixtures("loaded")
async def test_skip_and_remove_last_room(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    await call(hass, "start", areas=[areas["Kitchen"]])
    await report(hass, vacuum, "cleaning")
    await call(hass, "remove_area", area_id=areas["Kitchen"])
    assert status(hass) == "idle"
    assert attrs(hass)["current_area"] is None
    assert len(vacuum.calls["return_to_base"]) == 1


@pytest.mark.usefixtures("loaded")
async def test_stop_without_return_home_uses_stop(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    await call(hass, "start", areas=[areas["Kitchen"]])
    vacuum.set("cleaning", features=0)
    await hass.async_block_till_done()
    await call(hass, "stop")
    assert len(vacuum.calls["stop"]) == 1


@pytest.mark.usefixtures("loaded")
async def test_queue_editing_rules(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    kitchen, living, hall = areas["Kitchen"], areas["Living"], areas["Hall"]
    # Rooms may repeat.
    await call(hass, "set_queue", areas=[kitchen, living, kitchen])
    assert attrs(hass)["queue"] == [kitchen, living, kitchen]
    await call(hass, "add_area", area_id=hall, position=1)
    assert attrs(hass)["queue"] == [kitchen, hall, living, kitchen]
    await call(hass, "add_area", area_id=hall, position=99)
    assert attrs(hass)["queue"] == [kitchen, hall, living, kitchen, hall]

    # Removing by position takes only that entry...
    await call(hass, "remove_area", area_id=kitchen, position=3)
    assert attrs(hass)["queue"] == [kitchen, hall, living, hall]
    # ...and nothing when the entry is not that room any more (stale card).
    await call(hass, "remove_area", area_id=kitchen, position=1)
    await call(hass, "remove_area", area_id=kitchen, position=42)
    assert attrs(hass)["queue"] == [kitchen, hall, living, hall]
    # Without a position every entry of the room goes.
    await call(hass, "remove_area", area_id=hall)
    assert attrs(hass)["queue"] == [kitchen, living]

    await call(hass, "start")
    # The current room can be queued again.
    await call(hass, "add_area", area_id=kitchen, position=0)
    assert attrs(hass)["queue"] == [kitchen, living]

    await call(hass, "clear")
    assert attrs(hass)["queue"] == []
    assert attrs(hass)["current_area"] == kitchen
    # Starting while running does nothing.
    await call(hass, "start")
    assert vacuum.cleaned() == [kitchen]


@pytest.mark.usefixtures("loaded")
async def test_room_cleaned_several_times(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await call(hass, "start", areas=[kitchen, kitchen, hall])
    for _ in range(3):
        await report(hass, vacuum, "cleaning")
        await wait(hass, DISPATCH_GRACE_SECONDS + 1)
        await report(hass, vacuum, "returning")
    assert vacuum.cleaned() == [kitchen, kitchen, hall]
    assert attrs(hass)["done"] == [kitchen, kitchen, hall]
    assert status(hass) == "idle"


@pytest.mark.usefixtures("loaded")
async def test_remove_room_everywhere_also_skips_it(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await call(hass, "start", areas=[kitchen, kitchen, hall, kitchen])
    await report(hass, vacuum, "cleaning")
    await call(hass, "remove_area", area_id=kitchen)
    assert attrs(hass)["current_area"] == hall
    assert attrs(hass)["queue"] == []
    assert vacuum.cleaned() == [kitchen, hall]


@pytest.mark.usefixtures("loaded")
async def test_invalid_requests(hass: HomeAssistant, areas: dict[str, str]) -> None:
    with pytest.raises(ServiceValidationError, match="bath"):
        await call(hass, "set_queue", areas=[areas["Bath"]])
    with pytest.raises(ServiceValidationError):
        await call(hass, "start")
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "start", {"entity_id": "sensor.nope"}, blocking=True
        )
    # Nothing to pause, skip or stop.
    await call(hass, "pause")
    await call(hass, "skip")
    await call(hass, "stop")
    await call(hass, "remove_area", area_id=areas["Hall"])
    assert status(hass) == "idle"


@pytest.mark.usefixtures("loaded")
async def test_vacuum_entity_id_also_addresses_queue(
    hass: HomeAssistant, areas: dict[str, str]
) -> None:
    await hass.services.async_call(
        DOMAIN,
        "set_queue",
        {"entity_id": VACUUM, "areas": [areas["Hall"]]},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert attrs(hass)["queue"] == [areas["Hall"]]


@pytest.mark.usefixtures("loaded")
async def test_failing_command_is_an_error(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    async def fail(_call: Any) -> None:
        raise ServiceValidationError("nope")

    hass.services.async_register("vacuum", "clean_area", fail)
    with pytest.raises(ServiceValidationError):
        await call(hass, "start", areas=[areas["Kitchen"]])
    assert status(hass) == "error"
    assert attrs(hass)["error"] == "command_failed"


@pytest.mark.usefixtures("loaded")
async def test_failing_next_room_does_not_raise(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    await call(hass, "start", areas=[areas["Kitchen"], areas["Hall"]])
    await report(hass, vacuum, "cleaning")
    await wait(hass, DISPATCH_GRACE_SECONDS + 1)

    async def fail(_call: Any) -> None:
        raise ServiceValidationError("nope")

    hass.services.async_register("vacuum", "clean_area", fail)
    await report(hass, vacuum, "returning")
    assert status(hass) == "error"
    assert attrs(hass)["current_area"] == areas["Hall"]


@pytest.mark.usefixtures("loaded")
async def test_area_registry_changes_reach_the_sensor(
    hass: HomeAssistant, areas: dict[str, str]
) -> None:
    from homeassistant.helpers import area_registry as ar  # noqa: PLC0415

    ar.async_get(hass).async_update(areas["Hall"], name="Corridor")
    await hass.async_block_till_done()
    assert {"id": areas["Hall"], "name": "Corridor"} in attrs(hass)["rooms"]


async def test_script_method(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    script_calls = async_mock_service(hass, "script", "turn_on")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Robot",
        data={CONF_VACUUM: VACUUM},
        options={
            CONF_METHOD: METHOD_SCRIPT,
            CONF_SCRIPT: "script.clean_room",
            CONF_AREAS: [areas["Bath"], areas["Kitchen"]],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert [room["name"] for room in attrs(hass)["rooms"]] == ["Bath", "Kitchen"]

    await call(hass, "start", areas=[areas["Bath"]])
    assert script_calls[0].data == {
        "entity_id": "script.clean_room",
        "variables": {
            "area_id": areas["Bath"],
            "area_name": "Bath",
            "vacuum_entity_id": VACUUM,
        },
    }
    assert vacuum.calls["clean_area"] == []


async def test_options_limit_rooms(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_VACUUM: VACUUM},
        options={CONF_AREAS: [areas["Hall"], areas["Bath"], areas["Kitchen"]]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # Bath is configured but has no segments.
    assert [room["name"] for room in attrs(hass)["rooms"]] == ["Hall", "Kitchen"]


@pytest.mark.parametrize(
    ("saved_status", "activity", "expected_status", "expected_current"),
    [
        ("running", "cleaning", "running", "Kitchen"),
        ("running", "paused", "paused", "Kitchen"),
        ("running", "docked", "idle", None),
        ("paused", "paused", "paused", "Kitchen"),
    ],
)
async def test_restore(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    vacuum: Vacuum,
    entry: MockConfigEntry,
    areas: dict[str, str],
    saved_status: str,
    activity: str,
    expected_status: str,
    expected_current: str | None,
) -> None:
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {
            "queue": [areas["Hall"]],
            "current": areas["Kitchen"],
            "done": [],
            "status": saved_status,
            "error": None,
        },
    }
    vacuum.set(activity)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert status(hass) == expected_status
    current = areas[expected_current] if expected_current else None
    assert attrs(hass)["current_area"] == current
    if current is None:
        assert attrs(hass)["queue"] == [areas["Kitchen"], areas["Hall"]]


async def test_restore_running_finishes_after_start(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    vacuum: Vacuum,
    entry: MockConfigEntry,
    areas: dict[str, str],
) -> None:
    """The vacuum is not loaded yet when Home Assistant starts."""
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {
            "queue": [areas["Hall"]],
            "current": areas["Kitchen"],
            "done": [],
            "status": "running",
            "error": "bogus",
        },
    }
    hass.states.async_remove(VACUUM)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert status(hass) == "running"
    await report(hass, vacuum, "returning")
    assert vacuum.cleaned() == [areas["Hall"]]


async def test_restore_idle_and_garbage(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    vacuum: Vacuum,
    entry: MockConfigEntry,
    areas: dict[str, str],
) -> None:
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {"queue": [areas["Hall"]], "current": None, "status": "weird"},
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert status(hass) == "idle"
    assert attrs(hass)["queue"] == [areas["Hall"]]


async def test_unload(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(loaded.entry_id)
    await hass.async_block_till_done()
    state = hass.states.get(SENSOR)
    assert state is not None
    assert state.state == "unavailable"


@pytest.mark.usefixtures("loaded")
async def test_rooms_hint_when_mapping_disappears(hass: HomeAssistant) -> None:
    """The card says why there are no rooms (e.g. map reset in the vacuum)."""
    er.async_get(hass).async_update_entity_options(
        VACUUM, "vacuum", {"area_mapping": {}, "last_seen_segments": []}
    )
    await hass.async_block_till_done()
    assert attrs(hass)["rooms"] == []
    assert attrs(hass)["rooms_hint"] == "no_mapping"


async def test_rooms_hint_when_options_exclude_all(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_VACUUM: VACUUM},
        options={CONF_AREAS: [areas["Bath"]]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert attrs(hass)["rooms_hint"] == "no_rooms"


async def test_start_timeout_from_options(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    """Slow docks (mop washing): the wait for "cleaning" is configurable."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_VACUUM: VACUUM},
        options={CONF_AREAS: [], CONF_START_TIMEOUT: 2},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await call(hass, "start", areas=[areas["Kitchen"]])
    # wait() counts from now, not cumulatively.
    await wait(hass, 119)
    assert status(hass) == "running"
    await wait(hass, 121)
    assert status(hass) == "error"
    assert attrs(hass)["error"] == "did_not_start"


async def _run_rooms(hass: HomeAssistant, vacuum: Vacuum, rooms: list[str]) -> None:
    """Clean the rooms one after the other until the queue is idle."""
    await call(hass, "start", areas=rooms)
    for _ in rooms:
        await report(hass, vacuum, "cleaning")
        await wait(hass, DISPATCH_GRACE_SECONDS + 1)
        await report(hass, vacuum, "returning")
    assert status(hass) == "idle"


@pytest.mark.usefixtures("loaded")
async def test_history_of_this_and_previous_run(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    assert attrs(hass)["history"] == {
        "current": {"started": None, "rooms": []},
        "previous": None,
    }

    # A room cleaned twice shows up twice, each with its own time.
    await _run_rooms(hass, vacuum, [kitchen, kitchen])
    first = attrs(hass)["history"]
    assert first["current"]["started"] is not None
    assert [room["area"] for room in first["current"]["rooms"]] == [kitchen, kitchen]
    assert all(room["finished"] for room in first["current"]["rooms"])
    assert first["previous"] is None

    # A new run moves this one to "previous".
    await _run_rooms(hass, vacuum, [hall])
    second = attrs(hass)["history"]
    assert second["previous"] == first["current"]
    assert [room["area"] for room in second["current"]["rooms"]] == [hall]

    # Clearing while idle starts over, too; an empty run is not archived.
    await call(hass, "clear")
    third = attrs(hass)["history"]
    assert third["previous"] == second["current"]
    assert third["current"] == {"started": None, "rooms": []}
    await call(hass, "clear")
    assert attrs(hass)["history"]["previous"] == second["current"]

    # The last cleaning per room stays, independent of the runs.
    assert attrs(hass)["last_cleaned"] == {
        kitchen: first["current"]["rooms"][1]["finished"],
        hall: second["current"]["rooms"][0]["finished"],
    }


@pytest.mark.usefixtures("loaded")
async def test_skipped_room_is_not_last_cleaned(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    await call(hass, "start", areas=[areas["Kitchen"], areas["Hall"]])
    await report(hass, vacuum, "cleaning")
    await wait(hass, DISPATCH_GRACE_SECONDS + 1)
    await call(hass, "skip")
    assert attrs(hass)["last_cleaned"] == {}


async def test_history_survives_restart_and_old_storage(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    vacuum: Vacuum,
    entry: MockConfigEntry,
    areas: dict[str, str],
) -> None:
    previous = {
        "started": "2026-11-18T08:00:00+00:00",
        "rooms": [{"area": areas["Hall"], "finished": "2026-11-18T08:10:00+00:00"}],
    }
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {
            "queue": [],
            "current": None,
            # Saved by 0.1.0: no times yet.
            "done": [areas["Kitchen"]],
            "status": "idle",
            "error": None,
            "previous_run": previous,
        },
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert attrs(hass)["history"] == {
        "current": {
            "started": None,
            "rooms": [{"area": areas["Kitchen"], "finished": None}],
        },
        "previous": previous,
    }
    # Older stores: the last cleaning per room comes from the history.
    assert attrs(hass)["last_cleaned"] == {areas["Hall"]: "2026-11-18T08:10:00+00:00"}


async def _vacuum_call(hass: HomeAssistant, service: str, **data: Any) -> None:
    """A service call from elsewhere in HA (tile card, automation)."""
    await hass.services.async_call("vacuum", service, data, blocking=True)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("service", "target", "then"),
    [
        ("return_to_base", {"entity_id": VACUUM}, "returning"),
        ("stop", {"entity_id": [VACUUM, "vacuum.other"]}, "idle"),
        ("stop", {"entity_id": "all"}, "idle"),
    ],
)
@pytest.mark.usefixtures("loaded")
async def test_stop_from_elsewhere_in_ha_ends_run(
    hass: HomeAssistant,
    vacuum: Vacuum,
    areas: dict[str, str],
    service: str,
    target: dict[str, Any],
    then: str,
) -> None:
    """Not mistaken for a finished room: no next room is sent."""
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await call(hass, "start", areas=[kitchen, hall])
    await report(hass, vacuum, "cleaning")
    await wait(hass, DISPATCH_GRACE_SECONDS + 1)

    await _vacuum_call(hass, service, **target)
    await report(hass, vacuum, then)
    assert status(hass) == "idle"
    assert attrs(hass)["current_area"] is None
    assert attrs(hass)["queue"] == [kitchen, hall]
    assert vacuum.cleaned() == [kitchen]


@pytest.mark.usefixtures("loaded")
async def test_stop_of_another_vacuum_is_ignored(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    await call(hass, "start", areas=[areas["Kitchen"]])
    await report(hass, vacuum, "cleaning")
    await _vacuum_call(hass, "stop", entity_id="vacuum.other")
    assert status(hass) == "running"


async def test_own_script_stopping_the_vacuum_is_not_an_abort(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    """A room script may stop the vacuum before sending it to the room."""

    async def clean_room(service_call: ServiceCall) -> None:
        await hass.services.async_call(
            "vacuum",
            "stop",
            {"entity_id": VACUUM},
            blocking=True,
            context=Context(parent_id=service_call.context.id),
        )

    hass.services.async_register("script", "turn_on", clean_room)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_VACUUM: VACUUM},
        options={
            CONF_METHOD: METHOD_SCRIPT,
            CONF_SCRIPT: "script.clean_room",
            CONF_AREAS: [areas["Bath"], areas["Kitchen"]],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    await call(hass, "start", areas=[areas["Bath"], areas["Kitchen"]])
    assert len(vacuum.calls["stop"]) == 1
    assert status(hass) == "running"
    assert attrs(hass)["current_area"] == areas["Bath"]


FINISH = "sensor.robot_estimated_finish"


def finish(hass: HomeAssistant) -> str:
    state = hass.states.get(FINISH)
    assert state is not None
    return state.state


async def _clean_room(
    hass: HomeAssistant, vacuum: Vacuum, freezer: FrozenDateTimeFactory, minutes: float
) -> None:
    """The vacuum starts the room it was sent to and needs this long."""
    await report(hass, vacuum, "cleaning")
    await _pass(hass, freezer, minutes)
    await report(hass, vacuum, "returning")


async def _pass(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, minutes: float
) -> None:
    freezer.tick(timedelta(minutes=minutes))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def _iso_in(minutes: float) -> str:
    return (
        (dt_util.utcnow() + timedelta(minutes=minutes))
        .replace(microsecond=0)
        .isoformat()
    )


@pytest.mark.usefixtures("loaded")
async def test_estimated_finish_learns_room_durations(
    hass: HomeAssistant,
    vacuum: Vacuum,
    areas: dict[str, str],
    freezer: FrozenDateTimeFactory,
) -> None:
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await call(hass, "start", areas=[kitchen, hall, kitchen])
    # Nothing measured yet: no estimate.
    assert attrs(hass)["durations"] == {}
    assert attrs(hass)["estimated_finish"] is None
    assert finish(hass) == "unknown"
    assert attrs(hass)["room_started"] == dt_util.utcnow().isoformat()

    await _clean_room(hass, vacuum, freezer, 10)
    assert attrs(hass)["durations"] == {kitchen: 600}
    # The hall was never measured, so it counts like a typical room.
    expected = _iso_in(10 + 10)
    assert attrs(hass)["estimated_finish"] == expected
    assert dt_util.parse_datetime(finish(hass)) == dt_util.parse_datetime(expected)

    # A pause does not count as cleaning time.
    await report(hass, vacuum, "cleaning")
    await _pass(hass, freezer, 4)
    await call(hass, "pause")
    assert attrs(hass)["estimated_finish"] is None
    await report(hass, vacuum, "paused")
    await _pass(hass, freezer, 5)
    await report(hass, vacuum, "cleaning")  # resumed on the robot
    assert attrs(hass)["estimated_finish"] == _iso_in(6 + 10)
    await _pass(hass, freezer, 6)
    await report(hass, vacuum, "returning")
    assert attrs(hass)["durations"] == {kitchen: 600, hall: 600}

    await _clean_room(hass, vacuum, freezer, 12)
    assert status(hass) == "idle"
    # The median of the runs of a room.
    assert attrs(hass)["durations"] == {kitchen: 660, hall: 600}
    assert attrs(hass)["estimated_finish"] is None
    assert attrs(hass)["room_started"] is None
    assert finish(hass) == "unknown"


@pytest.mark.usefixtures("loaded")
async def test_estimated_finish_of_a_room_taking_longer(
    hass: HomeAssistant,
    vacuum: Vacuum,
    areas: dict[str, str],
    freezer: FrozenDateTimeFactory,
) -> None:
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await call(hass, "start", areas=[kitchen])
    await _clean_room(hass, vacuum, freezer, 10)

    await call(hass, "start", areas=[kitchen, hall])
    await report(hass, vacuum, "cleaning")
    await _pass(hass, freezer, 15)
    # Overdue: the kitchen is taken as done any moment, and the estimate
    # moves on by itself every minute.
    assert attrs(hass)["estimated_finish"] == _iso_in(10)
    await _pass(hass, freezer, 1)
    assert attrs(hass)["estimated_finish"] == _iso_in(10)


@pytest.mark.usefixtures("loaded")
async def test_rooms_done_within_a_minute_are_not_measured(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    await _run_rooms(hass, vacuum, [areas["Kitchen"]])
    assert attrs(hass)["durations"] == {}


async def test_durations_survive_restart(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    vacuum: Vacuum,
    entry: MockConfigEntry,
    areas: dict[str, str],
    freezer: FrozenDateTimeFactory,
) -> None:
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    started = dt_util.utcnow() - timedelta(minutes=4)
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {
            "queue": [hall],
            "current": kitchen,
            "done": [],
            "status": "running",
            "error": None,
            "room_started": started.isoformat(),
            "durations": {kitchen: [600, 700, 500], hall: [300], "x": "garbage"},
        },
    }
    vacuum.set("cleaning")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert attrs(hass)["durations"] == {kitchen: 600, hall: 300}
    assert attrs(hass)["estimated_finish"] == _iso_in(6 + 5)


async def _learn(
    hass: HomeAssistant,
    vacuum: Vacuum,
    freezer: FrozenDateTimeFactory,
    area: str,
    runs: int = 2,
) -> None:
    """Clean a room a few times, 10 minutes each."""
    await call(hass, "start", areas=[area] * runs)
    for _ in range(runs):
        await _clean_room(hass, vacuum, freezer, 10)
    assert status(hass) == "idle"


@pytest.mark.usefixtures("loaded")
async def test_room_left_early_waits_for_the_vacuum_to_go_on(
    hass: HomeAssistant,
    vacuum: Vacuum,
    areas: dict[str, str],
    freezer: FrozenDateTimeFactory,
) -> None:
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await _learn(hass, vacuum, freezer, kitchen)

    await call(hass, "start", areas=[kitchen, hall])
    await report(hass, vacuum, "cleaning")
    await _pass(hass, freezer, 4)
    # 4 of usually 10 minutes: off to wash the mops, most likely.
    await report(hass, vacuum, "returning")
    assert attrs(hass)["waiting_to_resume"] is True
    assert attrs(hass)["current_area"] == kitchen
    assert status(hass) == "running"
    await report(hass, vacuum, "docked")
    await _pass(hass, freezer, 3)
    assert vacuum.cleaned() == [kitchen] * 3

    await report(hass, vacuum, "cleaning")
    assert attrs(hass)["waiting_to_resume"] is False
    await _pass(hass, freezer, 6)
    await report(hass, vacuum, "returning")
    assert vacuum.cleaned() == [kitchen] * 3 + [hall]
    # The wash in between does not count.
    assert attrs(hass)["durations"][kitchen] == 600
    assert attrs(hass)["done"] == [kitchen]


@pytest.mark.usefixtures("loaded")
async def test_room_left_early_is_done_when_the_vacuum_stays(
    hass: HomeAssistant,
    vacuum: Vacuum,
    areas: dict[str, str],
    freezer: FrozenDateTimeFactory,
) -> None:
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await _learn(hass, vacuum, freezer, kitchen)

    await call(hass, "start", areas=[kitchen, hall])
    await report(hass, vacuum, "cleaning")
    await _pass(hass, freezer, 4)
    left = dt_util.utcnow().isoformat()
    await report(hass, vacuum, "returning")
    await report(hass, vacuum, "docked")
    await _pass(hass, freezer, DEFAULT_START_TIMEOUT_MINUTES)
    # A small room this time (a door was closed): done when it left.
    assert attrs(hass)["waiting_to_resume"] is False
    assert vacuum.cleaned()[-1] == hall
    assert attrs(hass)["history"]["current"]["rooms"] == [
        {"area": kitchen, "finished": left}
    ]
    assert attrs(hass)["durations"][kitchen] == 600  # median of 600, 600, 240


@pytest.mark.usefixtures("loaded")
async def test_skip_while_waiting_for_the_vacuum(
    hass: HomeAssistant,
    vacuum: Vacuum,
    areas: dict[str, str],
    freezer: FrozenDateTimeFactory,
) -> None:
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await _learn(hass, vacuum, freezer, kitchen)
    await call(hass, "start", areas=[kitchen, hall])
    await report(hass, vacuum, "cleaning")
    await _pass(hass, freezer, 4)
    await report(hass, vacuum, "returning")
    await call(hass, "skip")
    assert attrs(hass)["waiting_to_resume"] is False
    assert attrs(hass)["current_area"] == hall
    # The hold is gone: its timer does not finish the hall.
    await _pass(hass, freezer, DEFAULT_START_TIMEOUT_MINUTES)
    assert attrs(hass)["current_area"] == hall


@pytest.mark.parametrize(("early_finish", "runs"), [(0, 2), (60, 1)])
async def test_no_waiting_when_off_or_not_measured_enough(
    hass: HomeAssistant,
    vacuum: Vacuum,
    entry: MockConfigEntry,
    areas: dict[str, str],
    freezer: FrozenDateTimeFactory,
    early_finish: int,
    runs: int,
) -> None:
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_EARLY_FINISH: early_finish}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await _learn(hass, vacuum, freezer, kitchen, runs)

    await call(hass, "start", areas=[kitchen, hall])
    await report(hass, vacuum, "cleaning")
    await _pass(hass, freezer, 4)
    await report(hass, vacuum, "returning")
    assert attrs(hass)["waiting_to_resume"] is False
    assert vacuum.cleaned()[-1] == hall


# ----------------------------------------------------------------------
# Mop wash in the middle of a room (Valetudo/Dreame: "paused" for a second,
# then "returning" to the dock, then on with the same room)


async def _wash_break(hass: HomeAssistant, vacuum: Vacuum) -> None:
    await report(hass, vacuum, "paused")
    await report(hass, vacuum, "returning")
    await report(hass, vacuum, "docked")


@pytest.mark.usefixtures("loaded")
async def test_wash_break_keeps_the_room(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await call(hass, "start", areas=[kitchen, hall])
    await report(hass, vacuum, "cleaning")
    await wait(hass, DISPATCH_GRACE_SECONDS + 1)

    await _wash_break(hass, vacuum)
    assert status(hass) == "running"
    assert attrs(hass)["current_area"] == kitchen
    assert attrs(hass)["queue"] == [hall]
    assert attrs(hass)["waiting_to_resume"] is True
    assert vacuum.cleaned() == [kitchen]

    await report(hass, vacuum, "cleaning")
    assert attrs(hass)["waiting_to_resume"] is False
    await report(hass, vacuum, "returning")
    assert vacuum.cleaned() == [kitchen, hall]
    assert attrs(hass)["done"] == [kitchen]


@pytest.mark.usefixtures("loaded")
async def test_wash_break_without_going_on_ends_the_run(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await call(hass, "start", areas=[kitchen, hall])
    await report(hass, vacuum, "cleaning")
    await _wash_break(hass, vacuum)
    await wait(hass, START_TIMEOUT_SECONDS + 1)
    assert status(hass) == "idle"
    assert attrs(hass)["waiting_to_resume"] is False
    assert attrs(hass)["queue"] == [kitchen, hall]
    assert attrs(hass)["done"] == []
    assert vacuum.cleaned() == [kitchen]


@pytest.mark.usefixtures("loaded")
async def test_pause_from_the_card_is_no_wash_break(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await call(hass, "start", areas=[kitchen, hall])
    await report(hass, vacuum, "cleaning")
    await call(hass, "pause")
    await _wash_break(hass, vacuum)
    assert status(hass) == "idle"
    assert attrs(hass)["queue"] == [kitchen, hall]


# ----------------------------------------------------------------------
# Stop at the dock every X m²

AREA_SENSOR = "sensor.robot_area"
DOCK_SENSOR = "sensor.robot_dock"


def _area(hass: HomeAssistant, square_meters: float, unit: str = "m²") -> None:
    value = square_meters * 10000 if unit == "cm²" else square_meters
    hass.states.async_set(AREA_SENSOR, str(value), {"unit_of_measurement": unit})


async def _dock(hass: HomeAssistant, state: str) -> None:
    hass.states.async_set(DOCK_SENSOR, state)
    await hass.async_block_till_done()


async def _setup_dock_stop(
    hass: HomeAssistant, entry: MockConfigEntry, *, dock_sensor: bool = True
) -> None:
    options = {**entry.options, CONF_DOCK_EVERY: 10, CONF_AREA_SENSOR: AREA_SENSOR}
    if dock_sensor:
        options[CONF_DOCK_SENSOR] = DOCK_SENSOR
    hass.config_entries.async_update_entry(entry, options=options)
    _area(hass, 0)
    hass.states.async_set(DOCK_SENSOR, "idle")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _room(hass: HomeAssistant, vacuum: Vacuum, square_meters: float) -> None:
    """The vacuum cleans the room it was sent to: a new job, from 0 m²."""
    _area(hass, 0, "cm²")
    await report(hass, vacuum, "cleaning")
    await wait(hass, DISPATCH_GRACE_SECONDS + 1)
    _area(hass, square_meters, "cm²")
    await report(hass, vacuum, "returning")


async def test_stop_at_the_dock_after_the_set_area(
    hass: HomeAssistant,
    vacuum: Vacuum,
    entry: MockConfigEntry,
    areas: dict[str, str],
    freezer: FrozenDateTimeFactory,
) -> None:
    await _setup_dock_stop(hass, entry)
    kitchen, living, hall = areas["Kitchen"], areas["Living"], areas["Hall"]
    await call(hass, "start", areas=[kitchen, living, hall])

    await _room(hass, vacuum, 6)
    assert attrs(hass)["area_since_dock"] == 6
    assert vacuum.cleaned() == [kitchen, living]

    await _room(hass, vacuum, 5)
    # 11 m² since the dock: the hall waits until the mops are washed.
    assert attrs(hass)["docking"] is True
    assert attrs(hass)["current_area"] is None
    assert attrs(hass)["queue"] == [hall]
    assert attrs(hass)["done"] == [kitchen, living]
    assert status(hass) == "running"
    assert vacuum.cleaned() == [kitchen, living]
    # It is on its way already.
    assert vacuum.calls["return_to_base"] == []

    await report(hass, vacuum, "docked")
    assert attrs(hass)["area_since_dock"] == 0
    await _dock(hass, "cleaning")
    await _pass(hass, freezer, 3)
    # Sent while the station washes, the room would be ignored.
    assert vacuum.cleaned() == [kitchen, living]

    await _dock(hass, "drying")
    assert attrs(hass)["docking"] is False
    assert attrs(hass)["current_area"] == hall
    assert vacuum.cleaned() == [kitchen, living, hall]


async def test_stop_at_the_dock_without_station_sensor(
    hass: HomeAssistant,
    vacuum: Vacuum,
    entry: MockConfigEntry,
    areas: dict[str, str],
    freezer: FrozenDateTimeFactory,
) -> None:
    await _setup_dock_stop(hass, entry, dock_sensor=False)
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await call(hass, "start", areas=[kitchen, hall])
    await report(hass, vacuum, "cleaning")
    await wait(hass, DISPATCH_GRACE_SECONDS + 1)
    _area(hass, 12)
    # This one stops where it is: it is sent home.
    await report(hass, vacuum, "idle")
    assert attrs(hass)["docking"] is True
    assert len(vacuum.calls["return_to_base"]) == 1

    await report(hass, vacuum, "docked")
    await _pass(hass, freezer, DOCK_WAIT_SECONDS / 60 - 1)
    assert vacuum.cleaned() == [kitchen]
    await _pass(hass, freezer, 1)
    assert vacuum.cleaned() == [kitchen, hall]


async def test_station_that_settles_quickly(
    hass: HomeAssistant,
    vacuum: Vacuum,
    entry: MockConfigEntry,
    areas: dict[str, str],
    freezer: FrozenDateTimeFactory,
) -> None:
    await _setup_dock_stop(hass, entry)
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await call(hass, "start", areas=[kitchen, hall])
    await _room(hass, vacuum, 10)
    await report(hass, vacuum, "docked")
    # The station sensor may lag behind: give it a moment first.
    await _pass(hass, freezer, 0.1)
    assert vacuum.cleaned() == [kitchen]
    await _pass(hass, freezer, DOCK_SETTLE_SECONDS / 60)
    assert vacuum.cleaned() == [kitchen, hall]


async def test_wash_break_counts_as_a_dock_visit(
    hass: HomeAssistant,
    vacuum: Vacuum,
    entry: MockConfigEntry,
    areas: dict[str, str],
) -> None:
    await _setup_dock_stop(hass, entry)
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await call(hass, "start", areas=[kitchen, hall])
    await report(hass, vacuum, "cleaning")
    await wait(hass, DISPATCH_GRACE_SECONDS + 1)
    _area(hass, 8)
    await _wash_break(hass, vacuum)
    await report(hass, vacuum, "cleaning")
    _area(hass, 14)
    await report(hass, vacuum, "returning")
    # Only the 6 m² after the wash count.
    assert attrs(hass)["area_since_dock"] == 6
    assert attrs(hass)["docking"] is False
    assert vacuum.cleaned() == [kitchen, hall]


async def test_skip_stop_and_clear_while_at_the_dock(
    hass: HomeAssistant,
    vacuum: Vacuum,
    entry: MockConfigEntry,
    areas: dict[str, str],
) -> None:
    await _setup_dock_stop(hass, entry)
    kitchen, living, hall = areas["Kitchen"], areas["Living"], areas["Hall"]
    await call(hass, "start", areas=[kitchen, living, hall])
    await _room(hass, vacuum, 10)
    assert attrs(hass)["docking"] is True
    await call(hass, "skip")
    assert attrs(hass)["docking"] is False
    assert vacuum.cleaned() == [kitchen, living]

    await _room(hass, vacuum, 10)
    assert attrs(hass)["docking"] is True
    await call(hass, "pause")
    assert status(hass) == "paused"
    assert attrs(hass)["docking"] is False
    await call(hass, "start")
    assert vacuum.cleaned() == [kitchen, living, hall]
    # Still the same run.
    assert attrs(hass)["done"] == [kitchen, living]

    await call(hass, "add_area", area_id=kitchen)
    await _room(hass, vacuum, 10)
    assert attrs(hass)["docking"] is True
    await call(hass, "clear")
    assert status(hass) == "idle"
    assert attrs(hass)["docking"] is False


async def test_stop_at_the_dock_ended_from_elsewhere(
    hass: HomeAssistant,
    vacuum: Vacuum,
    entry: MockConfigEntry,
    areas: dict[str, str],
) -> None:
    await _setup_dock_stop(hass, entry)
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await call(hass, "start", areas=[kitchen, hall])
    await _room(hass, vacuum, 10)
    await hass.services.async_call(
        "vacuum", "stop", {"entity_id": VACUUM}, blocking=True
    )
    await hass.async_block_till_done()
    assert status(hass) == "idle"
    assert attrs(hass)["docking"] is False
    assert attrs(hass)["queue"] == [hall]


async def test_stop_at_the_dock_off_without_area_sensor(
    hass: HomeAssistant,
    vacuum: Vacuum,
    entry: MockConfigEntry,
    areas: dict[str, str],
) -> None:
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_DOCK_EVERY: 1}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await call(hass, "start", areas=[kitchen, hall])
    await _room(hass, vacuum, 50)
    assert attrs(hass)["docking"] is False
    assert vacuum.cleaned() == [kitchen, hall]


@pytest.mark.parametrize(
    ("state", "unit"),
    [("unavailable", "m²"), ("unknown", "m²"), ("abc", "m²"), ("12", "furlong")],
)
async def test_unusable_area_sensor_counts_nothing(
    hass: HomeAssistant,
    vacuum: Vacuum,
    entry: MockConfigEntry,
    areas: dict[str, str],
    state: str,
    unit: str,
) -> None:
    await _setup_dock_stop(hass, entry)
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await call(hass, "start", areas=[kitchen, hall])
    await report(hass, vacuum, "cleaning")
    await wait(hass, DISPATCH_GRACE_SECONDS + 1)
    hass.states.async_set(AREA_SENSOR, state, {"unit_of_measurement": unit})
    await report(hass, vacuum, "returning")
    assert attrs(hass)["area_since_dock"] == 0
    assert vacuum.cleaned() == [kitchen, hall]


async def test_area_sensor_without_unit_is_square_meters(
    hass: HomeAssistant,
    vacuum: Vacuum,
    entry: MockConfigEntry,
    areas: dict[str, str],
) -> None:
    await _setup_dock_stop(hass, entry)
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await call(hass, "start", areas=[kitchen, hall])
    await report(hass, vacuum, "cleaning")
    await wait(hass, DISPATCH_GRACE_SECONDS + 1)
    hass.states.async_set(AREA_SENSOR, "4")
    # Already docked when the room is done: the stop starts right there.
    hass.states.async_set(AREA_SENSOR, "12")
    await report(hass, vacuum, "docked")
    assert attrs(hass)["docking"] is True
    assert vacuum.calls["return_to_base"] == []
    await _dock(hass, "idle")


async def test_vacuum_trouble_on_the_way_to_the_dock(
    hass: HomeAssistant,
    vacuum: Vacuum,
    entry: MockConfigEntry,
    areas: dict[str, str],
) -> None:
    await _setup_dock_stop(hass, entry)
    kitchen, living, hall = areas["Kitchen"], areas["Living"], areas["Hall"]
    await call(hass, "start", areas=[kitchen, living, hall])
    await _room(hass, vacuum, 10)
    # Never gets there: the next room goes out after the start timeout.
    await wait(hass, START_TIMEOUT_SECONDS + 1)
    assert attrs(hass)["docking"] is False
    assert vacuum.cleaned() == [kitchen, living]

    await _room(hass, vacuum, 10)
    await report(hass, vacuum, "error")
    assert status(hass) == "error"
    assert attrs(hass)["error"] == "vacuum_error"
    assert attrs(hass)["docking"] is False
    # Retry goes on with the run.
    await call(hass, "start")
    assert vacuum.cleaned() == [kitchen, living, hall]
    assert attrs(hass)["done"] == [kitchen, living]


async def test_queue_emptied_while_at_the_dock(
    hass: HomeAssistant,
    vacuum: Vacuum,
    entry: MockConfigEntry,
    areas: dict[str, str],
    freezer: FrozenDateTimeFactory,
) -> None:
    await _setup_dock_stop(hass, entry)
    kitchen, hall = areas["Kitchen"], areas["Hall"]
    await call(hass, "start", areas=[kitchen, hall])
    await _room(hass, vacuum, 10)
    await call(hass, "remove_area", area_id=hall)
    await report(hass, vacuum, "docked")
    await _pass(hass, freezer, 1)
    assert status(hass) == "idle"
    assert attrs(hass)["docking"] is False
    assert vacuum.cleaned() == [kitchen]


@pytest.mark.usefixtures("loaded")
async def test_failing_pause_keeps_running(
    hass: HomeAssistant, vacuum: Vacuum, areas: dict[str, str]
) -> None:
    await call(hass, "start", areas=[areas["Kitchen"]])
    await report(hass, vacuum, "cleaning")

    async def fail(call: ServiceCall) -> None:
        raise HomeAssistantError("offline")

    hass.services.async_register("vacuum", "pause", fail)
    with pytest.raises(HomeAssistantError):
        await call(hass, "pause")
    assert status(hass) == "running"


async def test_area_since_dock_survives_restart(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    vacuum: Vacuum,
    entry: MockConfigEntry,
) -> None:
    key = f"{DOMAIN}.{entry.entry_id}"
    hass_storage[key] = {
        "version": 1,
        "key": key,
        "data": {"queue": [], "current": None, "area_since_dock": 7.5},
    }
    await _setup_dock_stop(hass, entry)
    assert attrs(hass)["area_since_dock"] == 7.5
    # Back at the dock: washed.
    await report(hass, vacuum, "cleaning")
    await report(hass, vacuum, "docked")
    assert attrs(hass)["area_since_dock"] == 0
