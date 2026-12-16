# Fresh AI Engine — zákaznické UX (#47), návrh k přejímce

První etapa: výhradně zákaznická navigace, typografie a stránka Optimalizace obrázků. Admin konzole není měněna. Fresh Design 1.0.0 tokeny jsou převzaty beze změny z Karel @ c0a0ea4b9ed1d8126e832055039160ee7d4310a4, Fresh Typography / UX 1.2.0 je implementován scoped adaptérem. Zákaznické menu nepřidává vzdálená volání; zůstatek je z existujícího ledgeru pro přihlášený účet. Feedback není pracovní položka menu; stávající endpointy a technická podpora zachovány. Centrální heslo se mění pouze v centrálním účtu, lokální změna má CSRF, ověření současného hesla a zneplatnění existujícího reset tokenu.

Přejímka: automatické testy zákaznického menu a hesel, mobil 375 px / 200 % zoom, nízký viewport, dlouhý e-mail, klávesnice, všechny podstránky a skutečný zůstatek; ověřit centrální odkaz a přihlášení po změně hesla na stagingu. Zkontrolovat všechny formuláře Fresh Media, disabled režim a kompatibilitu tabulek.

Další etapa WP #42: ve Fresh Core Console již existuje kontrakt plugin hlaviček. Stávající Fresh Admin Slug je chybně admin.php místo upload.php a Fresh Tabs odkazují na zatím neimplementované nastavení; opravit spolu s UI. Core není povinná závislost. Zachovat stávající pilotní ochrany, neměnit účetní workflow. Zdroj a ZIP musí být shodné, test_media_distribution kontroluje každý soubor. Nový balíček a manifest až po přejímce. Admin konzole AI Engine až samostatně.

Tento draft nemění produkční balíčky, čísla vydání ani manifesty. Do následného overlay musí být přidány nové soubory včetně lokální kopie tokenů.
