"""Shared Fresh operational manifest ingestion.

Fixed private per-app file. Only registered capability / integration / finding
codes are accepted. Unknown fields are never forwarded. Fresh Chat additionally
has a fixed existing public inventory endpoint; its claims are NOT live tests.
"""
from datetime import datetime, timezone
import json,re
from pathlib import Path
import httpx
from .karel_manifest import timestamp,read_karel_manifest

COMMON=frozenset("chat chat_context work_api fresh_key database authentication user_management project_management task_management library search notifications file_management api reporting import export pwa diagnostics scheduling background_jobs".split())
APP_FEATURES={
    "ai-engine": "model_routing billing connectors jobs media web_search diagnostics",
    "ema": "email imap smtp contacts calendar tasks projects fresh_chat work_api fresh_feedback",
    "linda": "social_media content_generation publishing brand_kit scheduler fresh_chat",
    "boban": "seo web_audit analytics search_console merchant_feed fresh_core fresh_chat",
    "eda": "finance accounting sync agent_jobs fresh_chat",
    "karel": "project_dashboard github_kanban github_sync releases staging self_audit fresh_chat",
    "viki": "catalog products variants stock prices supplier_import woocommerce marketplace fresh_chat",
    "fresh-chat": "chat local_history server_history pwa install_banner pwa_update_check server_request_deduplication embed_protocol account_drawer account_page_context cross_app_tools registration personality explicit_cross_thread_memory share_app_links personality_per_message engine_selects_model personalized_pwa_icon native_homescreen_widget credits streaming cancel_generation",
}
INTEGRATIONS=frozenset("chat engine fresh_key github_read github_write fresh_core database imap smtp google microsoft facebook instagram linkedin woocommerce stripe search_console analytics merchant api fresh_feedback".split())
FINDINGS=frozenset("database_unavailable schema_incomplete integration_unverified integration_failed queue_blocked job_failed sync_failed log_errors source_unavailable data_incomplete health_failed".split())
FEATURE_STATES=frozenset(("implemented","partial","planned","retired"))
EVIDENCE_STATES=frozenset(("verified","failed","partial","paired","unverified","not_configured"))
VERSION=re.compile(r"[0-9]+(?:\.[0-9]+){1,3}(?:[-.][A-Za-z0-9.-]{1,60})?")

def version(value):
    return value if isinstance(value,str) and VERSION.fullmatch(value) else None

