"""``mcp.Client`` on both SDK majors (P4-C: the backend's hosted endpoint runs
the bridge's tools on mcp 1.x; the stdio bridge pins 2.x).

On 2.x this is ``mcp.Client`` itself. On 1.x it is an in-memory client over
``create_connected_server_and_client_session`` whose results answer the 2.x
snake_case attribute names the tests use (``structured_content``,
``input_schema``, ``is_error``) — a read-only view, nothing is converted.
"""

from __future__ import annotations

import re
from typing import Any

try:  # mcp 2.x
    from mcp import Client  # noqa: F401
    SDK_MAJOR = 2
except ImportError:  # mcp 1.x
    from mcp.shared.memory import create_connected_server_and_client_session
    from pydantic import BaseModel

    SDK_MAJOR = 1

    def _camel(name: str) -> str:
        return re.sub(r"_([a-z])", lambda m: m.group(1).upper(), name)

    class _View:
        def __init__(self, inner: Any):
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            try:
                value = getattr(self._inner, name)
            except AttributeError:
                value = getattr(self._inner, _camel(name))
            if isinstance(value, list):
                return [_View(v) if isinstance(v, BaseModel) else v for v in value]
            return value

    class _Session:
        def __init__(self, session: Any):
            self._s = session

        async def list_tools(self) -> _View:
            return _View(await self._s.list_tools())

        async def call_tool(self, name: str, arguments: dict | None = None, progress_callback=None) -> _View:
            return _View(await self._s.call_tool(name, arguments, progress_callback=progress_callback))

    class Client:  # type: ignore[no-redef]
        def __init__(self, server: Any):
            self._server = server
            self._cm = None

        async def __aenter__(self) -> _Session:
            self._cm = create_connected_server_and_client_session(self._server)
            return _Session(await self._cm.__aenter__())

        async def __aexit__(self, *exc: Any) -> Any:
            return await self._cm.__aexit__(*exc)
