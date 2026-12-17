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
    material = [route.id, route.provider, route.model_name, route.enabled, route.quality,
                route.priority, route.capabilities, route.routing_profile_json,
                route.reasoning_profile, route.input_usd_per_million, route.output_usd_per_million,
                route.verification_state, str(route.verified_at), str(route.updated_at)]
    return hashlib.sha256(json.dumps(material, ensure_ascii=False).encode()).hexdigest()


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


def create_route(db, form):
    values = form_values(form)
    if db.scalar(select(ModelRoute).where(ModelRoute.provider == values["provider"],
                                           ModelRoute.model_name == values["model_name"])):
        raise ValueError("Tento model už v registru existuje. Uprav jeho kartu.")
    row = ModelRoute(code=new_code(values["provider"], values["model_name"]),
                     **values, enabled=False, verification_state="pending")
    db.add(row)
    db.flush()
    from app.cost_accounting import snapshot_route_price
    snapshot_route_price(db, row)
    return row


def update_route(db, row, form):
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
    snapshot_route_price(db, row)
    return row
