"""Calendar platform for Calendar Merge."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.components.calendar import (
    CalendarEntity,
    CalendarEntityFeature,
    CalendarEvent,
)
from homeassistant.components.calendar import DOMAIN as CALENDAR_DOMAIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CALENDAR_NAME,
    CONF_DEFAULT_CALENDAR,
    CONF_SOURCE_CALENDARS,
    DOMAIN,
    LOOKAHEAD_WINDOWS_HOURS,
    WIDE_LOOKAHEAD_REFRESH_HOURS,
    MERGE_BLOCK_SENTINEL,
)

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(minutes=15)


# ---------------------------------------------------------------------------
# Platform setup
# ---------------------------------------------------------------------------

async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the merged calendar entity from a config entry."""
    data = hass.data[DOMAIN][entry.entry_id]
    name: str = data.get(CONF_CALENDAR_NAME, entry.title)
    source_ids: list[str] = data.get(CONF_SOURCE_CALENDARS, [])
    default_calendar: str | None = data.get(CONF_DEFAULT_CALENDAR)

    async_add_entities(
        [MergedCalendarEntity(hass, entry.entry_id, name, source_ids, default_calendar)],
        update_before_add=True,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _to_datetime(value: datetime | date) -> datetime:
    """Convert a date or datetime to a timezone-aware datetime."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return dt_util.as_local(value)
        return value
    return dt_util.start_of_local_day(
        datetime(value.year, value.month, value.day)
    )


def _normalize_when(value: "datetime | date") -> str:
    """
    Produce a stable, timezone-independent string from an event start value.

    Different calendar integrations return start times in different forms:
      - timezone-aware datetime (e.g. Google Calendar)
      - naive datetime (e.g. local CalDAV)
      - date object (all-day events)

    Without normalization, isoformat() produces different strings for the
    same logical moment, causing deduplication to silently fail.

    Strategy:
      - All-day events (date): use YYYY-MM-DD — no timezone ambiguity.
      - Timed events: convert to UTC, truncate to minute precision to absorb
        any second-level drift between sources.
    """
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = dt_util.as_local(value)
        utc = dt_util.as_utc(value)
        return utc.strftime("%Y-%m-%dT%H:%M")
    return value.isoformat()


def _dedup_key(event: CalendarEvent) -> str:
    """
    Return a stable deduplication key for an event.

    Key strategy:
      - normalized summary
      - normalized start
      - normalized end

    Summary is lowercased and stripped so minor capitalisation or whitespace
    differences between sources do not prevent matching.

    We intentionally do not use UID as the primary key because mirrored events
    from different calendar providers often have different UIDs while still
    representing the same real-world event.
    """
    summary = (event.summary or "").strip().lower()
    start_str = _normalize_when(event.start)
    end_str = _normalize_when(event.end)
    return f"summary_start_end\x00{summary}\x00{start_str}\x00{end_str}"


def _strip_merge_description(description: str | None) -> str | None:
    """
    Remove the Calendar Merge annotation block from a description before
    proxying an update to source calendars, so the original event is not
    polluted with our metadata.
    """
    if not description:
        return description
    idx = description.find(MERGE_BLOCK_SENTINEL)
    if idx == -1:
        return description
    stripped = description[:idx]
    return stripped if stripped else None


def _build_merged_event(
    base_event: CalendarEvent,
    sources: list[str],
) -> CalendarEvent:
    """
    Return a new CalendarEvent with source-calendar information appended.

    Single source  → description unchanged.
    Multiple sources → appends an annotation block listing all source calendars.
    """
    description = base_event.description or ""

    if len(sources) > 1:
        source_block = (
            MERGE_BLOCK_SENTINEL
            + "This event appears in multiple calendars:\n"
            + "\n".join(f"  • {s}" for s in sources)
        )
        description = description + source_block

    return CalendarEvent(
        start=base_event.start,
        end=base_event.end,
        summary=base_event.summary,
        description=description if description else None,
        location=base_event.location,
        uid=base_event.uid,
        recurrence_id=getattr(base_event, "recurrence_id", None),
        rrule=getattr(base_event, "rrule", None),
    )


def _calendar_event_from_create_kwargs(kwargs: dict[str, Any]) -> CalendarEvent | None:
    """Build a best-effort CalendarEvent from create-event kwargs."""
    start = kwargs.get("start")
    end = kwargs.get("end")

    if start is None:
        start = kwargs.get("start_date_time", kwargs.get("start_date"))
    if end is None:
        end = kwargs.get("end_date_time", kwargs.get("end_date"))

    if start is None or end is None:
        return None

    return CalendarEvent(
        start=start,
        end=end,
        summary=kwargs.get("summary"),
        description=kwargs.get("description"),
        location=kwargs.get("location"),
        uid=kwargs.get("uid"),
        recurrence_id=kwargs.get("recurrence_id"),
        rrule=kwargs.get("rrule"),
    )


def _lookup_window_for_created_event(
    event: CalendarEvent,
) -> tuple[datetime, datetime]:
    """Return a fetch window wide enough to re-read a newly created event."""
    start_dt = _to_datetime(event.start) - timedelta(days=1)
    end_dt = _to_datetime(event.end) + timedelta(days=1)
    return start_dt, end_dt


def _get_calendar_entity(
    hass: HomeAssistant, entity_id: str
) -> CalendarEntity | None:
    """Resolve a CalendarEntity from the platform registry."""
    calendar_component = hass.data.get(CALENDAR_DOMAIN)
    if calendar_component is None:
        _LOGGER.warning("Calendar component not loaded; cannot resolve %s", entity_id)
        return None
    entity = calendar_component.get_entity(entity_id)
    if entity is None:
        _LOGGER.warning("Calendar entity not found: %s", entity_id)
        return None
    if not isinstance(entity, CalendarEntity):
        _LOGGER.warning("%s is not a CalendarEntity", entity_id)
        return None
    return entity


def _source_supports(entity: CalendarEntity, feature: CalendarEntityFeature) -> bool:
    """
    Return True if the source entity declares the given CalendarEntityFeature.

    This is the correct HA-idiomatic way to check write capability — inspect
    the entity's supported_features bitmask rather than poking at the MRO.
    """
    supported = entity.supported_features or 0
    return bool(supported & feature)


# ---------------------------------------------------------------------------
# Entity
# ---------------------------------------------------------------------------

class MergedCalendarEntity(CalendarEntity):
    """
    A virtual CalendarEntity that merges events from multiple source calendars.

    Read:
      Events are fetched from all sources, deduplicated (by UID, or summary
      + start time as fallback), and returned as a single sorted list.
      Duplicates get an annotation appended to their description listing
      every source calendar that contained them.

    Write (Update / Delete):
      Proxied to every source calendar that originally provided the event,
      identified via the internal _source_map (dedup_key → [entity_ids]).
      The annotation block is stripped from the description before forwarding.

    Write (Create):
      Routed to the configured default_calendar. Raises HomeAssistantError if
      none is configured or if that calendar does not support writes.

    Supported features are always advertised as CREATE | UPDATE | DELETE.
    At runtime, if a source calendar does not actually support a requested
    operation, a descriptive HomeAssistantError is raised instead.
    """

    # Always advertise all write features. We validate per-source at runtime.
    _attr_supported_features = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
    )
    _attr_should_poll = True

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        name: str,
        source_entity_ids: list[str],
        default_calendar: str | None,
    ) -> None:
        self.hass = hass
        self._entry_id = entry_id
        self._attr_name = name
        self._source_entity_ids = source_entity_ids
        self._default_calendar = default_calendar
        self._attr_unique_id = entry_id
        self._event: CalendarEvent | None = None
        # dedup_key → list[source_entity_id]; kept in sync on every fetch
        self._source_map: dict[str, list[str]] = {}
        # entity_id → event count or error string; updated on every fetch
        self._fetch_stats: dict[str, int | str] = {}
        # Incremented by every refresh; only the newest refresh publishes its result,
        # so an older, slower refresh (e.g. a poll overlapping a write) cannot
        # overwrite a newer one with stale data.
        self._refresh_generation = 0
        # Tickets for publishing the source map and fetch stats: every fetch that
        # publishes them (refreshes and calendar-view queries) takes one when it
        # starts; only a fetch newer than the last published one may publish, so an
        # older refresh cannot overwrite ownership found by a newer query.
        self._map_ticket_counter = 0
        self._map_published_ticket = 0
        # Cached result of a complete search of the long lookahead windows: the next
        # event found there (None = none) and when the search ran (None = no valid
        # result). Only used for the entity state; write routing never comes from it.
        self._wide_event: CalendarEvent | None = None
        self._wide_checked_at: datetime | None = None

    # ------------------------------------------------------------------
    # Read interface
    # ------------------------------------------------------------------

    @property
    def event(self) -> CalendarEvent | None:
        return self._event

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        duplicates = {
            key: sources
            for key, sources in self._source_map.items()
            if len(sources) > 1
        }
        return {
            "source_calendars": self._source_entity_ids,
            "default_calendar": self._default_calendar,
            "duplicate_events": duplicates,
            "last_fetch_stats": self._fetch_stats,
        }

    async def async_get_events(
        self,
        hass: HomeAssistant,
        start_date: datetime,
        end_date: datetime,
    ) -> list[CalendarEvent]:
        ticket = self._take_map_ticket()
        events, source_map, fetch_stats = await self._fetch_and_merge(
            start_date, end_date
        )
        self._publish_source_map(ticket, source_map, fetch_stats)
        return events

    def _take_map_ticket(self) -> int:
        self._map_ticket_counter += 1
        return self._map_ticket_counter

    def _publish_source_map(
        self,
        ticket: int,
        source_map: dict[str, list[str]],
        fetch_stats: dict[str, int | str],
    ) -> None:
        """Publish the source map and fetch stats unless a newer fetch already did."""
        if ticket <= self._map_published_ticket:
            return
        self._map_published_ticket = ticket
        self._source_map = source_map
        self._fetch_stats = fetch_stats

    async def async_update(self) -> None:
        await self._async_refresh()

    async def _async_refresh(self) -> None:
        """
        Determine the current/next event and publish it with the source map.

        The first lookahead window is fetched on every refresh. Only when it holds
        no upcoming event are the longer windows used – from the cache when it is
        still valid (see _wide_cache_valid), otherwise by fetching them. The long
        windows only determine the next event: the source map and fetch stats
        always come from the first window, as before the long windows existed, so
        write routing for events further away falls back to scanning the sources.
        The result is published only if no newer refresh started (or no write
        happened) in the meantime.
        """
        self._refresh_generation += 1
        generation = self._refresh_generation
        ticket = self._take_map_ticket()
        now = dt_util.now()
        short_end = now + timedelta(hours=LOOKAHEAD_WINDOWS_HOURS[0])

        (
            next_event,
            source_map,
            fetch_stats,
            short_complete,
        ) = await self._async_find_next_event(now, LOOKAHEAD_WINDOWS_HOURS[:1])
        wide_result: tuple[CalendarEvent | None] | None = None
        complete = short_complete
        if next_event is None:
            if short_complete and self._wide_cache_valid(now, short_end):
                next_event = self._wide_event
            else:
                # Ownership seen in the long windows is not published: a later
                # occurrence of a recurring event or a source failing during the
                # search could narrow the owners of an event (only one occurrence
                # per UID is kept in the map), and it would bypass the source scan.
                next_event, _, _, wide_complete = await self._async_find_next_event(
                    now, LOOKAHEAD_WINDOWS_HOURS[1:]
                )
                # A search with a failing or missing source is not reusable: the
                # source may hold an earlier event once it is back.
                complete = complete and wide_complete
                if wide_complete:
                    wide_result = (next_event,)

        if generation != self._refresh_generation:
            _LOGGER.debug(
                "Calendar Merge (%s): discarding the result of an outdated refresh",
                self._attr_name,
            )
            return

        self._event = next_event
        self._publish_source_map(ticket, source_map, fetch_stats)
        if wide_result is not None:
            (self._wide_event,) = wide_result
            self._wide_checked_at = now
        elif not complete:
            # A source failed or was missing: an earlier long-window result may be
            # outdated once it is back, so do not reuse it. Only reached by the
            # newest refresh, so an outdated refresh cannot drop a newer result.
            self._wide_checked_at = None

    def _wide_cache_valid(self, now: datetime, short_end: datetime) -> bool:
        """
        Return True if the cached result of the long windows can be reused.

        Only called after a complete short-window fetch found no upcoming event. A
        cached event that already lies in the short window was therefore not found
        by that fresh fetch (deleted or moved), so the cache is not valid any more.
        """
        if self._wide_checked_at is None:
            return False
        if now - self._wide_checked_at >= timedelta(hours=WIDE_LOOKAHEAD_REFRESH_HOURS):
            return False
        if self._wide_event is None:
            return True
        return _to_datetime(self._wide_event.start) >= short_end

    def _invalidate_wide_cache(self) -> None:
        """
        Forget the cached long-window result after a write through this entity.

        Also discards refreshes still running, as they may have read the source
        calendars before the write.
        """
        self._wide_checked_at = None
        self._refresh_generation += 1

    async def _async_find_next_event(
        self,
        now: datetime,
        windows_hours: tuple[int, ...],
    ) -> tuple[
        CalendarEvent | None, dict[str, list[str]], dict[str, int | str], bool
    ]:
        """
        Search the windows in order and return the first upcoming event.

        Returns (event or None, source_map, fetch_stats, complete) of the last fetched
        window; complete is False if any source failed or was missing in any window.
        """
        source_map: dict[str, list[str]] = {}
        fetch_stats: dict[str, int | str] = {}
        complete = True
        for hours in windows_hours:
            events, source_map, fetch_stats = await self._fetch_and_merge(
                now, now + timedelta(hours=hours)
            )
            complete = complete and all(
                isinstance(value, int) for value in fetch_stats.values()
            )
            for ev in sorted(events, key=lambda e: _to_datetime(e.start)):
                if _to_datetime(ev.end) > now:
                    return ev, source_map, fetch_stats, complete
        return None, source_map, fetch_stats, complete

    # ------------------------------------------------------------------
    # Write interface
    # ------------------------------------------------------------------

    async def async_create_event(self, **kwargs: Any) -> None:
        """
        Create a new event on the configured default calendar.

        HA passes event fields as keyword arguments matching CalendarEvent fields
        (summary, dtstart, dtend, description, location, rrule, etc.).
        We forward them verbatim to the target source entity.
        """
        if not self._default_calendar:
            raise HomeAssistantError(
                "Calendar Merge: no default calendar is configured for new events. "
                "Go to Settings → Integrations → Calendar Merge → Configure to set one."
            )

        entity = _get_calendar_entity(self.hass, self._default_calendar)
        if entity is None:
            raise HomeAssistantError(
                f"Calendar Merge: default calendar '{self._default_calendar}' not found."
            )

        if not _source_supports(entity, CalendarEntityFeature.CREATE_EVENT):
            raise HomeAssistantError(
                f"Calendar Merge: '{self._default_calendar}' does not support "
                "creating events (it may be read-only)."
            )

        _LOGGER.debug(
            "Creating event '%s' on default calendar '%s'",
            kwargs.get("summary", "<no title>"),
            self._default_calendar,
        )
        try:
            await entity.async_create_event(**kwargs)
        finally:
            self._invalidate_wide_cache()
        await self._async_refresh_default_calendar_after_create(entity)
        # A poll during the source refresh above may have cached a result read
        # before the source exposed the new event; never reuse it here.
        self._invalidate_wide_cache()
        await self._async_refresh()

        created_event = _calendar_event_from_create_kwargs(kwargs)
        if created_event is not None:
            await self._async_seed_source_map_for_created_event(
                entity,
                self._default_calendar,
                created_event,
            )

    async def async_update_event(
        self,
        uid: str,
        event: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """
        Update an existing event, proxied to every source calendar that owns it.

        HA passes the updated event as a plain dict of rfc5545 fields.
        We strip our merge annotation from the description field before forwarding.
        """
        sources = await self._async_resolve_sources_for_uid(uid)
        if not sources:
            raise HomeAssistantError(
                f"Calendar Merge: could not find source calendar(s) for event "
                f"UID '{uid}'. Refresh the calendar view and try again."
            )

        # Strip our annotation from the description before sending upstream
        clean_event = dict(event)
        if "description" in clean_event:
            clean_event["description"] = _strip_merge_description(
                clean_event["description"]
            )

        errors: list[str] = []
        for entity_id in sources:
            entity = _get_calendar_entity(self.hass, entity_id)
            if entity is None:
                errors.append(f"{entity_id}: entity not found")
                continue
            if not _source_supports(entity, CalendarEntityFeature.UPDATE_EVENT):
                errors.append(f"{entity_id}: does not support updating events (read-only)")
                continue
            try:
                _LOGGER.debug("Proxying update uid='%s' → '%s'", uid, entity_id)
                await entity.async_update_event(
                    uid,
                    clean_event,
                    recurrence_id=recurrence_id,
                    recurrence_range=recurrence_range,
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{entity_id}: {exc}")
                _LOGGER.exception("Error updating event on %s", entity_id)

        # Also after a partial failure: the sources that succeeded did change.
        self._invalidate_wide_cache()
        if errors:
            raise HomeAssistantError(
                "Calendar Merge: the following source calendar(s) failed to update:\n"
                + "\n".join(f"  • {e}" for e in errors)
            )

        await self._async_refresh()

    async def async_delete_event(
        self,
        uid: str,
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """
        Delete an event, proxied to every source calendar that owns it.
        """
        sources = await self._async_resolve_sources_for_uid(uid)
        if not sources:
            raise HomeAssistantError(
                f"Calendar Merge: could not find source calendar(s) for event "
                f"UID '{uid}'. Refresh the calendar view and try again."
            )

        errors: list[str] = []
        for entity_id in sources:
            entity = _get_calendar_entity(self.hass, entity_id)
            if entity is None:
                errors.append(f"{entity_id}: entity not found")
                continue
            if not _source_supports(entity, CalendarEntityFeature.DELETE_EVENT):
                errors.append(f"{entity_id}: does not support deleting events (read-only)")
                continue
            try:
                _LOGGER.debug("Proxying delete uid='%s' → '%s'", uid, entity_id)
                await entity.async_delete_event(
                    uid,
                    recurrence_id=recurrence_id,
                    recurrence_range=recurrence_range,
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{entity_id}: {exc}")
                _LOGGER.exception("Error deleting event on %s", entity_id)

        # Also after a partial failure: the sources that succeeded did change.
        self._invalidate_wide_cache()
        if errors:
            raise HomeAssistantError(
                "Calendar Merge: the following source calendar(s) failed to delete:\n"
                + "\n".join(f"  • {e}" for e in errors)
            )

        await self._async_refresh()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _resolve_sources_for_uid(self, uid: str) -> list[str]:
        """Return source entity IDs that provided the event with the given UID."""
        key = f"uid\x00{uid}"
        if key in self._source_map:
            return self._source_map[key]
        # Fallback: partial match for events deduped by title+start
        if uid:
            for map_key, sources in self._source_map.items():
                if uid in map_key:
                    return sources
        return []

    async def _async_resolve_sources_for_uid(self, uid: str) -> list[str]:
        """Return owners for a UID, scanning source calendars if cache is cold."""
        sources = self._resolve_sources_for_uid(uid)
        if sources or not uid:
            return sources

        sources = await self._async_backfill_sources_for_uid(uid)
        if sources:
            _LOGGER.debug("Resolved uid=%r by scanning source calendars: %s", uid, sources)
        return sources

    async def _async_backfill_sources_for_uid(self, uid: str) -> list[str]:
        """Scan source calendars for a UID and update the source map cache."""
        now = dt_util.now()
        start_date = now - timedelta(days=365 * 5)
        end_date = now + timedelta(days=365 * 5)
        owners: list[str] = []

        for entity_id in self._source_entity_ids:
            entity = self._resolve_entity(entity_id)
            if entity is None:
                continue
            try:
                events: list[CalendarEvent] = await entity.async_get_events(
                    self.hass,
                    start_date,
                    end_date,
                )
            except Exception:  # noqa: BLE001
                _LOGGER.debug(
                    "Unable to scan %s while backfilling uid=%r",
                    entity_id,
                    uid,
                    exc_info=True,
                )
                continue

            for source_event in events:
                if source_event.uid != uid:
                    continue
                owners.append(entity_id)
                dedup_key = _dedup_key(source_event)
                dedup_owners = list(
                    dict.fromkeys([*self._source_map.get(dedup_key, []), entity_id])
                )
                self._source_map[dedup_key] = dedup_owners
                break

        if not owners:
            return []

        uid_key = f"uid\x00{uid}"
        resolved = list(dict.fromkeys([*self._source_map.get(uid_key, []), *owners]))
        self._source_map[uid_key] = resolved
        return resolved

    async def _async_refresh_default_calendar_after_create(
        self,
        entity: CalendarEntity,
    ) -> None:
        """Best-effort refresh of the default source calendar after create."""
        try:
            await self.hass.services.async_call(
                "homeassistant",
                "update_entity",
                {"entity_id": self._default_calendar},
                blocking=True,
            )
            return
        except Exception:  # noqa: BLE001
            _LOGGER.debug(
                "update_entity refresh failed for %s; falling back to async_update",
                self._default_calendar,
                exc_info=True,
            )

        if hasattr(entity, "async_update"):
            try:
                await entity.async_update()
            except Exception:  # noqa: BLE001
                _LOGGER.debug(
                    "Direct async_update refresh failed for %s",
                    self._default_calendar,
                    exc_info=True,
                )

    async def _async_seed_source_map_for_created_event(
        self,
        entity: CalendarEntity,
        entity_id: str,
        created_event: CalendarEvent,
    ) -> None:
        """Populate source mapping for a newly created event once it is readable."""
        start_date, end_date = _lookup_window_for_created_event(created_event)
        try:
            events = await entity.async_get_events(self.hass, start_date, end_date)
        except Exception:  # noqa: BLE001
            _LOGGER.debug(
                "Unable to re-read newly created event from %s for source-map seeding",
                entity_id,
                exc_info=True,
            )
            return

        created_key = _dedup_key(created_event)
        for source_event in events:
            if _dedup_key(source_event) != created_key:
                continue

            owners = list(dict.fromkeys([*self._source_map.get(created_key, []), entity_id]))
            self._source_map[created_key] = owners
            if source_event.uid:
                uid_key = f"uid\x00{source_event.uid}"
                uid_owners = list(
                    dict.fromkeys([*self._source_map.get(uid_key, []), *owners])
                )
                self._source_map[uid_key] = uid_owners
            _LOGGER.debug(
                "Seeded source map for newly created event uid=%r on %s with owners=%s",
                source_event.uid,
                entity_id,
                owners,
            )
            return

    async def _fetch_and_merge(
        self,
        start_date: datetime,
        end_date: datetime,
    ) -> tuple[list[CalendarEvent], dict[str, list[str]], dict[str, int | str]]:
        """
        Fetch events from all source calendars and apply deduplication.

        Returns (merged_event_list, source_map, fetch_stats).
        source_map maps dedup_key → [source_entity_ids]; fetch_stats maps
        entity_id → event count or error string. The caller publishes them.
        """
        seen: dict[str, tuple[CalendarEvent, list[str], set[str]]] = {}
        # Track per-source stats for diagnostics
        fetch_stats: dict[str, int | str] = {}

        for entity_id in self._source_entity_ids:
            entity = self._resolve_entity(entity_id)
            if entity is None:
                fetch_stats[entity_id] = "NOT FOUND"
                _LOGGER.warning(
                    "Calendar Merge (%s): source entity '%s' could not be resolved. "
                    "Check that the entity exists and is loaded.",
                    self._attr_name,
                    entity_id,
                )
                continue
            try:
                raw_events: list[CalendarEvent] = await entity.async_get_events(
                    self.hass, start_date, end_date
                )
                fetch_stats[entity_id] = len(raw_events)
                _LOGGER.debug(
                    "Calendar Merge (%s): fetched %d event(s) from '%s' for %s→%s",
                    self._attr_name,
                    len(raw_events),
                    entity_id,
                    start_date.date(),
                    end_date.date(),
                )
            except Exception:  # noqa: BLE001
                fetch_stats[entity_id] = "ERROR"
                _LOGGER.exception(
                    "Calendar Merge (%s): error fetching events from '%s'",
                    self._attr_name,
                    entity_id,
                )
                continue

            for event in raw_events:
                key = _dedup_key(event)
                if key in seen:
                    seen[key][1].append(entity_id)
                    if event.uid:
                        seen[key][2].add(event.uid)
                else:
                    seen[key] = (event, [entity_id], {event.uid} if event.uid else set())

        merged_events: list[CalendarEvent] = []
        source_map: dict[str, list[str]] = {}

        for key, (event, sources, uids) in seen.items():
            source_map[key] = sources
            for uid in uids:
                source_map[f"uid\x00{uid}"] = sources
            merged_events.append(_build_merged_event(event, sources))

        merged_events.sort(key=lambda e: _to_datetime(e.start))

        _LOGGER.debug(
            "Calendar Merge (%s): merged to %d event(s). Per-source: %s",
            self._attr_name,
            len(merged_events),
            fetch_stats,
        )
        return merged_events, source_map, fetch_stats

    def _resolve_entity(self, entity_id: str) -> "CalendarEntity | None":
        """
        Resolve a source CalendarEntity using multiple lookup strategies.

        HA 2024+ changed how entity components store entities internally.
        We try the EntityComponent approach first, then fall back to
        iterating over all calendar platforms registered in hass.data,
        to handle cases where get_entity() returns None despite the entity
        being alive and registered.
        """
        # Strategy 1: EntityComponent lookup (works in most HA versions)
        calendar_component = self.hass.data.get(CALENDAR_DOMAIN)
        if calendar_component is not None:
            entity = calendar_component.get_entity(entity_id)
            if entity is not None and isinstance(entity, CalendarEntity):
                return entity

        # Strategy 2: Iterate registered entity platforms for this domain.
        # In HA 2024+ each platform registers itself under
        # hass.data["entity_components"][CALENDAR_DOMAIN] or via platform list.
        for key, value in self.hass.data.items():
            if key == DOMAIN:
                # Skip our own data
                continue
            if hasattr(value, "get_entity"):
                try:
                    entity = value.get_entity(entity_id)
                    if entity is not None and isinstance(entity, CalendarEntity):
                        _LOGGER.debug(
                            "Resolved '%s' via fallback lookup key '%s'",
                            entity_id, key,
                        )
                        return entity
                except Exception:  # noqa: BLE001
                    pass

        return None
