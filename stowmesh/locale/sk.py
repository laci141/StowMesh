"""Slovak translations of the server's messages (English template -> Slovak template with the same {fields})."""
MESSAGES = {
    # stowmesh/api/errors.py
    "The request body cannot be read: it must be JSON in UTF-8 nested at most {depth} levels":
        "Telo požiadavky sa nedá prečítať: musí byť JSON v UTF-8 vnorený najviac {depth} úrovní",
    "The data is nested deeper than {depth} levels": "Údaje sú vnorené hlbšie ako {depth} úrovní",
    "The server is overloaded, try again in a moment": "Server je preťažený, skúste znova o chvíľu",
    "The database is not available, try again in a moment": "Databáza nie je dostupná, skúste znova o chvíľu",
    "Invalid or expired token": "Neplatný alebo expirovaný token",
    "Internal server error": "Interná chyba servera",
    "The request contains a NUL character": "Požiadavka obsahuje znak NUL",
    "The query has more than {n} parameters": "Dotaz má viac ako {n} parametrov",
    "The request body is larger than {n} B": "Telo požiadavky má viac ako {n} B",
    "Log in first (PIN)": "Najprv sa prihláste (PIN)",
    "A value in the request is out of the allowed range": "Hodnota v požiadavke je mimo povoleného rozsahu",
    "The text contains an invalid character": "Text obsahuje neplatný znak",
    "Unknown path": "Neznáma cesta",
    "Invalid data in the request": "Neplatné údaje v požiadavke",
    # stowmesh/core.py
    "Transition not allowed {entity}: {frm} -> {to}": "Nepovolený prechod {entity}: {frm} -> {to}",
    "Transition of {entity} to {to} requires a reason": "Prechod {entity} do {to} vyžaduje dôvod",
    "{entity} {id} changed its state meanwhile": "{entity} {id} zmenil stav medzitým",
    "The stock row would have more than {max}": "Riadok zásoby by mal viac ako {max}",
    "The tag belongs to another item": "Nálepka patrí inému artiklu",
    "Stock {id} does not have {qty} free": "Zásoba {id} nemá voľných {qty}",
    "Quantity": "Množstvo",
    "{what} is not a number ({value})": "{what} nie je číslo ({value})",
    "{what} is out of range (at most {max})": "{what} je mimo rozsahu (najviac {max})",
    "{what} has at most 3 decimals ({q})": "{what} má najviac 3 desatinné miesta ({q})",
    "{what} must be non-negative ({q})": "{what} musí byť nezáporné ({q})",
    "{what} must be positive ({q})": "{what} musí byť kladné ({q})",
    "The step requires the role {roles}": "Krok vyžaduje rolu {roles}",
    "Location {id}": "Lokácia {id}",
    "{what} does not exist": "{what} neexistuje",
    "{what} {id} does not exist": "{what} {id} neexistuje",
    "Location {code} is not an active location of this warehouse": "Lokácia {code} nie je aktívna lokácia tohto skladu",
    "Tag {code} is on an inactive location": "Nálepka {code} je na neaktívnej lokácii",
    "{code} is a loan location — goods go there only by lending":
        "{code} je lokácia výpožičiek — tovar na ňu ide iba požičaním",
    "The text contains a NUL character": "Text obsahuje znak NUL",
    "The text contains an invalid character (a lone half of a UTF-16 pair)":
        "Text obsahuje neplatný znak (osamotená polovica páru UTF-16)",
    "{code} is not a tag code": "{code} nie je kód nálepky",
    "{code} is not a label of the warehouse yet — confirm it as a new label":
        "{code} ešte nie je nálepka skladu — potvrď ju ako novú nálepku",
    "Adopted label {code}": "Prevzatá nálepka {code}",
    "Label {code} was imported ({source}), not adopted by a scan":
        "Nálepka {code} bola importovaná ({source}), neprevzal ju sken",
    "Label {code} already holds goods or has movements — it stays a label":
        "Na nálepke {code} už je tovar alebo má pohyby — zostáva nálepkou",
    "{codes} is a label adopted in the warehouse — the office takes it back first (Adopted labels)":
        "{codes} je nálepka prevzatá v sklade — kancelária ju najprv vráti (Prevzaté nálepky)",
    "Tag {code} has a wrong check digit": "Nálepka {code} má zlú kontrolnú číslicu",
    "Tag {code} was not printed by this system": "Nálepka {code} nebola vytlačená týmto systémom",
    "Allocation {id} has {rest} open, not {q}": "Rezervácia {id} má otvorených {rest}, nie {q}",
    "Allocation {id} changed meanwhile": "Rezervácia {id} sa medzitým zmenila",
    # stowmesh/domain.py
    "A step from a scanner must carry the device": "Krok z čítačky musí niesť zariadenie",
    "Step {step} was already used with other data ({command})": "Krok {step} už bol použitý s inými údajmi ({command})",
    "A step from a device must carry a step ID (Z8)": "Krok zo zariadenia musí niesť ID kroku (Z8)",
    "The data kept changing during the step": "Údaje sa opakovane menili počas kroku",
    "A record with the same key already exists": "Záznam s rovnakým kľúčom už existuje",
    # stowmesh/admin.py
    "Warehouse {id}": "Sklad {id}",
    "Warehouse": "Sklad",
    "There are several warehouses in the system — choose the warehouse": "V systéme je viac skladov — zadaj sklad",
    "A zone code has 1–10 characters A–Z, 0–9, _ and hyphen": "Kód zóny má 1–10 znakov A–Z, 0–9, _ a pomlčku",
    "Location kind: {kinds}": "Druh lokácie: {kinds}",
    "Location code {code} must have 1–20 characters A–Z, 0–9 and hyphen":
        "Kód lokácie {code} má mať 1–20 znakov A–Z, 0–9 a pomlčku",
    "{code} has the form of a tag TG… — a location cannot have such a code":
        "{code} má tvar nálepky TG… — lokácia taký kód mať nesmie",
    "Location {code} already exists": "Lokácia {code} už existuje",
    "{code} is an adopted label — a scan would be ambiguous": "{code} je prevzatý štítok — sken by nebol jednoznačný",
    "{code} is an item barcode — a scan would be ambiguous":
        "{code} je čiarový kód artikla — sken by nebol jednoznačný",
    "Zone {code} does not exist": "Zóna {code} neexistuje",
    "A picking area has at most 40 characters": "Celok vychystávania má najviac 40 znakov",
    "template.{key}: a whole number {lo}–{hi}": "template.{key}: celé číslo {lo}–{hi}",
    "template must be an object": "template musí byť objekt",
    "Unknown layout parameter: {names}": "Neznámy parameter rozloženia: {names}",
    "template.racks: a list of 1–100 rack labels": "template.racks: zoznam 1–100 označení regálov",
    "A rack label has 1–6 characters A–Z and 0–9: {labels}": "Označenie regálu má 1–6 znakov A–Z a 0–9: {labels}",
    "template.pattern: text up to 60 characters": "template.pattern: text do 60 znakov",
    "template.pattern: only {rack}, {section}, {shelf} are allowed (e.g. {section:02d})":
        "template.pattern: povolené sú iba {rack}, {section}, {shelf} (napr. {section:02d})",
    "template.pattern must contain {rack}": "template.pattern musí obsahovať {rack}",
    "template.pattern: {section} exactly when sections > 0":
        "template.pattern: {section} práve vtedy, keď sections > 0",
    "The layout would give more than {n} locations at once": "Rozloženie by dalo viac ako {n} lokácií naraz",
    "Give either a list of codes (codes) or a rack layout (template)":
        "Zadaj buď zoznam kódov (codes), alebo rozloženie regálov (template)",
    "1–{n} locations at once": "Naraz 1–{n} lokácií",
    "A code repeats: {codes} — add {{section}} or {{shelf}} to the pattern":
        "Kód sa opakuje: {codes} — doplň vo vzore {{section}} alebo {{shelf}}",
    "{n} of {total} codes cannot be created, e.g. {first} — no location was created":
        "{n} z {total} kódov sa založiť nedá, napr. {first} — nezaložila sa žiadna lokácia",
    "A login has 2–64 characters A–Z, a–z, 0–9, dot, underscore and hyphen":
        "Login má 2–64 znakov A–Z, a–z, 0–9, bodku, podčiarkovník a pomlčku",
    "A name has 1–200 characters": "Meno má 1–200 znakov",
    "Unknown role {roles} (allowed: {allowed})": "Neznáma rola {roles} (povolené: {allowed})",
    "User": "Používateľ",
    "{login} is a service account — it is changed only from the command line":
        "{login} je služobný účet — mení sa iba cez príkazový riadok",
    "You cannot take away your own admin role or deactivate yourself":
        "Vlastnú rolu admin si vziať ani sa vypnúť nemôžeš",
    # stowmesh/carts.py
    "Run {id} is not your run in progress": "Jazda {id} nie je tvoja rozbehnutá jazda",
    "Tag {code} is not in the system": "Nálepka {code} nie je v systéme",
    "Tag {code} belongs to another item": "Nálepka {code} patrí inému artiklu",
    "Scan the place of the stop": "Naskenuj miesto zastávky",
    "The stop has {total} to collect, not {q}": "Zastávka má na zber {total}, nie {q}",
    "Order": "Výdajka",
    "Run {id}": "Jazda {id}",
    "Run {id} is {status}": "Jazda {id} je {status}",
    "Run {id} has no cart": "Jazda {id} nemá vozík",
    "Parcel {id}": "Balík {id}",
    "This item does not belong in this parcel": "Tento artikel do tohto balíka nepatrí",
    "The order has {total} on the cart to sort, not {q}": "Výdajka má na vozíku na triedenie {total}, nie {q}",
    "Run {id} has no merge or sorting place": "Jazda {id} nemá miesto spojenia ani triedenia",
    "The cart belongs to another place": "Vozík patrí na iné miesto",
    "The run still has goods on the shelves": "Jazda má ešte tovar na regáloch",
    "The parcel is not an open parcel of this order": "Balík nie je otvorený balík tejto výdajky",
    "The order has nothing to merge": "Výdajka nemá čo spojiť",
    "Some part of the order is not at the merge place yet": "Niektorá časť výdajky ešte nie je na mieste spojenia",
    # stowmesh/calibrate.py
    "The warehouse has no space model (areas), nothing to calibrate":
        "Sklad nemá model priestoru (celky), niet čo kalibrovať",
    # stowmesh/counting.py
    "A loan location is not counted — the loan overview is its check":
        "Lokácia výpožičiek sa neinventarizuje — kontrolou je prehľad výpožičiek",
    "Scope 'item' requires an item": "Rozsah 'item' vyžaduje artikel",
    "Location {code} is not in the warehouse of the count (Z7)": "Lokácia {code} nie je v sklade inventúry (Z7)",
    "A tag is counted in the round of the location it is on (Z32)":
        "Nálepka sa počíta v kole lokácie, na ktorej je (Z32)",
    "The location is being counted by count {id}": "Lokáciu práve počíta inventúra {id}",
    "Location {loc} has no open round in count {count}": "Lokácia {loc} nemá v inventúre {count} otvorené kolo",
    "You have counted this item twice already — someone else recounts it":
        "Tento artikel si už počítal dvakrát — prepočíta ho niekto iný",
    "Count": "Počet",
    "The mode is add, set, recount, check or not_found": "Režim je add, set, recount, check alebo not_found",
    "Not found = count 0": "Nenašiel som = počet 0",
    "Count {id} is {status}": "Inventúra {id} je {status}",
    "Tag {code} is not in the system — count the goods without the tag":
        "Nálepka {code} nie je v systéme — tovar spočítaj bez nálepky",
    "The round counts another item": "Kolo počíta iný artikel",
    "By the system tag {code} is elsewhere — it is not counted here":
        "Nálepka {code} je podľa systému inde — tu sa nepočíta",
    "Round of the tag": "Kolo nálepky",
    "The item is missing": "Chýba artikel",
    "Someone else entered it meanwhile — the sum is {sum}": "Medzitým zadal niekto iný — súčet je {sum}",
    "The item is counted already — correct the count": "Artikel už je spočítaný — oprav počet",
    "Sum of the count": "Súčet počtu",
    "Count {new} is more than {max} over the stock ({exp}) — check the entry":
        "Počet {new} je o viac ako {max} nad stavom ({exp}) — skontroluj zadanie",
    "The goods moved meanwhile — count the whole item again": "Tovar sa medzitým hýbal — spočítaj artikel celý znova",
    "The item is not counted yet — enter the count first": "Artikel ešte nie je spočítaný — najprv zadaj počet",
    "Items not counted: {n} — choose Not found or Skip for now for each":
        "Nespočítané artikle: {n} — ku každému Nenašiel som alebo Zatiaľ preskočiť",
    "The count does not match the stock: {items} — count once more":
        "Počet nesedí so stavom: {items} — spočítaj ešte raz",
    "Stock count": "Inventúra",
    "The run does not collect this item at this place": "Jazda na tomto mieste tento artikel nezbiera",
    "Run": "Jazda",
    "Count assignment": "Zadanie",
    "Count round": "Kolo",
    # stowmesh/outbound.py
    "Order line": "Riadok výdajky",
    "Order {doc} is {status}": "Výdajka {doc} je {status}",
    "Only an allocated order can be released (it is {status})": "Uvoľniť sa dá iba rezervovaná výdajka (je {status})",
    "Order {doc} is in wave {wave} — release the wave": "Výdajka {doc} je vo vlne {wave} — uvoľni vlnu",
    "{sscc} is not a parcel code (18 digits)": "{sscc} nie je kód balíka (18 číslic)",
    "A parcel belongs to an order or a shipment (exactly one of order_id, shipment_id)":
        "Balík patrí výdajke alebo zásielke (práve jedno z order_id, shipment_id)",
    "A parcel with code {sscc} already exists": "Balík s kódom {sscc} už existuje",
    "A parcel is created for an order in picking (it is {status})":
        "Balík sa zakladá k výdajke vo vychystávaní (je {status})",
    "A parcel with code {sscc} is in another warehouse": "Balík s kódom {sscc} je v inom sklade",
    "Parcel": "Balík",
    "Parcel {sscc} of order {doc} is still open": "Balík {sscc} výdajky {doc} je ešte otvorený",
    "The lot at this place is past its use-by date — it is not issued, the allocation will be replanned":
        "Dávka na tomto mieste je po dátume spotreby — nevydáva sa, rezervácia sa preplánuje",
    "Tag {code} is empty according to the system — recount": "Nálepka {code} je podľa systému prázdna — prepočet",
    "The item is marked with tags — scan the tag": "Artikel je označený nálepkami — naskenuj nálepku",
    "This place is not picked from (quarantine, returns or an inactive place) — take the goods from the place in the task":
        "Z tohto miesta sa nevychystáva (karanténa, vratky alebo neaktívne miesto) — vezmi tovar z miesta v úlohe",
    "The system does not record this item at the scanned place":
        "Na naskenovanom mieste systém tento artikel neeviduje",
    "This task changed meanwhile — continue by the new list":
        "Táto úloha sa medzitým zmenila — pokračuj podľa nového zoznamu",
    "Take at most {rest} from this place, not {q}": "Z tohto miesta treba vziať najviac {rest}, nie {q}",
    "The goods at this place are allocated to another order — it will be replanned and the step repeated":
        "Tovar na tomto mieste je rezervovaný pre inú výdajku — preplánuje sa a krok sa zopakuje",
    "Allocation": "Rezervácia",
    "The parcel was closed meanwhile": "Balík medzitým uzavreli",
    "Task {id}": "Úloha {id}",
    "Task {id} is not in your run": "Úloha {id} nie je v tvojej jazde",
    "The goods of the task are allocated at another place": "Tovar úlohy je rezervovaný na inom mieste",
    "Collecting onto a cart: scan the cart first": "Zber na vozík: najprv naskenuj vozík",
    "The cart of the run is already handed over at the sorting/merge place":
        "Vozík jazdy je už odovzdaný na mieste triedenia/spojenia",
    "The scanned tag does not have that many pieces": "Na naskenovanej nálepke nie je toľko kusov",
    "A shortage reason needs a code (1–20 characters) and a name": "Dôvod manka potrebuje kód (1–20 znakov) a názov",
    "The reason is not_found or short": "Dôvod je not_found alebo short",
    "Shortage reason {reason} is not in the code list": "Dôvod manka {reason} nie je v číselníku",
    "Task {id} has nothing to shorten": "Úloha {id} nemá čo skrátiť",
    "Replan request": "Požiadavka na preplánovanie",
    "Item": "Artikel",
    # stowmesh/waves.py
    "Setting {name} does not exist or is not changed by this command":
        "Nastavenie {name} neexistuje alebo sa nemení týmto príkazom",
    "Setting {name}: invalid value {raw}": "Nastavenie {name}: neplatná hodnota {raw}",
    "Setting {name}: {v} does not exist": "Nastavenie {name}: {v} neexistuje",
    "Setting {name}: hold code {code} does not exist": "Nastavenie {name}: kód blokovania {code} neexistuje",
    "Rule {rule} merges at level {g} — change it first": "Pravidlo {rule} zlučuje na úrovni {g} — najprv ho zmeň",
    "A change of the rules needs a reason": "Zmena pravidiel vyžaduje dôvod",
    "Rules cannot be valid in the past": "Pravidlá nemôžu platiť spätne",
    "Time {t} is not HH:MM": "Čas {t} nie je HH:MM",
    "Days are the digits 1 (Monday) to 7 (Sunday)": "Dni sú číslice 1 (pondelok) až 7 (nedeľa)",
    "A template code has 1–20 characters": "Kód šablóny má 1–20 znakov",
    "Unknown release mode {mode}": "Neznámy spôsob uvoľnenia {mode}",
    "Release at times needs times": "Uvoľnenie v čase potrebuje times",
    "Release at a count needs min_orders or max_wait_min":
        "Uvoľnenie pri počte potrebuje min_orders alebo max_wait_min",
    "Release by departure needs carrier_code": "Uvoľnenie podľa odvozu potrebuje carrier_code",
    "The carrier is missing": "Chýba prepravca",
    "User {id}": "Používateľ {id}",
    "Area {code} does not exist": "Celok {code} neexistuje",
    "The cart type code is missing": "Chýba kód typu vozíka",
    "Travel mode {mode} does not exist": "Spôsob presunu {mode} neexistuje",
    "Only allocated orders of the warehouse without another wave belong in a wave: {docs}":
        "Do vlny patria iba rezervované výdajky skladu bez inej vlny: {docs}",
    "Some order does not exist": "Niektorá výdajka neexistuje",
    "There is no allocated order in the wave": "Vo vlne nie je žiadna rezervovaná výdajka",
    "Wave": "Vlna",
    "Wave {no} is {status}": "Vlna {no} je {status}",
    "Wave template {code} does not exist": "Šablóna vlny {code} neexistuje",
    "Give orders or a wave template": "Zadaj výdajky alebo šablónu vlny",
    "No order for the wave": "Žiadna výdajka na vlnu",
    "Only a released wave can be returned (it is {status})": "Vrátiť sa dá uvoľnená vlna (je {status})",
    "Picking from the wave has started — it cannot be returned": "Z vlny sa už vychystáva — vrátiť sa nedá",
    "Only an open wave can be cancelled (it is {status}) — return a released one first":
        "Zrušiť sa dá otvorená vlna (je {status}) — uvoľnenú najprv vráť",
    "Wave template": "Šablóna vlny",
    "Give the warehouse (warehouse_id) or set the picker's scope of work":
        "Zadaj sklad (warehouse_id) alebo nastav rozsah práce skladníka",
    "Run {id} already handed over its cart — it waits for the merge":
        "Jazda {id} už odovzdala vozík — čaká na spojenie",
    "Run {id} is not yours": "Jazda {id} nie je tvoja",
    "{code} is not a cart": "{code} nie je vozík",
    "The run needs a cart of type {type}": "Jazda potrebuje vozík typu {type}",
    "Cart": "Vozík",
    "Cart {code} has another run in progress": "Vozík {code} má iná rozbehnutá jazda",
    "The run has goods on its cart — continue with it": "Jazda má tovar na svojom vozíku — pokračuj s ním",
    "There are goods on cart {code} — return them to the shelf": "Na vozíku {code} je tovar — vráť ho na regál",
    "Collecting onto a cart: scan the cart": "Zber na vozík: naskenuj vozík",
    "Wave {id}": "Vlna {id}",
    # stowmesh/space.py
    "Travel mode code {code}: 1–20 characters A–Z, a–z, 0–9, _":
        "Kód spôsobu presunu {code}: 1–20 znakov A–Z, a–z, 0–9, _",
    "The model must be an object with the lists spaces, nodes, edges, locations":
        "Model musí byť objekt so zoznamami spaces, nodes, edges, locations",
    "The model has {n} errors": "Model má {n} chýb",
    "Areas {codes} are not in the import, but locations, runs or the scope of work use them — list them in the import or move the locations first":
        "Celky {codes} nie sú v importe, ale používajú ich lokácie, jazdy alebo rozsah práce — uveď ich v importe alebo najprv presuň lokácie",
    "Areas to delete have child areas outside the import": "Celky na zmazanie majú podriadené celky mimo importu",
    "Give model (JSON) or csv (parts of the model in CSV), not both":
        "Zadaj model (JSON) alebo csv (časti modelu v CSV), nie oboje",
    "Area {scope} (scope) does not exist": "Celok {scope} (scope) neexistuje",
    "The template must be an object": "Šablóna musí byť objekt",
    "The template has {n} errors": "Šablóna má {n} chýb",
    "A block code has 1–16 characters A–Z, 0–9, _ and -": "Kód bloku má 1–16 znakov A–Z, 0–9, _ a -",
    "The code pattern gives the same codes to different locations — add {aisle}, {bay}, {level} or {side}":
        "Vzor kódu dáva rovnaké kódy rôznym lokáciám — doplň {aisle}, {bay}, {level} alebo {side}",
    "A location code is an adopted label: {codes}": "Kód lokácie je prevzatý štítok: {codes}",
    "The warehouse has no space model — walk_seq is entered manually":
        "Sklad nemá priestorový model — walk_seq sa zadáva ručne",
    "step must be at least 1": "step musí byť aspoň 1",
    "Location {code} does not exist": "Lokácia {code} neexistuje",
    # stowmesh/dispatch.py
    "Tracking numbers are sent as an object parcel: number": "Čísla zásielok sa posielajú ako objekt balík: číslo",
    "Parcel {key} is not a positive whole number": "Balík {key} nie je kladné celé číslo",
    "Parcel {id} is twice in the tracking numbers": "Balík {id} je v číslach zásielok dvakrát",
    "The tracking number of parcel {id} has 1–{max} characters": "Číslo zásielky balíka {id} má 1–{max} znakov",
    "The tracking number of parcel {id} has a non-printable character":
        "Číslo zásielky balíka {id} má netlačiteľný znak",
    "Order {doc} is {status} — {what}": "Výdajka {doc} je {status} — {what}",
    "the parcel no longer changes": "balík sa už nemení",
    "Parcel {sscc} is {status}": "Balík {sscc} je {status}",
    "Parcel {sscc} belongs to another part of the order (area {area})":
        "Balík {sscc} patrí inej časti výdajky (celok {area})",
    "main": "hlavný",
    "There are goods in parcel {sscc}": "V balíku {sscc} je tovar",
    "Only a picked order can be packed (it is {status})": "Zabaliť sa dá vychystaná výdajka (je {status})",
    "Open parcels: {codes} — close or cancel them": "Otvorené balíky: {codes} — uzavri ich alebo zruš",
    "Only a handed-over order can be shipped (it is {status})": "Odoslať sa dá odovzdaná výdajka (je {status})",
    "Order {doc} leaves with shipment {shipment} — ship the whole shipment":
        "Výdajka {doc} odchádza so zásielkou {shipment} — odošli celú zásielku",
    "Parcels {ids} are not parcels of this order to ship": "Balíky {ids} nie sú balíky tejto výdajky na odoslanie",
    "Cancelling an order needs a reason": "Zrušenie výdajky vyžaduje dôvod",
    "In a common parcel the cancelled order must be given": "V spoločnom balíku treba určiť zrušenú výdajku",
    "The parcel is not a parcel of this order": "Balík nie je balík tejto výdajky",
    "Order {doc} is {status} — only goods of a cancelled order are returned":
        "Výdajka {doc} je {status} — vracia sa iba tovar zrušenej výdajky",
    "There are not {q} pcs of this item in the parcel": "V balíku nie je {q} ks tohto artikla",
    "The parcel is neither open nor closed": "Balík nie je otvorený ani uzavretý",
    # stowmesh/orders.py
    "The priority is a whole number 0–100 (usual 50)": "Priorita je celé číslo 0–100 (bežná 50)",
    "Order {doc} is {status} — the priority no longer changes": "Výdajka {doc} je {status} — priorita sa už nemení",
    "ERP system": "Systém ERP",
    "ERP line {id} is empty or repeats in the document": "Riadok v ERP {id} je prázdny alebo sa v doklade opakuje",
    "Document": "Doklad",
    "Document {doc} already exists (version {v})": "Doklad {doc} už existuje (verzia {v})",
    "{what} has at most {n} characters": "{what} má najviac {n} znakov",
    "A note for line {id}, which is not in the document": "Poznámka k riadku {id}, ktorý v doklade nie je",
    "Note of line {id}": "Poznámka riadka {id}",
    "Note of the order": "Poznámka výdajky",
    "{name} must be an object": "{name} musí byť objekt",
    # stowmesh/items.py
    "An item category has at most 40 characters": "Kategória artikla má najviac 40 znakov",
    "An item needs a code in the ERP, an SKU and a name": "Artikel potrebuje kód v ERP, SKU a názov",
    "ERP system {id} does not exist": "Systém ERP {id} neexistuje",
    "Minimum quantity": "Minimálne množstvo",
    "Number of pieces in a pack": "Počet kusov v balení",
    "Code {code} belongs to {n} items — fix it in the master data":
        "Kód {code} patrí {n} artiklom — oprava v kmeňových dátach",
    "SKU {sku} already has another item ({other})": "SKU {sku} už má iný artikel ({other})",
    "An item with code {code} is not in the warehouse — item master data first":
        "Artikel s kódom {code} v sklade nie je — najprv kmeňové dáta artikla",
    "A barcode must have 4 to 64 printable characters and must not look like a tag":
        "Čiarový kód musí mať 4 až 64 tlačiteľných znakov a nesmie mať tvar nálepky",
    "Item names are an object language: name": "Názvy artikla sú objekt jazyk: názov",
    "Language {lang} is not a language code (en, de, pt-BR …)": "Jazyk {lang} nie je kód jazyka (en, de, pt-BR …)",
    "The item name in language {lang} has at most 200 characters":
        "Názov artikla v jazyku {lang} má najviac 200 znakov",
    "Further item codes are an object kind: list of codes": "Ďalšie kódy artikla sú objekt druh: zoznam kódov",
    "Code kind {kind} has 1 to 20 characters a–z, 0–9 or _": "Druh kódu {kind} má 1 až 20 znakov a–z, 0–9 alebo _",
    "Codes of kind {kind} are a list": "Kódy druhu {kind} sú zoznam",
    "Code {code} ({kind}) must have 1 to 64 printable characters":
        "Kód {code} ({kind}) má mať 1 až 64 tlačiteľných znakov",
    "An item has at most {n} further codes": "Artikel má najviac {n} ďalších kódov",
    "The photo is not in base64": "Fotka nie je v base64",
    "A photo is {types}": "Fotka je {types}",
    "The content of the photo is not {type}": "Obsah fotky nie je {type}",
    "A photo has at most {n} MB": "Fotka má najviac {n} MB",
    "The order of a photo is 1 to {n}": "Poradie fotky je 1 až {n}",
    "Barcodes of item {sku} are sent by the ERP": "Čiarové kódy artikla {sku} posiela ERP",
    "Item {sku} is retired": "Artikel {sku} je vyradený",
    "Code {code} is already a barcode, SKU, location or label":
        "Kód {code} je už čiarovým kódom, SKU, lokáciou alebo štítkom",
    "ERP system {id}": "Systém ERP {id}",
    "Items of ERP system {code} come from the ERP": "Artikle systému ERP {code} prichádzajú z ERP",
    "An item needs an SKU (1–40 characters) and a name": "Artikel potrebuje SKU (1–40 znakov) a názov",
    "An item with SKU {sku} already exists ({other})": "Artikel so SKU {sku} už existuje ({other})",
    "Item {id} is not in warehouse {code}": "Artikel {id} v sklade {code} nie je",
    "Item {id} already has movements or documents — the SKU cannot be changed":
        "Artikel {id} už má pohyby alebo doklady — SKU sa nedá zmeniť",
    "Barcodes are a list": "Čiarové kódy sú zoznam",
    "Item {id}": "Artikel {id}",
    # stowmesh/pickrules.py
    "Rules must be a list": "Pravidlá musia byť zoznam",
    "The rules have errors ({n})": "Pravidlá majú chyby ({n})",
    # stowmesh/inbox.py
    "Unknown message kind {kind}/{action}": "Neznámy druh správy {kind}/{action}",
    "A message needs erp_doc_id and a version >= 1": "Správa potrebuje erp_doc_id a verziu >= 1",
    "erp_doc_id at most {n} characters, version at most {v}": "erp_doc_id najviac {n} znakov, verzia najviac {v}",
    "Message {kind} {doc} v{v} already came with another content": "Správa {kind} {doc} v{v} už prišla s iným obsahom",
    "The content of a message must be a JSON object": "Obsah správy musí byť objekt JSON",
    "{key} is missing in the message": "V správe chýba {key}",
    "{what} must be a whole number ({v})": "{what} musí byť celé číslo ({v})",
    "{key} must be true or false ({v})": "{key} musí byť true alebo false ({v})",
    "barcodes must be a list of codes ({v})": "barcodes musí byť zoznam kódov ({v})",
    "Message": "Správa",
    "Warehouse {code} does not exist": "Sklad {code} neexistuje",
    "lines must be a list of lines": "lines musí byť zoznam riadkov",
    "The document has {n} lines, at most {max}": "Doklad má {n} riadkov, najviac {max}",
    "Line {line} needs erp_line_id, item_code and qty": "Riadok {line} potrebuje erp_line_id, item_code a qty",
    "due_at {v} is not an ISO 8601 time": "due_at {v} nie je čas ISO 8601",
    "due_at needs a time zone (e.g. 2026-12-05T15:00:00+01:00)":
        "due_at potrebuje časovú zónu (napr. 2026-12-05T15:00:00+01:00)",
    "Items of this system are kept by Stowmesh — the item message is not applied":
        "Artikle tohto systému vedie Stowmesh — správa item sa neuplatní",
    "The warehouse does not support a receipt cancellation from the ERP yet — the office solves it":
        "Storno príjemky z ERP zatiaľ sklad nepodporuje — vyrieši kancelária",
    "The warehouse does not support a change of receipt {doc} (version {v})":
        "Zmenu príjemky {doc} (verzia {v}) sklad nepodporuje",
    "{what} {doc} does not exist for this ERP system": "{what} {doc} pre tento systém ERP neexistuje",
    "Receipt part": "Časť príjmu",
    # stowmesh/receipt.py
    "Receipt line {id}": "Riadok príjmu {id}",
    "Receipt": "Príjemka",
    "Receipt line": "Riadok príjmu",
    "Damaged goods belong in quarantine, not on {code}": "Poškodený tovar patrí do karantény, nie na {code}",
    "The goods condition is {allowed}, not {condition}": "Stav tovaru je {allowed}, nie {condition}",
    "Return {doc} is received with a reason and the goods condition (receive_return)":
        "Vratka {doc} sa prijíma s dôvodom a stavom tovaru (receive_return)",
    "Receipt {doc} is {status}": "Príjemka {doc} je {status}",
    "Line {no} is {status}: {error}": "Riadok {no} je {status}: {error}",
    "Location {code} is a tag — goods are received onto a location (with a tag)":
        "Lokácia {code} je nálepka — prijíma sa na lokáciu (s nálepkou)",
    "A receiving correction needs a reason": "Oprava príjmu vyžaduje dôvod",
    "Stock {id}": "Zásoba {id}",
    "The stock does not come from receiving or is not on a location":
        "Zásoba nepochádza z príjmu alebo nie je na lokácii",
    "Receipt {doc} is {status} — a correction only by a count": "Príjemka {doc} je {status} — oprava už iba inventúrou",
    "The line has {qty} received": "Riadok má prijatých {qty}",
    "Receipt part {id}": "Časť príjmu {id}",
    "Receipt part {id} was sent {n}×, not {send_no}×": "Časť príjmu {id} bola odoslaná {n}×, nie {send_no}×",
    "The ERP already got receipt part {id} — only the ERP's answer to sending {n} can reject it":
        "Časť príjmu {id} už ERP dostalo — odmietnuť ju môže iba odpoveď ERP na odoslanie {n}",
    "The ERP has not got sending {send_no} of receipt part {id} yet":
        "Odoslanie {send_no} časti príjmu {id} ERP ešte nedostalo",
    "Message {id}": "Správa {id}",
    "Receipt part {id} is {status} — only a rejected one is sent again":
        "Časť príjmu {id} je {status} — znova sa posiela iba odmietnutá",
    "The receipt has {n} lines with a difference — they must be confirmed":
        "Príjemka má {n} riadkov s rozdielom — treba potvrdiť",
    # stowmesh/loans.py
    "The warehouse has no location for loans (kind loan)": "Sklad nemá lokáciu pre výpožičky (druh loan)",
    "The warehouse has more active loan locations — leave one active":
        "Sklad má viac aktívnych lokácií výpožičiek — nechaj aktívnu jednu",
    "Return due date {v} is not a date YYYY-MM-DD": "Termín vrátenia {v} nie je dátum RRRR-MM-DD",
    "Return due date {d} is in the past": "Termín vrátenia {d} je v minulosti",
    "A borrower needs an identifier (1–64 characters)": "Držiteľ potrebuje identifikátor (1–64 znakov)",
    "A new borrower needs a name": "Nový držiteľ potrebuje meno",
    "Borrower": "Držiteľ",
    "The borrower has unreturned loans — cannot be deactivated": "Držiteľ má nevrátené výpožičky — nedá sa deaktivovať",
    "Borrower {id}": "Držiteľ {id}",
    "Borrower {name} ({ident}) is not active": "Držiteľ {name} ({ident}) nie je aktívny",
    "The location has {have} free, not {q}": "Na lokácii je voľných {have}, nie {q}",
    "Location {code} ({kind}) does not lend": "Z lokácie {code} ({kind}) sa nepožičiava",
    "Loan": "Výpožička",
    "Loan {no} is closed": "Výpožička {no} je uzavretá",
    "Loan {no} has {rest} unreturned, not {q}": "Výpožička {no} má nevrátených {rest}, nie {q}",
    "The condition is sellable or damaged, not {condition}": "Stav je sellable alebo damaged, nie {condition}",
    "Location {code} is not active in the loan's warehouse": "Lokácia {code} nie je aktívna v sklade výpožičky",
    "A damaged thing belongs in quarantine, not on {code}": "Poškodená vec patrí do karantény, nie na {code}",
    "Nothing is returned to location {code} ({kind})": "Na lokáciu {code} ({kind}) sa nevracia",
    "Owner {id}": "Vlastník {id}",
    "The owner has an ERP system — their items come from the ERP":
        "Vlastník má systém ERP — jeho artikle prichádzajú z ERP",
    # stowmesh/stockops.py
    "Location": "Lokácia",
    "A tag cannot be in a tag": "Nálepka nemôže byť v nálepke",
    "Tag": "Nálepka",
    "The stock is not on a location": "Zásoba nie je na lokácii",
    "The move target is missing": "Chýba cieľ presunu",
    "The target is the same location": "Cieľ je tá istá lokácia",
    "Goods move to and from a loan location only by lending and returning":
        "Na lokáciu výpožičiek a z nej sa presúva iba požičaním a vrátením",
    "The location has {free} free, not {q} — a shortage write-off of {wo} from a count is pending":
        "Na lokácii je voľných {free}, nie {q} — čaká odpis manka {wo} z inventúry",
    "1 to 1000 tags at once": "Naraz 1 až 1000 nálepiek",
    "The code source has 1 to 40 characters": "Zdroj kódov má 1 až 40 znakov",
    "The codes are a non-empty list": "Kódy sú neprázdny zoznam",
    "A label code has 1 to 20 characters A–Z, 0–9, '-' and not the shape TG…: {codes}":
        "Kód štítka má 1 až 20 znakov A–Z, 0–9, '-' a nie tvar TG…: {codes}",
    "The code is already a location, barcode or SKU: {codes}": "Kód je už lokáciou, čiarovým kódom alebo SKU: {codes}",
    "The tag cannot be moved to {code}": "Nálepku nemožno presunúť na {code}",
    "Operation is switched on — the opening balance can no longer be written":
        "Prevádzka je zapnutá — počiatočný stav sa už nedá zapisovať",
    "Conversion {id} has no stock of the item on {code}": "Prevod {id} nemá na mieste {code} zásobu tohto artikla",
    # stowmesh/outbox.py
    "Message {id} does not exist for this ERP system": "Správa {id} pre tento systém ERP neexistuje",
    "Message {id} is {status}": "Správa {id} je {status}",
    "Message {id} was picked up by another adapter meanwhile — the lease expired":
        "Správu {id} medzitým vyzdvihol iný adaptér — prenájom prepadol",
    "Rejecting a message needs a description of the error": "Odmietnutie správy vyžaduje popis chyby",
    "Rejecting a receipt part needs who entered it (ctx)": "Odmietnutie časti príjmu potrebuje, kto ho zadal (ctx)",
    "Only a dead or rejected message returns to the queue (it is {status})":
        "Do fronty sa vracia iba dead alebo rejected (správa je {status})",
    "Only a dead or rejected message can be resolved manually (it is {status})":
        "Vyriešiť ručne sa dá iba dead alebo rejected (správa je {status})",
    "A rejected receipt part is handled by resend_receipt_part (send again) or ack_receipt_part (booked in the ERP manually)":
        "Odmietnutú časť príjmu rieši resend_receipt_part (poslať znova) alebo ack_receipt_part (zaúčtovaná v ERP ručne)",
    "Resolving a message needs a note of what was done in the ERP":
        "Vyriešenie správy vyžaduje poznámku, čo sa v ERP urobilo",
    "Closing a message needs a note of how the ERP settled it":
        "Uzavretie správy vyžaduje poznámku, ako ju ERP vybavilo",
    "The adapter closes only a rejected message, not a receipt part (message {id} is {type} {status})":
        "Adaptér uzaviera iba odmietnutú správu, nie časť príjmu (správa {id} je {type} {status})",
    # stowmesh/new_goods.py
    "Scan the place where you put the goods — there are more warehouses": "Naskenuj miesto, kam si tovar položil — skladov je viac",
    "Note": "Poznámka",
    "Write a reason": "Napíš dôvod",
    "The warehouse already knows code {code}: {sku} {name} — these are not new goods, receive them as goods not on a receipt":
        "Kód {code} už sklad pozná: {sku} {name} — nie je to nový tovar, prijmi ho ako tovar mimo príjemky",
    "{code} is not a maker's barcode (4 to 64 characters, not a code of a place or a tag)":
        "{code} nie je čiarový kód výrobcu (4 až 64 znakov, nie kód miesta ani nálepky)",
    "Tag {tag} is already in the warehouse — stick a new one": "Nálepka {tag} už v sklade je — nalep novú",
    "Tag {tag} already waits in the queue of new goods — stick a new one":
        "Nálepka {tag} už čaká vo fronte nového tovaru — nalep novú",
    "{code} is a tag — scan the place (shelf)": "{code} je nálepka — naskenuj miesto (policu)",
    "At most {n} photos": "Najviac {n} fotiek",
    "Take a photo of the goods — without a photo the office will not recognize them":
        "Odfoť tovar — bez fotky ho kancelária nespozná",
    "A new item needs the master data of a warehouse without an ERP": "Nový artikel potrebuje kmeň skladu bez ERP",
    "There are more master data of warehouses without an ERP — erp_system_id must be given":
        "Je viac kmeňov skladu bez ERP — treba určiť erp_system_id",
    "New goods": "Nový tovar",
    "New goods {id} are already processed": "Nový tovar {id} už je spracovaný",
    "New goods {id} are already rejected": "Nový tovar {id} už je zamietnutý",
    "Choose an existing item, or give the SKU and name of a new one":
        "Vyber existujúci artikel, alebo zadaj SKU a názov nového",
    "Reason": "Dôvod",
    "Item {sku} has no code in any ERP system": "Artikel {sku} nemá kód v žiadnom systéme ERP",
    "Receipt {id}": "Príjemka {id}",
    "Item {sku} belongs to a warehouse with an ERP — choose the line of its receipt from the ERP":
        "Artikel {sku} patrí skladu s ERP — vyber riadok jeho príjemky z ERP",
    "New goods {id} have no place — set the receipt location of the warehouse (setting receipt_location)":
        "Nový tovar {id} nemá miesto — nastav skladu miesto príjmu (nastavenie receipt_location)",
    "Receipt {doc} is for another warehouse": "Príjemka {doc} je pre iný sklad",
    "Document {doc} is a customer return, not a receipt": "Doklad {doc} je vratka od zákazníka, nie príjemka",
    "Line {no} of receipt {doc} is for another item, not {sku}": "Riadok {no} príjemky {doc} je na iný artikel, nie {sku}",
    "Line {no} of receipt {doc} still takes {rest}, the new goods are {qty} — the goods were perhaps received on it from "
    "the ramp; check the place and reject the row or choose another line":
        "Riadok {no} príjemky {doc} ešte prijme {rest}, nového tovaru je {qty} — tovar možno prijali na riadok z rampy; "
        "skontroluj miesto a riadok zamietni alebo vyber iný riadok",
    # stowmesh/issues.py
    "An issue reason needs a code (1–20 characters) and a name": "Dôvod výdaja potrebuje kód (1–20 znakov) a názov",
    "A project needs a code (1–20 characters) and a name": "Projekt potrebuje kód (1–20 znakov) a názov",
    "An issue with reason {reason} needs a project": "Výdaj s dôvodom {reason} vyžaduje projekt",
    "Project {code} does not exist": "Projekt {code} neexistuje",
    "Project {code} is closed": "Projekt {code} je uzavretý",
    "An issue needs at least one line": "Výdaj potrebuje aspoň jeden riadok",
    "An issue has at most {n} lines": "Výdaj má najviac {n} riadkov",
    "An issue line needs location_id, item_id and qty": "Riadok výdaja potrebuje location_id, item_id a qty",
    "Location {code} is in another warehouse": "Lokácia {code} je v inom sklade",
    "Nothing is issued from location {code} ({kind})": "Z lokácie {code} ({kind}) sa nevydáva",
    "An item of the issue does not exist": "Artikel výdaja neexistuje",
    "Items of different owners must be issued by separate issues":
        "Artikle rôznych vlastníkov treba vydať samostatnými výdajmi",
    "ERP system {id} does not belong to the owner of the items": "Systém ERP {id} nepatrí vlastníkovi artiklov",
    "The owner has more ERP systems — it must be given which one the issue goes to":
        "Vlastník má viac systémov ERP — treba určiť, do ktorého výdaj ide",
    "Issues without an ERP document are switched off in this warehouse":
        "Výdaj bez dokladu z ERP je v tomto sklade vypnutý",
    "An issue needs a reason": "Výdaj vyžaduje dôvod",
    "Unknown issue reason {reason}": "Neznámy dôvod výdaja {reason}",
    "Item {id} has no code in the ERP system of the issue": "Artikel {id} nemá kód v systéme ERP výdaja",
    "Location {loc} has {have} free, not {q}": "Na lokácii {loc} je voľných {have}, nie {q}",
    "The item is here in a tag — scan the tag ({tags})": "Artikel je tu na nálepke — naskenuj nálepku ({tags})",
    # stowmesh/parcel_checks.py
    "The check mode is items (only items) or qty (with the number of pieces)":
        "Režim kontroly je items (len artikle) alebo qty (s počtom kusov)",
    "Write how the difference was resolved": "Napíš, ako sa rozdiel vyriešil",
    "A note has at most {n} characters": "Poznámka má najviac {n} znakov",
    "Parcel {sscc} is shipped — a parcel in the warehouse is checked":
        "Balík {sscc} je odoslaný — kontroluje sa balík v sklade",
    "Parcel {sscc} is cancelled — a parcel in the warehouse is checked":
        "Balík {sscc} je zrušený — kontroluje sa balík v sklade",
    "The user is not active": "Používateľ nie je aktívny",
    "Parcel {sscc} already waits for a check": "Balík {sscc} už čaká na kontrolu",
    "The item of a check is an item number": "Artikel kontroly je číslo artikla",
    "An unknown code has 1–{n} characters": "Neznámy kód má 1–{n} znakov",
    "Parcel check": "Kontrola balíka",
    "Check {id} is a check of another parcel": "Kontrola {id} je kontrola iného balíka",
    "The check of parcel {sscc} is already {status}": "Kontrola balíka {sscc} už je {status}",
    "The check is assigned in another mode": "Kontrola je zadaná v inom režime",
    "Another person has the check of this parcel assigned": "Kontrolu tohto balíka má zadanú iný človek",
    "Parcel {sscc} is not yours — you can check it when the office assigns it to you":
        "Balík {sscc} nie je tvoj — skontrolovať ho môžeš, keď ti ho zadá kancelária",
    "Item {id} does not exist": "Artikel {id} neexistuje",
    "Check {id} is {status} — there is nothing to resolve": "Kontrola {id} je {status} — nie je čo vyriešiť",
    "Parcel {codes} has a difference at the check — the office must resolve it, or check it again":
        "Balík {codes} má pri kontrole rozdiel — kancelária ho musí vyriešiť, alebo ho skontroluj znova",
    # stowmesh/shipments.py
    "Shipment": "Zásielka",
    "The parcel is not a parcel of the shipment of this order": "Balík nie je balík zásielky tejto výdajky",
    "A common parcel is created for an open shipment with parcel merging (shipment {id} is {status}, {level})":
        "Spoločný balík sa zakladá k otvorenej zásielke so zlučovaním parcel (zásielka {id} je {status}, {level})",
    "The shipment has no order in picking": "Zásielka nemá výdajku vo vychystávaní",
    "Shipment {id}": "Zásielka {id}",
    "Shipment {id} is {status}": "Zásielka {id} je {status}",
    "Some orders of the shipment are not handed over to the ERP yet":
        "Niektoré výdajky zásielky ešte nie sú odovzdané do ERP",
    "Shipment {id} has no order to ship": "Zásielka {id} nemá výdajku na odoslanie",
    "Open common parcels: {codes} — close them": "Otvorené spoločné balíky: {codes} — uzavri ich",
    "Parcels {ids} are not parcels of this shipment to ship": "Balíky {ids} nie sú balíky tejto zásielky na odoslanie",
    # stowmesh/tagreturn.py
    "The lines are a non-empty list": "Riadky sú neprázdny zoznam",
    "Tag {code} is not issued — there is nothing to return": "Nálepka {code} nie je vydaná — nie je čo vrátiť",
    "At most {max} can be returned — that much was issued on tag {code}":
        "Vrátiť sa dá najviac {max} — toľko bolo na nálepke {code} vydané",
    "A tag cannot be returned into tag {code}": "Nálepku nemožno vrátiť do nálepky {code}",
    "Tag {code} belongs to another warehouse": "Nálepka {code} patrí inému skladu",
    "Stocking back": "Naskladnenie späť",
    "The stocking back is already cancelled": "Naskladnenie späť je už zrušené",
    "The goods stocked back were used meanwhile (picked, moved or allocated) — the stocking back can no longer be cancelled":
        "Tovar naskladnený späť sa medzitým použil (vychystal, presunul alebo rezervoval) — naskladnenie späť sa už nedá zrušiť",
    # stowmesh/signals.py
    "Signals are not reported on a loan location — check the loans":
        "Na lokácii výpožičiek sa signály nehlásia — skontroluj výpožičky",
    "Unknown signal kind {kind}": "Neznámy druh signálu {kind}",
    # stowmesh/returns.py
    "A return needs a return reason": "Vratka vyžaduje dôvod vrátenia",
    "A return reason needs a code (1–20 characters) and a name": "Dôvod vrátenia potrebuje kód (1–20 znakov) a názov",
    "There are more {what} — it must be given which one the return belongs to":
        "Je viac záznamov {what} — treba určiť, ktorému vratka patrí",
    "warehouses": "skladov",
    "ERP systems": "systémov ERP",
    "Returns without an ERP document are switched off in this warehouse":
        "Vratky bez dokladu z ERP sú v tomto sklade vypnuté",
    "Return": "Vratka",
    "Document {doc} is not a return created in the warehouse": "Doklad {doc} nie je vratka založená v sklade",
    "Goods were already received on return {doc} — it must be closed":
        "Na vratku {doc} sa už prijímalo — treba ju uzavrieť",
    "Item {id} has no code in the ERP system of the return": "Artikel {id} nemá kód v systéme ERP vratky",
    "Return line": "Riadok vratky",
    "Unknown return reason {reason}": "Neznámy dôvod vrátenia {reason}",
    "Document {doc} is not a customer return": "Doklad {doc} nie je vratka od zákazníka",
    # stowmesh/picksim.py
    "pickers ≥ 1 and release_every_min ≥ 0": "pickers ≥ 1 a release_every_min ≥ 0",
    "Setting {name} does not exist": "Nastavenie {name} neexistuje",
    "Model as an input: an object with model or csv and scope": "Model ako vstup: objekt s model alebo csv a scope",
    # stowmesh/tasks.py
    "Task": "Úloha",
    "Task {id} is already done": "Úloha {id} je už hotová",
    "Task {id} was cancelled": "Úloha {id} bola zrušená",
    "Task {id} has all its goods on the cart already": "Úloha {id} má všetok tovar už na vozíku",
    "The scanned tag belongs to another warehouse": "Naskenovaná nálepka patrí inému skladu",
    "The scanned location belongs to another warehouse": "Naskenovaná lokácia patrí inému skladu",
    "The task has nothing left at this place — continue to the next place":
        "Úloha na tomto mieste už nič nemá — pokračuj na ďalšie miesto",
    # stowmesh/parts.py
    "Another picker works on order {doc}": "Výdajku {doc} robí iný skladník",
    "This parcel belongs to another part of the order (area {area})":
        "Tento balík patrí inej časti výdajky (celok {area})",
    # stowmesh/holds.py
    "A hold needs a code (1–20 characters) and a name": "Blokovanie potrebuje kód (1–20 znakov) a názov",
    "Unknown hold code {hold}": "Neznámy kód blokovania {hold}",
    "Only stock on a location is held": "Blokuje sa iba zásoba na lokácii",
    "The stock is already held with this code": "Zásoba už je blokovaná týmto kódom",
    "The stock is not held": "Zásoba nie je blokovaná",
    "Nothing is held on location {code} ({kind})": "Na lokácii {code} ({kind}) sa neblokuje",
    "The stock row has {have} free, not {q}": "Na riadku zásoby je voľných {have}, nie {q}",
    "Item {id} has no code in the ERP system": "Artikel {id} nemá kód v systéme ERP",
    # stowmesh/free_receipt.py
    "Receiving without a document is only for items of a warehouse without an ERP":
        "Príjem bez dokladu je iba pre artikle skladu bez ERP",
    "The items belong to different warehouses without an ERP — the system must be given":
        "Artikle patria rôznym skladom bez ERP — treba určiť systém",
    "Receiving without a document is only in a warehouse without an ERP — receipts come from the ERP":
        "Príjem bez dokladu je iba v sklade bez ERP — príjemky prichádzajú z ERP",
    "Item {id} does not belong to the warehouse without an ERP {erp}": "Artikel {id} nepatrí skladu bez ERP {erp}",
    "A receipt needs at least one line": "Príjem potrebuje aspoň jeden riadok",
    "By pieces a whole number of pieces is received, not {q}": "Po kusoch sa prijíma celý počet kusov, nie {q}",
    "A line by pieces gets new tags — without tag_code": "Riadok po kusoch dostane nové nálepky — bez tag_code",
    "By pieces at most {max} pieces at once, not {n}": "Po kusoch naraz najviac {max} kusov, nie {n}",
    # stowmesh/differences.py
    "The differences are for more ERP systems — it must be given for which one":
        "Rozdiely sú pre viac systémov ERP — treba určiť, pre ktorý",
    "There is no count difference that would not be in a batch yet":
        "Nie je žiadny rozdiel inventúry, ktorý by ešte nebol v dávke",
    "There already is a batch in progress for this warehouse and ERP system — confirm or cancel it":
        "Pre tento sklad a systém ERP už je rozpracovaná dávka — potvrď ju alebo zruš",
    "A difference category has 1–20 characters": "Kategória rozdielu má 1–20 znakov",
    "Difference {id} is not in batch {batch}": "Rozdiel {id} nie je v dávke {batch}",
    "Items {ids} have no code in the ERP system": "Artikle {ids} nemajú kód v systéme ERP",
    "Difference batch": "Dávka rozdielov",
    "Difference batch {id} is {status}": "Dávka rozdielov {id} je {status}",
    # stowmesh/labels_pdf.py
    "Labels on a sheet are 1–20 columns and 1–40 rows": "Štítkov na hárku je 1–20 stĺpcov a 1–40 riadkov",
    "At most {n} labels at once": "Najviac {n} štítkov naraz",
    "A label is smaller than 10 × 8 mm": "Štítok je menší ako 10 × 8 mm",
    # stowmesh/labels.py
    "Give at least one code": "Zadaj aspoň jeden kód",
    "These are not tag codes of this system: {codes}": "Nie sú kódy nálepiek tohto systému: {codes}",
    "Give 1 to {n} items": "Zadaj 1 až {n} artiklov",
    "The items do not exist: {ids}": "Artikle neexistujú: {ids}",
    "The locations are not in the warehouse: {codes}": "Lokácie nie sú v sklade: {codes}",
    "No location to print": "Žiadna lokácia na tlač",
    "At most {n} labels at once — narrow the choice (prefix)": "Najviac {n} štítkov naraz — zúž výber (prefix)",
    # stowmesh/space_csv.py
    "CSV model: an object part: CSV text": "CSV model: objekt časť: text CSV",
    "The CSV model has {n} errors": "CSV model má {n} chýb",
    # stowmesh/api/auth.py
    "The token is missing (Authorization: Bearer …)": "Chýba token (Authorization: Bearer …)",
    "A device token may only log a user in": "Token zariadenia smie iba prihlásiť používateľa",
    "An ERP adapter token sees only messages and documents of its ERP system":
        "Token adaptéra ERP vidí iba správy a doklady svojho systému ERP",
    "An ERP adapter sees only documents of its ERP system": "Adaptér ERP vidí iba doklady svojho systému ERP",
    "Only a device token can log in": "Prihlásiť sa dá iba tokenom zariadenia",
    "Too many wrong PINs on this device — try again in {n} minutes":
        "Priveľa chybných PIN na tomto zariadení — skúste o {n} minút",
    "Too many wrong PINs — try again in {n} minutes or ask the supervisor for a new PIN":
        "Priveľa chybných PIN — skúste o {n} minút alebo požiadajte vedúceho o nový PIN",
    "Wrong name or PIN": "Nesprávne meno alebo PIN",
    "Only a session token can log out": "Odhlásiť sa dá iba token relácie",
    "Only a logged-in person sets their language": "Jazyk si nastaví iba prihlásený človek",
    "Only a logged-in person saves their settings": "Nastavenia si uloží iba prihlásený človek",
    # stowmesh/api/commands.py
    "The document does not exist": "Doklad neexistuje",
    "The adapter token is not bound to an ERP system (service --erp)":
        "Token adaptéra nie je viazaný na systém ERP (service --erp)",
    "The adapter may only documents of its own ERP system": "Adaptér smie iba doklady svojho systému ERP",
    "Command {name} needs one of the roles {roles}": "Príkaz {name} vyžaduje jednu z rolí {roles}",
    # stowmesh/api/work.py
    "Counting is seen only by the role {roles}": "Inventúru vidí iba rola {roles}",
    "Task {id} does not exist": "Úloha {id} neexistuje",
    "The overview is seen only by the role {roles}": "Prehľad vidí iba rola {roles}",
    "Count round {id} does not exist": "Kolo inventúry {id} neexistuje",
    # stowmesh/api/documents.py
    "A parcel is looked up by id or SSCC": "Balík sa hľadá podľa id alebo SSCC",
    # stowmesh/api/reads.py
    "Item {id} has no photo {seq}": "Artikel {id} nemá fotku {seq}",
    # stowmesh/api/ui_events.py
    "An ERP adapter token does not send a record of the app's controls":
        "Token adaptéra ERP neposiela záznam ovládania aplikácie",
    "Event {r}/{n}: time outside the batch": "Udalosť {r}/{n}: čas mimo dávky",
    "Event {r}/{n}: details over {max} characters": "Udalosť {r}/{n}: podrobnosti nad {max} znakov",
    # stowmesh/api/erp.py
    "Only the role integration may exchange messages with the ERP": "Výmenu správ s ERP smie iba rola integration",
    "ERP messages are seen by the ERP adapter, the office or the supervisor":
        "Správy ERP vidí adaptér ERP, kancelária alebo vedúci",
    "The adapter sees only messages of its ERP system": "Adaptér vidí iba správy svojho systému ERP",
    "Message {id} does not exist": "Správa {id} neexistuje",
    "Only the office or the supervisor may return a message to the queue":
        "Vrátiť správu do fronty smie kancelária alebo vedúci",
    "Only the office or the supervisor may resolve a message": "Vyriešiť správu smie kancelária alebo vedúci",
    # stowmesh/api/waves.py
    "Run {id} does not exist": "Jazda {id} neexistuje",
    "Wave {id} does not exist": "Vlna {id} neexistuje",
    # stowmesh/api/app_update.py
    "The server does not offer an app update": "Server aktualizáciu aplikácie neponúka",
    # stowmesh/api/loans.py
    "Loans are seen only by the role {roles}": "Výpožičky vidí iba rola {roles}",
    "Issue": "Výdaj",
    # stowmesh/api/history.py
    "Signals are seen only by the role {roles}": "Signály vidí iba rola {roles}",
    "Give item_id or location_id": "Zadajte item_id alebo location_id",
    # stowmesh/api/new_goods.py
    "New goods {id} do not exist": "Nový tovar {id} neexistuje",
    "New goods {id} have no photo {seq}": "Nový tovar {id} nemá fotku {seq}",
    # stowmesh/api/labels.py
    "Location labels need a warehouse (warehouse_id)": "Štítky lokácií potrebujú sklad (warehouse_id)",
    # stowmesh/api/users.py
    "Users are managed only by the role admin": "Používateľov spravuje iba rola admin",
    "User {login} does not exist": "Používateľ {login} neexistuje",
    "{login} is a service account — it has no PIN": "{login} je služobný účet — PIN nemá",
    "A PIN is only digits": "PIN sú iba číslice",
    # stowmesh/web/__init__.py
    "Overview": "Prehľad",
    "Home": "Domov",
    "Search": "Hľadať",
    "Stock": "Stav skladu",
    "To reorder": "Treba doobjednať",
    "Movements": "Pohyby",
    "Issues": "Výdaje",
    "Put back on stock": "Naskladnené späť",
    "Picking": "Vychystávanie",
    "Board": "Tabuľa",
    "Orders": "Výdajky",
    "Waves": "Vlny",
    "Areas": "Celky",
    "Master data": "Kmeň",
    "Items": "Artikle",
    "Locations": "Lokácie",
    "Labels": "Štítky",
    "Shortage reasons": "Dôvody manka",
    "Too many wrong PINs — try again in {n} minutes.": "Priveľa chybných PIN — skúste o {n} minút.",
    "Wrong name or PIN.": "Nesprávne meno alebo PIN.",
    "Only the office and the warehouse supervisor may use the warehouse web.": "Do webu skladu má prístup iba kancelária a vedúci skladu.",
    "The form expired, try again.": "Formulár vypršal, skúste to znova.",
    "Enter the name and the PIN.": "Zadajte meno aj PIN.",
    # stowmesh/web/orders.py
    "New": "Nová",
    "Allocated": "Rezervovaná",
    "Goods missing": "Chýba tovar",
    "Released": "Uvoľnená",
    "Being picked": "Vychystáva sa",
    "Picked": "Vychystaná",
    "Packed": "Zabalená",
    "Confirmed": "Potvrdená",
    "Shipped": "Odoslaná",
    "Being cancelled": "Ruší sa",
    "Cancelled": "Zrušená",
    "line\u0004Open": "Otvorený",
    "line\u0004Allocated": "Rezervovaný",
    "line\u0004Picked": "Vychystaný",
    "Error": "Chyba",
    "line\u0004Cancelled": "Zrušený",
    "Open": "Otvorená",
    "Done": "Hotová",
    "Waiting": "Čaká",
    "Assigned": "Pridelená",
    "In progress": "Prebieha",
    "For a wave (allocated without a wave)": "Na vlnu (rezervované bez vlny)",
    "To allocate": "Na rezervovanie",
    "Shipped and cancelled": "Odoslané a zrušené",
    "All": "Všetky",
    "Low": "Nízka",
    "Normal": "Bežná",
    "High": "Vysoká",
    "The order is created.": "Výdajka je založená.",
    "Allocated.": "Rezervované.",
    "The order is cancelled.": "Výdajka je zrušená.",
    "The wave is built.": "Vlna je zostavená.",
    "The wave is released — pickers see it on the scanner.": "Vlna je uvoľnená — skladníci ju vidia v čítačke.",
    "The wave is taken back, its orders are allocated again.": "Vlna je vrátená, výdajky sú znova rezervované.",
    "The wave is cancelled.": "Vlna je zrušená.",
    "The priority is changed — scanners see it at once; the next version from ERP does not overwrite it.": "Priorita je zmenená — čítačky ju vidia hneď; ďalšia verzia z ERP ju neprepíše.",
    "The manual priority is removed — the priority from ERP applies.": "Ručná priorita je zrušená — platí priorita z ERP.",
    "The parcel check is assigned — the picker sees it on the scanner.": "Kontrola balíka je zadaná — skladník ju vidí v čítačke.",
    "The parcel check is closed.": "Kontrola balíka je uzavretá.",
    "Waiting for the check": "Čaká na kontrolu",
    "Checked without a difference": "Skontrolovaný bez rozdielu",
    "Difference at the check": "Rozdiel pri kontrole",
    "Difference resolved": "Rozdiel vyriešený",
    "Check cancelled": "Kontrola zrušená",
    "items only": "len artikle",
    "with the number of pieces": "s počtom kusov",
    "You are not allowed to do this step.": "Na tento krok nemáte oprávnenie.",
    "The form is not valid, load the page again.": "Formulár je neplatný, načítajte stránku znova.",
    "Number": "Číslo",
    "Source": "Zdroj",
    "Customer": "Odberateľ",
    "Arrived": "Prišlo",
    "Due": "Termín",
    "Priority": "Priorita",
    "State": "Stav",
    "Picker": "Skladník",
    "Lines": "Riadky",
    "Ordered": "Objednané",
    "col\u0004Picked": "Vychystané",
    "Missing": "Chýba",
    "orders": "vydajky",
    "manual": "ručná",
    "parcel\u0004open": "otvorený",
    "parcel\u0004closed": "uzavretý",
    "parcel\u0004shipped": "odoslaný",
    "parcel\u0004cancelled": "zrušený",
    "Not found": "Nenašiel som",
    "Less on the place": "Menej na mieste",
    "Later again and again": "Opakovane Neskôr",
    "parcel …{end}": "balík …{end}",
    "parcel": "balík",
    "Order: {frm} → {to}": "Výdajka: {frm} → {to}",
    "Order created: {to}": "Výdajka založená: {to}",
    "Line {n}: {frm} → {to}": "Riadok {n}: {frm} → {to}",
    "Line {n}: {to}": "Riadok {n}: {to}",
    "Parcel …{end}: {to}": "Balík …{end}: {to}",
    "Parcel: {to}": "Balík: {to}",
    "Picked {sku} {qty} {uom} from {frm} into {parcel}": "Vychystané {sku} {qty} {uom} z {frm} do {parcel}",
    "Picked {sku} {qty} {uom} from {frm} to {to}": "Vychystané {sku} {qty} {uom} z {frm} na {to}",
    "Picked {sku} {qty} {uom} from {frm}": "Vychystané {sku} {qty} {uom} z {frm}",
    "Returned {sku} {qty} {uom}": "Vrátené {sku} {qty} {uom}",
    "Returned {sku} {qty} {uom} from {parcel} to {to}": "Vrátené {sku} {qty} {uom} z {parcel} na {to}",
    "Returned {sku} {qty} {uom} from {parcel}": "Vrátené {sku} {qty} {uom} z {parcel}",
    "Returned {sku} {qty} {uom} to {to}": "Vrátené {sku} {qty} {uom} na {to}",
    "entered by hand": "zadané ručne",
    "{signal}: {sku} at {place}": "{signal}: {sku} na {place}",
    "Order {id} does not exist.": "Výdajka {id} neexistuje.",
    "An order from ERP is cancelled by ERP.": "Výdajku z ERP ruší ERP.",
    "The order is already handed over, it was not cancelled.": "Výdajka je už odovzdaná, nezrušila sa.",
    "The order is picked already, it is not cancelled here.": "Výdajka je už vychystaná, tu sa nezruší.",
    "Write the reason of the cancellation.": "Napíšte dôvod zrušenia.",
    "Choose the priority.": "Vyberte prioritu.",
    "Choose the kind of the check.": "Vyberte režim kontroly.",
    "Write how the difference was resolved.": "Napíšte, ako sa rozdiel vyriešil.",
    "Unknown step.": "Neznámy krok.",
    "Line {n}: the quantity is missing (“{text}”)": "Riadok {n}: chýba množstvo („{text}“)",
    "Line {n}: “{text}” is not a quantity": "Riadok {n}: „{text}“ nie je množstvo",
    "Line {n}: the quantity must be positive, with at most 3 decimals": "Riadok {n}: množstvo musí byť kladné, najviac 3 desatinné miesta",
    "An order has at most {n} lines": "Výdajka má najviac {n} riadkov",
    "Line {n}: unknown item code “{code}”": "Riadok {n}: neznámy kód artikla „{code}“",
    "Line {n}: code “{code}” belongs to more items": "Riadok {n}: kód „{code}“ patrí viacerým artiklom",
    "Choose a warehouse without ERP (manual orders are not created in a warehouse with ERP).": "Vyberte sklad bez ERP (ručné výdajky sa v sklade s ERP nezakladajú).",
    "Choose the warehouse.": "Vyberte sklad.",
    "Enter at least one line: item code and quantity.": "Zadajte aspoň jeden riadok: kód artikla a množstvo.",
    "The due date is not a valid date.": "Termín nie je platný dátum.",
    "Choose at least one order.": "Vyberte aspoň jednu výdajku.",
    "A wave is always from one warehouse — choose orders of the same warehouse.": "Vlna je vždy z jedného skladu — vyberte výdajky toho istého skladu.",
    "Wave {id} does not exist.": "Vlna {id} neexistuje.",
    "A tag is not a place — it moves with the goods": "Nálepka nie je miesto — presúva sa s tovarom",
    "The order on the walk: a whole number 0–{n}": "Poradie na obchôdzke: celé číslo 0–{n}",
    "Location {code} has stock — move it away first": "Na mieste {code} je zásoba — najprv ju presuň inam",
    "Location {code} is in an open count round": "Miesto {code} je v otvorenom kole inventúry",
    "The place is not marked full for the item":
        "Miesto nie je označené ako plné pre tento artikel",
    "The mark is taken back — the place is suggested for the item again.":
        "Označenie je odobraté — miesto sa artiklu znova navrhuje.",
    "Places marked full":
        "Miesta označené ako plné",
    "A worker marked the place full for the item (FULL on the scanner): it is not suggested for the item until goods of the item leave it. A wrong mark can be taken back here.":
        "Skladník označil miesto ako plné pre artikel (JE PLNÉ na čítačke): artiklu sa nenavrhuje, kým z neho tovar artikla neodíde. Chybné označenie tu môžeš odobrať.",
    "At the mark":
        "Pri označení",
    "Marked":
        "Označené",
    "Take the mark back":
        "Odobrať označenie",
    "No place is marked full.":
        "Žiadne miesto nie je označené ako plné.",
    "Location {code} is the {name} of the warehouse (Settings) — choose another place there first":
        "Miesto {code} je v nastavení skladu {name} — najprv tam vyber iné miesto",
    "Picking rules":
        "Pravidlá vychystávania",
    "Wave templates":
        "Šablóny vĺn",
    "Scope of pickers":
        "Rozsah vychystávačov",
    "A whole number is expected: {fields}":
        "Očakáva sa celé číslo: {fields}",
    "The rules are saved — new runs follow them, runs that exist finish by theirs.":
        "Pravidlá sú uložené — nové jazdy idú podľa nich, existujúce jazdy dokončia podľa svojich.",
    "The departures of the carrier are saved.":
        "Odchody dopravcu sú uložené.",
    "The wave template is saved.":
        "Šablóna vlny je uložená.",
    "The scope of the picker is saved.":
        "Rozsah vychystávača je uložený.",
    "at a number of orders or a wait":
        "pri počte objednávok alebo po čakaní",
    "at times":
        "v časoch",
    "by the departure of a carrier":
        "podľa odchodu dopravcu",
    "continuously (a run at Next work)":
        "priebežne (jazda pri Ďalšia práca)",
    "The rules are not valid JSON: {e}":
        "Pravidlá nie sú platný JSON: {e}",
    "A new set of rules":
        "Nová sada pravidiel",
    "A rule: name, when (conditions), pick (method) and the parameters.":
        "Pravidlo: name (názov), when (podmienky), pick (spôsob) a parametre.",
    "Conditions:":
        "Podmienky:",
    "How an order is picked: the first rule whose every condition fits the order decides the method (discrete, cluster, batch) and its parameters. A rule without conditions is the default and stands last. A change is a new set with a reason — runs that exist finish by their rules.":
        "Ako sa objednávka vychystá: rozhodne prvé pravidlo, ktorého každá podmienka sedí na objednávku — spôsob (discrete, cluster, batch) a jeho parametre. Pravidlo bez podmienok je predvolené a stojí posledné. Zmena je nová sada s dôvodom — existujúce jazdy dokončia podľa svojich pravidiel.",
    "Method":
        "Spôsob",
    "Methods:":
        "Spôsoby:",
    "Parameters":
        "Parametre",
    "Parameters:":
        "Parametre:",
    "Reason of the change":
        "Dôvod zmeny",
    "Rules (JSON: a list of rules in their order)":
        "Pravidlá (JSON: zoznam pravidiel v poradí)",
    "Save the rules":
        "Uložiť pravidlá",
    "Set":
        "Sada",
    "Sets of rules":
        "Sady pravidiel",
    "The valid rules":
        "Platné pravidlá",
    "The warehouse has no picking rule — every order is picked on its own (discrete).":
        "Sklad nemá pravidlo vychystávania — každá objednávka sa vychystá samostatne (discrete).",
    "Valid from":
        "Platné od",
    "Valid to":
        "Platné do",
    "When":
        "Kedy",
    "every order (default)":
        "každá objednávka (predvolené)",
    "valid":
        "platí",
    "Add a template":
        "Pridať šablónu",
    "At orders":
        "Pri objednávkach",
    "At the latest after (min)":
        "Najneskôr po (min)",
    "Before the departure (min)":
        "Pred odchodom (min)",
    "Carrier":
        "Dopravca",
    "Days":
        "Dni",
    "Days (1–7, empty = every day)":
        "Dni (1–7, prázdne = každý deň)",
    "Departures":
        "Odchody",
    "Departures (HH:MM, …; empty = none)":
        "Odchody (HH:MM, …; prázdne = žiadne)",
    "Departures of carriers":
        "Odchody dopravcov",
    "No carrier has departures — an order without a dispatch time from the ERP has no deadline.":
        "Žiadny dopravca nemá odchody — objednávka bez času expedície z ERP nemá termín.",
    "Orders / wait":
        "Objednávky / čakanie",
    "Save the departures":
        "Uložiť odchody",
    "Save the template":
        "Uložiť šablónu",
    "Templates":
        "Šablóny",
    "The departures replace the previous ones of the carrier.":
        "Odchody nahradia doterajšie odchody dopravcu.",
    "The warehouse has no wave template — orders are released by hand.":
        "Sklad nemá šablónu vlny — objednávky sa uvoľňujú ručne.",
    "Times":
        "Časy",
    "Times (HH:MM, …)":
        "Časy (HH:MM, …)",
    "When a wave of orders is released: by hand, at times, at a number of orders or a wait, continuously or by the departure of a carrier. A picking rule names the template with the parameter wave.":
        "Kedy sa uvoľní vlna objednávok: ručne, v časoch, pri počte objednávok alebo po čakaní, priebežne alebo podľa odchodu dopravcu. Pravidlo vychystávania určí šablónu parametrom wave.",
    "every day":
        "každý deň",
    "The warehouse has no picker.":
        "Sklad nemá vychystávača.",
    "The warehouse has no zones and no areas — every picker takes runs everywhere.":
        "Sklad nemá zóny ani oblasti — každý vychystávač berie jazdy všade.",
    "Where a picker takes runs at Next work: the ticked zones and areas. Nothing ticked = everywhere.":
        "Kde vychystávač berie jazdy pri Ďalšia práca: zaškrtnuté zóny a oblasti. Nič nezaškrtnuté = všade.",
    "Messages to the ERP that failed":
        "Správy do ERP, ktoré zlyhali",
    "Picked lines short":
        "Vychystané riadky s mankom",
    "New goods waiting longer than {hours} h":
        "Nový tovar čaká dlhšie ako {hours} h",
    "Warehouse {code} — {name}":
        "Sklad {code} — {name}",
    "The office web shows the details under Picking → Problems. The recipients are set in the warehouse settings (Notifications).":
        "Podrobnosti ukáže web kancelárie vo Vychystávanie → Problémy. Adresáti sa nastavujú v nastaveniach skladu (Upozornenia).",
    "Stowmesh {code}: {n} new problems":
        "Stowmesh {code}: {n} nových problémov",
    "Notifications":
        "Upozornenia",
    "E-mail notifications to":
        "Upozornenia e-mailom na",
    "Addresses of the office separated by commas: they get an e-mail about each new problem below once (the server needs a mail server, STOWMESH_SMTP_HOST). Only what happens after the addresses are set is mailed. Empty = no e-mails.":
        "Adresy kancelárie oddelené čiarkou: o každom novom probléme nižšie dostanú e-mail raz (server potrebuje poštový server, STOWMESH_SMTP_HOST). Posiela sa len to, čo nastane po zadaní adries. Prázdne = žiadne e-maily.",
    "Notify about":
        "Upozorniť na",
    "New goods waiting (h)":
        "Čakajúci nový tovar (h)",
    "New goods waiting in the queue longer than this many hours are notified.":
        "Upozorní sa na nový tovar, ktorý čaká vo fronte dlhšie ako toľko hodín.",
    "Give the reason why the round ends": "Uveď dôvod, prečo sa kolo končí",
    "No open check without a round": "Žiadna otvorená kontrola bez kola",
    "At most {n} places in one round — choose a smaller zone or aisle": "Najviac {n} miest v jednom kole — vyber menšiu zónu alebo uličku",
    "Give either the places (location_ids) or a zone or the start of the code": "Zadaj buď miesta (location_ids), alebo zónu či začiatok kódu",
    "No place to count — there is none, or each is already in an open round": "Nie je čo počítať — žiadne miesto tam nie je alebo každé už je v otvorenom kole",
    "Give the codes of the places, or a zone or the start of the code.": "Zadaj kódy miest, alebo zónu či začiatok kódu.",
    "Not found in picking": "Nenájdené pri vychystávaní",
    "an unfinished count": "nedokončená inventúra",
    "The round is ended — places not finished are cancelled, the differences of finished places stay.": "Kolo je ukončené — nedokončené miesta sú zrušené, rozdiely dokončených miest ostávajú.",
    "The round for the open checks is created — counters see it on the scanner.": "Kolo pre otvorené kontroly je vytvorené — inventúrnici ho vidia na čítačke.",
    "The order on the walk: a whole number.": "Poradie na obchôdzke: celé číslo.",
    "The location is saved.": "Miesto je uložené.",
    "Aisle (start of the code)": "Ulička (začiatok kódu)",
    "An item a picker did not find, or one left out of a count — it is not allocated from the place until it is counted there.": "Artikel, ktorý vychystávač nenašiel, alebo vynechaný pri inventúre — z miesta sa nerezervuje, kým sa tam nespočíta.",
    "Count the open checks": "Spočítať otvorené kontroly",
    "End the round": "Ukončiť kolo",
    "Ending a round cancels its places not finished yet — what was entered on them does not change the stock; the differences of finished places stay.": "Ukončenie kola zruší jeho nedokončené miesta — čo sa na nich zadalo, zásobu nezmení; rozdiely dokončených miest ostávajú.",
    "No open check.": "Žiadna otvorená kontrola.",
    "Only the oldest {n} are shown.": "Zobrazených je len {n} najstarších.",
    "Open checks": "Otvorené kontroly",
    "Or every place of a zone and/or an aisle (the start of the code, e.g. A-12) — without a limit; places already in an open round are left out.": "Alebo všetky miesta zóny a/alebo uličky (začiatok kódu, napr. A-12) — bez limitu; miesta, ktoré už sú v otvorenom kole, sa vynechajú.",
    "Why": "Prečo",
    "Change the location": "Zmeniť miesto",
    "A new code needs a new label on the place. A zone the warehouse does not have yet is created. An empty order on the walk = the place is sorted by its code.": "Nový kód potrebuje na mieste nový štítok. Zóna, ktorú sklad ešte nemá, sa vytvorí. Prázdne poradie na obchôdzke = miesto sa radí podľa kódu.",
    "A retired place is not offered and nothing is put on it; it must be empty and not in an open count round.": "Vyradené miesto sa neponúka a nič sa naň neukladá; musí byť prázdne a nesmie byť v otvorenom kole inventúry.",
    "Locations are changed by the warehouse supervisor or whoever manages the locations.": "Miesta mení vedúci skladu alebo ten, kto spravuje miesta.",
    "Order on the walk": "Poradie na obchôdzke",
    "Warehouse {code} · {kind}": "Sklad {code} · {kind}",
    "Zone (building)": "Zóna (budova)",
    "Batch {id} does not exist.": "Dávka {id} neexistuje.",
    "cancelled on the web": "zrušené na webe",
    # stowmesh/web/reports.py
    "kind\u0004Receipt": "Príjem",
    "Cancelled receipt": "Zrušený príjem",
    "Move": "Presun",
    "kind\u0004Picking": "Vychystanie",
    "Return from picking": "Vrátenie z vychystania",
    "Shipping": "Expedícia",
    "Hold": "Blokovanie",
    "Release": "Uvoľnenie",
    "kind\u0004Return": "Vrátenie",
    "Opening stock": "Počiatočný stav",
    "Return of a loan": "Vrátenie výpožičky",
    "kind\u0004Put back on stock": "Naskladnenie späť",
    "Project": "Projekt",
    "Category": "Kategória",
    "yes": "áno",
    "no": "nie",
    "Code": "Kód",
    "Name": "Názov",
    "UoM": "MJ",
    "On stock": "Na sklade",
    "Free": "Voľné",
    "Held": "Blokované",
    "col\u0004Allocated": "Rezervované",
    "Minimum": "Minimum",
    "stock": "stav-skladu",
    "to-reorder": "treba-doobjednat",
    "Issues count": "Výdajov",
    "Movements count": "Pohybov",
    "issues-{group}": "vydaje-{group}",
    "(none)": "(bez)",
    "Time": "Čas",
    "Kind": "Druh",
    "From": "Odkiaľ",
    "To": "Kam",
    "Who": "Kto",
    "Entry": "Zadanie",
    "movements": "pohyby",
    "by hand": "ručne",
    "scan": "sken",
    "Item {id} does not exist.": "Artikel {id} neexistuje.",
    "The item is created.": "Artikel je založený.",
    "The item is saved.": "Artikel je uložený.",
    "Picking of the item is saved.": "Vychystávanie artikla je uložené.",
    "Location {id} does not exist.": "Lokácia {id} neexistuje.",
    # stowmesh/web/master.py
    "Storage": "Skladová",
    "Pick face": "Vychystávacia",
    "Quarantine": "Karanténa",
    "Loans": "Výpožičky",
    "Tags — print known codes again": "Nálepky — znova vytlačiť známe kódy",
    "Tags — new numbers": "Nálepky — nové čísla",
    "Roll {size}": "Rolka {size}",
    "Item {id} does not exist or ERP changes it (read-only on the web).": "Artikel {id} neexistuje alebo ho mení ERP (na webe je iba na čítanie).",
    "{what}: “{v}” is not a number": "{what}: „{v}“ nie je číslo",
    "ERP changes the item — it is read-only on the web.": "Artikel mení ERP — na webe je iba na čítanie.",
    "Choose master data of a warehouse without ERP — items from ERP are not created here.": "Vyberte kmeň skladu bez ERP — artikle z ERP sa tu nezakladajú.",
    "Weight": "Hmotnosť",
    "Volume": "Objem",
    "Barcodes not saved (bad form or they belong to another code): {codes}": "Čiarové kódy sa neuložili (zlý tvar alebo patria inému kódu): {codes}",
    "SKU {sku} is also the code of a label or a place — the scanner will ask which one is meant":
        "SKU {sku} je zároveň kód nálepky alebo miesta — čítačka sa opýta, čo je myslené",
    "Pieces in a pack": "Kusov v balení",
    "Pieces in a pack: must be more than 0 (empty = the goods are not packed by more pieces)": "Kusov v balení: musí byť viac ako 0 (prázdne = tovar sa nebalí po viac kusoch)",
    "The locations are created.": "Lokácie sú založené.",
    "Enter the location codes, one per line.": "Zadajte kódy lokácií, jeden na riadok.",
    "Enter the rack names (e.g. A B C or 01 02 03).": "Zadajte označenia regálov (napr. A B C alebo 01 02 03).",
    "Sections": "Sekcie",
    "Shelves": "Police",
    "{label}: enter a whole number.": "{label}: zadajte celé číslo.",
    "The number of new tags is 1 to {n}.": "Počet nových nálepiek je 1 až {n}.",
    "At most {n} labels at once.": "Najviac {n} štítkov naraz.",
    "No items with these SKUs: {codes}": "Artikle s týmto SKU neexistujú: {codes}",
    "in {n} parts — another print took numbers in between": "v {n} častiach — iná tlač medzitým vzala čísla",
    "These SKUs belong to items of more owners: {codes} — tick the right item in Items and print its label from there.":
        "Tieto SKU majú artikle viacerých vlastníkov: {codes} — označ správny artikel v Artikloch a štítok vytlač odtiaľ.",
    "Choose what to print.": "Vyberte, čo tlačiť.",
    # stowmesh/web/new_goods.py, picking.py, sso.py, tag_returns.py
    "Processed": "Spracované",
    "Rejected": "Zamietnuté",
    "Processed — the item has a code and photos, with a place the goods are received.": "Spracované — artikel má kód a fotky, s miestom je tovar prijatý.",
    "The line is rejected.": "Riadok je zamietnutý.",
    "The item is assigned — it is an item of the ERP: add the maker's code in the ERP; the goods wait for its receipt from the ERP.": "Artikel je priradený — je to artikel z ERP: kód výrobcu doplňte v ERP; tovar čaká na jeho príjemku z ERP.",
    "Paired — the goods are received on the line of the receipt from the ERP.": "Spárované — tovar je prijatý na riadok príjemky z ERP.",
    "Choose the line of the receipt from the ERP.": "Vyberte riadok príjemky z ERP.",
    "Not on a receipt": "Mimo príjemky",
    "came with receipt {doc}": "prišiel s príjemkou {doc}",
    "The goods lie blocked on the place, the stock and the ERP do not change until you pair them with a line of a receipt from the ERP.": "Tovar leží blokovaný na mieste, zásoba ani ERP sa nemenia, kým ho nespárujete s riadkom príjemky z ERP.",
    "Pair with a receipt from the ERP": "Spárovať s príjemkou z ERP",
    "line {no}": "riadok {no}",
    "expected {e}, received {r}": "očakávané {e}, prijaté {r}",
    "the goods came with it": "tovar prišiel s ňou",
    "Pair and receive": "Spárovať a prijať",
    "No receipt from the ERP has this item yet — create it in the ERP; once it arrives it is offered here.": "Žiadna príjemka z ERP tento artikel zatiaľ nemá — založte ju v ERP; keď príde, ponúkne sa tu.",
    "Enter the SKU or a barcode of an existing item.": "Zadajte SKU alebo čiarový kód existujúceho artikla.",
    "I do not know the item “{code}” — try Search similar or create a new one.": "Artikel „{code}“ nepoznám — skúste Hľadať podobné alebo založte nový.",
    "Done (day)": "Hotová (deň)",
    "Single sign-on is not switched on on this server. Sign in with your name and PIN.": "Jednotné prihlásenie nie je na tomto serveri zapnuté. Prihláste sa menom a PIN.",
    "Sign-in failed (the link is not valid or it expired). Try again.": "Prihlásenie sa nepodarilo (odkaz je neplatný alebo vypršal). Skúste to znova.",
    "This sign-in link was already used. Try again.": "Tento odkaz na prihlásenie už bol použitý. Skúste to znova.",
    "Too many failed sign-ins — try again in {n} minutes.": "Priveľa neúspešných prihlásení — skúste o {n} minút.",
    "Setting {name}: a warehouse in operation does not go back": "Nastavenie {name}: sklad v ostrej prevádzke sa nevracia späť",
    "User {id} does not pick (role picker or supervisor)": "Používateľ {id} nevychystáva (rola skladník alebo vedúci)",
    "A code has 1 to 200 characters": "Kód má 1 až 200 znakov",
    "There is no active user for {email} in the warehouse. Ask the warehouse administrator for access.": "Pre {email} nie je v sklade aktívny používateľ. Požiadajte správcu skladu o prístup.",
    "Putting back on stock is cancelled, the tag is issued again.": "Naskladnenie späť je zrušené, nálepka je znova vydaná.",
    # stowmesh/web/templates/base.html
    "Open the menu": "Otvoriť menu",
    "Sign out": "Odhlásiť",
    # stowmesh/web/templates/_ui.html
    "Download Excel": "Stiahnuť Excel",
    "All warehouses": "Všetky sklady",
    "Show": "Zobraziť",
    "Reason / project": "Dôvod / projekt",
    "(by hand)": "(ručne)",
    # stowmesh/web/templates/home.html
    "Items with stock": "Artikle so zásobou",
    "Tags": "Nálepky",
    "Search for a tag, location or item": "Hľadať nálepku, lokáciu alebo artikel",
    "e.g. TG000123, A-01-02, rope": "napr. TG000123, A-01-02, lano",
    "Hello, {name}": "Dobrý deň, {name}",
    # stowmesh/web/templates/login.html
    "Sign-in": "Prihlásenie",
    "Sign in with your name and PIN from the warehouse.": "Prihlás sa menom a PIN-om zo skladu.",
    "Sign in through the company system": "Prihlásiť cez firemný systém",
    "or with name and PIN": "alebo menom a PIN-om",
    "Name (login)": "Meno (login)",
    "Sign in with PIN": "Prihlásiť PIN-om",
    # stowmesh/web/templates/message.html
    "Back": "Späť",
    # stowmesh/web/templates/notfound.html
    "Nothing found": "Nenájdené",
    # stowmesh/web/templates/issues.html
    "Issues without a document for the period. The quantity is shown when grouped by item.": "Výdaje bez dokladu za obdobie. Množstvo je pri zoskupení podľa artikla.",
    "By": "Podľa",
    "All projects": "Všetky projekty",
    "There are no issues for this period.": "Za toto obdobie nie sú žiadne výdaje.",
    "Since": "Od",
    "Until": "Do",
    # stowmesh/web/templates/item.html
    "Edit the item": "Upraviť artikel",
    "Item label": "Štítok artikla",
    "Barcodes": "Čiarové kódy",
    "Other codes": "Ďalšie kódy",
    "not packed": "nebalí sa",
    "critical — before confirming the count the scanner asks “pieces, not packs?”": "kritická — čítačka sa pred potvrdením počtu spýta „kusy, nie balenia?“",
    "Save": "Uložiť",
    "Stock on hand": "Zásoba",
    "The item has no stock.": "Artikel nemá zásobu.",
    "Waiting for ERP": "Čaká na ERP",
    "Received": "Prijaté",
    "waiting for ERP": "čaká na ERP",
    "Latest movements": "Posledné pohyby",
    "All movements": "Všetky pohyby",
    "The item has no movements yet.": "Artikel zatiaľ nemá pohyby.",
    # stowmesh/web/templates/item_form.html
    "An item of a warehouse without ERP — the item code is the SKU.": "Artikel skladu bez ERP — kód artikla je SKU.",
    "The office creates and changes items.": "Artikle zakladá a mení kancelária.",
    "Items come from ERP — they are read-only on the web.": "Artikle prichádzajú z ERP — na webe sú iba na čítanie.",
    "SKU (item code)": "SKU (kód artikla)",
    "Unit": "Jednotka",
    "Minimum on stock": "Minimum na sklade",
    "Weight (kg)": "Hmotnosť (kg)",
    "Volume (l)": "Objem (l)",
    "Barcodes — one per line": "Čiarové kódy — jeden na riadok",
    "The saved list replaces all codes of the item, also the codes learned by the scanner.": "Uložený zoznam nahradí všetky kódy artikla, aj kódy naučené čítačkou.",
    "tracked by pieces (tags)": "sleduje sa po kusoch (nálepky)",
    "fragile": "krehký",
    "active (not retired)": "aktívny (nevyradený)",
    "Create the item": "Založiť artikel",
    "Item {sku}": "Artikel {sku}",
    "New item": "Nový artikel",
    "Detail": "Detail",
    # stowmesh/web/templates/items.html
    "The office creates and changes items of a warehouse without ERP here. Items from ERP are read-only — ERP changes them.": "Artikle skladu bez ERP zakladá a mení kancelária tu. Artikle z ERP sú iba na čítanie — mení ich ERP.",
    "SKU, name or barcode": "SKU, názov alebo čiarový kód",
    "(without ERP)": "(bez ERP)",
    "also retired": "aj vyradené",
    "No items for this selection.": "Žiadne artikle pre tento výber.",
    "Barcode": "Čiarový kód",
    "Select": "Vybrať",
    "retired": "vyradený",
    "Edit": "Upraviť",
    "Selected items:": "Vybrané artikle:",
    "Label sheet": "Hárok štítkov",
    "frame (test print)": "rámik (skúšobná tlač)",
    "Print labels": "Tlačiť štítky",
    "Showing the first {n} items — narrow the selection.": "Zobrazených je prvých {n} artiklov — zúžte výber.",
    # stowmesh/web/templates/labels.html
    "Printing labels": "Tlač štítkov",
    "PDF for the printer: an A4 sheet of stickers or a label printer with a roll (Brother 62 mm: Roll 62 × 40 mm). The format of the warehouse's printer is offered first (Label printers → Labels from the web).": "PDF na tlačiareň: hárok samolepiek A4 alebo tlačiareň štítkov s rolkou (Brother 62 mm: Rolka 62 × 40 mm). Ponúkne sa formát tlačiarne skladu (Tlačiarne štítkov → Štítky z webu).",
    "Labels from the web (PDF)": "Štítky z webu (PDF)",
    "The format the page Labels offers first — the sheet or roll the warehouse's printer prints on. The PDF is printed at actual size (100 %), not fitted to the page.": "Formát, ktorý stránka Štítky ponúkne ako prvý — hárok alebo rolka, na ktorú tlačí tlačiareň skladu. PDF sa tlačí v skutočnej veľkosti (100 %), nie prispôsobené na stranu.",
    "Format of labels": "Formát štítkov",
    "What to print": "Čo tlačiť",
    "Warehouse (locations)": "Sklad (lokácie)",
    "Sheet": "Hárok",
    "Done — {n} new tags.": "Hotovo — {n} nových nálepiek.",
    "Open the PDF for printing": "Otvoriť PDF na tlač",
    "New tags": "Nové nálepky",
    "Blank tags to have ready at the receipt: stick one on the goods and scan it in the app.": "Prázdne nálepky do zásoby k príjmu: nalepíš na tovar a naskenuješ v appke.",
    "How many": "Koľko kusov",
    "Print new tags": "Vytlačiť nové nálepky",
    "Every number is given out by the system only once: TG, a serial number from one series of the database and a check digit. It never repeats — not even when two people print at the same moment — and every print is written below (numbers, who, when).": "Každé číslo vydá systém len raz: TG, poradové číslo z jedného radu v databáze a kontrolná číslica. Nikdy sa nezopakuje — ani keď tlačia dvaja v tej istej chvíli — a každá tlač sa zapíše nižšie (čísla, kto, kedy).",
    "Printed series of new tags": "Vytlačené série nových nálepiek",
    "Numbers": "Čísla",
    "Pieces": "Kusov",
    "Print again": "Vytlačiť znovu",
    "No new tags printed yet.": "Zatiaľ sa nevytlačili žiadne nové nálepky.",
    "Other labels": "Ostatné štítky",
    "This form already gave out the numbers {first} – {last} ({n} pcs). New numbers: press Print new tags again now. The same sheet once more: Print again at the series below.": "Tento formulár už vydal čísla {first} – {last} ({n} ks). Nové čísla: teraz znovu stlač Vytlačiť nové nálepky. Ten istý hárok ešte raz: Vytlačiť znovu pri sérii nižšie.",
    "Locations — the code starts with (no codes = all)": "Lokácie — kód začína (bez kódov = všetky)",
    "Codes — tags (TG…), item SKUs or location codes, one per line": "Kódy — nálepky (TG…), SKU artiklov alebo kódy lokácií, jeden na riadok",
    "Create the PDF": "Vytvoriť PDF",
    "File for OpenOffice (roll)": "Súbor pre OpenOffice (rolka)",
    "A roll printer (Brother 62 mm): open the file in OpenOffice and print — the label comes out at its real size.":
        "Tlačiareň s rolkou (Brother 62 mm): súbor otvor v OpenOffice a vytlač — štítok vyjde v skutočnej veľkosti.",
    "Download the file for OpenOffice": "Stiahnuť súbor pre OpenOffice",
    "The file for OpenOffice is only for a roll (one label per page) — choose a roll.":
        "Súbor pre OpenOffice je len pre rolku (jeden štítok na stranu) — vyber rolku.",
    "At most {n} labels in one go.": "Naraz najviac {n} štítkov.",
    # stowmesh/web/templates/location.html
    "Print a label": "Vytlačiť štítok",
    "Lies on": "Leží na",
    "Belongs to": "Patrí do",
    "Item of the tag": "Artikel nálepky",
    "The code comes from": "Kód pochádza z",
    "Zone": "Zóna",
    "What is here": "Čo tu je",
    "Empty.": "Prázdne.",
    "No movements yet.": "Zatiaľ žiadne pohyby.",
    "Tag {code}": "Nálepka {code}",
    "Location {code}": "Lokácia {code}",
    "location\u0004active": "aktívna",
    "location\u0004retired": "vyradená",
    # stowmesh/web/templates/locations.html
    "Shelves and places of the warehouse. Choose locations and print QR labels for them.": "Police a miesta skladu. Vyberte lokácie a vytlačte im QR štítky.",
    "New locations": "Nové lokácie",
    "The code starts with": "Kód začína",
    "No locations for this selection.": "Žiadne lokácie pre tento výber.",
    "Select all": "Vybrať všetky",
    "Stock rows": "Riadky zásoby",
    "Selected locations:": "Vybrané lokácie:",
    "Showing the first {n} locations — narrow the selection.": "Zobrazených je prvých {n} lokácií — zúžte výber.",
    # stowmesh/web/templates/locations_new.html
    "A rack layout (rack × section × shelf) or a list of codes. Everything is created, or nothing.": "Rozloženie regálov (regál × sekcia × polica) alebo zoznam kódov. Založí sa všetko, alebo nič.",
    "Locations are created by a person with the role location administrator or admin.": "Lokácie zakladá človek s rolou správca lokácií alebo admin.",
    "QR labels of the new locations:": "QR štítky nových lokácií:",
    "List of locations": "Zoznam lokácií",
    "Create more": "Založiť ďalšie",
    "Zone (code, a new one is created)": "Zóna (kód, nová sa založí)",
    "Rack layout": "Rozloženie regálov",
    "Racks (separated by a space)": "Regály (oddelené medzerou)",
    "Sections in a rack (0 = no sections)": "Sekcie v regáli (0 = bez sekcií)",
    "Shelves in a section": "Police v sekcii",
    "Code pattern (optional)": "Vzor kódu (nepovinný)",
    "List of codes": "Zoznam kódov",
    "Preview": "Náhľad",
    "Create the locations": "Založiť lokácie",
    "Created {n} locations in zone {zone}.": "Založených {n} lokácií v zóne {zone}.",
    "A location code has 1–20 characters A–Z, 0–9 and a hyphen. At most {n} locations at once.": "Kód lokácie má 1–20 znakov A–Z, 0–9 a pomlčku. Naraz najviac {n} lokácií.",
    "Preview — {n} locations in zone {zone}": "Náhľad — {n} lokácií v zóne {zone}",
    ", {n} cannot be created": ", {n} sa založiť nedá",
    # stowmesh/web/templates/movements.html
    "Who moved what, when and where — newest first.": "Kto, kedy, čo a kam presunul — najnovšie prvé.",
    "Item (code)": "Artikel (kód)",
    "Location / tag": "Lokácia / nálepka",
    "Who (login)": "Kto (login)",
    "No movements for this selection.": "Žiadne pohyby pre tento výber.",
    "Older": "Staršie",
    # stowmesh/web/templates/new_goods.html
    "Goods the warehouse does not know yet — the picker photographed and scanned them in the app. Assign an existing item or create a new one: the maker's code and the photos go to the item and goods with a place are received to that place at once. Goods without a place are received on the receipt location of the warehouse.": "Tovar, ktorý sklad ešte nepozná — skladník ho odfotil a naskenoval v aplikácii. Priraďte existujúci artikel alebo založte nový: kód výrobcu a fotky prejdú k artiklu a tovar s miestom sa hneď prijme na to miesto. Tovar bez miesta sa prijme na miesto príjmu skladu.",
    "Nothing is waiting in the queue.": "Vo fronte nič nečaká.",
    "Nothing here.": "Nič tu nie je.",
    "Photo": "Fotka",
    "no photo": "bez fotky",
    " — the same code is in the queue with a photo": " — rovnaký kód je vo fronte s fotkou",
    "Maker's code": "Kód výrobcu",
    "Our label": "Náš štítok",
    "Place": "Miesto",
    "it is received when processed": "pri spracovaní sa prijme",
    "not given": "nezadané",
    "not given — it is received on the receipt location {code} when processed":
        "nezadané — pri spracovaní sa prijme na miesto príjmu {code}",
    "not given — set the receipt location of the warehouse to process it":
        "nezadané — na spracovanie nastav skladu miesto príjmu",
    "Note:": "Poznámka:",
    "receipt": "príjem",
    "Existing item": "Existujúci artikel",
    "SKU or barcode": "SKU alebo čiarový kód",
    "Assign": "Priradiť",
    "Search similar (text from the photo, name, order number)": "Hľadať podobné (text z fotky, názov, objednávacie číslo)",
    "(retired)": "(vyradený)",
    "I found nothing similar.": "Nič podobné som nenašiel.",
    "No master data of a warehouse without ERP": "Žiadny kmeň skladu bez ERP",
    "Create and process": "Založiť a spracovať",
    "Reject — reason": "Zamietnuť — dôvod",
    "mistake, duplicate, goods returned…": "omyl, duplicita, tovar vrátený…",
    "Reject": "Zamietnuť",
    "Line {n} · {qty} pcs": "Riadok {n} · {qty} ks",
    "the same code waits {n}× more, it is processed with it": "ten istý kód čaká ešte {n}×, spracuje sa s ním",
    # stowmesh/web/templates/order.html
    "from the document": "z dokladu",
    "Shortage reason:": "Dôvod manka:",
    "Parts of the order": "Časti výdajky",
    "empty": "prázdny",
    "missing": "chýba",
    "extra": "navyše",
    "unknown code": "neznámy kód",
    "How the difference was resolved": "Ako sa rozdiel vyriešil",
    "Why you cancel the check": "Prečo kontrolu rušíte",
    "Resolved": "Vyriešené",
    "Cancel": "Zrušiť",
    "anyone from the warehouse": "ktokoľvek zo skladu",
    "Why (optional)": "Prečo (nepovinné)",
    "Send to a check": "Dať na kontrolu",
    "The order has no parcel yet.": "Výdajka zatiaľ nemá balík.",
    "Timeline": "Časová os",
    "Nothing yet.": "Zatiaľ nič.",
    "Change the priority": "Zmeniť prioritu",
    "The priority from the document and its next versions from ERP applies again.": "Platí znova priorita z dokladu a z jeho ďalších verzií z ERP.",
    "Remove the manual priority": "Zrušiť ručnú prioritu",
    "Allocate the goods": "Rezervovať tovar",
    "Reason of the cancellation": "Dôvod zrušenia",
    "Cancel the order": "Zrušiť výdajku",
    "Order {no}": "Výdajka {no}",
    "Manual order": "Ručná výdajka",
    "Order from ERP {erp} — ERP changes and cancels it": "Výdajka z ERP {erp} — mení a ruší ju ERP",
    "manual — changed by {who}, {at}": "ručná — zmenil {who}, {at}",
    "from": "z",
    "Area {area}": "Celok {area}",
    "Main area": "Hlavný celok",
    "nobody": "nikto",
    "places {done}/{total}": "miesta {done}/{total}",
    "Parcels ({n})": "Balíky ({n})",
    "part:": "časť:",
    "area {area}": "celok {area}",
    "main area": "hlavný celok",
    "opened {at}": "otvorený {at}",
    "closed {at}": "uzavretý {at}",
    "assigned by {who} {at}": "zadal {who} {at}",
    "checked by {who}, {at}": "kontroloval {who}, {at}",
    "should be {expected}, counted {counted}": "má byť {expected}, napočítané {counted}",
    # stowmesh/web/templates/order_new.html
    "New order": "Nová výdajka",
    "A manual order in a warehouse without ERP. It gets its number itself (V + date + sequence).": "Ručná výdajka v sklade bez ERP. Číslo dostane sama (V + dátum + poradie).",
    "The office creates a manual order.": "Ručnú výdajku zakladá kancelária.",
    "This warehouse has orders from ERP — a manual order is not created here.": "Tento sklad má výdajky z ERP — ručná výdajka sa tu nezakladá.",
    "Item master data": "Kmeň artiklov",
    "For whom (customer, project)": "Pre koho (odberateľ, projekt)",
    "Lines — item code (or barcode) and quantity, one per line": "Riadky — kód artikla (alebo čiarový kód) a množstvo, jeden na riadok",
    "It can be pasted from Excel too (two columns: code, quantity). Decimal comma or point.": "Dá sa vložiť aj z Excelu (dva stĺpce: kód, množstvo). Desatinná čiarka aj bodka.",
    "allocate the goods at once": "hneď rezervovať tovar",
    "Create the order": "Založiť výdajku",
    # stowmesh/web/templates/orders.html
    "Orders from ERP and manual ones. Choose allocated orders and build a picking wave from them.": "Výdajky z ERP aj ručné. Vyberte rezervované výdajky a zostavte z nich vlnu na vychystanie.",
    "Number or customer": "Číslo alebo odberateľ",
    "Arrived since": "Prišla od",
    "Everyone": "Všetci",
    "No orders for this selection.": "Žiadne výdajky pre tento výber.",
    "Selected orders:": "Vybrané výdajky:",
    "Allocate": "Rezervovať",
    "Build a wave": "Zostaviť vlnu",
    "and release it to the pickers at once": "a hneď ju uvoľniť skladníkom",
    "until": "do",
    "order\u0004Arrived": "Prišla",
    "Showing the {n} newest orders — narrow the selection.": "Zobrazených je {n} najnovších výdajok — zúžte výber.",
    # stowmesh/web/templates/picking.html
    "Picking board": "Tabuľa vychystávania",
    "Orders by state and problems. Today's board refreshes every minute.": "Výdajky po stavoch a problémy. Dnešná tabuľa sa obnovuje každú minútu.",
    "Day": "Deň",
    "In progress longer than": "Rozrobená dlhšie ako",
    "Problems": "Problémy",
    "No problems.": "Žiadne problémy.",
    "no picker": "bez skladníka",
    "Did not get to ERP": "Neprenieslo sa do ERP",
    "doc\u0004rejected": "odmietnutý",
    "doc\u0004error": "chyba",
    "Order lines with an error": "Riadky výdajok s chybou",
    "Pickers": "Skladníci",
    "Nobody picked on this day.": "V tento deň nikto nevychystával.",
    "Now": "Teraz",
    "Last scan": "Posledný sken",
    "Pcs": "Ks",
    "Per hour": "Za hodinu",
    "lines per hour from the first to the last pick of the day": "riadkov za hodinu od prvého po posledné vychystanie dňa",
    "The day by hours": "Deň po hodinách",
    "No picking.": "Žiadne vychystanie.",
    "Only the first 50 000 picks of the day.": "Iba prvých 50 000 vychystaní dňa.",
    "Left until due": "Ostáva do termínu",
    "No unpicked order with a due date.": "Žiadna nevychystaná výdajka s termínom.",
    "Overdue": "Po termíne",
    "Later": "Neskôr",
    "low": "nízka",
    "In progress longer than {h} h": "Rozrobené dlhšie ako {h} h",
    "missing {short} of {ordered}": "chýba {short} z {ordered}",
    "outbox\u0004rejected": "odmietnutá",
    "given up after {n} attempts": "vzdané po {n} pokusoch",
    "A document from ERP was not processed (last {n} days)": "Doklad z ERP sa nespracoval (posledných {n} dní)",
    "line {n}": "riadok {n}",
    "{d} ago": "pred {d}",
    "{lines} l · {qty} pcs": "{lines} r · {qty} ks",
    "{n} ord.": "{n} výd.",
    "until {t}": "do {t}",
    "The board shows the first {n} orders by priority — choose a warehouse.": "Na tabuli je prvých {n} výdajok podľa priority — vyberte sklad.",
    "Shortage": "Manko",
    "PRIORITY": "PRIORITA",
    "due {t}": "termín {t}",
    "lines {done}/{total} · pcs {picked}/{ordered}": "riadky {done}/{total} · ks {picked}/{ordered}",
    "parcels {n}": "balíky {n}",
    "area {a}": "celok {a}",
    # stowmesh/web/templates/pick_areas.html
    "Picking areas": "Celky vychystávania",
    "Zones in another building or a distant part of the warehouse belong to an area (e.g. “B”). An order with places in several areas is picked in parts at the same time — each part by another picker with their own parcel, and the order is done only after all of them. Zones without an area form the main area; a warehouse without areas picks as before.": "Zóny v inej budove alebo vzdialenej časti skladu patria do celku (napr. „B“). Výdajka s miestami vo viacerých celkoch sa vychystáva po častiach súbežne — každú časť robí iný skladník so svojím balíkom a výdajka je hotová až po všetkých. Zóny bez celku tvoria hlavný celok; sklad bez celkov vychystáva ako doteraz.",
    "Saved.": "Uložené.",
    "Area": "Celok",
    "The warehouse has no zones.": "Sklad nemá zóny.",
    "Help with a large order": "Pomoc pri veľkej výdajke",
    "An order in progress with at least this many open places is shown on the scanner of another picker too, as “Help”. The helper goes from the end of the route with their own parcel. 0 = off.": "Rozrobenú výdajku s aspoň toľkými otvorenými miestami uvidí v čítačke aj iný skladník ako „Pomôcť“. Pomocník ide od konca trasy so svojím balíkom. 0 = vypnuté.",
    "Open places at least": "Otvorených miest aspoň",
    "Question about what is left": "Otázka na zostatok",
    "When at most this many pieces are left in the place after a pick by the system, the scanner asks “X pcs left?”. When the place is left empty, it always asks. 0 = ask only for an empty place.": "Keď po vychystaní ostane na mieste podľa systému najviac toľko kusov, čítačka sa opýta „Zostalo X ks?“. Keď miesto ostane prázdne, opýta sa vždy. 0 = pýtať sa iba pri prázdnom mieste.",
    "Ask when at most this is left (pcs)": "Pýtať sa pri zostatku do (ks)",
    "When a parcel check finds a difference, neither the stock nor ERP change — the office gets a notice on the order detail. If blocking is on, a parcel with a difference is not packed or shipped until someone resolves the difference or another check passes without one.": "Keď kontrola balíka nájde rozdiel, zásoba ani ERP sa nemenia — kancelária dostane upozornenie na detaile výdajky. Ak je blokovanie zapnuté, balík s rozdielom sa nezabalí ani neodošle, kým rozdiel niekto nevyrieši alebo kým ďalšia kontrola neprejde bez rozdielu.",
    "A parcel with a difference": "Balík s rozdielom",
    "only notify the office": "iba upozorniť kanceláriu",
    "block packing and shipping": "blokovať zabalenie a odoslanie",
    "An order lacking goods": "Výdajka, na ktorú chýba tovar",
    "When goods for an order are missing, it can be released shortened: the picker picks what there is and the missing pieces go to the ERP as undelivered. Goods that come later do not go to it.": "Keď na výdajku chýba tovar, dá sa pustiť skrátená: skladník vychystá, čo je, a chýbajúce kusy idú do ERP ako nedodané. Tovar, ktorý príde neskôr, už na ňu nejde.",
    "Release the order": "Pustiť výdajku",
    "shortened at once": "skrátenú hneď",
    "shortened after a wait (hours)": "skrátenú po čakaní (hodiny)",
    "wait for the goods": "čakať na tovar",
    "Hours": "Hodiny",
    "Area of zone {z}": "Celok zóny {z}",
    # stowmesh/web/templates/short_reasons.html
    "The scanner offers them when a picker did not find the goods or there is less in the place (damaged, wrong goods …). A reason is extra and optional — the scanner always writes the kind of shortage. A switched-off reason is no longer offered; it stays in old orders.": "Čítačka ich ponúkne, keď skladník tovar nenašiel alebo ho je na mieste menej (poškodené, zlý tovar …). Dôvod je navyše a nepovinný — spôsob manka zapíše čítačka vždy. Vypnutý dôvod sa už neponúka; v starých výdajkách ostane.",
    "Name on the scanner": "Názov na čítačke",
    "Offer": "Ponúkať",
    "offer": "ponúkať",
    "The list is empty — the scanner does not ask for a reason.": "Číselník je prázdny — čítačka sa na dôvod nepýta.",
    "Code (A–Z, 0–9, up to 20 characters)": "Kód (A–Z, 0–9, do 20 znakov)",
    "Add a reason": "Pridať dôvod",
    "Name of {code}": "Názov {code}",
    # stowmesh/web/templates/issue_reasons.html
    "Issue reasons": "Dôvody výdaja",
    "The scanner offers them in an issue without a document (damaged and thrown away, own consumption, a sample …). Without a reason nothing can be issued. A reason that needs a project asks for the project too. A reason is not deleted — it stays in old issues; rename it instead.": "Čítačka ich ponúkne pri výdaji bez dokladu (zničené a vyhodené, vlastná spotreba, vzorka …). Bez dôvodu sa nedá nič vydať. Dôvod, ktorý potrebuje projekt, sa pýta aj na projekt. Dôvod sa nemaže — ostane v starých výdajoch; namiesto toho ho premenuj.",
    "Needs a project": "Potrebuje projekt",
    "needs a project": "potrebuje projekt",
    "The list is empty — the scanner cannot issue anything without a document.": "Číselník je prázdny — čítačka nevydá nič bez dokladu.",
    # stowmesh/web/templates/waves.html
    "A wave = orders the pickers pick together. You build a new wave in the list of orders.": "Vlna = výdajky, ktoré skladníci vychystávajú spolu. Novú vlnu zostavíte v zozname výdajok.",
    "No waves yet.": "Zatiaľ žiadne vlny.",
    "Runs done": "Jazdy hotové",
    "wave\u0004Created": "Založená",
    "wave\u0004Released": "Uvoľnená",
    "wave\u0004Done": "Hotová",
    # stowmesh/web/templates/search.html
    "A tag, location, item code or barcode, or part of a name.": "Nálepka, lokácia, kód alebo čiarový kód artikla, alebo časť názvu.",
    "Search text": "Hľadaný text",
    "e.g. TG000123, A-01-02, 8590000000001, rope": "napr. TG000123, A-01-02, 8590000000001, lano",
    "Locations and tags": "Lokácie a nálepky",
    "Nothing found for “{q}”.": "Nič sa nenašlo pre „{q}“.",
    "Showing the first {n} items — make the search text more exact.": "Zobrazených je prvých {n} artiklov — spresnite hľadaný text.",
    "Where": "Kde",
    # stowmesh/web/templates/stock.html
    "Items with a minimum set whose free stock is below it. To order = minimum − free.": "Artikle s nastaveným minimom, ktorých voľná zásoba je pod ním. Doobjednať = minimum − voľné.",
    "Stock by item.": "Zásoba po artikloch.",
    "All categories": "Všetky kategórie",
    "Also items without stock": "Aj artikle bez zásoby",
    "No items below the minimum.": "Žiadne artikle pod minimom.",
    "No stock for this selection.": "Žiadna zásoba pre tento výber.",
    "On stock without held, allocated and unconfirmed from ERP": "Na sklade bez blokovaných, rezervovaných a nepotvrdených z ERP",
    "To order": "Doobjednať",
    "count\u0004item": "artikel",
    "few\u0004items": "artikle",
    "many\u0004items": "artiklov",
    "Showing the first {n} of {total} items. Download the whole list as CSV.": "Zobrazených je prvých {n} z {total} artiklov. Celý zoznam stiahnete cez CSV.",
    "The selection is too large — the CSV has only the first {n} items. Narrow it by warehouse or category.": "Výber je príliš veľký — CSV obsahuje iba prvých {n} artiklov. Zúžte výber skladom alebo kategóriou.",
    # stowmesh/web/templates/tag_returns.html
    "Goods with a tag that was issued were found on a shelf and a storekeeper put them back on stock. Putting back can be cancelled while the whole quantity put back is still on the tag.": "Tovar s nálepkou, ktorá bola vydaná, sa našiel na polici a skladník ho naskladnil späť. Naskladnenie späť sa dá zrušiť, kým je na nálepke celé naskladnené množstvo.",
    "Nothing has been put back yet.": "Zatiaľ sa nič nenaskladnilo späť.",
    "Put back": "Naskladnené",
    "Original issue": "Pôvodný výdaj",
    "Cancel the put-back": "Zrušiť naskladnenie späť",
    "Cancel the put-back for tag {tag}? The goods disappear from the warehouse and the tag is issued again.": "Zrušiť naskladnenie späť pre nálepku {tag}? Tovar zmizne zo skladu a nálepka bude znova vydaná.",
    "Cancelled {t}": "Zrušené {t}",
    # stowmesh/web/templates/adopted_tags.html
    "Adopted labels": "Prevzaté nálepky",
    "Codes of labels printed outside Stowmesh that a storekeeper confirmed as a new label. A code that was a maker's code or a typo can be taken back while nothing lies in it and no movement went through it.":
        "Kódy nálepiek vytlačených mimo Stowmesh, ktoré skladník potvrdil ako novú nálepku. Kód, ktorý bol kódom výrobcu alebo preklepom, sa dá vrátiť, kým v ňom nič neleží a neprešiel ním žiadny pohyb.",
    "No code has been adopted by a scan.": "Sken zatiaľ neprevzal žiadny kód.",
    "Adopted": "Prevzaté",
    "Take back {code}? It is no longer a label and may become a barcode of an item.":
        "Vrátiť {code}? Prestane byť nálepkou a môže sa stať čiarovým kódom artikla.",
    "Take back": "Vrátiť",
    "in use": "používa sa",
    "The code is no longer a label.": "Kód už nie je nálepkou.",
    # stowmesh/web/templates/wave.html
    " — the page refreshes every 30 s": " — stránka sa obnovuje každých 30 s",
    "Created by": "Založil",
    "Released by": "Uvoľnil",
    "Orders picked": "Výdajky vychystané",
    "Release to the pickers": "Uvoľniť skladníkom",
    "Take back (nobody has started yet)": "Vrátiť (zatiaľ nikto nezačal)",
    "Reason for cancelling": "Dôvod zrušenia",
    "Cancel the wave": "Zrušiť vlnu",
    "Runs": "Jazdy",
    "Runs are created when the wave is released.": "Jazdy vzniknú po uvoľnení vlny.",
    "Places done": "Miesta hotové",
    "Started": "Začal",
    "Last seen": "Naposledy",
    "App version": "Verzia aplikácie",
    "The wave has no orders.": "Vo vlne nie sú výdajky.",
    "Wave {no}": "Vlna {no}",
    "Cancelled: {r}": "Zrušená: {r}",
    "part {n}": "časť {n}",
    # stowmesh/web/orders.py
    "Work in progress": "Rozpracované",
    "Allocating": "Rezervovanie",
    # stowmesh/label_layout.py, stowmesh/printing.py (Z88)
    "1 to {n} parcel labels at once": "Naraz 1 až {n} štítkov balíka",
    "A preview is only of a parcel job": "Náhľad je len pri tlači štítkov balíka",
    "A template has at most {n} blocks": "Šablóna má najviac {n} blokov",
    "Choose a printer (the warehouse has none or more of them)": "Vyber tlačiareň (sklad nemá žiadnu alebo má viac)",
    "Code {sym} cannot carry {value}: {err}": "Kód {sym} nemôže niesť {value}: {err}",
    "Label kind is item, location or tag (parcel labels: print_parcel_labels)":
        "Druh štítku je artikel, miesto alebo nálepka (štítky balíka: print_parcel_labels)",
    "Label kind is one of {list}": "Druh štítku je jeden z: {list}",
    "Label {sscc} belongs to order {doc}": "Štítok {sscc} patrí výdajke {doc}",
    "No free parcel code behind prefix {prefix}": "Za predponou {prefix} nie je voľný kód balíka",
    "No label to print": "Nie je čo tlačiť",
    "Parcel codes behind prefix {prefix} are used up — set a new sscc_prefix":
        "Kódy balíkov za predponou {prefix} sa minuli — nastav novú sscc_prefix",
    "Carrier request": "Požiadavka dopravcovi",
    "Print job": "Tlač",
    "Print job {id}": "Tlač {id}",
    "Print job {id} is still being sent": "Tlač {id} sa ešte odosiela",
    "Printer address is a host or IP with an optional :port ({address})":
        "Adresa tlačiarne je názov alebo IP, prípadne s :portom ({address})",
    "Printer code: 1–20 letters, digits, - or _": "Kód tlačiarne: 1 až 20 písmen, číslic, - alebo _",
    "Printer resolution is 203, 300 or 600 dpi": "Rozlíšenie tlačiarne je 203, 300 alebo 600 dpi",
    "Printer {code} has another resolution — print the labels anew":
        "Tlačiareň {code} má iné rozlíšenie — vytlač štítky nanovo",
    "Printer {code} is not an active printer of this warehouse": "Tlačiareň {code} nie je aktívna tlačiareň tohto skladu",
    "The template is not valid JSON: {err}": "Šablóna nie je platný JSON: {err}",
    "The template is of kind {kind}": "Šablóna je druhu {kind}",
    "The template must be a JSON object": "Šablóna musí byť JSON objekt",
    "Unknown filter {name} (date, num, upper, lower, max)": "Neznámy filter {name} (date, num, upper, lower, max)",
    "Unknown keys of the template: {keys}": "Neznáme kľúče šablóny: {keys}",
    "decimal is \".\" or \",\"": "decimal je \".\" alebo \",\"",
    "defs must be an object of named block lists": "defs musí byť objekt pomenovaných zoznamov blokov",
    "kind is one of {list}": "kind je jeden z: {list}",
    "size_mm must be [width, height] in mm": "size_mm musí byť [šírka, výška] v mm",
    "{where}: a block must be an object": "{where}: blok musí byť objekt",
    "{where}: align is left, center or right": "{where}: align je left, center alebo right",
    "{where}: blocks must be a list": "{where}: blocks musí byť zoznam",
    "{where}: data is missing": "{where}: chýba data",
    "{where}: groups nested too deep": "{where}: skupiny sú vnorené príliš hlboko",
    "{where}: size must be [width, height] in mm": "{where}: size musí byť [šírka, výška] v mm",
    "{where}: symbology is one of {list}": "{where}: symbology je jeden z: {list}",
    "{where}: text is missing": "{where}: chýba text",
    "{where}: unknown def {name}": "{where}: neznámy def {name}",
    "{where}: unknown keys {keys}": "{where}: neznáme kľúče {keys}",
    "{where}: unknown type {type} (text, code, line, box, group, use)":
        "{where}: neznámy typ {type} (text, code, line, box, group, use)",
    "{where}: {name} is missing": "{where}: chýba {name}",
    "{where}: {name} must be [x, y] in mm": "{where}: {name} musí byť [x, y] v mm",
    "{where}: {name} must be a field name": "{where}: {name} musí byť názov poľa",
    "{where}: {name} must be a number {lo}–{hi}": "{where}: {name} musí byť číslo {lo} až {hi}",
    # stowmesh/web/printers.py (Z88)
    'A label is made of blocks in JSON: text with fields like {field}, a barcode, a line, a box, a group. Positions and sizes are in millimetres. The preview shows the template with sample data; nothing is saved until you press Save.': 'Štítok sa skladá z blokov v JSON: text s poľami ako {field}, čiarový kód, čiara, rámik, skupina. Polohy a rozmery sú v milimetroch. Náhľad ukáže šablónu so vzorovými údajmi; nič sa neuloží, kým nestlačíte Uložiť.',
    'Active': 'Aktívna',
    'Add a printer': 'Pridať tlačiareň',
    'Address': 'Adresa',
    'Address (IP or host, :port)': 'Adresa (IP alebo názov, :port)',
    'Back to the built-in template': 'Späť na vstavanú šablónu',
    'Created': 'Vytvorené',
    'GS1 prefix of parcel codes': 'Predpona GS1 kódov balíkov',
    'Change': 'Zmeniť',
    'Label printers': 'Tlačiarne štítkov',
    'Label template': 'Šablóna štítku',
    'Labels at release (0 = none, number, auto)': 'Štítky pri pustení (0 = žiadne, počet, auto)',
    'Last print jobs': 'Posledné tlače',
    'No print jobs yet.': 'Zatiaľ žiadne tlače.',
    'Parcel labels': 'Štítky balíkov',
    'Preview (PDF)': 'Náhľad (PDF)',
    'Print again': 'Vytlačiť znova',
    'Printer': 'Tlačiareň',
    'Printer of parcel labels': 'Tlačiareň štítkov balíkov',
    'Printers': 'Tlačiarne',
    'Save the printer': 'Uložiť tlačiareň',
    'Status': 'Stav',
    'The built-in template.': 'Vstavaná šablóna.',
    'the only active printer': 'jediná aktívna tlačiareň',
    'The warehouse has no label printer yet.': 'Sklad zatiaľ nemá tlačiareň štítkov.',
    "The warehouse's own template.": 'Vlastná šablóna skladu.',
    'Thermal printers in the warehouse (ZPL over the network), parcel labels printed when an order is released, the label templates of the warehouse and the last print jobs.': 'Termotlačiarne v sklade (ZPL cez sieť), štítky balíkov tlačené pri pustení výdajky, šablóny štítkov skladu a posledné tlače.',
    'When an order is released, the system can print its parcel labels at once — a fixed number per order or an estimate from the volume of the goods. Parcel codes (SSCC) are made from the GS1 company prefix of the warehouse and a serial number; the check digit is added by the system.': 'Pri pustení výdajky môže systém hneď vytlačiť štítky jej balíkov — pevný počet na výdajku alebo odhad podľa objemu tovaru. Kódy balíkov (SSCC) vznikajú z firemnej predpony GS1 skladu a poradového čísla; kontrolnú číslicu doplní systém.',
    'failed': 'zlyhala',
    'printed': 'vytlačená',
    'sending': 'odosiela sa',
    'waiting': 'čaká',
    'The printer is saved.': 'Tlačiareň je uložená.',
    'The template is saved.': 'Šablóna je uložená.',
    'The warehouse prints with the built-in template again.': 'Sklad znova tlačí podľa vstavanej šablóny.',
    'The job is sent to the printer again.': 'Tlač je znova odoslaná na tlačiareň.',
    'Unknown fields: {fields}': 'Neznáme polia: {fields}',
    'active': 'aktívna',
    # Z88: more templates of one kind (capability review 206)
    'Template code: 1–30 small letters, digits, - or _': 'Kód šablóny: 1–30 malých písmen, číslic, - alebo _',
    'Template code {code} is the built-in template of kind {code}': 'Kód šablóny {code} patrí vstavanej šablóne druhu {code}',
    'Label template {code} of kind {kind} is not in this warehouse': 'Šablóna štítku {code} druhu {kind} v tomto sklade nie je',
    'match is an object of field: value or [values]': 'match je objekt pole: hodnota alebo [hodnoty]',
    'Delete the template': 'Zmazať šablónu',
    'More templates of one kind: give each its own code and "match" (e.g. {example}); a label is printed with the template whose match holds with the most conditions, otherwise with the template of the kind.': 'Viac šablón jedného druhu: každej dajte vlastný kód a "match" (napr. {example}); štítok sa vytlačí podľa šablóny, ktorej match platí s najviac podmienkami, inak podľa šablóny druhu.',
    'New template': 'Nová šablóna',
    'Template code': 'Kód šablóny',
    'A new template of the warehouse.': 'Nová šablóna skladu.',
    'The template is deleted.': 'Šablóna je zmazaná.',
    # Z89: carriers
    'Carrier config: {errors}': 'Nastavenie prepravcu: {errors}',
    'Carrier labels are made at pack or manual': 'Štítky prepravcu vznikajú pri zabalení (pack) alebo na požiadanie (manual)',
    'Carrier priority is 0–9999': 'Poradie prepravcu je 0–9999',
    'Only a packed order goes to the carrier (it is {status})': 'Prepravcovi ide iba zabalená objednávka (je {status})',
    'No carrier is chosen for order {doc} — give one': 'Objednávka {doc} nemá vybraného prepravcu — zadajte ho',
    'Carrier {code} makes no labels — scan the tracking number': 'Prepravca {code} štítky nerobí — naskenujte číslo zásielky',
    'Order {doc} is already being sent to the carrier': 'Objednávka {doc} sa práve posiela prepravcovi',
    'Order {doc} has no closed parcel without a tracking number': 'Objednávka {doc} nemá uzavretý balík bez čísla zásielky',
    '{no} is not a tracking number of carrier {code}': '{no} nie je číslo zásielky prepravcu {code}',
    'Only the shipment of a packed order is cancelled (it is {status})': 'Zrušiť sa dá iba zásielka zabalenej objednávky (je {status})',
    'Order {doc} has no parcel with a tracking number': 'Objednávka {doc} nemá balík s číslom zásielky',
    'No parcel of carrier {code} was shipped since the last list': 'Od posledného zoznamu neodišiel s prepravcom {code} žiadny balík',
    'Carrier {code} is not an active carrier of this warehouse': 'Prepravca {code} nie je aktívny prepravca tohto skladu',
    'Carrier rules are a list of at most {n} objects field: value': 'Pravidlá prepravcu sú zoznam najviac {n} objektov pole: hodnota',
    'A carrier rule is an object field: value or [values]': 'Pravidlo prepravcu je objekt pole: hodnota alebo [hodnoty]',
    'Carrier code: 1–20 letters, digits, - or _': 'Kód prepravcu: 1–20 písmen, číslic, - alebo _',
    'Carrier connection is one of {list}': 'Napojenie prepravcu je jedno z: {list}',
    'Carrier config is an object': 'Nastavenie prepravcu je objekt',
    # review v17 V3
    'warehouse_id {id} and warehouse_code {code} are not the same warehouse': 'warehouse_id {id} a warehouse_code {code} nie sú ten istý sklad',
    # Z92: a cart without a run is an ordinary location of a move
    "Cart {code} has a picking run in progress": "Vozík {code} má rozbehnutú jazdu vychystávania",
    "Scan the place of the goods — the warehouse has no receipt location (setting receipt_location)":
        "Naskenuj miesto tovaru — sklad nemá miesto príjmu (nastavenie receipt_location)",
    # review v19 #287: web Settings of the warehouse
    "Operation is live":
        "Ostrá prevádzka",
    "Once yes, the initial stock (opening) can no longer be written.":
        "Po zapnutí sa už nedá zapísať počiatočný stav (opening).",
    "The warehouse uses tags (labels on goods or packages).":
        "Sklad používa nálepky (štítky na tovare alebo balení).",
    "Labels printed elsewhere":
        "Nálepky tlačené inde",
    "A regular expression of a whole code of labels printed outside Stowmesh; such a code becomes a tag on its first use. A barcode with a valid check digit (EAN-8, EAN-13) is never taken. Empty = only own and adopted tags.":
        "Regulárny výraz celého kódu nálepiek tlačených mimo Stowmesh; taký kód sa pri prvom použití stane nálepkou. Čiarový kód s platnou kontrolnou číslicou (EAN-8, EAN-13) sa nikdy neprevezme. Prázdne = len vlastné a prevzaté nálepky.",
    "Labels from the web":
        "Štítky z webu",
    "Sheet or roll offered first when printing labels from the web.":
        "Hárok alebo rolka ponúknutá ako prvá pri tlači štítkov z webu.",
    "Code of the printer of parcel labels printed at release.":
        "Kód tlačiarne štítkov balíkov tlačených pri uvoľnení.",
    "Parcel labels at release":
        "Štítky balíkov pri uvoľnení",
    "0 = none, N labels per order, auto = estimate from the goods.":
        "0 = žiadne, N štítkov na objednávku, auto = odhad podľa tovaru.",
    "Parcel code prefix":
        "Predpona kódu balíka",
    "Extension digit and GS1 company prefix of parcel codes (SSCC).":
        "Rozširujúca číslica a firemná predpona GS1 kódov balíkov (SSCC).",
    "Place of received goods":
        "Miesto prijatého tovaru",
    "Location of goods received without a scanned place. Empty = the receiver scans the place.":
        "Miesto tovaru prijatého bez naskenovaného miesta. Prázdne = príjemca miesto naskenuje.",
    "Hold of damaged receipt":
        "Blokácia poškodeného príjmu",
    "Hold code of goods damaged at receipt from a supplier.":
        "Kód blokácie tovaru poškodeného pri príjme od dodávateľa.",
    "Surplus over %":
        "Prebytok nad %",
    "A surplus over this percentage of the expected quantity is written as held.":
        "Prebytok nad toto percento očakávaného množstva sa zapíše ako blokovaný.",
    "Surplus with nothing expected":
        "Prebytok bez očakávania",
    "With nothing expected, a surplus over this many pieces is written as held.":
        "Keď sa nič neočakáva, prebytok nad toľko kusov sa zapíše ako blokovaný.",
    "Hold of a suggested place (min)":
        "Podržanie navrhnutého miesta (min)",
    "An empty place suggested to an item is kept for it this many minutes, so two workers do not get it. 0 = not kept.":
        "Prázdne miesto navrhnuté artiklu sa preň podrží toľko minút, aby ho nedostali dvaja skladníci. 0 = nepodrží sa.",
    "Return without a document":
        "Vrátka bez dokladu",
    "A worker may take a return without a document from the ERP.":
        "Skladník môže prijať vrátku bez dokladu z ERP.",
    "Hold of a damaged return":
        "Blokácia poškodenej vrátky",
    "Hold code of damaged goods from a return.":
        "Kód blokácie poškodeného tovaru z vrátky.",
    "Receiving without a document": "Príjem bez dokladu",
    "Issue without a document":
        "Výdaj bez dokladu",
    "The supervisor and the office may issue goods without a document from the ERP.":
        "Vedúci a kancelária môžu vydať tovar bez dokladu z ERP.",
    "Loan days":
        "Dni výpožičky",
    "Default due date of a loan in days. 0 = no due date.":
        "Predvolená lehota výpožičky v dňoch. 0 = bez lehoty.",
    "Holds told to the ERP":
        "Blokácie hlásené do ERP",
    "Hold codes whose change the ERP is told about, separated by commas.":
        "Kódy blokácií, ktorých zmena sa hlási do ERP, oddelené čiarkou.",
    "Who takes a run":
        "Kto berie jazdu",
    "pull = a picker takes the next run on the scanner; push = the supervisor gives each run to a picker by name (Waves → run) — the picker sees only runs given to him, a stale run stays his until the supervisor gives it to someone else.":
        "pull = skladník si vezme ďalšiu jazdu na skeneri; push = vedúci dá každú jazdu skladníkovi menom (Vlny → jazda) — skladník vidí len jazdy dané jemu, opustená jazda ostane jeho, kým ju vedúci nedá inému.",
    "Release of orders":
        "Uvoľňovanie objednávok",
    "manual = the office releases waves; continuous = “Next work” makes a run from waiting orders.":
        "manual = kancelária uvoľňuje vlny; continuous = „Ďalšia práca“ zostaví jazdu z čakajúcich objednávok.",
    "Idle run (min)":
        "Nečinná jazda (min)",
    "A run nobody worked on this many minutes goes back to the pool (with pull) or is shown as stale (with push).":
        "Jazda, na ktorej nikto toľko minút nepracoval, sa vráti do zásobníka (pri pull) alebo sa ukáže ako opustená (pri push).",
    "Merging shipments":
        "Spájanie zásielok",
    "The highest level at which orders of one shipment are merged.":
        "Najvyššia úroveň, na ktorej sa spájajú objednávky jednej zásielky.",
    "What makes a shipment":
        "Čo tvorí zásielku",
    "Fields of the order that must be the same, separated by commas (customer, ship_to, ship_date, carrier, channel, kind, attrs.X).":
        "Polia objednávky, ktoré musia byť rovnaké, oddelené čiarkou (customer, ship_to, ship_date, carrier, channel, kind, attrs.X).",
    "Choice of stock":
        "Výber zásoby",
    "fifo = the oldest lot first; distance = closer to the route within a tolerance of days.":
        "fifo = najstaršia šarža prvá; distance = bližšie k trase v rámci tolerancie dní.",
    "Tolerance of days":
        "Tolerancia dní",
    "With “closer to the route”: how many days newer a lot may overtake an older one.":
        "Pri „bližšie k trase“: o koľko dní novšia šarža smie predbehnúť staršiu.",
    "Minimum shelf life (days)":
        "Minimálna trvanlivosť (dni)",
    "Only a lot with at least this many days to its best-before date is allocated.":
        "Rezervuje sa len šarža, ktorej do dátumu spotreby ostáva aspoň toľko dní.",
    "now = released shortened at once, wait = waits for the goods, N = released shortened after N hours.":
        "now = uvoľní sa skrátená hneď, wait = čaká na tovar, N = uvoľní sa skrátená po N hodinách.",
    "An order in progress with at least this many open places is offered to another picker as help. 0 = off.":
        "Rozpracovaná objednávka s aspoň toľkými otvorenými miestami sa ponúkne inému skladníkovi ako pomoc. 0 = vypnuté.",
    "With at most this many pieces left after a pick, the scanner asks “X pcs left?”.":
        "Keď po vychystaní ostane najviac toľko kusov, skener sa spýta „Ostalo X ks?“.",
    "Parcel with a difference":
        "Balík s rozdielom",
    "A parcel with a check difference is not packed or shipped until resolved.":
        "Balík s rozdielom pri kontrole sa nezabalí ani neodošle, kým sa rozdiel nevyrieši.",
    "“Later” at one place":
        "„Neskôr“ na jednom mieste",
    "“Later” from this many different people in a day means a recount of the place.":
        "„Neskôr“ od toľkých rôznych ľudí za deň znamená prepočítanie miesta.",
    "Start of a run":
        "Začiatok jazdy",
    "Code of the location where a run starts. Empty = the first stop.":
        "Kód miesta, kde jazda začína. Prázdne = prvá zastávka.",
    "End of a run":
        "Koniec jazdy",
    "Code of the location where a run ends. Empty = the last stop.":
        "Kód miesta, kde jazda končí. Prázdne = posledná zastávka.",
    "Time per stop (s)":
        "Čas na zastávku (s)",
    "Estimated time per stop until the space model sets it.":
        "Odhad času na zastávku, kým ho neurčí model priestoru.",
    "Walking speed (m/s)":
        "Rýchlosť chôdze (m/s)",
    "Speed for paths given only in metres.":
        "Rýchlosť pre cesty zadané len v metroch.",
    "Count with checks":
        "Inventúra s kontrolami",
    "A count decides missing items and recounts a mismatch blind.":
        "Inventúra rozhodne chýbajúce artikle a nezhodu prepočíta naslepo.",
    "Counts during picking (%)":
        "Inventúra pri vychystávaní (%)",
    "Percentage of picks with a count of the place where the picker stands.":
        "Percento vychystaní s inventúrou miesta, pri ktorom skladník stojí.",
    "Whole place counted after (days)":
        "Celé miesto po (dňoch)",
    "A whole place is offered during picking if nobody counted it this many days.":
        "Pri vychystávaní sa ponúkne inventúra celého miesta, ak ho toľko dní nikto nepočítal.",
    "Recounts a day":
        "Prepočítaní za deň",
    "Capacity of the daily list of suspicious places.":
        "Kapacita denného zoznamu podozrivých miest.",
    "Recount from score":
        "Prepočítať od skóre",
    "A place gets on the list from this suspicion score.":
        "Miesto sa dostane na zoznam od tohto skóre podozrenia.",
    "Half-life of suspicion (days)":
        "Polčas podozrenia (dni)",
    "After this many days a signal counts half.":
        "Po toľkých dňoch sa signál počíta polovicou.",
    "Operation and labels":
        "Prevádzka a štítky",
    "Receiving and putaway":
        "Príjem a zaskladnenie",
    "Returns, issues and loans":
        "Vrátky, výdaje a výpožičky",
    "Route":
        "Trasa",
    "Counting":
        "Inventúra",
    "the picker takes it (pull)":
        "skladník si ju vezme (pull)",
    "the supervisor assigns it (push)":
        "vedúci ju pridelí (push)",
    "manual (waves)":
        "ručne (vlny)",
    "continuous":
        "priebežne",
    "none":
        "žiadne",
    "in picking":
        "pri vychystávaní",
    "on a pallet":
        "na palete",
    "in a parcel":
        "v balíku",
    "oldest first (FIFO)":
        "najstaršie prvé (FIFO)",
    "closer to the route":
        "bližšie k trase",
    "Administration":
        "Správa",
    "Warehouse settings":
        "Nastavenia skladu",
    "Every setting of the warehouse in one place: what it does, its default and its value now. A change applies at once on all scanners and is written in the history with who made it.":
        "Všetky nastavenia skladu na jednom mieste: čo robia, predvolená a súčasná hodnota. Zmena platí hneď na všetkých skeneroch a zapíše sa do histórie aj s tým, kto ju urobil.",
    "Setting":
        "Nastavenie",
    "Value":
        "Hodnota",
    "Default":
        "Predvolené",
    "Last change":
        "Posledná zmena",
    "default":
        "predvolené",
    "History":
        "História",
    "History of {name}":
        "História: {name}",
    "all settings":
        "všetky nastavenia",
    "History of changes":
        "História zmien",
    "No change yet — the values are the defaults or were set before the history.":
        "Zatiaľ žiadna zmena — hodnoty sú predvolené alebo boli nastavené pred históriou.",
    # review v19 #287: web Runs (assign, back to the pool)
    "The run is given to the picker — he sees it on the scanner.":
        "Jazda je daná skladníkovi — vidí ju na skeneri.",
    "The run is back in the pool.":
        "Jazda je späť v zásobníku.",
    "Choose the picker.":
        "Vyber skladníka.",
    "Runs still to be picked. The supervisor gives a run to a picker by name — also a run in progress, whose started orders go along — or takes it back to the pool.":
        "Jazdy, ktoré ešte treba vychystať. Vedúci dá jazdu skladníkovi menom — aj rozbehnutú, rozpracované objednávky idú s ňou — alebo ju vráti do zásobníka.",
    "Runs are assigned by the supervisor (push): a picker sees only the runs given to him. A run nobody worked on {n} min is marked stale and stays with its picker until you give it to someone else.":
        "Jazdy prideľuje vedúci (push): skladník vidí len jazdy dané jemu. Jazda, na ktorej nikto {n} min nepracoval, sa označí ako opustená a ostane jej skladníkovi, kým ju nedáš inému.",
    "Pickers take runs themselves (pull). A run nobody worked on {n} min goes back to the pool by itself.":
        "Skladníci si berú jazdy sami (pull). Jazda, na ktorej nikto {n} min nepracoval, sa sama vráti do zásobníka.",
    "stale":
        "opustená",
    "waits for the merge":
        "čaká na spojenie",
    "Picker of run {id}":
        "Skladník jazdy {id}",
    "— picker —":
        "— skladník —",
    "Give":
        "Daj",
    "Back to the pool":
        "Späť do zásobníka",
    "No run is waiting or being picked.":
        "Žiadna jazda nečaká ani sa nevychystáva.",
    # review v19 #287: web Counts and Count differences
    "cycle count":
        "cyklická inventúra",
    "ad hoc count":
        "mimoriadna inventúra",
    "count after a shortage":
        "inventúra po chýbaní",
    "recount":
        "prepočítanie",
    "count during picking":
        "inventúra pri vychystávaní",
    "being counted":
        "počíta sa",
    "closed":
        "uzavretá",
    "cancelled":
        "zrušená",
    "in progress":
        "rozpracovaná",
    "confirmed — sent to ERP":
        "potvrdená — odoslaná do ERP",
    "The count round is created — counters see it on the scanner.":
        "Kolo inventúry je vytvorené — inventurista ho vidí na skeneri.",
    "The recount list is created.":
        "Zoznam na prepočítanie je vytvorený.",
    "The batch is created — check it, give categories and confirm it.":
        "Dávka je vytvorená — skontroluj ju, priraď kategórie a potvrď ju.",
    "Categories are saved.":
        "Kategórie sú uložené.",
    "The batch is confirmed and goes to the ERP.":
        "Dávka je potvrdená a ide do ERP.",
    "The batch is cancelled — its differences go into the next batch.":
        "Dávka je zrušená — jej rozdiely pôjdu do ďalšej dávky.",
    "At most {n} places in one round.":
        "Najviac {n} miest v jednom kole.",
    "Unknown places: {codes}":
        "Neznáme miesta: {codes}",
    "Counts":
        "Inventúra",
    "Count differences":
        "Rozdiely inventúry",
    "Count rounds of the warehouse. A round from the office or the daily recount list goes to the counters' scanners; a difference corrects the stock at once and waits for a batch to the ERP (Differences).":
        "Kolá inventúry skladu. Kolo z kancelárie alebo denný zoznam na prepočítanie ide na skenery inventuristov; rozdiel hneď opraví zásobu a čaká na dávku do ERP (Rozdiely inventúry).",
    "New count round":
        "Nové kolo inventúry",
    "Places (codes separated by a space, comma or new line)":
        "Miesta (kódy oddelené medzerou, čiarkou alebo novým riadkom)",
    "Create the round":
        "Vytvoriť kolo",
    "Recount of suspicious places":
        "Prepočítanie podozrivých miest",
    "The places with the highest suspicion from everyday work (Not found, shortage, Later), the rest of the daily capacity the longest uncounted places. Places being counted are skipped.":
        "Miesta s najvyšším podozrením z bežnej práce (Nenašiel som, chýbanie, Neskôr), zvyšok dennej kapacity miesta najdlhšie nepočítané. Miesta, ktoré sa práve počítajú, sa vynechajú.",
    "Make today's recount list":
        "Vytvoriť dnešný zoznam na prepočítanie",
    "Round":
        "Kolo",
    "No count round yet.":
        "Zatiaľ žiadne kolo inventúry.",
    "A count difference corrects the stock in the warehouse at once. To the ERP it never goes by itself: create a batch, check it, give the lines a category and confirm it — only then one message goes to the ERP. A cancelled batch gives its differences back to the next one.":
        "Rozdiel inventúry hneď opraví zásobu v sklade. Do ERP nikdy nejde sám: vytvor dávku, skontroluj ju, priraď riadkom kategóriu a potvrď ju — až potom ide do ERP jedna správa. Zrušená dávka vráti svoje rozdiely do ďalšej.",
    "Expected":
        "Očakávané",
    "Counted":
        "Napočítané",
    "Difference":
        "Rozdiel",
    "Batch {id} for {erp} — in progress":
        "Dávka {id} pre {erp} — rozpracovaná",
    "The batch has no line.":
        "Dávka nemá žiadny riadok.",
    "Save categories":
        "Uložiť kategórie",
    "Reason of cancelling":
        "Dôvod zrušenia",
    "Cancel the batch":
        "Zrušiť dávku",
    "Differences not in a batch ({n})":
        "Rozdiely mimo dávky ({n})",
    "ERP":
        "ERP",
    "Create a batch":
        "Vytvoriť dávku",
    "Only the first {n} are shown.":
        "Zobrazených je len prvých {n}.",
    "Every count difference is in a batch.":
        "Každý rozdiel inventúry je v dávke.",
    "Batches":
        "Dávky",
    "Batch":
        "Dávka",
    "No batch yet.":
        "Zatiaľ žiadna dávka.",
    # review v19 #287: replans, held stock, users, carts and ramps (M4)
    "The goods are held — they are not picked until released.":
        "Tovar je pozdržaný — nevychystáva sa, kým ho neuvoľníš.",
    "The goods are released — orders missing them get them.":
        "Tovar je uvoľnený — dostanú ho objednávky, ktorým chýba.",
    "The hold code is saved.":
        "Dôvod pozdržania je uložený.",
    "Unknown place {code}":
        "Neznáme miesto {code}",
    "on a cart":
        "na vozíku",
    "on a ramp":
        "na rampe",
    "on the receipt location":
        "na mieste príjmu",
    "Shortage found by a count":
        "Manko z inventúry",
    "Goods reserved for another order":
        "Tovar rezervovaný pre inú objednávku",
    "Not found on the place":
        "Nenájdené na mieste",
    "Tag moved elsewhere":
        "Štítok presunutý inam",
    "Expired lot":
        "Prešlá záruka",
    "The request is processed — the order has its goods from another place, or the line is short.":
        "Požiadavka je spracovaná — objednávka má tovar z iného miesta, alebo riadku chýba tovar.",
    "Users are managed only by the role admin.":
        "Používateľov spravuje iba rola admin.",
    "Receiving":
        "Príjem",
    "Packing":
        "Balenie",
    "Supervisor":
        "Vedúci",
    "Office":
        "Kancelária",
    "Administrator":
        "Správca",
    "The user is saved.":
        "Používateľ je uložený.",
    "The PIN is set — the user is signed out of all devices.":
        "PIN je nastavený — používateľ je odhlásený zo všetkých zariadení.",
    "Users":
        "Používatelia",
    "A PIN has {n} to 32 digits":
        "PIN má {n} až 32 číslic",
    "Held stock":
        "Pozdržaný tovar",
    "Replans":
        "Preplánovania",
    "Carts and ramps":
        "Vozíky a rampy",
    "Goods held for a complaint, a quality check or damage stay on their place and are not picked. Released goods on a shelf go at once to orders missing them.":
        "Tovar pozdržaný pre reklamáciu, kontrolu kvality alebo poškodenie ostáva na svojom mieste a nevychystáva sa. Uvoľnený tovar v regáli hneď dostanú objednávky, ktorým chýba.",
    "Only the first {n} rows are shown.":
        "Zobrazených je iba prvých {n} riadkov.",
    "Quantity to release":
        "Množstvo na uvoľnenie",
    "Nothing is held.":
        "Nič nie je pozdržané.",
    "Hold goods of a place":
        "Pozdržať tovar na mieste",
    "There is no hold code yet — add one below.":
        "Zatiaľ nie je žiadny dôvod pozdržania — pridaj ho nižšie.",
    "best before {d}":
        "spotrebovať do {d}",
    "{q} reserved for orders":
        "{q} rezervované pre objednávky",
    "Quantity to hold":
        "Množstvo na pozdržanie",
    "No free goods on {code}.":
        "Na {code} nie je voľný tovar.",
    "Hold codes":
        "Dôvody pozdržania",
    "Goods on a cart or ramp longer than {h} h":
        "Tovar na vozíku alebo rampe dlhšie ako {h} h",
    "New goods waiting longer than {h} h":
        "Nový tovar čaká dlhšie ako {h} h",
    "{qty} pcs on {place}, waiting {d}":
        "{qty} ks na {place}, čaká {d}",
    "without a place":
        "bez miesta",
    " · still takes {n}":
        " · ešte prijme {n}",
    "all":
        "všetko",
    "Warehouses":
        "Sklady",
    "every warehouse":
        "všetky sklady",
    "The person works only in the ticked warehouses.": "Osoba pracuje iba v zaškrtnutých skladoch.",
    "works elsewhere too": "pracuje aj inde",
    "Choose at least one warehouse — you do not manage every warehouse":
        "Vyberte aspoň jeden sklad — nespravujete všetky sklady",
    "This person also works in a warehouse you do not manage": "Táto osoba pracuje aj v sklade, ktorý nespravujete",
    "The person works only in the ticked warehouses; nothing ticked = every warehouse.":
        "Osoba pracuje len v zaškrtnutých skladoch; nič nezaškrtnuté = všetky sklady.",
    "{n} items":
        "{n} artiklov",
    "untouched {d}":
        "bez pohybu {d}",
    "Goods of an order that must be taken from another place: a shortage from a count, Not found, a moved tag, an expired lot. A request is normally processed within minutes; one waiting longer holds its order.":
        "Tovar objednávky, ktorý treba vziať z iného miesta: manko z inventúry, Nenájdené, presunutý štítok, prešlá záruka. Požiadavka sa bežne spracuje do pár minút; tá, ktorá čaká dlhšie, drží svoju objednávku.",
    "Only the first {n} requests are shown.":
        "Zobrazených je iba prvých {n} požiadaviek.",
    "Request":
        "Požiadavka",
    "count {id}":
        "inventúra {id}",
    "Process now":
        "Spracovať teraz",
    "No request waits.":
        "Žiadna požiadavka nečaká.",
    "No request.":
        "Žiadna požiadavka.",
    "Who may work and what. A user without the role sees nothing of it; an inactive user cannot sign in and is signed out at once.":
        "Kto smie pracovať a na čom. Používateľ bez roly z nej nič nevidí; neaktívny sa neprihlási a hneď je odhlásený.",
    "Login":
        "Prihlasovacie meno",
    "Roles":
        "Roly",
    "PIN":
        "PIN",
    "Card":
        "Karta",
    "inactive":
        "neaktívny",
    "service account":
        "servisný účet",
    "Change the user":
        "Upraviť používateľa",
    "New user":
        "Nový používateľ",
    "May work (can sign in)":
        "Smie pracovať (môže sa prihlásiť)",
    "New PIN":
        "Nový PIN",
    "{n} to 32 digits. The user is signed out of all devices and signs in with the new PIN.":
        "{n} až 32 číslic. Používateľ sa odhlási zo všetkých zariadení a prihlási sa novým PINom.",
    "Set the PIN":
        "Nastaviť PIN",
    "Goods on carts and ramps":
        "Tovar na vozíkoch a rampách",
    "Goods on their way to places: on a cart without a picking run, on a ramp or on the receipt location. A forgotten cart stops the next run. The longest untouched first.":
        "Tovar na ceste na miesta: na vozíku bez jazdy, na rampe alebo na mieste príjmu. Zabudnutý vozík zastaví ďalšiu jazdu. Najdlhšie bez pohybu ako prvé.",
    "Only the first {n} places are shown.":
        "Zobrazených je iba prvých {n} miest.",
    "Untouched":
        "Bez pohybu",
    "No goods wait on a cart or ramp.":
        "Na vozíku ani rampe nečaká žiadny tovar.",
    # review v19 T11: a lost receipt location
    "The receipt location {code} (setting receipt_location) is no longer a location of the warehouse — fix the setting":
        "Miesto príjmu {code} (nastavenie receipt_location) už nie je miestom skladu — oprav nastavenie",
    # review v19: new goods x count x receipt
    "New goods {id} are item {sku} — to take another item reject the row with the reason and record the goods again":
        "Nový tovar {id} je artikel {sku} — ak ide o iný artikel, zamietni riadok s dôvodom a zapíš tovar znova",
    "Tag {tag} of new goods {id} is already in the warehouse — reject the row with the reason or receive the goods onto a new tag":
        "Nálepka {tag} nového tovaru {id} už je v sklade — zamietni riadok s dôvodom alebo prijmi tovar na novú nálepku",
    "Stock {id} not found":
        "Zásoba {id} neexistuje",
    # AI review v19 V6-V8: office
    "Differences in batch {id} wait for a new count — cancel the batch and create a new one":
        "Rozdiely v dávke {id} čakajú na nové spočítanie — zrušte dávku a vytvorte novú",
    "Batch {id} changed since it was shown — check it again":
        "Dávka {id} sa od zobrazenia zmenila — skontrolujte ju znova",
    "SKU":
        "SKU",
    "batch-{id}":
        "davka-{id}",
    "The page is old — check the batch again and confirm it then.":
        "Stránka je stará — skontrolujte dávku znova a potom ju potvrďte.",
    "At most {max} orders in one wave — {n} are chosen. Make more waves.":
        "Vo vlne môže byť najviac {max} objednávok — vybraných je {n}. Urobte viac vĺn.",
    "{n} lines":
        "riadkov: {n}",
    "Only the first {n} items — the whole batch is in the export.":
        "Iba prvých {n} artiklov — celá dávka je v exporte.",
    "{shown} of {n} lines on this page":
        "Na tejto strane {shown} z {n} riadkov",
    "first page":
        "prvá strana",
    "next page":
        "ďalšia strana",
    "Save categories, confirm and send to the ERP":
        "Uložiť kategórie, potvrdiť a poslať do ERP",
    # B1 variant 3: putaway zones
    "{what}: a number from 0 to 9 999 999.999": "{what}: číslo od 0 do 9 999 999,999",
    "Volume from (l)": "Objem od (l)",
    "Volume to (l)": "Objem do (l)",
    "Weight from (kg)": "Hmotnosť od (kg)",
    "Weight to (kg)": "Hmotnosť do (kg)",
    "Zone {code} is not a zone of this warehouse": "Zóna {code} nie je zóna tohto skladu",
    "Area {code} is not an area of this warehouse": "Oblasť {code} nie je oblasť tohto skladu",
    "A rule sends the items to a zone or to an area — one of them": "Pravidlo posiela tovar do zóny alebo do oblasti — do jednej z nich",
    "Zone or area": "Zóna alebo oblasť",
    "Areas of the space model": "Oblasti modelu priestoru",
    "area": "oblasť",
    "Order of a rule: a whole number from 1 to 9999": "Poradie pravidla: celé číslo od 1 do 9999",
    "Category: at most 40 characters": "Kategória: najviac 40 znakov",
    "ABC class: A, B or C": "Trieda ABC: A, B alebo C",
    "A range of a rule goes from the smaller number to the larger one":
        "Rozsah pravidla ide od menšieho čísla k väčšiemu",
    "Another rule of the warehouse has the order {seq}": "Iné pravidlo skladu má poradie {seq}",
    "Putaway rule {id}": "Pravidlo zaskladnenia {id}",
    "Place of a new item": "Miesto nového artikla",
    "An item lying nowhere that no putaway rule sends to a zone: none = the worker scans a place; nearest = the empty place nearest to its goods.":
        "Artikel, ktorý nikde neleží a žiadne pravidlo zaskladnenia ho nepošle do zóny: none = skladník naskenuje miesto; nearest = prázdne miesto najbližšie k jeho tovaru.",
    "the worker scans a place": "skladník naskenuje miesto",
    "the nearest empty place": "najbližšie prázdne miesto",
    # B4: profile of a warehouse
    "Profile of the warehouse": "Profil skladu",
    "Changes only the defaults of the settings marked “from the profile”: workshop = a small store with a label on every piece, issues and loans without a document; distribution = many people, zones, ERP documents for everything leaving. A value set by hand stays. Empty = no profile.":
        "Mení iba predvolené hodnoty nastavení označených „z profilu“: workshop = malý sklad s nálepkou na každom kuse, výdaje a výpožičky bez dokladu; distribution = veľa ľudí, zóny, doklady z ERP na všetko, čo odchádza. Hodnota zadaná ručne ostáva. Prázdne = bez profilu.",
    "workshop": "dielňa (workshop)",
    "distribution": "distribučný (distribution)",
    "Batch move": "Hromadný presun",
    "Several pieces to one place on the scanner: items = tags and items (one piece or a count), tags = tags only, off = not offered.":
        "Viac kusov na jedno miesto na čítačke: items = nálepky aj artikle (jeden kus alebo počet), tags = iba nálepky, off = neponúka sa.",
    "tags and items": "nálepky aj artikle",
    "tags only": "iba nálepky",
    "off": "vypnutý",
    "Receipt location on a shelf": "Miesto príjmu na regáli",
    "The place of received goods may be a shelf place (its goods are not allocated until moved). No = only a receiving place.":
        "Miesto prijatého tovaru môže byť miesto na regáli (jeho tovar sa nealokuje, kým sa nepresunie). Nie = iba miesto príjmu (receiving).",
    "Equipment may be lent. No = no new loan; a loan made before is still returned.":
        "Vybavenie sa smie požičať. Nie = žiadna nová výpožička; skoršia výpožička sa stále vráti.",
    "keep the values in force now": "ponechať terajšie hodnoty",
    "set by hand": "zadané ručne",
    "back to the default": "zrušiť ručné zadanie",
    "from the profile": "z profilu",
    "Loans are switched off in this warehouse": "Výpožičky sú v tomto sklade vypnuté",
    "The receipt location {code} is not a receiving place — only such a place is allowed (setting receipt_location_shelf)":
        "Miesto príjmu {code} nie je druhu receiving (príjem) — povolené je iba také miesto (nastavenie receipt_location_shelf)",
    "Steps kept without network": "Kroky uložené bez siete",
    "How many steps a scanner keeps for a person while it has no network; they are sent in order when it is back. 0 = none: every step waits for the network.":
        "Koľko krokov si čítačka pre človeka uloží, kým nemá sieť; po návrate siete ich pošle v poradí. 0 = žiadne: každý krok čaká na sieť.",
    "Steps kept without network (h)": "Kroky uložené bez siete (h)",
    "A scanner takes no more steps without network once its oldest kept step is this many hours old.":
        "Čítačka bez siete neprijme ďalší krok, keď je jej najstarší uložený krok starý toľko hodín.",
    "ABC over days": "ABC za dni",
    "The ABC class of an item (putaway rules) counts its picks and issues of this many days.":
        "Trieda ABC artikla (pravidlá zaskladnenia) počíta jeho vychystania a výdaje za toľko dní.",
    "ABC split (%)": "Delenie ABC (%)",
    "A,B: class A are the items making the first A % of pick lines, B up to B %, C the rest and items not picked.":
        "A,B: triedu A majú artikle, ktoré tvoria prvých A % riadkov vychystania, B do B %, C zvyšok a nevychystávané artikle.",
    "The rule is saved.": "Pravidlo je uložené.",
    "The rule is deleted.": "Pravidlo je zmazané.",
    "Putaway zones": "Zóny zaskladnenia",
    "Which items go to which zone when they have no free place of their own: the first active rule whose every filled criterion fits the item decides, and the item gets an empty place of the zone — a new item the one nearest to the ramp. No rule fits or the zone has no free place = the suggestion as without zones.":
        "Ktoré artikle idú do ktorej zóny, keď nemajú vlastné voľné miesto: rozhodne prvé aktívne pravidlo, ktorému artikel spĺňa každé vyplnené kritérium, a artikel dostane prázdne miesto zóny — nový artikel to najbližšie k rampe. Nesedí žiadne pravidlo alebo zóna nemá voľné miesto = návrh ako bez zón.",
    "Rules": "Pravidlá",
    "any": "hocijaká",
    "The warehouse has no putaway rule — suggestions go by the places of the item and the way.":
        "Sklad nemá žiadne pravidlo zaskladnenia — návrhy idú podľa miest artikla a cesty.",
    "ABC: class A are the most picked items (settings ABC over days and ABC split); an item not picked is C. A volume or weight criterion fits only an item with that measure filled in.":
        "ABC: triedu A majú najviac vychystávané artikle (nastavenia ABC za dni a Delenie ABC); nevychystávaný artikel je C. Kritérium objemu alebo hmotnosti sedí iba na artikel s vyplneným údajom.",
    "An item lying nowhere without a fitting rule:": "Artikel, ktorý nikde neleží, bez vhodného pravidla:",
    "Save the rule": "Uložiť pravidlo",
    "Add a rule": "Pridať pravidlo",
    "Delete the rule": "Zmazať pravidlo",
    "Zones": "Zóny",
    "Places": "Miesta",
    "Empty": "Prázdne",
    "A part is a number from 0 to {max}": "Časť je číslo od 0 do {max}",
    "The zone of a place is set with the locations (import or the app).":
        "Zóna miesta sa nastavuje pri lokáciách (import alebo aplikácia).",
    # stowmesh/web/receipts.py, erp_queue.py and their templates (review v19 #2 B3.2–3)
    'Being received': 'Prijíma sa',
    'Closed': 'Uzavretá',
    'Closed and cancelled': 'Uzavreté a zrušené',
    'Confirmed by the ERP': 'Potvrdená v ERP',
    'Customer return': 'Vrátenie od zákazníka',
    'Given up': 'Vzdané',
    'Handed to the ERP': 'Odovzdaná do ERP',
    'Partly received': 'Prijatý čiastočne',
    'Purchase': 'Nákup',
    'Queue to the ERP': 'Front do ERP',
    'Receipt {id} does not exist.': 'Príjemka {id} neexistuje.',
    'Receipts': 'Príjemky',
    'Received in full': 'Prijatý celý',
    'Rejected and given up': 'Odmietnuté a vzdané',
    'Rejected by the ERP': 'Odmietnutá v ERP',
    'Resolved manually': 'Vyriešené ručne',
    'The message is back in the queue — the ERP gets it again.': 'Správa je späť vo fronte — ERP ju dostane znova.',
    'The message is resolved — it is not sent any more and the next messages of its document go.': 'Správa je vyriešená — už sa neposiela a ďalšie správy jej dokladu idú.',
    'The part is confirmed — its goods can be allocated.': 'Časť je potvrdená — jej tovar sa dá alokovať.',
    'The part is sent to the ERP again with the same part ID.': 'Časť je znova odoslaná do ERP s tým istým ID časti.',
    'The part is sent to the ERP.': 'Časť je odoslaná do ERP.',
    'The receipt is closed — its differences went to the ERP.': 'Príjemka je uzavretá — jej rozdiely išli do ERP.',
    'Transfer in': 'Prevod na sklad',
    'Waiting for the ERP': 'Čaká na ERP',
    'Waiting to be sent': 'Čaká na odoslanie',
    'With parts not confirmed by the ERP': 'S časťami nepotvrdenými v ERP',
    'A message the ERP rejected or that was given up holds the later messages of its document. Put it back into the queue when the ERP did not get it, or resolve it with a note of what was done in the ERP.': 'Správa, ktorú ERP odmietol alebo ktorá bola vzdaná, zdržiava ďalšie správy svojho dokladu. Vráťte ju do frontu, keď ju ERP nedostal, alebo ju vyriešte s poznámkou, čo sa v ERP urobilo.',
    'Back into the queue': 'Späť do frontu',
    'Booked in the ERP manually': 'Zaúčtované v ERP ručne',
    'Close the receipt': 'Uzavrieť príjemku',
    'Decide on the receipt': 'Rozhodnúť na príjemke',
    'Document number': 'Číslo dokladu',
    'Held back': 'Zdržané',
    'I confirm the differences (lines: {n}) — they go to the ERP with the closed receipt.': 'Potvrdzujem rozdiely (riadkov: {n}) — idú do ERP s uzavretou príjemkou.',
    'Its goods are not allocated until the part is confirmed.': 'Jeho tovar sa nealokuje, kým časť nie je potvrdená.',
    'Later messages of the document waiting behind this one': 'Ďalšie správy dokladu, ktoré čakajú za touto',
    'Messages to the ERP': 'Správy do ERP',
    'Messages to the ERP that did not get there': 'Správy do ERP, ktoré sa neprenesli',
    'No message.': 'Žiadna správa.',
    'No receipt.': 'Žiadna príjemka.',
    'Nothing is received yet.': 'Zatiaľ nič nie je prijaté.',
    'Only the first {n} messages are shown.': 'Zobrazených je len prvých {n} správ.',
    'Only the first {n} receipts are shown.': 'Zobrazených je len prvých {n} príjemiek.',
    'Part': 'Časť',
    'Parts not confirmed': 'Nepotvrdené časti',
    'Parts sent to the ERP': 'Časti odoslané do ERP',
    'Receipt {no}': 'Príjemka {no}',
    'Receipts from the ERP and receipts without a document. Goods of a part the ERP has not confirmed lie on the shelf but are not allocated until it is confirmed.': 'Príjemky z ERP a príjmy bez dokladu. Tovar časti, ktorú ERP nepotvrdil, leží v regáli, ale nealokuje sa, kým nie je potvrdená.',
    'Send again': 'Odoslať znova',
    'Send to the ERP now': 'Odoslať do ERP teraz',
    'Sent': 'Odoslané',
    'Supplier': 'Dodávateľ',
    'The ERP may have got it — check before putting it back.': 'ERP ju možno dostal — pred vrátením do frontu to overte.',
    'The receipt has no lines.': 'Príjemka nemá riadky.',
    'The receipt is booked in the ERP manually: the part is confirmed and nothing more is sent.': 'Príjem je v ERP zaúčtovaný ručne: časť sa potvrdí a nič ďalšie sa neposiela.',
    'What was done in the ERP': 'Čo sa urobilo v ERP',
    'sent {n}×': 'odoslaná {n}×',
    '{n} attempts': 'pokusy: {n}',
    '{n} rejected': 'odmietnuté: {n}',
    # stowmesh/web/devices.py, users.py (review v19 #2 B3.4)
    'Devices': 'Zariadenia',
    'Device {code} does not exist': 'Zariadenie {code} neexistuje',
    '{code} is a service account — it is changed on the server': '{code} je servisný účet — mení sa na serveri',
    'The server address starts with http:// or https://': 'Adresa servera začína http:// alebo https://',
    'Computer': 'Počítač',
    'Scale': 'Váha',
    'Scanner': 'Čítačka',
    'Service account': 'Servisný účet',
    'The device is disconnected — it signs in again only with a new connection code.': 'Zariadenie je odpojené — znova sa pripojí iba s novým kódom pripojenia.',
    'Devices are managed only by the role admin.': 'Zariadenia spravuje iba rola administrátor.',
    'A device code has 1 to 40 letters, digits, dots, dashes or underscores': 'Kód zariadenia má 1 až 40 písmen, číslic, bodiek, pomlčiek alebo podčiarkovníkov',
    'Device {code} exists already — give it a new connection code in the list': 'Zariadenie {code} už existuje — dajte mu nový kód pripojenia v zozname',
    'Unknown kind of device': 'Neznámy druh zariadenia',
    'Another user already has this card': 'Túto kartu už má iný používateľ',
    'A card code can have at most 64 characters': 'Kód karty má najviac 64 znakov',
    'The card is cancelled — it no longer signs anybody in.': 'Karta je zrušená — už nikoho neprihlási.',
    '{login} is a service account — it has no card': '{login} je servisný účet — nemá kartu',
    'Code for typing in': 'Kód na ručné zadanie',
    'Connected': 'Pripojené',
    'Connection code of {code}': 'Kód pripojenia {code}',
    'Device': 'Zariadenie',
    'Device code': 'Kód zariadenia',
    'Disconnect': 'Odpojiť',
    'Disconnect {code}? It stops working at once.': 'Odpojiť {code}? Hneď prestane fungovať.',
    'New connection code': 'Nový kód pripojenia',
    'New device': 'Nové zariadenie',
    'No device yet.': 'Zatiaľ žiadne zariadenie.',
    'Register and show the code': 'Zaregistrovať a ukázať kód',
    'Scan the QR in the app on the scanner (Connect). It is shown only now — after leaving this page only a new code helps.': 'Naskenujte QR v aplikácii na čítačke (Pripojiť). Ukáže sa iba teraz — po odchode zo stránky pomôže už len nový kód.',
    'Scanners and other devices that may connect to the server. A new device or a new connection code is shown once as a QR: scan it in the app on the scanner. Disconnecting a lost device stops its connection and its session at once.': 'Čítačky a ďalšie zariadenia, ktoré sa smú pripojiť k serveru. Nové zariadenie alebo nový kód pripojenia sa ukáže raz ako QR: naskenujte ho v aplikácii na čítačke. Odpojenie strateného zariadenia hneď ukončí jeho pripojenie aj prihlásenie.',
    'Server address for the scanners': 'Adresa servera pre čítačky',
    'Works on it': 'Pracuje na ňom',
    'Waiting steps': 'Čakajúce kroky',
    'Work done without the network that the server does not have yet. It is sent once the device is back on the network and the person who did it is signed in on it.': 'Práca urobená bez siete, ktorú server ešte nemá. Odošle sa, keď bude zariadenie znova v sieti a prihlási sa na ňom ten, kto ju urobil.',
    '{n} steps wait on {code} and will not reach the server until it is connected again. Disconnect it?': 'Na zariadení {code} čaká {n} krokov a na server sa nedostanú, kým ho znova nepripojíte. Odpojiť ho?',
    'since': 'od',
    'A personal card is scanned at sign-in instead of typing the login; the PIN stays. Scan or type the code of the card, or leave it empty for a new code to print. A new card replaces the old one.': 'Osobná karta sa pri prihlásení naskenuje namiesto písania mena; PIN ostáva. Naskenujte alebo napíšte kód karty, alebo pole nechajte prázdne pre nový kód na vytlačenie. Nová karta nahradí starú.',
    'Cancel the card': 'Zrušiť kartu',
    'Code of the card': 'Kód karty',
    'Set the card': 'Nastaviť kartu',
    'The card is set:': 'Karta je nastavená:',
    # B3.4: the warehouses of a person
    'Warehouse {id} does not exist': 'Sklad {id} neexistuje',
    'You do not work in this warehouse': 'V tomto sklade nepracujete',
    'You do not work in this warehouse.': 'V tomto sklade nepracujete.',
    # B1 variant 4: the capacity of a place
    'Capacity: quantity': 'Kapacita: množstvo',
    'Capacity: volume (l)': 'Kapacita: objem (l)',
    'Capacity: weight (kg)': 'Kapacita: hmotnosť (kg)',
    '{what}: a number above 0, at most {top}': '{what}: číslo väčšie ako 0, najviac {top}',
    'Only a shelf place has a capacity': 'Kapacitu má iba miesto v regáli',
    "The suggested place of a move skips this place when the goods do not fit — the quantity of all items together, the volume and the weight by the items' data. An empty field = no limit; an item without a volume or weight is not limited by it.":
        'Návrh miesta pri presune toto miesto vynechá, keď sa tovar nezmestí — množstvo všetkých artiklov spolu, objem a hmotnosť podľa údajov artiklov. Prázdne pole = bez obmedzenia; artikel bez objemu alebo hmotnosti ním obmedzený nie je.',
    # review v20: refused steps (Z104), a receipt opened again, the ERP adapter, devices
    'A connection code of {code} was issued meanwhile and stays valid. If no scanner scanned it, press New connection code once more.':
        'Pripojovací kód pre {code} bol medzitým vydaný a platí ďalej. Ak ho žiadna čítačka nenaskenovala, stlač Nový pripojovací kód ešte raz.',
    'All refused steps':
        'Všetky odmietnuté kroky',
    'Closed by mistake? Why':
        'Uzavretý omylom? Dôvod',
    'Correction of a receipt':
        'Oprava príjmu',
    'ERP adapter stopped (h)':
        'Zastavený adaptér ERP (h)',
    'Goods not on a receipt':
        'Tovar mimo príjemky',
    'Goods of an open receipt go to the ERP this many minutes after the first scan of the part; once the ERP confirms them, they can be allocated. 0 = only by hand and when the receipt is closed.':
        'Tovar z otvorenej príjemky odíde do ERP toľko minút po prvom skene časti; keď ho ERP potvrdí, dá sa prideliť objednávkam. 0 = iba ručne a pri uzavretí príjmu.',
    'Goods':
        'Tovar',
    'How it was put right':
        'Ako sa to napravilo',
    'Move of a tag':
        'Presun nálepky',
    'No step.':
        'Žiadny krok.',
    'Not through':
        'Neprešlo',
    'Only the newest {n} steps are shown.':
        'Zobrazených je iba najnovších {n} krokov.',
    'Open the receipt again':
        'Znovu otvoriť príjem',
    'Open the receipt again? The ERP has not taken it yet; it gets the new closing.':
        'Znovu otvoriť príjem? ERP ho ešte neprevzalo, dostane až nové uzavretie.',
    'Part of a receipt to the ERP (min)':
        'Časť príjmu do ERP (min)',
    'Pick on a cart':
        'Vychystanie na vozík',
    'Pick taken back':
        'Vrátené vychystanie',
    'Pick':
        'Vychystanie',
    'Place counted':
        'Miesto spočítané',
    'Receipt {doc} was received without a document — receive the rest with a new one':
        'Príjem {doc} bol bez dokladu — zvyšok prijmi novým príjmom',
    'Refused step':
        'Odmietnutý krok',
    'Scanned':
        'Naskenované',
    'Separated by commas: erp = a message to the ERP rejected or given up, short = a picked line short, new_goods = new goods waiting longer than the limit below, refused = work on a scanner that did not get through (page Not through).':
        'Oddelené čiarkou: erp = správa do ERP odmietnutá alebo vzdaná, short = vychystaný riadok s mankom, new_goods = nový tovar čaká dlhšie ako limit nižšie, refused = práca na čítačke, ktorá neprešla (stránka Neprešlo).',
    'Settle':
        'Vybaviť',
    'Settled':
        'Vybavené',
    'Sign {name} out of the web?':
        'Odhlásiť {name} z webu?',
    'Signed in to the office web now':
        'Práve prihlásení na webe kancelárie',
    'Sorting into parcels':
        'Triedenie do balíkov',
    'Step':
        'Krok',
    'Steps of the scanners not written, sent long after the scan (page Not through)':
        'Nezapísané kroky čítačiek poslané dlho po skene (stránka Neprešlo)',
    'The ERP adapter does not take messages':
        'Adaptér ERP nepreberá správy',
    'The ERP adapter does not run':
        'Adaptér ERP nebeží',
    'last heard from {t}; no documents come from the ERP and none go to it':
        'naposledy sa ozval {t}; doklady z ERP neprichádzajú a do ERP neodchádzajú',
    'The ERP already took the closed receipt {doc} — the rest needs a new document from the ERP':
        'ERP už prevzalo uzavretý príjem {doc} — zvyšok potrebuje nový doklad z ERP',
    'The office already settled this step — it is not written again':
        'Kancelária tento krok už vybavila — znova sa nezapíše',
    'The receipt is open again — receive the rest and close it.':
        'Príjem je znovu otvorený — prijmi zvyšok a uzavri ho.',
    'The scanner sent the step again meanwhile and it is written':
        'Čítačka krok medzitým poslala znova a je zapísaný',
    'The step is settled — it is not written even when the scanner sends it again.':
        'Krok je vybavený — nezapíše sa, ani keď ho čítačka pošle znova.',
    'Waiting for the office':
        'Čaká na kanceláriu',
    'Why it was refused':
        'Prečo bol odmietnutý',
    'With erp above: an e-mail once a day while messages wait this many hours and the ERP adapter does not take them.':
        'S erp vyššie: e-mail raz denne, kým správy čakajú toľko hodín a adaptér ERP ich nepreberá.',
    'Work done on a scanner without the network that the server refused when it came. The goods may lie elsewhere than the stock says: check the place, put it right and settle the step with a note.':
        'Práca na čítačke bez siete, ktorú server odmietol, keď prišla. Tovar môže ležať inde, než hovorí evidencia: skontroluj miesto, naprav to a krok vybav s poznámkou.',
    'Work on a scanner that did not get through':
        'Práca na čítačke, ktorá neprešla',
    'Write how the step was settled':
        'Napíš, ako sa krok vybavil',
    'Write why the receipt is opened again':
        'Napíš, prečo sa príjem znovu otvára',
    'sent again and written':
        'poslaný znova a zapísaný',
    'sent':
        'poslané',
    '{n} messages wait, the oldest since {t}':
        'Čaká {n} správ, najstaršia od {t}',
    'Dropped on the scanner {t} — it will not be written':
        'Zahodený na čítačke {t} — už sa nezapíše',
    'The office settled it before the drop: {note} ({name})':
        'Kancelária ho vybavila ešte pred zahodením: {note} ({name})',
    'Written later for the same goods:':
        'Neskôr zapísané pre ten istý tovar:',
    'and {n} more':
        'a ešte {n}',
    'The step was dropped on the scanner — it is not written':
        'Krok bol na čítačke zahodený — nezapíše sa',
    'The scanner got no answer to this step':
        'Čítačka na tento krok nedostala odpoveď',
    'The command does not exist':
        'Príkaz neexistuje',
    'Not everything conversion {id} wrote on {code} lies there: written {qty}, there {here}, elsewhere: {places}. Move it back, or put the stock right with a count.':
        'Na mieste {code} neleží všetko, čo tam konverzia {id} zapísala: zapísané {qty}, na mieste {here}, inde: {places}. Presuň tovar späť alebo stav oprav inventúrou.',
    'The person does not work in this warehouse':
        'Táto osoba v tomto sklade nepracuje',
    'The last person on {code} works in a warehouse you do not manage':
        'Na zariadení {code} naposledy pracoval človek zo skladu, ktorý nespravuješ',
    'The ERP has the messages but does not process them for more than a day':
        'ERP správy má, ale viac ako deň ich nespracovalo',
    'a refused step waits here':
        'čaká tu odmietnutý krok',
    'Steps of the scanners the server refused wait at these places: {places}. The goods may lie elsewhere — settle them on the page Not through first.':
        'Na týchto miestach čakajú kroky čítačiek, ktoré server odmietol: {places}. Tovar môže ležať inde — najprv ich vybav na stránke Neprešlo.',
    'The step was done with other goods than its record says now (the database was restored from a backup?) — check where the goods are and do it again':
        'Krok bol urobený s iným tovarom, než hovorí jeho záznam teraz (databáza bola obnovená zo zálohy?) — over, kde tovar je, a urob krok znova',
    'The server works with another database now — sign in again':
        'Server teraz pracuje s inou databázou — prihlás sa znova',
    'Documents of the ERP that do not get into the warehouse':
        'Doklady z ERP, ktoré sa nedostanú do skladu',
    '{n} documents wait, the oldest since {t}':
        'čaká {n} dokladov, najstarší od {t}',
    'Nothing came of this receipt. Closed, it goes back to the ERP with nothing received; what comes later needs a new document.':
        'Z tejto príjemky nič neprišlo. Uzavretím sa vráti do ERP s nulovým príjmom; na to, čo príde neskôr, treba nový doklad.',
    'The goods are back on the place.':
        'Tovar je späť na mieste.',
    'Write the quantity.':
        'Napíš množstvo.',
    'Order from ERP {erp} — the warehouse cancels it':
        'Objednávka z ERP {erp} — ruší ju sklad',
    'Back to the place':
        'Späť na miesto',
    'Message {id} is another one now — the database was restored from a backup':
        'Správa {id} je teraz iná — databáza bola obnovená zo zálohy',
}
