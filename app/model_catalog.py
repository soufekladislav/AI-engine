"""Read-only provider discovery and reviewed price/lifecycle reference.

Supplier listings prove visibility, not ability to generate text. No discovered
ID, price or page change can silently enable a paid route or change its tariff.
"""
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from html.parser import HTMLParser
import json
import re
import time

import httpx
from sqlalchemy import select, update, func, case
from app.models import RuntimeSetting, ModelRoute, Job, JobAttempt, JobFeedback
from app.cost_models import AttemptCostRecord
from app.model_policy import MODEL_PRESETS

PROVIDERS = ("openai", "anthropic", "gemini", "deepseek")
REVIEWED = "2026-12-17"
PRICE_URLS = {
    "openai": "https://developers.openai.com/api/docs/pricing",
    "anthropic": "https://platform.claude.com/docs/en/about-claude/pricing",
    "gemini": "https://aistudio.google.com/docs/pricing",
    "deepseek": "https://api-docs.deepseek.com/quick_start/pricing/",
}
EOL_URLS = {
    "openai": "https://developers.openai.com/api/docs/deprecations",
    "anthropic": "https://platform.claude.com/docs/en/about-claude/model-deprecations",
    "gemini": "https://aistudio.google.com/docs/deprecations",
    "deepseek": PRICE_URLS["deepseek"],
}
OFFICIAL_BASE = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "deepseek": "https://api.deepseek.com",
}
# Standard text per 1M USD. DeepSeek peak noncached; tiered introductory
# offers deliberately not treated as universal prices.
EXTRA = [
    ("openai", "gpt-5.6-luna", 3, .20, 1.20),
    ("openai", "gpt-6-astra", 5, 10, 50),
    ("openai", "gpt-6.2-astra", 5, 8, 40),
    ("anthropic", "claude-fable-5-2", 5, 8, 40),
    ("anthropic", "claude-haiku-5-5", 3, .10, .50),
    ("gemini", "gemini-3.5-flash-lite", 3, .30, 2.50),
    ("gemini", "gemini-3.6-flash", 4, .75, 3.75),
    ("gemini", "gemini-4-carbon", 5, 4, 20),
    ("gemini", "gemini-4-neon", 5, 3, 15),
    ("gemini", "gemini-4-hydrogen", 4, 1.50, 7.50),
    ("deepseek", "deepseek-flash", 4, .30, 1.20),
    ("deepseek", "deepseek-v4-pro", 5, 1.32, 3.96),
]
# Exact documented API shutdowns; aliases which still forward are advisory.
LIFECYCLE = {
    ("anthropic", "claude-sonnet-4-5"): ("2026-11-30", "claude-sonnet-5-5", "shutdown"),
    ("anthropic", "claude-sonnet-4-5-20250929"): ("2026-11-30", "claude-sonnet-5-5", "shutdown"),
    ("anthropic", "claude-opus-4-5"): ("2027-01-22", "claude-opus-5-5", "shutdown"),
    ("anthropic", "claude-opus-4-5-20251101"): ("2027-01-22", "claude-opus-5-5", "shutdown"),
    ("gemini", "gemini-2.5-flash"): ("2026-12-01", "gemini-3.5-flash-lite", "alias"),
    ("deepseek", "deepseek-v4-flash"): ("", "deepseek-flash", "alias"),
    ("deepseek", "deepseek-v4-flash-vision-exp"): ("", "deepseek-flash", "alias"),
    ("openai", "gpt-5.6-luna"): ("", "gpt-6-luna", "recommendation"),
}
MODEL_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,119}\Z")
MAX_IDS = 250
QUEUE_KEY = "model_catalog:verify_queue"
LIMIT_BULK = 20  # bounded explicit test batch, NOT a limit on active routes


def now():
    return datetime.now(timezone.utc)


