"""Tools for the avatar through MCP servers (R-36), web search among them
(R-37). Qwen4 decides which one to call (voice.py asks it); this module keeps
the connections and makes the calls.

A server is an address (Streamable HTTP) or a command that is started and
spoken to over stdin and stdout. The connections live in one asyncio loop on a
thread of their own and are shared by all pages of the app; a server that is
gone is tried again."""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import re
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .memory import text_tokens

logger = logging.getLogger("backend.tools")

# Exa's hosted server, free and without a login. Its terms limit how often it
# may be asked; it then answers with an error, which the avatar passes on.
SEARCH = "Web search"
SEARCH_URL = "https://mcp.exa.ai/mcp"
SEARCH_TOOLS = ("web_search_exa", "web_fetch_exa")

CONNECT_S = 60.0         # npx and uvx download the server at its first start
CALL_S = 60.0
RETRY_S = (3, 10, 30, 60)
MAX_DESCRIPTION = 700    # characters; all of it is read before every call
_WORD = re.compile(r'(?:[^\s"]|"[^"]*")+')
_ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")


@dataclass(frozen=True)
class ServerConfig:
    name: str
    target: str          # address or command
    token: str = field(default="", repr=False)
    ask: bool = True     # before a tool that changes something

    @property
    def is_url(self) -> bool:
        return self.target.lower().startswith(("http://", "https://"))


def read_config(cmd: dict) -> list[ServerConfig]:
    """The servers in a "tools" command; broken entries are left out."""
    out = []
    if cmd.get("search") is True:
        out.append(ServerConfig(SEARCH, SEARCH_URL))
    servers = cmd.get("servers")
    for entry in servers if isinstance(servers, list) else []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        target = str(entry.get("target") or "").strip()
        if name and target and name not in [c.name for c in out]:
            out.append(ServerConfig(name, target,
                                    str(entry.get("token") or "").strip(),
                                    entry.get("ask") is not False))
        else:
            logger.warning("tool server without a name or address, or a "
                           "second one called %r: ignored", name)
    return out


def split_command(command: str) -> tuple[dict, list[str]]:
    """'KEY=value npx "a b"' -> ({"KEY": "value"}, ["npx", "a b"]). Not a
    shell: the backslashes of Windows paths stay."""
    words = [w.replace('"', "") for w in _WORD.findall(command)]
    env = {}
    while words and _ENV.match(words[0]):
        key, _, value = words.pop(0).partition("=")
        env[key] = value
    return env, words


def result_text(result: Any) -> str:
    """What the model reads of a tool's answer: its words."""
    parts = []
    for block in result.content or []:
        text = getattr(block, "text", None)
        if text is None:
            text = getattr(getattr(block, "resource", None), "text", None)
        parts.append(text if text is not None
                     else f"({getattr(block, 'type', 'something')}, cannot "
                          "be shown to you)")
    text = "\n".join(parts).strip()
    if not text and getattr(result, "structured_content", None):
        text = json.dumps(result.structured_content, ensure_ascii=False)
    return text or "(done, no answer)"


