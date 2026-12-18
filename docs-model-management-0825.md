# Fresh AI Engine 0.8.25 – modely jednoduše (#56)

## Provoz
Nasadit kumulativní ZIP a ověřit SHA-256 podle manifestu jako u 0.8.24, zálohovat DB a restartovat Passenger. Nullable `model_routes.archived_at` se přidá stávající aditivní migrací. Klíče, ceny existujících modelů, route_code, tarifní a účetní historie zůstávají. Cron zůstává stejný, bez nových procesů.

## Superadmin → Modely a routing
- Jeden seznam registrovaných a katalogových modelů; filtry poskytovatele, jména a stavu. Výchozí Přehled nezobrazuje archiv, lokální test ani neznámé položky z API. Pokročilé nastavení a dokumentační kontrola jsou v detailech.
- **Ověřit a aktivovat** u nového/neaktivního modelu: výslovně schválený placený test (odhadový limit 0,25 USD/model, ne garance dodavatelské faktury), automatická aktivace pouze při úspěchu. Nový katalogový model se založí z doložené ceny, bez změny existujících cen. Selhání nechá model neaktivní, detail jobu/náklad dostupný. Již ověřený deaktivovaný model lze ručně aktivovat.
- Vyber i více modelů a potvrď společný odhad: max. 20 v jedné dávce, zpracování vždy po jednom v existujícím cronu. Počet aktivních tras není omezen; rozpočet, dovednosti, guardy, kvalita a dostupnost rozhodují při každé úloze. Zrušení zastaví čekající testy, již spuštěný doběhne. Žádné automatické placené testy.
- **Deaktivovat** vyřadí z běžného výběru; **Archivovat model** schová ze základního seznamu a zachová všechny záznamy. Obnovit lze jako neaktivní s novým ověřením, pokud není oficiálně ukončen. Archivované trasy se nepoužijí ani při vynucení testu. Dokončující se starý test po archivaci nesmí znovu aktivovat model.
- Cron automaticky archivuje prokazatelně ukončené modely na oficiálních API (Sonnet 4.5), nikoliv proxy nebo přesměrované aliasy. Nenalezené ID v katalogu není důkaz ukončení. Náhrada zůstane volitelná a viditelná; žádná automatická placená aktivace.
- Cron registruje cenu z doložené předvolby pouze pro model přesně nalezený v posledním úspěšném API seznamu (oficiální endpoint, nastavený klíč, max. 48 hodin starý záznam), neaktivně. Nevynucuje nový tarif existujícího modelu, nevytváří duplikáty a neobnovuje archivované modely. Neznámé modely bez ceny jsou v Další z API, kde lze doplnit cenu ručně. Změny oficiálních dokumentů jsou stále upozornění k lidské kontrole, nikoliv automatické přepsání ceny/EOL.
- Provozní metriky za 30 dní jsou technické, nikoli benchmark kvality. Detail uvádí počet známých nákladů a feedback vzorků.

## Přijetí
Po nasazení zkontrolovat archiv Sonnet 4.5, kliknout na GPT-6 Luna „Ověřit a aktivovat“, zkontrolovat výsledek a následně úlohu v Fresh Chatu/rozhodnutí routeru. Vybraný další model lze ověřit stejným způsobem bez manuálního přidávání. Při výpadku cronu použít individuální ověření, synchronizace a hromadná fronta čekají na cron. Produkční dostupnost a faktickou cenu ověřit s reálným API klíčem. 
