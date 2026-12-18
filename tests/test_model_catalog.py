"""Catalog acceptance without provider keys or paid/live requests."""
import base64
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db import Base
from app.models import RuntimeSetting, ModelRoute, Job, JobAttempt, JobFeedback
from app.cost_models import AttemptCostRecord, ProviderTariffVersion
from app import model_catalog as cat
from app.model_admin import create_route, update_route, route_revision


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False, autoflush=False) as session:
        cat.initialize(session)
        session.commit()
        yield session
    engine.dispose()


def adapter(p="openai"):
    return SimpleNamespace(base_url=cat.OFFICIAL_BASE[p], api_key="private-test-key",
                           version="2023-06-01", available=lambda: True)


def factory(handler):
    return lambda **kwargs: httpx.Client(transport=httpx.MockTransport(handler), **kwargs)


def test_reference_catalog_and_lifecycle():
    reference = cat.reference_catalog("2026-12-17")
    assert set(p for p,m in reference) == set(cat.PROVIDERS)
    assert reference["openai","gpt-6.3-astra"]["output_price"] == 40
    assert reference["openai","gpt-6-astra"]["input_price"] == 10
    assert reference["deepseek","deepseek-v4-pro"]["output_price"] == 3.96
    assert cat.reference_catalog("2027-01-01")["gemini","gemini-3.6-flash"]["output_price"] == 7.5
    assert cat.lifecycle("openai","gpt-5.6-luna")["status"] == "recommendation"
    assert cat.lifecycle("anthropic","claude-opus-4-5","2026-12-17")["status"] == "retiring"
    assert cat.lifecycle("anthropic","claude-opus-4-5","2027-01-22")["status"] == "shutdown"
    assert cat.retired_for_provider("anthropic","claude-sonnet-4-5",adapter("anthropic"))
    assert not cat.retired_for_provider("gemini","gemini-2.5-flash",adapter("gemini"))
    assert not cat.retired_for_provider("anthropic","claude-sonnet-4-5",SimpleNamespace(base_url="https://proxy.invalid"))


def test_gemini_catalog_pagination_key_and_filter():
    seen=[]
    def handler(req):
        seen.append(req)
        assert req.headers["x-goog-api-key"] == "private-test-key"
        assert "private-test-key" not in str(req.url)
        if "pageToken" not in req.url.params:
            return httpx.Response(200,json={"models":[
                {"name":"models/gemini-4-neon","supportedGenerationMethods":["generateContent"]},
                {"name":"models/embedding","supportedGenerationMethods":["embedContent"]}],
                "nextPageToken":"next"})
        return httpx.Response(200,json={"models":[{"name":"models/gemini-4-carbon","supportedGenerationMethods":["generateContent"]}]})
    with factory(handler)() as client:
        ids, complete=cat.fetch_ids("gemini",adapter("gemini"),client)
    assert ids==["gemini-4-carbon","gemini-4-neon"] and complete and len(seen)==2


def test_anthropic_pagination_and_bounded_partial():
    calls=[]
    def handler(req):
        calls.append(req)
        assert req.headers["x-api-key"] == "private-test-key"
        assert req.headers["anthropic-version"] == "2023-06-01"
        return httpx.Response(200,json={"data":[{"id":"claude-" + str(len(calls))}],
                                        "has_more":True,"last_id":str(len(calls))})
    with factory(handler)() as client:
        ids, complete=cat.fetch_ids("anthropic",adapter("anthropic"),client)
    assert len(calls)==3 and len(ids)==3 and not complete


