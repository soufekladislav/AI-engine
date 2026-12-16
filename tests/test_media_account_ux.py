"""Isolated regression tests for customer settings and the shared sidebar."""
from pathlib import Path
import re
import unittest
from unittest.mock import patch
from flask import Flask, abort, redirect, session
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from werkzeug.security import check_password_hash, generate_password_hash
from app.accounts import manually_verify_account
from app.db import Base
from app.models import CustomerAccount, CreditLedger, ExternalIdentity
from app import customer_ux


class CustomerUXTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.dbpatch = patch.object(customer_ux, "SessionLocal", self.sessions)
        self.dbpatch.start()
        self.addCleanup(self.dbpatch.stop)
        self.addCleanup(self.engine.dispose)
        with self.sessions() as db:
            self.aids = []
            for n, credits in ((1, 23.5), (2, 91.25)):
                a = CustomerAccount(email=f"ux{n}@example.test",
                                    password_hash=generate_password_hash("old-password"))
                db.add(a); db.commit()
                manually_verify_account(db, a.id)
                self.aids.append(a.id)
                db.add(CreditLedger(account_id=a.id, delta_credits=credits,
                                    entry_type="test", reference=f"ux-{n}"))
                db.commit()
            db.add(ExternalIdentity(account_id=self.aids[1], external_user_id="ux-central"))
            db.commit()
        app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1]/"app/templates"))
        app.secret_key = "isolated"
        @app.context_processor
        def support_stub():
            return {"support_form": {"csrf": "", "question": "1+1", "turnstile_site_key": ""}, "support_user_email": ""}
        def guard(view):
            def wrapped():
                if not session.get("customer_account_id"):
                    return redirect("/account/login")
                return view()
            return wrapped
        customer_ux.register_customer_ux(app, guard)
        self.client = app.test_client()

    def login(self, i):
        with self.client.session_transaction() as s:
            s.clear()
            s["customer_account_id"] = self.aids[i]

    def test_nav_and_credit_isolation(self):
        self.assertEqual(self.client.get("/account/settings").status_code, 302)
        self.login(0)
        page = self.client.get("/account/settings").get_data(as_text=True)
        nav = page.split('class="account-work-nav"')[1].split("</nav>")[0]
        paths = re.findall(r'href="([^"]+)"', nav)
        self.assertEqual(paths, ["/account", "/account/costs", "/account/fresh-key",
                                "/account/media", "/account/connectors", "/account/developer-api"])
        self.assertIn("23.50", page)
        self.assertNotIn("91.25", page)
        self.login(1)
        page = self.client.get("/account/settings").get_data(as_text=True)
        self.assertIn("91.25", page)
        self.assertNotIn("23.50", page)
        self.assertIn("/muj-ucet/edit-account/", page)
        self.assertNotIn('name="current_password"', page)

    def test_password_change_guards(self):
        self.login(0)
        self.client.get("/account/settings")
        with self.client.session_transaction() as s:
            csrf = s["account_settings_csrf"]
        data = {"csrf": csrf, "current_password": "old-password",
                "new_password": "new-password", "password_confirm": "new-password"}
        self.assertEqual(self.client.post("/account/settings", data=dict(data, csrf="bad")).status_code, 403)
        self.assertEqual(self.client.post("/account/settings", data=dict(data, current_password="wrong")).status_code, 400)
        self.assertEqual(self.client.post("/account/settings", data=dict(data, password_confirm="different")).status_code, 400)
        self.assertEqual(self.client.post("/account/settings", data=data).status_code, 303)
        with self.sessions() as db:
            self.assertTrue(check_password_hash(db.get(CustomerAccount, self.aids[0]).password_hash, "new-password"))
        with self.client.session_transaction() as s:
            self.assertNotIn("customer_account_id", s)
        self.login(1)
        self.client.get("/account/settings")
        with self.client.session_transaction() as s:
            data["csrf"] = s["account_settings_csrf"]
        self.assertEqual(self.client.post("/account/settings", data=data).status_code, 403)
        with self.sessions() as db:
            self.assertTrue(check_password_hash(db.get(CustomerAccount, self.aids[1]).password_hash, "old-password"))
