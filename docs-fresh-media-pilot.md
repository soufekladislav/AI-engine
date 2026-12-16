# Fresh Media – issue #42, pilot only

This branch is NOT a production release. The existing WordPress repository must remain until acceptance and migration of its history/issues is verified.

## Deployment prerequisites for isolated staging

- Install requirements (Pillow newly required). Existing Engine Flask startup creates the two additive SQLAlchemy tables. Back up the DB and test schema creation against MariaDB first.
- Set FRESH_MEDIA_ENABLED=1 and FRESH_MEDIA_PILOT_EMAILS to the explicitly authorized, verified AI Engine account email(s), comma-separated. Default is disabled and the default allowlist is empty. Restart Passenger. Do not enable on the production Engine prior to acceptance.
- FRESH_MEDIA_SPOOL must point to a dedicated private directory outside public web roots, owner-only mode 0700. Default is ~/.fresh-media-spool. Do not expose it via HTTP. Use a single shared filesystem for WSGI and cron. Do not run multiple servers against this pilot queue.
- Add a once-per-minute staggered cron invocation using the existing Engine Python 3.11 venv, from the Engine directory: python scripts/fresh_media_worker.py. The worker takes an exclusive flock and processes at most one transform per invocation, or grants one upload slot. Apply a wall-clock timeout (e.g. timeout 90s) and log/monitor actual CPU, RSS, disk, network. Limits are initial pilot defaults, not measured production settings.
- Verify that POST uploads up to 16 MiB are permitted by the staging proxy and WSGI and that PHP and Engine timeouts allow the transfer. No request should decode images.

## WordPress pilot

- Build the ZIP using python scripts/package-fresh-media.py. The output is an install-only ZIP plus a non-publishable manifest-pilot.json. For an update.json, rerun with --package-url and the verified public HTTPS ZIP URL. Do not publish either artifact to the current production updater until accepted.
- Install on an isolated WP test site with disposable copies of images. This build retains the existing plugin slug, disables the previous local optimization hooks and cancels its scheduled jobs. No automatic new-upload compression or batch optimization yet. Do not install on live sites.
- Media > Fresh Media: request connection using account email, verify the displayed pairing code inside the Engine account's Optimization tab, approve and check connection.
- Enter the ID of one disposable image attachment. Poll until the Engine grants the upload slot, then until the result is ready. WordPress Cron is not guaranteed to run without traffic; manual polling is available.
- Inspect size and manually confirm replacement. This pilot preserves the primary file URL, actual MIME and dimensions; it does not yet optimize generated thumbnails, original_image, srcset files or offloaded storage. It does not keep a rollback copy, so only use a disposable test copy. WordPress-generated metadata may contain plugin-specific fields not covered by this pilot.
- Confirm HTTP display of original and thumbnail URLs, media library, attachment metadata, WooCommerce/product references and Engine acknowledgement. If unchanged, no replacement is made.
- On failure, stop cron and disable FRESH_MEDIA_ENABLED, revoke the site in the account, deactivate pilot plugin and restore the test copy if needed. Avoid rolling back to a configuration that resumes old bulk compression.

## API contract

- POST /v1/media/pair (email, name, kind: wordpress/app); returns short-lived request ID, code and installation token. No account lookup in public response. Verify code in account.
- GET /v1/media/pair (Bearer token) checks pending/active.
- POST /v1/media/jobs (Bearer, key, sha256, bytes, mime); metadata only, key is SHA-256 idempotency key.
- GET /v1/media/jobs/{id} polls state.
- POST /v1/media/jobs/{id}/upload with raw application/octet-stream only when awaiting_upload.
- GET /v1/media/jobs/{id}/result downloads only when ready.
- POST /v1/media/jobs/{id}/ack (sha256) after verified local persistence; duplicate acknowledgement is safe.
- States: queued, awaiting_upload, uploaded, processing, ready, acked, failed, expired, cancelled. One upload grant/processing slot; fairness by source last grant; upload timeout retries at most three grants. Result expiry 15 min. Worker cleans transient files, interrupted jobs and orphan files. No server-side fetching of supplied URLs.
- WordPress sources force same MIME and geometry. Other app sources can request configured output format, dimensions and target; target is best effort, never a guaranteed byte size. Animation is preserved; JPEG requests cannot discard alpha.
- Only acknowledged results contribute to savings. Remaining capacity covers known queued images, not full WP library.

