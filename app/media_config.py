"""One operator-owned Fresh Media standard; account preference is format only."""
from dataclasses import asdict
import json
import os
from urllib.parse import urlparse
from app.models import RuntimeSetting
from app.media_optimizer import Policy, MediaError

FORMATS = ("JPEG", "WEBP", "original")
STANDARD_VERSION = 1
CREDITS_PER_IMAGE = 1
PRODUCT_URL = "https://freshcrackers.cz/nase-pluginy/fresh-media-optimalizer/"
OVERRIDES = {"quality", "max_width", "target_kb", "format", "png_format", "alpha_format"}


def product_url():
    value = os.environ.get("FRESH_MEDIA_PRODUCT_URL", PRODUCT_URL)
    u = urlparse(value)
    return value if u.scheme == "https" and u.hostname and not u.username and not u.password else PRODUCT_URL


def standard():
    # Operator setting; validate on use, never silently accept an invalid policy.
    raw = json.loads(os.environ.get("FRESH_MEDIA_STANDARD", "{}"))
    if not isinstance(raw, dict) or set(raw) - OVERRIDES:
        raise MediaError("invalid Fresh Media standard")
    values = dict(quality=82, max_width=1400, target_kb=250,
                  format="JPEG", png_format="inherit", alpha_format="PNG")
    values.update(raw)
    policy = Policy(max_side=0, **values)
    return {k: getattr(policy, k) for k in sorted(OVERRIDES)}


def preference_key(account_id):
    return "fresh_media_format:" + account_id


def preference(db, account_id):
    row = db.get(RuntimeSetting, preference_key(account_id))
    return row.value if row and row.value in FORMATS else "default"


def set_preference(db, account_id, value):
    if value not in (*FORMATS, "default"):
        raise MediaError("invalid format preference")
    key = preference_key(account_id)
    row = db.get(RuntimeSetting, key)
    if row:
        row.value = value
    else:
        db.add(RuntimeSetting(key=key, value=value))


def account_standard(db, account_id):
    values = standard()
    pref = preference(db, account_id)
    if pref != "default":
        values["format"] = pref
    return values


def resolve(db, account_id, overrides, *, preserve_geometry=False, preview_only=False, signature=""):
    if not isinstance(overrides, dict) or set(overrides) - OVERRIDES:
        raise MediaError("invalid local overrides")
    values = account_standard(db, account_id)
    values.update(overrides)
    return Policy(max_side=0, preserve_geometry=preserve_geometry, preview_only=preview_only,
                  request_signature=signature, **values)
