"""Build the reviewed current Engine source overlay, without secrets or runtime data."""
from pathlib import Path
import hashlib,json,re,zipfile,subprocess
root=Path(__file__).resolve().parents[1]
files=["flask_app.py","app/promo_credits.py","docs-fresh-chat-launch.md","app/news_ephemeral.py","docs-fresh-news-ephemeral.md","app/providers/openai_compat.py","app/config.py","app/models.py","app/accounts.py","app/engine.py","app/cost_models.py","app/cost_accounting.py","app/search_tools.py","app/providers/messages.py","app/diagnostics.py","app/diagnostic_share.py","app/diagnostic_events.py","app/diagnostic_mcp.py","app/diagnostic_log.py","app/internal_operations.py","app/operational_manifest.py","scripts/collect-operations.py","ops-collect.example.json","scripts/report-diagnostic-log.py","app/templates/diagnostics.html","app/developer_api.py","app/chat_usage.py","developer_api.md","docs-search-deployment.md","app/chat_billing.py","app/fresh_work.py","app/fresh_key.py","app/templates/account_fresh_key.html","app/templates/account.html","app/templates/account_base.html","docs-chat-billing-pilot.md","docs-fresh-key-work-pilot.md","docs-fresh-account-chat-migration.md",".env.example","app/fresh_feedback.py","app/templates/fresh_feedback.html","app/templates/base.html","app/static/fresh-feedback.js","app/static/fresh-feedback.css","app/static/fresh-feedback-page.css"]
files += ["app/media_api.py","app/media_queue.py","app/media_config.py","app/media_optimizer.py",
          "scripts/fresh_media_worker.py","app/templates/account_media.html","app/customer_ux.py",
          "app/templates/account_settings.html","app/templates/account_login.html","app/static/customer-ux.css",
          "app/static/library/fresh-design/v1/tokens.css","requirements.txt","docs-fresh-media-pilot.md",
          "docs-fresh-media-workflow.md","docs-account-ux-47.md"]
# 0.8.23: model registry, routing policy, provider adapters and additive
# model_routes migration. Keep the existing cumulative overlay intact.
files += ["app/model_admin.py", "app/model_policy.py", "app/routing_intent.py",
          "app/router.py", "app/routing_trace.py", "app/routing_knowledge.py",
          "app/capabilities.py", "app/provider_guard.py",
          "app/providers/anthropic.py", "app/providers/gemini.py",
          "app/schema_upgrade.py", "fresh-ai-engine-schema.sql",
          "app/static/fresh-ai-engine-schema.sql", "app/templates/models.html",
          "app/templates/job_detail.html", "app/static/admin-ux.css",
          "docs-adaptive-router-56.md"]
files += ["app/model_catalog.py", "app/seed.py", "app/worker.py", "docs-model-catalog-56.md"]
files += ["docs-model-management-0825.md"]
files += ["app/analytics.py", "app/templates/admin_analytics.html", "docs-analytics.md"]
files += ["app/task_workflows.py","app/templates/task_workflows.html"]
files += ["app/voice.py", "docs-fresh-voice-pilot.md"]
assert len(files) == len(set(files))
version=re.search(r"^VERSION = ['\"]([^'\"]+)['\"]",(root/"app/diagnostics.py").read_text(),re.M).group(1)
assert re.fullmatch(r"\d+\.\d+\.\d+",version)
dest=root/"download";dest.mkdir(exist_ok=True)
archive=dest/"fresh-ai-engine.zip"
with zipfile.ZipFile(archive,"w",zipfile.ZIP_DEFLATED) as z:
    for name in files:
        p=root/name
        if p.suffix==".py":compile(p.read_text(),name,"exec")
        z.write(p,name)
digest=hashlib.sha256(archive.read_bytes()).hexdigest()
manifest={"version":version,"archive":archive.name,"sha256":digest,"kind":"source-overlay","source_commit":subprocess.check_output(["git","rev-parse","HEAD"],cwd=root,text=True).strip(),"files":files}
(dest/"manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+"\n")
with zipfile.ZipFile(archive) as z:assert z.testzip() is None and sorted(z.namelist())==sorted(files)

