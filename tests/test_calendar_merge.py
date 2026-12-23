from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from enum import IntFlag
import importlib.util
from itertools import combinations
from pathlib import Path
import sys
import types
from typing import Any

import pytest


class CalendarEntityFeature(IntFlag):
    CREATE_EVENT = 1
    DELETE_EVENT = 2
    UPDATE_EVENT = 4


@dataclass
class CalendarEvent:
    start: datetime | date
    end: datetime | date
    summary: str | None = None
    description: str | None = None
    location: str | None = None
    uid: str | None = None
    recurrence_id: str | None = None
    rrule: str | None = None


class CalendarEntity:
    supported_features: int = 0


class HomeAssistantError(Exception):
    pass


class HomeAssistant:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}
        self.services: Any = None


class FakeCalendarComponent:
    def __init__(self, entities: dict[str, CalendarEntity]) -> None:
        self._entities = entities

    def get_entity(self, entity_id: str):
        return self._entities.get(entity_id)


class FakeSourceCalendar(CalendarEntity):
    def __init__(
        self,
        events: list[CalendarEvent],
        features: CalendarEntityFeature,
        should_raise_on_update: bool = False,
        should_raise_on_delete: bool = False,
        created_event_uid: str | None = None,
    ) -> None:
        self._events = events
        self._pending_events: list[CalendarEvent] = []
        self.supported_features = int(features)
        self.should_raise_on_update = should_raise_on_update
        self.should_raise_on_delete = should_raise_on_delete
        self.created_event_uid = created_event_uid
        self.created: list[dict[str, Any]] = []
        self.updated: list[dict[str, Any]] = []
        self.deleted: list[dict[str, Any]] = []
        self.update_calls = 0

    async def async_get_events(
        self, hass: Any, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        return self._events

    async def async_create_event(self, **kwargs: Any) -> None:
        self.created.append(kwargs)
        start = kwargs.get("start_date_time", kwargs.get("start_date"))
        end = kwargs.get("end_date_time", kwargs.get("end_date"))
        if start is None or end is None:
            return

        uid = kwargs.get("uid", self.created_event_uid)
        self._pending_events.append(
            CalendarEvent(
                start=start,
                end=end,
                summary=kwargs.get("summary"),
                description=kwargs.get("description"),
                location=kwargs.get("location"),
                uid=uid,
            )
        )

    async def async_update(self) -> None:
        self.update_calls += 1
        if self._pending_events:
            self._events.extend(self._pending_events)
            self._pending_events = []

    async def async_update_event(
        self,
        uid: str,
        event: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        if self.should_raise_on_update:
            raise RuntimeError("boom-update")
        self.updated.append(
            {
                "uid": uid,
                "event": event,
                "recurrence_id": recurrence_id,
                "recurrence_range": recurrence_range,
            }
        )

    async def async_delete_event(
        self,
        uid: str,
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        if self.should_raise_on_delete:
            raise RuntimeError("boom-delete")
        self.deleted.append(
            {
                "uid": uid,
                "recurrence_id": recurrence_id,
                "recurrence_range": recurrence_range,
            }
        )


class FakeServices:
    def __init__(self, entities: dict[str, CalendarEntity]) -> None:
        self.calls: list[dict[str, Any]] = []
        self._entities = entities

    async def async_call(
        self,
        domain: str,
        service: str,
        data: dict[str, Any],
        blocking: bool = False,
    ) -> None:
        self.calls.append(
            {
                "domain": domain,
                "service": service,
                "data": data,
                "blocking": blocking,
            }
        )
        if domain == "homeassistant" and service == "update_entity":
            entity_id = data["entity_id"]
            entity = self._entities[entity_id]
            if hasattr(entity, "async_update"):
                await entity.async_update()


@pytest.fixture
def calendar_module(monkeypatch: pytest.MonkeyPatch):
    calendar_mod = types.ModuleType("homeassistant.components.calendar")
    calendar_mod.CalendarEntity = CalendarEntity
    calendar_mod.CalendarEntityFeature = CalendarEntityFeature
    calendar_mod.CalendarEvent = CalendarEvent
    calendar_mod.DOMAIN = "calendar"

    config_entries_mod = types.ModuleType("homeassistant.config_entries")
    config_entries_mod.ConfigEntry = object

    core_mod = types.ModuleType("homeassistant.core")
    core_mod.HomeAssistant = HomeAssistant

    exceptions_mod = types.ModuleType("homeassistant.exceptions")
    exceptions_mod.HomeAssistantError = HomeAssistantError

    entity_platform_mod = types.ModuleType("homeassistant.helpers.entity_platform")
    entity_platform_mod.AddEntitiesCallback = object

    dt_mod = types.ModuleType("homeassistant.util.dt")
    dt_mod.as_local = (
        lambda value: value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value
    )
    dt_mod.as_utc = lambda value: value.astimezone(timezone.utc)
    dt_mod.start_of_local_day = lambda value: value.replace(
        hour=0, minute=0, second=0, microsecond=0, tzinfo=timezone.utc
    )
    dt_mod.now = lambda: datetime(2024, 1, 1, 8, 0, 0, tzinfo=timezone.utc)

    util_mod = types.ModuleType("homeassistant.util")
    util_mod.dt = dt_mod

    root = Path(__file__).resolve().parents[1]
    monkeypatch.setitem(sys.modules, "homeassistant", types.ModuleType("homeassistant"))
    monkeypatch.setitem(
        sys.modules, "homeassistant.components", types.ModuleType("homeassistant.components")
    )
    monkeypatch.setitem(sys.modules, "homeassistant.components.calendar", calendar_mod)
    monkeypatch.setitem(sys.modules, "homeassistant.config_entries", config_entries_mod)
    monkeypatch.setitem(sys.modules, "homeassistant.core", core_mod)
    monkeypatch.setitem(sys.modules, "homeassistant.exceptions", exceptions_mod)
    monkeypatch.setitem(sys.modules, "homeassistant.helpers", types.ModuleType("homeassistant.helpers"))
    monkeypatch.setitem(sys.modules, "homeassistant.helpers.entity_platform", entity_platform_mod)
    monkeypatch.setitem(sys.modules, "homeassistant.util", util_mod)
    monkeypatch.setitem(sys.modules, "homeassistant.util.dt", dt_mod)

    custom_components_pkg = types.ModuleType("custom_components")
    custom_components_pkg.__path__ = [str(root / "custom_components")]
    merge_pkg = types.ModuleType("custom_components.calendar_merge")
    merge_pkg.__path__ = [str(root / "custom_components" / "calendar_merge")]
    monkeypatch.setitem(sys.modules, "custom_components", custom_components_pkg)
    monkeypatch.setitem(sys.modules, "custom_components.calendar_merge", merge_pkg)

    const_spec = importlib.util.spec_from_file_location(
        "custom_components.calendar_merge.const",
        root / "custom_components" / "calendar_merge" / "const.py",
    )
    const_module = importlib.util.module_from_spec(const_spec)
    sys.modules[const_spec.name] = const_module
    const_spec.loader.exec_module(const_module)

    calendar_spec = importlib.util.spec_from_file_location(
        "custom_components.calendar_merge.calendar",
        root / "custom_components" / "calendar_merge" / "calendar.py",
    )
    module = importlib.util.module_from_spec(calendar_spec)
    sys.modules[calendar_spec.name] = module
    calendar_spec.loader.exec_module(module)
    return module


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _all_non_empty_source_combinations() -> list[tuple[str, ...]]:
    source_ids = (
        "calendar.google_work",
        "calendar.apple_family",
        "calendar.homeassistant",
    )
    combos: list[tuple[str, ...]] = []
    for size in (1, 2, 3):
        combos.extend(combinations(source_ids, size))
    return combos


def test_merge_deduplicates_by_uid_across_google_caldav_and_native(calendar_module):
    shared_uid = "dup-uid-1"
    entities = {
        "calendar.google_work": FakeSourceCalendar(
            [
                CalendarEvent(
                    uid=shared_uid,
                    summary="Team Standup",
                    start=datetime(2024, 1, 2, 9, 0, tzinfo=timezone.utc),
                    end=datetime(2024, 1, 2, 9, 30, tzinfo=timezone.utc),
                    description="google",
                )
            ],
            CalendarEntityFeature.CREATE_EVENT
            | CalendarEntityFeature.UPDATE_EVENT
            | CalendarEntityFeature.DELETE_EVENT,
        ),
        "calendar.apple_family": FakeSourceCalendar(
            [
                CalendarEvent(
                    uid=shared_uid,
                    summary="Team Standup",
                    start=datetime(2024, 1, 2, 9, 0),
                    end=datetime(2024, 1, 2, 9, 30),
                    description="caldav",
                )
            ],
            CalendarEntityFeature.CREATE_EVENT
            | CalendarEntityFeature.UPDATE_EVENT
            | CalendarEntityFeature.DELETE_EVENT,
        ),
        "calendar.homeassistant": FakeSourceCalendar(
            [
                CalendarEvent(
                    uid=shared_uid,
                    summary="Team Standup",
                    start=datetime(2024, 1, 2, 9, 0, tzinfo=timezone.utc),
                    end=datetime(2024, 1, 2, 9, 30, tzinfo=timezone.utc),
                    description="native",
                )
            ],
            CalendarEntityFeature.CREATE_EVENT
            | CalendarEntityFeature.UPDATE_EVENT
            | CalendarEntityFeature.DELETE_EVENT,
        ),
    }
    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(entities)
    merged = calendar_module.MergedCalendarEntity(
        hass,
        "entry-1",
        "Merged",
        list(entities.keys()),
        "calendar.google_work",
    )

    events = _run(
        merged.async_get_events(
            hass,
            datetime(2024, 1, 1, tzinfo=timezone.utc),
            datetime(2024, 1, 3, tzinfo=timezone.utc),
        )
    )

    assert len(events) == 1
    description = events[0].description or ""
    assert "calendar.google_work" in description
    assert "calendar.apple_family" in description
    assert "calendar.homeassistant" in description


def test_merge_deduplicates_same_event_with_different_uids(calendar_module):
    entities = {
        "calendar.google_work": FakeSourceCalendar(
            [
                CalendarEvent(
                    uid="google-abc",
                    summary="Soccer Practice",
                    start=datetime(2024, 3, 12, 17, 0, tzinfo=timezone.utc),
                    end=datetime(2024, 3, 12, 18, 0, tzinfo=timezone.utc),
                )
            ],
            CalendarEntityFeature.CREATE_EVENT
            | CalendarEntityFeature.UPDATE_EVENT
            | CalendarEntityFeature.DELETE_EVENT,
        ),
        "calendar.apple_family": FakeSourceCalendar(
            [
                CalendarEvent(
                    uid="caldav-xyz",
                    summary="Soccer Practice",
                    start=datetime(2024, 3, 12, 17, 0),
                    end=datetime(2024, 3, 12, 18, 0),
                )
            ],
            CalendarEntityFeature.CREATE_EVENT
            | CalendarEntityFeature.UPDATE_EVENT
            | CalendarEntityFeature.DELETE_EVENT,
        ),
    }
    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(entities)
    merged = calendar_module.MergedCalendarEntity(
        hass,
        "entry-uids",
        "Merged",
        list(entities.keys()),
        "calendar.google_work",
    )

    events = _run(
        merged.async_get_events(
            hass,
            datetime(2024, 3, 1, tzinfo=timezone.utc),
            datetime(2024, 3, 30, tzinfo=timezone.utc),
        )
    )

    assert len(events) == 1
    assert merged._source_map["uid\x00google-abc"] == [
        "calendar.google_work",
        "calendar.apple_family",
    ]
    assert merged._source_map["uid\x00caldav-xyz"] == [
        "calendar.google_work",
        "calendar.apple_family",
    ]


def test_merge_deduplicates_by_title_and_start_when_uid_missing(calendar_module):
    start_naive = datetime(2024, 2, 10, 14, 0)
    start_aware = datetime(2024, 2, 10, 14, 0, tzinfo=timezone.utc)
    entities = {
        "calendar.google_work": FakeSourceCalendar(
            [
                CalendarEvent(
                    summary="No UID Event",
                    start=start_aware,
                    end=datetime(2024, 2, 10, 15, 0, tzinfo=timezone.utc),
                    uid=None,
                )
            ],
            CalendarEntityFeature.CREATE_EVENT
            | CalendarEntityFeature.UPDATE_EVENT
            | CalendarEntityFeature.DELETE_EVENT,
        ),
        "calendar.apple_family": FakeSourceCalendar(
            [
                CalendarEvent(
                    summary="  no uid event  ",
                    start=start_naive,
                    end=datetime(2024, 2, 10, 15, 0),
                    uid=None,
                )
            ],
            CalendarEntityFeature.CREATE_EVENT
            | CalendarEntityFeature.UPDATE_EVENT
            | CalendarEntityFeature.DELETE_EVENT,
        ),
    }

    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(entities)
    merged = calendar_module.MergedCalendarEntity(
        hass,
        "entry-2",
        "Merged",
        list(entities.keys()),
        "calendar.google_work",
    )

    events = _run(
        merged.async_get_events(
            hass,
            datetime(2024, 2, 1, tzinfo=timezone.utc),
            datetime(2024, 2, 28, tzinfo=timezone.utc),
        )
    )

    assert len(events) == 1


def test_merge_deduplicates_all_day_date_events_without_uid(calendar_module):
    event_date = date(2024, 3, 5)
    entities = {
        "calendar.google_work": FakeSourceCalendar(
            [
                CalendarEvent(
                    summary="Holiday",
                    start=event_date,
                    end=event_date,
                    uid=None,
                )
            ],
            CalendarEntityFeature.CREATE_EVENT
            | CalendarEntityFeature.UPDATE_EVENT
            | CalendarEntityFeature.DELETE_EVENT,
        ),
        "calendar.homeassistant": FakeSourceCalendar(
            [
                CalendarEvent(
                    summary="holiday",
                    start=event_date,
                    end=event_date,
                    uid=None,
                )
            ],
            CalendarEntityFeature.CREATE_EVENT
            | CalendarEntityFeature.UPDATE_EVENT
            | CalendarEntityFeature.DELETE_EVENT,
        ),
    }

    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(entities)
    merged = calendar_module.MergedCalendarEntity(
        hass,
        "entry-3",
        "Merged",
        list(entities.keys()),
        "calendar.google_work",
    )

    events = _run(
        merged.async_get_events(
            hass,
            datetime(2024, 3, 1, tzinfo=timezone.utc),
            datetime(2024, 3, 30, tzinfo=timezone.utc),
        )
    )

    assert len(events) == 1


@pytest.mark.parametrize("target", [
    "calendar.google_work",
    "calendar.apple_family",
    "calendar.homeassistant",
])
def test_create_routes_to_default_calendar_for_each_calendar_type(calendar_module, target):
    full = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )
    entities = {
        "calendar.google_work": FakeSourceCalendar([], full),
        "calendar.apple_family": FakeSourceCalendar([], full),
        "calendar.homeassistant": FakeSourceCalendar([], full),
    }
    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(entities)
    hass.services = FakeServices(entities)
    merged = calendar_module.MergedCalendarEntity(
        hass,
        "entry-4",
        "Merged",
        list(entities.keys()),
        target,
    )

    _run(
        merged.async_create_event(
            summary="Created",
            start_date_time=datetime(2024, 1, 2, 10, 0, tzinfo=timezone.utc),
            end_date_time=datetime(2024, 1, 2, 11, 0, tzinfo=timezone.utc),
        )
    )

    for entity_id, source in entities.items():
        if entity_id == target:
            assert source.created == [
                {
                    "summary": "Created",
                    "start_date_time": datetime(
                        2024, 1, 2, 10, 0, tzinfo=timezone.utc
                    ),
                    "end_date_time": datetime(
                        2024, 1, 2, 11, 0, tzinfo=timezone.utc
                    ),
                }
            ]
        else:
            assert source.created == []


def test_create_raises_without_default_calendar(calendar_module):
    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent({})
    hass.services = FakeServices({})
    merged = calendar_module.MergedCalendarEntity(
        hass,
        "entry-5",
        "Merged",
        [],
        None,
    )

    with pytest.raises(HomeAssistantError, match="no default calendar"):
        _run(merged.async_create_event(summary="bad"))


def test_create_raises_when_default_calendar_missing(calendar_module):
    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent({})
    hass.services = FakeServices({})
    merged = calendar_module.MergedCalendarEntity(
        hass,
        "entry-6",
        "Merged",
        [],
        "calendar.google_work",
    )

    with pytest.raises(HomeAssistantError, match="not found"):
        _run(merged.async_create_event(summary="bad"))


def test_create_raises_when_default_calendar_is_read_only(calendar_module):
    entities = {
        "calendar.google_work": FakeSourceCalendar([], CalendarEntityFeature.UPDATE_EVENT)
    }
    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(entities)
    hass.services = FakeServices(entities)
    merged = calendar_module.MergedCalendarEntity(
        hass,
        "entry-7",
        "Merged",
        ["calendar.google_work"],
        "calendar.google_work",
    )

    with pytest.raises(HomeAssistantError, match="does not support creating"):
        _run(merged.async_create_event(summary="bad"))


def test_create_refreshes_default_calendar_and_seeds_source_map(calendar_module):
    full = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )
    entities = {
        "calendar.google_work": FakeSourceCalendar(
            [], full, created_event_uid="google-created-uid"
        ),
        "calendar.apple_family": FakeSourceCalendar([], full),
    }
    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(entities)
    hass.services = FakeServices(entities)
    merged = calendar_module.MergedCalendarEntity(
        hass,
        "entry-7b",
        "Merged",
        list(entities.keys()),
        "calendar.google_work",
    )

    _run(
        merged.async_create_event(
            summary="Created",
            start_date_time=datetime(2024, 1, 2, 10, 0, tzinfo=timezone.utc),
            end_date_time=datetime(2024, 1, 2, 11, 0, tzinfo=timezone.utc),
        )
    )

    assert hass.services.calls == [
        {
            "domain": "homeassistant",
            "service": "update_entity",
            "data": {"entity_id": "calendar.google_work"},
            "blocking": True,
        }
    ]
    assert entities["calendar.google_work"].update_calls == 1
    assert merged._resolve_sources_for_uid("google-created-uid") == [
        "calendar.google_work"
    ]


def test_delete_after_create_uses_seeded_uid_mapping(calendar_module):
    full = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )
    entities = {
        "calendar.google_work": FakeSourceCalendar(
            [], full, created_event_uid="google-created-uid"
        ),
        "calendar.apple_family": FakeSourceCalendar([], full),
    }
    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(entities)
    hass.services = FakeServices(entities)
    merged = calendar_module.MergedCalendarEntity(
        hass,
        "entry-7c",
        "Merged",
        list(entities.keys()),
        "calendar.google_work",
    )

    _run(
        merged.async_create_event(
            summary="Created",
            start_date_time=datetime(2024, 1, 2, 10, 0, tzinfo=timezone.utc),
            end_date_time=datetime(2024, 1, 2, 11, 0, tzinfo=timezone.utc),
        )
    )
    _run(merged.async_delete_event("google-created-uid"))

    assert entities["calendar.google_work"].deleted == [
        {
            "uid": "google-created-uid",
            "recurrence_id": None,
            "recurrence_range": None,
        }
    ]
    assert entities["calendar.apple_family"].deleted == []


