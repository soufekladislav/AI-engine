from app.chat_usage import identity_keys

def test_local_identity_and_legacy():
    assert identity_keys({'chat_user_id':7,'fresh_user_id':None,'account_kind':'local'}) == ('chat:7','local')
    assert identity_keys({'chat_user_id':8,'fresh_user_id':22}) == ('chat:8','22')
    assert identity_keys({'chat_user_id':7,'fresh_user_id':None}) is None
    assert identity_keys({'chat_user_id':7,'fresh_user_id':'local'}) is None
    assert identity_keys({'chat_user_id':0,'fresh_user_id':22}) is None

def test_usage_endpoint_permissions_and_account_costs(monkeypatch, tmp_path):
    import os
    import pytest
    # CI runs against an explicitly disposable SQLite database only.
    if not os.getenv('DATABASE_URL','').startswith('sqlite:'):
        pytest.skip('disposable SQLite database required')
    import flask_app as engine
    from app.models import Job, ChatUsageUser
    from types import SimpleNamespace
    from app.chat_usage import accept_chat_identity
    monkeypatch.setattr(engine.settings, 'fresh_chat_engine_key','test-dedicated-chat-key')
    monkeypatch.setattr(engine.settings, 'fresh_engine_api_keys','test-other-key')
    with engine.SessionLocal() as db:
        local=SimpleNamespace(context={'chat_identity':{'chat_user_id':79001,'fresh_user_id':None,'account_kind':'local','email':'private@example.test'}},user_id=None)
        accept_chat_identity(db,local)
        assert local.user_id=='chat:79001'
        # An existing central identity cannot be overwritten as a local account.
        central=SimpleNamespace(context={'chat_identity':{'chat_user_id':79002,'fresh_user_id':42}},user_id=None)
        accept_chat_identity(db,central)
        conflict=SimpleNamespace(context={'chat_identity':{'chat_user_id':79002,'fresh_user_id':None,'account_kind':'local'}},user_id=None)
        assert accept_chat_identity(db,conflict) is None
        assert conflict.user_id is None
        for user,source,status,cost in [
            ('chat:79001','fresh-chat','completed',0.012),
            ('chat:79002','fresh-chat','completed',0.03),
            (None,'fresh-chat','completed',0.05),
            ('chat:79001','external-api','completed',0.7),
            ('chat:79001','fresh-chat','failed',0.9),
        ]:
            db.add(Job(source=source,user_id=user,status=status,prompt_hash='a'*64,prompt_preview='private prompt',estimated_cost_usd=cost))
        db.commit()
    client=engine.app.test_client()
    path='/v1/internal/chat/usage'
    assert client.get(path).status_code==401
    assert client.get(path,headers={'Authorization':'Bearer test-other-key'}).status_code==403
    response=client.get(path,headers={'Authorization':'Bearer test-dedicated-chat-key'})
    assert response.status_code==200
    data=response.get_json()
    assert data['accounts']['79001']['cost_usd']==pytest.approx(0.012)
    assert data['accounts']['79002']['cost_usd']==pytest.approx(0.03)
    assert data['accounts']['79001']['jobs']==1
    assert 'private prompt' not in response.get_data(as_text=True)
    assert 'private@example.test' not in response.get_data(as_text=True)
    assert 'legacy' not in data['accounts']