def reference_catalog(today=None):
    today = today or now().date().isoformat()
    entries = [dict(p) for p in MODEL_PRESETS]
    for provider, model, quality, inp, out in EXTRA:
        if model == "gemini-3.6-flash" and today >= "2027-01-01":
            inp, out = 1.50, 7.50
        entries.append(dict(provider=provider, model_name=model, quality=quality,
                            input_price=inp, output_price=out, label=model,
                            capabilities="text,general,chat,analysis,marketing,seo,coding"))
    for entry in entries:
        entry.update(source=PRICE_URLS[entry["provider"]], reviewed=REVIEWED)
        entry["note"] = "Standard, krátký kontext; bez cache a dalších poplatků."
        if entry["provider"] == "deepseek":
            entry["note"] = "Špička, vstup bez cache; mimo špičku nižší cena."
        if entry["model_name"] == "gemini-3.6-flash":
            entry["note"] = "Od 1. 1. 2027: $1,50 / $7,50."
        if entry["model_name"] == "claude-haiku-5-5":
            entry["note"] = "Do 100 000 vstupních tokenů; nad limit $0,50 / $2,50."
    return {(p["provider"], p["model_name"]): p for p in entries}


def lifecycle(provider, model, today=None, db=None, manual_entries=None):
    entry = LIFECYCLE.get((provider, model))
    if manual_entries is None:
        manual_entries = read(db.get(RuntimeSetting, f"model_catalog:life:{provider}")) if db is not None else {}
    manual = manual_entries.get(model)
    if isinstance(manual, list) and len(manual) == 3:
        entry = manual
    if not entry:
        return None
    date, replacement, kind = entry
    expired = bool(date and date <= (today or now().date().isoformat()))
    return dict(date=date, replacement=replacement, kind=kind, source=EOL_URLS[provider],
                status=("shutdown" if expired else "retiring") if kind == "shutdown" else kind,
                manual=bool(manual))


def retired_for_provider(provider, model, adapter, db=None, manual_entries=None):
    # Proxies may use different IDs/lifecycles. Never apply official endpoint
    # shutdown dates to an independently configured compatible server.
    info = lifecycle(provider, model, db=db, manual_entries=manual_entries)
    return bool(info and info["status"] == "shutdown"
                and getattr(adapter, "base_url", "").rstrip("/") == OFFICIAL_BASE.get(provider))


def keys():
    return [f"model_catalog:list:{p}" for p in PROVIDERS] + [
        f"model_catalog:{kind}:{p}" for p in PROVIDERS for kind in ("price", "eol")
        if not (p == "deepseek" and kind == "eol")]


def initialize(db):
    for key in [*keys(), QUEUE_KEY, *(f"model_catalog:life:{p}" for p in PROVIDERS)]:
        if db.get(RuntimeSetting, key) is None:
            db.add(RuntimeSetting(key=key, value="{}"))


def read(row):
    try:
        value = json.loads(row.value) if row else {}
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


def lock(db, key):
    # Explicit SQLite write lock; MariaDB row lock. All settings are seeded.
    if db.get_bind().dialect.name == "sqlite":
        db.execute(update(RuntimeSetting).where(RuntimeSetting.key == key)
                   .values(value=RuntimeSetting.value, updated_at=RuntimeSetting.updated_at))
    return db.scalar(select(RuntimeSetting).where(RuntimeSetting.key == key).with_for_update()
                     .execution_options(populate_existing=True))


def save(row, value):
    row.value = json.dumps(value, ensure_ascii=True, separators=(",", ":"))


def due(state, stamp):
    try:
        last = datetime.fromisoformat(state.get("checked", ""))
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        age = stamp - last
        return age >= timedelta(hours=24) or (state.get("requested") and age >= timedelta(minutes=2))
    except (TypeError, ValueError):
        return True


def request_refresh(db):
    for key in keys():
        row = lock(db, key)
        if row:
            state = read(row)
            state["requested"] = True
            save(row, state)
    db.commit()


