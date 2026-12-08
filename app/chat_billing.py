"""Bridge authenticated Fresh Chat users to the existing Engine credit ledger.
No new pricing, balance or settlement logic. Never match accounts by email.
"""
import secrets
import uuid
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from app.accounts import admin_suspended, balance, hash_key, is_verified
from app.chat_usage import identity_keys
from app.models import CustomerAccount, ExternalIdentity, Connector, ChatUsageUser


class ChatBillingError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def enabled_for(identity, settings):
    """Optional pilot selection: only server-asserted Fresh Account IDs.
    Empty list with enabled billing means all users. Malformed identities/config
    fail closed rather than silently bypassing the ledger."""
    if not settings.fresh_chat_customer_billing:
        return False
    raw = settings.fresh_chat_customer_billing_fresh_ids.strip()
    if not raw:
        return True
    ids = {x.strip() for x in raw.split(",")}
    if any(not x.isascii() or not x.isdecimal() or int(x)<=0 for x in ids):
        raise ChatBillingError(503,"Invalid Fresh Chat billing pilot configuration")
    keys = identity_keys(identity) if isinstance(identity,dict) else None
    if not keys:
        return True
    return keys[1] in ids


def resolve_account(db, identity):
    keys = identity_keys(identity) if isinstance(identity, dict) else None
    if not keys:
        raise ChatBillingError(403, "Verified Chat identity required")
    key, external_id = keys
    previous = db.get(ChatUsageUser, key)
    if previous is not None and previous.fresh_user_id != external_id:
        raise ChatBillingError(403, "Chat identity conflict")
    if external_id == "local":
        raise ChatBillingError(403, "Link your Fresh Account to AI Engine")
    linked = db.scalar(select(ExternalIdentity).where(
        ExternalIdentity.provider == "freshcrackers",
        ExternalIdentity.external_user_id == external_id,
    ))
    if not linked:
        raise ChatBillingError(403, "Link your Fresh Account to AI Engine")
    account = db.get(CustomerAccount, linked.account_id)
    if (not account or not account.active or admin_suspended(db, linked.account_id)
            or not is_verified(db, linked.account_id)):
        raise ChatBillingError(403, "AI Engine account is unavailable")
    return account


def service_connector(db, account):
    # Stable service connector for ledger attribution; no API credential is
    # returned or stored in Chat. Its generated secret is immediately discarded.
    account_id = account.id
    connector_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "fresh-chat-billing-v1:" + account_id))
    row = db.get(Connector, connector_id)
    if row is None:
        row = Connector(id=connector_id, account_id=account_id, name="Fresh Chat",
                        key_hash=hash_key(secrets.token_urlsafe(48)), key_prefix="chat-service")
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
        row = db.get(Connector, connector_id)
    if (not row or row.account_id != account_id or not row.active
            or row.deleted_at is not None or row.expires_at is not None):
        raise ChatBillingError(403, "Fresh Chat billing connection is unavailable")
    return row


def prepare(db, identity, request_id):
    account = resolve_account(db, identity)
    try:
        rid = str(uuid.UUID(str(request_id)))
    except (ValueError, TypeError, AttributeError):
        raise ChatBillingError(422, "A UUID Chat request_id is required") from None
    if balance(db, account.id) <= 0:
        raise ChatBillingError(402, "Insufficient credits")
    row = service_connector(db, account)
    # Same identity + request ID means the same job for text and search.
    job_id = str(uuid.uuid5(uuid.NAMESPACE_URL,
        "fresh-chat-paid-v1:" + row.account_id + ":" + identity_keys(identity)[0] + ":" + rid))
    return {"id": row.id, "account_id": row.account_id, "name": row.name}, job_id
