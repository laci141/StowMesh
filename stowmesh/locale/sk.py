"""Slovak translations of the server's messages (English template -> Slovak template with the same {fields})."""
MESSAGES = {
    # stowmesh/api/errors.py
    "The request body cannot be read: it must be JSON in UTF-8 nested at most {depth} levels":
        "Telo požiadavky sa nedá prečítať: musí byť JSON v UTF-8 vnorený najviac {depth} úrovní",
    "The data is nested deeper than {depth} levels": "Údaje sú vnorené hlbšie ako {depth} úrovní",
    "The server is overloaded, try again in a moment": "Server je preťažený, skúste znova o chvíľu",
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
    "{code} is a cart — goods go there only by collecting a run": "{code} je vozík — tovar naň ide iba zberom jazdy",
    "The text contains a NUL character": "Text obsahuje znak NUL",
    "The text contains an invalid character (a lone half of a UTF-16 pair)":
        "Text obsahuje neplatný znak (osamotená polovica páru UTF-16)",
    "{code} is not a tag code": "{code} nie je kód nálepky",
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
    "The warehouse already knows code {code}: {sku} {name} — receive it in Receiving without a document":
        "Kód {code} už sklad pozná: {sku} {name} — prijmi ho v Príjme bez dokladu",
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
    "Task {id} is {status}": "Úloha {id} je {status}",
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
}
