"""Strict projection of Karel's private local self-audit; never expose raw JSON."""
import json,re,os,tempfile
from datetime import datetime,timezone
from pathlib import Path

CAPABILITIES=frozenset("""
project_dashboard project_documentation github_issue_kanban github_board_status_write
github_full_sync github_delta_sync github_milestone_release_overview github_release_deployment
fresh_chat_host fresh_chat_project_context fresh_chat_work_write_api legacy_chat_runtime
legacy_chat_archive account_library reusable_component_catalog external_component_auto_discovery
fresh_core_read fresh_core_write fresh_key_binding project_file_management self_audit
automatic_issue_creation automatic_code_repair exon_staging_deployment playwright_acceptance
""".split())
FINDINGS=frozenset("""
database_unavailable schema_incomplete chat_not_verified github_read_not_verified github_write_not_verified
github_snapshot_incomplete github_snapshot_error github_snapshot_stale github_snapshot_missing
""".split())
FEATURE_STATES={"implemented","partial","planned","retired"}
INTEGRATION_STATES={"verified","failed","partial","paired","unverified","not_configured"}
CHECK_STATES={"verified","failed","unverified","unavailable"}

def timestamp(raw):
    if not isinstance(raw,str) or len(raw)>40:return None
    try:
        dt=datetime.fromisoformat(raw)
        return dt.astimezone(timezone.utc) if dt.tzinfo else None
    except (ValueError,TypeError):return None

def project_manifest(raw,now):
    if not isinstance(raw,dict) or raw.get("schema")!="fresh.karel.self_audit.v1" or raw.get("app")!="karel" or raw.get("environment")!="production":
        return {"state":"invalid"}
    stamp=timestamp(raw.get("generated_at"))
    if not stamp:return {"state":"invalid"}
    age=(now-stamp).total_seconds()
    if age<0:return {"state":"invalid"}
    if age>1800:return {"state":"stale","generated_at":stamp.isoformat()}
    version=raw.get("version")
    if not isinstance(version,str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}(?:[-.][A-Za-z0-9.-]{1,60})?",version):version=None
    capabilities=raw.get("capabilities")
    integrations=raw.get("integrations")
    github=raw.get("github")
    findings=raw.get("findings")
    if not all(isinstance(x,dict) for x in (capabilities,integrations,github)) or not isinstance(findings,list):
        return {"state":"invalid"}
    features={k:v for k,v in capabilities.items() if k in CAPABILITIES and isinstance(v,str) and v in FEATURE_STATES}
    checked={}
    for k in ("chat","github_read","github_write"):
        v=integrations.get(k)
        if isinstance(v,dict) and isinstance(v.get("state"),str) and v["state"] in INTEGRATION_STATES:
            t=timestamp(v.get("checked_at"))
            allowed_codes={"invalid","configuration","expired","connector","credits","remote_unavailable","remote_rejected","network","chat_session_failed","disabled","user_not_enabled","host_auth","origin_mismatch","callback_denied","callback_unavailable","billing_changed","context_size","context_invalid","session_prepare","identity_failed","session_schema_missing","session_database_unavailable","engine_key_rejected","engine_unavailable","github_http_rejected","github_permission","github_probe_failed"}
            error=v.get("error_code")
            state=v["state"]
            if state=="verified" and (not t or not 0<=(now-t).total_seconds()<=86400):state="unverified"
            checked[k]={"state":state,"checked_at":t.isoformat() if t else None,
                        "error_code":error if isinstance(error,str) and error in allowed_codes else None}
    counts={k:v for k,v in github.items() if k in ("linked","incomplete","errors","stale","missing") and type(v) is int and 0<=v<=1000000}
    codes=sorted({x for x in findings if isinstance(x,str) and x in FINDINGS})
    db=raw.get("database")
    schema=raw.get("database_schema")
    db=db if isinstance(db,str) and db in CHECK_STATES else "unverified"
    schema=schema if isinstance(schema,str) and schema in CHECK_STATES else "unverified"
    complete=set(features)==CAPABILITIES and len(checked)==3 and len(counts)==5
    status="attention" if codes or db!="verified" or schema!="verified" or any(v["state"]!="verified" for v in checked.values()) or any(counts.get(k,0) for k in ("incomplete","errors","stale","missing")) else "ok"
    return {"state":status if complete else "partial","generated_at":stamp.isoformat(),
            "version":version,"capabilities":features,"integrations":checked,"github":counts,
            "database":db,"database_schema":schema,"findings":codes,"repair_policy":"proposal_only",
            "source":"private_local_karel_self_audit","coverage":"source inventory and bounded operational observations; not end-to-end testing"}

def read_karel_manifest(root,now):
    path=Path(root)/"storage"/"self-audit.json"
    try:
        if path.is_symlink() or path.parent.is_symlink() or path.stat().st_size>32768:
            return {"state":"invalid"}
        with path.open(encoding="utf-8") as f:raw=json.load(f)
        return project_manifest(raw,now)
    except FileNotFoundError:return {"state":"not_collected"}
    except (OSError,ValueError,TypeError,AttributeError):return {"state":"unavailable"}

# Reverse direction: private, redacted operational overview for Karel's own
# administrator. This never exports event text, raw logs, keys or project IDs.
APP_CODES=frozenset(("ai-engine","ema","linda","boban","eda","karel","viki","fresh-chat"))
COLLECTION_STATES=frozenset(("ok","partial","stale","expired","not_collected","unavailable","disabled","root_missing","configuration_error","unknown"))
DETAIL_STATES=COLLECTION_STATES|{"not_found","not_available"}
def feedback_projection(items,now):
    rows=[]
    for item in items:
        if item.get("app") not in APP_CODES:continue
        row={"app":item["app"]}
        for key,allowed in (("state",COLLECTION_STATES),("database_state",DETAIL_STATES),("log_state",DETAIL_STATES)):
            value=item.get(key)
            row[key]=value if isinstance(value,str) and value in allowed else "unknown"
        t=timestamp(item.get("last_collected_at"))
        row["last_collected_at"]=t.isoformat() if t else None
        for key in ("database_error_count_sample","error_count_sample","undated_error_count_sample"):
            value=item.get(key)
            row[key]=value if type(value) is int and 0<=value<=1000000 else None
        rows.append(row)
    return {"schema":"fresh.internal.health.v1","generated_at":now.isoformat(),"apps":rows,
            "coverage":"bounded local collector counts, not full application tests"}

def save_feedback(root,items,now):
    directory=Path(root)/".fresh-ops"
    if directory.is_symlink():raise ValueError("Unsafe feedback directory")
    directory.mkdir(mode=0o700,exist_ok=True)
    directory.chmod(0o700)
    path=directory/"health-summary.json"
    tmp=None
    try:
        with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=directory,delete=False) as f:
            tmp=Path(f.name)
            json.dump(feedback_projection(items,now),f,ensure_ascii=False)
        os.replace(tmp,path)
    finally:
        if tmp:tmp.unlink(missing_ok=True)
