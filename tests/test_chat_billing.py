import os
import uuid
import pytest


def test_paid_chat_account_isolation_and_idempotency(monkeypatch):
    if not os.getenv("DATABASE_URL", "").startswith("sqlite:"):
        pytest.skip("disposable SQLite database required")
    import flask_app as engine
    from app.models import CustomerAccount, ExternalIdentity, CreditLedger, JobBilling
    from app.accounts import manually_verify_account, balance
    from app import chat_billing
    from app.cost_accounting import atomic_settle_job
    monkeypatch.setattr(engine.settings, "fresh_chat_engine_key", "dedicated-paid-chat-key")
    monkeypatch.setattr(engine.settings, "fresh_chat_customer_billing", True)
    ids = []
    with engine.SessionLocal() as db:
        for i, initial in [(89001, 1000), (89002, 0)]:
            account = CustomerAccount(email=f"paid-{i}@example.test", password_hash="external:test")
            db.add(account)
            db.flush()
            aid = account.id
            db.add(ExternalIdentity(account_id=aid, provider="freshcrackers", external_user_id=str(i)))
            db.add(CreditLedger(account_id=aid, delta_credits=initial, entry_type="topup"))
            db.commit()
            manually_verify_account(db, aid)
            ids.append(aid)
    calls = []
    def execute(db, job):
        calls.append(job.id)
        job.status = "completed"
        job.estimated_cost_usd = .001
        job.response_payload = "ok"
        db.commit()
        atomic_settle_job(db, job)
        return job
    monkeypatch.setattr(engine, "execute_job", execute)
    monkeypatch.setattr(engine, "customer_required_reserve", lambda db,payload: 20)
    client = engine.app.test_client()
    headers = {"Authorization":"Bearer dedicated-paid-chat-key"}
    def payload(i, rid=None):
        return {"source":"fresh-chat", "prompt":"Test", "context":{
            "chat_identity":{"chat_user_id":i, "fresh_user_id":i},
            "chat_request_id":rid or str(uuid.uuid4())}}
    p = payload(89001)
    assert client.post("/v1/engine/run", json=payload(89002), headers=headers).status_code == 402
    assert client.post("/v1/engine/run", json=payload(89003), headers=headers).status_code == 403
    assert not calls
    response = client.post("/v1/engine/run", json=p, headers=headers)
    assert response.status_code == 200, response.get_json()
    assert len(calls) == 1
    assert client.post("/v1/engine/run", json=p, headers=headers).status_code == 409
    assert len(calls) == 1
    with engine.SessionLocal() as db:
        bill = db.get(JobBilling, calls[0])
        assert bill.account_id == ids[0]
        assert bill.credits_charged > 0
        assert balance(db, ids[0]) < 1000
        assert balance(db, ids[1]) == 0
    status = client.post("/v1/internal/chat/billing", json={"chat_identity":p["context"]["chat_identity"]}, headers=headers)
    assert status.status_code == 200
    assert status.get_json()["credits"] < 1000
    assert client.post("/v1/engine/jobs", json=p, headers=headers).status_code == 403


def test_pilot_selects_only_central_ids():
    from types import SimpleNamespace
    from app.chat_billing import enabled_for, ChatBillingError
    cfg=SimpleNamespace(fresh_chat_customer_billing=True,fresh_chat_customer_billing_fresh_ids="99, 123")
    assert enabled_for({"chat_user_id":1,"fresh_user_id":99},cfg)
    assert not enabled_for({"chat_user_id":99,"fresh_user_id":100},cfg)
    assert not enabled_for({"chat_user_id":99,"fresh_user_id":None,"account_kind":"local"},cfg)
    assert enabled_for({},cfg) # malformed identity must not bypass enforcement
    cfg.fresh_chat_customer_billing_fresh_ids=""
    assert enabled_for({"chat_user_id":1,"fresh_user_id":100},cfg)
    cfg.fresh_chat_customer_billing_fresh_ids="not-an-id"
    with pytest.raises(ChatBillingError):enabled_for({},cfg)
    cfg.fresh_chat_customer_billing=False
    assert not enabled_for({},cfg)


def test_hosted_chat_charges_operator_for_two_local_actors(monkeypatch):
    if not os.getenv("DATABASE_URL","").startswith("sqlite:"):
        pytest.skip("disposable SQLite database required")
    import flask_app as engine
    from app.models import CustomerAccount,CreditLedger,JobBilling
    from app.accounts import create_connector,manually_verify_account,balance
    from app.cost_accounting import atomic_settle_job
    monkeypatch.setattr(engine.settings,"fresh_chat_engine_key","hosted-service-test-key")
    monkeypatch.setattr(engine.settings,"fresh_chat_customer_billing",True)
    monkeypatch.setattr(engine.settings,"fresh_key_work_enabled",False)
    with engine.SessionLocal() as db:
        row=CustomerAccount(email="hosted-worker-payer@example.test",password_hash="external:test")
        db.add(row);db.flush();aid=row.id
        db.add(CreditLedger(account_id=aid,delta_credits=1000,entry_type="topup"))
        db.commit()
        manually_verify_account(db,aid)
        connector,key=create_connector(db,aid,"Ema hosted test")
        cid=connector.id
    calls=[]
    def execute(db,job):
        calls.append(job.id)
        job.status="completed"
        job.estimated_cost_usd=.001
        job.response_payload="ok"
        db.commit()
        atomic_settle_job(db,job)
        return job
    monkeypatch.setattr(engine,"execute_job",execute)
    monkeypatch.setattr(engine,"customer_required_reserve",lambda db,payload:20)
    monkeypatch.setattr(engine.chat_billing,"prepare",lambda *a:pytest.fail("Personal Chat debit must not run"))
    client=engine.app.test_client()
    headers={"Authorization":"Bearer "+key,"X-Fresh-Chat-Service":"hosted-service-test-key"}
    ctx={"app_code":"ema","external_user_id":"123"}
    assert client.post("/v1/internal/hosted-chat/verify",json=ctx,headers=headers).status_code==200
    assert client.post("/v1/internal/hosted-chat/verify",json=ctx,headers={"Authorization":"Bearer "+key}).status_code==403
    assert client.post("/v1/internal/hosted-chat/verify",json=ctx,headers={"Authorization":"Bearer hosted-service-test-key","X-Fresh-Chat-Service":"hosted-service-test-key"}).status_code==403
    p={"source":"ema","prompt":"Test","context":{"application_context":ctx,"chat_request_id":str(uuid.uuid4())}}
    response=client.post("/v1/engine/run",json=p,headers=headers)
    assert response.status_code==200,response.json
    assert client.post("/v1/engine/run",json=p,headers=headers).status_code==409
    p["context"]["application_context"]=dict(ctx,external_user_id="124")
    assert client.post("/v1/engine/run",json=p,headers=headers).status_code==200
    assert len(calls)==2
    with engine.SessionLocal() as db:
        for jid in calls:
            bill=db.get(JobBilling,jid)
            assert bill.account_id==aid
            assert bill.connector_id==cid
            assert bill.credits_charged>0
        assert balance(db,aid)<1000
