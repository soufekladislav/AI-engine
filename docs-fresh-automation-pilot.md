# Fresh Automation pilot v1 – EXON

První funkční etapa standardu [Fresh Automation](https://github.com/soufekladislav/Karel/pull/41). Navazuje Karel #31 a #8. Tento pilot koordinuje existující dva read/refresh joby; není kompletní dynamický scheduler ani řízení všech procesů na serveru.

## Rozsah
- Jeden cron kontroluje splatné operace každou minutu. Spouští nejvýše jeden registrovaný background job v jeden okamžik, společný fcntl lock drží i child. Běh maximálně 4 minuty + ukončení. Oddělený 10min interval sběru s posunem 2 min a 15min GitHub sync s posunem 7 min UTC, nejvýše jeden repozitář za běh. Zmeškané intervaly se sloučí do posledního slotu, bez catch-up laviny. Evidence posledního běhu a bezpečný agregovaný výsledek bez raw logů, bez AI.
- Reuse ověřený přímý Engine interpreter a stávající Karel virtualenv wrapper. V případě selhání interpretu stav failed; neprovádí automatické přeinstalace.
- Stávající WP cron Adrenaline Race zůstává beze změny. Je mimo globální lock pilotu, stejně jako ostatní neregistrované procesy. Z tohoto důvodu nelze tvrdit, že jsou řízeny všechny úlohy serveru. Další kapacitní pravidla připojit k ověřeným údajům z projektu Karel – Provoz (serverové limity, metriky a inventář), nikoli odhadovaným limitům.
- Žádná DB migrace, změna webové aplikace, tokenů, restart ani změna hostingu.

## Nasazení – jednorázově
Po úspěšném CI nahraj pouze `scripts/fresh-automation.py` do existujícího adresáře AI Engine. Předpoklady: stávající `ops-collect.json`, stávající `scripts/collect-operations.py` a Karel `scripts/github-sync.py`; aktuální ověřený GitHub read token a allowlist. GitHub zápis se nespouští.

```bash
cd /home2/lauhannq/aiengine.freshcrackers.cz
python3 scripts/fresh-automation.py --install-cron
```

Instalátor čte existující crontab, uloží jeho privátní zálohu do `~/.fresh-automation/`, zachová AR i ostatní nesouvisející řádky, nahradí pouze řádky označené FRESH_AUTOMATION_V1/FRESH_OPS_COLLECT. Pokud objeví jiný přímo plánovaný collector nebo GitHub sync, odmítne změnu, aby nevznikla duplicita. Nepouštět více instalátorů současně. Kontrola existence interpreterů není test jejich runtime; skutečné běhy ověříme z výsledků.

```bash
python3 scripts/fresh-automation.py --status
```

Status je poslední pokus každého jobu; log `~/.fresh-automation/dispatcher.log` obsahuje redigované výsledky, nikoli zprávy či tajemství. Po instalaci už není potřeba spouštět ručně collector ani GitHub sync. Ověřit dva automatické běhy každé úlohy, čerstvost Engine manifestu, dobu běhu, počty repo a zátěž uživatelského provozu. Pokud GitHub výsledek obsahuje partial/failed, stav attention. Stav ok s checked=0 znamená, že nebyl splatný repo, nikoli úplnou přejímku.

## Omezení a rollback
Pilot má statický konzervativní limit 1, neměří skutečné CPU/PMEM/NPROC/EP ani neřídí WP cron, nemá globální dynamické limity, UI správy ani automatickou rotaci logů. V produkci je nutné ověřit runtime, časové limity a dopad. Pokud instalace selže, existující crontab se nemění do fáze finálního zápisu. Rollback: obnovit konkrétní zálohu crontabu z instalačního výstupu po kontrole, že neztratíš novější ruční změny; nikoli přepisovat jiné úlohy naslepo. Stavová data nemají zákaznický obsah.
