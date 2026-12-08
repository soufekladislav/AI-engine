import os
import pytest


def test_bootstrap_existing_verified_identity_and_repeat(monkeypatch):
    if not os.getenv("DATABASE_URL","").startswith("sqlite:"):
        pytest.skip("disposable SQLite database required")
    import flask_app as engine
    from app.models import CustomerAccount, ExternalIdentity, FreshKeyIdentityBinding, ChatUsageUser
    from sqlalchemy import select
    monkeypatch.setattr(engine.settings,"fresh_chat_engine_key","bootstrap-chat-test-key")
    monkeypatch.setattr(engine.fresh_account,"configured",lambda:True)
    monkeypatch.setattr(engine.fresh_account,"profile",lambda uid: {
        "user_id":uid,"email":"bootstrap-"+str(uid)+"@example.test","verified":True})
    client=engine.app.test_client()
    headers={"Authorization":"Bearer bootstrap-chat-test-key"}
    payload={"chat_identity":{"chat_user_id":89121,"fresh_user_id":89121}}
    with engine.SessionLocal() as db:
        db.add(ChatUsageUser(chat_user_id="chat:89121",fresh_user_id="local"))
        db.commit()
    assert client.post("/v1/internal/chat/account/bootstrap",json=payload).status_code==401
    first=client.post("/v1/internal/chat/account/bootstrap",json=payload,headers=headers)
    assert first.status_code==200,first.json
    repeat=client.post("/v1/internal/chat/account/bootstrap",json=payload,headers=headers)
    assert repeat.json["account_id"]==first.json["account_id"]
    with engine.SessionLocal() as db:
        assert db.get(ChatUsageUser,"chat:89121").fresh_user_id=="89121"
        assert db.get(ExternalIdentity,first.json["account_id"]).external_user_id=="89121"
        assert db.scalar(select(FreshKeyIdentityBinding).where(
            FreshKeyIdentityBinding.app_code=="fresh-chat",
            FreshKeyIdentityBinding.external_user_id=="89121"))
        db.add(CustomerAccount(email="bootstrap-89122@example.test",password_hash="local-password"))
        db.commit()
    conflict=client.post("/v1/internal/chat/account/bootstrap",json={
        "chat_identity":{"chat_user_id":89122,"fresh_user_id":89122}},headers=headers)
    assert conflict.status_code==409
    local=client.post("/v1/internal/chat/account/bootstrap",json={
        "chat_identity":{"chat_user_id":89123,"fresh_user_id":None,"account_kind":"local"}},headers=headers)
    assert local.status_code==403
