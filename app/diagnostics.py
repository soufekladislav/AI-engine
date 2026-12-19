"""Privacy-conscious, authenticated application manifest and support bundle."""
import hashlib
import io
import json
import os
import platform
import re
import zipfile
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
from sqlalchemy import select, func, or_
from app.config import APP_ROOT, get_settings
from app.models import (Job, JobAttempt, ModelRoute, RuntimeSetting, CapabilityDefinition, FreshKeyAppBinding, FreshKeyIdentity, FreshKeyProject, FreshKeyLocalProject, FreshKeyProjectBinding, FreshKeyProjectConnection, FreshKeyOAuthCredential, RoutingDecision)
from app.providers import build_providers
from app.routing_knowledge import effective_model_profile
from app.multimodal import available_capabilities
from app.provider_guard import all_provider_guards
from app.admin_alerts import list_admin_alerts
from app.fresh_key import provider_status

VERSION = '0.8.30'
EXTS = {'.py', '.html', '.css', '.js', '.json', '.md', '.txt', '.ini'}
EXCLUDED = {'.env', '.db', '.sqlite', '.sqlite3', 'stderr.log', 'stdout.log', '.htaccess'}
MAX_FILE = 300_000


def _safe_json(raw, default=None):
    """Best-effort parser for legacy/truncated diagnostic JSON.

    Diagnostics must never make the application unavailable merely because an
    older DB row contains malformed JSON.
    """
    if raw in (None, ""):
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default

def inventory():
    files = []
    for p in APP_ROOT.rglob('*'):
        if not p.is_file() or p.is_symlink():
            continue
        rel = p.relative_to(APP_ROOT)
        if any(x in {'__pycache__', '.git', 'venv', '.venv', 'node_modules', 'tmp'} for x in rel.parts):
            continue
        if p.name in EXCLUDED or p.name.startswith('.env') or p.suffix in {'.pyc', '.log', '.zip'}:
            continue
        if p.suffix not in EXTS or p.stat().st_size > MAX_FILE:
            continue
        files.append({'path': rel.as_posix(), 'bytes': p.stat().st_size,
                      'sha256': hashlib.sha256(p.read_bytes()).hexdigest()})
    return sorted(files, key=lambda x:x['path'])

