import os
import uuid
from types import SimpleNamespace
import pytest
from app.news_ephemeral import prepare_input, validated_output, run, NewsError

def test_headlines_contract():
    body={"kind":"headlines","request_id":str(uuid.uuid4()),"content":["Headline"]}
    assert prepare_input(body)[0]=="headlines"
    assert validated_output("headlines",'["Titulek"]',body)==["Titulek"]
    with pytest.raises(ValueError):validated_output("headlines",'["a","b"]',body)

def test_disabled_no_database():
    with pytest.raises(NewsError) as e:run(None,SimpleNamespace(fresh_news_enabled=False),{})
    assert e.value.status==503

def test_no_content_in_job(monkeypatch):
    if not os.getenv("DATABASE_URL","").startswith("sqlite:"):pytest.skip("disposable SQLite only")
    import flask_app as api
    from app.models import Job, ModelRoute
    from app.providers.base import ProviderResult
    from app.news_ephemeral import OpenAICompatibleProvider
    from sqlalchemy import select
    s=api.settings
    for k,v in dict(fresh_chat_engine_key="news-test-only-key",fresh_news_enabled=True,fresh_news_zdr_confirmed=True,fresh_news_route="news-test-route",fresh_news_free_daily_requests=1000,fresh_news_max_request_usd=.1,openai_api_key="test",openai_base_url="https://api.openai.com/v1").items():monkeypatch.setattr(s,k,v)
    with api.SessionLocal() as db:
        db.add(ModelRoute(code="news-test-route",provider="openai",model_name="test",input_usd_per_million=.1,output_usd_per_million=.1));db.commit()
    monkeypatch.setattr(OpenAICompatibleProvider,"generate",lambda *a:ProviderResult(text='["private-output"]',input_tokens=20,output_tokens=10,raw={}))
    body={"kind":"headlines","request_id":str(uuid.uuid4()),"content":["private-input"]}
    client=api.app.test_client();headers={"Authorization":"Bearer news-test-only-key"}
    response=client.post("/v1/internal/news/run",json=body,headers=headers)
    assert response.status_code==200,response.json
    assert response.json["output"]==["private-output"]
    assert client.post("/v1/internal/news/run",json=body,headers=headers).status_code==409
    with api.SessionLocal() as db:
        job=db.get(Job,str(uuid.uuid5(uuid.NAMESPACE_URL,"fresh-news-free:"+body["request_id"])))
        assert job.prompt_payload is None and job.context_payload is None and job.response_payload is None
        assert "private-input" not in job.prompt_preview and "private-output" not in job.response_preview