def test_seed_source_map_for_created_event_preserves_existing_owners(calendar_module):
    full = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )
    created_start = datetime(2024, 1, 2, 10, 0, tzinfo=timezone.utc)
    created_end = datetime(2024, 1, 2, 11, 0, tzinfo=timezone.utc)
    entities = {
        "calendar.google_work": FakeSourceCalendar(
            [
                CalendarEvent(
                    start=created_start,
                    end=created_end,
                    summary="Created",
                    uid="google-existing-uid",
                )
            ],
            full,
            created_event_uid="google-created-uid",
        ),
        "calendar.apple_family": FakeSourceCalendar([], full),
    }
    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(entities)
    hass.services = FakeServices(entities)
    merged = calendar_module.MergedCalendarEntity(
        hass,
        "entry-7d",
        "Merged",
        list(entities.keys()),
        "calendar.google_work",
    )
    created_key = "summary_start_end\x00created\x002024-01-02T10:00\x002024-01-02T11:00"
    merged._source_map = {
        created_key: ["calendar.apple_family"],
        "uid\x00apple-shared-uid": ["calendar.apple_family"],
    }

    created_event = CalendarEvent(
        start=created_start,
        end=created_end,
        summary="Created",
    )

    _run(
        merged._async_seed_source_map_for_created_event(
            entities["calendar.google_work"],
            "calendar.google_work",
            created_event,
        )
    )

    assert merged._source_map[created_key] == [
        "calendar.apple_family",
        "calendar.google_work",
    ]
    assert merged._source_map["uid\x00google-existing-uid"] == [
        "calendar.apple_family",
        "calendar.google_work",
    ]


