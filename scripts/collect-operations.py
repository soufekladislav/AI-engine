"""One private host-side collector; no web endpoints and no application imports.

Run from the Engine virtualenv: python scripts/collect-operations.py --apply
Optional --config /private/ops-collect.json (see example).
Default roots are exact sibling domain directories, checked before access.
"""
import argparse,json,os,re,sys
from pathlib import Path
from datetime import datetime,timedelta,timezone
from zoneinfo import ZoneInfo
from dotenv import dotenv_values
from sqlalchemy import create_engine,URL,inspect,text
from sqlalchemy.engine import make_url

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from app.internal_operations import APPS,SOURCES,ERROR_STATES,code,save_snapshot
from app.diagnostic_log import read_errors
from app.karel_manifest import save_feedback
from app.operational_manifest import read_application_manifest

def app_database(app,root,env):
    raw=env.get("DATABASE_URL") if app!="fresh-chat" else None
    if raw:
        url=make_url(raw)
        if url.get_backend_name() in ("mysql","mariadb"):
            return url.set(drivername="mysql+pymysql")
        if url.get_backend_name()!="sqlite":raise ValueError("Unsupported database")
        p=Path(url.database or "")
        return sqlite_url(root/p)
    prefix="CHAT_DB_" if app=="fresh-chat" else "DB_"
    name=env.get(prefix+"NAME");user=env.get(prefix+"USER")
    if name and user:
        return URL.create("mysql+pymysql",username=user,password=env.get(prefix+"PASSWORD") or env.get(prefix+"PASS") or "",
                          host=env.get(prefix+"HOST") or "localhost",port=int(env.get(prefix+"PORT") or 3306),
                          database=name,query={"charset":"utf8mb4"})
    fallback={"boban":env.get("DATABASE_PATH") or "webbooster.db","eda":"instance/eda.db","karel":"storage/karel2.db"}
    if app in fallback:return sqlite_url(root/fallback[app])
    raise ValueError("Database not configured")

def sqlite_url(path):
    path=path.resolve(strict=True)
    if not path.is_file():raise ValueError("SQLite file missing")
    return URL.create("sqlite",database=path.as_uri(),query={"mode":"ro","uri":"true"})

def db_engine(url):
    kw={"connect_args":{"connect_timeout":5,"read_timeout":12,"write_timeout":5}} if url.get_backend_name()=="mysql" else {}
    return create_engine(url,pool_pre_ping=True,**kw)

def as_time(v,tz):
    try:
        dt=v if isinstance(v,datetime) else datetime.fromisoformat(str(v))
        if dt.tzinfo is None:dt=dt.replace(tzinfo=tz)
        return dt.astimezone(timezone.utc)
    except (ValueError,TypeError):return None

