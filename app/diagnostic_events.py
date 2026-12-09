"""Central support telemetry. Read Chat only on requested branches.
Application-local reports use an existing active Fresh Key app-bound connector.
No raw content is accepted by the generic event endpoint.
"""
import json,re,uuid,os
from datetime import datetime,timezone,timedelta
from urllib.parse import urlsplit
import httpx
from sqlalchemy import select,func,delete
from app.config import get_settings
from app.models import Connector,FreshKeyAppBinding,CustomerAccount,DiagnosticAppEvent,JobBilling

def _uuid(value):
    try:return str(uuid.UUID(str(value)))
    except (ValueError,TypeError,AttributeError):return None

def _iso(value):
    return value.isoformat() if value else None

def chat_branch(section,source="",job_id="",limit=30,offset=0,include_test=False):
    key=get_settings().fresh_chat_reporting_secret
    root=os.getenv("FRESH_CHAT_URL","https://chat.freshcrackers.cz").rstrip("/")
    url=urlsplit(root)
    if len(key or "")<32 or url.scheme!="https" or not url.hostname or url.username or url.password or url.query or url.fragment or url.path:
        return {"state":"not_configured"}
    if source not in ("","fresh-chat","fresh-advisor"):return {"state":"not_applicable"}
    try:
        params={"section":section,"source":source,"job_id":job_id,"limit":limit,"offset":offset,"include_test":"1" if include_test else "0"}
        with httpx.Client(timeout=httpx.Timeout(5.0,connect=2.0),follow_redirects=False,trust_env=False) as client:
            response=client.get(root+"/internal/engine/diagnostics",params=params,headers={"Authorization":"Bearer "+key})
        if response.status_code in (401,403):return {"state":"unauthorized","http_status":response.status_code}
        if response.status_code!=200:return {"state":"unavailable","http_status":response.status_code}
        if len(response.content)>1500000:return {"state":"response_too_large"}
        data=response.json()
        if not isinstance(data,dict) or data.get("ok") is not True:return {"state":"unavailable"}
        # Trusted dedicated peer, but do not relay unexpected top-level keys.
        allowed={"version","sites","worker_hosts","public_sources","search","events","runs","pagination","next_offset","runtime_log"}
        out={"state":"ok",**{k:v for k,v in data.items() if k in allowed}}
        if isinstance(out.get("events"),list):
            # Second independent boundary: never relay test fields on normal links,
            # even if a future version of the peer accidentally returns them.
            keys={"source","site_id","request_id","job_id","created_at","stage","status","output_chars",
                  "card_count","card_urls","internet_configured","search_status","local_source_count","test","error_category"}
            if include_test:keys|={"prompt","answer","test_thread_id","answer_truncated","search_query"}
            out["events"]=[{k:v for k,v in r.items() if k in keys and (k not in ("prompt","answer","test_thread_id","answer_truncated","search_query") or r.get("test") is True)}
                           for r in out["events"][:50] if isinstance(r,dict)]
        if isinstance(out.get("runtime_log"),dict):
            log=out["runtime_log"]
            out["runtime_log"]={k:log[k] for k in ("state","tail_bytes","truncated") if k in log}
            out["runtime_log"]["errors"]=[{k:v for k,v in row.items() if k in ("time","category","file","line")} for row in (log.get("errors") or [])[:50] if isinstance(row,dict)]
        return out
    except (httpx.HTTPError,ValueError,TypeError):return {"state":"unavailable"}

def app_registry(db):
    now=datetime.now(timezone.utc)
    rows=db.execute(select(FreshKeyAppBinding.app_code,func.count(Connector.id))
                    .join(Connector,Connector.id==FreshKeyAppBinding.connector_id)
                    .join(CustomerAccount,CustomerAccount.id==Connector.account_id)
                    .where(Connector.active.is_(True),Connector.deleted_at.is_(None),CustomerAccount.active.is_(True),
                           (Connector.expires_at.is_(None)) | (Connector.expires_at>now))
                    .group_by(FreshKeyAppBinding.app_code).order_by(FreshKeyAppBinding.app_code)).all()
    from app.fresh_key import APP_URLS
    result=[]
    for app,n in rows:
        try:
            # Only explicit deployment configuration; never infer a hostname from an app code.
            configured=APP_URLS.get(app,"") or os.getenv("FRESH_KEY_"+app.upper().replace("-","_").replace(".","_")+"_URL","")
            url=urlsplit(configured)
            origin=("https://"+url.hostname) if url.scheme=="https" and url.hostname and not url.username and not url.password and url.port in (None,443) else None
        except ValueError:origin=None
        result.append({"app":app,"active_bound_connectors":int(n),"configured_origin":origin,
                       "origin_source":"fresh_key_configuration" if origin else "unknown"})
    return result

