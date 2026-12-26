"""Client for the local llama.cpp server running Qwen4-35B-A3B (R-12).

Text and an optional picture go in, plain spoken text streams out. What the
user says is transcribed before it gets here (stt.py): the model takes no
audio.
"""
from __future__ import annotations

import base64
import http.client
import io
import json
import logging
import os
import select
import socket
import threading
import time
import urllib.parse
import urllib.request

import numpy as np

from .capture import LARGEST_MAX_PX, downscale
from .gpu_priority import speech_first

logger = logging.getLogger("backend.llm")

# The system prompt has two halves (B-3). The persona is replaceable from the
# settings UI; the SPEECH RULES are always appended, because every reply is
# read aloud whatever the persona says. The language rule has to come last:
# in the middle, 1 in 8 replies about a picture later in a conversation were
# Chinese; naming Chinese as forbidden did not help either.
SYSTEM_PERSONA = "You are a friendly, concise voice assistant."
# The avatar's name (R-16) is no part of the text the user edits. It wins over
# a name in there: an older prompt may still say "You are John".
NAME_RULE = "Your name is {name}, whatever name is used for you above."
MAX_NAME = 40
SPEECH_RULES = (
    "The user talks to you through a microphone, so their words may contain "
    "small transcription errors. Your reply is read aloud: write only plain "
    "spoken sentences, without markdown, lists, headings, emoji or stage "
    "directions. Unless told otherwise above, reply with one or two short "
    "sentences. The first sentence must be short, at most 12 words, so speech "
    "can start early. Always write in English, whatever is in the picture or "
    "the conversation, unless told otherwise above."
)

# What came with a message (R-18). The model gets a note in front of the words;
# the transcript does not show it. Without it the model claimed to see
# the user whatever was switched on. "" = no picture.
PICTURE_NOTES = {
    "webcam": "[Picture: the user, from their webcam, taken just now]",
    "desktop": "[Picture: the user's shared screen, taken just now]",
    "attached": "[Picture: an image the user sent you]",
    "": "[No picture: you cannot see the user or their screen now]",
}
PICTURE_RULES = (
    "Every message starts with a note in square brackets. It comes from the "
    "video call app, not from the user, and says what you see at that moment. "
    "Only the note of the latest message counts for now: pictures of earlier "
    "messages are over. Answer what the user says; bring up what you see only "
    "when it matters for that. Speak like anyone in a video call: say \"I see\", not "
    "that a picture is attached. When there is no picture, never describe or "
    "guess what the user looks like, does or shows; say that you cannot see "
    "it if they ask. Never read a note aloud or write one yourself."
)

# Defaults applied to every request unless the UI overrides them: the values
# Qwen recommends without thinking, plus the min_p Unsloth recommends for
# the smallest quants, which otherwise sometimes loop.
DEFAULT_SAMPLING = {
    "temperature": 0.7,
    "top_p": 0.8,
    "top_k": 20,
    "min_p": 0.01,
    "repeat_penalty": 1.0,
    "presence_penalty": 1.5,
    "max_tokens": 300,
}
# B-25: the only client-tunable ask() keywords. Anything else in the UI's
# sampling dict (typo, stale key, or a key that collides with a fixed
# parameter such as `stream_events`) is dropped with a log line instead of
# raising TypeError inside the turn.
SAMPLING_KEYS = frozenset(DEFAULT_SAMPLING)


def clean_sampling(sampling: dict | None) -> dict:
    """Whitelisted, numerically coerced copy of a client sampling dict."""
    out: dict = {}
    dropped = []
    for key, value in (sampling or {}).items():
        if key not in SAMPLING_KEYS:
            dropped.append(key)
            continue
        kind = type(DEFAULT_SAMPLING[key])
        try:
            out[key] = kind(value)
        except (TypeError, ValueError):
            dropped.append(key)
    if dropped:
        logger.warning("sampling: ignored unknown/invalid keys %s", sorted(dropped))
    return out


