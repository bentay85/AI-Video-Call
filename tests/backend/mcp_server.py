"""A tool server for the tests: python mcp_server.py [stdio | port]."""
import os
import sys
import time

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations

server = MCPServer("test")
READS = ToolAnnotations(read_only_hint=True)


@server.tool(annotations=READS)
def temperature(city: str) -> str:
    """The temperature outside in a city, in degrees Celsius."""
    return f"{city}: 17 degrees"


@server.tool()
def set_light(room: str, on: bool) -> str:
    """Switch the light in a room on or off."""
    return f"The light in the {room} is now {'on' if on else 'off'}."


@server.tool(annotations=READS)
def slow() -> str:
    """Waits."""
    time.sleep(5)
    return "slept"


@server.tool(annotations=READS)
def broken() -> str:
    """Fails."""
    raise ValueError("out of order")


@server.tool(annotations=READS)
def variable() -> str:
    """What the environment says."""
    return os.environ.get("TEST_VALUE", "nothing")


if __name__ == "__main__":
    if sys.argv[1] == "stdio":
        server.run("stdio")
    else:
        server.run("streamable-http", port=int(sys.argv[1]))
