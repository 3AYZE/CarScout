"""Classify Facebook URLs before any automated network request."""
import re
from urllib.parse import urlsplit

BROWSE_URL="https://www.facebook.com/marketplace/category/vehicles/"
HOSTS={"facebook.com","www.facebook.com","m.facebook.com"}


def route(raw):
    """Return (kind, safe_url) for Facebook, or None for other providers."""
    try:
        u=urlsplit(raw.strip())
        host=(u.hostname or "").lower().rstrip(".")
    except ValueError:
        return None
    if host!="facebook.com" and not host.endswith(".facebook.com") and host!="fb.com" and not host.endswith(".fb.com"):
        return None
    if u.scheme!="https" or u.netloc.lower() not in HOSTS:
        return "unsupported",BROWSE_URL
    match=re.fullmatch(r"/marketplace/item/([0-9]+)/?",u.path)
    if match:
        return "item","https://www.facebook.com/marketplace/item/"+match.group(1)+"/"
    if re.fullmatch(r"/marketplace(?:/[A-Za-z0-9_-]+)*/?",u.path) and "/item/" not in u.path:
        return "browse","https://www.facebook.com"+u.path.rstrip("/")+"/"
    return "unsupported",BROWSE_URL
