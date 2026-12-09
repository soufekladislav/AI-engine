"""24h revocable bearer link to live diagnostics; no stored private snapshot."""
import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from app.models import DiagnosticShare
from app.diagnostics import report, support_bundle

MAX_BUNDLE_BYTES = 12 * 1024 * 1024

def utcnow():
    return datetime.now(timezone.utc)

def _hash(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()

def _aware(dt):
    return dt.replace(tzinfo=timezone.utc) if dt and dt.tzinfo is None else dt

def current(db, slot='current'):
    if slot not in ('current','mcp'):raise ValueError('Invalid share slot')
    row = db.get(DiagnosticShare, slot)
    if row and _aware(row.expires_at) > utcnow():
        return row
    return None

def authenticated_share(db, token, slot='current'):
    """No access if missing/revoked/expired; constant-time digest compare."""
    row = current(db,slot)
    if not row or not isinstance(token, str) or len(token) > 120:
        return None
    if not secrets.compare_digest(row.token_hash, _hash(token)):
        return None
    return row

def snapshot(db):
    # Generate both resources before changing the stored snapshot: failed refresh
    # never corrupts an existing working link.
    manifest = report(db)
    data = json.dumps(manifest, ensure_ascii=False, indent=2)
    bundle = support_bundle(db, manifest=manifest).getvalue()
    if len(bundle) > MAX_BUNDLE_BYTES:
        raise ValueError('Diagnostický ZIP přesahuje povolenou velikost 12 MiB.')
    return data, bundle

def generate(db, include_test=False, slot='current'):
    if slot not in ('current','mcp'):raise ValueError('Invalid share slot')
    data, bundle = json.dumps({'test_scope':bool(include_test)}), b''
    token = secrets.token_urlsafe(32)
    now = utcnow()
    row = db.get(DiagnosticShare, slot)
    if row is None:
        row = DiagnosticShare(id=slot, token_hash=_hash(token),
                              issued_at=now, expires_at=now+timedelta(hours=24),
                              refreshed_at=now, manifest_json=data, bundle_zip=bundle)
        db.add(row)
    else:
        row.token_hash = _hash(token)
        row.issued_at = now
        row.expires_at = now + timedelta(hours=24)
        row.refreshed_at = now
        row.manifest_json = data
        row.bundle_zip = bundle
    db.commit()
    return token, row

def refresh(db):
    row = current(db)
    if not row:
        return None
    # Preserve the selected disclosure scope across refresh.
    row.bundle_zip = b''
    row.refreshed_at = utcnow()
    db.commit()
    return row

def revoke(db, slot='current'):
    if slot not in ('current','mcp'):raise ValueError('Invalid share slot')
    row = db.get(DiagnosticShare, slot)
    if row:
        db.delete(row)
        db.commit()
