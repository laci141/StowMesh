"""Response headers of the web: the browser does not guess content types, and HTML pages run only the web's own script
(static/app.js — no inline scripts), are never framed and send forms only to this server."""

CSP = (b"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       b"object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")


class WebHeaders:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def wrapped(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                names = {k.lower() for k, _ in headers}
                if b"x-content-type-options" not in names:
                    headers.append((b"x-content-type-options", b"nosniff"))
                html = any(k.lower() == b"content-type" and v.startswith(b"text/html") for k, v in headers)
                if html and scope["path"].startswith("/web") and b"content-security-policy" not in names:
                    headers += [(b"content-security-policy", CSP), (b"referrer-policy", b"same-origin")]
                message = dict(message, headers=headers)
            await send(message)

        await self.app(scope, receive, wrapped)
