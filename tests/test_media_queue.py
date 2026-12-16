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
from app.models import CustomerAccount, CreditLedger
from app.accounts import balance
from app.accounts import manually_verify_account
from app import media_queue as q, media_api


class QueueTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"FRESH_MEDIA_ENABLED": "1",
            "FRESH_MEDIA_SPOOL": self.temp.name,
            "FRESH_MEDIA_PILOT_EMAILS": "one@example.test,two@example.test",
            "FRESH_MEDIA_MAX_LOAD_PER_CPU":"0", "FRESH_MEDIA_MIN_AVAILABLE_MIB":"0"})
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
                db.add(CreditLedger(account_id=account.id, delta_credits=100, entry_type="test", reference="seed"))
                db.commit()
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
                   "bytes": len(data), "mime": "image/jpeg", "billing_version":1}
        res = self.client.post("/v1/media/jobs", headers=headers, json=payload)
        self.assertEqual(res.status_code, 201)
        self.assertEqual(self.client.post("/v1/media/jobs", headers=headers, json=payload).json["id"], res.json["id"])
        return "/v1/media/jobs/" + res.json["id"], data

    def test_throttle_and_grant_only(self):
        _, auth = self.pair()
        url, data = self.submit(auth)
        with patch.object(q, "capacity_ok", return_value=False):
            self.assertEqual(q.worker_once(), "throttled")
        self.assertEqual(self.client.get(url, headers=auth).json["state"], "queued")
        self.assertEqual(q.worker_once(), "granted")
        self.assertEqual(self.client.post(url + "/upload", headers=auth, data=data,
                             content_type="application/octet-stream").status_code, 200)
        self.assertEqual(q.worker_once(grant_only=True), "waiting")
        self.assertEqual(q.worker_once(), "ready")

    def test_inventory_is_free_and_scoped(self):
        from app.models import RuntimeSetting
        pair, auth = self.pair()
        other, _ = self.pair(1)
        payload = dict(total=120, scanned=100, local=90, bytes=2000000,
                       eligible=80, candidate_bytes=1800000, marked=10,
                       potential_bytes=1000000, target=256000, complete=False)
        self.assertEqual(self.client.post("/v1/media/inventory", json=payload).status_code, 401)
        self.assertEqual(self.client.post("/v1/media/inventory", headers=auth, json=dict(payload, local=101)).status_code, 400)
        run = dict(state="running",total=120,scanned=2,acked=1,skipped=1,failed=0,saved_bytes=123,current=3,updated=1)
        self.assertEqual(self.client.post("/v1/media/inventory", headers=auth, json=dict(payload,run=dict(run,acked=7))).status_code, 400)
        self.assertEqual(self.client.post("/v1/media/inventory", headers=auth, json=dict(payload,run=run)).status_code, 200)
        with self.sessions() as db:
            self.assertIsNotNone(db.get(RuntimeSetting, "fresh_media_inventory:"+pair["id"]))
            self.assertIsNone(db.get(RuntimeSetting, "fresh_media_inventory:"+other["id"]))
            self.assertEqual(balance(db, self.accounts[0]), 100)
            self.assertEqual(db.query(CreditLedger).filter_by(entry_type="media_optimization").count(), 0)

    def test_debit_once_on_accept_and_no_charge_on_reject(self):
        _, auth = self.pair()
        url, data = self.submit(auth)
        with self.sessions() as db:
            self.assertEqual(balance(db, self.accounts[0]), 99)
            self.assertEqual(balance(db, self.accounts[1]), 100)
            job_id = url.rsplit("/", 1)[1]
            debit = db.query(CreditLedger).filter_by(reference=job_id, entry_type="media_optimization").one()
            self.assertEqual(debit.delta_credits, -1)
            db.add(CreditLedger(account_id=self.accounts[0], delta_credits=-99, entry_type="test", reference="zero"))
            db.commit()
        payload = {"key": "c" * 64, "sha256": hashlib.sha256(data).hexdigest(),
                   "bytes": len(data), "mime": "image/jpeg", "billing_version":1}
        self.assertEqual(self.client.post("/v1/media/jobs", headers=auth, json=payload).status_code, 402)
        # Replaying the already paid job is allowed at zero balance.
        payload["key"] = "a" * 64
        self.assertEqual(self.client.post("/v1/media/jobs", headers=auth, json=payload).status_code, 200)
        with self.sessions() as db:
            self.assertEqual(balance(db, self.accounts[0]), 0)
            self.assertEqual(db.query(CreditLedger).filter_by(entry_type="media_optimization").count(), 1)

    def test_standard_preference_local_override_and_invalid_policy(self):
        _, auth = self.pair()
        self.assertEqual(self.client.get("/v1/media/standard", headers=auth).json["standard"]["max_width"], 1400)
        self.assertEqual(self.client.post("/account/media", data={"action":"preference", "csrf":"test-csrf", "format":"WEBP"}).status_code, 303)
        self.assertEqual(self.client.get("/v1/media/standard", headers=auth).json["standard"]["format"], "WEBP")
        data = b"sample"
        payload = {"key":"d"*64, "sha256":hashlib.sha256(data).hexdigest(), "bytes":len(data),
                   "mime":"image/png", "billing_version":1, "mode":"preview", "overrides":{"format":"JPEG","max_width":1920}}
        res = self.client.post("/v1/media/jobs", headers=auth, json=payload)
        self.assertEqual(res.status_code, 201)
        with self.sessions() as db:
            import json
            policy = json.loads(db.get(q.MediaJob, res.json["id"]).policy)
            self.assertEqual((policy["format"], policy["max_width"]), ("JPEG", 1920))
            self.assertEqual(balance(db, self.accounts[0]), 99)
        payload["overrides"]["max_width"] = 2560
        self.assertEqual(self.client.post("/v1/media/jobs", headers=auth, json=payload).status_code, 409)
        payload["key"] = "e"*64
        payload["overrides"]["max_width"] = 9000
        self.assertEqual(self.client.post("/v1/media/jobs", headers=auth, json=payload).status_code, 400)
        with self.sessions() as db:
            self.assertEqual(balance(db, self.accounts[0]), 99)

    def test_old_client_requires_paid_consent_but_old_job_replays(self):
        pair, auth = self.pair()
        data = b"old"
        sha = hashlib.sha256(data).hexdigest()
        payload = {"key":"9"*64,"sha256":sha,"bytes":len(data),"mime":"image/png"}
        self.assertEqual(self.client.post("/v1/media/jobs",headers=auth,json=payload).status_code,428)
        with self.sessions() as db:
            job=q.MediaJob(source_id=pair["id"],client_key=payload["key"],input_sha=sha,
                           input_mime="image/png",before_bytes=len(data),policy='{"preserve_geometry":true}')
            db.add(job); db.commit()
            job_id=job.id
        self.assertEqual(self.client.post("/v1/media/jobs",headers=auth,json=payload).json["id"],job_id)
        with self.sessions() as db:
            self.assertEqual(balance(db,self.accounts[0]),100)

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
                   "bytes": len(data), "mime": "image/png", "billing_version":1, "preview": {"width": 1400, "format": "WEBP"}}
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

    def test_real_conversion_paid_once_and_acknowledged(self):
        _, auth = self.pair()
        buf = io.BytesIO()
        Image.new("RGB", (2000,1500), "blue").save(buf, "PNG", compress_level=0)
        data = buf.getvalue()
        payload = {"key":"f"*64, "sha256":hashlib.sha256(data).hexdigest(),
                   "bytes":len(data), "mime":"image/png", "billing_version":1, "mode":"convert",
                   "overrides":{"format":"JPEG","max_width":1400}}
        res = self.client.post("/v1/media/jobs", headers=auth, json=payload)
        self.assertEqual(res.status_code,201)
        self.assertFalse(res.json["preserve_geometry"])
        self.assertFalse(res.json["preview_only"])
        url = "/v1/media/jobs/"+res.json["id"]
        self.assertEqual(q.worker_once(),"granted")
        self.assertEqual(self.client.post(url+"/upload",headers=auth,data=data,
                         content_type="application/octet-stream").status_code,200)
        self.assertEqual(q.worker_once(),"ready")
        status = self.client.get(url,headers=auth).json
        self.assertEqual((status["width"],status["height"],status["mime"]),(1400,1050,"image/jpeg"))
        self.assertEqual(self.client.post(url+"/ack",headers=auth,json={"sha256":status["sha256"]}).json["state"],"acked")
        with self.sessions() as db:
            self.assertEqual(balance(db,self.accounts[0]),99)

    def test_cancel_does_not_refund(self):
        _, auth = self.pair()
        url, _ = self.submit(auth)
        self.assertEqual(self.client.post(url+"/cancel",headers=auth,json={}).json["state"],"cancelled")
        self.assertEqual(self.client.post(url+"/cancel",headers=auth,json={}).json["state"],"cancelled")
        with self.sessions() as db:
            self.assertEqual(balance(db,self.accounts[0]),99)

    def test_disabled_default(self):
        with patch.dict(os.environ, {"FRESH_MEDIA_ENABLED": "0"}):
            self.assertEqual(self.client.post("/v1/media/pair", json={}).status_code, 503)
