# Fresh Media Optimalizer 2.0.0-beta.5 – pilotní ostré zpracování

Navazuje na beta.4 bez nové inventury (`fmo2_job`, tabulky `wp_fmo2_items` a `wp_fmo2_log` zůstávají zachovány). Nenahrává nový WebP ani nemění URL. Optimalizuje pouze soubory JPEG a jejich existující JPEG náhledy.

## Opravy
- Profil JPEG je zamknutý na kvalitě schváleného nedestruktivního testu; změna nastavení během schválené úlohy je odmítnuta.
- Vlastní komprese každého JPEG vytváří soubor ve stejné složce, ověří JPEG a rozměry, a pouze když je menší, provede atomické přejmenování na původní cestu. Při chybě zůstává originál. Nevytváří trvalé zálohy.
- Při úspoře menší než 2 % nebo 1 KB ponechá původní soubor, aby zbytečně nepřekódovával JPEG pro zanedbatelné bajty.
- Neoptimalizuje soubory s jinou příponou ani obrázky nad 18 megapixelů (ochrana paměti).
- Worker používá exkluzivní zámek se samostatným identifikátorem a časem expirace, s krátkými adaptivními dávkami: 2–4 media/úlohu, nejvýše 8 s mezi začátky dalších souborů, pauzy 10/20/35 s podle skutečného zatížení; jedno zpracování obrázku může překročit 8 s.
- Nezpracovaná položka po pádu se vrátí do fronty nejdříve po 180 s; po druhém pádu je přeskočena, aby se nezasekla celá knihovna.
- Automatické pozastavení při chybovosti alespoň 20 % a nejméně 10 chybách po 25 zpracovaných souborech.
- Po prvních 100 ostrých mediálních záznamech přejde do fáze `pilot_review`. V dashboardu se zobrazí posledních 25 zpracovaných médií s odkazy na stránku/produkt a tlačítko pro pokračování.
- Kontrola WP-Cron / Action Scheduler pokračuje jako v beta.4. Bez funkčního plánovače nemůže žádný WordPress plugin garantovat autonomní běh.
- Zachována integrace Fresh Console a existující update.json konektor.

## Postup při nasazení
1. Před změnou zálohujte soubory pluginu a databázi (zejména `fmo2_job`, `fmo2_items` a `fmo2_log`). Ověřte, že je záloha uložená mimo hosting.
2. Nahrajte ZIP aktualizací stávajícího pluginu, nikoli paralelní instalací. Ověřte zobrazenou verzi beta.5 a zachovaný výsledek analýzy/vzorku.
3. Nechte kvalitu 82. Pokud současný vzorek není z beta.4 a není bezpečný, proveďte nový nedestruktivní vzorek.
4. Po kontrolách a externí záloze klikněte „Schválit a spustit vše“. To spustí pouze omezený pilot 100 záznamů.
5. Po `pilot_review` ověřte obrázky odkazované v nové tabulce. Klikněte „Potvrdit prvních 100 a pokračovat“.
6. Sledujte počítadlo chyb a skutečnou úsporu. Při nečekaném zatížení nebo chybách stiskněte „Pozastavit“.

## Plánovač
Pro spolehlivost přes noc doporučujeme existující serverový cron pro WordPress:
`cd /home2/lauhannq/adrenalinerace.eu && wp cron event run --due-now --quiet`
Lze jej spouštět jednou za minutu, **pokud není totéž již zajištěno hostingem**. Nepřidávejte duplicitní cron bez ověření. Action Scheduler sám používá plánování WordPressu, ale faktické spouštění závisí na funkčním cron runneru.

## Omezení testovacího vydání
Neproběhl integrační test na produkčním hostingu, jen PHP/JS syntaktická kontrola a izolovaný test atomického nahrazení JPEG. Závisí na PHP image editoru, MariaDB, Action Scheduler, správných file permissions a na podmínkách serveru. Stále jde o beta verzi, ne garanci nulového rizika. JPEG je ztrátový formát: po potvrzené kompresi již nelze obnovit původní kvalitu bez zálohy. Ověření na stagingu je doporučené.
