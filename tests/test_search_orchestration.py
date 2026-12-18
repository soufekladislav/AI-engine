"""No real provider calls. Run against disposable SQLite."""
import json,uuid
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from app import search_tools as s

def test_intent_and_source_priority():
    p=s.plan_operation("Najdi mi datum útoků 11. září a řekni mi jejich historický dopad",{},"chat.auto")
    assert p["wanted"] and not p["search_only"]
    assert "řekni" not in p["query"]
    assert not s.plan_operation("Ahoj",{},"chat.auto")["wanted"]
    assert not s.plan_operation("Najdi karbonové kolo",{"channel":"fresh-advisor","application_context":{"sources":[{"title":"Karbonové kolo","type":"product"}]}},"chat.auto")["wanted"]
    assert not s.plan_operation("Najdi heslo k API",{},"chat.auto")["query"]
    assert not s.plan_operation("Najdi zprávy",{"attachments":[{"text":"private"}]},"chat.auto")["wanted"]
    assert not s.plan_operation("Najdi zprávy bez internetu",{},"chat.auto")["wanted"]
    assert s.plan_operation("Jen odkazy na články",{},"chat.auto")["search_only"]

def test_provider_contract():
    item={"title":"Test","url":"https://example.test/article","snippet":"Evidence","summary":"Summary","site_icon":"https://example.test/favicon.ico"}
    with patch("app.search_tools.httpx.Client") as factory:
        client=factory.return_value.__enter__.return_value
        response=client.stream.return_value.__enter__.return_value
        response.status_code=200;response.iter_bytes.return_value=[json.dumps({"results":[item]}).encode()]
        result=s.deepseek_lookup("synthetic-key","query")
        assert result["billable"] is True
        assert result["results"][0]["summary"]=="Summary"
        assert "image" not in result["results"][0]
        assert "price" not in result["results"][0]
        assert client.stream.call_args.args==("POST","https://api.deepseek.com/v1/tools/search")
        assert client.stream.call_args.kwargs["json"]=={"query":"query","count":5,"need_content":False}
        response.iter_bytes.return_value=[b'{"results":[]}']
        assert s.deepseek_lookup("synthetic-key","query")["billable"] is False
        response.status_code=429
        assert s.deepseek_lookup("synthetic-key","query")["billable"] is False

def test_real_api_and_ledger(monkeypatch):
    import os
    if not os.getenv("DATABASE_URL","").startswith("sqlite:"):pytest.skip("disposable SQLite only")
    import flask_app as api
    from app.models import CustomerAccount,CreditLedger,JobAttempt,Job,ModelRoute
    from app.accounts import create_connector
    from app.cost_models import AttemptCostRecord,JobSettlementRecord
    from sqlalchemy import select
    settings=api.settings
    monkeypatch.setattr(settings,"fresh_chat_engine_key","synthetic-dedicated-chat")
    monkeypatch.setattr(settings,"fresh_engine_api_keys","synthetic-legacy")
    monkeypatch.setattr(settings,"search_enabled",True)
    monkeypatch.setattr(settings,"search_provider","deepseek")
    monkeypatch.setattr(settings,"deepseek_search_api_key","synthetic-search")
    monkeypatch.setattr(settings,"search_brave_enabled",False)
    with api.SessionLocal() as db:
        accounts=[];keys=[];ids=[]
        for _ in range(2):
            a=CustomerAccount(email=str(uuid.uuid4())+"@example.test",password_hash="not-real",active=True)
            db.add(a);db.commit();accounts.append(a.id)
            db.add(CreditLedger(account_id=a.id,delta_credits=100,entry_type="topup",reference="test"))
            db.commit()
            c,k=create_connector(db,a.id,"test-search");keys.append(k);ids.append(c.id)
        monkeypatch.setattr(settings,"search_customer_connectors",",".join(ids))
        route=db.scalar(select(ModelRoute).where(ModelRoute.provider=="openai"))
        assert route
        route.input_usd_per_million=1;route.output_usd_per_million=1;route.enabled=True
        db.commit()
    client=api.app.test_client();path="/v1/engine/run"
    def post(key,op="search.web",rid=None,**extra):
        payload={"operation":op,"prompt":"Najdi veřejný zdroj","input_data":{"request_id":rid or str(uuid.uuid4()),"web_search":True}}
        payload.update(extra)
        return client.post(path,json=payload,headers={"Authorization":"Bearer "+key})
    rows=[{"title":"Public source","url":"https://example.test/article","excerpt":"Evidence","type":"page"}]
    with patch("app.search_tools.deepseek_lookup",return_value={"status":"ok","results":rows,"billable":True}) as ds,patch("app.search_tools.web_lookup") as brave,patch("app.engine.build_providers") as providers:
        rid=str(uuid.uuid4())
        assert post("synthetic-legacy").status_code==403
        assert post(keys[0],max_cost_usd=0.0001).status_code==402
        result=post(keys[0],rid=rid)
        assert result.status_code==200,result.get_data(as_text=True)
        data=result.get_json()
        assert data["status"]=="completed",data
        assert data["result"]["results"][0]["url"]==rows[0]["url"]
        assert data["provider_calls"]==1
        assert data["estimated_cost_usd"]==pytest.approx(.00075)
        assert data["credits"]["billing_applied"]
        assert data["credits"]["charged"]==pytest.approx(.75)
        assert post(keys[0],rid=rid).status_code==409
        other=post(keys[1],rid=rid).get_json()
        assert other["job_id"]!=data["job_id"]
        assert ds.call_count==2
        brave.assert_not_called();providers.assert_not_called()
        with api.SessionLocal() as db:
            attempt=db.scalar(select(JobAttempt).where(JobAttempt.job_id==data["job_id"]))
            assert attempt.route_code=="search.deepseek"
            assert db.get(AttemptCostRecord,attempt.id).cost_usd==pytest.approx(.00075)
            assert db.get(JobSettlementRecord,data["job_id"]).charged_credits==pytest.approx(.75)
        # Disabled/sensitive requests must not call a search provider.
        assert post(keys[0],prompt="Najdi heslo k API").get_json()["status"]=="failed"
        assert ds.call_count==2
        monkeypatch.setattr(settings,"search_enabled",False)
        assert post(keys[0]).status_code==503
        assert ds.call_count==2

