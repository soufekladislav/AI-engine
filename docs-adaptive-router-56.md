# Fresh AI Engine 0.8.23 · Router 2.4.0 (#56)

## Co se mění
- Superadmin → Modely a routing: vlastní model ID a provider, vstupní/výstupní ceny v USD za milion tokenů, kvalita, schopnosti, nastavitelný profil uvažování a volitelný profil dovedností. Nový model je vypnutý. Po testu lze samostatně aktivovat; změna protokolu vyžaduje deaktivaci a nové ověření. Předvolby jsou orientační, nejsou automaticky instalovány. Existující konfigurace a historie zůstávají beze změny. Nulový ceník není bezplatný model a v automatickém výběru se nepoužívá.
- Ověření je jednorázová autorizovaná testovací úloha na konkrétní trase, bez fallbacku, s kontrolou odpovědi OK, odhadem nejvýše USD 0,25 a existující evidencí skutečných nákladů platformy. Test nezakládá debet zákazníka. Opakování shodného formuláře je blokováno; pokud pracovník během testu spadne, opakování je možné po 5 minutách. Jde o ověření základního přístupu a jedné kombinace parametrů, nikoli všech režimů nebo garanci budoucí dostupnosti.
- Router bez dalšího klasifikačního volání odvozuje záměr a složitost, pracuje s posledními uživatelskými zprávami (včetně bounded working_context), respektuje explicitní economy/balanced/best/high a specializované operace. Aktuální uživatelský dotaz má přednost. Záměr nemění oprávnění ani nespouští externí nástroje.
- Protokoly uvažování rozlišují OpenAI Chat Completions, DeepSeek Chat Completions, Anthropic Messages a Gemini generateContent; neznámý model ve výchozím nastavení nedostane spekulativní parametr. Ověření přístupu konkrétní kombinaci modelu/účtu se provádí až operátorem. Rozpočet přísně omezuje *odhad*, ne fakturu poskytovatele; tokenový limit se nezvyšuje. Poskytovatel může účtovat rozdílné ceny podle tieru, kontextu, cache a reasoning. Ceny z usage se evidují stávajícím ledgerem a verzemi tarifu, nikoli novým kreditovým systémem.
- Model-specific chyby 400/404/422 bez account-level problému zablokují trasu, nikoli celý provider. Chybný test neaktivního modelu vůbec neblokuje provoz ostatních tras stejného poskytovatele. Před použitím zálohy se znovu kontroluje její rozpočet, dostupnost a deaktivace. Média a search-only zůstávají u dedikovaných dispatch cest.
- Superadmin používá stávající Fresh Design tokeny a zákaznický shell s responzivním menu a spodní správou; všechny odkazy zůstaly zachované.

## Nasazení EXON / Passenger
1. Zálohuj soubory a databázi, uchovej předchozí ZIP a manifest 0.8.22. Nesahej na .env, runtime DB, konfiguraci klíčů nebo workerů. 
2. Po zeleném CI stáhni kumulativní `download/fresh-ai-engine.zip` a `download/manifest.json` verze 0.8.23; ověř hash SHA-256 dle manifestu. Rozbal do kořene existující aplikace (source-overlay, nikoli clean install). Stávající prostředí a requirements zachovej.
3. Restartuj Passenger (standardní `touch tmp/restart.txt`). Startup `ensure_schema_upgrades` aditivně doplní model_routes.reasoning_profile, verification_state a verified_at. Původní NULL hodnoty zachovávají legacy trasy. Není potřeba znovu importovat kompletní SQL schéma; DB účet musí mít právo ALTER.
4. Ověř `GET /v1/health` (0.8.23-cpanel-wsgi, 2.4.0-adaptive); otevři účet i Superadmin → Modely a routing. Při problému vrať původní soubory a restartuj Passenger; aditivní nullable sloupce lze ponechat.
5. Otestuj na reálném účtu jedno levné placené volání. Zkontroluj cenu, konfiguraci AI klíče, detail úlohy, usage, verzi ceníku a náklad. Aktivuj nové modely jednotlivě. Neukládej nulové ceny; ověř ceny u dodavatele (zejména dlouhý kontext, caching, jiné účtovací třídy).

## Provozní přejímka před uzavřením #56
- Existující Fresh Chat a Fresh Media: funkční bez změny klientského API. Žádné automatické volání nově přidaného modelu. Přidat, ověřit, aktivovat, deaktivovat a změnit cenu; historický tarif zůstává.
- Ověřit po jednom testu na skutečném modelu: pozdrav, krátké navázání na předešlé možnosti, strategické rozhodnutí, explicitní režim, krátký JSON; porovnat detail uvažování a skutečnou spotřebu. Ověřit příliš malý rozpočet bez volání a chybu modelu bez zablokování ostatních tras. Testy lokálně/CI používají simulované providery, žádné placené volání.
- Zkontrolovat menu, mobilní 375 px/200 % zoom, klávesnici, všechny existující admin moduly a zákaznický účet.
- Ceny jsou odhady standardních vstupních a výstupních tokenů, nikoliv faktury. Ověření skutečného účtu a dlouhých kontextů je produkční přejímka, nikoliv součást CI.

## Odkazy na protokoly
- https://developers.openai.com/api/docs/guides/reasoning?api-mode=chat
- https://api-docs.deepseek.com/guides/thinking_mode/
- https://platform.claude.com/docs/en/build-with-claude/effort
- https://ai.google.dev/gemini-api/docs/thinking

### 0.8.24 · Karel
GET /v1/health vrací coding_provider_filter=true. Pro task_type=coding volitelný
context.coding_provider omezí všechny kandidáty včetně záložních na zadaného
poskytovatele. Pokud žádná trasa neprojde běžnými kontrolami, běh skončí chybou.
Ostatní úlohy používají stávající výběr. Před pilotem ověř DeepSeek v administraci.
