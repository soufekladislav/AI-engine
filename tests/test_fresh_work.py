import os
import uuid
import pytest


def test_gateway_bound_account_and_approval(monkeypatch):
    if not os.getenv("DATABASE_URL","").startswith("sqlite:"):
        pytest.skip("disposable SQLite database required")
    import flask_app as engine
    from app.models import CustomerAccount, FreshKeyIdentity, FreshKeyIdentityBinding, ExternalIdentity
    from app.accounts import manually_verify_account
    from app import fresh_work
    monkeypatch.setattr(engine.settings,"fresh_key_work_enabled",True)
    monkeypatch.setattr(engine.settings,"fresh_key_approval_secret","test-only-approval-"+"x"*40)
    monkeypatch.setattr(engine.settings,"fresh_chat_engine_key","test-fresh-work-chat-key")
    accounts=[]
    with engine.SessionLocal() as db:
        for i in (89011,89012):
            row=CustomerAccount(email=f"gateway-{i}@example.test",password_hash="external:test")
            db.add(row);db.flush();aid=row.id
            db.add(ExternalIdentity(account_id=aid,provider="freshcrackers",external_user_id=str(i)))
            ident=FreshKeyIdentity(email=row.email,email_verified=True,engine_account_id=aid)
            db.add(ident);db.flush()
            if i==89011:
                db.add(FreshKeyIdentityBinding(identity_id=ident.id,app_code="ema",external_user_id="123"))
            db.commit()
            manually_verify_account(db,aid)
            accounts.append(aid)
    calls=[]
    def post(path,body):
        calls.append((path,body))
        assert body["external_user_id"]=="123"
        if path.endswith("/account"):
            return {"ok":True,"registered":True}
        if body["operation"]=="tasks.create":
            assert body["approved"] is True
            return {"ok":True,"task":{"id":42}}
        return {"ok":True,"items":[]}
    monkeypatch.setattr(fresh_work,"post_ema",post)
    client=engine.app.test_client()
    headers={"Authorization":"Bearer test-fresh-work-chat-key"}
    def identity(i):
        return {"chat_identity":{"chat_user_id":i,"fresh_user_id":i}}
    first=identity(89011);second=identity(89012)
    listing=client.post("/v1/internal/chat/apps",json=first,headers=headers)
    assert listing.status_code==200
    assert next(x for x in listing.json["apps"] if x["code"]=="ema")["state"]=="active"
    read=dict(first,operation="ema.tasks.list",arguments={})
    assert client.post("/v1/internal/chat/work/read",json=read,headers=headers).status_code==200
    assert client.post("/v1/internal/chat/work/read",json=dict(second,operation="ema.tasks.list"),headers=headers).status_code==403
    args={"organization_id":1,"title":"Test"}
    proposal=dict(first,operation="ema.tasks.create",arguments=args,request_id=str(uuid.uuid4()))
    result=client.post("/v1/internal/chat/work/propose",json=proposal,headers=headers)
    assert result.status_code==200,result.json
    token=result.json["approval_token"]
    assert not any(b.get("approved") for _,b in calls)
    assert client.post("/v1/internal/chat/work/approve",json=dict(second,approval_token=token),headers=headers).status_code==403
    assert client.post("/v1/internal/chat/work/approve",json=dict(first,approval_token=token+"x"),headers=headers).status_code==403
    assert client.post("/v1/internal/chat/work/approve",json=dict(first,approval_token=token),headers=headers).json["task"]["id"]==42


def test_ema_dialogue_proposal_never_executes(monkeypatch):
    from app import fresh_work
    monkeypatch.setattr(fresh_work,"validate_ema_dialogue",lambda *a: "1")
    calls=[]
    def propose(db,account,actor,op,args,rid):
        calls.append(op)
        return dict(request_id=rid,arguments=args,approval_token="signed")
    monkeypatch.setattr(fresh_work,"propose",propose)
    monkeypatch.setattr(fresh_work,"approve",lambda *a: pytest.fail("No implicit approval"))
    out=fresh_work.finish_dialogue(None,"account",1,{},str(uuid.uuid4()),
        {"operation":"ema.tasks.create","arguments":{"organization_id":1,"title":"Test"},"reply":"Done"})
    assert out["work"]["operation"]=="ema.tasks.create"
    assert out["approval_token"]=="signed"
    assert "Zatím nic nezapsáno" in out["output"]
    assert calls==["ema.tasks.create"]


