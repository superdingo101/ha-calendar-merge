"""Constants for Calendar Merge integration."""

DOMAIN = "calendar_merge"

CONF_SOURCE_CALENDARS = "entity_id"
CONF_CALENDAR_NAME = "name"
CONF_DEFAULT_CALENDAR = "default_calendar"

PLATFORMS = ["calendar"]

# How far ahead to look when determining the "current/next" event for entity state.
# The windows are searched in order until one contains an event: the short first
# window keeps the regular update cheap, the longer ones make sure an event that is
# more than a day away is still reported as the next event (CalendarEntity.event is
# the current *or next upcoming* event; without it the state has no message,
# start_time, ... attributes).
LOOKAHEAD_WINDOWS_HOURS = (24, 24 * 31, 24 * 366)

# The first window is fetched on every update. The result of the longer windows (the
# next event further away, or that there is none) is reused for this long before the
# source calendars are queried with the long windows again, so an empty calendar or a
# distant next event does not cost three queries per source on every poll. Creating,
# updating or deleting an event through this entity always runs the long search again.
WIDE_LOOKAHEAD_REFRESH_HOURS = 6

# Sentinel prefix written into event descriptions to track source calendars.
# Stored as an HTML comment so most calendar UIs hide it automatically.
SOURCES_SENTINEL = "<!-- cm-sources:"
SOURCES_SENTINEL_END = "-->"

# Human-readable duplicate block sentinel (used for stripping before proxying writes)
MERGE_BLOCK_SENTINEL = "\n\n── Calendar Merge ──\n"
