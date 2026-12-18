"""Model registry validation; prices are configured base USD / million tokens."""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime, timedelta, timezone
from sqlalchemy import select
from app.models import ModelRoute
from app.model_policy import PROFILES_BY_PROVIDER
from app.routing_knowledge import normalize_route_profile, SKILLS

PROVIDERS = ("openai", "anthropic", "deepseek", "gemini")
TEST_BUDGET_USD = 0.25
TEST_MAX_TOKENS = 4096


def route_revision(route):
    # Reject stale edits without relying on DATETIME precision on MariaDB.
    def stamp(value):
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    material = [route.id, route.provider, route.model_name, route.enabled, route.quality,
                route.priority, route.capabilities, route.routing_profile_json,
                route.reasoning_profile, route.input_usd_per_million, route.output_usd_per_million,
                route.verification_state, stamp(route.verified_at), stamp(route.archived_at), stamp(route.updated_at)]
    return hashlib.sha256(json.dumps(material, ensure_ascii=False).encode()).hexdigest()



def test_in_progress(row):
    if row.verification_state != "testing" or not row.updated_at:
        return False
    stamp = row.updated_at
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - stamp < timedelta(minutes=5)

def new_code(provider, model):
    stem = re.sub(r"[^a-z0-9-]+", "-", model.lower()).strip("-")
    digest = hashlib.sha256(model.encode()).hexdigest()[:10]
    return (provider + "-" + stem)[:68].rstrip("-") + "-" + digest


def _integer(value, name, minimum, maximum):
    try:
        integer = int(value)
    except (ValueError, TypeError):
        raise ValueError(f"{name}: zadej celé číslo.")
    if not minimum <= integer <= maximum:
        raise ValueError(f"{name}: rozsah {minimum}–{maximum}.")
    return integer


def _price(value, name):
    try:
        price = float(str(value).strip().replace(",", "."))
    except (ValueError, TypeError, OverflowError):
        raise ValueError(f"{name}: zadej platnou cenu.")
    if not math.isfinite(price) or not 0 <= price <= 10000:
        raise ValueError(f"{name}: povolená cena je 0–10 000 USD.")
    return price


def form_values(form, row=None):
    provider = row.provider if row else str(form.get("provider", "")).strip()
    model = row.model_name if row else str(form.get("model_name", "")).strip()
    if provider not in PROVIDERS and not (row and provider == "mock"):
        raise ValueError("Vyber podporovaného poskytovatele.")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,119}", model):
        raise ValueError("Model ID: použij přesný identifikátor z API (max. 120 znaků).")
    val = {
        "provider": provider, "model_name": model,
        "quality": _integer(form.get("quality", row.quality if row else 3), "Kvalita", 1, 5),
        "priority": _integer(form.get("priority", row.priority if row else 50), "Priorita", 0, 1000),
        "input_usd_per_million": _price(form.get("input_price", row.input_usd_per_million if row else ""), "Cena vstupu"),
        "output_usd_per_million": _price(form.get("output_price", row.output_usd_per_million if row else ""), "Cena výstupu"),
    }
    caps = str(form.get("capabilities", row.capabilities if row else "text,general,chat")).strip().lower()
    parts = list(dict.fromkeys(c.strip() for c in caps.split(",") if c.strip()))
    if "text" not in parts or len(caps) > 250 or any(not re.fullmatch(r"[a-z][a-z0-9_]{0,49}", c) for c in parts):
        raise ValueError("Schopnosti musejí obsahovat text a být kódy oddělené čárkou (max. 250 znaků).")
    val["capabilities"] = ",".join(parts)
    protocol = str(form.get("reasoning_profile", (row.reasoning_profile or "auto") if row else "auto"))
    if protocol not in ("auto", "provider_default", *PROFILES_BY_PROVIDER.get(provider, ())):
        raise ValueError("Tento profil uvažování není podporovaný vybraným poskytovatelem.")
    val["reasoning_profile"] = protocol
    raw_profile = form.get("routing_profile_json", row.routing_profile_json if row else None)
    if raw_profile is not None and str(raw_profile).strip():
        try:
            raw = json.loads(raw_profile)
            if not isinstance(raw, dict) or not raw or any(k not in SKILLS or type(v) is not int or v not in range(1, 6)
                                                        for k, v in raw.items()):
                raise ValueError
            val["routing_profile_json"] = json.dumps(normalize_route_profile(raw), separators=(",", ":"), sort_keys=True)
        except (ValueError, TypeError):
            raise ValueError("Profil dovedností musí být JSON objekt známých dovedností, hodnoty celá čísla 1–5.")
    else:
        val["routing_profile_json"] = None
    if provider != "mock" and (row is None or form.get("enabled") == "on") and not any(
            val[x] > 0 for x in ("input_usd_per_million", "output_usd_per_million")):
        raise ValueError("Zadej skutečný ceník. Dvě nulové ceny znamenají neznámou cenu.")
    return val


