"""Internal Fresh applications: one operator-controlled local collector.
No app imports, HTTP discovery, customer content, or arbitrary query execution.
Each source is a fixed projection of an existing task/operations table.
"""
import json,re
from datetime import datetime,timezone,timedelta
from sqlalchemy import select
from app.models import InternalOperationsSnapshot

APPS={
    "ai-engine":("Fresh AI Engine","aiengine.freshcrackers.cz"),
    "ema":("Ema / Fresh Hub","hub.freshcrackers.cz"),
    "linda":("Linda","socialmedia.freshcrackers.cz"),
    "boban":("Boban","webbooster.freshcrackers.cz"),
    "eda":("Eda","finance.freshcrackers.cz"),
    "karel":("Karel","ai-coder.freshcrackers.cz"),
    "viki":("Viki","e-commerce.freshcrackers.cz"),
    "fresh-chat":("Fresh Chat","chat.freshcrackers.cz"),
}
# table, status column, time candidates (prefer latest state), type column,
# optional numeric metrics, interpretation. Never select arbitrary text.
SOURCES={
 "ema":[("ops_job_runs","state",("finished_at","started_at"),"name",("processed","failed"),"job_runs"),
        ("assistant_message_attempts","state",("created_at",),None,(),"assistant_attempts"),
        ("ops_incidents","category",("occurred_at",),"endpoint",(),"incidents")],
 "linda":[("task_queue","status",("updated_at","finished_at","created_at"),"type",("attempts","progress"),"jobs")],
 "boban":[("jobs","status",("updated_at","finished_at","created_at"),"job_type",("attempts",),"jobs"),
          ("engine_runs","status",("created_at",),"task_type",("http_status","latency_ms"),"engine_runs")],
 "eda":[("agent_jobs","status",("updated_at","finished_at","created_at"),"job_type",(),"jobs"),
        ("agent_actions","status",("updated_at","executed_at","created_at"),"action_type",(),"actions"),
        ("sync_logs","status",("created_at",),"integration",("items",),"sync_runs"),
        ("diagnostic_events","level",("created_at",),None,("duration_ms",),"diagnostic_events")],
 "karel":[("tasks","status",("updated_at","completed_at","created_at"),None,(),"task_states"),
          ("project_events","event_type",("created_at",),None,(),"project_events")],
 "viki":[("woo_product_map","sync_status",("updated_at","last_synced_at"),None,(),"product_sync_states"),
         ("woo_category_map","sync_status",("updated_at","last_synced_at"),None,(),"category_sync_states")],
 "fresh-chat":[("chat_requests","state",("updated_at","created_at"),None,(),"chat_requests")],
 "ai-engine":[("jobs","status",("finished_at","created_at"),"operation",("latency_ms","input_tokens","output_tokens"),"engine_jobs")],
}
# No client names, message contents, project identifiers or provider response bodies.
# Labels are machine-oriented state codes, not free-form descriptions.
ERROR_STATES = frozenset({"failed","failure","error","errored","unknown","cancelled","canceled","blocked","timeout","timed_out","rejected","dead","dead_letter","critical","fatal","exception","warning","warn","partial","unavailable"})

def code(value):
    value=str(value or "")
    return value if re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_.-]{0,59}",value) else "other"

def aware(dt):
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)

def save_snapshot(db,app,payload,now=None):
    if app not in APPS:raise ValueError("Unknown internal app")
    now=now or datetime.now(timezone.utc)
    encoded=json.dumps(payload,ensure_ascii=False)
    if len(encoded.encode("utf-8"))>300000:raise ValueError("Snapshot too large")
    row=db.get(InternalOperationsSnapshot,app)
    if row is None:
        row=InternalOperationsSnapshot(app_code=app)
        db.add(row)
    row.collected_at=now
    row.payload_json=encoded
    db.commit()