def test_hosted_worker_without_personal_account(monkeypatch):
    from app import fresh_work
    import flask_app as engine
    from flask import g
    monkeypatch.setattr(engine.settings,"fresh_key_work_enabled",True)
    monkeypatch.setattr(engine.settings,"fresh_key_ema_origin","https://hub.freshcrackers.cz")
    monkeypatch.setattr(engine.settings,"fresh_key_approval_secret","test-only-"+"x"*40)
    monkeypatch.setattr(engine.settings,"fresh_chat_engine_key","service-key")
    ctx={"app_code":"ema","external_user_id":"123","host_origin":"https://hub.freshcrackers.cz"}
    calls=[]
    def post(path,body):
        calls.append(body)
        assert body["external_user_id"]=="123"
        return {"ok":True,"registered":True} if path.endswith("/account") else {"ok":True,"task":{"id":42}}
    monkeypatch.setattr(fresh_work,"post_ema",post)
    monkeypatch.setattr(fresh_work,"resolve_ema",lambda *a:pytest.fail("Personal account required"))
    with engine.app.test_request_context(headers={"X-Fresh-Chat-Service":"service-key"}):
        g.connector={"id":"worker-connector"}
        assert engine.hosted_chat_context(ctx)==("ema","123")
        result=fresh_work.finish_dialogue(None,"hosted:worker-connector","123",ctx,str(uuid.uuid4()),
            {"operation":"ema.tasks.create","arguments":{"organization_id":1,"title":"Test"},"reply":""},hosted=True)
        assert not any(b.get("approved") for b in calls)
        with pytest.raises(fresh_work.WorkError):
            fresh_work.approve(None,"hosted:other-connector","123",result["approval_token"],hosted_uid="123")
        with pytest.raises(fresh_work.WorkError):
            fresh_work.approve(None,"hosted:worker-connector","124",result["approval_token"],hosted_uid="124")
        assert fresh_work.approve(None,"hosted:worker-connector","123",result["approval_token"],hosted_uid="123")["task"]["id"]==42
    with engine.app.test_request_context():
        g.connector={"id":"worker-connector"}
        with pytest.raises(fresh_work.WorkError):engine.hosted_chat_context(ctx)
    with engine.app.test_request_context(headers={"X-Fresh-Chat-Service":"service-key"}):
        g.connector=None
        with pytest.raises(fresh_work.WorkError):engine.hosted_chat_context(ctx)


def test_tool_policy_denies_disabled_operation_before_execution(monkeypatch):
    from app import fresh_work
    monkeypatch.setattr(fresh_work,"validate_hosted_ema",lambda ctx:"1")
    monkeypatch.setattr(fresh_work,"read",lambda *a,**kw:pytest.fail("Disabled tool executed"))
    ctx={"enabled_tools":["navigate"]}
    assert fresh_work.dialogue_operations(ctx)=={"answer","navigate"}
    assert "ema.tasks.list" in fresh_work.dialogue_operations({})
    with pytest.raises(fresh_work.WorkError):
        fresh_work.finish_dialogue(None,"hosted:connector","1",ctx,str(uuid.uuid4()),
            {"operation":"ema.tasks.list","arguments":{},"reply":""},hosted=True)
    monkeypatch.setattr(fresh_work.get_settings(),"fresh_key_work_enabled",True)
    monkeypatch.setattr(fresh_work.get_settings(),"fresh_key_approval_secret","test-policy-"+"x"*40)
    proposal=fresh_work.propose(None,"hosted:connector","1","ema.tasks.complete",{"task_id":1},str(uuid.uuid4()),hosted_uid="1")
    monkeypatch.setattr(fresh_work,"post_ema",lambda *a:pytest.fail("Disabled approval executed"))
    with pytest.raises(fresh_work.WorkError):
        fresh_work.approve(None,"hosted:connector","1",proposal["approval_token"],hosted_uid="1",enabled_tools={"answer"})


def test_attach_existing_project_requires_both_accesses(monkeypatch):
    from app import fresh_key as fk
    from types import SimpleNamespace
    class DB:
        def scalar(self,*a):return object()
        def scalars(self,*a):return SimpleNamespace(all=lambda:[])
        def commit(self):pass
    calls=[]
    monkeypatch.setattr(fk,"_require_member",lambda db,identity,pid,manage=False:calls.append(("member",manage)))
    monkeypatch.setattr(fk,"_require_local_access",lambda db,identity,lid:SimpleNamespace(id=lid,app_code="ema",external_project_id="12"))
    monkeypatch.setattr(fk,"create_or_extend_link",lambda db,**kw:calls.append(("attach",kw)) or SimpleNamespace(id="link"))
    assert fk.attach_existing_published_project(DB(),identity_id="owner",project_id="link",app_code="ema",local_project_id="local").id=="link"
    assert calls[0]==("member",True)
    assert calls[1][1]["local_project_ids"]==["local"]
    with pytest.raises(ValueError):
        fk.attach_existing_published_project(DB(),identity_id="owner",project_id="link",app_code="karel",local_project_id="local")
    monkeypatch.setattr(fk,"_require_local_access",lambda *a: (_ for _ in ()).throw(PermissionError("No access")))
    with pytest.raises(PermissionError):
        fk.attach_existing_published_project(DB(),identity_id="owner",project_id="link",app_code="ema",local_project_id="local")