def report(db, include_jobs=True):
    settings = get_settings()
    providers = build_providers()
    routes = db.scalars(select(ModelRoute).order_by(ModelRoute.priority.desc())).all()
    summary = [{'status': state, 'count': count} for state, count in db.execute(
        select(Job.status, func.count(Job.id)).group_by(Job.status)).all()]
    generated_utc = datetime.now(timezone.utc)
    media_caps = available_capabilities()
    image_ops = ("image.generate", "image_generation.generate")
    image_success = int(db.scalar(select(func.count(Job.id)).where(
        Job.operation.in_(image_ops), Job.status == "completed", Job.result_type == "image", Job.result_validated.is_(True)
    )) or 0)
    image_failed = int(db.scalar(select(func.count(Job.id)).where(Job.operation.in_(image_ops), Job.status == "failed")) or 0)
    image_legacy_misroutes = int(db.scalar(select(func.count(Job.id)).where(
        Job.operation.in_(image_ops), Job.status == "completed", Job.result_type != "image"
    )) or 0)
    last_image = db.scalar(select(Job).where(Job.operation.in_(image_ops)).order_by(Job.created_at.desc()).limit(1))
    last_image_trace = _safe_json(last_image.routing_decision.trace_json, {}) if last_image and last_image.routing_decision else {}
    last_asset = (last_image_trace or {}).get("media_asset") or {}
    image_block = media_caps.setdefault("image_generation", {})
    image_block.update({
        "adapter_status": "ready" if image_block.get("enabled") else "not_configured",
        "success_calls": image_success,
        "failed_calls": image_failed,
        "legacy_text_misroutes": image_legacy_misroutes,
        "last_run": ({
            "id": last_image.id,
            "status": last_image.status,
            "source": last_image.source,
            "capability": last_image.task_type,
            "operation": last_image.operation,
            "provider": last_image.provider,
            "model": last_image.model_name,
            "result_type": last_image.result_type,
            "mime_type": last_asset.get("mime_type"),
            "width": last_asset.get("width"),
            "height": last_asset.get("height"),
            "size_bytes": last_asset.get("size_bytes"),
            "cost_usd": float(last_image.estimated_cost_usd or 0),
            "cost_source": last_asset.get("cost_source"),
            "latency_ms": last_image.latency_ms,
            "error_category": (last_image.error or "").split(":", 1)[0][:60] or None,
            "created_at": last_image.created_at.isoformat() if last_image.created_at else None,
        } if last_image else None),
    })
    guard_states = all_provider_guards(db, list(providers.keys()))
    file_inventory = inventory()
    data = {
        'schema_version': 2, 'engine_version': VERSION,
        'generated_at': generated_utc.isoformat(),
        'generated_at_prague': generated_utc.astimezone(ZoneInfo('Europe/Prague')).isoformat(),
        'timezone_display': 'Europe/Prague',
        'runtime': {'python': platform.python_version(), 'platform': platform.system(),
                    'database_driver': db.bind.dialect.name, 'store_payloads': settings.store_payloads,
                    'worker_batch_size': settings.worker_batch_size, 'job_timeout_seconds': settings.job_timeout_seconds,
                    'log_preview_chars': settings.log_preview_chars},
        'providers': {name: {'configured': bool(p.available()), 'guard': guard_states.get(name, {'state':'closed'})} for name,p in providers.items()},
        'fresh_key': {
            'enabled': True,
            'ema_work': {'enabled': bool(settings.fresh_key_work_enabled),
                         'service_configured': len(settings.fresh_key_ema_service_secret)>=32,
                         'origin_configured': settings.fresh_key_ema_origin=="https://hub.freshcrackers.cz"},
            'providers': provider_status(),
            'counts': {
                'app_bindings': int(db.scalar(select(func.count(FreshKeyAppBinding.id))) or 0),
                'identities': int(db.scalar(select(func.count(FreshKeyIdentity.id))) or 0),
                'links': int(db.scalar(select(func.count(FreshKeyProject.id)).where(FreshKeyProject.active.is_(True))) or 0),
                'projects': int(db.scalar(select(func.count(FreshKeyProject.id)).where(FreshKeyProject.active.is_(True))) or 0),  # compatibility
                'local_projects': int(db.scalar(select(func.count(FreshKeyLocalProject.id)).where(FreshKeyLocalProject.active.is_(True))) or 0),
                'published_local_bindings': int(db.scalar(select(func.count(FreshKeyProjectBinding.id))) or 0),
                'unlinked_local_projects': max(0,
                    int(db.scalar(select(func.count(FreshKeyLocalProject.id)).where(FreshKeyLocalProject.active.is_(True))) or 0)
                    - int(db.scalar(select(func.count(FreshKeyProjectBinding.id))) or 0)
                ),
                'connections': int(db.scalar(select(func.count(FreshKeyProjectConnection.id)).where(FreshKeyProjectConnection.status != 'deleted')) or 0),
                'oauth_credentials': int(db.scalar(select(func.count(FreshKeyOAuthCredential.id)).where(FreshKeyOAuthCredential.status == 'connected')) or 0),
            },
            'secrets_exported': False,
            'model': 'shared identity + project linking + memberships + project-bound external connections; employee work data stays in each app',
        },
        'routes': [{'code':r.code, 'provider':r.provider, 'model':r.model_name,
                    'enabled':r.enabled, 'quality':r.quality, 'priority':r.priority,
                    'capabilities':r.capabilities, 'input_usd_per_million':r.input_usd_per_million,
                    'output_usd_per_million':r.output_usd_per_million,
                    'routing_profile': effective_model_profile(r),
                    'reasoning_profile': r.reasoning_profile or 'auto',
                    'verification_state': r.verification_state or 'legacy',
                    'verified_at': r.verified_at.isoformat() if r.verified_at else None,
                    'archived_at': r.archived_at.isoformat() if r.archived_at else None} for r in routes],
        'capability_definitions': [{'code':c.code, 'label':c.label, 'description':c.description,
                                    'enabled': (
                                        bool(media_caps.get('image_generation',{}).get('openai')) if c.code == 'image_generation' else
                                        bool(media_caps.get('image_understanding',{}).get('openai')) if c.code == 'image_understanding' else
                                        c.enabled
                                    ), 'priority':c.priority,
                                    'match_phrases':_safe_json(c.phrases_json, [])}
                                   for c in db.scalars(select(CapabilityDefinition)).all()],
        'media_capabilities': media_caps,
        'router': {'version': '2.4.0', 'normal_single_shot': True, 'structured_recovery': True,
                   'provider_failover': True, 'max_provider_failover_calls': 4,
                   'max_invalid_content_attempts': 2, 'provider_guard': True, 'circuit_breaker': True,
                   'fail_safe_history': True, 'default_quality': 'auto',
                   'contextual_intent': True, 'adaptive_reasoning': True, 'dynamic_model_registry': True,
                   'policy': 'text: one primary route with bounded failover; media: operation-first dispatch to capability-specific adapters only'},
        'runtime_settings': {r.key: r.value for r in db.scalars(select(RuntimeSetting)).all()
                             if r.key in {'queue_paused'}},
        'job_summary': summary,
        'admin_alerts': [{k:v for k,v in a.items() if k not in {'message'}} for a in list_admin_alerts(db)[:10]],
        'files': file_inventory,
        'ui': {'templates': [f['path'] for f in file_inventory if f['path'].startswith('app/templates/')],
               'stylesheets': [f['path'] for f in file_inventory if f['path'].endswith('.css')]},
        'security': {'credentials_exported': False, 'request_bodies_exported': False,
                     'database_exported': False, 'raw_logs_exported': False},
    }
    if include_jobs:
        jobs = db.scalars(select(Job).order_by(Job.created_at.desc()).limit(100)).all()
        data['recent_jobs'] = [dict(id=j.id, status=j.status, source=j.source, task_type=j.task_type, operation=j.operation,
                                    quality=j.quality, provider=j.provider, model=j.model_name,
                                    result_type=j.result_type, schema_id=j.result_schema_id, result_validated=bool(j.result_validated),
                                    route=j.selected_route_code, cost_usd=j.estimated_cost_usd,
                                    latency_ms=j.latency_ms, created_at=j.created_at.isoformat() if j.created_at else None,
                                    error_category= (j.error or '').split(':',1)[0][:60] or None,
                                    routing_decision=_safe_json(j.routing_decision.trace_json, None) if j.routing_decision else None)
                               for j in jobs]
    return data