def create_route(db, form, *, price_source="operator_configured"):
    values = form_values(form)
    if db.scalar(select(ModelRoute).where(ModelRoute.provider == values["provider"],
                                           ModelRoute.model_name == values["model_name"])):
        raise ValueError("Tento model už v registru existuje. Uprav jeho kartu.")
    row = ModelRoute(code=new_code(values["provider"], values["model_name"]),
                     **values, enabled=False, verification_state="pending")
    db.add(row)
    db.flush()
    from app.cost_accounting import snapshot_route_price
    snapshot_route_price(db, row, source=price_source)
    return row


def update_route(db, row, form, *, price_source="operator_configured"):
    if form.get("revision") != route_revision(row):
        raise ValueError("Nastavení se mezitím změnilo. Načti aktuální kartu před uložením.")
    if row.verification_state == "testing" and row.updated_at:
        started = row.updated_at
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) - started < timedelta(minutes=5):
            raise ValueError("Ověření probíhá. Zkus změnu po jeho dokončení.")
    values = form_values(form, row)
    enabled = form.get("enabled") == "on"
    if row.archived_at is not None and enabled:
        raise ValueError("Archivovaný model nejprve obnov.")
    policy_changed = values["reasoning_profile"] != (row.reasoning_profile or "auto")
    if row.provider != "mock":
        if policy_changed and enabled:
            raise ValueError("Před změnou způsobu uvažování model vypni a následně ověř.")
        if enabled and not row.enabled and row.verification_state != "passed":
            raise ValueError("Před aktivací model ověř tlačítkem Ověřit.")
    from app.cost_accounting import snapshot_route_price
    snapshot_route_price(db, row)
    for field, value in values.items():
        setattr(row, field, value)
    if policy_changed or row.verification_state == "testing":
        row.verification_state = "pending"
        row.verified_at = None
    row.enabled = enabled
    snapshot_route_price(db, row, source=price_source)
    return row


