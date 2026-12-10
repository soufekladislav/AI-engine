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

## Hostované aplikace (architektura 1.0)
Chat předá skutečný zákaznický API klíč provozovatele aplikace jako Bearer a svůj dedikovaný servisní klíč v X-Fresh-Chat-Service (server-only). Engine vyžaduje oba a používá existující connector reserve/settle, ne osobní Chat kredit. /v1/internal/hosted-chat/verify ověřuje konfiguraci bez modelového požadavku. Ema work pilot využívá ověřené lokální ID a kontrolu účtu/ACL v Emě, ne osobní Fresh Key vazbu. Podepsaný návrh váže konektor, lokálního aktéra, operaci a request ID; potvrzení přes /v1/internal/hosted-chat/work/approve. Fresh Key vazby nadále slouží pro přístup k dalším aplikacím. Samostatný Chat a Advisor beze změny. Vyžaduje odpovídající Chat/Ema release a re-pair s existujícím ověřeným konektorem Emy.

## Centrální správa vazeb Emy (0.8.18)
Fresh Key → Moji virtuální pracovníci → Ema → Načíst projekty z Emy. Pouze existující ověřená identity binding, serverové EMA_FRESH_WORK_SECRET / FRESH_KEY_EMA_SERVICE_SECRET a FRESH_KEY_EMA_ORIGIN. `projects.inventory` lze volat pro správu metadat i při vypnutém AI work pilotu; ostatní pracovní operace zůstávají pod původní feature flag. Vyžaduje Ema #117. Po úplném načtení se aktualizuje jen inventář a role daného uživatele, nikoli lokální data nebo práva; dřívější společné vazby nejsou automaticky mazány. Připojení existujícího publikovaného projektu je centrální, nové projekty zakládá cílová aplikace. První ověření identity zůstává nutné. Přímý pracovní kontrakt mezi aplikacemi je samostatná další etapa.

## Centrální správa účtů (0.8.19)
Odpojit / Znovu připojit spravuje paused na existující identity binding; lokální účet, projekty, historie a předplatné se nemění. Aktuální Fresh Key API a osobní work lookup respektují pauzu. První připojení Emy se zahajuje z Fresh Key; vyžaduje Ema #118, existující lokální relaci nebo běžné přihlášení, shodu e-mailu a ověřený centrální účet. Serverový jednorázový kód navíc vyžaduje stávající EMA_FRESH_WORK_SECRET / FRESH_KEY_EMA_SERVICE_SECRET a provozní API konektor. Nejde o automatickou vazbu jen podle e-mailu. První připojení ostatních dosud nepropojených aplikací vyžaduje jejich adaptér. Přímá budoucí komunikace aplikací musí respektovat stav vazby; existující lokální chat není blokován pauzou Fresh Key.
