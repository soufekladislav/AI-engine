"""Non-cash promotional credits in the existing central ledger."""
import hashlib
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from sqlalchemy.exc import IntegrityError
from app.models import PromoCreditGrant, CreditLedger
from app.cost_accounting import _locked_account
from app.accounts import admin_suspended

WELCOME_CREDITS=100

class PromoError(ValueError):
    pass

def timestamp(value):
    dt=datetime.fromisoformat(str(value).replace("Z","+00:00"))
    if dt.tzinfo is None:raise ValueError("Timezone required")
    return dt.astimezone(timezone.utc)

def eligible(settings, created_at):
    if not settings.fresh_chat_welcome_enabled:return False
    try:
        start=timestamp(settings.fresh_chat_welcome_start_at)
        created=timestamp(created_at)
        return start<=created<=datetime.now(timezone.utc)
    except (ValueError,TypeError,OverflowError):return False

def amount_value(value):
    try:
        amount=Decimal(str(value))
        if not amount.is_finite() or amount<=0 or amount>100000 or amount!=amount.to_integral_value():raise ValueError()
        return int(amount)
    except (InvalidOperation,ValueError,TypeError):raise PromoError("Promo credits must be a positive whole number (max 100000)") from None

def _grant(db,account_id,key,credits,reason,kind,actor):
    # Same row lock as ordinary credit reservations/settlements. A distinct
    # durable marker survives account deletion and is committed with the ledger.
    account=_locked_account(db,account_id)
    if not account or not account.active or admin_suspended(db,account_id):
        db.rollback()
        raise PromoError("Account unavailable")
    existing=db.get(PromoCreditGrant,key)
    if existing:
        db.rollback()
        if kind=="welcome":return False
        if existing.account_id!=account_id or existing.credits!=credits or existing.reason!=reason or existing.actor!=actor:
            raise PromoError("Request ID already used")
        return False
    db.add(PromoCreditGrant(grant_key=key,account_id=account_id,credits=credits,kind=kind,reason=reason,actor=actor))
    db.add(CreditLedger(account_id=account_id,delta_credits=credits,entry_type="promo_"+kind,reference=key,note=reason))
    try:db.commit()
    except IntegrityError:
        db.rollback()
        if kind=="welcome" and db.get(PromoCreditGrant,key):return False
        raise PromoError("Promo grant conflict; check the account before retrying") from None
    return True

def welcome(db,settings,account_id,external_id,created_at):
    if not eligible(settings,created_at):return False
    key="welcome:"+hashlib.sha256(("freshcrackers:"+str(external_id)).encode()).hexdigest()
    return _grant(db,account_id,key,WELCOME_CREDITS,"Uvítací promo kredit Fresh Chat","welcome","system")

def manual(db,account_id,request_id,amount,reason,actor):
    credits=amount_value(amount)
    try:key="manual:"+str(uuid.UUID(str(request_id)))
    except (ValueError,TypeError,AttributeError):raise PromoError("Invalid request ID") from None
    if not isinstance(reason,str) or not 1<=len(reason.strip())<=120:raise PromoError("Provide a reason (max 120 characters)")
    if not isinstance(actor,str) or not actor or len(actor)>120:raise PromoError("Invalid administrator")
    return _grant(db,account_id,key,credits,reason.strip(),"manual",actor)
