
from urllib.parse import urlsplit

from fastapi import HTTPException, Request


def require_local_action(request: Request):
    if request.method not in {"POST", "PUT", "DELETE", "PATCH"}:
        return
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Changes require the local workspace.")
    origin = request.headers.get("origin")
    if not origin:
        return
    try:
        parsed = urlsplit(origin)
        if (parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost"}
                and parsed.username is None and parsed.password is None
                and not (parsed.path or parsed.query or parsed.fragment)):
            return
    except ValueError:
        pass
    raise HTTPException(403, "Changes require the local workspace.")
