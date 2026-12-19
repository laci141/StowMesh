"""Web behind a reverse proxy under a sub-path (e.g. https://server/stowmesh/web/, the proxy strips the sub-path).

Pages, redirects and cookies of the web write absolute paths /web/…; with STOWMESH_WEB_PREFIX=/stowmesh this
middleware puts the sub-path in front: links and forms in HTML, the Location header and cookie Paths. Without a
prefix it does nothing.
"""
import re

_IN_HTML = re.compile(rb"""(?<=["'(=])/web(?=[/"'?#)])""")
_COOKIE_PATH = re.compile(rb"(?i)(;\s*path=)/web\b")
# relative /web… and absolute https://host/web… (redirect_slashes in Starlette returns an absolute URL)
_LOCATION = re.compile(rb"^((?:https?://[^/?#]+)?)/web(?=[/?#]|$)")


def clean_prefix(value):
    """'/stowmesh/' -> '/stowmesh'; empty or invalid -> ''."""
    value = (value or "").strip().rstrip("/")
    if not value or not re.fullmatch(r"(/[A-Za-z0-9._~-]+)+", value):
        return ""
    return value


class WebPrefix:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/web"):
            return await self.app(scope, receive, send)
        web = getattr(scope["app"].state, "web", None)
        prefix = getattr(web, "prefix", "").encode()
        if not prefix:
            return await self.app(scope, receive, send)
        start, chunks = {}, []

        async def wrapped(message):
            if message["type"] == "http.response.start":
                headers = []
                html = False
                for k, v in message.get("headers", []):
                    if k == b"location":
                        v = _LOCATION.sub(rb"\1" + prefix + b"/web", v, count=1)
                    elif k == b"set-cookie":
                        v = _COOKIE_PATH.sub(rb"\1" + prefix + b"/web", v)
                    elif k == b"content-type" and v.startswith(b"text/html"):
                        html = True
                    headers.append((k, v))
                message = dict(message, headers=headers)
                if not html:
                    return await send(message)
                start.update(message)
                return None
            if message["type"] == "http.response.body" and start:
                chunks.append(message.get("body", b""))
                if message.get("more_body"):
                    return None
                body = _IN_HTML.sub(prefix + b"/web", b"".join(chunks))
                headers = [(k, v) for k, v in start["headers"] if k != b"content-length"]
                headers.append((b"content-length", str(len(body)).encode()))
                await send(dict(start, headers=headers))
                return await send({"type": "http.response.body", "body": body})
            return await send(message)

        await self.app(scope, receive, wrapped)