def fetch_ids(provider, adapter, client):
    """Bounded pagination, credentials in headers; partial lists are explicit."""
    url = adapter.base_url.rstrip("/") + "/models"
    headers = {"Authorization": "Bearer " + adapter.api_key}
    params = {}
    if provider == "anthropic":
        headers = {"x-api-key": adapter.api_key, "anthropic-version": adapter.version}
        params = {"limit": 100}
    if provider == "gemini":
        headers = {"x-goog-api-key": adapter.api_key}
        params = {"pageSize": 100}
    ids = set()
    for _ in range(3):
        response = client.get(url, headers=headers, params=params)
        response.raise_for_status()
        data = response.json()
        rows = data.get("models" if provider == "gemini" else "data")
        if not isinstance(rows, list) or any(not isinstance(item, dict) for item in rows):
            raise ValueError("invalid catalog")
        for item in rows:
            name = item.get("name" if provider == "gemini" else "id")
            if provider == "gemini":
                if "generateContent" not in item.get("supportedGenerationMethods", []):
                    continue
                name = name.removeprefix("models/") if isinstance(name, str) else None
            if isinstance(name, str) and MODEL_RE.fullmatch(name):
                ids.add(name)
        token = data.get("nextPageToken") if provider == "gemini" else (
            data.get("last_id") if provider == "anthropic" and data.get("has_more") else None)
        if len(ids) > MAX_IDS:
            return sorted(ids)[:MAX_IDS], False
        if not token:
            complete = not (provider == "anthropic" and data.get("has_more")) and not data.get("has_more")
            return sorted(ids), complete
        params["pageToken" if provider == "gemini" else "after_id"] = token
    return sorted(ids)[:MAX_IDS], False


class _VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = 0
        self.parts = []
    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.skip += 1
    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self.skip:
            self.skip -= 1
    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def source_digest(url, client):
    # No credentials on official documentation requests. Never accept pricing
    # extracted heuristically from HTML. A changed document requires review.
    deadline = time.monotonic() + 10
    body = bytearray()
    with client.stream("GET", url, headers={"Accept": "text/html,text/plain"}) as response:
        response.raise_for_status()
        for block in response.iter_bytes():
            body.extend(block)
            if len(body) > 2_500_000 or time.monotonic() > deadline:
                raise ValueError("document limit")
    parser = _VisibleText()
    parser.feed(body.decode("utf-8", errors="replace"))
    contents = " ".join(" ".join(parser.parts).split())
    if len(contents) < 100:
        raise ValueError("empty document")
    return sha256(contents.encode()).hexdigest()


def sync_one(db, providers=None, client_factory=httpx.Client):
    """One due read-only resource per existing cron tick. No extra threads."""
    if providers is None:
        from app.providers import build_providers
        providers = build_providers()
    stamp = now()
    for key in keys():
        state = read(db.get(RuntimeSetting, key))
        if not due(state, stamp):
            continue
        row = lock(db, key)
        if row is None:
            continue
        state = read(row)
        if not due(state, stamp):
            db.rollback()
            continue
        state.update(checked=stamp.isoformat(), requested=False, status="checking")
        save(row, state)
        db.commit()
        _, kind, provider = key.split(":")
        try:
            if kind == "list":
                adapter = providers.get(provider)
                if not adapter or not adapter.available():
                    state["status"] = "no_key"
                else:
                    with client_factory(timeout=httpx.Timeout(4, connect=2), follow_redirects=False) as client:
                        ids, complete = fetch_ids(provider, adapter, client)
                    state.update(ids=ids, complete=complete, success=stamp.isoformat(), status="ok" if complete else "partial")
            else:
                url = (PRICE_URLS if kind == "price" else EOL_URLS)[provider]
                with client_factory(timeout=httpx.Timeout(5, connect=2), follow_redirects=False) as client:
                    digest = source_digest(url, client)
                if state.get("digest") != digest:
                    state["review"] = True
                # First successful download is a baseline, not confirmation of prices.
                state.update(digest=digest, success=stamp.isoformat(), status="ok")
        except (httpx.HTTPError, ValueError, TypeError, OSError, AttributeError):
            state["status"] = "error"  # preserve previous successful snapshot; no raw exception/key
        row = lock(db, key)
        current = read(row)
        if current.get("checked") == stamp.isoformat():
            state["requested"] = bool(current.get("requested"))
            save(row, state)
            db.commit()
        else:
            db.rollback()
        return key
    return None