def support_bundle(db, manifest=None):
    """Source, configuration metadata, sanitized trace; never secret files or raw production logs."""
    out = io.BytesIO()
    manifest = manifest if manifest is not None else report(db)
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('manifest.json', json.dumps(manifest, indent=2, ensure_ascii=False))
        z.writestr('README.txt', 'Support bundle Fresh AI Engine. No API keys, .env, DB, user prompts, raw provider output or raw server logs. Review sources before sharing.\n')
        for f in manifest['files']:
            path = APP_ROOT / f['path']
            # Only ship application source, never arbitrary root text/config files.
            if f['path'].startswith('app/') or f['path'] in {'flask_app.py','cron_worker.py','passenger_wsgi.py','requirements.txt','README.md','readme.md','CHANGELOG.md'}:
                z.write(path, 'source/' + f['path'])
    out.seek(0)
    return out


# Live shared view: an index and bounded branches over the existing job tables.
# Never export raw prompts, responses, account identifiers, context or free-form
# router/provider errors through the bearer link. Public source evidence is
# recorded as a limited projection when the search runs.
LIVE_SECTIONS = ("summary", "overview", "operations", "jobs", "search", "errors", "job", "configuration", "files", "connections", "events", "advisor_runs", "tests")
def _date(value):
    return value.isoformat() if value else None

def _category(value):
    value = str(value or "").split(":", 1)[0].strip()
    return value if re.fullmatch(r"[a-zA-Z0-9_.-]{1,60}", value) else ("unclassified" if value else None)