def project_standard(raw,app,now):
    if app not in APP_FEATURES or not isinstance(raw,dict) or raw.get("schema")!="fresh.app.operations.v1" or raw.get("app")!=app or raw.get("environment")!="production":
        return {"state":"invalid"}
    stamp=timestamp(raw.get("generated_at"))
    if not stamp or (now-stamp).total_seconds()<0:return {"state":"invalid"}
    if (now-stamp).total_seconds()>1800:return {"state":"stale","generated_at":stamp.isoformat()}
    caps,integr,findings=(raw.get(k) for k in ("capabilities","integrations","findings"))
    if not isinstance(caps,dict) or not isinstance(integr,dict) or not isinstance(findings,list):
        return {"state":"invalid"}
    allowed=COMMON|set(APP_FEATURES[app].split())
    features={k:v for k,v in caps.items() if k in allowed and isinstance(v,str) and v in FEATURE_STATES}
    integrations={}
    for k,v in integr.items():
        if k not in INTEGRATIONS or not isinstance(v,dict) or not isinstance(v.get("state"),str) or v["state"] not in EVIDENCE_STATES:continue
        checked=timestamp(v.get("checked_at"))
        state=v["state"]
        if state=="verified" and (not checked or not 0<=(now-checked).total_seconds()<=86400):state="unverified"
        integrations[k]={"state":state,"checked_at":checked.isoformat() if checked else None}
    codes=sorted({x for x in findings if isinstance(x,str) and x in FINDINGS})
    db=raw.get("database")
    schema=raw.get("database_schema")
    db=db if isinstance(db,str) and db in EVIDENCE_STATES else "unverified"
    schema=schema if isinstance(schema,str) and schema in EVIDENCE_STATES else "unverified"
    # Producer declares coverage; missing/unknown keys never prove all features.
    full=bool(features and integrations and version(raw.get("version")) and len(features)==len(caps) and len(integrations)==len(integr))
    state="partial" if not full else "attention" if codes or db!="verified" or schema!="verified" or any(v["state"]!="verified" for v in integrations.values()) else "reported"
    standards=raw.get("standards")
    allowed_standards={"fresh-operational-manifest","fresh-form","fresh-feedback","fresh-typography","fresh-search-filter","fresh-chat-host"}
    standards={k:version(v) for k,v in standards.items() if k in allowed_standards and version(v)} if isinstance(standards,dict) else {}
    commit=raw.get("source_commit")
    commit=commit if isinstance(commit,str) and re.fullmatch(r"[a-f0-9]{40,64}",commit) else None
    commit_source=raw.get("commit_source")
    commit_source=commit_source if commit_source in ("git_checkout","operator_declared","unknown") else "unknown"
    return {"state":state,"generated_at":stamp.isoformat(),"version":version(raw.get("version")),
        "standards":standards,"source_commit":commit,"commit_source":commit_source,
        "capabilities":features,"integrations":integrations,"findings":codes,"database":db,"database_schema":schema,
        "source":"private_app_operational_manifest","coverage":"app-reported inventory and check evidence; not independent end-to-end testing"}

def read_standard(root,app,now):
    directory=Path(root)/"storage"
    path=directory/"operational-manifest.json"
    try:
        if path.is_symlink() or directory.is_symlink() or path.stat().st_size>32768:return {"state":"invalid"}
        with path.open(encoding="utf-8") as f:raw=json.load(f)
        return project_standard(raw,app,now)
    except FileNotFoundError:return {"state":"not_collected"}
    except (OSError,ValueError,TypeError,AttributeError):return {"state":"unavailable"}

def read_chat_inventory(now):
    # Existing public Fresh Chat endpoint; fixed origin, no credentials,
    # no redirects and bounded response. It describes source declarations only.
    try:
        with httpx.Client(timeout=httpx.Timeout(5.0,connect=2.0),follow_redirects=False,trust_env=False) as client:
            with client.stream("GET","https://chat.freshcrackers.cz/fresh-manifest.json",headers={"Accept":"application/json"}) as response:
                if response.status_code!=200:return {"state":"unavailable","http_status":response.status_code}
                data=bytearray()
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data)>65536:return {"state":"invalid"}
        raw=json.loads(data)
        app=raw.get("application")
        features=raw.get("features")
        stamp=timestamp(raw.get("generated_at"))
        if raw.get("schema")!="fresh-app-manifest/1" or not isinstance(app,dict) or app.get("service")!="fresh-ai-chat" or app.get("environment")!="production" or not isinstance(features,dict) or not stamp or not 0<=(datetime.now(timezone.utc)-stamp).total_seconds()<=1800:
            return {"state":"invalid"}
        caps={k:("declared_enabled" if v else "declared_disabled") for k,v in features.items() if k in APP_FEATURES["fresh-chat"].split() and type(v) is bool}
        return {"state":"partial","generated_at":stamp.isoformat(),"version":version(app.get("version")),
                "capabilities":caps,"source":"fresh_chat_public_inventory",
                "coverage":"declared feature flags only; runtime evidence is in connections, operations and errors"}
    except (httpx.HTTPError,ValueError,TypeError,AttributeError):return {"state":"unavailable"}

def read_application_manifest(root,app,now):
    if app=="karel":return read_karel_manifest(root,now)
    result=read_standard(root,app,now)
    if app=="fresh-chat" and result["state"]=="not_collected":return read_chat_inventory(now)
    return result
