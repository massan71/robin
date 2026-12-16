"""Start Robin's Streamlit UI behind a Host/Origin guard.

Usage: python robin_launcher.py <port> <streamlit run args...>

Streamlit accepts a WebSocket whenever Origin matches Host, so a website that
points its own name at 127.0.0.1 (DNS rebinding) could drive Robin from the
user's browser: run searches on their API keys and read saved investigations.
This wraps Streamlit's ASGI app so every HTTP request and WebSocket must name
exactly 127.0.0.1:<port> in Host, and that origin in Origin when one is sent.
If Streamlit's internals move, the patch fails and Robin does not start:
better no UI than an unguarded one.
"""
import sys

port = int(sys.argv[1])
ALLOWED_HOST = f"127.0.0.1:{port}".encode()
ALLOWED_ORIGIN = f"http://127.0.0.1:{port}".encode()


class HostGuard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            headers = dict(scope.get("headers") or [])
            host_ok = headers.get(b"host") == ALLOWED_HOST
            origin = headers.get(b"origin")
            origin_ok = origin is None or origin == ALLOWED_ORIGIN
            if not (host_ok and origin_ok):
                print(f"robin-guard: refused {scope['type']} {scope.get('path')} "
                      f"(Host: {headers.get(b'host')}, Origin: {origin})", file=sys.stderr, flush=True)
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await send({"type": "http.response.start", "status": 403,
                                "headers": [(b"content-type", b"text/plain")]})
                    await send({"type": "http.response.body", "body": b"Forbidden\n"})
                return
        await self.app(scope, receive, send)


import streamlit.web.server.starlette.starlette_server as _server  # noqa: E402

_original = getattr(_server, "create_starlette_app", None)
if _original is None:
    sys.exit("robin-guard: this Streamlit version has no create_starlette_app; refusing to start unguarded")
_server.create_starlette_app = lambda runtime: HostGuard(_original(runtime))

from streamlit.web.cli import main  # noqa: E402

sys.argv = ["streamlit", *sys.argv[2:], "--server.port", str(port), "--server.address", "127.0.0.1"]
main()