def test_sync_failure_keeps_previous_list_and_does_not_change_routes(db):
    p=cat.reference_catalog()["openai","gpt-6-luna"]
    route=create_route(db,p)
    route.enabled=True
    db.commit()
    assert cat.sync_one(db,{"openai":adapter()},factory(lambda r:httpx.Response(200,json={"data":[{"id":"gpt-6-luna"},{"id":"new-model"}]}))) == "model_catalog:list:openai"
    old=cat.read(db.get(RuntimeSetting,"model_catalog:list:openai"))
    assert old["ids"]==["gpt-6-luna","new-model"]
    row=db.get(RuntimeSetting,"model_catalog:list:openai")
    old["checked"]=(cat.now()-timedelta(days=2)).isoformat()
    cat.save(row,old);db.commit()
    assert cat.sync_one(db,{"openai":adapter()},factory(lambda r:httpx.Response(401))) == "model_catalog:list:openai"
    new=cat.read(db.get(RuntimeSetting,"model_catalog:list:openai"))
    assert new["status"]=="error" and new["ids"]==old["ids"] and new["success"]==old["success"]
    assert route.enabled and route.input_usd_per_million==p["input_price"]
    assert any(x["model_name"]=="new-model" and x["preset"] is None for x in cat.view(db,[route])["candidates"])


def test_source_baseline_change_and_acknowledge(db):
    stamp=cat.now().isoformat()
    for key in cat.keys():
        cat.save(db.get(RuntimeSetting,key),{"checked":stamp})
    key="model_catalog:price:openai"
    cat.save(db.get(RuntimeSetting,key),{})
    db.commit()
    def handler(req):
        assert "authorization" not in req.headers and "x-api-key" not in req.headers
        return httpx.Response(200,text="<html><script>noise</script><main>"+"price "*30+"</main></html>")
    assert cat.sync_one(db,{},factory(handler)) == key
    old=cat.read(db.get(RuntimeSetting,key))
    assert old["status"]=="ok" and old["review"]
    cat.acknowledge_document(db,"openai","price",old["digest"])
    assert not cat.read(db.get(RuntimeSetting,key))["review"]
    old=cat.read(db.get(RuntimeSetting,key));old["checked"]=(cat.now()-timedelta(days=2)).isoformat()
    cat.save(db.get(RuntimeSetting,key),old);db.commit()
    assert cat.sync_one(db,{},factory(lambda r:httpx.Response(200,text="<main>"+"updated "*30+"</main>"))) == key
    new=cat.read(db.get(RuntimeSetting,key))
    assert new["review"] and new["digest"] != old["digest"]
    with pytest.raises(ValueError):
        cat.acknowledge_document(db,"openai","price",old["digest"])


def test_bulk_bounded_sequential_and_revision(db,monkeypatch):
    entries=list(cat.reference_catalog().values())[:5]
    routes=[create_route(db,p) for p in entries];db.commit()
    providers={p:adapter(p) for p in cat.PROVIDERS}
    with pytest.raises(ValueError):
        cat.queue_verifications(db,list(range(cat.LIMIT_BULK+1)),providers)
    db.rollback()
    ids=[r.id for r in routes[:2]]
    cat.queue_verifications(db,ids,providers)
    with pytest.raises(ValueError):
        cat.queue_verifications(db,ids,providers)
    db.rollback()
    called=[]
    def fake(session, model_id, revision, providers):
        called.append(model_id)
        assert route_revision(session.get(ModelRoute,model_id))==revision
        return 200,"OK","job-id"
    monkeypatch.setattr("app.model_admin.verify_route",fake)
    assert cat.run_one_verification(db,providers) and called==ids[:1]
    assert cat.run_one_verification(db,providers) and called==ids
    assert not cat.run_one_verification(db,providers)
    q=cat.read(db.get(RuntimeSetting,cat.QUEUE_KEY))
    assert len(q["results"])==2 and not q["pending"] and "running" not in q
    assert all(not r.enabled for r in routes)


