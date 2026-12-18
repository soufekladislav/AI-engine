"""Central GA4 settings; no analytics collection or user data in Engine."""
import json
import re
import secrets

from flask import Response, flash, g, jsonify, redirect, render_template, request, session
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.db import SessionLocal
from app.internal_operations import APPS
from app.models import FreshKeyAppBinding, RuntimeSetting

PREFIX = "analytics:ga4:"
APP_CODE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,79}")
MEASUREMENT_ID = re.compile(r"G-[A-Z0-9]{4,32}")
DEFAULT_APPS = {**APPS, "fresh-media": ("Fresh Media", "")}


def canonical_app(code):
    return {"webbooster": "boban", "fresh-ai-chat": "fresh-chat"}.get(code, code)


def registered_apps(db):
    """Reuse the internal app registry and existing Fresh Key registrations."""
    apps = dict(DEFAULT_APPS)
    for code in db.scalars(select(FreshKeyAppBinding.app_code).distinct()):
        if APP_CODE.fullmatch(code):
            code = canonical_app(code)
            apps.setdefault(code, (code.replace("-", " ").title(), ""))
    # Keep configured apps visible even after their last connector is removed.
    for key in db.scalars(select(RuntimeSetting.key).where(RuntimeSetting.key.startswith(PREFIX))):
        code = key[len(PREFIX):]
        if APP_CODE.fullmatch(code):
            apps.setdefault(code, (code.replace("-", " ").title(), ""))
    return apps


def validate_config(measurement_id, enabled):
    measurement_id = (measurement_id or "").strip().upper()
    if measurement_id and not MEASUREMENT_ID.fullmatch(measurement_id):
        raise ValueError("Zadej platné ID měření GA4 ve formátu G-XXXXXXXXXX (nikoliv GTM).")
    if enabled and not measurement_id:
        raise ValueError("Před zapnutím měření vyplň ID GA4.")
    return {"measurement_id": measurement_id, "enabled": bool(enabled)}


def read_config(db, code):
    row = db.get(RuntimeSetting, PREFIX + canonical_app(code))
    if row:
        try:
            value = json.loads(row.value)
            if isinstance(value, dict) and isinstance(value.get("measurement_id"), str) and type(value.get("enabled")) is bool:
                return validate_config(value["measurement_id"], value["enabled"])
        except (ValueError, TypeError):
            pass
    return {"measurement_id": "", "enabled": False}


def save_config(db, code, measurement_id, enabled):
    code = canonical_app(code)
    if code not in registered_apps(db):
        raise ValueError("Neznámá aplikace.")
    value = validate_config(measurement_id, enabled)
    row = db.get(RuntimeSetting, PREFIX + code)
    if row is None:
        row = RuntimeSetting(key=PREFIX + code)
        db.add(row)
    row.value = json.dumps(value, separators=(",", ":"))
    db.commit()
    return value


def client_config(db, code):
    code = canonical_app(code)
    config = read_config(db, code)
    # Disabled IDs stay in admin storage, never activate a client tag.
    return {"app_code": code, "enabled": config["enabled"],
            "measurement_id": config["measurement_id"] if config["enabled"] else None,
            "consent_required": True, "schema_version": 1}


def register_analytics(app, admin_guard, app_guard):
    def page(db, error=None, status=200):
        if not session.get("analytics_csrf"):
            session["analytics_csrf"] = secrets.token_urlsafe(32)
        rows = [dict(code=code, name=name, domain=domain, **read_config(db, code))
                for code, (name, domain) in registered_apps(db).items()]
        response = app.make_response((render_template("admin_analytics.html", rows=rows,
            csrf=session["analytics_csrf"], error=error), status))
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/admin/analytics")
    @admin_guard
    def admin_analytics():
        with SessionLocal() as db:
            return page(db)

    @app.post("/admin/analytics")
    @admin_guard
    def admin_analytics_save():
        expected = session.get("analytics_csrf", "")
        if not expected or not secrets.compare_digest(expected.encode(), request.form.get("csrf", "").encode()):
            return Response("Neplatný formulář. Obnov stránku.", 403)
        with SessionLocal() as db:
            try:
                save_config(db, request.form.get("app_code", ""),
                            request.form.get("measurement_id", ""), request.form.get("enabled") == "1")
            except ValueError as exc:
                db.rollback()
                return page(db, str(exc), 422)
            except SQLAlchemyError:
                db.rollback()
                return Response("Nastavení se nepodařilo uložit. Zkus to znovu.", 503)
        flash("Nastavení měření bylo uloženo.", "success")
        return redirect("/admin/analytics", code=303)

    @app.get("/v1/analytics/config")
    @app_guard
    def analytics_config():
        code = canonical_app(getattr(g, "fresh_key_app_code", ""))
        if getattr(g, "fresh_key_auth_kind", "") == "chat" and code != "fresh-chat":
            return jsonify({"error": "Invalid app for Chat key"}), 403
        with SessionLocal() as db:
            if code not in registered_apps(db):
                return jsonify({"error": "Unknown app"}), 404
            response = jsonify(client_config(db, code))
            response.headers["Cache-Control"] = "no-store"
            return response