def _job_row(job, detailed=False):
    trace = _safe_json(job.routing_decision.trace_json, {}) if job.routing_decision else {}
    trace = trace if isinstance(trace, dict) else {}
    row = {
        "id": job.id, "source": job.source, "operation": job.operation,
        "task_type": job.task_type, "status": job.status, "quality": job.quality,
        "provider": job.provider, "model": job.model_name, "route": job.selected_route_code,
        "result_type": job.result_type, "result_validated": bool(job.result_validated),
        "cost_usd": job.estimated_cost_usd, "input_tokens": job.input_tokens,
        "output_tokens": job.output_tokens, "latency_ms": job.latency_ms,
        "created_at": _date(job.created_at), "finished_at": _date(job.finished_at),
        "error_category": _category(job.error),
        "search": trace.get("search_observation") if isinstance(trace.get("search_observation"), dict) else
                  {k: trace["search"].get(k) for k in ("status", "provider", "calls", "cost_usd", "cost_known", "page_read")} if isinstance(trace.get("search"), dict) else None,
    }
    # The only trace fields shared here are generated by the bounded observer,
    # never the full routing trace from legacy rows.
    if not detailed and isinstance(row["search"], dict):
        row["search"] = {k: row["search"].get(k) for k in ("status", "provider", "calls", "reason", "requested", "own_count", "external_count", "discarded_count", "site_origin", "request_id")}
    if detailed:
        row["attempts"] = [
            {"route": a.route_code, "provider": a.provider, "model": a.model_name,
             "status": a.status, "latency_ms": a.latency_ms, "input_tokens": a.input_tokens,
             "output_tokens": a.output_tokens, "cost_usd": a.estimated_cost_usd,
             "error_category": _category(a.error), "created_at": _date(a.created_at)}
            for a in sorted(job.attempts, key=lambda a:a.id)[:20]
        ]
        row["routing"] = {"provider_calls": trace.get("provider_calls"),
                          "fallback_used": trace.get("fallback_used"),
                          "execution_mode": trace.get("execution_mode")}
    return row