def test_metrics_real_sample_and_unknown_cost(db):
    r=create_route(db,cat.reference_catalog()["openai","gpt-6-luna"])
    db.flush()
    for idx,source in enumerate(["fresh-chat","fresh-chat","admin-model-test"]):
        j=Job(source=source,prompt_hash="x",status="completed",selected_route_code=r.code)
        db.add(j);db.flush()
        a=JobAttempt(job_id=j.id,route_code=r.code,provider=r.provider,model_name=r.model_name,
                     status="success" if idx!=1 else "failed",latency_ms=1000+idx*1000)
        db.add(a);db.flush()
        db.add(AttemptCostRecord(attempt_id=a.id,job_id=j.id,provider=r.provider,model_name=r.model_name,
                                 status="known" if idx!=1 else "unknown",cost_usd=.01 if idx!=1 else None))
        db.add(JobFeedback(job_id=j.id,outcome="accepted" if idx!=1 else "rejected"))
    db.commit()
    m=cat.metrics(db)[r.code]
    assert m["samples"]==2 and m["success"]==1 and m["latency"]==1500
    assert m["cost_samples"]==1 and m["cost"]==pytest.approx(.01)
    assert m["feedback"]==2 and m["accepted"]==1


def test_admin_catalog_import_csrf_and_price_history():
    import os
    if not os.getenv("DATABASE_URL","").startswith("sqlite:"):
        pytest.skip("disposable SQLite only")
    import flask_app as api
    client=api.app.test_client()
    auth={"Authorization":"Basic "+base64.b64encode(f"{api.settings.admin_user}:{api.settings.admin_password}".encode()).decode()}
    url="/admin/models"
    assert client.get(url).status_code==401
    page=client.get(url,headers=auth)
    assert page.status_code==200 and "gpt-6.3-astra" in page.get_data(as_text=True)
    with client.session_transaction() as state: csrf=state["admin_models_csrf"]
    assert client.post(url+"/catalog/import",headers=auth).status_code==403
    with api.SessionLocal() as db:
        initial={r.code:(r.enabled,r.input_usd_per_million,r.output_usd_per_million) for r in db.scalars(select(ModelRoute))}
    assert client.post(url+"/catalog/import",headers=auth,data={"csrf":csrf}).status_code==303
    assert client.post(url+"/catalog/import",headers=auth,data={"csrf":csrf}).status_code==303
    with api.SessionLocal() as db:
        rows=db.scalars(select(ModelRoute)).all()
        assert len({(r.provider,r.model_name) for r in rows})==len(rows)
        assert all((r.enabled,r.input_usd_per_million,r.output_usd_per_million)==initial[r.code] for r in rows if r.code in initial)
        assert all(not r.enabled and r.verification_state=="pending" for r in rows if r.code not in initial)
        row=next(r for r in rows if r.model_name=="gpt-6.3-astra")
        assert any(t.price_source.startswith("catalog_reference_") for t in db.scalars(select(ProviderTariffVersion).where(ProviderTariffVersion.model_name==row.model_name)))
        update_route(db,row,dict(revision=route_revision(row),input_price=9,output_price=40))
        db.commit()
        db.refresh(row)
        id,revision=row.id,route_revision(row)
    assert client.post(f"{url}/{id}/reference-price",headers=auth,data={"csrf":csrf,"revision":revision,"price":"8/40"}).status_code==303
    with api.SessionLocal() as db:
        assert db.get(ModelRoute,id).input_usd_per_million==8
        assert len(db.scalars(select(ProviderTariffVersion).where(ProviderTariffVersion.model_name=="gpt-6.3-astra")).all())>=2
    assert client.post(url+"/catalog/verify",headers=auth,data={"csrf":csrf}).status_code==422
    assert client.post(url+"/catalog/refresh",headers=auth,data={"csrf":csrf}).status_code==303
    assert client.get(url,headers=auth).status_code==200