def table_snapshot(conn,spec,now,tz):
    name,status,candidates,kind,metrics,meaning=spec
    base={"table":name,"meaning":meaning}
    inspector=inspect(conn)
    if not inspector.has_table(name):return {**base,"state":"missing_table"}
    cols={c["name"]:c["type"] for c in inspector.get_columns(name)}
    times=[x for x in candidates if x in cols]
    if not times or status not in cols:return {**base,"state":"missing_columns"}
    # All identifiers derive exclusively from immutable source declarations.
    q=lambda x:conn.dialect.identifier_preparer.quote(x)
    tm=q(times[0]) if len(times)==1 else "COALESCE("+",".join(map(q,times))+")"
    cutoff=(now-timedelta(hours=24)).astimezone(tz).replace(tzinfo=None)
    end=now.astimezone(tz).replace(tzinfo=None)
    # Boban stores ISO strings (with T), others primarily native SQL timestamps.
    if "CHAR" in str(cols[times[0]]).upper() or "TEXT" in str(cols[times[0]]).upper():
        tm="REPLACE("+tm+",'T',' ')"
    params={"cutoff":cutoff.strftime("%Y-%m-%d %H:%M:%S"),"end":end.strftime("%Y-%m-%d %H:%M:%S.%f")}
    where=f" WHERE {tm}>=:cutoff AND {tm}<=:end"
    grouped=conn.execute(text(f"SELECT {q(status)},COUNT(*) FROM {q(name)}"+where+f" GROUP BY {q(status)} LIMIT 64"),params).all()
    total=int(conn.execute(text(f"SELECT COUNT(*) FROM {q(name)}"+where),params).scalar() or 0)
    states={}
    for state,count in grouped:
        k=code(state);states[k]=states.get(k,0)+int(count)
    selected=[f"{tm} AS event_time",f"{q(status)} AS event_state"]
    if kind and kind in cols:selected.append(f"{q(kind)} AS operation")
    if "id" in cols:selected.append(f"{q('id')} AS local_id")
    for x in metrics:
        if x in cols:selected.append(q(x))
    def extract(rows):
        out=[]
        for row in rows:
            t=as_time(row["event_time"],tz)
            if not t or not now-timedelta(hours=24)<=t<=now:continue
            item={"time":t.isoformat(),"status":code(row["event_state"])}
            if "operation" in row:item["operation"]=code(row["operation"])
            if type(row.get("local_id")) is int:item["local_id"]=row["local_id"]
            for x in metrics:
                v=row.get(x)
                if type(v) is int and 0<=v<=1000000000:item[x]=v
            out.append(item)
        return out
    stmt=f"SELECT {','.join(selected)} FROM {q(name)}"
    out=extract(conn.execute(text(stmt+where+f" ORDER BY {tm} DESC LIMIT 50"),params).mappings())
    error_params=dict(params)
    error_where=where
    if meaning!="incidents":
        names=[]
        for i,state in enumerate(sorted(ERROR_STATES)):
            n=f"err{i}";names.append(":"+n);error_params[n]=state
        predicate=f"LOWER({q(status)}) IN ({','.join(names)})"
        if meaning=="project_events":
            predicate+=" OR "+" OR ".join(f"LOWER({q(status)}) LIKE :suffix{i} ESCAPE '!'" for i in range(4))
            for i,suffix in enumerate(("failed","error","failure","rejected")):error_params[f"suffix{i}"]="%!_"+suffix
        error_where+=" AND ("+predicate+")"
    error_total=int(conn.execute(text(f"SELECT COUNT(*) FROM {q(name)}"+error_where),error_params).scalar() or 0)
    errors=extract(conn.execute(text(stmt+error_where+f" ORDER BY {tm} DESC LIMIT 100"),error_params).mappings())
    return {**base,"state":"ok","time_fields":times,"total":total,"statuses":states,"counts_truncated":sum(states.values())!=total,
            "rows":out,"detail_truncated":total>len(out),"error_rows":errors,"error_total":error_total,
            "error_detail_truncated":error_total>len(errors)}


def load_app_config(config):
    if config is None:return {}
    with Path(config).open(encoding="utf-8") as f:obj=json.load(f)
    if not isinstance(obj,dict) or set(obj)-set(APPS):raise ValueError("Unknown app in config")
    for key,value in obj.items():
        if not isinstance(value,dict) or set(value)-{"root","log_files","timezone","enabled"}:raise ValueError("Invalid app config")
        if "root" in value and not Path(value["root"]).is_absolute():raise ValueError("Absolute root required")
    return obj

