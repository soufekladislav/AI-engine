"""Customer navigation and settings. No remote calls for the sidebar."""
import secrets
from flask import abort, redirect, render_template, request, session
from werkzeug.security import generate_password_hash
from app.accounts import admin_suspended, authenticate, balance, utcnow
from app.db import SessionLocal
from app.models import AccountPasswordReset, CustomerAccount, ExternalIdentity
from app import fresh_account


def register_customer_ux(app, customer_required):
    @app.context_processor
    def customer_navigation():
        aid = session.get("customer_account_id")
        if not aid or not request.path.startswith("/account"):
            return {}
        with SessionLocal() as db:
            account = db.get(CustomerAccount, aid)
            if not account or not account.active or admin_suspended(db, aid):
                return {}
            return {"nav_account_email": account.email, "nav_credit_balance": balance(db, aid)}

    @app.route("/account/settings", methods=["GET", "POST"])
    @customer_required
    def customer_settings():
        aid = session["customer_account_id"]
        with SessionLocal() as db:
            account = db.get(CustomerAccount, aid)
            if not account or not account.active or admin_suspended(db, aid):
                abort(403)
            linked = db.get(ExternalIdentity, aid) is not None
            if request.method == "POST":
                expected = session.get("account_settings_csrf", "")
                supplied = request.form.get("csrf", "")
                if not expected or not secrets.compare_digest(expected.encode(), supplied.encode()):
                    abort(403)
                # The central account is authoritative even when its connector is unavailable.
                if linked:
                    abort(403)
                current = request.form.get("current_password", "")
                new = request.form.get("new_password", "")
                confirm = request.form.get("password_confirm", "")
                if len(current) > 1024 or not authenticate(db, account.email, current):
                    error = "Současné heslo není správné."
                elif not 10 <= len(new) <= 256:
                    error = "Nové heslo musí mít 10 až 256 znaků."
                elif new != confirm:
                    error = "Nová hesla se neshodují."
                elif current == new:
                    error = "Nové heslo musí být jiné než současné."
                else:
                    account.password_hash = generate_password_hash(new)
                    reset = db.get(AccountPasswordReset, aid)
                    if reset:
                        reset.used_at = utcnow()
                    db.commit()
                    session.clear()
                    return redirect("/account/login?password_changed=1", code=303)
            else:
                error = None
            csrf = session.setdefault("account_settings_csrf", secrets.token_urlsafe(32))
            return render_template("account_settings.html", account=account, linked=linked,
                                   csrf=csrf, error=error,
                                   central_url=fresh_account.base_url() + "/muj-ucet/edit-account/"), 400 if error else 200