def test_admin_reviewed_lifecycle_and_cancel(db):
    route=create_route(db,cat.reference_catalog()["openai","gpt-6-luna"])
    db.commit()
    with pytest.raises(ValueError):
        cat.set_lifecycle_override(db,route,"shutdown","","gpt-6.1-terra")
    db.rollback()
    cat.set_lifecycle_override(db,route,"shutdown","2020-01-01","gpt-6.1-terra")
    assert cat.lifecycle("openai","gpt-6-luna",db=db)["manual"]
    assert cat.retired_for_provider("openai","gpt-6-luna",adapter(),db=db)
    assert not cat.retired_for_provider("openai","gpt-6-luna",SimpleNamespace(base_url="https://proxy.invalid"),db=db)
    cat.set_lifecycle_override(db,route,"clear","","")
    assert not cat.retired_for_provider("openai","gpt-6-luna",adapter(),db=db)
    cat.queue_verifications(db,[route.id],{"openai":adapter()})
    assert cat.cancel_pending(db)==1
    assert not cat.run_one_verification(db,{"openai":adapter()})


def test_actual_queued_verification_does_not_activate(monkeypatch):
    import os
    if not os.getenv("DATABASE_URL","").startswith("sqlite:"):
        pytest.skip("disposable SQLite only")
    import flask_app as api
    from app.router import ranked_candidates
    calls=[]
    class Fake:
        base_url="https://api.openai.com/v1"
        def available(self): return True
        def generate(self, model, prompt, context, max_tokens):
            calls.append(model)
            return SimpleNamespace(text="OK",input_tokens=100,output_tokens=25)
    providers={"openai":Fake()}
    monkeypatch.setattr("app.router.build_providers",lambda:providers)
    monkeypatch.setattr("app.engine.build_providers",lambda:providers)
    with api.SessionLocal() as db:
        form=dict(provider="openai",model_name="catalog-acceptance-probe",
                  quality=3,input_price=.1,output_price=.5,capabilities="text,general,chat")
        row=create_route(db,form);db.commit()
        cat.queue_verifications(db,[row.id],providers)
        assert not calls
        assert cat.run_one_verification(db,providers) and calls==[row.model_name]
        db.refresh(row)
        assert row.verification_state=="passed" and not row.enabled
        assert not cat.run_one_verification(db,providers)
        # Explicit date is respected even when a route is forced.
        cat.set_lifecycle_override(db,row,"shutdown","2020-01-01","gpt-6-luna")
        _,trace=ranked_candidates(db,"chat","auto","Ahoj",1200,None,force_route_code=row.code)
        assert "provider_model_retired" in next(x for x in trace if x["code"]==row.code)["exclusions"]


def test_maintenance_stages_known_available_and_archives_retired(db):
    providers={p:adapter(p) for p in cat.PROVIDERS}
    old=create_route(db,dict(provider="anthropic",model_name="claude-sonnet-4-5",quality=5,
                              input_price=3,output_price=15,capabilities="text,general,chat"))
    old.enabled=True
    db.commit()
    state=db.get(RuntimeSetting,"model_catalog:list:openai")
    cat.save(state,dict(status="ok",success=cat.now().isoformat(),ids=["gpt-6-luna","gpt-6.2-sol","unpriced-model"]))
    db.commit()
    result=cat.maintain_registry(db,providers)
    assert result=={"archived":1,"staged":2}
    db.refresh(old)
    assert old.archived_at is not None and not old.enabled
    assert old.input_usd_per_million==3 and old.output_usd_per_million==15
    staged=db.scalars(select(ModelRoute).where(ModelRoute.provider=="openai")).all()
    assert {r.model_name for r in staged}=={"gpt-6-luna","gpt-6.2-sol"}
    assert all(not r.enabled and r.verification_state=="pending" for r in staged)
    assert cat.maintain_registry(db,providers)=={"archived":0,"staged":0}
    assert db.get(ModelRoute,old.id) is not None
    # Custom endpoints are not retired or auto-priced based on official lists.
    db.get(RuntimeSetting,"model_catalog:list:anthropic").value='{"status":"error"}'
    db.commit()
    assert cat.maintain_registry(db,providers)=={"archived":0,"staged":0}


