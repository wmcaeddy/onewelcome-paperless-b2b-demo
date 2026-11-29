import asyncio
import logging
import os
import urllib.request

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "paperless.settings")
django_asgi_app = get_asgi_application()

from channels.auth import AuthMiddlewareStack  # noqa: E402
from channels.routing import ProtocolTypeRouter  # noqa: E402
from channels.routing import URLRouter  # noqa: E402

from paperless.urls import websocket_urlpatterns  # noqa: E402
from paperless.version import __full_version_str__  # noqa: E402

HOOK_SECRET = os.environ.get("HOOK_SECRET", "")
HOOK_PORT = int(os.environ.get("PORT", "8080"))


def _proxy_to_hook(method: str, path: str, body: bytes):
    req = urllib.request.Request(
        f"http://127.0.0.1:{HOOK_PORT}{path}",
        data=body if method == "POST" else None,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.status, resp.read(), resp.headers.get("Content-Type", "text/plain")


async def http_router(scope, receive, send):
    path = scope.get("path", "")
    if (HOOK_SECRET and path.startswith(f"/{HOOK_SECRET}")) or path == "/claims-hook/health":
        target_path = "/" if path == "/claims-hook/health" else path
        method = scope.get("method", "GET")
        body = b""
        if method == "POST":
            while True:
                msg = await receive()
                body += msg.get("body", b"")
                if not msg.get("more_body", False):
                    break
        try:
            status, resp_body, ctype = await asyncio.to_thread(_proxy_to_hook, method, target_path, body)
        except Exception:
            status, resp_body, ctype = 502, b"hook unavailable", "text/plain"
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", ctype.encode()),
                (b"content-length", str(len(resp_body)).encode()),
            ],
        })
        await send({"type": "http.response.body", "body": resp_body})
        return
    await django_asgi_app(scope, receive, send)


application = ProtocolTypeRouter(
    {
        "http": http_router,
        "websocket": AuthMiddlewareStack(URLRouter(websocket_urlpatterns)),
    },
)

logger = logging.getLogger("paperless.asgi")
logger.info(f"[init] Paperless-ngx version: v{__full_version_str__}")
