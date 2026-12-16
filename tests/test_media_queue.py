import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from flask import Flask
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.db import Base
from app.models import CustomerAccount
from app.accounts import manually_verify_account
from app import media_queue as q, media_api


class QueueTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"FRESH_MEDIA_ENABLED": "1",
            "FRESH_MEDIA_SPOOL": self.temp.name,
            "FRESH_MEDIA_PILOT_EMAILS": "one@example.test,two@example.test"})
        self.env.start()
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.patches = [patch.object(q, "SessionLocal", self.sessions), patch.object(media_api, "SessionLocal", self.sessions)]
        for p in self.patches:
            p.start()
        with self.sessions() as db:
            self.accounts = []
            for email in ("one@example.test", "two@example.test"):
                account = CustomerAccount(email=email, password_hash="unused")
                db.add(account)
                db.commit()
                manually_verify_account(db, account.id)
                self.accounts.append(account.id)
        app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / "app/templates"))
        app.secret_key = "isolated-test"
        media_api.register_media(app, lambda view: view)
        self.client = app.test_client()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.engine.dispose()
        self.env.stop()
        self.temp.cleanup()

    def pair(self, index=0, approve=True):
        email = ("one@example.test", "two@example.test")[index]
        response = self.client.post("/v1/media/pair", json={"email": email, "name": "sample", "kind": "wordpress"})
        self.assertEqual(response.status_code, 201)
        pair = response.json
        headers = {"Authorization": "Bearer " + pair["token"]}
        self.assertEqual(self.client.get("/v1/media/pair", headers=headers).json["state"], "pending")
        with self.client.session_transaction() as session:
            session["customer_account_id"] = self.accounts[index]
            session["media_csrf"] = "test-csrf"
        if approve:
            data = {"source_id": pair["id"], "action": "approve", "csrf": "wrong"}
            self.assertEqual(self.client.post("/account/media", data=data).status_code, 403)
            data["csrf"] = "test-csrf"
            self.assertEqual(self.client.post("/account/media", data=data).status_code, 303)
            self.assertEqual(self.client.get("/v1/media/pair", headers=headers).json["state"], "active")
        return pair, headers

    def submit(self, headers):
        buf = io.BytesIO()
        Image.new("RGB", (800, 600), "blue").save(buf, "JPEG", quality=100)
        data = buf.getvalue()
        payload = {"key": "a" * 64, "sha256": hashlib.sha256(data).hexdigest(),
                   "bytes": len(data), "mime": "image/jpeg"}
        res = self.client.post("/v1/media/jobs", headers=headers, json=payload)
        self.assertEqual(res.status_code, 201)
        self.assertEqual(self.client.post("/v1/media/jobs", headers=headers, json=payload).json["id"], res.json["id"])
        return "/v1/media/jobs/" + res.json["id"], data

    def test_roundtrip_isolation_ack(self):
        _, auth = self.pair()
        _, other = self.pair(1)
        url, data = self.submit(auth)
        self.assertEqual(self.client.get(url, headers=other).status_code, 404)
        self.assertEqual(q.worker_once(), "granted")
        self.assertEqual(self.client.post(url + "/upload", headers=auth, data=b"x",
                                          content_type="application/octet-stream").status_code, 400)
        self.assertEqual(self.client.post(url + "/upload", headers=auth, data=data,
                                          content_type="application/octet-stream").status_code, 200)
        self.assertEqual(q.worker_once(), "ready")
        status = self.client.get(url, headers=auth).json
        self.assertEqual((status["width"], status["height"], status["mime"]), (800, 600, "image/jpeg"))
        result = self.client.get(url + "/result", headers=auth)
        self.assertEqual(hashlib.sha256(result.data).hexdigest(), status["sha256"])
        self.assertEqual(self.client.post(url + "/ack", headers=auth, json={"sha256": "bad"}).status_code, 409)
        for _ in range(2):
            self.assertEqual(self.client.post(url + "/ack", headers=auth, json={"sha256": status["sha256"]}).json["state"], "acked")
        self.assertEqual(self.client.get(url + "/result", headers=auth).status_code, 409)
        self.assertFalse(list(Path(self.temp.name).glob("*.out")))
        self.assertFalse(list(Path(self.temp.name).glob("*.in")))

    def test_pending_expiration_and_revocation(self):
        pair, auth = self.pair(approve=False)
        with self.sessions() as db:
            source = db.get(q.Source, pair["id"])
            source.created = q.now() - q.PAIR_TTL - 1
            db.commit()
        self.assertEqual(self.client.get("/v1/media/pair", headers=auth).status_code, 403)
        self.assertEqual(self.client.post("/account/media", data={"source_id": pair["id"], "action": "approve", "csrf": "test-csrf"}).status_code, 403)
        pair, auth = self.pair()
        url, _ = self.submit(auth)
        self.assertEqual(self.client.post("/account/media", data={"source_id": pair["id"], "action": "revoke", "csrf": "test-csrf"}).status_code, 303)
        self.assertEqual(self.client.get(url, headers=auth).status_code, 403)
        q.worker_once()
        with self.sessions() as db:
            self.assertEqual(db.get(q.MediaJob, url.rsplit("/", 1)[1]).state, "cancelled")

    def test_retry_and_exclusive_worker(self):
        _, auth = self.pair()
        url, _ = self.submit(auth)
        self.assertEqual(q.worker_once(), "granted")
        with self.sessions() as db:
            job = db.get(q.MediaJob, url.rsplit("/", 1)[1])
            job.deadline = q.now() - 1
            db.commit()
        self.assertEqual(q.worker_once(), "granted")
        with self.sessions() as db:
            self.assertEqual(db.get(q.MediaJob, url.rsplit("/", 1)[1]).attempts, 2)
        with q.lock("worker.lock"):
            with self.assertRaises(q.Busy):
                q.worker_once()

    def test_conversion_preview_cannot_be_acked_as_savings(self):
        _, auth = self.pair()
        buf = io.BytesIO()
        Image.new("RGB", (2000, 1500), "blue").save(buf, "PNG", compress_level=0)
        data = buf.getvalue()
        payload = {"key": "b" * 64, "sha256": hashlib.sha256(data).hexdigest(),
                   "bytes": len(data), "mime": "image/png", "preview": {"width": 1400, "format": "WEBP"}}
        res = self.client.post("/v1/media/jobs", headers=auth, json=payload)
        self.assertEqual(res.status_code, 201)
        self.assertTrue(res.json["preview_only"])
        url = "/v1/media/jobs/" + res.json["id"]
        self.assertEqual(q.worker_once(), "granted")
        self.assertEqual(self.client.post(url + "/upload", headers=auth, data=data,
                                          content_type="application/octet-stream").status_code, 200)
        self.assertEqual(q.worker_once(), "ready")
        status = self.client.get(url, headers=auth).json
        self.assertEqual((status["width"], status["height"], status["mime"]), (1400, 1050, "image/webp"))
        self.assertEqual(self.client.post(url + "/ack", headers=auth, json={"sha256": status["sha256"]}).status_code, 409)
        self.assertEqual(self.client.get(url + "/result", headers=auth).status_code, 200)
        self.assertEqual(self.client.post(url + "/preview-close", headers=auth, json={}).json["state"], "previewed")
        self.assertFalse(list(Path(self.temp.name).glob("*.out")))

    def test_disabled_default(self):
        with patch.dict(os.environ, {"FRESH_MEDIA_ENABLED": "0"}):
            self.assertEqual(self.client.post("/v1/media/pair", json={}).status_code, 503)
