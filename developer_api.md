# Fresh AI Engine – univerzální Developer API

## Zásada

Všechny aplikace (Fresh Security, Linda, Boban, Eda, Karel i další) používají stejné API. Nová aplikace **nevyžaduje** vlastní endpoint ani serverový konektor v AI Engine. Potřebuje pouze serverového HTTPS klienta a příslušný API klíč. Identita/Fresh Key a aplikacemi specifická oprávnění zůstávají odděleny od samotné AI inference.

## Rozhraní

- `GET /v1/health` – stav služby (bez klíče).
- `POST /v1/engine/run` – synchronní úloha.
- `POST /v1/engine/jobs` – asynchronní úloha.
- `GET /v1/engine/jobs/{job_id}` – výsledek úlohy.
- `POST /v1/engine/route` – routing; není nutný pro běžné inference.

Base URL: `https://aiengine.freshcrackers.cz`
Hlavičky: `Authorization: Bearer <API_KEY>` a `Content-Type: application/json`.

Klíč vystav v zákaznickém účtu v `API konektory`. Uchovávej pouze na backendu volající aplikace, nesdílej mezi zákazníky ani neserializuj do diagnostiky.

## Datový kontrakt

Používej `task_type` dle dostupných schopností, `prompt`, identifikátor `source`, volitelné `operation`, `project_id`, `input_data`, `context`, `quality` a `output_contract`. `operation` slouží k rozlišení práce, nikoli k vytvoření endpointu. Při synchronním volání ověř výsledek; při asynchronním ulož `job_id` a polluj s exponenciálním backoff. Nevytvářej po timeoutu automaticky duplicitní placenou úlohu.

Strojová dokumentace: `/account/developer-api/openapi.json` pro přihlášeného uživatele, `/admin/developer-api/openapi.json` pro administrátora.

## Zabezpečení

HTTPS, oddělené klíče, minimalizace dat a redakce tajných údajů, limity objemu, ochrana proti prompt injection, kontrola JSON výstupu, žádné vykonávání AI návrhů bez další autorizace.

## Poznámky

API dokumentace popisuje skutečně existující endpointy a neslibuje novou capability ani změnu routingu. Uživatelé používají standardní AI přístup; zřízení další aplikace samo o sobě nevyžaduje programovou změnu Engine.

## Interní provozní přehled Fresh Chat
GET /v1/internal/chat/usage vyžaduje dedikovaný FRESH_CHAT_ENGINE_KEY (nikoli zákaznický nebo běžný API klíč). Vrací pouze agregované odhady dokončených úloh podle stabilního lokálního ID Chatu, počet úloh, tokeny, kredity, měnu USD a odhad Kč při dostupném kurzu. Bez promptů a e-mailů. Lokální testeři předávají account_kind=local a fresh_user_id=null v ověřeném chat_identity; nejde o nové Fresh Key propojení. Staré nepřiřazené úlohy nelze bezpečně zpětně přiřadit. Jde o odhady ceníků, nikoli faktury ani úplný audit neúspěšných pokusů.

## Central search – opt-in synchronous operations
Same POST /v1/engine/run and caller's Engine Bearer key. Operation search.web returns structured JSON sources without a model. Operation chat.auto requires input_data.web_search=true and combines local source data with optional search and the existing model router; pure links requests may bypass model. Both require input_data.request_id (UUID; existing context.chat_request_id also accepted). Duplicate UUID per connector is rejected (409), never replayed. Customer connectors must be explicitly allowlisted via SEARCH_CUSTOMER_CONNECTORS; dedicated Chat key trusted. SEARCH_ENABLED=false by default; SEARCH_PROVIDER=deepseek, DEEPSEEK_SEARCH_API_KEY only in Engine; Brave alternative off by default. SEARCH_AUTO_MAX_COST_USD default 0.05; max_cost_usd must be within server ceiling. Reservation covers both steps. New operations use additive existing cost_models tables and atomic credit reservation/settlement. Search attempts priced per request (DeepSeek 0.00075 USD successful nonempty result), unknown outcomes recorded unknown. Failed jobs follow existing customer no-charge policy, provider costs remain in audit. Output public_search and search include source IDs, tool status, cost estimate; no photos/price invented. Query-only external transfer, no full context, no localization IP, no automatic search retries. Automatic intent initially rule-based. Sources transient in Engine response; caller must respect provider retention rights. No background job support. Existing model operations unchanged. Production release requires reconciling existing deployed 0.8.1 overlay with repository base 0.8.0 and verifying live search key/licensing.

## 0.8.2 – preservation of the 0.8.1 billing patch
The earlier independently built 0.8.1 billing overlay is reconciled here from its pinned build_release.py source: atomic reserve/settle, tariff snapshots, conservative preflight for all priced text calls, vision cost estimate and the two prior admin economics endpoints. This preserves that patch instead of overwriting it with the older GitHub 0.8.0 baseline. Existing connector and media operation contracts remain unchanged; no new model route is seeded. The historical build_release.py remains for 0.8.1 only. Before copying any overlay, back up and compare the actual deployed source and database. No .env or production credentials are included.