@pytest.mark.parametrize("owners", _all_non_empty_source_combinations())
def test_update_proxies_to_all_owner_combinations(calendar_module, owners):
    full = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )
    entities = {
        "calendar.google_work": FakeSourceCalendar([], full),
        "calendar.apple_family": FakeSourceCalendar([], full),
        "calendar.homeassistant": FakeSourceCalendar([], full),
    }

    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(entities)
    merged = calendar_module.MergedCalendarEntity(
        hass,
        "entry-8",
        "Merged",
        list(entities.keys()),
        "calendar.google_work",
    )
    merged._source_map = {"uid\x00event-123": list(owners)}

    payload = {
        "summary": "Changed",
        "description": "Original"
        + calendar_module.MERGE_BLOCK_SENTINEL
        + "This event appears in multiple calendars",
    }

    _run(merged.async_update_event("event-123", payload))

    for entity_id, source in entities.items():
        if entity_id in owners:
            assert len(source.updated) == 1
            assert source.updated[0]["uid"] == "event-123"
            assert source.updated[0]["event"]["description"] == "Original"
        else:
            assert source.updated == []


@pytest.mark.parametrize("owners", _all_non_empty_source_combinations())
def test_delete_proxies_to_all_owner_combinations(calendar_module, owners):
    full = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )
    entities = {
        "calendar.google_work": FakeSourceCalendar([], full),
        "calendar.apple_family": FakeSourceCalendar([], full),
        "calendar.homeassistant": FakeSourceCalendar([], full),
    }

    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(entities)
    merged = calendar_module.MergedCalendarEntity(
        hass,
        "entry-9",
        "Merged",
        list(entities.keys()),
        "calendar.google_work",
    )
    merged._source_map = {"uid\x00event-456": list(owners)}

    _run(
        merged.async_delete_event(
            "event-456",
            recurrence_id="2024-06-01",
            recurrence_range="THISANDFUTURE",
        )
    )

    for entity_id, source in entities.items():
        if entity_id in owners:
            assert source.deleted == [
                {
                    "uid": "event-456",
                    "recurrence_id": "2024-06-01",
                    "recurrence_range": "THISANDFUTURE",
                }
            ]
        else:
            assert source.deleted == []