def inventory(db,now=None,source=""):
    now=now or datetime.now(timezone.utc)
    rows={r.app_code:r for r in db.scalars(select(InternalOperationsSnapshot)).all()}
    out=[]
    for app,(name,domain) in APPS.items():
        if source and source!=app:continue
        row=rows.get(app)
        item={"app":app,"name":name,"origin":"https://"+domain,"state":"not_collected","last_collected_at":None}
        if row:
            t=aware(row.collected_at)
            item["last_collected_at"]=t.isoformat()
            age=(now-t).total_seconds()
            if age<0 or age>=86400:item["state"]="expired"
            else:
                try:p=json.loads(row.payload_json)
                except (ValueError,TypeError):p={}
                if not isinstance(p,dict):p={}
                item.update(state="stale" if age>900 else p.get("state","unknown"),collection_state=p.get("state","unknown"),
                            database_state=p.get("database_state","unknown"),log_state=p.get("log_state","unknown"),
                            version=p.get("version"),tables=[{k:v for k,v in x.items() if k not in ("rows","error_rows")} for x in p.get("tables",[]) if isinstance(x,dict)],
                            database_error_count_sample=sum(len(x.get("error_rows",[])) for x in p.get("tables",[]) if isinstance(x,dict)),
                            database_error_count_reported=sum(x.get("error_total",0) for x in p.get("tables",[]) if isinstance(x,dict) and type(x.get("error_total")) is int),
                            error_count_sample=sum(len(x.get("errors",[])) for x in p.get("logs",[]) if isinstance(x,dict)),
                            undated_error_count_sample=sum(len(x.get("undated_sample",[])) for x in p.get("logs",[]) if isinstance(x,dict)))
        item["functional_manifest"]={"state":"not_collected" if item["state"]!="expired" else "stale"}
        if row and item["state"] not in ("expired","not_collected"):
            from app.karel_manifest import timestamp
            manifest=p.get('functional_manifest')
            if isinstance(manifest,dict):
                stamp=timestamp(manifest.get('generated_at'))
                if stamp and (now-stamp).total_seconds()>1800:
                    item['functional_manifest']={'state':'stale','generated_at':stamp.isoformat()}
                else:
                    # Snapshot contains only the collector's allowlisted projection.
                    item['functional_manifest']=manifest
            else:
                item['functional_manifest']={'state':'not_collected'}
        out.append(item)
    return out

def operations(db,now=None,source="",limit=10,offset=0,errors_only=False):
    now=now or datetime.now(timezone.utc)
    if source and source not in APPS:return {"state":"not_applicable","apps":[]}
    items=inventory(db,now,source)
    for item in items:
        if item["state"] in ("expired","not_collected"):continue
        row=db.get(InternalOperationsSnapshot,item["app"])
        try:p=json.loads(row.payload_json)
        except (ValueError,TypeError):continue
        if not isinstance(p,dict):continue
        # The snapshot has a rolling 24-hour window at collection time. Trim
        # detail rows to the reader's current window too. Counts are labelled
        # as of collection time, not falsely advertised as real-time counts.
        cutoff=now-timedelta(hours=24)
        def recent(rows,key):
            result=[]
            for x in rows:
                try:t=aware(datetime.fromisoformat(x[key]))
                except (ValueError,TypeError,KeyError):continue
                if cutoff<=t<=now:result.append(x)
            return result
        logs=[]
        for log in p.get("logs",[]):
            values=recent(log.get("errors",[]),"time")
            logs.append({**{k:v for k,v in log.items() if k!="errors"},
                         "errors":values[offset:offset+limit],"sample_total":len(values),
                         "next_offset":offset+limit if offset+limit<len(values) else None})
        item["logs"]=logs
        item["snapshot_window"]=p.get("window")
        tables=[]
        for tab in p.get("tables",[]):
            if not isinstance(tab,dict):continue
            base={k:v for k,v in tab.items() if k not in ("rows","error_rows")}
            if errors_only:
                if isinstance(tab.get("error_rows"),list):
                    values=recent(tab["error_rows"],"time")
                    base["error_coverage"]="dedicated_sample"
                else:
                    values=recent(tab.get("rows",[]),"time")
                    values=[v for v in values if tab.get("meaning")=="incidents" or str(v.get("status","")).lower() in ERROR_STATES or (tab.get("meaning")=="project_events" and str(v.get("status","")).lower().endswith(("_failed","_error","_failure","_rejected")))]
                    base["error_coverage"]="legacy_sample"
            else:
                values=recent(tab.get("rows",[]),"time")
            tables.append({**base,"rows":values[offset:offset+limit],"sample_total":len(values),
                           "next_offset":offset+limit if offset+limit<len(values) else None})
        item["tables"]=tables
    return {"apps":items,"scope":"first-party Fresh deployments only; latest bounded local snapshot; table counts as of collection time"}
