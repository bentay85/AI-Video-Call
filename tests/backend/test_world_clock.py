"""Tests for the time in other places (R-41). Whether Qwen4 asks for it is in
test_llm_live.py."""
import datetime

import pytest

from src import llm, world_clock
from src.world_clock import call, made_up, says_a_time

ZONE = datetime.timezone(datetime.timedelta(hours=8))
WINTER = datetime.datetime(2026, 12, 30, 14, 5, tzinfo=ZONE)
SUMMER = datetime.datetime(2026, 7, 30, 14, 5, tzinfo=ZONE)


@pytest.mark.parametrize("zone, now, text", [
    ("Asia/Tokyo", WINTER, "Asia/Tokyo: 3:05 PM, Wednesday, 30 December 2026, "
                           "1 hour ahead of the user"),
    ("America/Los_Angeles", WINTER, "America/Los_Angeles: 10:05 PM, Tuesday, "
     "29 December 2026, 16 hours behind the user"),
    ("Europe/London", WINTER, "6:05 AM, Wednesday, 30 December 2026, 8 hours behind"),
    ("Europe/London", SUMMER, "7:05 AM, Thursday, 30 July 2026, 7 hours behind"),
    ("Asia/Kathmandu", WINTER, "11:50 AM, Wednesday, 30 December 2026, 2.25 hours"),
    ("Asia/Singapore", WINTER, "2:05 PM, Wednesday, 30 December 2026, the same time"),
    # not quite the name of a zone
    ("america/new york", WINTER, "America/New_York: 1:05 AM"),
    ("Tokyo", WINTER, "Asia/Tokyo: 3:05 PM"), ("Iceland", WINTER, "6:05 AM")])
def test_the_time_elsewhere(zone, now, text):
    assert text in call({"timezone": zone}, now)


@pytest.mark.parametrize("zone, offered", [
    ("Europe/Munich", "Europe/Paris (central Europe"),
    ("America/Georgia", "America/New_York (Eastern"),
    ("Munich", "such as Europe/Berlin"), ("", "such as"), ("../x", "such as")])
def test_a_zone_that_does_not_exist_is_answered_with_those_that_do(zone, offered):
    text = call({"timezone": zone}, WINTER)
    assert text.startswith("Error: there is no time zone") and offered in text
    assert call({}, WINTER).startswith("Error")


@pytest.mark.parametrize("sentence, time", [
    ("It's 7:05 AM in London too.", True), ("It's seven oh five there.", True),
    ("It's half past six there.", True), ("It's one o'clock.", True), ("Son las siete.", True), ("Il est 14h05.", True),
    ("Il est sept heures.", True), ("现在是下午两点零五分。", True), ("今は3時です。", True),
    ("It is the same time there.", True), ("You're welcome!", False),
    ("I am happy to help.", False), ("London is a big city.", False),
    ("好的，不客气。", False)])
def test_what_says_a_time(sentence, time):
    assert says_a_time(sentence) == time


@pytest.mark.parametrize("sentence, heard, wrong", [
    ("It's 11:05 PM in Tokyo.", "What time is it in Tokyo?", True),
    ("It's 11 PM there.", "Is my friend in Rome awake?", True),
    ("纽约现在是8:05。", "纽约现在几点？", True),
    ("It's 2:05 PM.", "What time is it?", False),
    ("It's 2:06 PM.", "What's the time?", False),
    ("Son las 14:05.", "¿Qué hora es?", False),
    ("现在是下午2点05分。", "现在什么时间", False), ("It's about 2 PM.", "What time is it?", False),
    ("The film starts at 8:15 PM.", "When does the film start?", False),
    ("It takes a long time.", "How much time does it take?", False)])
def test_a_time_that_is_made_up(sentence, heard, wrong):
    assert made_up(sentence, heard, WINTER) == wrong


def test_the_answer_says_how_to_say_it():
    assert call({"timezone": "Europe/Paris"}, WINTER).endswith(
        "In English, for example: It's 7:05 AM there.")


def test_it_is_the_pcs_clock():
    now = datetime.datetime.now(datetime.timezone.utc)
    assert f"{now.day} {now:%B %Y}" in call({"timezone": "UTC"})


def test_the_rules_for_other_tools_only_come_with_them():
    """Or the model promises to look things up that it has no tool for."""
    other = {"type": "function", "function": {"name": "search"}}
    assert llm.tool_rules([world_clock.SPEC]) == llm.tool_rules(None) == ""
    assert "You have tools" in llm.tool_rules([world_clock.SPEC, other])
    assert world_clock.NAME in llm.CLOCK_RULES
