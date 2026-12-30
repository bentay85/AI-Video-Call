"""What Qwen4 remembers of the conversation (R-39): the turns so far, and
which of them are dropped, because the user set a number or because the
context is full.

Dropping changes the beginning of what the model reads, so it reads the rest
again. That is why a full context is emptied by a good part at once, not by
one turn before every reply.
"""
from __future__ import annotations

import json
import logging

from .languages import DEFAULT, LANGUAGES, asked_for, reply_language
from .llm import NO_WORDS

logger = logging.getLogger("backend.memory")

DEFAULTS = {
    "history": "full",      # drop when it is full; "turns": after "turns" turns
    "turns": 6,
    "pictures": 1,          # with the one being answered; 0 = all that fit
}
DEFAULT_LENGTH = 8192       # tokens, when the server does not say
# Room for the next message besides its picture, and for what the estimate
# of a request gets wrong.
NEXT_WORDS = 400
SPARE = 0.05
# A full context is emptied to this share of the room.
EMPTY_TO = 0.6
PICTURE_TOKENS_PER_MP = 1000


def text_tokens(text: str) -> int:
    """Roughly; the server's own count corrects it (Memory.learn)."""
    wide = sum(1 for c in text if ord(c) > 0x2E80)   # Chinese, Japanese, Korean
    return wide + (len(text) - wide) // 4 + 8


def picture_tokens(pixels: int) -> int:
    return int(pixels / 1e6 * PICTURE_TOKENS_PER_MP) + 16


def steps_tokens(steps: list | None) -> int:
    return text_tokens(json.dumps(steps, ensure_ascii=False)) if steps else 0


def turn_tokens(turn: dict) -> int:
    return (text_tokens(turn["transcript"]) + text_tokens(turn["reply"]) + 24
            + (text_tokens(turn["clock"]) if turn.get("clock") else 0)
            + turn.get("image_tokens", 0) + steps_tokens(turn.get("steps")))


class Memory:
    def __init__(self) -> None:
        self.turns: list[dict] = []
        self.options = dict(DEFAULTS)
        self.length = DEFAULT_LENGTH
        # The language the user asked for (R-33); stays when its turn goes
        self.asked = ""
        self._scale = 1.0    # tokens counted by the server / estimated

    def configure(self, options: dict | None) -> None:
        """Whatever a client sends, only what makes sense counts."""
        new = dict(DEFAULTS)
        for key, value in (options or {}).items():
            if key == "history" and value in ("turns", "full"):
                new[key] = value
            elif key in ("turns", "pictures"):
                try:
                    new[key] = max(1 if key == "turns" else 0,
                                   min(int(value), 1000))
                except (TypeError, ValueError):
                    logger.warning("context option %s=%r ignored", key, value)
        if new != self.options:
            self.options = new
            logger.info("context options: %s", new)

    @property
    def keeps_pictures(self) -> bool:
        return self.options["pictures"] != 1

    def add(self, heard: str, reply: str, source: str,
            image_url: str | None = None, pixels: int = 0,
            steps: list | None = None, home: str = DEFAULT,
            clock: str = "") -> None:
        turn = {"transcript": heard or NO_WORDS, "reply": reply,
                "picture": source}
        if self.asked:
            turn["asked"] = self.asked   # its note, as it was sent
        if clock and reply:   # words without one join the next message
            turn["clock"] = clock        # the same
        last = self.turns[-1]["reply"] if self.turns else ""
        if LANGUAGES[home].replies == "English":
            home = DEFAULT
        self.asked = asked_for(heard, reply, self.asked,
                               reply_language(last) or home)
        # An unanswered message joins the next one, as words only.
        if image_url and reply and self.keeps_pictures:
            turn["image"] = image_url
            turn["image_tokens"] = picture_tokens(pixels)
        if steps and reply:
            turn["steps"] = steps     # the tools it used (R-36)
        self.turns.append(turn)

    def tokens(self, fixed: int) -> int:
        """All turns and `fixed`, the estimate of what is always there."""
        return int(self._scale * (fixed + sum(map(turn_tokens, self.turns))))

    def learn(self, counted: int, estimated: int) -> None:
        """What the server counted for a request of `estimated` tokens."""
        if counted > 0 and estimated > 0:
            self._scale = max(0.5, min(counted / estimated, 3.0))

    def trim(self, fixed: int, reserve: int) -> bool:
        """Drop what the settings or the context say. `reserve`: tokens the
        next picture and the longest answer need. True: something went."""
        before = len(self.turns)
        without = 0
        if self.options["history"] == "turns":
            self.turns = self.turns[-self.options["turns"]:]
        keep = self.options["pictures"]
        shown = [t for t in self.turns if "image" in t]
        if keep:
            # one of them is the picture of the turn being answered
            for turn in shown[:max(0, len(shown) - (keep - 1))]:
                without += self._forget_picture(turn)
        room = int((self.length - reserve) * (1 - SPARE)) \
            - int(self._scale * NEXT_WORDS)
        full = self.tokens(fixed) > room
        if full:
            without += self._make_room(fixed, int(room * EMPTY_TO))
        dropped = before - len(self.turns)
        if full or (dropped and self.options["history"] == "full"):
            logger.info("context full (%d tokens): dropped the oldest %d "
                        "turns and %d pictures, about %d tokens are left in it",
                        self.length, dropped, without, self.tokens(fixed))
        else:
            logger.debug("context: about %d of %d tokens, %d turns",
                         self.tokens(fixed), self.length, len(self.turns))
        return bool(dropped or without)

    def shrink(self) -> bool:
        """The server refused a request as too long, whatever was estimated:
        half of it goes. False: there is nothing left to drop."""
        if not self.turns:
            return False
        count = (len(self.turns) + 1) // 2
        self.turns = self.turns[count:]
        logger.warning("the context (%d tokens) was too small for the "
                       "request: dropped the oldest %d turns", self.length,
                       count)
        return True

    def _make_room(self, fixed: int, target: int) -> int:
        """Pictures and what tools returned go before words: one takes as
        much as many sentences."""
        pictures = 0
        for turn in self.turns:
            if self.tokens(fixed) <= target:
                return pictures
            if turn is not self.turns[-1]:
                turn.pop("steps", None)
            pictures += self._forget_picture(turn)
        while len(self.turns) > 1 and self.tokens(fixed) > target:
            self.turns = self.turns[1:]
        return pictures

    @staticmethod
    def _forget_picture(turn: dict) -> int:
        turn.pop("image_tokens", None)
        return 1 if turn.pop("image", None) else 0
