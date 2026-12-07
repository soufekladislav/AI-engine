# P0.2/3 – Fresh Key work pilot
Stacked on the paid Chat integration PR. Existing Fresh Key identity and local
account bindings remain authoritative; no pairwise read approval and no automatic
account creation. Moje aplikace shows verified bindings, not fabricated live access.
The API verifies Ema registration on each work call. FreshCrackers.cz uses the
existing Fresh Account profile/orders API, not direct WP DB credentials.

Only the dedicated Chat backend may call the Engine's read/propose/approve API.
Engine signs the exact task payload and verifies identity, expiry and target again
at approval. The Ema service owns local permission checks, writes and idempotence.
The approval endpoint must never be directly exposed to the model. The Chat UI
must implement explicit human confirmation before calling it. All new work routes
remain disabled by default; configure separate service secrets and verified
existing Ema account binding before acceptance. No model tool orchestration,
automatic account linking or production activation is claimed in this PR.
