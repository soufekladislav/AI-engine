import json
from datetime import datetime, timezone, timedelta
from app.karel_manifest import project_manifest, CAPABILITIES

def fixture(now):
    return {"schema":"fresh.karel.self_audit.v1","app":"karel","environment":"production","version":"2.0.0-alpha.43-self-audit",
        "generated_at":now.isoformat(),"database":"verified","database_schema":"verified",
        "capabilities":{k:"implemented" for k in CAPABILITIES},
        "integrations":{k:{"state":"unverified","checked_at":None,"detail":"SECRET"} for k in ("chat","github_read","github_write")},
        "github":{"linked":1,"incomplete":1,"errors":0,"stale":0,"missing":0},
        "findings":["github_snapshot_incomplete","SECRET"],"raw_log":"SECRET"}

def test_projection_redacts_unknown_fields_and_marks_attention():
    now=datetime.now(timezone.utc)
    raw=fixture(now)
    raw["capabilities"]["SECRET"]="implemented"
    result=project_manifest(raw,now)
    assert result["state"]=="attention"
    assert result["findings"]==["github_snapshot_incomplete"]
    assert "SECRET" not in json.dumps(result)

def test_stale_report_is_not_verified():
    now=datetime.now(timezone.utc)
    result=project_manifest(fixture(now-timedelta(minutes=31)),now)
    assert result["state"]=="stale"
    assert "capabilities" not in result

def test_feedback_contains_only_aggregate_status():
    from app.karel_manifest import feedback_projection
    now=datetime.now(timezone.utc)
    row=feedback_projection([{"app":"karel","state":"ok","database_state":"ok",
        "log_state":"partial","last_collected_at":now.isoformat(),"error_count_sample":3,
        "raw_log":"SECRET","project_id":5}],now)
    assert row["apps"][0]["error_count_sample"]==3
    assert "SECRET" not in json.dumps(row)
    assert "project_id" not in json.dumps(row)

def test_chat_activation_failure_survives_projection():
    now=datetime.now(timezone.utc)
    for code in ("session_schema_missing","session_database_unavailable","engine_key_rejected","engine_unavailable","host_auth","origin_mismatch","callback_denied","callback_unavailable","billing_changed","context_size","context_invalid","session_prepare","identity_failed"):
        raw=fixture(now)
        raw["integrations"]["chat"]={"state":"failed","checked_at":now.isoformat(),"error_code":code,"detail":"SECRET"}
        result=project_manifest(raw,now)
        assert result["integrations"]["chat"]["error_code"]==code
        assert "SECRET" not in json.dumps(result)
    raw["integrations"]["chat"]["error_code"]="SECRET"
    assert project_manifest(raw,now)["integrations"]["chat"]["error_code"] is None
