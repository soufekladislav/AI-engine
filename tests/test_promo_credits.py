import os
import uuid
from types import SimpleNamespace
import pytest
from app import promo_credits as promo

def test_promo_validation():
    for value in (0,-1,"NaN","inf","1.5",100001):
        with pytest.raises(promo.PromoError):promo.amount_value(value)
    assert promo.amount_value("100")==100

def test_promo_date():
    cfg=SimpleNamespace(fresh_chat_welcome_enabled=True,fresh_chat_welcome_start_at="2026-01-01T00:00:00Z")
    assert not promo.eligible(cfg,"2025-12-31T23:59:59Z")
    assert promo.eligible(cfg,"2026-01-01T00:00:00Z")
    assert not promo.eligible(cfg,"2099-01-01T00:00:00Z")
    assert not promo.eligible(cfg,None)
    cfg.fresh_chat_welcome_enabled=False
    assert not promo.eligible(cfg,"2026-01-01T00:00:00Z")

def test_ledger_welcome_and_manual_idempotency():
    if not os.getenv("DATABASE_URL","").startswith("sqlite:"):pytest.skip("disposable SQLite only")
    import flask_app as api
    from app.models import CustomerAccount,CreditLedger,PromoCreditGrant
    from app.accounts import balance
    cfg=SimpleNamespace(fresh_chat_welcome_enabled=True,fresh_chat_welcome_start_at="2026-01-01T00:00:00Z")
    with api.SessionLocal() as db:
        a=CustomerAccount(email="promo-one@example.test",password_hash="external:test")
        b=CustomerAccount(email="promo-two@example.test",password_hash="external:test")
        db.add_all([a,b]);db.commit();aid,bid=a.id,b.id
        assert promo.welcome(db,cfg,aid,"987654321","2026-01-01T00:00:00Z")
        assert not promo.welcome(db,cfg,aid,"987654321","2026-01-01T00:00:00Z")
        assert not promo.welcome(db,cfg,bid,"987654321","2026-01-01T00:00:00Z")
        rid=str(uuid.uuid4())
        assert promo.manual(db,aid,rid,25,"Pilot","chat-admin:1")
        assert not promo.manual(db,aid,rid,25,"Pilot","chat-admin:1")
        with pytest.raises(promo.PromoError):promo.manual(db,aid,rid,26,"Pilot","chat-admin:1")
        assert balance(db,aid)==125
        assert balance(db,bid)==0
        from sqlalchemy import select
        assert {x.entry_type for x in db.scalars(select(CreditLedger).where(CreditLedger.account_id==aid))}=={"promo_welcome","promo_manual"}
