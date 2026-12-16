"""Fresh Media pilot API; no remote fetching and no image decoding in HTTP."""
from dataclasses import asdict
import json
import re
import secrets
from datetime import datetime, timezone
from flask import abort, jsonify, redirect, render_template, request, session, Response
from sqlalchemy import select, func
from app.db import SessionLocal
from app.models import CustomerAccount, CreditLedger, RuntimeSetting
from app.cost_accounting import _locked_account, _balance
from app import media_config as cfg
from app.media_optimizer import Policy, MediaError, MAX_BYTES, FORMATS
from app import media_queue as q

HEX = re.compile(r"^[0-9a-f]{64}$")


def register_media(app, customer_required):
    def json_body():
        if not request.is_json or request.content_length is None or request.content_length > 8192:
            abort(400)
        data = request.get_json()
        if not isinstance(data, dict):
            abort(400)
        return data

    def token_source(db, pending=False):
        token = request.headers.get("Authorization", "")
        if not token.startswith("Bearer ") or len(token) > 160:
            abort(401)
        source = db.scalar(select(q.Source).where(q.Source.token_hash == q.digest(token[7:].encode())))
        if not source:
            abort(401)
        if pending and source.state == "pending" and source.created >= q.now() - q.PAIR_TTL:
            return source
        if not q.source_ok(db, source):
            abort(403)
        return source

    def own_job(db, source, job_id):
        job = db.get(q.MediaJob, job_id)
        if not job or job.source_id != source.id:
            abort(404)
        return job

    def snapshot(job):
        return dict(id=job.id, state=job.state, reason=job.reason, deadline=job.deadline,
                    before_bytes=job.before_bytes, after_bytes=job.after_bytes,
                    mime=job.mime, width=job.width, height=job.height, sha256=job.output_sha,
                    preview_only=bool(json.loads(job.policy).get("preview_only", False)),
                    preserve_geometry=bool(json.loads(job.policy).get("preserve_geometry", False)))

    @app.before_request
    def media_enabled():
        if request.path.startswith("/v1/media/") and not q.enabled():
            abort(503)

    @app.errorhandler(q.Busy)
    def media_busy(_):
        return jsonify(error="media busy; retry"), 503, {"Retry-After": "10"}

    @app.post("/v1/media/pair")
    def media_pair():
        data = json_body()
        email = str(data.get("email", "")).strip().lower()
        name = str(data.get("name", "")).strip()[:250]
        kind = data.get("kind")
        if len(email) > 190 or not re.fullmatch(r"[^@\s]{1,120}@[^@\s]{1,120}", email) or not name or kind not in ("wordpress", "app"):
            abort(400)
        email_hash = q.digest(email.encode())
        ip_hash = q.digest((request.remote_addr or "unknown").encode())
        token = secrets.token_urlsafe(32)
        with q.lock("state.lock"), SessionLocal() as db:
            for field, value, limit in ((q.Source.email_hash, email_hash, 5), (q.Source.ip_hash, ip_hash, 20)):
                count = db.scalar(select(func.count()).select_from(q.Source).where(field == value, q.Source.created >= q.now() - 3600))
                if count >= limit:
                    abort(429)
            count = db.scalar(select(func.count()).select_from(q.Source).where(q.Source.state == "pending", q.Source.created >= q.now() - q.PAIR_TTL))
            if count >= 200:
                abort(429)
            # Do not look up the email or reveal whether an account exists.
            source = q.Source(email_hash=email_hash, ip_hash=ip_hash, name=name,
                              kind=kind, token_hash=q.digest(token.encode()))
            db.add(source)
            db.commit()
            return jsonify(id=source.id, token=token, code=source.id[:8], expires_in=q.PAIR_TTL), 201

    @app.get("/v1/media/pair")
    def media_pair_status():
        with SessionLocal() as db:
            source = token_source(db, pending=True)
            return jsonify(state=source.state)

    @app.get("/v1/media/standard")
    def media_standard():
        with SessionLocal() as db:
            source = token_source(db)
            return jsonify(version=cfg.STANDARD_VERSION, standard=cfg.account_standard(db, source.account_id),
                           credits_per_image=cfg.CREDITS_PER_IMAGE)

    @app.post("/v1/media/inventory")
    def media_inventory():
        data = json_body()
        keys = {"total", "scanned", "local", "bytes", "eligible", "candidate_bytes",
                "marked", "potential_bytes", "target"}
        if set(data) not in (keys | {"complete"}, keys | {"complete", "run"}) or type(data["complete"]) is not bool:
            abort(400)
        if any(type(data[k]) is not int or not 0 <= data[k] <= 10**15 for k in keys):
            abort(400)
        if not (data["eligible"] + data["marked"] <= data["local"] <= data["scanned"] <= data["total"]
                and data["potential_bytes"] <= data["candidate_bytes"] <= data["bytes"]
                and (not data["complete"] or data["scanned"] == data["total"])):
            abort(400)
        run = data.get("run")
        if "run" in data:
            metrics = {"total", "scanned", "acked", "skipped", "failed", "saved_bytes", "current", "updated"}
            if not isinstance(run, dict) or set(run) != metrics | {"state"} or run["state"] not in ("idle","running","paused","draining","complete"):
                abort(400)
            if any(type(run[k]) is not int or not 0 <= run[k] <= 10**15 for k in metrics):
                abort(400)
            if run["scanned"] != run["acked"] + run["skipped"] + run["failed"]:
                abort(400)
        with q.lock("state.lock"), SessionLocal() as db:
            source = token_source(db)
            if source.kind != "wordpress":
                abort(403)
            key = "fresh_media_inventory:" + source.id
            row = db.get(RuntimeSetting, key)
            data["received"] = q.now()
            if row:
                row.value = json.dumps(data)
            else:
                db.add(RuntimeSetting(key=key, value=json.dumps(data)))
            db.commit()
            return jsonify(ok=True)

    @app.post("/v1/media/jobs")
    def media_submit():
        data = json_body()
        sha, key, mime = data.get("sha256"), data.get("key"), data.get("mime")
        size = data.get("bytes")
        preview = data.get("preview")
        overrides = data.get("overrides")
        mode = data.get("mode")
        if mode is not None and mode not in ("preview", "same", "convert"):
            abort(400)
        if overrides is not None and (not isinstance(overrides, dict) or mode is None):
            abort(400)
        if preview is not None and mode is not None:
            abort(400)
        if preview is not None:
            if not isinstance(preview, dict) or set(preview) != {"width", "format"}:
                abort(400)
            if type(preview["width"]) is not int or preview["width"] not in (1400, 1920, 2560):
                abort(400)
            if preview["format"] not in ("WEBP", "JPEG", "original"):
                abort(400)
        if not isinstance(sha, str) or not HEX.fullmatch(sha) or not isinstance(key, str) or not HEX.fullmatch(key):
            abort(400)
        if type(size) is not int or not 1 <= size <= MAX_BYTES or mime not in FORMATS.values():
            abort(400)
        signature = q.digest(json.dumps({"mode": mode, "overrides": overrides}, sort_keys=True,
                                       separators=(",", ":")).encode()) if mode is not None else ""
        with q.lock("state.lock"), SessionLocal() as db:
            source = token_source(db)
            account_id = source.account_id
            # Same DB row lock as other AI Engine credit consumers. It resets the
            # read-only transaction before locking (MariaDB REPEATABLE READ).
            if _locked_account(db, account_id) is None:
                abort(403)
            source = token_source(db)
            if source.account_id != account_id:
                abort(403)
            if preview is not None and source.kind != "wordpress":
                abort(400)
            if mode == "preview" and source.kind != "wordpress":
                abort(400)
            # Explicit new-client conversion mode; older WP clients still preserve geometry.
            existing = db.scalar(select(q.MediaJob).where(q.MediaJob.source_id == source.id, q.MediaJob.client_key == key))
            if existing:
                if (existing.input_sha, existing.before_bytes, existing.input_mime) != (sha, size, mime):
                    abort(409)
                previous = json.loads(existing.policy)
                if previous.get("request_signature", "") != signature:
                    abort(409)
                if bool(previous.get("preview_only")) != (preview is not None or mode == "preview"):
                    abort(409)
                if preview is not None and (previous.get("max_width") != preview["width"] or previous.get("format") != preview["format"]):
                    abort(409)
                return jsonify(snapshot(existing))
            # Existing free-pilot jobs may finish/replay, but old clients without
            # paid-service consent cannot create new debited jobs.
            if type(data.get("billing_version")) is not int or data["billing_version"] != 1:
                return jsonify(error="Aktualizujte klienta pro účtování Fresh Media."), 428
            for filters, limit in (((q.MediaJob.source_id == source.id,), q.MAX_PENDING), ((), q.MAX_GLOBAL_PENDING)):
                count = db.scalar(select(func.count()).select_from(q.MediaJob).where(q.MediaJob.state.in_(q.ACTIVE), *filters))
                if count >= limit:
                    abort(429)
            try:
                local = dict(overrides or {})
                if preview is not None:
                    # Backward compatibility with beta.2: explicitly chosen format.
                    local = {"max_width": preview["width"], "format": preview["format"],
                             "alpha_format": "auto", "png_format": "inherit"}
                policy = cfg.resolve(db, account_id, local,
                    preserve_geometry=(source.kind == "wordpress" and preview is None and mode not in ("preview", "convert")) or mode == "same",
                    preview_only=preview is not None or mode == "preview", signature=signature)
            except (MediaError, ValueError, TypeError):
                abort(400)
            if _balance(db, account_id) < cfg.CREDITS_PER_IMAGE:
                return jsonify(error="Nedostatek kreditů v AI Engine."), 402
            job = q.MediaJob(source_id=source.id, client_key=key, input_sha=sha,
                             input_mime=mime, before_bytes=size, policy=json.dumps(asdict(policy)))
            db.add(job)
            db.flush()
            db.add(CreditLedger(account_id=account_id, delta_credits=-cfg.CREDITS_PER_IMAGE,
                                entry_type="media_optimization", reference=job.id,
                                note=("Fresh Media: " + source.name)[:255]))
            # Queue acceptance and permanent debit commit together. No charging at ACK.
            db.commit()
            return jsonify(snapshot(job)), 201

    @app.get("/v1/media/jobs/<job_id>")
    def media_status(job_id):
        with SessionLocal() as db:
            return jsonify(snapshot(own_job(db, token_source(db), job_id)))

    @app.post("/v1/media/jobs/<job_id>/upload")
    def media_upload(job_id):
        # Authenticate and inspect metadata first. Do not hold the shared lock
        # while a slow client transfers the body. Recheck all mutable state after read.
        with SessionLocal() as db:
            job = own_job(db, token_source(db), job_id)
            if job.state in ("uploaded", "processing", "ready", "acked"):
                return jsonify(snapshot(job))
            if job.state != "awaiting_upload" or job.deadline <= q.now():
                abort(409)
            size, sha = job.before_bytes, job.input_sha
            if request.content_length != size or request.mimetype != "application/octet-stream":
                abort(400)
        data = request.stream.read(size + 1)
        if len(data) != size or q.digest(data) != sha:
            abort(400)
        with q.lock("state.lock"), SessionLocal() as db:
            job = own_job(db, token_source(db), job_id)
            if job.state in ("uploaded", "processing", "ready", "acked"):
                return jsonify(snapshot(job))
            if job.state != "awaiting_upload" or job.deadline <= q.now():
                abort(409)
            q.write_file(job.id, "in", data)
            q.state(job, "uploaded", ttl=q.UPLOAD_TTL)
            db.commit()
            return jsonify(snapshot(job))

    @app.get("/v1/media/jobs/<job_id>/result")
    def media_result(job_id):
        with q.lock("state.lock"), SessionLocal() as db:
            job = own_job(db, token_source(db), job_id)
            if job.state != "ready" or job.deadline <= q.now():
                abort(409)
            data = q.file_for(job.id, "out").read_bytes()
            if len(data) != job.after_bytes or q.digest(data) != job.output_sha:
                abort(503)
            return Response(data, mimetype=job.mime, headers={"Cache-Control": "no-store"})

    @app.post("/v1/media/jobs/<job_id>/ack")
    def media_ack(job_id):
        data = json_body()
        with q.lock("state.lock"), SessionLocal() as db:
            job = own_job(db, token_source(db), job_id)
            if json.loads(job.policy).get("preview_only"):
                abort(409)
            if job.state not in ("ready", "acked", "expired") or not job.output_sha or data.get("sha256") != job.output_sha:
                abort(409)
            if job.state in ("ready", "expired"):
                # The client may have committed the verified output before losing
                # the acknowledgement response. The result cannot be downloaded
                # after expiry, but its SHA and charge remain available.
                q.state(job, "acked", job.reason)
                db.commit()
            q.remove_files(job.id)
            return jsonify(snapshot(job))

    @app.post("/v1/media/jobs/<job_id>/cancel")
    def media_cancel(job_id):
        # Cancellation is not a credit refund. Never cancel an active encoder.
        with q.lock("state.lock"), SessionLocal() as db:
            job = own_job(db, token_source(db), job_id)
            if job.state in ("processing", "acked"):
                abort(409)
            if job.state in q.ACTIVE:
                q.state(job, "cancelled", "cancelled by source")
                db.commit()
            q.remove_files(job.id)
            return jsonify(snapshot(job))

    @app.post("/v1/media/jobs/<job_id>/preview-close")
    def media_preview_close(job_id):
        with q.lock("state.lock"), SessionLocal() as db:
            job = own_job(db, token_source(db), job_id)
            if not json.loads(job.policy).get("preview_only"):
                abort(409)
            if job.state not in ("ready", "previewed", "expired"):
                abort(409)
            if job.state == "ready":
                q.state(job, "previewed" if job.deadline > q.now() else "expired", job.reason)
                db.commit()
            q.remove_files(job.id)
            return jsonify(snapshot(job))

    @app.route("/account/media", methods=["GET", "POST"])
    @customer_required
    def media_account():
        if not q.enabled():
            return render_template("account_media.html", disabled=True, product_url=cfg.product_url())
        with q.lock("state.lock"), SessionLocal() as db:
            account = db.get(CustomerAccount, session["customer_account_id"])
            if not q.account_ok(db, account.id):
                if request.method == "POST":
                    abort(403)
                return render_template("account_media.html", disabled=True, product_url=cfg.product_url())
            email_hash = q.digest(account.email.strip().lower().encode())
            csrf = session.setdefault("media_csrf", secrets.token_urlsafe(32))
            if request.method == "POST":
                if not secrets.compare_digest(csrf, request.form.get("csrf", "")):
                    abort(403)
                action = request.form.get("action")
                if action == "preference":
                    try:
                        cfg.set_preference(db, account.id, request.form.get("format", ""))
                    except MediaError:
                        abort(400)
                    db.commit()
                    return redirect("/account/media", code=303)
                source = db.get(q.Source, request.form.get("source_id", ""))
                if not source:
                    abort(404)
                if source.state == "pending" and source.email_hash == email_hash and source.created >= q.now() - q.PAIR_TTL:
                    if action == "approve":
                        source.account_id, source.state = account.id, "active"
                    elif action == "reject":
                        source.state = "rejected"
                    else:
                        abort(400)
                elif source.account_id == account.id and source.state == "active":
                    if action == "revoke":
                        source.state = "revoked"
                    else:
                        abort(400)
                else:
                    abort(403)
                db.commit()
                return redirect("/account/media", code=303)
            sources = db.scalars(select(q.Source).where(q.Source.account_id == account.id)).all()
            pending = db.scalars(select(q.Source).where(q.Source.email_hash == email_hash, q.Source.state == "pending",
                                                         q.Source.created >= q.now() - q.PAIR_TTL)).all()
            ids = [s.id for s in sources]
            selected = request.args.get("source", "")
            if selected:
                if selected not in ids:
                    abort(404)
                ids = [selected]
            def totals(states):
                return db.execute(select(func.count(q.MediaJob.id), func.coalesce(func.sum(q.MediaJob.before_bytes), 0),
                                         func.coalesce(func.sum(q.MediaJob.after_bytes), 0))
                                  .where(q.MediaJob.source_id.in_(ids), q.MediaJob.state.in_(states))).one()
            inventory = {}
            inventory_keys = ["fresh_media_inventory:" + source_id for source_id in ids]
            if inventory_keys:
                rows = db.scalars(select(RuntimeSetting).where(RuntimeSetting.key.in_(inventory_keys))).all()
                inventory = {row.key.split(":", 1)[1]: json.loads(row.value) for row in rows}
                for item in inventory.values():
                    item["received_label"] = datetime.fromtimestamp(item["received"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                    item["stale"] = q.now() - item["received"] > 600
            counts = dict(db.execute(select(q.MediaJob.state, func.count(q.MediaJob.id))
                         .where(q.MediaJob.source_id.in_(ids)).group_by(q.MediaJob.state)).all())
            completed = totals(("acked",))
            remaining = totals(q.ACTIVE)
            history = db.scalars(select(q.MediaJob).where(q.MediaJob.source_id.in_(ids)).order_by(q.MediaJob.created.desc()).limit(50)).all()
            debit = (CreditLedger.account_id == account.id, CreditLedger.entry_type == "media_optimization")
            scoped = select(q.MediaJob.id).where(q.MediaJob.source_id.in_(ids))
            spent = db.scalar(select(func.coalesce(func.sum(-CreditLedger.delta_credits), 0))
                              .where(*debit, CreditLedger.reference.in_(scoped)))
            charges = dict(db.execute(select(CreditLedger.reference, func.sum(-CreditLedger.delta_credits))
                          .where(*debit, CreditLedger.reference.in_([j.id for j in history]))
                          .group_by(CreditLedger.reference)).all())
            # Unfiltered spend is from the ledger even if a historical source has been removed.
            if not selected:
                spent = db.scalar(select(func.coalesce(func.sum(-CreditLedger.delta_credits), 0)).where(*debit))
            return render_template("account_media.html", csrf=csrf, sources=sources, pending=pending,
                                   completed=completed, remaining=remaining, history=history,
                                   selected=selected, spent=spent, charges=charges,
                                   inventory=inventory, counts=counts,
                                   worker_status=q.media_worker_status(db),
                                   live=bool(remaining[0] or any(not i['complete'] or i.get('run',{}).get('state') in ('running','draining') for i in inventory.values())),
                                   standard=cfg.standard(), preference=cfg.preference(db, account.id),
                                   product_url=cfg.product_url())
