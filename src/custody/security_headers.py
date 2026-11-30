"""Browser hardening headers for every response.

A plain ASGI middleware (not ``BaseHTTPMiddleware``) so streamed uploads pass
through untouched. Pages load only same-origin scripts and styles, so the
content security policy can forbid inline script, framing and plugins.
"""

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; "
    "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)

HEADERS = {
    b"x-content-type-options": b"nosniff",
    b"x-frame-options": b"DENY",
    b"referrer-policy": b"no-referrer",
    b"permissions-policy": b"camera=(), microphone=(), geolocation=(), payment=()",
    b"cross-origin-opener-policy": b"same-origin",
}

# FastAPI's interactive docs load their assets from a CDN.
DOCS_PATHS = ("/docs", "/redoc")


class SecurityHeaders:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        extra = dict(HEADERS)
        if not scope["path"].startswith(DOCS_PATHS):
            extra[b"content-security-policy"] = CONTENT_SECURITY_POLICY.encode()

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                present = {name.lower() for name, _ in message.get("headers", [])}
                message["headers"] = [
                    *message.get("headers", []),
                    *((name, value) for name, value in extra.items() if name not in present),
                ]
            await send(message)

        await self.app(scope, receive, send_with_headers)