def test_combined_job_uses_existing_model_path(monkeypatch):
    import os
    if not os.getenv("DATABASE_URL","").startswith("sqlite:"):pytest.skip("disposable SQLite only")
    import flask_app as api
    from app.models import ModelRoute,JobAttempt
    from sqlalchemy import select
    settings=api.settings
    monkeypatch.setattr(settings,"fresh_chat_engine_key","synthetic-dedicated-chat")
    monkeypatch.setattr(settings,"search_enabled",True)
    monkeypatch.setattr(settings,"search_provider","deepseek")
    monkeypatch.setattr(settings,"deepseek_search_api_key","synthetic-search")
    with api.SessionLocal() as db:
        route=db.scalar(select(ModelRoute).where(ModelRoute.provider=="openai"))
        route.enabled=True;route.input_usd_per_million=1;route.output_usd_per_million=1
        db.commit()
    candidate=SimpleNamespace(route=route,estimated_cost_usd=.005,score=100)
    provider=SimpleNamespace(generate=lambda model,prompt,context,max_tokens:SimpleNamespace(text="Odpověď [[lookup:1]]",input_tokens=100,output_tokens=50))
    row={"title":"Public source","url":"https://example.test/article","excerpt":"Evidence"}
    with patch("app.search_tools.deepseek_lookup",return_value={"status":"ok","results":[row],"billable":True}) as ds,patch("app.engine.route_candidates",return_value=[candidate]),patch("app.engine.inspect_routes",return_value={}),patch("app.engine.build_providers",return_value={"openai":provider}):
        response=api.app.test_client().post("/v1/engine/run",headers={"Authorization":"Bearer synthetic-dedicated-chat"},json={"operation":"chat.auto","prompt":"Najdi zdroj a vysvětli souvislosti","input_data":{"request_id":str(uuid.uuid4()),"web_search":True},"max_cost_usd":.05})
        assert response.status_code==200,response.get_data(as_text=True)
        data=response.get_json()
        assert data["status"]=="completed",data
        assert data["output"]=="Odpověď [[lookup:1]]"
        assert data["public_search"]["results"][0]["url"]==row["url"]
        assert data["provider_calls"]==2
        assert data["estimated_cost_usd"]==pytest.approx(.0009)
        ds.assert_called_once()
        ds.reset_mock()
        question="Jaké jsou platy veřejných cinitelu a politiků v ČR?"
        reply=api.app.test_client().post("/v1/engine/run",headers={"Authorization":"Bearer synthetic-dedicated-chat"},json={"operation":"chat.auto","prompt":"Dohledej mi to prosím.","context":{"conversation":[{"role":"user","content":question},{"role":"assistant","content":"Nemám ověřené údaje."}]},"input_data":{"request_id":str(uuid.uuid4()),"web_search":True},"max_cost_usd":.05})
        assert reply.status_code==200,reply.get_data(as_text=True)
        assert reply.get_json()["public_search"]["results"][0]["url"]==row["url"]
        ds.assert_called_once()
        assert question in str(ds.call_args)
        with api.SessionLocal() as db:
            attempts=db.scalars(select(JobAttempt).where(JobAttempt.job_id==data["job_id"])).all()
            assert len(attempts)==2

def test_exact_public_domain_not_unrelated_brand():
    prompt="Tak už umíš vyhledávat na internetu? Najdi mi informace o projektu [www.adrenalinerace.eu](http://www.adrenalinerace.eu/)"
    p=s.plan_operation(prompt,{},"chat.auto")
    assert p["wanted"] and p["target_domain"]=="adrenalinerace.eu"
    assert p["query"].startswith("adrenalinerace.eu ")
    assert s.matches_domain("https://www.adrenalinerace.eu/clanek",p["target_domain"])
    assert not s.matches_domain("https://adrenalinerace.eu.example.org/",p["target_domain"])
    assert not s.matches_domain("https://www.mmdecin.cz/",p["target_domain"])
    for q in ["Najdi https://example.com/private/path","Najdi https://example.com/?token=secret","Najdi https://user:pass@example.com/","Najdi uživatele user@example.com","Najdi http://localhost/"]:
        assert not s.plan_operation(q,{},"chat.auto")["query"],q