## Outstanding acceptance / production work

- CI checks are not equivalent to actual EXON testing. Test MariaDB migrations, session/CSRF, rate limits, permission isolation, resource measurements, restart, low disk, slow/disconnected clients, concurrent requests, real image fixtures and format compatibility. Check plugin updates and validate rollback. Review thread/process safety and retention of historical metadata.
- WordPress automatic uploads, library inventory, batch cursor, generated thumbnails and original files, URL migration for format/size changes, reversible production apply, offload compatibility, and integration with existing WP caches/CDN remain open. No mass rollout.
- Linda under superadmin, integration with the existing scheduling/credits accounting and idempotent reservation/settlement remain open. Pilot is not billed.
- Actual release, manifest endpoint publication, Git history and issues consolidation, old repository removal remain open. Keep issue #42 in progress.

## Conversion preview beta.2

WP can request a separate conversion preview with width 1400 (default), 1920 or 2560 (header exceptions), WebP (default), JPEG or original. No upscaling. This does not change original URLs or attachment metadata. The preview can be downloaded and closed; preview-close cleans transient output and never contributes to actual acknowledged savings. Existing jobs and original-format apply remain unchanged. The worker preserves animation and transparency and may return the original when no smaller output is possible. Automatic migration of existing references, thumbnails and rollback remains a separate acceptance task. Deploy updated Engine before the new client; do not enable fleet-wide updates.

## Beta.3 – agreed paid pilot
- New paid jobs: one credit atomically debited at central acceptance, no automatic refund, replay is free. Existing pilot jobs remain uncharged. Clients must send billing_version=1 for new jobs; old clients may replay existing jobs but are rejected (428) for new ones. Insufficient balance: 402. No new credit database.
- Operator standard defaults to JPEG, width 1400, quality 82, target 250 KiB, PNG transparency preserved; account format preference plus local WP rules. Explicit standard refresh, no per-image standard fetch. Set FRESH_MEDIA_STANDARD JSON and FRESH_MEDIA_PRODUCT_URL only if necessary.
- WordPress beta.3: one main attachment per paid job, manual single-image confirmation or selected batch 2–50 with sequential acceptance. Batch conversion requires one successful real format migration on that web. Old URL is served by an exact WordPress redirect (active plugin required). Migration retains a verified backup and validates old URL redirect and new file hash/content type over HTTP before removing backup and acknowledging. If HTTP fails, restores original bytes/metadata; if rollback conflicts, stops and retains the backup. No changes to server .htaccess. Test on a backed-up single image first. Existing derivatives and original_image remain; their optimization and permanent redirect independence are not complete. A CDN / offloaded media / non-local uploads is not supported by this pilot. Existing references remain via redirect, not bulk database rewrites.
- Deploy Engine before WordPress beta.3, keep pilot allowlist, confirm worker cron, test 1 image with sufficient credit and check ledger + URL + actual size + visual quality. Only then test selected batch. No fleet updater publication or live mass migration before EXON acceptance. Old beta.1/2 clients cannot create new paid jobs until upgraded. No change to pairing or Pillow.

## Beta.4 – distribution (supersedes earlier pilot manifest paths)
Canonical distribution: `download/fresh-media/fresh-media-optimalizer.zip` and `download/fresh-media/manifest.json`. Upload both to `/wp-content/uploads/fresh-crackers/fresh-media-optimalizer/` on www.freshcrackers.cz only when the pilot is accepted for the intended sites. ZIP first, manifest last; verify HTTPS and SHA-256. Existing beta.1–3 installations use the old URL and require one manual ZIP upgrade to beta.4; beta.4 uses the new manifest and fresh cache key. No Engine runtime change. `python scripts/package-fresh-media.py --output download/fresh-media --package-url https://www.freshcrackers.cz/wp-content/uploads/fresh-crackers/fresh-media-optimalizer/fresh-media-optimalizer.zip` rebuilds the two files. CI checks the committed ZIP against every source file, version, URL and hash. The artifact is still beta; no automatic publication is performed by CI.