def test_update_backfills_source_mapping_by_uid_when_cache_is_empty(calendar_module):
    full = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )
    start = datetime(2024, 1, 2, 10, 0, tzinfo=timezone.utc)
    end = datetime(2024, 1, 2, 11, 0, tzinfo=timezone.utc)
    entities = {
        "calendar.google_work": FakeSourceCalendar(
            [CalendarEvent(start=start, end=end, summary="Meeting", uid="event-lookup")],
            full,
        ),
        "calendar.apple_family": FakeSourceCalendar([], full),
    }
    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(entities)
    merged = calendar_module.MergedCalendarEntity(
        hass,
        "entry-9b",
        "Merged",
        list(entities.keys()),
        None,
    )

    _run(merged.async_update_event("event-lookup", {"summary": "Changed"}))

    assert entities["calendar.google_work"].updated == [
        {
            "uid": "event-lookup",
            "event": {"summary": "Changed"},
            "recurrence_id": None,
            "recurrence_range": None,
        }
    ]
    assert merged._source_map["uid\x00event-lookup"] == ["calendar.google_work"]


def test_update_raises_if_no_source_mapping_for_uid(calendar_module):
    full = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )
    entities = {"calendar.google_work": FakeSourceCalendar([], full)}
    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(entities)
    merged = calendar_module.MergedCalendarEntity(
        hass,
        "entry-10",
        "Merged",
        ["calendar.google_work"],
        None,
    )

    with pytest.raises(HomeAssistantError, match="could not find source"):
        _run(merged.async_update_event("missing", {"summary": "x"}))


def test_delete_backfills_source_mapping_by_uid_when_cache_is_empty(calendar_module):
    full = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )
    start = datetime(2024, 1, 2, 10, 0, tzinfo=timezone.utc)
    end = datetime(2024, 1, 2, 11, 0, tzinfo=timezone.utc)
    entities = {
        "calendar.google_work": FakeSourceCalendar([], full),
        "calendar.apple_family": FakeSourceCalendar(
            [CalendarEvent(start=start, end=end, summary="Dinner", uid="event-delete")],
            full,
        ),
    }
    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(entities)
    merged = calendar_module.MergedCalendarEntity(
        hass,
        "entry-10b",
        "Merged",
        list(entities.keys()),
        None,
    )

    _run(merged.async_delete_event("event-delete"))

    assert entities["calendar.google_work"].deleted == []
    assert entities["calendar.apple_family"].deleted == [
        {
            "uid": "event-delete",
            "recurrence_id": None,
            "recurrence_range": None,
        }
    ]
    assert merged._source_map["uid\x00event-delete"] == ["calendar.apple_family"]


def test_delete_raises_if_no_source_mapping_for_uid(calendar_module):
    full = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )
    entities = {"calendar.google_work": FakeSourceCalendar([], full)}
    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(entities)
    merged = calendar_module.MergedCalendarEntity(
        hass,
        "entry-11",
        "Merged",
        ["calendar.google_work"],
        None,
    )

    with pytest.raises(HomeAssistantError, match="could not find source"):
        _run(merged.async_delete_event("missing"))


def test_update_reports_capability_and_runtime_errors(calendar_module):
    full = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )
    entities = {
        "calendar.google_work": FakeSourceCalendar([], full),
        "calendar.apple_family": FakeSourceCalendar(
            [], CalendarEntityFeature.CREATE_EVENT
        ),
        "calendar.homeassistant": FakeSourceCalendar(
            [], full, should_raise_on_update=True
        ),
    }
    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(entities)
    merged = calendar_module.MergedCalendarEntity(
        hass,
        "entry-12",
        "Merged",
        list(entities.keys()),
        "calendar.google_work",
    )
    merged._source_map = {
        "uid\x00event-777": [
            "calendar.google_work",
            "calendar.apple_family",
            "calendar.homeassistant",
        ]
    }

    with pytest.raises(HomeAssistantError) as exc:
        _run(merged.async_update_event("event-777", {"summary": "x"}))

    message = str(exc.value)
    assert "does not support updating events" in message
    assert "boom-update" in message