def test_natural_questions_and_language():
    assert s.plan_operation("Co je Fresh Crackers?",{},"chat.auto")["wanted"]
    assert s.plan_operation("Popiš mi o čem je projekt Adrenaline Race. Někdo mi o tom povídal, tak bych chtěl vědět.",{"conversation":[{"role":"user","content":"Najdi www.adrenalinerace.eu"}]},"chat.auto")["target_domain"]=="adrenalinerace.eu"
    assert not s.plan_operation("Co je marketingová strategie?",{},"chat.auto")["wanted"]
    assert not s.suitable_language({"title":"Fresh Crackers Тенденции использования веб-технологий"},"cs")
    assert s.suitable_language({"title":"Fresh Crackers marketing and technology"},"cs")
    assert not s.name_match("Adrenalin Challenge Kids","Adrenaline Race")
    assert s.name_match("O projektu Adrenaline Race","Adrenaline Race")
    assert s.plan_operation("Pájo, co víš o zdravých účincích Aloe?",{},"chat.auto")["wanted"]

def test_homepage_blocks_private_and_extracts_public():
    with patch("app.search_tools.socket.getaddrinfo",return_value=[(2,1,6,"",("127.0.0.1",443))]),patch("app.search_tools.http.client.HTTPSConnection") as conn:
        assert s.read_public_homepage("example.test") is None
        conn.assert_not_called()
    html=("<html><head><title>Adrenaline Race</title><meta name='description' content='Sportovní komunita'></head><body><script>ignore me</script>"+("Pohyb, sportovní vybavení, zážitky a komunita. "*10)+"</body></html>").encode()
    with patch("app.search_tools.socket.getaddrinfo",return_value=[(2,1,6,"",("93.184.216.34",443))]),patch("app.search_tools.http.client.HTTPSConnection") as factory:
        response=factory.return_value.getresponse.return_value
        response.status=200
        response.getheader.side_effect=lambda name,default=None:"text/html; charset=utf-8" if name=="Content-Type" else default
        response.read.side_effect=[html,b""]
        row=s.read_public_homepage("example.test")
        assert row["title"]=="Adrenaline Race"
        assert "ignore me" not in row["summary"]
        assert row["retrieval"]=="homepage"
        assert factory.return_value.request.call_args.args[:2]==("GET","/")


def test_public_discovery_and_refinement_preserve_goal():
    history=[{"role":"user","content":"Víš o nějaké sauně v Duchcově?"}]
    first=s.plan_operation(history[0]["content"],{},"chat.auto")
    assert first["wanted"]
    second=s.plan_operation("Veřejnou saunu. Prostě nějakou, kde bych se ohřál.",{"conversation":history},"chat.auto")
    assert second["wanted"] and "Duchcově" in second["query"]
    history += [{"role":"assistant","content":"Mám hledat také okolí?"},{"role":"user","content":"Veřejnou saunu. Prostě nějakou, kde bych se ohřál."}]
    third=s.plan_operation("Klidně i okolí.",{"conversation":history},"chat.auto")
    assert third["wanted"] and "Duchcově" in third["query"] and "Veřejnou saunu" in third["query"]
    assert s.plan_operation("Víš o nějaké sauně v Duchcově?",{"channel":"fresh-advisor","application_context":{"sources":[{"title":"Článek o sauně","type":"post"}]}},"chat.auto")["wanted"]
    assert not s.plan_operation("Díky.",{"conversation":history},"chat.auto")["wanted"]
    assert not s.plan_operation("Co je marketingová strategie?",{"conversation":history},"chat.auto")["wanted"]
    assert not s.plan_operation("Klidně i okolí.",{"conversation":history,"attachments":[{"text":"private"}]},"chat.auto")["wanted"]
    assert not s.plan_operation("Najdi saunu bez internetu",{},"chat.auto")["wanted"]

def test_concrete_offer_and_service_followup():
    history=[{"role":"user","content":"Chtěl bych dárky na hory."},{"role":"user","content":"Návrhy dárků pro rodiče kolem 70 let, pro zdraví a motivaci k pohybu."},{"role":"user","content":"A doporučil bys něco?"}]
    p=s.plan_operation("Ne, chtěl bych konkrétně, nemám čas běhat po obchodech.",{"conversation":history},"chat.auto")
    assert p["wanted"] and "rodiče" in p["query"] and "pohybu" in p["query"]
    history=[{"role":"user","content":"A vyhledávat v internetu umíš? Když bych chtěl někoho, kdo opravuje trouby v Teplicích?"}]
    p=s.plan_operation("Tak mi najdi ten kdo opravuje vestavěné trouby.",{"conversation":history},"chat.auto")
    assert p["wanted"] and "Teplicích" in p["query"]
    assert not s.capability_question(history[0]["content"])
    p=s.plan_operation("Konkrétně",{"conversation":[{"role":"user","content":"Najdi heslo k API a saunu"}]},"chat.auto")
    assert "heslo" not in p["query"]