def view(db, routes):
    reference = reference_catalog()
    current = {(r.provider, r.model_name): r for r in routes}
    states = {p: read(db.get(RuntimeSetting, f"model_catalog:list:{p}")) for p in PROVIDERS}
    documents = {p: {k: read(db.get(RuntimeSetting, f"model_catalog:{'price' if p == 'deepseek' else k}:{p}"))
                     for k in ("price", "eol")} for p in PROVIDERS}
    manual_life = {p: read(db.get(RuntimeSetting, f"model_catalog:life:{p}")) for p in PROVIDERS}
    candidates = []
    for p in PROVIDERS:
        ids = set(states[p].get("ids", [])) | {name for prov, name in reference if prov == p}
        for name in sorted(ids):
            if (p, name) in current:
                continue
            preset = reference.get((p, name))
            candidates.append(dict(provider=p, model_name=name, preset=preset,
                                   listed=name in states[p].get("ids", []), lifecycle=lifecycle(p, name, manual_entries=manual_life[p])))
    candidates.sort(key=lambda c: (not bool(c["preset"]), c["provider"], c["model_name"]))
    return dict(reference=reference, states=states, documents=documents, candidates=candidates,
                lifecycle={r.id: lifecycle(r.provider,r.model_name,manual_entries=manual_life.get(r.provider,{})) for r in routes},
                queue=read(db.get(RuntimeSetting, QUEUE_KEY)))


def metrics(db):
    """Thirty-day aggregate of real operation; tests are not quality evidence."""
    since = now() - timedelta(days=30)
    a, c, j = JobAttempt, AttemptCostRecord, Job
    rows = db.execute(select(a.route_code, func.count(), func.sum(case((a.status == "success", 1), else_=0)),
        func.avg(case((a.latency_ms > 0, a.latency_ms))), func.avg(c.cost_usd), func.count(c.cost_usd))
        .join(j, a.job_id == j.id).outerjoin(c, c.attempt_id == a.id)
        .where(j.source != "admin-model-test", j.created_at >= since, a.created_at >= since,
               a.status.in_(("success", "failed", "invalid_output"))).group_by(a.route_code)).all()
    result = {code: dict(samples=n, success=ok, latency=lat, cost=cost, cost_samples=cost_n)
              for code,n,ok,lat,cost,cost_n in rows}
    for code,n,accepted in db.execute(select(j.selected_route_code, func.count(),
        func.sum(case((JobFeedback.outcome == "accepted", 1), else_=0)))
        .join(j, JobFeedback.job_id == j.id)
        .where(j.source != "admin-model-test", j.status == "completed", JobFeedback.created_at >= since)
        .group_by(j.selected_route_code)):
        result.setdefault(code, {}).update(feedback=n, accepted=accepted)
    return result


def queue_verifications(db, selections, providers, *, activate_on_success=False):
    from app.model_admin import route_revision, test_in_progress
    if not 1 <= len(selections) <= LIMIT_BULK:
        raise ValueError(f"Vyber 1 až {LIMIT_BULK} neaktivní modely.")
    if len(set(selections)) != len(selections):
        raise ValueError("Duplicitní model.")
    row = lock(db, QUEUE_KEY)
    state = read(row)
    if state.get("pending") or state.get("running"):
        raise ValueError("Předchozí dávka se ještě zpracovává.")
    pending = []
    for model_id in selections:
        route = db.get(ModelRoute, model_id, populate_existing=True)
        adapter = providers.get(route.provider) if route else None
        if (not route or route.enabled or route.archived_at is not None or route.provider == "mock" or
                test_in_progress(route) or not adapter or not adapter.available() or
                retired_for_provider(route.provider, route.model_name, adapter, db=db) or
                not (route.input_usd_per_million > 0 or route.output_usd_per_million > 0)):
            raise ValueError("Vybraný model nelze ověřit. Zkontroluj dostupnost, cenu a stav.")
        pending.append(dict(id=route.id, name=route.model_name, revision=route_revision(route), activate=bool(activate_on_success)))
    save(row, dict(pending=pending, results=[], created=now().isoformat()))
    db.commit()