def verify_route(db, model_id, revision, providers, *, activate_on_success=False):
    """Single exact-route paid probe, shared by manual and queued verification."""
    from sqlalchemy import update
    from app.engine import create_job, execute_job, fail_job_safely
    from app.schemas import EngineRequest
    from app.model_catalog import retired_for_provider
    if db.get_bind().dialect.name == "sqlite":
        db.execute(update(ModelRoute).where(ModelRoute.id == model_id)
                   .values(id=ModelRoute.id, updated_at=ModelRoute.updated_at))
    row = db.scalar(select(ModelRoute).where(ModelRoute.id == model_id).with_for_update()
                    .execution_options(populate_existing=True))
    if row is None:
        return 404, "Model nenalezen.", None
    if row.enabled or row.archived_at is not None or row.provider == "mock" or revision != route_revision(row):
        return 409, "Ověření je určeno pro neaktivní model. Obnov stránku.", None
    if row.verification_state == "testing":
        stamp = row.updated_at
        if stamp and stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        if stamp and datetime.now(timezone.utc) - stamp < timedelta(minutes=5):
            return 409, "Ověření tohoto modelu už probíhá.", None
    provider = providers.get(row.provider)
    if not provider or not provider.available():
        return 422, "Nejdříve nastav API klíč poskytovatele.", None
    if retired_for_provider(row.provider, row.model_name, provider, db=db):
        return 422, "Tento model byl v oficiálním API ukončen.", None
    if not (row.input_usd_per_million > 0 or row.output_usd_per_million > 0):
        return 422, "Nejdříve nastav cenu modelu.", None
    row.verification_state = "testing"
    row.verified_at = None
    row.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(row)
    before = route_revision(row)
    req = EngineRequest(source="admin-model-test", task_type="chat", quality="economy",
                        prompt="Odpověz jediným slovem: OK",
                        max_output_tokens=TEST_MAX_TOKENS, max_cost_usd=TEST_BUDGET_USD)
    job = create_job(db, req, claim_sync=True)
    try:
        job = execute_job(db, job, force_route_code=row.code, allow_disabled_test=True)
    except Exception as exc:
        job = fail_job_safely(db, job, "model_verification_failed", exc)
    job_id = job.id
    completed = (job.status == "completed" and job.result_validated and
                 (getattr(job, "_fresh_output", "") or "").strip().upper() == "OK"
                 and job.selected_route_code == row.code and job.estimated_cost_usd <= TEST_BUDGET_USD)
    db.rollback()
    row = db.scalar(select(ModelRoute).where(ModelRoute.id == model_id).with_for_update()
                    .execution_options(populate_existing=True))
    if row and route_revision(row) == before:
        row.verification_state = "passed" if completed else "failed"
        row.verified_at = datetime.now(timezone.utc) if completed else None
        # The same explicitly authorised probe can activate atomically. Do not
        # activate after a new shutdown notice or a concurrent archive/edit.
        can_activate = (completed and activate_on_success and row.archived_at is None
                        and not retired_for_provider(row.provider, row.model_name, provider, db=db))
        if can_activate:
            row.enabled = True
        db.commit()
        return (200 if completed else 422), (("Model ověřen a aktivován." if can_activate else
                "Model ověřen. Aktivace zůstala vypnutá.") if completed else
                "Ověření se nezdařilo. Zkontroluj cenu, API přístup a detail testu."), job_id
    db.rollback()
    return 409, "Během testu se změnila konfigurace. Ověření zopakuj.", job_id


def model_action(db, row, action, revision, providers):
    """Direct admin actions; history and stable route code remain intact."""
    if revision != route_revision(row):
        raise ValueError("Nastavení se mezitím změnilo. Obnov stránku.")
    if row.provider == "mock":
        raise ValueError("Lokální testovací model se zde nespravuje.")
    from app.model_catalog import retired_for_provider
    retired = retired_for_provider(row.provider, row.model_name, providers.get(row.provider), db=db)
    if action == "archive":
        row.enabled = False
        row.archived_at = datetime.now(timezone.utc)
        row.verification_state = "pending"
        row.verified_at = None
    elif action == "restore":
        if retired:
            raise ValueError("Model je v oficiálním API ukončen. Nejdříve ověř životní cyklus.")
        if row.archived_at is None:
            raise ValueError("Model není archivovaný.")
        row.archived_at = None
        row.enabled = False
        row.verification_state = "pending"
        row.verified_at = None
    elif action == "disable":
        row.enabled = False
        if row.verification_state == "testing":
            row.verification_state = "pending"
            row.verified_at = None
    elif action == "enable":
        adapter = providers.get(row.provider)
        if (row.archived_at is not None or retired or row.verification_state != "passed"
                or not adapter or not adapter.available()
                or not (row.input_usd_per_million > 0 or row.output_usd_per_million > 0)):
            raise ValueError("Model nelze aktivovat bez úspěšného ověření, ceny a dostupného klíče.")
        row.enabled = True
    else:
        raise ValueError("Neznámá akce.")
    row.updated_at = datetime.now(timezone.utc)
    return row