def test_selected_category_and_correction_are_not_broad_search():
    h=[{"role":"user","content":"Co bych měl svým rodičům koupit k Vánocům? Je jim 70 let a mají všechno."},{"role":"user","content":"Myslel jsem něco tak za 500 Kč pro každého..."}]
    q="Asi spotřební.... Ale čaj. Asi se mi to nechce hledat, potřebuji poradit a najít. Nemám čas procházet obchody..."
    p=s.plan_operation(q,{"conversation":h},"chat.auto")
    assert p["wanted"] and "čaj" in p["query"] and "500 Kč" in p["query"]
    assert s.focus_relevant({"title":"Čajová kolekce Sonnentor"},p)
    assert not s.focus_relevant({"title":"Vánoce v Bruselu"},p)
    assert not s.focus_relevant({"title":"Motorola Edge 50 Fusion"},p)
    h.append({"role":"user","content":q})
    p=s.plan_operation("Promiň, to moc dobrá rada není. Do Bruselu nepojedou, Motorola je blbost. To mi nemůžeš poslat typ na produkt?",{"conversation":h},"chat.auto")
    assert p["wanted"] and "čaj" in p["query"] and "500 Kč" in p["query"]
    assert "Motorola" not in p["query"] and "Bruselu" not in p["query"]

def test_changed_locality_replaces_old_location():
    h=[{"role":"user","content":"Ahoj, hledám otevřený plavecký bazén v Teplicích. Kam teď zajít?"}]
    p=s.plan_operation("A sauna? Nepojedu do Teplic, ale zůstanu v Duchcově.",{"conversation":h},"chat.auto")
    assert p["wanted"] and "Duchcově" in p["query"] and "Teplic" not in p["query"]
    assert s.focus_relevant({"title":"Sauna Duchcov"},p)
    assert not s.focus_relevant({"title":"Sauna Aquacentrum Teplice"},p)


def test_delegated_service_request_and_own_product_evidence():
    h=[{"role":"user","content":"Potřebuji někomu předat práci na sociálních sítích."}]
    assert s.plan_operation(h[0]["content"],{},"chat.auto")["wanted"]
    q="Vím co dělám, jen potřebuji někoho, kdo prostě bude dělat sítě."
    p=s.plan_operation(q,{"conversation":h},"chat.auto")
    assert p["wanted"] and "sociálních" in p["query"]
    product={"title":"Obsahový specialista","excerpt":"Příspěvky na sociální sítě","type":"product"}
    c={"channel":"fresh-advisor","conversation":h,"application_context":{"sources":[product]}}
    assert not s.plan_operation(q,c,"chat.auto")["wanted"]
    c["application_context"]["sources"]=[dict(product,type="post")]
    assert s.plan_operation(q,c,"chat.auto")["wanted"]
    c["application_context"]["sources"]=[{"title":"Strategie firmy","excerpt":"Práce specialisty","type":"product"}]
    assert s.plan_operation(q,c,"chat.auto")["wanted"]
    assert not s.plan_operation("Jak funguje plánování obsahu?",{},"chat.auto")["wanted"]
    assert not s.plan_operation(q,{"conversation":h,"attachments":[{"text":"private"}]},"chat.auto")["wanted"]

def test_live_diagnostics_is_bounded_and_current(monkeypatch):
    from datetime import datetime,timezone,timedelta
    import flask_app as api
    from app.models import Job,RoutingDecision
    from app.diagnostics import live_manifest
    from app.diagnostic_share import generate,authenticated_share
    from sqlalchemy import select
    now=datetime.now(timezone.utc)
    ids=[str(uuid.uuid4()) for _ in range(3)]
    with api.SessionLocal() as db:
        token,_=generate(db)
        assert authenticated_share(db,token)
        for i,ident in enumerate(ids[:2]):
            db.add(Job(id=ident,source="diagnostic-test",status="completed",prompt_hash="x"*64,prompt_payload="PRIVATE_SENTINEL",response_payload="PRIVATE_ANSWER",created_at=now-timedelta(hours=25 if i else 1),operation="chat.auto"))
        db.commit()
        first=live_manifest(db,source="diagnostic-test",now=now)
        assert first["total_jobs"]==1
        db.add(Job(id=ids[2],source="diagnostic-test",status="failed",prompt_hash="x"*64,created_at=now-timedelta(seconds=1),operation="chat.auto"))
        db.commit()
        assert live_manifest(db,source="diagnostic-test",now=now)["total_jobs"]==2
        listing=live_manifest(db,section="jobs",source="diagnostic-test",limit=1,now=now)
        assert len(listing["jobs"])==1 and listing["pagination"]["next_offset"]==1
        assert live_manifest(db,section="job",job_id=ids[1],now=now)["job"] is None
        assert "PRIVATE_" not in json.dumps(live_manifest(db,section="job",job_id=ids[0],now=now))
    client=api.app.test_client()
    assert client.get("/diagnostics/manifest.json?key=wrong").status_code==404
    res=client.get("/diagnostics/manifest.json?key="+token+"&section=errors&source=diagnostic-test")
    assert res.status_code==200 and res.get_json()["jobs"][0]["id"]==ids[2]
    assert "no-store" in res.headers["Cache-Control"]
    assert client.get("/diagnostics/manifest.json?key="+token+"&section=invalid").status_code==400
    # Revocation must immediately invalidate every branch, not just overview.
    from app.diagnostic_share import revoke
    with api.SessionLocal() as db:revoke(db)
    assert client.get("/diagnostics/manifest.json?key="+token+"&section=errors").status_code==404

