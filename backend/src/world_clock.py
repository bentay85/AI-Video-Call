"""The time in other places: a tool that Qwen4 calls (R-41). It is part of the
app, always there and works offline, unlike those of tools.py.

Qwen4 cannot work the time out itself: it got Tokyo wrong 6 times out of 6.
"""
from __future__ import annotations

import datetime
import logging
import re
import zoneinfo
from collections import defaultdict
from functools import lru_cache
from importlib import resources

logger = logging.getLogger("backend.world_clock")

NAME = "get_world_time"
SPEC = {"type": "function", "function": {
    "name": NAME,
    "description": "The current date and time in another city or country, and "
                   "how many hours it is ahead of the user or behind. Always "
                   "use it when the time or date somewhere else matters.",
    "parameters": {
        "type": "object", "required": ["timezone"], "properties": {
            "timezone": {
                "type": "string",
                "description": "IANA time zone that the place is in. Only big "
                               "cities have one of their own: Asia/Tokyo for "
                               "Osaka, Europe/Berlin for Munich, "
                               "America/Los_Angeles for Seattle"}}}}}
# In front of the words that follow a turn with a call. Without it, the model
# answered "And in London?" from the time in Paris, 5 times out of 10.
AGAIN_NOTE = (f"[For the time in any other place than the one before, call {NAME} "
              "again before you answer]")
# At the end of each answer. Without it: "It's six heures vingt-trois, or 6:23
# AM in Paris."; without the example still in 8 of 48 replies, with it in 1.
HOW_TO_SAY = ("Say it once, in the language of your reply and not in that of the "
              "place, without language tags. In English, for example: It's {time} "
              "there.")
_A_TIME = re.compile(
    r"\d[:.h]\d\d|\b(?:(?-i:[AP]M)|[ap]\.m)\b|\bo['’]clock|\boh (?:one|two|three|four|five|six"
    r"|seven|eight|nine)\b|\b(?:midnight|noon|half past|quarter (?:past|to))\b|\bsame time\b"
    r"|\bson las\b|\bes la una\b|\bheures?\b|\bsono le\b|\bè l'una\b|\bhoras?\b"
    "|[\\d一二两三四五六七八九十][点點時时]|बजे", re.IGNORECASE)


def was_called(steps: list | None) -> bool:
    return any(call["function"]["name"] == NAME for step in steps or []
               for call in step.get("tool_calls", ()))


def says_a_time(sentence: str) -> bool:
    return bool(_A_TIME.search(sentence))


# The user asks what time it is somewhere, in the languages of R-33
_ASKS = re.compile(
    r"\b(?:time|o['’]?clock|awake|asleep|hora|horas|heure|heures|ora|ore)\b"
    "|[几幾][点點]|时间|時間|何時|बजे|समय", re.IGNORECASE)
_CLOCK = re.compile(r"(?<![\d:.])(\d{1,2})(?:[:点時时](\d\d)(?![\d:])|()(?=\s?[AP]M\b))")


def made_up(sentence: str, heard: str, now: datetime.datetime) -> bool:
    """A time that is not the one on the user's clock, though they asked for one:
    without a call it can only be made up ("11:05 PM in Tokyo", 3 of 24)."""
    if not _ASKS.search(heard):
        return False
    here = now.hour % 12 * 60 + now.minute
    for m in _CLOCK.finditer(sentence):
        said = int(m[1]) % 12 * 60 + int(m[2] or 0)
        apart = abs(said - here)
        if m[2] is None and m[1] and said // 60 == here // 60:
            continue   # "about 2 PM"
        if min(apart, 720 - apart) > 1:
            return True
    return False


def _table(name: str) -> list[list[str]]:
    text = (resources.files("tzdata") / "zoneinfo" / name).read_text("utf-8")
    return [line.split("\t") for line in text.splitlines()
            if line and not line.startswith("#")]


@lru_cache(maxsize=1)
def _zones() -> dict[str, str]:
    """{"asia/tokyo": "Asia/Tokyo", "tokyo": ..., "japan": ...}: the zones, their
    cities, and the countries that have only one."""
    names = sorted(zoneinfo.available_timezones())
    of_country = defaultdict(list)
    for row in _table("zone.tab"):
        of_country[row[0]].append(row[2])
    return {name.rpartition("/")[2].lower(): name for name in names} | {
        country.lower().replace(" ", "_"): of_country[code][0]
        for code, country in _table("iso3166.tab")
        if len(of_country[code]) == 1 and country != "Georgia"  # or the state
    } | {name.lower(): name for name in names}


def _find(asked: str) -> str:
    """The zone, "" when there is none: "Europe/Munich" is a guess."""
    return _zones().get(asked.strip().lower().replace(" ", "_"), "")


def _unknown(asked: str) -> str:
    """What the model reads then: the zones of that part of the world."""
    region = asked.partition("/")[0].strip().lower()
    there = [f"{row[2]} ({row[3]})" for row in _table("zonenow.tab")
             if row[2].lower().startswith(region + "/")]
    return (f"Error: there is no time zone {asked[:60]!r}. Call this again with "
            + ("the one of these that the place is in: " + ", ".join(there)
               if there else "one that exists, such as Europe/Berlin for "
                             "Germany"))


def clock(time: datetime.datetime) -> str:
    """2:05 PM"""
    return f"{time.hour % 12 or 12}:{time:%M} {'PM' if time.hour >= 12 else 'AM'}"


def _apart(there: datetime.datetime, now: datetime.datetime) -> str:
    hours = (there.utcoffset() - now.utcoffset()).total_seconds() / 3600
    if not hours:
        return "the same time as the user's"
    return (f"{abs(hours):g} hour{'' if abs(hours) == 1 else 's'} "
            f"{'ahead of' if hours > 0 else 'behind'} the user")


def call(arguments: dict, now: datetime.datetime | None = None) -> str:
    """The tool's answer for the model."""
    now = now or datetime.datetime.now().astimezone()
    asked = str(arguments.get("timezone") or "")
    zone = _find(asked)
    if not zone:
        logger.info("no time zone %r", asked[:60])
        return _unknown(asked)
    there = now.astimezone(zoneinfo.ZoneInfo(zone))
    text = (f"{zone}: {clock(there)}, {there:%A}, {there.day} {there:%B %Y}, "
            f"{_apart(there, now)}")
    logger.info("time asked for %r: %s", asked, text)
    return f"{text}\n{HOW_TO_SAY.format(time=clock(there))}"