def test_delete_reports_capability_and_runtime_errors(calendar_module):
    full = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
    )
    entities = {
        "calendar.google_work": FakeSourceCalendar([], full),
        "calendar.apple_family": FakeSourceCalendar(
            [], CalendarEntityFeature.UPDATE_EVENT
        ),
        "calendar.homeassistant": FakeSourceCalendar(
            [], full, should_raise_on_delete=True
        ),
    }
    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(entities)
    merged = calendar_module.MergedCalendarEntity(
        hass,
        "entry-13",
        "Merged",
        list(entities.keys()),
        "calendar.google_work",
    )
    merged._source_map = {
        "uid\x00event-888": [
            "calendar.google_work",
            "calendar.apple_family",
            "calendar.homeassistant",
        ]
    }

    with pytest.raises(HomeAssistantError) as exc:
        _run(merged.async_delete_event("event-888"))

    message = str(exc.value)
    assert "does not support deleting events" in message
    assert "boom-delete" in message



# ---------------------------------------------------------------------------
# Next event (entity state) beyond the first lookahead window
# ---------------------------------------------------------------------------

NOW = datetime(2024, 1, 1, 8, 0, 0, tzinfo=timezone.utc)  # dt_util.now() in the fixture
FULL_FEATURES = (
    CalendarEntityFeature.CREATE_EVENT
    | CalendarEntityFeature.UPDATE_EVENT
    | CalendarEntityFeature.DELETE_EVENT
)


