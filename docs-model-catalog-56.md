# Fresh AI Engine 0.8.24 – katalog, ceny a porovnání (P0/P1, #56)

## Nasazení / přejímka

- Zálohuj soubory a DB. Stáhni ZIP a manifest 0.8.24 z `download/` na main, ověř SHA-256, rozbal kumulativní source-overlay do existujícího kořene aplikace, restartuj Passenger/LSWSGI. `.env` a API klíče se nemění. Žádné nové tabulky; používá stávající runtime_settings, model_routes, provider_tariff_versions, job_attempts, attempt_cost_records a job_feedback.
- `/v1/health`: 0.8.24. Otevři Superadmin → Modely a routing. Katalog poskytovatelů a registr jsou oddělené: vyber Přidat doporučené jako neaktivní, nebo jednotlivý model. Již nastavené modely, ceny a aktivace import nepřepisuje.
- Existující `cron_worker.py` / `app.worker.process_batch()` každý cyklus nejvýše jeden zdroj katalogu NEBO jeden placený, výslovně schválený modelový test po obsluze běžných jobů. Ponech současný cron pod flock; žádný nový proces, paralelní worker ani scheduler. Bez funkčního pravidelného cronu je stav čekající, nikoliv fingované obnovení. Každý zdroj se zkouší denně, ruční Obnovit katalog zařazuje kontrolu se dvěma minutami mezi pokusy stejného zdroje. Při chybě zachovává poslední úspěšný seznam, datum i stav chyby. Klíče nikdy neposílá do dokumentačních URL.
- API seznamy OpenAI/DeepSeek (/models), Anthropic (/models, stránkování), Gemini (/models, generateContent, stránkování) jsou viditelnost pro konkrétní klíč; maximálně 3 stránky / 250 ID na snapshot, částečný seznam označen. Seznam nemusí být úplný, ztracené ID neznamená automaticky ukončení. Katalog neaktivuje modely.
- Referenční ceny: základní USD/mil. textových tokenů, standardní krátký kontext; DeepSeek peak, cache miss. Odlišné ceny dlouhého kontextu, cache, nástroje, smluvní tarify a slevy se nepromítají automaticky do dvoupoložkového ceníku Routeru 2.4. Referenční cena 3.6 Flash se přepne v návrhu k 1.1.2027, nikoli v účtované ceně. Cena se schvaluje ručně ve formuláři (staré i nové částky verzované stávajícím tarifním mechanismem). Historické joby zůstávají na vlastním snapshotu. Neznámé ceny se nevymýšlejí.
- Denní kontrola oficiálních ceníků a EOL dokumentace je detekce změny normalizovaného veřejného textu pomocí SHA-256; první úspěšné načtení vyžaduje kontrolu, další odlišný otisk znovu označí zdroj. Není to univerzální strojově čitelný ceník: změna může souviset i s jinou částí dokumentace. Nepřepisuje ceny ani termíny ukončení z HTML. Potvrdit kontrolu pouze po přečtení zdroje, není potvrzením ceny. Nové ověřené EOL z API dokumentace uložit přímo v editoru modelu (potvrzený termín, náhradní ID a kontrola oficiálního zdroje; není třeba aktualizace kódu); dokud jiný model pouze chybí v seznamu, neblokovat fungující trasu.
- Oficiální Anthropic Sonnet 4.5 (i datovaný alias) ukončen 30.11.2026; Opus 4.5 k 22.1.2027. Router vyloučí potvrzený ukončený model pouze na příslušném oficiálním API endpointu; proxy může mít jiný životní cyklus. Zobrazuje doporučenou náhradu, nezapíná ji. Gemini 2.5 Flash je přesměrovaný alias, neblokovat; DeepSeek staré Flash aliasy přesměrovány. Datum ukončení GPT-5.6 Luna API není v použitém zdroji potvrzeno; doporučený přechod na GPT-6 Luna není oznámené EOL.
- Testování: vyber max. 4 neaktivní modely s cenou a klíčem, potvrď placené ověření (preflight limit 0,25 USD na model, tedy 1 USD pro dávku; ne garance faktury dodavatele). Zpracování sekvenčně, čekající testy lze zrušit, již spuštěný doběhne; žádný automatický retry po přerušení. Každý test přes stejnou trasu (bez náhradního modelu), stejný kontrolní výstup OK a audit jobu. Pouze úspěšný test odemyká ruční aktivaci. Při selhání zkontroluj detail a klíč; testy nenahrazují ověření všech typů úloh.
- P1: kompaktní tabulka, aktuální konfigurace a referenční rozdíl, 30 dní produkčních pokusů, počet vzorků, technická úspěšnost, průměrná odezva, skutečně evidovaný známý náklad a počet známých nákladů, přijetí odpovědi z feedbacku. Bez vzorku se zobrazuje pomlčka. Modely s různou skladbou úloh nejsou srovnatelným benchmarkem; nastavená kvalita 1–5 je lokální odhad. Žádný nový placený benchmark na pozadí. Router 2.4 dál vybírá podle vhodnosti, režimu, ceny a historie.

## Podklady ověřené 17.12.2026

- https://developers.openai.com/api/docs/models
- https://developers.openai.com/api/docs/pricing
- https://developers.openai.com/api/docs/deprecations
- https://developers.openai.com/api/docs/models/gpt-6-astra
- https://developers.openai.com/api/docs/models/gpt-6.2-astra
- https://platform.claude.com/docs/en/models/opus-5-5/overview
- https://platform.claude.com/docs/en/models/haiku-5-5/overview
- https://platform.claude.com/docs/en/about-claude/model-deprecations
- https://aistudio.google.com/docs/pricing
- https://aistudio.google.com/docs/deprecations
- https://api-docs.deepseek.com/quick_start/pricing/

## Akceptace

Lokální automatické testy bez živých klíčů: registrace a import bez duplicit, zachování aktivních tras a ceny, stránkování a chyby seznamu, hlídání dokumentace, EOL a aliasy, explicitní dávka/limity, skutečné metriky a oprávnění. Produkční přejímka uživatelským klíčem: ověř dostupnost jednotlivých modelů (včetně GPT-6.3 Astra), dokumenty, cron a náklad, až poté aktivace. Nevydávat katalog za kompletní seznam dostupných modelů konkrétního účtu před první skutečnou synchronizací.