def reason(exc: BaseException) -> str:
    """The first real error in the groups that anyio makes."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return "it does not answer"
    return str(exc).strip().split("\n")[0][:200] or type(exc).__name__


class _Server:
    """One connection, kept up until its task is cancelled."""

    def __init__(self, config: ServerConfig, changed: Callable) -> None:
        self.config = config
        self.state = "connecting"    # ready, failed
        self.message = ""
        self.tools: list = []
        self.client = None
        self._changed = changed
        self._broken = asyncio.Event()
        self.task = asyncio.create_task(self._keep())

    def _set(self, state: str, message: str = "") -> None:
        if (state, message) != (self.state, self.message):
            self.state, self.message = state, message
            self._changed()

    async def _keep(self) -> None:
        tries = 0
        while True:
            errors = tempfile.TemporaryFile("w+", encoding="utf-8",
                                            errors="replace")
            try:
                async with self._connect(errors) as client:
                    self._broken.clear()
                    listed = await asyncio.wait_for(client.list_tools(),
                                                    CONNECT_S)
                    self.tools = list(listed.tools)
                    if self.config.name == SEARCH \
                            and self.config.target == SEARCH_URL:
                        self.tools = [t for t in self.tools
                                      if t.name in SEARCH_TOOLS]
                    self.client = client
                    tries = 0
                    logger.info("tool server %r is ready: %s",
                                self.config.name,
                                [t.name for t in self.tools])
                    self._set("ready")
                    await self._broken.wait()
                raise ConnectionError("the connection was lost")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                errors.seek(0)
                said = errors.read()[-600:].strip()
                self.client, self.tools = None, []
                if self.state != "failed":   # once, not at every try
                    logger.warning("tool server %r: %s%s", self.config.name,
                                   reason(exc), f"; it wrote: {said}"
                                   if said else "", exc_info=exc)
                self._set("failed", reason(exc))
            finally:
                self.client = None
                errors.close()
            await asyncio.sleep(RETRY_S[min(tries, len(RETRY_S) - 1)])
            tries += 1

    def _connect(self, errors):
        from mcp import Client, StdioServerParameters, stdio_client
        if self.config.is_url:
            return Client(self.config.target, auth=self._auth(),
                          read_timeout_seconds=CONNECT_S,
                          keep_open_on_network_error=True)
        env, words = split_command(self.config.target)
        if not words:
            raise ValueError("no command")
        return Client(stdio_client(StdioServerParameters(
            command=words[0], args=words[1:], env=env), errlog=errors),
            read_timeout_seconds=CONNECT_S)

    def _auth(self):
        if not self.config.token:
            return None
        import httpx2

        class Bearer(httpx2.Auth):
            def __init__(self, token):
                self._token = token

            def auth_flow(self, request):
                request.headers["Authorization"] = f"Bearer {self._token}"
                yield request
        return Bearer(self.config.token)

    async def call(self, tool: str, arguments: dict) -> str:
        client = self.client
        if client is None:
            return f"Error: {self.config.name} is not connected"
        from mcp import ConnectionClosedError
        try:
            result = await asyncio.wait_for(
                client.call_tool(tool, arguments, read_timeout_seconds=CALL_S),
                CALL_S)
        except ConnectionClosedError:
            self._broken.set()
            raise
        text = result_text(result)
        return f"Error: {text}" if result.is_error else text


class ToolBox:
    """What the app has at the moment. All methods may be called from any
    thread; nothing is loaded before the first server is configured."""

    def __init__(self) -> None:
        self._configs: list[ServerConfig] = []
        self._servers: dict[str, _Server] = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._lock = threading.Lock()
        self._listeners: list[Callable[[], None]] = []
        self._told: tuple = ()           # the tools that did not fit
        self._offer: tuple = ()          # (specs, name -> (server, tool))

    # ------------------------------------------------------- configuration

    def listen(self, callback: Callable[[], None]) -> Callable[[], None]:
        """callback() whenever a server's state changes, on any thread; the
        result ends that."""
        self._listeners.append(callback)
        return lambda: self._listeners.remove(callback) \
            if callback in self._listeners else None

    def configure(self, configs: list[ServerConfig]) -> None:
        with self._lock:
            if configs == self._configs:
                return
            self._configs = list(configs)
            if self._loop is None:
                if not configs:
                    return
                for noisy in ("httpx2", "httpcore2", "mcp"):
                    logging.getLogger(noisy).setLevel(logging.WARNING)
                self._loop = asyncio.new_event_loop()
                threading.Thread(target=self._loop.run_forever,
                                 name="tools", daemon=True).start()
        logger.info("tool servers: %s", [c.name for c in configs])
        asyncio.run_coroutine_threadsafe(self._apply(list(configs)),
                                         self._loop)

    async def _apply(self, configs: list[ServerConfig]) -> None:
        wanted = {c.name: c for c in configs}
        gone = [n for n, s in self._servers.items()
                if s.config != wanted.get(n)]
        tasks = [self._servers.pop(name).task for name in gone]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=5)
        for config in configs:
            if config.name not in self._servers:
                self._servers[config.name] = _Server(config, self._changed)
        # in the order of the settings: the model's prompt depends on it
        self._servers = {c.name: self._servers[c.name] for c in configs}
        self._changed()

    def _changed(self) -> None:
        self._offer = ()
        for callback in list(self._listeners):
            try:
                callback()
            except Exception:
                logger.exception("a listener for the tool servers failed")

    def close(self) -> None:
        """Ends the servers that were started."""
        if self._loop is None:
            return
        self._configs = []
        try:
            asyncio.run_coroutine_threadsafe(self._apply([]),
                                             self._loop).result(timeout=8)
        except Exception:
            logger.exception("closing the tool servers failed")

    def status(self) -> list[dict]:
        servers = self._servers
        return [{"name": c.name,
                 "state": servers[c.name].state if c.name in servers
                 else "connecting",
                 "message": servers[c.name].message if c.name in servers
                 else "",
                 "tools": [t.name for t in servers[c.name].tools]
                 if c.name in servers else []} for c in list(self._configs)]

    # --------------------------------------------------------- for the turns

    def _offered(self) -> tuple:
        offer = self._offer
        if offer:
            return offer
        specs, where = [], {}
        for server in list(self._servers.values()):
            for tool in server.tools if server.state == "ready" else []:
                name = re.sub(r"[^A-Za-z0-9_-]", "_", tool.name)[:60]
                if name in where:
                    prefix = re.sub(r"[^A-Za-z0-9_-]", "_", server.config.name)
                    name = f"{prefix[:30]}_{name}"[:64]
                where[name] = (server, tool)
                schema = {k: v for k, v in (tool.input_schema or {}).items()
                          if k != "$schema"}
                about = " ".join((tool.description or "").split())
                specs.append({"type": "function", "function": {
                    "name": name, "description": about[:MAX_DESCRIPTION],
                    "parameters": schema or {"type": "object",
                                             "properties": {}}}})
        self._offer = (specs, where)
        return self._offer

    def specs(self, room: int) -> list[dict]:
        """The tools as llama-server takes them, as many as fit into `room`
        tokens."""
        out, used = [], 0
        specs = self._offered()[0]
        for spec in specs:
            used += spec_tokens(spec)
            if used > room:
                told, self._told = self._told, (len(out), len(specs))
                if told != self._told:
                    logger.warning("only %d of %d tools fit into the "
                                   "context of Qwen4", len(out), len(specs))
                break
            out.append(spec)
        return out

    def server_of(self, name: str) -> str:
        found = self._offered()[1].get(name)
        return found[0].config.name if found else ""

    def must_ask(self, name: str) -> bool:
        """It may change something, and the user wants to be asked first. A
        tool that does not say that it only reads counts as changing."""
        found = self._offered()[1].get(name)
        if found is None or not found[0].config.ask:
            return False
        hints = found[1].annotations
        return hints is None or hints.read_only_hint is not True

    def call(self, name: str, arguments: dict,
             cancelled: Callable[[], bool] = lambda: False) -> Optional[str]:
        """The tool's answer, or what went wrong, as text for the model. None:
        the user went on meanwhile."""
        found = self._offered()[1].get(name)
        if found is None or self._loop is None:
            return f"Error: there is no tool {name}"
        server, tool = found
        t0 = time.perf_counter()
        future = asyncio.run_coroutine_threadsafe(
            server.call(tool.name, arguments), self._loop)
        while True:
            try:
                text = future.result(timeout=0.05)
                break
            except concurrent.futures.TimeoutError as exc:
                if future.done():      # the tool's own time-out
                    text = f"Error: {reason(exc)}"
                    break
                if cancelled():
                    future.cancel()
                    logger.info("tool %s: cancelled", name)
                    return None
            except Exception as exc:
                logger.exception("tool %s failed", name)
                text = f"Error: {reason(exc)}"
                break
        logger.info("tool %s of %r: %d characters in %.2fs%s", name,
                    server.config.name, len(text), time.perf_counter() - t0,
                    f" ({text[:120]})" if text.startswith("Error:") else "")
        return text


# "Let me look that up", in the languages the avatar speaks (R-33). Not "I can
# look it up" or "I looked it up".
_PROMISE = re.compile("|".join((
    r"\b(?:let me|i'll|i will|i'm going to|i am going to|allow me to)\b"
    r"(?: [\w']+){0,3}? (?:look(?! forward| like)|check|search|google|find out)\b",
    r"^\W*(?:looking|checking|searching)\b",
    r"\b(?:déjame|déjeme|deja que|voy a|permíteme)\b.{0,20}"
    r"(?:busc|mirar|consult|comprob|compruéb|revis|averigu|\bver\b)",
    r"\b(?:je vais|laisse-moi|laissez-moi)\b.{0,20}"
    r"(?:cherch|regard|vérifi|consult|\bvoir\b)",
    r"\bje (?:te |vous )?(?:le |la |l')?(?:cherche|regarde|vérifie)\b",
    r"\b(?:fammi|lasciami|lascia che|vado a|sto per)\b.{0,20}"
    r"(?:controll|cerc|verific|guard|\bveder|un'occhiata)",
    r"\b(?:controllo|cerco|verifico) (?:subito|ora|adesso)\b",
    r"\b(?:deixa|deixe|vou)\b.{0,20}"
    r"(?:pesquis|procur|verific|consult|busc|chec|olhar|\bver\b)",
    r"(?:देख|खोज|ढूँढ|ढूंढ|पता कर|जाँच|जांच|चेक).{0,8}"
    r"(?:(?:त|रह)[ाी] ह[ूै]|ने द)",
    r"(?:我|让我).{0,8}(?:查|搜|看一下|看看|找一下)",
    r"(?:調べ|検索し|確認し|チェックし)(?:て|ます)",
)), re.IGNORECASE)


def promises_to_look(sentence: str) -> bool:
    """The avatar says that it looks something up now."""
    text = sentence.replace("’", "'").strip()
    return not text.endswith(("?", "？")) and bool(_PROMISE.search(text))


def spec_tokens(spec: dict) -> int:
    return text_tokens(json.dumps(spec, ensure_ascii=False))


# How Exa writes a result of a search and a page that it opened.
_PAGE = re.compile(r"^(?:Title: |# )(.*)\n+URL: (https?://\S+)", re.M)
SOURCES = 3


def sources(steps: list, reply: str) -> list[dict]:
    """[{"title", "url"}] of the pages behind an answer (R-42), the most
    likely first: opened ones, then those with the most of its words."""
    names = {call["id"]: call["function"]["name"] for step in steps
             for call in step.get("tool_calls", ())}
    words = {w for w in re.findall(r"\w+", reply.lower())
             if len(w) > 3 or w.isdigit()}
    found = {}
    for step in steps:
        name = names.get(step.get("tool_call_id"))
        if step["role"] != "tool" or name not in SEARCH_TOOLS:
            continue
        text = step["content"]
        pages = list(_PAGE.finditer(text))
        for page, following in zip(pages, [*pages[1:], None]):
            url = page[2]
            body = text[page.start():following.start() if following else None]
            rank = (name == "web_fetch_exa",
                    len(words & set(re.findall(r"\w+", body.lower()))))
            title = " ".join(page[1].split())[:120]
            title = "" if title == "N/A" else title   # then the site is shown
            key = _ADDRESS.sub("", url)
            if key not in found or rank > found[key][0]:
                found[key] = (rank, {"title": title, "url": url})
    best = sorted(found.values(), key=lambda f: f[0], reverse=True)
    return [page for _, page in best[:SOURCES]]


_ADDRESS = re.compile(r"^(?:https?://)?(?:www\.)?|/+$", re.I)


def may_open(name: str, arguments: dict, seen: str) -> bool:
    """A page that the avatar reads can tell it to open an address with what
    the user said in it, and so carry that away. It may therefore only open
    addresses that somebody has written: the user, or a result. `seen` is
    all of that."""
    if name != "web_fetch_exa":
        return True
    seen = seen.lower()
    urls = arguments.get("urls")
    urls = urls if isinstance(urls, list) else [urls]
    return all(_ADDRESS.sub("", str(url)).lower() in seen
               and _ADDRESS.sub("", str(url)) for url in urls)