def test_archive_restore_and_no_reimport(db,monkeypatch):
    from app.model_admin import model_action
    from app.router import ranked_candidates
    providers={"openai":adapter()}
    monkeypatch.setattr("app.router.build_providers",lambda:providers)
    row=create_route(db,cat.reference_catalog()["openai","gpt-6-luna"])
    row.enabled=True
    row.verification_state="passed"
    db.commit();db.refresh(row)
    model_action(db,row,"archive",route_revision(row),providers);db.commit();db.refresh(row)
    assert row.archived_at and not row.enabled and row.verification_state=="pending"
    with pytest.raises(ValueError):
        model_action(db,row,"enable",route_revision(row),providers)
    db.rollback()
    _,trace=ranked_candidates(db,"chat","auto","Ahoj",1200,None,force_route_code=row.code,allow_disabled_test=True)
    assert "route_archived" in next(x for x in trace if x["code"]==row.code)["exclusions"]
    with pytest.raises(ValueError):
        cat.stage_reference(db,"openai","gpt-6-luna","0.1/0.5",providers)
    db.rollback()
    model_action(db,row,"restore",route_revision(row),providers);db.commit();db.refresh(row)
    assert not row.archived_at and not row.enabled and row.verification_state=="pending"


def test_more_than_four_active_and_batch_can_activate(db,monkeypatch):
    from app.router import ranked_candidates
    providers={"openai":adapter()}
    monkeypatch.setattr("app.router.build_providers",lambda:providers)
    rows=[]
    for i in range(7):
        r=create_route(db,dict(provider="openai",model_name=f"model-test-{i}",quality=4,
                                  input_price=.1,output_price=.5,capabilities="text,general,chat"))
        r.enabled=True;r.verification_state="passed";rows.append(r)
    db.commit()
    ranked,_=ranked_candidates(db,"chat","auto","Ahoj",1200,None)
    assert len(ranked)==7
    for r in rows:r.enabled=False;r.verification_state="pending"
    db.commit()
    cat.queue_verifications(db,[r.id for r in rows],providers,activate_on_success=True)
    called=[]
    def fake(session, model_id, revision, providers, *, activate_on_success=False):
        assert activate_on_success
        called.append(model_id)
        return 200,"OK","job-id"
    monkeypatch.setattr("app.model_admin.verify_route",fake)
    assert cat.run_one_verification(db,providers)
    assert len(called)==1
    assert len(cat.read(db.get(RuntimeSetting,cat.QUEUE_KEY))["pending"])==6