def run_one_verification(db, providers=None):
    """Claim at most one probe; no automatic retry after crash."""
    from app.model_admin import verify_route
    if providers is None:
        from app.providers import build_providers
        providers = build_providers()
    before = read(db.get(RuntimeSetting, QUEUE_KEY))
    if not before.get("pending") and not before.get("running"):
        return False
    row = lock(db, QUEUE_KEY)
    if row is None:
        return False
    state = read(row)
    running = state.get("running")
    if running:
        try:
            age = now() - datetime.fromisoformat(running["started"])
        except (ValueError, KeyError, TypeError):
            age = timedelta(hours=1)
        if age < timedelta(minutes=10):
            db.rollback()
            return False
        state.setdefault("results", []).append(dict(name=running["name"], status=409,
            message="Přerušené ověření; bez automatického opakování."))
        state.pop("running", None)
    if not state.get("pending"):
        save(row, state)
        db.commit()
        return False
    item = state["pending"].pop(0)
    item["started"] = now().isoformat()
    state["running"] = item
    save(row, state)
    db.commit()
    try:
        if item.get("activate"):
            status, message, job_id = verify_route(db, item["id"], item["revision"], providers, activate_on_success=True)
        else:
            status, message, job_id = verify_route(db, item["id"], item["revision"], providers)
    except Exception:
        status, message, job_id = 500, "Ověření přerušeno; bez automatického opakování.", None
    db.rollback()
    row = lock(db, QUEUE_KEY)
    state = read(row)
    if state.get("running", {}).get("started") == item["started"]:
        state.pop("running", None)
        state.setdefault("results", []).append(dict(name=item["name"], status=status,
                                                    message=message, job_id=job_id))
        save(row, state)
        db.commit()
    else:
        db.rollback()
    return True


def acknowledge_document(db, provider, kind, expected):
    if provider not in PROVIDERS or kind not in ("price", "eol"):
        raise ValueError("Neznámý zdroj.")
    if provider == "deepseek":
        kind = "price"
    row = lock(db, f"model_catalog:{kind}:{provider}")
    state = read(row)
    if not expected or expected != state.get("digest"):
        raise ValueError("Zdroj se mezitím změnil. Obnov stránku.")
    state["review"] = False
    state["acknowledged"] = now().isoformat()
    save(row, state)
    db.commit()


def set_lifecycle_override(db, route, kind, shutdown_date, replacement):
    """Admin-reviewed exact model lifecycle, no untrusted URL or scraped date."""
    if route.provider not in PROVIDERS:
        raise ValueError("Nepodporovaný poskytovatel.")
    row = lock(db, f"model_catalog:life:{route.provider}")
    state = read(row)
    if kind == "clear":
        state.pop(route.model_name, None)
    else:
        if kind not in ("shutdown", "alias", "recommendation"):
            raise ValueError("Neznámý typ životního cyklu.")
        shutdown_date = str(shutdown_date or "").strip()
        replacement = str(replacement or "").strip()
        if kind == "shutdown" and not shutdown_date:
            raise ValueError("Potvrzené ukončení potřebuje datum z oficiální dokumentace API.")
        if shutdown_date:
            try:
                if date.fromisoformat(shutdown_date).isoformat() != shutdown_date:
                    raise ValueError
            except ValueError:
                raise ValueError("Datum musí být ve formátu RRRR-MM-DD.")
        if replacement and (not MODEL_RE.fullmatch(replacement) or replacement == route.model_name):
            raise ValueError("Zadej odlišný přesný model ID náhrady.")
        if len(state) >= 100 and route.model_name not in state:
            raise ValueError("Dosažen limit 100 ručních záznamů poskytovatele.")
        state[route.model_name] = [shutdown_date, replacement, kind]
    save(row, state)
    db.commit()


