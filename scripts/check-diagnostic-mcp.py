#!/usr/bin/env python3
"""Read-only network smoke test. Never output the temporary key or diagnostic contents."""
import argparse
import getpass
import json
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--url",default="https://aiengine.freshcrackers.cz/diagnostics/mcp")
    args=parser.parse_args()
    p=urlsplit(args.url)
    if p.scheme!="https" or not p.hostname or p.username or p.password or p.query or p.fragment:
        parser.error("Use an HTTPS MCP URL without credentials or query parameters")
    opener=urllib.request.build_opener(NoRedirect())
    def rpc(method,params=None):
        body={"jsonrpc":"2.0","id":1,"method":method,"params":params or {}}
        req=urllib.request.Request(args.url,data=json.dumps(body).encode(),headers={"Content-Type":"application/json","Accept":"application/json, text/event-stream"},method="POST")
        with opener.open(req,timeout=25) as response:
            raw=response.read(1200001)
            if len(raw)>1200000:raise RuntimeError('RPC response exceeded limit')
            data=json.loads(raw)
            if "error" in data: raise RuntimeError("RPC rejected")
            return data["result"]
    try:
        info=rpc("initialize",{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"fresh-smoke","version":"1"}})
        print("Transport: OK; protocol:",info.get("protocolVersion"))
        listing=rpc("tools/list")
        if not any(t.get("name")=="read_diagnostics" for t in listing.get("tools",[])):
            raise RuntimeError("Diagnostic tool missing")
        print("Discovery: OK")
        key=getpass.getpass("Temporary MCP key (not echoed): ")
        failed=False
        for section in ("overview","connections","operations","errors"):
            params={"access_key":key,"section":section,"limit":5}
            result=rpc("tools/call",{"name":"read_diagnostics","arguments":params})
            if result.get("isError"):
                print(section+": FAILED (key expired/invalid or section unavailable)")
                failed=True
                continue
            data=result.get("structuredContent",{})
            print(section+": OK; generated_at:",data.get("generated_at","unknown"))
            if section=="operations":
                for app in data.get("apps",[]):
                    print("  "+str(app.get("app","unknown"))+": "+str(app.get("state","unknown"))+
                          "; collected="+str(app.get("last_collected_at","unknown")))
        return 1 if failed else 0
    except urllib.error.HTTPError as ex:
        print("HTTP FAILED:",ex.code)
    except urllib.error.URLError as ex:
        print("Transport FAILED:",type(ex.reason).__name__)
    except Exception as ex:
        print("MCP FAILED:",type(ex).__name__)
    return 1

if __name__=="__main__":
    sys.exit(main())
