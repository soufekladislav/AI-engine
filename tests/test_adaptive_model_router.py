"""Router 2.4 P0 acceptance: no live provider calls, disposable SQLite only."""
import base64
import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, inspect, select, text

from app.model_policy import provider_reasoning_params, reasoning_plan
from app.routing_intent import context_signals
from app.routing_knowledge import build_execution_profile
from app.schema_upgrade import ensure_schema_upgrades


def profile(task, operation, prompt, context=None, quality="auto"):
    return build_execution_profile(task, operation, prompt, context or {}, quality)


def test_contextual_routing():
    prev = {"conversation": [{"role": "user", "content": "Porovnej varianty strategie a rizika"},
                             {"role": "assistant", "content": "Odpověď"}]}
    assert profile("chat", "chat.conversation", "Ahoj")["mode"] == "economy"
    assert profile("general", None, "Přelož tuto větu")["mode"] == "economy"
    nxt = profile("chat", "chat.auto", "A co dál?", prev)
    assert nxt["intent_signals"]["followup"]
    assert nxt["intent_signals"]["intent"] == "decision"
    assert nxt["mode"] == "best" and nxt["requirements"]["reasoning"] == 5
    assert profile("chat", "chat.auto", "A co dál?", prev, "economy")["mode"] == "economy"
    assert profile("chat", "chat.auto", "Ahoj", prev, "high")["mode"] == "best"
    assert profile("seo", "seo.metadata.optimize", "Přepiš meta title")["mode"] == "economy"
    assert context_signals("Ahoj", prev)["intent"] == "greeting"
    assert not context_signals("A co dál?", {"conversation": [{"role": "assistant", "content": "strategie"}]})["followup"]
    assert context_signals("Do 1500 Kč", {"working_context": {"older_messages": [
        {"role": "user", "excerpt": "Najdi mi turistické hole"}]}})["followup"]


@pytest.mark.parametrize("provider,model,max_tokens,mode,complexity,expected", [
    ("openai","gpt-6-luna",1200,"economy",1,{"reasoning_effort":"none"}),
    ("openai","gpt-6.2-sol",1200,"economy",1,{"reasoning_effort":"low"}),
    ("openai","gpt-6.3-astra",4000,"best",5,{"reasoning_effort":"high"}),
    ("openai","gpt-4.1-mini",1000,"best",5,{}),
    ("deepseek","deepseek-flash",1500,"economy",1,{"thinking":{"type":"disabled"}}),
    ("deepseek","deepseek-v4-pro",4000,"best",5,{"thinking":{"type":"enabled"},"reasoning_effort":"high"}),
    ("anthropic","claude-sonnet-4-5",500,"best",5,{}),
    ("anthropic","claude-sonnet-4-5",4096,"best",5,{"thinking":{"type":"enabled","budget_tokens":2048}}),
    ("anthropic","claude-sonnet-5-5",4000,"best",5,{"output_config":{"effort":"high"}}),
    ("gemini","gemini-3.1-flash-lite",1000,"economy",1,{"thinkingConfig":{"thinkingLevel":"MINIMAL"}}),
    ("gemini","gemini-4-neon",1000,"economy",1,{"thinkingConfig":{"thinkingLevel":"LOW"}}),
    ("gemini","custom-unknown",1000,"economy",1,{}),
])
def test_model_specific_reasoning(provider, model, max_tokens, mode, complexity, expected):
    route = SimpleNamespace(provider=provider, model_name=model, reasoning_profile="auto")
    plan = reasoning_plan(route, {"mode": mode, "complexity": complexity}, max_tokens)
    assert plan["token_limit"] == max_tokens
    assert provider_reasoning_params(provider, model, {"_engine_reasoning_plan": plan}, max_tokens) == expected
    # The settings of another API never leak into this one.
    assert provider_reasoning_params(provider, model, {"_engine_reasoning_plan": {"profile":"invalid","effort":"high"}}, max_tokens) == {}


