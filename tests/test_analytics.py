"""GA4 admin and client contract against a disposable SQLite database."""
import base64
import os

import pytest

from app.analytics import validate_config

@pytest.mark.parametrize("value", ["GTM-ABC123", "UA-123456", "<script>", "G-12", "G-AB CDE"])
def test_invalid_measurement_id(value):
    with pytest.raises(ValueError):
        validate_config(value, False)

def test_activation_requires_id():
    assert validate_config(" g-abcdef1234 ", True) == {"measurement_id": "G-ABCDEF1234", "enabled": True}
    with pytest.raises(ValueError):
        validate_config("", True)

def test_admin_and_client_contract(monkeypatch, tmp_path):
    if not os.getenv("DATABASE_URL", "").startswith("sqlite:"):
        pytest.skip("disposable SQLite database required")
    import flask_app as engine
    from app import analytics
    from app.db import Base
    from app.models import RuntimeSetting, FreshKeyAppBinding
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.accounts import create_account, create_connector
    db_engine = create_engine("sqlite:///" + str(tmp_path / "analytics.db"))
    Base.metadata.create_all(db_engine)
    factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    monkeypatch.setattr(analytics, "SessionLocal", factory)
    monkeypatch.setattr(engine, "SessionLocal", factory)
    monkeypatch.setattr(engine.settings, "admin_user", "analytics-test-admin")
    monkeypatch.setattr(engine.settings, "admin_password", "analytics-test-password")
    monkeypatch.setattr(engine.settings, "fresh_engine_api_keys", "analytics-test-engine-key")
    monkeypatch.setattr(engine.settings, "fresh_chat_engine_key", "analytics-test-chat-key")
    app = engine.app
    client = app.test_client()
    auth = {"Authorization": "Basic " + base64.b64encode(b"analytics-test-admin:analytics-test-password").decode()}
    api = {"Authorization": "Bearer analytics-test-engine-key", "X-Fresh-App": "linda"}
    path = "/admin/analytics"
    endpoint = "/v1/analytics/config"
    assert client.get(path).status_code == 401
    assert client.post(path, data={"csrf": "bad"}).status_code == 401
    assert client.get(endpoint).status_code == 401
    assert client.get(endpoint, headers={**api, "Authorization": "Bearer wrong"}).status_code == 401
    response = client.get(path, headers=auth)
    assert response.status_code == 200 and b"Fresh Media" in response.data
    assert b"Analytika" in response.data
    with client.session_transaction() as state:
        csrf = state["analytics_csrf"]
    data = {"csrf": csrf, "app_code": "linda", "measurement_id": "G-TEST123456", "enabled": "1"}
    assert client.post(path, headers=auth, data={**data, "csrf": "bad"}).status_code == 403
    assert client.post(path, headers=auth, data={**data, "measurement_id": "GTM-INVALID"}).status_code == 422
    assert client.post(path, headers=auth, data={**data, "app_code": "unknown"}).status_code == 422
    assert client.get(endpoint, headers=api).json["enabled"] is False
    assert client.post(path, headers=auth, data=data).status_code == 303
    with factory() as db:
        assert db.get(RuntimeSetting, "analytics:ga4:linda") is not None
    response = client.get(endpoint, headers=api)
    assert response.status_code == 200
    assert response.json == {"app_code": "linda", "enabled": True, "measurement_id": "G-TEST123456", "consent_required": True, "schema_version": 1}
    assert response.headers["Cache-Control"] == "no-store"
    assert client.get(endpoint, headers={**api, "X-Fresh-App": "boban"}).json["enabled"] is False
    assert client.get(endpoint, headers={**api, "X-Fresh-App": "unknown"}).status_code == 404
    assert client.get(endpoint, headers={"Authorization":"Bearer analytics-test-chat-key", "X-Fresh-App":"linda"}).status_code == 403
    with factory() as db:
        account = create_account(db, "analytics@example.test", "password-for-test")
        connector, raw = create_connector(db, account.id, "Linda test")
        db.add(FreshKeyAppBinding(connector_id=connector.id, app_code="linda"))
        db.commit()
    scoped = {"Authorization": "Bearer " + raw, "X-Fresh-App": "linda"}
    assert client.get(endpoint, headers=scoped).json["measurement_id"] == "G-TEST123456"
    assert client.get(endpoint, headers={**scoped, "X-Fresh-App":"boban"}).status_code == 403
    assert client.post(path, headers=auth, data={**data, "enabled": "0"}).status_code == 303
    assert client.get(endpoint, headers=api).json["measurement_id"] is None
    with factory() as db:
        assert analytics.read_config(db, "linda")["measurement_id"] == "G-TEST123456"
        db.get(RuntimeSetting, "analytics:ga4:linda").value = "corrupt"
        db.commit()
    assert client.get(endpoint, headers=api).json["enabled"] is False
    db_engine.dispose()