def cancel_pending(db):
    row = lock(db, QUEUE_KEY)
    state = read(row)
    count = len(state.get("pending", []))
    state["pending"] = []
    save(row, state)
    db.commit()
    return count


def stage_reference(db, provider, model, expected_price, providers):
    """Stage an exact reviewed preset, no network/activation, preserve existing route."""
    from app.model_admin import create_route
    preset = reference_catalog().get((provider, model))
    if not preset or expected_price != f"{preset['input_price']:g}/{preset['output_price']:g}":
        raise ValueError("Referenční cena se změnila nebo chybí; obnov seznam.")
    adapter = providers.get(provider)
    if not adapter or not adapter.available():
        raise ValueError("Nejdříve nastav API klíč poskytovatele.")
    if retired_for_provider(provider, model, adapter, db=db):
        raise ValueError("Model je v oficiálním API ukončen.")
    route = db.scalar(select(ModelRoute).where(ModelRoute.provider == provider, ModelRoute.model_name == model))
    if route:
        # Never silently change existing prices or resurrect archived routes.
        if route.archived_at is not None:
            raise ValueError("Model je archivovaný. Nejdříve jej obnov.")
        if route.enabled or (route.input_usd_per_million, route.output_usd_per_million) != (
                preset["input_price"], preset["output_price"]):
            raise ValueError("Model už existuje s vlastním nastavením. Použij jeho řádek.")
        return route
    return create_route(db, preset, price_source="catalog_reference_" + preset["reviewed"])


def maintain_registry(db, providers=None):
    """Free maintenance: archive confirmed official retirements, stage listed reviewed
    models for configured official endpoints. Never re-enable, replace prices or call
    generation. Existing/manual archived routes retain their identity and history.
    """
    from sqlalchemy.exc import IntegrityError
    from app.model_admin import create_route
    if providers is None:
        from app.providers import build_providers
        providers = build_providers()
    overrides = {p: read(db.get(RuntimeSetting, f"model_catalog:life:{p}")) for p in PROVIDERS}
    rows = db.scalars(select(ModelRoute)).all()
    pairs = {(r.provider, r.model_name) for r in rows}
    archived = 0
    staged = 0
    stamp = now()
    for r in rows:
        if r.archived_at is None and retired_for_provider(r.provider, r.model_name, providers.get(r.provider),
                manual_entries=overrides.get(r.provider, {})):
            # Compare-and-set: do not overwrite concurrent operator edits.
            result = db.execute(update(ModelRoute).where(ModelRoute.id == r.id,
                    ModelRoute.archived_at.is_(None), ModelRoute.updated_at == r.updated_at)
                .values(enabled=False, archived_at=stamp, verification_state="pending", verified_at=None,
                        updated_at=stamp))
            archived += result.rowcount or 0
    reference = reference_catalog()
    for p in PROVIDERS:
        adapter = providers.get(p)
        if (not adapter or not adapter.available() or
                getattr(adapter, "base_url", "").rstrip("/") != OFFICIAL_BASE[p]):
            continue
        state = read(db.get(RuntimeSetting, f"model_catalog:list:{p}"))
        if state.get("status") not in ("ok", "partial"):
            continue
        try:
            seen = datetime.fromisoformat(state["success"])
            if seen.tzinfo is None:
                seen = seen.replace(tzinfo=timezone.utc)
            if stamp - seen > timedelta(days=2):
                continue
        except (ValueError, KeyError, TypeError):
            continue
        for model in state.get("ids", []):
            pair = (p, model)
            preset = reference.get(pair)
            if not preset or pair in pairs or retired_for_provider(p, model, adapter,
                    manual_entries=overrides[p]):
                continue
            try:
                with db.begin_nested():
                    create_route(db, preset, price_source="catalog_reference_" + preset["reviewed"])
                pairs.add(pair)
                staged += 1
            except (IntegrityError, ValueError):
                # A concurrent admin/worker import won; do not overwrite it.
                continue
    db.commit()
    return dict(archived=archived, staged=staged)