class WindowedSourceCalendar(FakeSourceCalendar):
    """Source that only returns events overlapping the requested window, like real calendars.

    It records the requested windows, can fail, and can hold one fetch until released
    (to interleave a poll with a write). Deleting removes the event.
    """

    def __init__(self, events: list[CalendarEvent], should_raise: bool = False) -> None:
        super().__init__(list(events), FULL_FEATURES)
        self.should_raise = should_raise
        self.windows: list[tuple[datetime, datetime]] = []
        self.hold_next_fetch = False
        # hold the next fetch of exactly this window length (e.g. the 31-day window)
        self.hold_window: timedelta | None = None
        self.fetch_started: asyncio.Event | None = None
        self.release: asyncio.Event | None = None

    async def async_get_events(
        self, hass: Any, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        self.windows.append((start_date, end_date))
        if self.should_raise:
            raise RuntimeError("source unavailable")
        # read the calendar first, like a remote calendar answering before a write
        snapshot = [
            ev
            for ev in self._events
            if _as_dt(ev.end) > start_date and _as_dt(ev.start) < end_date
        ]
        held = self.hold_next_fetch or (
            self.hold_window is not None and end_date - start_date == self.hold_window
        )
        if held:
            self.hold_next_fetch = False
            self.hold_window = None
            self.fetch_started.set()
            await self.release.wait()
            if self.should_raise:  # the source failed while the request was open
                raise RuntimeError("source unavailable")
        return snapshot

    async def async_delete_event(
        self,
        uid: str,
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        await super().async_delete_event(uid, recurrence_id, recurrence_range)
        self._events = [ev for ev in self._events if ev.uid != uid]


def _as_dt(value: datetime | date) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)


def _window_lengths(source: WindowedSourceCalendar) -> list[timedelta]:
    return [end - start for start, end in source.windows]


def _merged(calendar_module, sources: dict[str, CalendarEntity]):
    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(sources)
    return calendar_module.MergedCalendarEntity(
        hass, "entry-1", "Merged", list(sources), None
    )


def _merged_with(calendar_module, events: list[CalendarEvent]):
    source = WindowedSourceCalendar(events)
    return _merged(calendar_module, {"calendar.waste": source}), source


def _set_now(monkeypatch, calendar_module, now: datetime) -> None:
    monkeypatch.setattr(calendar_module.dt_util, "now", lambda: now)


def test_update_finds_next_event_more_than_a_day_ahead(calendar_module):
    # next event is an all-day event three days later
    merged, source = _merged_with(
        calendar_module,
        [CalendarEvent(summary="Paper", start=date(2024, 1, 4), end=date(2024, 1, 5))],
    )

    _run(merged.async_update())

    assert merged.event is not None
    assert merged.event.summary == "Paper"
    # first the cheap 24 h window, then the longer one that contains the event
    assert _window_lengths(source) == [timedelta(hours=24), timedelta(days=31)]


def test_update_finds_next_event_more_than_31_days_ahead(calendar_module):
    merged, source = _merged_with(
        calendar_module,
        [CalendarEvent(summary="Ski", start=date(2024, 3, 1), end=date(2024, 3, 2))],
    )

    _run(merged.async_update())

    assert merged.event.summary == "Ski"
    assert _window_lengths(source) == [
        timedelta(hours=24),
        timedelta(days=31),
        timedelta(days=366),
    ]


def test_update_uses_first_window_when_event_is_today(calendar_module):
    merged, source = _merged_with(
        calendar_module,
        [
            CalendarEvent(
                summary="Meeting",
                start=datetime(2024, 1, 1, 10, 0, tzinfo=timezone.utc),
                end=datetime(2024, 1, 1, 11, 0, tzinfo=timezone.utc),
            )
        ],
    )

    _run(merged.async_update())

    assert merged.event.summary == "Meeting"
    assert _window_lengths(source) == [timedelta(hours=24)]


def test_update_without_any_event_clears_event(calendar_module):
    merged, source = _merged_with(calendar_module, [])
    merged._event = CalendarEvent(summary="old", start=NOW, end=NOW)

    _run(merged.async_update())

    assert merged.event is None
    assert len(source.windows) == 3


def test_update_picks_earliest_event_across_sources(calendar_module):
    later = WindowedSourceCalendar(
        [CalendarEvent(summary="Later", start=date(2024, 2, 10), end=date(2024, 2, 11), uid="a")]
    )
    sooner = WindowedSourceCalendar(
        [CalendarEvent(summary="Sooner", start=date(2024, 1, 4), end=date(2024, 1, 5), uid="b")]
    )
    merged = _merged(calendar_module, {"calendar.later": later, "calendar.sooner": sooner})

    _run(merged.async_update())

    assert merged.event.summary == "Sooner"
    # fetch stats describe the first window, as on main
    assert merged.extra_state_attributes["last_fetch_stats"] == {
        "calendar.later": 0,
        "calendar.sooner": 0,
    }


def test_update_tolerates_failing_and_missing_sources(calendar_module):
    failing = WindowedSourceCalendar([], should_raise=True)
    working = WindowedSourceCalendar(
        [CalendarEvent(summary="Bio", start=date(2024, 1, 3), end=date(2024, 1, 4), uid="bio")]
    )
    sources = {"calendar.failing": failing, "calendar.working": working}
    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(sources)
    merged = calendar_module.MergedCalendarEntity(
        hass, "entry-1", "Merged", [*sources, "calendar.missing"], None
    )

    _run(merged.async_update())

    assert merged.event.summary == "Bio"
    assert merged.extra_state_attributes["last_fetch_stats"] == {
        "calendar.failing": "ERROR",
        "calendar.working": 0,
        "calendar.missing": "NOT FOUND",
    }


def test_long_windows_are_cached_between_polls(calendar_module, monkeypatch):
    merged, source = _merged_with(
        calendar_module,
        [CalendarEvent(summary="Paper", start=date(2024, 1, 4), end=date(2024, 1, 5), uid="p")],
    )
    _run(merged.async_update())
    source.windows.clear()

    # 15 minutes later: only the first window is fetched, the far event is reused
    _set_now(monkeypatch, calendar_module, NOW + timedelta(minutes=15))
    _run(merged.async_update())
    assert _window_lengths(source) == [timedelta(hours=24)]
    assert merged.event.summary == "Paper"
    # the cache never feeds write routing: the far event is resolved by scanning
    assert merged._resolve_sources_for_uid("p") == []
    _run(merged.async_delete_event("p"))
    assert source.deleted[0]["uid"] == "p"
    _set_now(monkeypatch, calendar_module, NOW + timedelta(minutes=15))
    source._events = [
        CalendarEvent(summary="Paper", start=date(2024, 1, 4), end=date(2024, 1, 5), uid="p")
    ]
    _run(merged.async_update())

    # WIDE_LOOKAHEAD_REFRESH_HOURS after the last long search (by the delete) the
    # long windows are fetched again
    source.windows.clear()
    _set_now(
        monkeypatch,
        calendar_module,
        NOW + timedelta(minutes=15, hours=calendar_module.WIDE_LOOKAHEAD_REFRESH_HOURS),
    )
    _run(merged.async_update())
    assert _window_lengths(source) == [timedelta(hours=24), timedelta(days=31)]


def test_empty_calendar_queries_long_windows_only_after_refresh_interval(
    calendar_module, monkeypatch
):
    merged, source = _merged_with(calendar_module, [])
    _run(merged.async_update())
    assert len(source.windows) == 3

    for hours in (1, 2, 3):  # every later poll within the interval: short window only
        source.windows.clear()
        _set_now(monkeypatch, calendar_module, NOW + timedelta(hours=hours))
        _run(merged.async_update())
        assert _window_lengths(source) == [timedelta(hours=24)]
        assert merged.event is None


def test_write_refreshes_long_windows_immediately(calendar_module):
    merged, source = _merged_with(
        calendar_module,
        [
            CalendarEvent(summary="Paper", start=date(2024, 1, 4), end=date(2024, 1, 5), uid="p"),
            CalendarEvent(summary="Bio", start=date(2024, 1, 8), end=date(2024, 1, 9), uid="b"),
        ],
    )
    _run(merged.async_update())
    assert merged.event.summary == "Paper"
    source.windows.clear()

    _run(merged.async_delete_event("p"))

    # (the far event is resolved by scanning the source first, then) the cache is
    # not used after a write: the long windows are fetched again
    assert _window_lengths(source)[-2:] == [timedelta(hours=24), timedelta(days=31)]
    assert merged.event.summary == "Bio"


def test_source_map_follows_refreshes(calendar_module):
    merged, source = _merged_with(
        calendar_module,
        [CalendarEvent(summary="Paper", start=date(2024, 1, 4), end=date(2024, 1, 5), uid="p")],
    )
    _run(merged.async_update())
    # ownership seen in a long window is not published (as on main) ...
    assert merged._resolve_sources_for_uid("p") == []
    # ... the event is still updated and deleted on its source via the source scan
    _run(merged.async_update_event("p", {"summary": "Paper bin"}))
    assert source.updated[0]["uid"] == "p"
    _run(merged.async_delete_event("p"))
    assert source.deleted[0]["uid"] == "p"
    # the refresh after the delete leaves no event and no stale owner
    assert merged.event is None
    assert merged._resolve_sources_for_uid("p") == []


def test_poll_overlapping_delete_does_not_publish_stale_event(calendar_module):
    """A poll that read the calendar before a delete must not restore the deleted event."""
    event = CalendarEvent(
        summary="Meeting",
        start=datetime(2024, 1, 1, 10, 0, tzinfo=timezone.utc),
        end=datetime(2024, 1, 1, 11, 0, tzinfo=timezone.utc),
        uid="m",
    )
    merged, source = _merged_with(calendar_module, [event])
    _run(merged.async_update())
    assert merged.event.summary == "Meeting"

    async def scenario() -> None:
        source.fetch_started = asyncio.Event()
        source.release = asyncio.Event()
        source.hold_next_fetch = True
        poll = asyncio.create_task(merged.async_update())  # reads [Meeting], then waits
        await source.fetch_started.wait()
        await merged.async_delete_event("m")  # refresh finishes: no event left
        assert merged.event is None
        source.release.set()
        await poll  # the older poll finishes last

    _run(scenario())

    assert merged.event is None
    assert merged._resolve_sources_for_uid("m") == []
    assert merged.extra_state_attributes["last_fetch_stats"] == {"calendar.waste": 0}


def test_older_refresh_finishing_first_is_still_superseded(calendar_module):
    """The older refresh finishes first, the newer one last: the newer result stays."""
    meeting = CalendarEvent(
        summary="Meeting",
        start=datetime(2024, 1, 1, 10, 0, tzinfo=timezone.utc),
        end=datetime(2024, 1, 1, 11, 0, tzinfo=timezone.utc),
        uid="m",
    )
    merged, source = _merged_with(calendar_module, [meeting])

    async def scenario() -> None:
        older_reading = asyncio.Event()
        release_older = asyncio.Event()
        newer_reading = asyncio.Event()
        release_newer = asyncio.Event()
        holds = [(older_reading, release_older), (newer_reading, release_newer)]
        original = WindowedSourceCalendar.async_get_events

        async def held(self, hass, start_date, end_date):
            result = await original(self, hass, start_date, end_date)
            if holds:
                reading, release = holds.pop(0)
                reading.set()
                await release.wait()
            return result

        source.async_get_events = types.MethodType(held, source)
        older = asyncio.create_task(merged.async_update())  # reads [Meeting]
        await older_reading.wait()
        source._events = []  # the event is gone before the newer refresh reads
        newer = asyncio.create_task(merged.async_update())  # reads []
        await newer_reading.wait()
        release_older.set()
        await older  # the older refresh finishes first and must be discarded
        assert merged.event is None
        release_newer.set()
        await newer  # the newer refresh finishes last and publishes its result

    _run(scenario())

    assert merged.event is None
    assert merged._resolve_sources_for_uid("m") == []


# ---------------------------------------------------------------------------
# Cache correctness and write routing (second review)
# ---------------------------------------------------------------------------


def test_cached_routing_cannot_override_newer_owner(calendar_module, monkeypatch):
    """An event that moved from A to B keeping its UID is deleted on B, not A."""
    event = CalendarEvent(summary="Trip", start=date(2024, 1, 5), end=date(2024, 1, 6), uid="t")
    cal_a = WindowedSourceCalendar([event])
    cal_b = WindowedSourceCalendar([])
    merged = _merged(calendar_module, {"calendar.a": cal_a, "calendar.b": cal_b})
    _run(merged.async_update())  # far event cached while owned by A
    assert merged.event.summary == "Trip"

    # the event moves to B outside of this integration
    cal_a._events, cal_b._events = [], [event]
    _run(
        merged.async_get_events(
            merged.hass, NOW, NOW + timedelta(days=30)
        )
    )
    assert merged._resolve_sources_for_uid("t") == ["calendar.b"]

    _set_now(monkeypatch, calendar_module, NOW + timedelta(minutes=15))
    _run(merged.async_update())  # scheduled poll using the cached far event
    _run(merged.async_delete_event("t"))

    assert cal_a.deleted == []
    assert cal_b.deleted[0]["uid"] == "t"


@pytest.mark.parametrize("operation", ["delete", "update"])
def test_partial_write_failure_still_invalidates_cache(calendar_module, operation):
    event = CalendarEvent(summary="Dup", start=date(2024, 1, 5), end=date(2024, 1, 6), uid="d")
    cal_a = WindowedSourceCalendar([event])
    cal_b = WindowedSourceCalendar([event])
    cal_b.should_raise_on_delete = True
    cal_b.should_raise_on_update = True
    merged = _merged(calendar_module, {"calendar.a": cal_a, "calendar.b": cal_b})
    _run(merged.async_update())

    with pytest.raises(HomeAssistantError) as err:
        if operation == "delete":
            _run(merged.async_delete_event("d"))
        else:
            _run(merged.async_update_event("d", {"summary": "x"}))
    # the existing error reporting is preserved
    assert "calendar.b" in str(err.value)
    assert merged._wide_checked_at is None

    # the next poll searches the long windows again
    cal_a.windows.clear()
    _run(merged.async_update())
    assert _window_lengths(cal_a) == [timedelta(hours=24), timedelta(days=31)]
    # a retry is routed to the calendars that really own the event now
    cal_b.should_raise_on_delete = cal_b.should_raise_on_update = False
    if operation == "delete":
        _run(merged.async_delete_event("d"))
        assert len(cal_a.deleted) == 1  # already removed from A by the first attempt
        assert [d["uid"] for d in cal_b.deleted] == ["d"]
    else:
        _run(merged.async_update_event("d", {"summary": "y"}))
        assert len(cal_a.updated) == 2
        assert [d["uid"] for d in cal_b.updated] == ["d"]


def test_cached_event_entering_short_window_is_rechecked(calendar_module, monkeypatch):
    """A cached event deleted at its source must not be republished once it is near."""
    event = CalendarEvent(
        summary="Dentist",
        start=datetime(2024, 1, 2, 9, 0, tzinfo=timezone.utc),  # 25 h ahead
        end=datetime(2024, 1, 2, 10, 0, tzinfo=timezone.utc),
        uid="x",
    )
    merged, source = _merged_with(calendar_module, [event])
    _run(merged.async_update())
    assert merged.event.summary == "Dentist"

    source._events = []  # deleted directly in the source
    _set_now(monkeypatch, calendar_module, NOW + timedelta(hours=2))
    _run(merged.async_update())

    assert merged.event is None


def test_incomplete_wide_search_is_not_cached(calendar_module, monkeypatch):
    """A source missing at startup is searched again on the next poll."""
    late = WindowedSourceCalendar(
        [CalendarEvent(summary="Bio", start=date(2024, 1, 4), end=date(2024, 1, 5), uid="b")]
    )
    sources: dict[str, CalendarEntity] = {}
    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(sources)
    merged = calendar_module.MergedCalendarEntity(
        hass, "entry-1", "Merged", ["calendar.late"], None
    )
    _run(merged.async_update())  # NOT FOUND in every window
    assert merged.event is None
    assert merged._wide_checked_at is None

    sources["calendar.late"] = late  # registered now
    _set_now(monkeypatch, calendar_module, NOW + timedelta(minutes=15))
    _run(merged.async_update())

    assert merged.event.summary == "Bio"


def test_recovering_source_with_earlier_event_wins(calendar_module, monkeypatch):
    far = WindowedSourceCalendar(
        [CalendarEvent(summary="Ski", start=date(2024, 2, 10), end=date(2024, 2, 11), uid="s")]
    )
    flaky = WindowedSourceCalendar(
        [CalendarEvent(summary="Paper", start=date(2024, 1, 4), end=date(2024, 1, 5), uid="p")],
        should_raise=True,
    )
    merged = _merged(calendar_module, {"calendar.far": far, "calendar.flaky": flaky})
    _run(merged.async_update())
    assert merged.event.summary == "Ski"

    flaky.should_raise = False  # recovered
    _set_now(monkeypatch, calendar_module, NOW + timedelta(minutes=15))
    _run(merged.async_update())

    assert merged.event.summary == "Paper"


def test_cache_not_used_when_short_window_fetch_fails(calendar_module, monkeypatch):
    merged, source = _merged_with(
        calendar_module,
        [CalendarEvent(summary="Paper", start=date(2024, 1, 4), end=date(2024, 1, 5), uid="p")],
    )
    _run(merged.async_update())
    source.windows.clear()
    source.should_raise = True

    _set_now(monkeypatch, calendar_module, NOW + timedelta(minutes=15))
    _run(merged.async_update())

    # the long windows are tried again instead of trusting the cache
    assert _window_lengths(source) == [
        timedelta(hours=24),
        timedelta(days=31),
        timedelta(days=366),
    ]
    assert merged.event is None
    assert merged.extra_state_attributes["last_fetch_stats"] == {"calendar.waste": "ERROR"}


# ---------------------------------------------------------------------------
# Third review: ownership publication, outages with a cache, polls during create
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("operation", ["delete", "update"])
def test_older_poll_cannot_overwrite_newer_calendar_view_ownership(
    calendar_module, operation
):
    """A poll that read the old owner must not override a newer calendar-view query."""
    event = CalendarEvent(summary="Trip", start=date(2024, 1, 5), end=date(2024, 1, 6), uid="t")
    cal_a = WindowedSourceCalendar([event])
    cal_b = WindowedSourceCalendar([])
    merged = _merged(calendar_module, {"calendar.a": cal_a, "calendar.b": cal_b})

    async def scenario() -> None:
        cal_a.fetch_started = asyncio.Event()
        cal_a.release = asyncio.Event()
        cal_a.hold_window = timedelta(days=31)
        poll = asyncio.create_task(merged.async_update())  # reads Trip on A, then waits
        await cal_a.fetch_started.wait()
        # the event moves to B keeping its UID; the calendar view sees B
        cal_a._events, cal_b._events = [], [event]
        await merged.async_get_events(merged.hass, NOW, NOW + timedelta(days=30))
        assert merged._resolve_sources_for_uid("t") == ["calendar.b"]
        cal_a.release.set()
        await poll  # the older poll publishes last

    _run(scenario())

    if operation == "delete":
        _run(merged.async_delete_event("t"))
        assert cal_a.deleted == []
        assert cal_b.deleted[0]["uid"] == "t"
    else:
        _run(merged.async_update_event("t", {"summary": "Trip 2"}))
        assert cal_a.updated == []
        assert cal_b.updated[0]["uid"] == "t"


def test_outage_invalidates_cached_empty_result(calendar_module, monkeypatch):
    merged, source = _merged_with(calendar_module, [])
    _run(merged.async_update())  # complete search: "no event" cached
    assert merged.event is None

    source.should_raise = True  # outage: incomplete refresh
    _set_now(monkeypatch, calendar_module, NOW + timedelta(minutes=15))
    _run(merged.async_update())

    source.should_raise = False  # recovered with an event three days ahead
    source._events = [
        CalendarEvent(summary="Paper", start=date(2024, 1, 4), end=date(2024, 1, 5), uid="p")
    ]
    _set_now(monkeypatch, calendar_module, NOW + timedelta(minutes=30))
    _run(merged.async_update())

    assert merged.event.summary == "Paper"


def test_outage_invalidates_cached_event(calendar_module, monkeypatch):
    far = WindowedSourceCalendar(
        [CalendarEvent(summary="Ski", start=date(2024, 2, 10), end=date(2024, 2, 11), uid="s")]
    )
    flaky = WindowedSourceCalendar([])
    merged = _merged(calendar_module, {"calendar.far": far, "calendar.flaky": flaky})
    _run(merged.async_update())  # complete search: Ski cached
    assert merged.event.summary == "Ski"

    flaky.should_raise = True
    _set_now(monkeypatch, calendar_module, NOW + timedelta(minutes=15))
    _run(merged.async_update())

    flaky.should_raise = False  # recovered with an earlier event
    flaky._events = [
        CalendarEvent(summary="Paper", start=date(2024, 1, 4), end=date(2024, 1, 5), uid="p")
    ]
    _set_now(monkeypatch, calendar_module, NOW + timedelta(minutes=30))
    _run(merged.async_update())

    assert merged.event.summary == "Paper"


def test_outdated_incomplete_refresh_keeps_newer_cache(calendar_module):
    """An incomplete refresh that a newer one overtook must not drop the newer result."""
    merged, source = _merged_with(
        calendar_module,
        [CalendarEvent(summary="Trip", start=date(2024, 1, 5), end=date(2024, 1, 6), uid="t")],
    )

    async def scenario() -> None:
        source.fetch_started = asyncio.Event()
        source.release = asyncio.Event()
        source.hold_next_fetch = True
        older = asyncio.create_task(merged.async_update())  # holds its 24 h fetch
        await source.fetch_started.wait()
        await merged.async_update()  # newer refresh: complete, Trip cached
        assert merged._wide_checked_at is not None
        source.should_raise = True  # the older request now fails
        source.release.set()
        await older

    _run(scenario())

    assert merged.event.summary == "Trip"
    assert merged._wide_checked_at is not None


class SlowCreateCalendar(WindowedSourceCalendar):
    """Default calendar that exposes a created event only when its refresh completes."""

    def __init__(self) -> None:
        super().__init__([])
        self.refresh_started = asyncio.Event()
        self.release_refresh = asyncio.Event()

    async def async_update(self) -> None:
        self.refresh_started.set()
        await self.release_refresh.wait()
        await super().async_update()


def test_poll_during_create_does_not_cache_stale_empty_result(calendar_module):
    source = SlowCreateCalendar()
    entities = {"calendar.home": source}
    hass = HomeAssistant()
    hass.data[calendar_module.CALENDAR_DOMAIN] = FakeCalendarComponent(entities)
    hass.services = FakeServices(entities)
    merged = calendar_module.MergedCalendarEntity(
        hass, "entry-1", "Merged", ["calendar.home"], "calendar.home"
    )

    async def scenario() -> None:
        create = asyncio.create_task(
            merged.async_create_event(
                summary="Trip",
                start_date=date(2024, 1, 5),
                end_date=date(2024, 1, 6),
                uid="t",
            )
        )
        await source.refresh_started.wait()  # the source has not exposed the event yet
        await merged.async_update()  # a scheduled poll caches "no event"
        assert merged.event is None
        source.release_refresh.set()
        await create

    _run(scenario())

    assert merged.event is not None
    assert merged.event.summary == "Trip"


# ---------------------------------------------------------------------------
# Fourth review: long-window searches must not affect write routing
# ---------------------------------------------------------------------------


def test_long_search_keeps_recurring_event_owners(calendar_module):
    """A later occurrence only on A must not narrow the first occurrence's owners."""
    first = CalendarEvent(summary="Yoga", start=date(2024, 1, 5), end=date(2024, 1, 6), uid="r")
    later = CalendarEvent(summary="Yoga", start=date(2024, 1, 12), end=date(2024, 1, 13), uid="r")
    cal_a = WindowedSourceCalendar([first, later])
    cal_b = WindowedSourceCalendar([first])
    merged = _merged(calendar_module, {"calendar.a": cal_a, "calendar.b": cal_b})
    _run(merged.async_update())  # 31-day search sees both occurrences
    assert merged.event.summary == "Yoga"

    _run(merged.async_delete_event("r", recurrence_id="20240105"))

    assert [d["uid"] for d in cal_a.deleted] == ["r"]
    assert [d["uid"] for d in cal_b.deleted] == ["r"]


def test_incomplete_long_search_does_not_narrow_owners(calendar_module):
    """A source failing during the long search is still a delete target once it is back."""
    dup = CalendarEvent(summary="Dentist", start=date(2024, 1, 5), end=date(2024, 1, 6), uid="d")
    cal_a = WindowedSourceCalendar([dup])
    cal_b = WindowedSourceCalendar([dup], should_raise=True)
    merged = _merged(calendar_module, {"calendar.a": cal_a, "calendar.b": cal_b})
    _run(merged.async_update())  # B fails: only A returns the event
    assert merged.event.summary == "Dentist"

    cal_b.should_raise = False  # recovered before the user deletes
    _run(merged.async_delete_event("d"))

    assert [d["uid"] for d in cal_a.deleted] == ["d"]
    assert [d["uid"] for d in cal_b.deleted] == ["d"]