class CancelToken:
    """Aborts one in-flight ask() from another thread (B-14).

    Barge-in used to be noticed only when the next token arrived, so during
    image prefill (seconds) the old request kept the GPU busy and the
    new utterance queued behind it. cancel() sets a flag (checked while
    ask() polls for the response headers, i.e. during prefill, and before
    every streamed line) and also shuts the socket down as a best effort.
    On Windows a shutdown alone does not wake a blocked reader, hence the
    polling."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        with self._lock:
            self._event.set()
            sock = self._sock
        _shutdown(sock)

    def _attach(self, sock: socket.socket | None) -> None:
        with self._lock:
            self._sock = sock
            late = self._event.is_set()
        if late:
            _shutdown(sock)


def _wait_readable(sock, cancel: CancelToken, timeout: float,
                   poll_s: float = 0.1) -> bool:
    """Wait for the first response byte while honouring `cancel`.
    False = cancelled; a timeout is left to getresponse() to raise."""
    deadline = time.monotonic() + timeout
    while not cancel.cancelled:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        try:
            ready, _, _ = select.select([sock], [], [], min(poll_s, remaining))
        except (OSError, ValueError):
            return not cancel.cancelled   # socket closed under us
        if ready:
            return True
    return False


def _shutdown(sock: socket.socket | None) -> None:
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # already closed


def _headers() -> dict:
    """With the key the app made up for llama-server, if there is one."""
    key = os.getenv("LLAMA_API_KEY", "")
    return {"Content-Type": "application/json",
            **({"Authorization": f"Bearer {key}"} if key else {})}


def health(url: str, timeout: float = 3.0) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/health", timeout=timeout) as r:
            return json.load(r).get("status") == "ok"
    except Exception:
        return False


def has_vision(url: str, timeout: float = 3.0) -> bool:
    """False when the server runs without its image projector (mmproj)."""
    try:
        request = urllib.request.Request(f"{url}/props", headers=_headers())
        with urllib.request.urlopen(request, timeout=timeout) as r:
            modalities = json.load(r).get("modalities") or {}
        return bool(modalities.get("vision"))
    except Exception:
        return False


def image_data_url(rgb: np.ndarray, max_px: int | None = None) -> str:
    """RGB array -> JPEG data URL (needs Pillow; only used by the vision
    attachment path)."""
    from PIL import Image
    image = Image.fromarray(downscale(rgb, max_px or 0))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()


def image_from_b64(b64: str, max_px: int = LARGEST_MAX_PX) -> np.ndarray:
    """Base64-encoded image file (png/jpg/...) -> RGB uint8 array for ask()
    (R-20 dropped-image attachments). The conversation shrinks it further,
    to what the settings say (R-21)."""
    from PIL import Image
    image = Image.open(io.BytesIO(base64.b64decode(b64)))
    if image.mode != "RGB":
        image = image.convert("RGB")
    return downscale(np.asarray(image, dtype=np.uint8), max_px)


def _sse_delta(line: bytes):
    """None: not a data line; False: [DONE]; str: content delta."""
    line = line.decode("utf-8", "replace").strip()
    if not line.startswith("data:"):
        return None
    data = line[5:].strip()
    if data == "[DONE]":
        return False
    try:
        obj = json.loads(data)
    except ValueError:
        return None
    choices = obj.get("choices") or [{}]
    return (choices[0].get("delta") or {}).get("content") or ""


def with_name(system_prompt: str | None, name) -> str:
    """The persona, followed by what the avatar is called ("" = no name)."""
    persona = (system_prompt or "").strip() or SYSTEM_PERSONA
    name = " ".join(str(name or "").split())[:MAX_NAME]
    return f"{persona}\n\n{NAME_RULE.format(name=name)}" if name else persona


def _opening(system_prompt: str | None, history: list | None):
    """The messages before the new one, plus what the user said without
    getting an answer (it joins the next message)."""
    # B-3: the user-editable text is only the PERSONA; the speech rules are
    # always appended.
    persona = (system_prompt or SYSTEM_PERSONA).strip() or SYSTEM_PERSONA
    messages = [{"role": "system",
                 "content": "\n\n".join((persona, PICTURE_RULES,
                                         SPEECH_RULES))}]
    unanswered = ""   # said, but interrupted before any reply
    for turn in (history or [])[-6:]:
        said = _noted(unanswered, turn["transcript"], turn.get("picture", ""))
        unanswered = "" if turn["reply"] else said
        if turn["reply"]:
            messages.append({"role": "user", "content": said})
            messages.append({"role": "assistant", "content": turn["reply"]})
    return messages, unanswered


def _noted(unanswered: str, text: str, source: str) -> str:
    """The user's words with the note about their picture in front."""
    return f"{unanswered}\n{PICTURE_NOTES[source]}\n{text}".strip()


def _picture(image: np.ndarray, before: str, source: str,
             max_px: int | None = None) -> dict:
    """A picture as a message of its own, in front of the one with the words.
    Its note comes first: with the note next to the words the model said 5
    times out of 60 that it sees no picture, this way never.
    llama-server can only go on from the start of the last message (the model
    has recurrent layers): with both in one message, it read the picture again
    although prime() had already sent it."""
    return {"role": "user", "content": [
        {"type": "text", "text": _noted(before, "", source) + "\n"},
        {"type": "image_url",
         "image_url": {"url": image_data_url(image, max_px=max_px)}}]}


