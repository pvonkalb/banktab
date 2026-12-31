"""What "today" and "now" mean for a household. See docs/DECISIONS/0019-household-time-zone.md.

Every place that asks "what day is it?" for a household goes through household_today(). Before this
the answer was the server's clock, so a household in Auckland saw yesterday until noon and an entry
added at 11 pm on Dec 31 in New York landed in January.

A household's zone is an IANA name (e.g. "Pacific/Auckland") stored in households.timezone.
NULL means "the server's own zone": that is what every household created before this change has, so
upgrading moves nobody's "today" (see the decision record for why).

utc_now() is the one place the wall clock is read for household dates, so tests can freeze an
exact instant and check every zone against it.
"""
from __future__ import annotations

import datetime as dt
import functools
import zoneinfo
from collections.abc import Mapping

# Longest real IANA key is about 32 characters; anything much longer is not a zone and is
# rejected before we touch the zone database.
MAX_ZONE_LEN = 64

# Entries some zone databases list that aren't places: "localtime" is a link to whatever the host is
# set to, "Factory" is a placeholder zone, and "posixrules" is a rules template. The zoneinfo docs say
# available_timezones() leaves these out, but some hosts' lists include them (QA found two here).
NOT_PLACES = frozenset({"localtime", "Factory", "posixrules"})


def utc_now() -> dt.datetime:
    """The current instant, timezone-aware, in UTC."""
    return dt.datetime.now(dt.timezone.utc)


def utc_stamp(fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    """UTC wall time as text, for stored timestamps, backup folder names and debug timers."""
    return utc_now().strftime(fmt)


@functools.lru_cache(maxsize=1)
def known_zones() -> frozenset[str]:
    """Every IANA key this server has data for. The zoneinfo docs warn available_timezones() is
    expensive (it walks the whole zone database), so it runs once per process."""
    return frozenset(zoneinfo.available_timezones())


def valid_zone(name: object) -> str | None:
    """The zone name if it is a real IANA key on this server, else None.

    Membership in available_timezones() is the whole check: it is an allow-list, so path
    tricks ("../../etc/passwd"), made-up places ("Mars/Base"), and huge strings never reach
    ZoneInfo(), which would otherwise try to open a file named after the key."""
    if not isinstance(name, str) or not name or len(name) > MAX_ZONE_LEN:
        return None
    if name in NOT_PLACES or name.startswith(("posix/", "right/")):
        return None
    return name if name in known_zones() else None


def server_zone_label() -> str:
    """A readable name for the server's own zone, for Settings ("Server time (UTC)")."""
    return utc_now().astimezone().tzname() or "server"


def zone_list() -> list[str]:
    """Zones offered in Settings: real places only (Area/City), sorted. Old aliases such as
    "US/Eastern" stay valid if already stored, but aren't offered."""
    return sorted(z for z in known_zones()
                  if "/" in z and not z.startswith(("Etc/", "SystemV/", "US/")) and valid_zone(z))


def zone_of(household: Mapping | str | None) -> str | None:
    """The stored zone of a household row (or a zone name), or None for "server time"."""
    if household is None or isinstance(household, str):
        name = household
    else:
        try:
            name = household["timezone"]
        except (KeyError, IndexError):
            name = None
    return valid_zone(name)


def household_today(household: Mapping | str | None) -> dt.date:
    """Today's date where the household lives.

    household is a row (sqlite3.Row or dict) with a "timezone" key, a zone name, or None.
    With no zone set, this is the server's local date: literally dt.date.today(), as before, so
    nothing moves on upgrade and tools that freeze date.today() keep working."""
    name = zone_of(household)
    if name is None:
        return dt.date.today()
    return utc_now().astimezone(zoneinfo.ZoneInfo(name)).date()


def household_ym(household: Mapping | str | None) -> str:
    """This month ("YYYY-MM") where the household lives."""
    return household_today(household).strftime("%Y-%m")
