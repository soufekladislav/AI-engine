# Fresh Analytics – Engine 0.8.26

Superadmin → Správa → Analytika. Každý řádek má ID měření (G-…), přepínač a vlastní Uložit. ID lze uložit i vypnuté. Přepínač je vypnutý při první instalaci, neplatné hodnoty server odmítne. GA4 ID není tajný klíč. Stávající stream hlavního webu se nemění.

Aplikace jsou převzaty ze stávajícího registru interních aplikací a vazeb Fresh Key; Fresh Media je přidána jako samostatná volitelná položka, pokud bude mít vlastní frontend. Alias webbooster sdílí nastavení Bobana. Uložené hodnoty přetrvají odebrání konektoru i release, pokud se zachová databáze. Využívá se existující tabulka runtime_settings (prefix analytics:ga4:), bez migrace.

## Kontrakt pro integrátory

Server aplikace volá `GET /v1/analytics/config` s `Authorization: Bearer <serverový Engine API klíč>` a `X-Fresh-App: linda`. Stávající autentizace Fresh Key ověřuje klíč, respektuje existující vazbu aplikace a u nového zákaznického konektoru ji při prvním použití založí; obecné serverové Engine klíče jsou důvěryhodné multi-app klíče. Klíče nikdy nepředávat do prohlížeče. Žádné účtování kreditů.

Příklad odpovědi:

```json
{"app_code":"linda","enabled":true,"measurement_id":"G-EXAMPLE123","consent_required":true,"schema_version":1}
```

Vypnutá nebo nenastavená konfigurace vrací enabled=false a measurement_id=null. Neznámá aplikace 404, neplatná autentizace 401, nesoulad vazby 403. Odpověď nemá být cachována HTTP proxy. Klient může držet krátkou lokální cache (např. 60 sekund); při chybě nebo vypršení platnosti přestat měřit, neblokovat UI a nevytvářet nové workery.

## Rozsah a návaznost

Tento release obsahuje pouze centrální konfiguraci a čtecí kontrakt. Neinstaluje Google tag do Enginu ani ostatních aplikací a sám nic neodesílá Googlu. Každá aplikace musí jednou implementovat verzovaný klient Fresh Analytics, získat konfiguraci serverově a až po analytickém souhlasu spustit měření. Bez souhlasu se tag nestahuje. Neposílat e-maily, Fresh Key, obsah zpráv, dokumentů, URL s citlivými parametry ani interní ID. Zabránit duplicitě stávajících tagů a vypnout či omezit automatické rozšířené měření podle aplikace. Ověřit odvolání souhlasu, deaktivaci a GA4 DebugView zvlášť. Dashboard bude později v Bobanovi.

## Nasazení

Použít standardní kumulativní source-overlay z download/ po úspěšném CI; zachovat .env a databázi, restartovat Passenger a ověřit /v1/health, /admin/analytics, uložení a čtecí API. Před nasazením zálohovat kód a DB. Rollback obnoví předchozí zdrojové soubory; analytické řádky zůstanou v DB a starší verze je nevyužívá.