KINDS={"lookup","read","write","render","sync","error","task","health"}
STATUSES={"started","completed","failed","unknown","skipped"}

def normalize_event(data):
    if not isinstance(data,dict):raise ValueError("Invalid event")
    if set(data)-{"event_id","request_id","job_id","kind","status","duration_ms","item_count","error_category","version","observed_at"}:
        raise ValueError("Only bounded metadata is accepted")
    ident=_uuid(data.get("event_id"))
    request_id=_uuid(data.get("request_id")) if data.get("request_id") else None
    job_id=_uuid(data.get("job_id")) if data.get("job_id") else None
    if not ident or (data.get("request_id") and not request_id) or (data.get("job_id") and not job_id):
        raise ValueError("Invalid identifier")
    if data.get("kind") not in KINDS or data.get("status") not in STATUSES:raise ValueError("Invalid kind/status")
    result={"event_id":ident,"request_id":request_id,"job_id":job_id,"kind":data["kind"],"status":data["status"]}
    for key,cap in (("duration_ms",86400000),("item_count",1000000)):
        v=data.get(key)
        if v is not None and (isinstance(v,bool) or not isinstance(v,int) or not 0<=v<=cap):raise ValueError("Invalid count")
        result[key]=v
    for key,pattern in (("error_category",r"[A-Za-z0-9_.-]{1,60}"),("version",r"[0-9]+(?:\.[0-9]+){1,3}(?:[-.][A-Za-z0-9.-]{1,20})?")):
        v=data.get(key)
        if v is not None and (not isinstance(v,str) or not re.fullmatch(pattern,v)):raise ValueError("Invalid metadata")
        result[key]=v
    observed=data.get("observed_at")
    if observed is not None:
        if data["kind"]!="error" or not isinstance(observed,str) or len(observed)>40:raise ValueError("Invalid observed timestamp")
        dt=datetime.fromisoformat(observed.replace("Z","+00:00"))
        if dt.tzinfo is None:raise ValueError("Timezone required")
        result["observed_at"]=dt.astimezone(timezone.utc)
    return result

def ingest(db,connector_id,app,data):
    d=normalize_event(data)
    # No app name, account or actor identifier taken from request body.
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,79}",app):raise ValueError("Invalid app")
    now=datetime.now(timezone.utc)
    observed=d.pop("observed_at",now)
    if not now-timedelta(hours=24)<=observed<=now+timedelta(seconds=30):raise ValueError("Observed timestamp outside window")
    if d["job_id"]:
        bill=db.get(JobBilling,d["job_id"])
        if bill is None or bill.connector_id!=connector_id:raise PermissionError("Job does not belong to connector")
    db.execute(delete(DiagnosticAppEvent).where(DiagnosticAppEvent.created_at<now-timedelta(hours=24)))
    existing=db.get(DiagnosticAppEvent,(connector_id,d["event_id"]))
    if existing:
        db.commit()
        return False
    count=db.scalar(select(func.count(DiagnosticAppEvent.event_id)).where(DiagnosticAppEvent.connector_id==connector_id)) or 0
    if count>=10000:raise OverflowError("Daily telemetry limit")
    db.add(DiagnosticAppEvent(connector_id=connector_id,app_code=app,created_at=min(now,observed),**d))
    db.commit()
    return True

def app_events(db,source="",job_id="",limit=30,offset=0,now=None,errors_only=False):
    now=now or datetime.now(timezone.utc)
    filters=[DiagnosticAppEvent.created_at>=now-timedelta(hours=24),DiagnosticAppEvent.created_at<=now]
    if source:filters.append(DiagnosticAppEvent.app_code==source)
    if job_id:filters.append(DiagnosticAppEvent.job_id==job_id)
    if errors_only:filters.append((DiagnosticAppEvent.kind=="error") | DiagnosticAppEvent.status.in_(("failed","unknown")))
    total=int(db.scalar(select(func.count(DiagnosticAppEvent.event_id)).where(*filters)) or 0)
    rows=db.scalars(select(DiagnosticAppEvent).where(*filters).order_by(DiagnosticAppEvent.created_at.desc(),DiagnosticAppEvent.event_id.desc()).offset(offset).limit(limit)).all()
    return {"events":[{"source":r.app_code,"event_id":r.event_id,"request_id":r.request_id,"job_id":r.job_id,
                       "kind":r.kind,"status":r.status,"duration_ms":r.duration_ms,"item_count":r.item_count,
                       "error_category":r.error_category,"version":r.version,"created_at":_iso(r.created_at)} for r in rows],
            "pagination":{"total":total,"offset":offset,"limit":limit,"next_offset":offset+limit if offset+limit<total else None}}