def live_manifest(db, section="overview", source="", job_id="", limit=30, offset=0, now=None, include_test=False):
    from app import diagnostic_events as support
    from app import internal_operations as internal
    if section not in LIVE_SECTIONS:
        raise ValueError("Unknown diagnostic section")
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=24)
    filters = [Job.created_at >= cutoff, Job.created_at <= now]
    if source:
        if len(source)>80: raise ValueError("Invalid source")
        filters.append(Job.source == source)
    limit = max(1, min(50, int(limit)))
    offset = max(0, min(10000, int(offset)))
    result = {"schema_version": 3, "engine_version": VERSION, "mode": "live",
              "section": section, "generated_at": now.isoformat(),
              "window": {"from": cutoff.isoformat(), "to": now.isoformat(), "hours": 24},
              "privacy": {"raw_prompts": False, "raw_answers": False, "credentials": False,
                          "test_scope":bool(include_test),"test_texts":bool(include_test),"scope": "Engine jobs and connected application diagnostics; test turns only when explicitly selected"}}
    if section=="summary":
        # Canonical single-document manifest. Internal branch URLs are retained
        # only for programmatic drill-down and existing integrations.
        result["coverage"]={"scope":"all diagnostic categories, not an unrestricted database dump",
                            "local_samples":"all retained local snapshot rows (50 per table, 100 dated errors per log)",
                            "branch_page_limit":limit,"window_hours":24,
                            "pagination":"Branches with next_offset have more records available via the same URL and section/offset. No additional key."}
        for branch in ("overview","connections","operations","jobs","search","errors","events","advisor_runs","configuration","files"):
            try:
                if branch=="operations":
                    result[branch]=internal.operations(db,now,source,100,0)
                else:
                    result[branch]=live_manifest(db,branch,source=source,limit=limit,offset=0,now=now,include_test=include_test)
            except Exception as exc:
                db.rollback()
                result[branch]={"state":"unavailable","error_category":type(exc).__name__}
        # Include the detailed Engine job rows in the canonical manifest,
        # without an individual HTTP peer request for every job UUID.
        try:
            rows=db.scalars(select(Job).where(*filters).order_by(Job.created_at.desc(),Job.id.desc()).limit(limit)).all()
            if "jobs" in result["jobs"]:result["jobs"]["jobs"]=[_job_row(j,True) for j in rows]
        except Exception as exc:
            db.rollback()
            result["jobs"]["detail_state"]={"state":"unavailable","error_category":type(exc).__name__}
        if include_test:
            try:result["tests"]=live_manifest(db,"tests",source=source,limit=limit,now=now,include_test=True)
            except Exception as exc:
                db.rollback()
                result["tests"]={"state":"unavailable","error_category":type(exc).__name__}
        else:result["tests"]={"state":"not_enabled"}
        return result
    if section == "overview":
        rows = db.execute(select(Job.source, Job.status, func.count(Job.id),
                                func.sum(Job.estimated_cost_usd)).where(*filters).group_by(Job.source, Job.status)).all()
        apps = {}
        for app, status, count, cost in rows:
            item = apps.setdefault(app, {"source": app, "jobs": 0, "statuses": {}, "cost_usd": 0.0})
            item["jobs"] += int(count)
            item["statuses"][status] = int(count)
            item["cost_usd"] = round(item["cost_usd"] + float(cost or 0), 8)
        result["applications"] = sorted(apps.values(), key=lambda x:x["source"])
        result["internal_apps"]=internal.inventory(db,now,source if source in internal.APPS else "")
        result["sections"] = {
            "summary":{"section":"summary","description":"Bounded single-file export"},
            "operations":{"section":"operations","filter":"source (internal app code)","pagination":"limit,offset per local sample"},
            "jobs": {"section":"jobs","filter":"source","pagination":"limit,offset"},
            "search": {"section":"search","filter":"source","pagination":"limit,offset"},
            "errors": {"section":"errors","filter":"source","pagination":"limit,offset"},
            "job": {"section":"job","required":"job_id"},
            "configuration": {"section":"configuration"},
            "files": {"section":"files"},
            "connections":{"section":"connections"},
            "events":{"section":"events","filter":"source","pagination":"limit,offset"},
            "advisor_runs":{"section":"advisor_runs","pagination":"limit,offset"},
            **({"tests":{"section":"tests","filter":"source","pagination":"limit,offset"}} if include_test else {}),
        }
        result["navigation"] = "Keep the original bearer URL; append &section=jobs (or another listed section), optionally &source=fresh-advisor, &job_id=... for job, &limit=30&offset=0. No new token needed."
        result["total_jobs"] = sum(x["jobs"] for x in apps.values())
        return result
    if section=="operations":
        result.update(internal.operations(db,now,source,limit,offset))
        return result
    if section=="connections":
        result["internal_apps"]=internal.inventory(db,now)
        result["registered_apps"]=support.app_registry(db)
        result["chat"]=support.chat_branch("connections")
        result["coverage"]={"engine_jobs":"automatic","fresh_key_bindings":"registered not necessarily online","local_events":"requires app reporter","raw_logs":"not exported","functional_manifests":"per-application source projection in internal_apps[].functional_manifest; missing or stale is explicit, declared features are not live verification"}
        return result
    if section in ("events","advisor_runs","tests"):
        if section=="tests" and not include_test:raise PermissionError("Test scope required")
        result["chat"]=support.chat_branch(section,source,job_id,limit,offset,include_test if section=="tests" else False)
        if section=="events":result["application_events"]=support.app_events(db,source,job_id,limit,offset,now)
        return result
    if section == "configuration":
        cfg = report(db, include_jobs=False)
        result["configuration"] = {k:cfg[k] for k in ("runtime","providers","routes","capability_definitions","media_capabilities","router","runtime_settings","fresh_key")}
        return result
    if section == "files":
        result["files"] = inventory()
        return result
    if section == "job":
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", job_id):
            raise ValueError("Invalid job_id")
        job = db.scalar(select(Job).where(*filters,Job.id==job_id))
        result["job"] = _job_row(job, True) if job else None
        if job:
            result["application_events"]=support.app_events(db,source,job_id,limit,offset,now)
            # Source labels can be arbitrary operator-provided names. Join only
            # by the exact unique Engine UUID, not by the label.
            result["chat"]=support.chat_branch("job","",job_id,min(limit,10),offset,include_test)
        return result
    if section == "search":
        filters.append(or_(Job.operation.in_(("chat.auto","search.web")),Job.routing_decision.has(RoutingDecision.trace_json.contains('"search_observation"'))))
    elif section == "errors":
        filters.append(Job.status.in_(("failed","unknown","cancelled","canceled")))
    total = int(db.scalar(select(func.count(Job.id)).where(*filters)) or 0)
    jobs = db.scalars(select(Job).where(*filters).order_by(Job.created_at.desc(),Job.id.desc()).offset(offset).limit(limit)).all()
    result["jobs"] = [_job_row(j, detailed=(section=="search")) for j in jobs]
    if section=="errors":
        from app.diagnostic_log import configured_errors
        result["application_errors"]=support.app_events(db,source,job_id,limit,offset,now,errors_only=True)
        result["chat"]=support.chat_branch("errors",source,job_id,limit,offset,False)
        result["engine_log"]=configured_errors(now=now,limit=limit) if not source or source=="ai-engine" else {"state":"not_applicable"}
        result["internal_logs"]=internal.operations(db,now,source,limit,offset,errors_only=True)
    result["pagination"] = {"total": total, "offset": offset, "limit": limit,
                            "next_offset": offset+limit if offset+limit<total and offset+limit<=10000 else None}
    return result