def test_one_click_activation_and_failure_flask(monkeypatch):
    import os
    if not os.getenv("DATABASE_URL","").startswith("sqlite:"):
        pytest.skip("disposable SQLite only")
    import flask_app as api
    calls=[]
    class Fake:
        base_url="https://api.openai.com/v1"
        def available(self):return True
        def generate(self,model,prompt,context,max_tokens):
            calls.append(model)
            return SimpleNamespace(text="OK" if model!="one-click-bad" else "not OK",input_tokens=5,output_tokens=2)
    providers={"openai":Fake()}
    for path in ("flask_app.build_providers","app.router.build_providers","app.engine.build_providers"):
        monkeypatch.setattr(path,lambda:providers)
    client=api.app.test_client()
    auth={"Authorization":"Basic "+base64.b64encode(f"{api.settings.admin_user}:{api.settings.admin_password}".encode()).decode()}
    page=client.get("/admin/models",headers=auth)
    assert page.status_code==200 and "Počet aktivních modelů není omezen" in page.get_data(as_text=True)
    with client.session_transaction() as state: csrf=state["admin_models_csrf"]
    with api.SessionLocal() as db:
        row=db.scalar(select(ModelRoute).where(ModelRoute.model_name=="gpt-6-luna"))
        if row is None:
            row=create_route(db,cat.reference_catalog()["openai","gpt-6-luna"])
        row.enabled=False;row.archived_at=None;row.verification_state="pending";db.commit();db.refresh(row)
        id,rev=row.id,route_revision(row)
    assert client.post(f"/admin/models/{id}/verify",headers=auth,data={"csrf":csrf,"revision":rev,"activate":"on"}).status_code==422
    assert not calls
    assert client.post(f"/admin/models/{id}/verify",headers=auth,data={"csrf":csrf,"revision":rev,"activate":"on","confirm":"on"}).status_code==303
    with api.SessionLocal() as db:
        row=db.get(ModelRoute,id);assert row.enabled and row.verification_state=="passed"
        rev=route_revision(row)
    assert calls==["gpt-6-luna"]
    assert client.post(f"/admin/models/{id}/action",headers=auth,data={"csrf":csrf,"revision":rev,"action":"archive"}).status_code==303
    with api.SessionLocal() as db:
        row=db.get(ModelRoute,id);assert row.archived_at is not None and not row.enabled
        bad=create_route(db,dict(provider="openai",model_name="one-click-bad",quality=3,
                                    input_price=.1,output_price=.5,capabilities="text,general,chat"))
        db.commit();db.refresh(bad);bid,brev=bad.id,route_revision(bad)
    assert client.post(f"/admin/models/{bid}/verify",headers=auth,data={"csrf":csrf,"revision":brev,"activate":"on","confirm":"on"}).status_code==303
    with api.SessionLocal() as db:
        bad=db.get(ModelRoute,bid);assert not bad.enabled and bad.verification_state=="failed"
    assert calls==["gpt-6-luna","one-click-bad"]


def test_direct_candidate_stage_and_queued_activation(monkeypatch):
    import os
    if not os.getenv("DATABASE_URL","").startswith("sqlite:"):
        pytest.skip("disposable SQLite only")
    import flask_app as api
    original=cat.reference_catalog()
    preset=dict(original["openai","gpt-6-luna"],model_name="one-click-new",label="New test")
    original["openai","one-click-new"]=preset
    monkeypatch.setattr(cat,"reference_catalog",lambda *a,**k:original)
    called=[]
    class Fake:
        base_url="https://api.openai.com/v1"
        def available(self):return True
        def generate(self,model,prompt,context,max_tokens):
            called.append(model)
            return SimpleNamespace(text="OK",input_tokens=5,output_tokens=2)
    providers={"openai":Fake()}
    for path in ("flask_app.build_providers","app.router.build_providers","app.engine.build_providers"):
        monkeypatch.setattr(path,lambda:providers)
    client=api.app.test_client()
    auth={"Authorization":"Basic "+base64.b64encode(f"{api.settings.admin_user}:{api.settings.admin_password}".encode()).decode()}
    assert client.get("/admin/models",headers=auth).status_code==200
    with client.session_transaction() as state: csrf=state["admin_models_csrf"]
    form={"csrf":csrf,"provider":"openai","model":"one-click-new","price":"0.1/0.5","confirm":"on"}
    assert client.post("/admin/models/catalog/activate",headers=auth,data=dict(form,price="0/0")).status_code==422
    assert not called
    assert client.post("/admin/models/catalog/activate",headers=auth,data=form).status_code==303
    with api.SessionLocal() as db:
        row=db.scalar(select(ModelRoute).where(ModelRoute.model_name=="one-click-new"))
        assert row and row.enabled and row.verification_state=="passed"
        r=create_route(db,dict(provider="openai",model_name="one-click-queued",quality=3,
                                  input_price=.1,output_price=.5,capabilities="text,general,chat"))
        db.commit()
        cat.queue_verifications(db,[r.id],providers,activate_on_success=True)
        assert cat.run_one_verification(db,providers)
        db.refresh(r)
        assert r.enabled and r.verification_state=="passed"
    assert called==["one-click-new","one-click-queued"]
