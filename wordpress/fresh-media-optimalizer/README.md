# Fresh Media Optimalizer 2.0.0-beta.2 — instalační / testovací verze

## Co je hotové

- Samostatný WordPress plugin bez závislosti na Fresh Core; integrace Fresh Console přes hlavičku.
- Nové dvouzáložkové rozhraní, analýza, pevně uložená fronta v databázi, náhodně rozložený kontrolní vzorek 25/50/100 obrázků, schválení, automatická dávková komprese, živý průběh, rolovací historie a odkazy na produkt či obrázek.
- Batch worker podporuje WooCommerce Action Scheduler (pokud je k dispozici), jinak WP-Cron. Funguje bez otevřené administrace **za předpokladu běžícího plánovače**.
- Nové uploady se řadí asynchronně; je nutné nastavení zapnout.
- Komprese JPG včetně WP náhledů v původním formátu, se zachováním URL a metadat, jen pokud je nový soubor menší a má stejné rozměry. Přepis se provádí přes dočasný soubor a krátkodobou vratnou kopii. Neponechává dlouhodobé zálohy.
- Původní aktualizační URL `https://freshcrackers.cz/nase-pluginy/fresh-media-optimalizer/update.json` a nabídka Fresh Crackers.

## Záměrně ještě NENÍ hotové pro produkční release 2.0

- WebP/AVIF hromadná výměna původního formátu a změny WordPress URL/metadata (nebezpečná operace; musí projít testy na reálném WP/WooCommerce).
- Bezpečná deduplikace souborů a kompletní inventura souborů mimo WordPress přílohy.
- Přesný předběžný odhad úspory před testem (zatím orientační koeficient 18 %; po testu projekce z měřeného vzorku).
- Plně doložené vyhledání *všech* umístění obrázku: zobrazuje parent, featured images a WC galerie, ostatní použití v Elementoru/HTML neprohledává.
- Běh při současných velkých importech ještě neumí měřit zatížení a automaticky zpomalovat podle externího zatížení; má pevný limit ~12 s a nejvýše 8 obrázků za worker.
- Test na konkrétním serveru PHP 8.4 / WP / Woo, funkční migrace z 1.4.0 a test aktualizačního feedu nebyly provedeny. **Nenasazovat přímo na produkční Adrenaline Race bez staging testu a externí zálohy.**

## Doporučený test

1. Vytvořit externí zálohu souborů a DB a instalovat ZIP na staging kopii WordPressu.
2. Ověřit tabulky `<prefix>fmo2_items` a `<prefix>fmo2_log` po aktivaci.
3. Nastavit profil kvality 82, nejprve vypnout automatickou optimalizaci nových uploadů.
4. Spustit analýzu, odejít z adminu a ověřit, že cron dávky dokončuje. Pokud neběží pravidelný systémový cron, konfigurovat `wp cron event run fmo2_worker` přes serverový cron nebo spouštění WP-Cronu.
5. Otestovat 50 obrázků, otevřít produkty a jejich galerie na veřejném webu, kontrolovat vizuální kvalitu.
6. Potom lze potvrdit hromadnou optimalizaci **na stagingu**, ověřit náhledy, varianty, checkout a galerie.
7. Vypnout plugin, znovu zapnout a ověřit obnovu stavu i zpracování nových uploadů.

## Omezení bezpečnosti

Výstupní JPEG může být kvalitativně odlišný, proces je ztrátový a před kompresí je vhodné provést externí zálohu. Vlastní komprese PNG zatím úsporu nepřináší. Celková úspora z 15 GB katalogu není zatím podložená. Plugin nepřepisuje produktové SKU, IDs, názvy ani vztahy WooCommerce.

## Oprava beta.2 – plánování analýzy

- Opravena kontrola pokračující dávky. Původní beta.1 při volání `as_next_scheduled_action` uvnitř běžící úlohy mohla považovat právě vykonávanou akci za čekající a nevytvořila následníka.
- Další běh se plánuje pouze tehdy, když není žádná **pending** úloha `fmo2_worker` v Action Scheduler skupině `fresh-media-optimalizer`.
- Přidán watchdog (každých 5 minut přes WP-Cron), který obnoví chybějící naplánovanou akci. WP-Cron stále vyžaduje návštěvy webu nebo systémové spouštění.
- Stav rozpracované analýzy v `fmo2_job` se při aktualizaci **neresetuje**.
- Ostatní limity beta verze a upozornění na staging nadále platí.


## beta.3 (2026-11-07)
- Preserves the completed scan and its item table on update.
- The review-stage `Otestovat vzorek` action now runs a fresh nondestructive sample with CURRENT settings (25/50/100). Prior beta.2 test may already have changed JPEG files; this update cannot restore them.
- Sample generation writes compressed comparison previews to uploads/fmo-previews and computes estimated bytes across original and registered sizes without changing them.
- Bulk approval is blocked unless a successful beta.3 safe sample has run with the current quality.
- All sampled items are also queued for actual bulk optimization after approval; prior versions skipped them.
- Automated uploads are gated on approved JPEG quality, independently of the checkbox, and will only run once quality has been reviewed and approved.
- JPEG only, PNG unchanged, no WebP conversion. Does not solve unmatched uploads size.
- IMPORTANT: on update, visit the plugin and run `Otestovat vzorek` again before approving.

## 2.1.0-beta.5 – zákaznické UX / Fresh Core Console

- Přehled pilotu, připojení, standardu, úlohy a dávky v samostatných kartách.
- Fresh Core Console: skutečný odkaz upload.php?page=fresh-media-optimalizer; odstraněna nefunkční záložka nastavení. Core není povinný pro běh pluginu. Společnou kontextovou hlavičku vykresluje Core.
- Lokální CSS jen na stránce pluginu; Poppins a typografie Fresh Library.
- Žádná změna zpracování obrázků, API, ledgeru, párování, dávky nebo bezpečnostních pojistek. Zůstává pilotní režim.
- ZIP a manifest v této vývojové větvi jsou pouze kandidát k přejímce; nepublikovat automaticky.