def collect(app,conf,now):
    domain=APPS[app][1]
    root=Path(conf.get("root") or (ROOT if app=="ai-engine" else ROOT.parent/domain))
    payload={"state":"not_collected","database_state":"not_collected","log_state":"not_collected",
             "window":{"from":(now-timedelta(hours=24)).isoformat(),"to":now.isoformat()},"tables":[],"logs":[]}
    if conf.get("enabled") is False:payload["state"]="disabled";return payload
    if not root.is_dir():payload["state"]="root_missing";return payload
    root=root.resolve()
    try:
        tz=ZoneInfo(conf.get("timezone","UTC"))
        env=dotenv_values(root/".env",interpolate=False) if (root/".env").is_file() else {}
    except (OSError,ValueError,KeyError):payload["state"]="configuration_error";return payload
    version=env.get("APP_VERSION")
    if not version:
        # Read only fixed source files, without importing or starting applications.
        version_files={"ai-engine":"app/diagnostics.py","fresh-chat":"app.py","boban":"app.py"}
        path=version_files.get(app)
        if path:
            try:
                with (root/path).open(encoding="utf-8") as f:header=f.read(16384)
                match=re.search(r'^\s*(?:APP_VERSION|VERSION)\s*=\s*[\x27\x22]([0-9.]+)[\x27\x22]',header,re.M)
                if match:version=match.group(1)
            except OSError:pass
    if isinstance(version,str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}(?:[-.][A-Za-z0-9.-]{1,20})?",version):payload["version"]=version
    # Engine uses its current runtime database configuration. All other
    # databases use only that application's local .env, never Engine's env.
    try:
        if app=="ai-engine":
            from app.db import engine as write_engine
            # Separate read pool: never return a read-only MariaDB session to the Engine write pool.
            url=write_engine.url
            if url.get_backend_name()=="sqlite":url=sqlite_url(root/Path(url.database))
            eng=db_engine(url)
        else:eng=db_engine(app_database(app,root,env))
        try:
            with eng.connect() as conn:
                if conn.dialect.name=="mysql":conn.exec_driver_sql("SET SESSION TRANSACTION READ ONLY")
                for spec in SOURCES[app]:
                    try:payload["tables"].append(table_snapshot(conn,spec,now,tz))
                    except Exception as exc:payload["tables"].append({"table":spec[0],"meaning":spec[-1],"state":"unavailable","error_category":type(exc).__name__})
        finally:
            eng.dispose()
        payload["database_state"]="ok" if all(t["state"]=="ok" for t in payload["tables"]) else "partial"
    except Exception as exc:
        payload["database_state"]="unavailable";payload["database_error"]=type(exc).__name__
    # Read only exact configured local files. Default candidates are common
    # Passenger/PHP logs under each approved application directory.
    configured_log=env.get("FRESH_DIAGNOSTIC_LOG_FILE")
    explicit_logs="log_files" in conf or bool(configured_log)
    log_files=conf.get("log_files",[configured_log] if configured_log else ["stderr.log","error_log","error.log","logs/error.log"])
    if not isinstance(log_files,list) or len(log_files)>8:payload["log_state"]="configuration_error"
    else:
        for i,value in enumerate(log_files):
            try:
                p=Path(value);p=p if p.is_absolute() else root/p
                if not p.is_file():
                    if explicit_logs:payload["logs"].append({"log":f"log_{i+1}","state":"not_found","errors":[]})
                    continue
                data=read_errors(str(p.absolute()),now,limit=100,tz_name=str(tz))
                data["log"]=f"log_{i+1}"
                for field in ("errors","undated_sample"):
                    if field in data:data[field]=[{k:v for k,v in x.items() if k!="fingerprint"} for x in data[field]]
                payload["logs"].append(data)
            except (OSError,ValueError,TypeError):payload["logs"].append({"log":f"log_{i+1}","state":"not_available","errors":[]})
        payload["log_state"]=("ok" if all(x["state"]=="ok" for x in payload["logs"]) else "partial") if payload["logs"] else "not_found"
    payload["functional_manifest"]=read_application_manifest(root,app,now)
    if payload["functional_manifest"].get("version"):
        payload["version"]=payload["functional_manifest"]["version"]
    payload["state"]="ok" if payload["database_state"]=="ok" and payload["log_state"]=="ok" else "partial"
    return payload

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--config")
    parser.add_argument("--app",choices=list(APPS))
    parser.add_argument("--apply",action="store_true",help="Save snapshots in Engine (otherwise preview only)")
    args=parser.parse_args()
    conf=load_app_config(args.config or (ROOT/"ops-collect.json" if (ROOT/"ops-collect.json").is_file() else None))
    from app.db import SessionLocal,engine
    from app.models import InternalOperationsSnapshot
    if args.apply:InternalOperationsSnapshot.__table__.create(engine,checkfirst=True)
    now=datetime.now(timezone.utc)
    for app in APPS:
        if args.app and app!=args.app:continue
        try:p=collect(app,conf.get(app,{}),now)
        except Exception as exc:p={"state":"unavailable","database_state":"unavailable","log_state":"unknown","error_category":type(exc).__name__}
        if args.apply:
            try:
                with SessionLocal() as db:save_snapshot(db,app,p,now)
            except Exception as exc:print(app,"write_failed",type(exc).__name__);continue
        print(app,p["state"],"db="+p.get("database_state","unknown"),"logs="+p.get("log_state","unknown"))
    if args.apply:
        try:
            from app.internal_operations import inventory
            with SessionLocal() as db:
                save_feedback(ROOT,inventory(db,now),now)
        except Exception as exc:
            print("karel feedback export failed",type(exc).__name__)
if __name__=="__main__":main()