def test_refresh_ema_inventory_uses_bound_actor_and_only_metadata(monkeypatch):
    from app import fresh_key as fk, fresh_work
    from types import SimpleNamespace
    class DB:
        def execute(self,*a):return SimpleNamespace(all=lambda:[])
        def commit(self):pass
    calls=[]
    monkeypatch.setattr(fresh_work,"bound_user",lambda db,aid,app:"12")
    def post(path,body,**kw):
        assert kw=={"metadata_only":True}
        assert body["external_user_id"]=="12"
        assert body["operation"]=="projects.inventory"
        return {"ok":True,"items":[{"id":7,"name":"Project","organization_name":"Company","role":"viewer"}],"total":1,"offset":0}
    monkeypatch.setattr(fresh_work,"post_ema",post)
    monkeypatch.setattr(fk,"sync_local_project",lambda db,**kw:calls.append(kw))
    account=SimpleNamespace(id="payer")
    identity=SimpleNamespace(id="identity",active=True,email_verified=True)
    assert fk.refresh_ema_inventory(DB(),account,identity)==1
    assert calls==[{"identity_id":"identity","app_code":"ema","external_project_id":"7","name":"Project","organization_name":"Company","role":"viewer"}]
    monkeypatch.setattr(fresh_work,"post_ema",lambda *a,**kw:{"items":[],"total":1,"offset":0})
    with pytest.raises(ValueError):fk.refresh_ema_inventory(DB(),account,identity)
    assert len(calls)==1


def test_paused_binding_cannot_resolve_worker(monkeypatch):
    from app import fresh_work
    from types import SimpleNamespace
    class DB:
        def scalars(self,*a):return SimpleNamespace(all=lambda:[SimpleNamespace(external_user_id="12",paused=True)])
    monkeypatch.setattr(fresh_work,"identity_for",lambda *a:SimpleNamespace(id="identity"))
    with pytest.raises(fresh_work.WorkError):fresh_work.bound_user(DB(),"account","ema")


def test_central_link_requires_registered_installation_secret(monkeypatch):
    from app import fresh_key as fk
    import flask_app as engine
    from flask import g
    monkeypatch.setattr(fk.settings,"fresh_key_ema_service_secret","w"*48)
    with engine.app.test_request_context(json={"code":"a"*56,"external_user_id":"1","email":"a@example.test"}):
        g.fresh_key_app_code="ema"
        g.connector={"id":"self-registered-key"}
        assert fk.api_central_link()[1]==403
    with engine.app.test_request_context(headers={"X-Fresh-Work-Service":"w"*48},json={"code":"bad"}):
        g.fresh_key_app_code="ema"
        g.connector={"id":"registered"}
        assert fk.api_central_link()[1]==400


def test_ema_health_requires_installation_secret_and_rejects_chat_key(monkeypatch):
    from app import fresh_key as fk
    import flask_app as engine
    from flask import g
    monkeypatch.setattr(fk.settings,"fresh_key_ema_service_secret","w"*48)
    with engine.app.test_request_context(headers={"X-Fresh-Work-Service":"w"*48}):
        g.fresh_key_app_code="ema";g.fresh_key_auth_kind="engine";g.connector=None
        assert fk.api_ema_health().get_json()["ok"] is True
        g.fresh_key_auth_kind="chat"
        assert fk.api_ema_health()[1]==403
    with engine.app.test_request_context(headers={"X-Fresh-Work-Service":"x"*48}):
        g.fresh_key_app_code="ema";g.fresh_key_auth_kind="engine";g.connector=None
        response,status=fk.api_ema_health()
        assert status==403 and response.get_json()["error_code"]=="service_mismatch"

def test_manifest_errors_include_database_incidents_and_dedicated_failure_sample(monkeypatch):
    from datetime import datetime, timezone, timedelta
    from types import SimpleNamespace
    import json
    from app import internal_operations as ops
    now=datetime.now(timezone.utc)
    stamp=(now-timedelta(minutes=2)).isoformat()
    recent={"time":stamp,"status":"completed"}
    failure={"time":stamp,"status":"failed"}
    incident={"time":stamp,"status":"fk_service_mismatch","operation":"fresh_key_central"}
    payload={"tables":[{"meaning":"job_runs","rows":[recent],"error_rows":[failure],"error_total":1},
                       {"meaning":"incidents","rows":[incident],"error_rows":[incident],"error_total":1}],
             "logs":[]}
    class DB:
        def get(self,*args):return SimpleNamespace(payload_json=json.dumps(payload))
    monkeypatch.setattr(ops,"inventory",lambda *a,**kw:[{"app":"ema","state":"ok"}])
    result=ops.operations(DB(),now,"ema",errors_only=True)["apps"][0]["tables"]
    assert result[0]["rows"]==[failure]
    assert result[1]["rows"]==[incident]
    assert "error_rows" not in result[0]
    assert result[0]["error_coverage"]=="dedicated_sample"
    del payload["tables"][1]["error_rows"]
    result=ops.operations(DB(),now,"ema",errors_only=True)["apps"][0]["tables"]
    assert result[1]["rows"]==[incident] and result[1]["error_coverage"]=="legacy_sample"