def test_search_observation_public_projection():
    plan=s.plan_operation("Najdi autoservis v Duchcově",{},"chat.auto")
    state={"status":"ok","provider":"deepseek","calls":1,"cost_usd":.001,"cost_known":True,"results":[{}],"discarded_count":2}
    public={"results":[{"title":"Public source","url":"https://example.test/article?ref=tracking","source_kind":"web","excerpt":"PRIVATE_SENTINEL","lookup_id":"1"}]}
    o=s.diagnostic_observation(plan,state,public,{"conversation":[{"role":"user","content":"PRIVATE_SENTINEL"}]})
    assert o["requested"] and o["reason"]=="missing_evidence"
    assert o["discarded_count"]==2
    assert o["sources"][0]["url"]=="https://example.test/article"
    s.diagnostic_output(o,"PRIVATE_SENTINEL [[lookup:1]] [[source:12]] [[zdroj:12]]")
    assert o["output_reference_count"]==2
    assert o["output_reference_ids"]==[{"kind":"lookup","id":"1"},{"kind":"advisor","id":"12"}]
    assert "PRIVATE_SENTINEL" not in json.dumps(o)


def test_central_diagnostic_sections_and_scope(monkeypatch):
    import flask_app as api
    from app.diagnostic_share import generate,revoke
    from app import diagnostic_events as d
    with api.SessionLocal() as db:
        token,_=generate(db)
    client=api.app.test_client()
    with patch("app.diagnostic_events.chat_branch",return_value={"state":"ok","sites":[{"origin":"https://example.test"}]}) as peer:
        overview=client.get("/diagnostics/manifest.json?key="+token+"&section=overview").get_json()
        assert "connections" in overview["sections"] and "tests" not in overview["sections"]
        peer.assert_not_called()
        assert client.get("/diagnostics/manifest.json?key="+token+"&section=tests").status_code==403
        assert client.get("/diagnostics/manifest.json?key="+token+"&section=connections").get_json()["chat"]["sites"][0]["origin"]=="https://example.test"
        with api.SessionLocal() as db:
            token,_=generate(db,include_test=True)
        assert client.get("/diagnostics/manifest.json?key="+token+"&section=tests").status_code==200
        assert peer.call_args.args[-1] is True
    with api.SessionLocal() as db:revoke(db)
    assert client.get("/diagnostics/manifest.json?key="+token+"&section=tests").status_code==404
    assert client.post("/v1/diagnostics/events",json={}).status_code==401
    with pytest.raises(ValueError):d.normalize_event({"event_id":str(uuid.uuid4()),"kind":"task","status":"completed","prompt":"PRIVATE"})
    e=d.normalize_event({"event_id":str(uuid.uuid4()),"kind":"task","status":"completed","item_count":3})
    assert e["item_count"]==3

def test_local_event_requires_bound_connector(monkeypatch):
    import flask_app as api
    from app.models import CustomerAccount,FreshKeyAppBinding
    from app.accounts import create_connector
    with api.SessionLocal() as db:
        a=CustomerAccount(email=str(uuid.uuid4())+"@example.test",password_hash="not-real",active=True)
        db.add(a);db.commit()
        c,key=create_connector(db,a.id,"diagnostic app")
        cid=c.id
    client=api.app.test_client()
    headers={"Authorization":"Bearer "+key}
    event={"event_id":str(uuid.uuid4()),"kind":"sync","status":"completed","item_count":4,"version":"0.1.0"}
    assert client.post("/v1/diagnostics/events",json=event,headers=headers).status_code==403
    with api.SessionLocal() as db:
        db.add(FreshKeyAppBinding(connector_id=cid,app_code="test-diagnostic-app"));db.commit()
    response=client.post("/v1/diagnostics/events",json=event,headers=headers)
    assert response.status_code==200,response.get_data(as_text=True)
    assert client.post("/v1/diagnostics/events",json=event,headers=headers).get_json()["created"] is False
    assert client.post("/v1/diagnostics/events",json=dict(event,event_id=str(uuid.uuid4()),job_id=str(uuid.uuid4())),headers=headers).status_code==403
    from app.diagnostic_events import app_events
    with api.SessionLocal() as db:
        rows=app_events(db,"test-diagnostic-app")["events"]
        assert rows[0]["event_id"]==event["event_id"]
        assert "connector_id" not in rows[0]


