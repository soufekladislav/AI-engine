from datetime import datetime,timezone,timedelta
import json
from app.operational_manifest import project_standard,read_standard

def fixture(now):
    return {"schema":"fresh.app.operations.v1","app":"ema","environment":"production","version":"1.0.0",
      "generated_at":now.isoformat(),"database":"verified","database_schema":"verified",
      "capabilities":{"email":"implemented","work_api":"partial"},
      "integrations":{"imap":{"state":"verified","checked_at":now.isoformat()}},
      "findings":["sync_failed"]}

def test_allowlisted_standard_and_tenant_boundary(tmp_path):
    now=datetime.now(timezone.utc)
    raw=fixture(now)
    raw["capabilities"]["SECRET"]="implemented"
    raw["integrations"]["imap"]["password"]="SECRET"
    raw["findings"].append("SECRET")
    result=project_standard(raw,"ema",now)
    assert result["state"]=="partial"
    assert result["findings"]==["sync_failed"]
    assert "SECRET" not in json.dumps(result)
    assert project_standard(raw,"linda",now)["state"]=="invalid"
    raw["environment"]="staging"
    assert project_standard(raw,"ema",now)["state"]=="invalid"
    assert read_standard(tmp_path,"ema",now)["state"]=="not_collected"

def test_stale_evidence_never_counts_as_verified():
    now=datetime.now(timezone.utc)
    raw=fixture(now)
    raw["integrations"]["imap"]["checked_at"]=(now-timedelta(days=2)).isoformat()
    result=project_standard(raw,"ema",now)
    assert result["integrations"]["imap"]["state"]=="unverified"
    raw["generated_at"]=(now-timedelta(minutes=31)).isoformat()
    assert project_standard(raw,"ema",now)["state"]=="stale"
