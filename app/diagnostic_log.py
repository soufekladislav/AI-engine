"""Read a bounded configured local error log; never return raw lines or paths.
Shared with the standalone operator-installed collector. UTC unless configured.
"""
import os,re,hashlib
from datetime import datetime,timezone,timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
STAMP=re.compile(r"^\[?(\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:\d\d)?|\d\d-[A-Za-z]{3}-\d{4} \d\d:\d\d:\d\d(?: UTC)?)\]?")
ERROR=re.compile(r"\b(?:[A-Za-z][A-Za-z0-9_]{0,50}(?:Error|Exception)|PHP Fatal error|PHP Parse error|PHP Warning|PHP Notice|PHP Deprecated|CRITICAL|ERROR)\b")
FILE=re.compile(r'(?:File ["\x27]| in )[^"\x27\r\n]*[/\\]([A-Za-z0-9_.-]{1,80}\.(?:py|php|js))(?:["\x27], line | on line |:)(\d{1,8})')
def _time(line,tz):
    m=STAMP.match(line)
    if not m:return None
    t=m.group(1)
    try:
        if re.match(r"\d\d-",t):d=datetime.strptime(t.replace(" UTC",""),"%d-%b-%Y %H:%M:%S");d=d.replace(tzinfo=timezone.utc if t.endswith(" UTC") else tz)
        else:
            d=datetime.fromisoformat(t.replace(",","."));d=d if d.tzinfo else d.replace(tzinfo=tz)
        return d.astimezone(timezone.utc)
    except ValueError:return None
def read_errors(path,now=None,limit=30,tz_name="UTC"):
    now=now or datetime.now(timezone.utc)
    try:
        p=Path(path)
        if not p.is_absolute() or p.is_symlink() or not p.is_file():return {"state":"not_available"}
        tz=ZoneInfo(tz_name)
        with p.open("rb") as f:
            size=f.seek(0,2);f.seek(max(0,size-131072))
            data=f.read(131072).decode("utf-8","replace")
        rows=[];current=None;category=None;file=None;line=None;finger=""
        def emit():
            if current and category and now-timedelta(hours=24)<=current<=now:
                rows.append({"time":current.isoformat(),"category":category,"file":file,"line":line,"fingerprint":finger})
        for raw in data.splitlines():
            stamp=_time(raw,tz)
            if stamp:
                emit();current=stamp;category=None;file=None;line=None;finger=hashlib.sha256(raw.encode()).hexdigest()[:32]
            if not current:continue
            match=ERROR.search(raw)
            if match:
                v=match.group().replace(" ",".")
                # Prefer actual exception class over generic log severity.
                if category is None or category in ("ERROR","CRITICAL") or v not in ("ERROR","CRITICAL"):category=v[:60]
            f=FILE.search(raw)
            if f:file=f.group(1);line=int(f.group(2))
        emit()
        return {"state":"ok","tail_bytes":min(size,131072),"truncated":size>131072 or len(rows)>limit,
                "errors":rows[-max(1,min(1000,int(limit))):][::-1]}
    except (OSError,ValueError,KeyError):return {"state":"not_available"}
def configured_errors(now=None,limit=30):
    path=os.getenv("FRESH_DIAGNOSTIC_LOG_FILE","")
    if not path:return {"state":"not_configured"}
    return read_errors(path,now,limit,os.getenv("FRESH_DIAGNOSTIC_LOG_TZ","UTC"))