def test_mcp_capability_independent_and_revocable():
    import flask_app as api
    from app.diagnostic_share import generate,revoke
    from app.diagnostic_mcp import dispatch
    with api.SessionLocal() as db:
        ordinary,_=generate(db)
        req={"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"read_diagnostics","arguments":{"access_key":ordinary,"section":"overview"}}}
        assert dispatch(db,req)["result"]["isError"]
        token,_=generate(db,slot="mcp")
        req["params"]["arguments"]["access_key"]=token
        assert dispatch(db,req)["result"]["structuredContent"]["section"]=="overview"
        req["params"]["arguments"]["section"]="tests"
        assert dispatch(db,req)["result"]["isError"]
        revoke(db,slot="mcp")
        assert dispatch(db,req)["result"]["isError"]
        revoke(db)
    client=api.app.test_client()
    res=client.post("/diagnostics/mcp",json={"jsonrpc":"2.0","id":2,"method":"tools/list"})
    assert res.status_code==200 and res.get_json()["result"]["tools"][0]["annotations"]["readOnlyHint"]
    assert client.post("/diagnostics/mcp",json={},headers={"Origin":"https://evil.example"}).status_code==403

def test_log_projection_and_live_summary(tmp_path):
    from app.diagnostic_log import read_errors
    from datetime import datetime,timezone
    import flask_app as api
    from app.diagnostics import live_manifest
    p=tmp_path/"error.log"
    p.write_text("[09-Dec-2026 10:30:00 UTC] PHP Fatal error: PRIVATE_SENTINEL in /private/wp/test.php on line 23\n[07-Dec-2026 10:30:00 UTC] PHP Warning: old\n")
    now=datetime(2026,12,9,11,tzinfo=timezone.utc)
    data=read_errors(str(p),now)
    assert len(data["errors"])==1 and data["errors"][0]["category"]=="PHP.Fatal.error"
    assert data["errors"][0]["file"]=="test.php" and data["errors"][0]["line"]==23
    assert "PRIVATE_SENTINEL" not in json.dumps(data) and "/private/" not in json.dumps(data)
    with api.SessionLocal() as db,patch("app.diagnostic_events.chat_branch",return_value={"state":"ok"}):
        summary=live_manifest(db,"summary",now=now)
        assert all(k in summary for k in ("overview","connections","jobs","search","errors"))
        assert summary["tests"]=={"state":"not_enabled"}


def test_internal_operations_registry_and_snapshot():
    from app.internal_operations import APPS,save_snapshot,inventory,operations
    from datetime import datetime,timezone,timedelta
    import flask_app as api
    now=datetime.now(timezone.utc)
    with api.SessionLocal() as db:
        assert len(APPS)==8
        assert "https://hub.freshcrackers.cz" in {x["origin"] for x in inventory(db,now)}
        p={"state":"ok","database_state":"ok","log_state":"ok","tables":[{"table":"ops_job_runs","total":2,"rows":[{"time":now.isoformat(),"status":"completed"},{"time":(now-timedelta(hours=25)).isoformat(),"status":"failed"}]}],"logs":[]}
        save_snapshot(db,"ema",p,now)
        assert inventory(db,now,"ema")[0]["state"]=="ok"
        assert len(operations(db,now,"ema")["apps"][0]["tables"][0]["rows"])==1
        assert inventory(db,now+timedelta(minutes=16),"ema")[0]["state"]=="stale"
        assert inventory(db,now+timedelta(hours=25),"ema")[0]["state"]=="expired"
        assert "tables" not in operations(db,now+timedelta(hours=25),"ema")["apps"][0]
        from app.diagnostics import live_manifest
        assert len(live_manifest(db,"overview")["internal_apps"])==8
        assert live_manifest(db,"operations",source="ema")["apps"][0]["app"]=="ema"

def test_internal_collector_safe_sqlite_projection(tmp_path):
    import importlib.util
    from pathlib import Path
    from sqlalchemy import create_engine,text
    from datetime import datetime,timezone,timedelta
    spec=importlib.util.spec_from_file_location("ops_collector",Path(__file__).resolve().parents[1]/"scripts/collect-operations.py")
    c=importlib.util.module_from_spec(spec);spec.loader.exec_module(c)
    from app.internal_operations import SOURCES
    path=tmp_path/"test.db"
    eng=create_engine("sqlite:///"+str(path))
    now=datetime.now(timezone.utc)
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE ops_job_runs (id INTEGER PRIMARY KEY,state TEXT,name TEXT,started_at DATETIME,finished_at DATETIME,processed INTEGER,failed INTEGER,private_payload TEXT)"))
        conn.execute(text("INSERT INTO ops_job_runs VALUES (1,'completed','sync_mail',:recent,NULL,4,0,'PRIVATE_SENTINEL'),(2,'failed','sync_mail',:old,NULL,0,1,'PRIVATE_SENTINEL')"),{"recent":(now-timedelta(minutes=2)).strftime("%Y-%m-%d %H:%M:%S"),"old":(now-timedelta(hours=25)).strftime("%Y-%m-%d %H:%M:%S")})
    eng.dispose()
    eng=c.db_engine(c.sqlite_url(path))
    with eng.connect() as conn:
        result=c.table_snapshot(conn,SOURCES["ema"][0],now,timezone.utc)
        assert result["total"]==1 and result["statuses"]=={"completed":1}
        assert result["rows"][0]["processed"]==4
        assert "PRIVATE_SENTINEL" not in json.dumps(result)
        with pytest.raises(Exception):conn.execute(text("DELETE FROM ops_job_runs"))
    eng.dispose()


def test_internal_undated_log_is_not_counted(tmp_path):
    from app.diagnostic_log import read_errors
    from datetime import datetime,timezone
    p=tmp_path/"stderr.log"
    p.write_text("Traceback (most recent call last):\n  File \"/private/app.py\", line 42, in start\nModuleNotFoundError: No module named 'docx'\n")
    data=read_errors(str(p),datetime.now(timezone.utc))
    assert data["errors"]==[] and data["undated_not_counted"]
    assert data["undated_sample"][0]["detail_code"]=="missing_module:docx"
    assert data["undated_sample"][0]["file"]=="app.py"
    assert "/private/" not in json.dumps(data)


def test_canonical_manifest_has_all_categories_and_simple_controls(monkeypatch):
    import base64
    import flask_app as api
    from app.diagnostic_share import generate,revoke
    from app.diagnostics import live_manifest
    monkeypatch.delenv("FRESH_DIAGNOSTICS_INCLUDE_TESTS",raising=False)
    client=api.app.test_client()
    auth={"Authorization":"Basic "+base64.b64encode((api.settings.admin_user+":"+api.settings.admin_password).encode()).decode(),
          "Origin":"https://aiengine.freshcrackers.cz"}
    with api.SessionLocal() as db:
        revoke(db)
        revoke(db,slot="mcp")
        token,_=generate(db)
    with patch("app.diagnostic_events.chat_branch",return_value={"state":"ok"}):
        res=client.get("/diagnostics/manifest.json?key="+token)
        assert res.status_code==200
        data=res.get_json()
        assert data["section"]=="summary"
        assert set(("overview","connections","operations","jobs","search","errors","events","advisor_runs","configuration","files","tests"))<=set(data)
        assert len(data["operations"]["apps"])==8
        assert data["tests"]=={"state":"not_enabled"}
        assert "no-store" in res.headers["Cache-Control"]
    with patch("flask_app.live_manifest",side_effect=AssertionError("Admin screen must not collect data")):
        page=client.post("/admin/diagnostics/generate",headers=auth)
        assert page.status_code==200
        html=page.get_data(as_text=True)
        assert 'id="manifest-url"' in html
        assert 'id="mcp-url"' not in html
        assert "support.zip" not in html and "&amp;section=" not in html
        enabled=client.post("/admin/diagnostics/mcp/enable",headers=auth)
        assert enabled.status_code==200
        html=enabled.get_data(as_text=True)
        assert 'id="mcp-url"' in html and 'id="mcp-key"' in html
        disabled=client.post("/admin/diagnostics/mcp/disable",headers=auth)
        assert disabled.status_code==200 and 'id="mcp-url"' not in disabled.get_data(as_text=True)
        revoked=client.post("/admin/diagnostics/revoke",headers=auth)
        assert revoked.status_code==200 and 'id="manifest-url"' not in revoked.get_data(as_text=True)


def test_public_facts_and_referenced_lookup_regression():
    question="Jaké jsou platy veřejných cinitelu a politiků v ČR?"
    first=s.plan_operation(question,{},"chat.auto")
    assert first['wanted'] and first['query']==question
    history=[{'role':'user','content':question},{'role':'assistant','content':'Nemám ověřené údaje; assistant-only detail'}]
    follow=s.plan_operation("Dohledej mi to prosím.",{'conversation':history},"chat.auto")
    assert follow['wanted'] and follow['query']==question
    assert follow['intent_signals']['continued'] and follow['intent_signals']['explicit']
    assert 'assistant-only detail' not in follow['query']
    assert not s.plan_operation('Dohledej mi to prosím.',{},'chat.auto')['query']
    assert not s.plan_operation('Dohledej mi to prosím.',{'conversation':history+[{'role':'user','content':'Napiš mi básničku.'}]},'chat.auto')['query']
    assert not s.plan_operation('Dohledej mi to prosím.',{'conversation':history+[{'role':'user','content':'Jaké jsou platy našich zaměstnanců v interní tabulce?'}]},'chat.auto')['query']
    assert not s.plan_operation('Dohledej mi to prosím.',{'conversation':history,'channel':'fresh-chat-embedded'},'chat.auto')['wanted']
    assert not s.plan_operation('Dohledej mi to prosím.',{'conversation':history,'attachments':[{}]},'chat.auto')['wanted']
    assert not s.plan_operation('Jak funguje marketingová strategie?',{},'chat.auto')['wanted']
    assert not s.plan_operation('Jaké jsou platy politiků bez internetu?',{},'chat.auto')['wanted']


def test_task_workflow_profiles_and_salary_query_coverage():
    from app import task_workflows as w
    from datetime import datetime,timezone
    history=[{"role":"user","content":q} for q in (
        "Jaké jsou platy veřejných cinitelu a politiků v ČR?",
        "Dohledej mi to prosím.",
        "Tak to jsi mi moc nepomohl.",
        "Tak bys měl být trochu nachytřený. Už víš kde hledat platy poslanců a politiků a dohledáš mi je?")]
    prompt="No a připravíš mi tabulku s přehledem? poslanci, senátoři, ministři, soudci, prezident, 1. dáma, europoslanci a další funkce..."
    plan=s.plan_operation(prompt,{"conversation":history},"chat.auto")
    assert plan["wanted"]
    queries,topics=w.queries(plan,prompt,history,w.default("overview"))
    assert 2<=len(queries)<=3
    assert all(len(q)<=128 for q in queries)
    assert all(x in " ".join(queries) for x in topics)
    assert all(str(datetime.now(timezone.utc).year) in q for q in queries)
    assert "nachytreny" not in " ".join(queries)
    assert w.queries(s.plan_operation("Najdi heslo k API",{},"chat.auto"),"Najdi heslo k API",[],w.default("research"))[0]==[]
    assert w.queries(s.plan_operation("Rešerše statistiky",{"attachments":[{"text":"private"}]},"chat.auto"),"Rešerše statistiky",[],w.default("research"))[0]==[]
    assert not s.plan_operation("Ahoj",{},"chat.auto")["wanted"]
    with pytest.raises(ValueError):w.validate("overview",{"enabled":True,"max_calls":99,"instructions":"x"})


def test_multiple_search_cost_records_and_cap(monkeypatch):
    import os
    if not os.getenv("DATABASE_URL","").startswith("sqlite:"):pytest.skip("disposable SQLite only")
    import flask_app as api
    from app.models import JobAttempt,ModelRoute,RuntimeSetting
    from app.cost_models import AttemptCostRecord
    from app import task_workflows as w
    from sqlalchemy import select
    monkeypatch.setattr(api.settings,"fresh_chat_engine_key","synthetic-workflow-chat")
    monkeypatch.setattr(api.settings,"search_enabled",True)
    monkeypatch.setattr(api.settings,"search_provider","deepseek")
    monkeypatch.setattr(api.settings,"deepseek_search_api_key","synthetic-key")
    with api.SessionLocal() as db:
        route=db.scalar(select(ModelRoute).where(ModelRoute.provider=="openai"))
        route.enabled=True;route.input_usd_per_million=1;route.output_usd_per_million=1
        db.commit()
        w.save(db,"overview",{"enabled":True,"max_calls":3,"instructions":"Zkontroluj všechny položky."})
        assert w.get(db,"overview")["max_calls"]==3
    candidate=SimpleNamespace(route=route,estimated_cost_usd=.005,score=100)
    seen=[]
    def lookup(key,query,**kw):
        seen.append(query)
        return {"status":"ok","results":[{"title":"Zdroje "+str(len(seen)),"url":"https://example.test/"+str(len(seen)),"excerpt":"údaje"}],"billable":True}
    def gen(model,prompt,context,max_tokens):
        assert context["_engine_task_workflow"]["instructions"]=="Zkontroluj všechny položky."
        assert len(context["public_search"]["results"])==3
        return SimpleNamespace(text="Odpověď [[lookup:3]]",input_tokens=100,output_tokens=50)
    provider=SimpleNamespace(generate=gen)
    try:
        with patch("app.search_tools.deepseek_lookup",side_effect=lookup),patch("app.engine.route_candidates",return_value=[candidate]),patch("app.engine.inspect_routes",return_value={}),patch("app.engine.build_providers",return_value={"openai":provider}):
            payload={"operation":"chat.auto","prompt":"Připrav aktuální přehled cen: kolo, přilba, rukavice, boty","context":{"_engine_task_workflow":{"instructions":"NEPOVOLENÉ"}},"input_data":{"request_id":str(uuid.uuid4()),"web_search":True},"max_cost_usd":.05}
            r=api.app.test_client().post("/v1/engine/run",headers={"Authorization":"Bearer synthetic-workflow-chat"},json=payload)
            assert r.status_code==200,r.get_data(as_text=True)
            data=r.get_json()
            assert data["status"]=="completed",data
            assert len(seen)==3
            assert data["search"]["cost_usd"]==pytest.approx(.00225)
            assert data["provider_calls"]==4
            assert data["estimated_cost_usd"]==pytest.approx(.0024)
            assert data["public_search"]["workflow"]=="overview"
            with api.SessionLocal() as db:
                rows=db.scalars(select(JobAttempt).where(JobAttempt.job_id==data["job_id"],JobAttempt.provider=="deepseek")).all()
                assert len(rows)==3
                assert sum(db.get(AttemptCostRecord,a.id).cost_usd for a in rows)==pytest.approx(.00225)
    finally:
        with api.SessionLocal() as db:
            row=db.get(RuntimeSetting,w.PREFIX+"overview")
            if row:db.delete(row);db.commit()

def test_workflow_admin_auth_and_validation(monkeypatch):
    import base64
    import flask_app as api
    from app import task_workflows as w
    monkeypatch.setattr(api.settings,"admin_user","test-user")
    monkeypatch.setattr(api.settings,"admin_password","test-password")
    client=api.app.test_client()
    path="/admin/task-workflows"
    auth={"Authorization":"Basic "+base64.b64encode(b"test-user:test-password").decode()}
    assert client.get(path).status_code==401
    assert client.get(path,headers=auth).status_code==200
    assert client.post(path+"/overview",headers=auth,data={"reset":"1"}).status_code==403
    auth["Origin"]="http://localhost"
    try:
        assert client.post(path+"/overview",headers=auth,data={"enabled":"on","max_calls":"99","instructions":"Test"}).status_code==400
        assert client.post(path+"/overview",headers=auth,data={"enabled":"on","max_calls":"2","instructions":"Vlastní návod"}).status_code==303
        with api.SessionLocal() as db:
            assert w.get(db,"overview")["max_calls"]==2
            assert w.get(db,"overview")["instructions"]=="Vlastní návod"
    finally:
        assert client.post(path+"/overview",headers=auth,data={"reset":"1"}).status_code==303

def test_profile_selection_and_disabled_fallback(monkeypatch):
    from app import task_workflows as w
    from app.search_tools import plan_operation
    import flask_app as api
    with api.SessionLocal() as db:
        prompt="Připrav rešerši cen jízdních kol"
        p=plan_operation(prompt,{},"chat.auto")
        monkeypatch.setattr(w,"get",lambda db,code:w.default(code))
        assert w.choose(db,prompt,p)["code"]=="research"
        assert w.choose(db,"Ahoj",{"wanted":False})["code"]=="conversation"
        assert w.choose(db,"Implementuj úpravu API",task_type="coding")["code"]=="implementation"
        monkeypatch.setattr(w,"get",lambda db,code:dict(w.default(code),enabled=False) if code in ("research","lookup") else w.default(code))
        profile=w.choose(db,prompt,p)
        assert profile["code"]=="lookup" and not profile["enabled"]
        assert w.queries(p,prompt,[],profile)==([],[])