def test_gemini_request_and_hidden_usage():
    from app.providers.gemini import GeminiProvider
    with patch("app.providers.gemini.httpx.Client") as factory:
        client = factory.return_value.__enter__.return_value
        response = client.post.return_value
        response.is_error = False
        response.json.return_value = {"candidates": [{"content": {"parts": [
            {"text":"internal", "thought":True},{"text":"OK"}]}}],
            "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 4, "thoughtsTokenCount": 32}}
        result = GeminiProvider("fake-token","https://example.test/v1").generate("gemini-4-neon","Test",{},1000)
        assert result.text == "OK" and result.output_tokens == 36
        assert "fake-token" not in client.post.call_args.args[0]
        assert client.post.call_args.kwargs["headers"]["x-goog-api-key"] == "fake-token"
        assert client.post.call_args.kwargs["json"]["generationConfig"] == {
            "maxOutputTokens":1000,"thinkingConfig":{"thinkingLevel":"LOW"}}


def test_openai_deepseek_and_claude_payload():
    from app.providers.openai_compat import OpenAICompatibleProvider
    from app.providers.anthropic import AnthropicProvider
    with patch("app.providers.openai_compat.httpx.Client") as factory:
        client = factory.return_value.__enter__.return_value
        resp = client.post.return_value
        resp.is_error = False
        resp.json.return_value = {"choices":[{"message":{"content":"OK"}}],"usage":{"prompt_tokens":50,"completion_tokens":120}}
        for name, model, expected in (("openai","gpt-6.2-sol",{"max_completion_tokens":1000,"reasoning_effort":"low"}),
                                      ("deepseek","deepseek-flash",{"max_tokens":1000,"thinking":{"type":"disabled"}})):
            result = OpenAICompatibleProvider(name,"fake","https://example.test").generate(model,"Test",{},1000)
            body = client.post.call_args.kwargs["json"]
            assert all(body[k] == v for k,v in expected.items())
            assert result.output_tokens == 120
            if name == "deepseek": assert "max_completion_tokens" not in body
    with patch("app.providers.anthropic.httpx.Client") as factory:
        client = factory.return_value.__enter__.return_value
        resp = client.post.return_value
        resp.is_error = False
        resp.json.return_value = {"content":[{"type":"thinking","thinking":"private"},{"type":"text","text":"OK"}],
                                  "usage":{"input_tokens":50,"output_tokens":80}}
        result = AnthropicProvider("fake","https://example.test","2023-06-01").generate(
            "claude-sonnet-5-5","Test",{},1000)
        assert result.text == "OK"
        assert client.post.call_args.kwargs["json"]["output_config"] == {"effort":"low"}


def test_additive_schema_migration():
    db = create_engine("sqlite://")
    with db.begin() as conn:
        conn.execute(text("CREATE TABLE connectors (id INTEGER PRIMARY KEY, expires_at DATETIME, deleted_at DATETIME)"))
        conn.execute(text("CREATE TABLE model_routes (id INTEGER PRIMARY KEY, routing_profile_json TEXT, enabled BOOLEAN, input_usd_per_million FLOAT)"))
        conn.execute(text("INSERT INTO model_routes VALUES (1, NULL, 1, 0.7)"))
    ensure_schema_upgrades(db)
    ensure_schema_upgrades(db)
    assert {"reasoning_profile", "verification_state", "verified_at", "archived_at"} <= {x["name"] for x in inspect(db).get_columns("model_routes")}
    with db.connect() as conn:
        assert conn.execute(text("SELECT enabled,input_usd_per_million,verification_state FROM model_routes WHERE id=1")).one() == (1,0.7,None)


def test_registry_verify_route_budget_and_historical_tariff(monkeypatch):
    if not os.getenv("DATABASE_URL","").startswith("sqlite:"):
        pytest.skip("disposable SQLite only")
    import flask_app as api
    from app.models import ModelRoute, Job, JobAttempt, RoutingDecision
    from app.cost_models import ProviderTariffVersion, AttemptCostRecord
    from app.model_admin import route_revision
    from app.router import ranked_candidates
    from app.engine import create_job, execute_job
    from app.schemas import EngineRequest
    from app.provider_guard import classify_provider_exception, mark_route_failure, route_guard_state, provider_guard_state
    from app.providers.base import ProviderAPIError
    calls=[]
    class Fake:
        def available(self): return True
        def generate(self, model, prompt, context, max_tokens):
            calls.append((model,prompt,context,max_tokens))
            return SimpleNamespace(text="OK",input_tokens=100,output_tokens=50)
    provider=Fake()
    providers={"openai":provider}
    for path in ("flask_app.build_providers","app.router.build_providers","app.engine.build_providers"):
        monkeypatch.setattr(path,lambda:providers)
    # First disable seeded routes for a deterministic new-model test.
    with api.SessionLocal() as db:
        for r in db.scalars(select(ModelRoute)).all(): r.enabled=False
        db.commit()

    client=api.app.test_client()
    auth={"Authorization":"Basic "+base64.b64encode(f"{api.settings.admin_user}:{api.settings.admin_password}".encode()).decode()}
    url="/admin/models"
    assert client.get(url).status_code==401
    assert client.post(url+"/create",headers=auth,data={}).status_code==403
    response=client.get(url,headers=auth)
    assert response.status_code==200, response.data
    assert "Modely a routing" in response.get_data(as_text=True)
    with client.session_transaction() as session: csrf=session["admin_models_csrf"]
    form={"csrf":csrf, "provider":"openai","model_name":"gpt-6.2-sol",
          "quality":"5","priority":"50","capabilities":"text,general,chat,analysis,coding",
          "reasoning_profile":"auto","input_price":"2","output_price":"10"}
    assert client.post(url+"/create",headers=auth,data=dict(form,input_price="NaN")).status_code==422
    assert client.post(url+"/create",headers=auth,data=dict(form,reasoning_profile="deepseek")).status_code==422
    assert client.post(url+"/create",headers=auth,data=form).status_code==303
    assert client.post(url+"/create",headers=auth,data=form).status_code==422
    with api.SessionLocal() as db:
        r=db.scalar(select(ModelRoute).where(ModelRoute.model_name=="gpt-6.2-sol"))
        assert r.verification_state=="pending" and not r.enabled
        id,code,revision=r.id,r.code,route_revision(r)
        assert not ranked_candidates(db,"chat","auto","Ahoj",1200,None)[0]
    update_url=f"{url}/{id}/update"
    verify_url=f"{url}/{id}/verify"
    assert client.post(update_url,headers=auth,data=dict(form,revision=revision,enabled="on")).status_code==422
    assert client.post(verify_url,headers=auth,data={"csrf":csrf,"revision":revision}).status_code==303
    assert len(calls)==1 and calls[0][0]=="gpt-6.2-sol"
    # Same submitted revision cannot cause another paid call.
    assert client.post(verify_url,headers=auth,data={"csrf":csrf,"revision":revision}).status_code==409
    assert len(calls)==1
    with api.SessionLocal() as db:
        r=db.get(ModelRoute,id)
        assert r.verification_state=="passed" and not r.enabled
        revision=route_revision(r)
        job=db.scalar(select(Job).where(Job.source=="admin-model-test"))
        assert job.status=="completed"
        attempt=db.scalar(select(JobAttempt).where(JobAttempt.job_id==job.id))
        cost=db.get(AttemptCostRecord,attempt.id)
        assert cost.cost_usd==pytest.approx(.0007)
        tariff_id=cost.tariff_version_id
    assert client.post(update_url,headers=auth,data=dict(form,revision=revision,enabled="on",output_price="20")).status_code==303
    with api.SessionLocal() as db:
        def coding(provider):
            return ranked_candidates(db,"coding","auto","Implement a small function",1200,None,context={"coding_provider":provider})[0]
        assert coding("openai")
        assert not coding("deepseek")
    with api.SessionLocal() as db:
        r=db.get(ModelRoute,id)
        assert r.enabled
        candidates,rows=ranked_candidates(db,"chat","auto","Ahoj",1200,0.00001)
        assert not candidates
        assert "budget_exceeded" in next(x for x in rows if x["code"]==code)["exclusions"]
        assert provider_guard_state(db,"openai")["state"]=="closed"
        err=ProviderAPIError("openai","invalid model",status_code=404)
        mark_route_failure(db,code,classify_provider_exception("openai",err))
        db.commit()
        assert route_guard_state(db,code)["state"]=="open"
        assert provider_guard_state(db,"openai")["state"]=="closed"
        from app.provider_guard import clear_route_guard
        clear_route_guard(db,code); db.commit()
        req=EngineRequest(source="test",prompt="Ahoj",quality="economy",max_output_tokens=1200,
                          context={"_engine_reasoning_plan":{"profile":"openai_required","effort":"high"}})
        job=execute_job(db,create_job(db,req,claim_sync=True))
        assert job.status=="completed" and len(calls)==2
        assert calls[-1][2]["_engine_reasoning_plan"]["effort"]=="low"
        trace=json.loads(db.get(RoutingDecision,job.id).trace_json)
        assert trace["provider_calls"]==1 and trace["reasoning"]["effort"]=="low"
        assert json.loads(db.get(ProviderTariffVersion,tariff_id).pricing_json)["output_usd_per_million"]==10
        revision=route_revision(r)
    assert client.post(update_url,headers=auth,data=dict(form,revision=revision)).status_code==303
    with api.SessionLocal() as db:
        assert not db.get(ModelRoute,id).enabled
        assert not ranked_candidates(db,"chat","auto","Ahoj",1200,None)[0]
