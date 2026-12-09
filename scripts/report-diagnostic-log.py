"""Run from a private application directory via cron. No provider calls.
Use existing *app-bound* connector key in environment. No log text uploaded.
"""
import os,sys,json,uuid
from pathlib import Path
from urllib.request import Request,urlopen
from urllib.error import HTTPError,URLError
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.diagnostic_log import configured_errors
def main():
    key=os.environ.get("FRESH_DIAGNOSTIC_CONNECTOR_KEY","")
    root=os.environ.get("FRESH_DIAGNOSTIC_ENGINE_URL","https://aiengine.freshcrackers.cz").rstrip("/")
    if not key or not root.startswith("https://"):raise SystemExit("Missing key or HTTPS Engine URL")
    data=configured_errors(limit=500)
    if data["state"]!="ok":raise SystemExit("Log unavailable: "+data["state"])
    sent=0
    for row in data["errors"]:
        ident=str(uuid.uuid5(uuid.NAMESPACE_URL,row["fingerprint"]+row["time"]+row["category"]))
        payload={"event_id":ident,"kind":"error","status":"failed","error_category":row["category"],"observed_at":row["time"]}
        request=Request(root+"/v1/diagnostics/events",data=json.dumps(payload).encode(),headers={"Content-Type":"application/json","Authorization":"Bearer "+key},method="POST")
        try:
            # No redirects to avoid forwarding the connector credential.
            from urllib.request import build_opener,HTTPRedirectHandler
            class NoRedirect(HTTPRedirectHandler):
                def redirect_request(self,*args,**kwargs):return None
            with build_opener(NoRedirect()).open(request,timeout=5) as response:
                if json.load(response).get("created"):sent+=1
        except (HTTPError,URLError,ValueError):raise SystemExit("Diagnostic delivery failed (check connector binding and endpoint)")
    print("New diagnostic events:",sent)
if __name__=="__main__":main()