def prime(url: str, history: list | None = None,
          system_prompt: str | None = None, timeout: float = 5,
          image=None, source: str = "") -> dict:
    """Have the server read the conversation so far, before the next words
    are known. ask() then only pays for those words, on a GPU that is awake:
    after a few idle seconds its first work takes 2-4x as long. The same
    for the picture, when there is one; read the conversation without it
    first, or the next picture makes the server read the last reply again.
    Returns llama-server's timings."""
    speech_first(url)
    messages, unanswered = _opening(system_prompt, history)
    if image is None:
        messages.append({"role": "user", "content": unanswered})
    else:
        messages += [_picture(image, unanswered, source),
                     {"role": "user", "content": ""}]
    request = urllib.request.Request(
        url.rstrip("/") + "/v1/chat/completions",
        json.dumps({"messages": messages, "max_tokens": 1}).encode(),
        _headers())
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response).get("timings") or {}


def _log_prompt_timing(line: bytes) -> None:
    """How much of the prompt was new to the server, from its last chunk."""
    try:
        t = json.loads(line.partition(b":")[2]).get("timings") or {}
        logger.info("LLM prompt: %d tokens known, %d read in %.0f ms; reply "
                    "%.0f tokens/s", t.get("cache_n", 0), t.get("prompt_n", 0),
                    t.get("prompt_ms", 0), t.get("predicted_per_second") or 0)
    except (ValueError, TypeError, AttributeError):
        logger.debug("unreadable LLM timings: %r", line[:200])


def ask(url: str, text: str, history: list | None = None, image=None,
        source: str = "attached",
        system_prompt: str | None = None,
        max_tokens: int = DEFAULT_SAMPLING["max_tokens"],
        timeout: float = 120, on_text=None, image_max_px: int | None = None,
        temperature: float = DEFAULT_SAMPLING["temperature"],
        top_p: float = DEFAULT_SAMPLING["top_p"],
        top_k: int = DEFAULT_SAMPLING["top_k"],
        min_p: float = DEFAULT_SAMPLING["min_p"],
        repeat_penalty: float = DEFAULT_SAMPLING["repeat_penalty"],
        presence_penalty: float = DEFAULT_SAMPLING["presence_penalty"],
        trace=None, cancel: CancelToken | None = None) -> str | None:
    """One assistant turn; returns the whole reply. `source` says what the
    image is (PICTURE_NOTES). `on_text(piece)` gets the
    text as it is written. None = the turn was aborted: on_text returned
    False or `cancel` fired."""
    if cancel is not None and cancel.cancelled:
        return None
    speech_first(url)
    messages, unanswered = _opening(system_prompt, history)
    text = (text or "").strip()
    if image is None:
        source = ""
        if not text and not unanswered:
            return ""
        messages.append({"role": "user",
                         "content": _noted(unanswered, text, source)})
    else:
        messages += [_picture(image, unanswered, source, image_max_px),
                     {"role": "user",
                      "content": text or "Tell me what you see."}]
    payload = json.dumps({
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "top_p": top_p,
        "top_k": top_k,
        "min_p": min_p,
        "repeat_penalty": repeat_penalty,
        "presence_penalty": presence_penalty,
        "stream": True,
    }).encode()
    logger.debug("LLM request: history=%d image=%s payload=%dKB",
                 len(messages) - 2, image is not None, len(payload) // 1024)
    parts: list[str] = []
    if trace is not None:
        trace.mark("llm_sent")
    # http.client instead of urlopen: the socket exists before the request
    # is sent, so a CancelToken can interrupt the prefill wait too (B-14).
    target = urllib.parse.urlsplit(url)
    conn = http.client.HTTPConnection(target.hostname or "127.0.0.1",
                                      target.port or 80, timeout=timeout)
    try:
        conn.connect()
        if cancel is not None:
            cancel._attach(conn.sock)
        conn.request("POST", target.path.rstrip("/") + "/v1/chat/completions",
                     body=payload,
                     headers=_headers())
        if cancel is not None and not _wait_readable(conn.sock, cancel,
                                                     timeout):
            logger.info("LLM request cancelled before the first byte "
                        "(prefill)")
            return None
        response = conn.getresponse()
        if response.status == 401:
            raise RuntimeError(
                "llama-server refuses the key of this app. It was started by "
                "something else: stop it and start the app again")
        if response.status != 200:
            raise RuntimeError(f"llama-server HTTP {response.status}: "
                               f"{response.read(300)!r}")
        if trace is not None:
            trace.mark("llm_headers")
        for line in response:
            if cancel is not None and cancel.cancelled:
                return None
            if b'"timings"' in line:
                _log_prompt_timing(line)
            delta = _sse_delta(line)
            if delta is False:
                break
            if not delta:
                continue
            parts.append(delta)
            if on_text is not None and on_text(delta) is False:
                return None
    except (OSError, http.client.HTTPException):
        if cancel is not None and cancel.cancelled:
            logger.info("LLM request cancelled (%d chars received)",
                        sum(len(p) for p in parts))
            return None
        raise
    finally:
        if cancel is not None:
            cancel._attach(None)
        conn.close()
    return "".join(parts).strip()
