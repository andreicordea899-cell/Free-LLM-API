# ATLAS: Market Data Engine (faza 2)

Cum intră datele de piață în ATLAS, cum sunt validate și cum sunt raportate aplicației.

> **Stare actuală:** nu există nicio conexiune la un furnizor autorizat de date CME. Adaptorul Databento este scris, dar **neverificat** (nu există abonament). Singurele surse folosite efectiv:
> - simulatorul, etichetat SIMULAT peste tot;
> - fișierele CSV, etichetate ISTORIC.
>
> Niciuna nu poate produce semnale: poarta de date cere date LIVE.

## 1. Fluxul datelor

```
furnizor (WebSocket / SDK / fișier)
   │  ProviderEvent  (timp UTC obligatoriu, simbolul furnizorului, preț/mărime/bid/ask, seq)
   ▼
Normalizer        → contract executabil (ESZ6), zi de tranzacționare Globex, sesiune; respinge
   │                simboluri continue/necunoscute, contracte expirate, tranzacții în afara sesiunii
   ▼
StreamValidator   → duplicat, gol de secvență, ordine greșită, preț invalid / în afara tick-ului,
   │                salt de preț, mărime anormală, cotație inversată, timestamp din viitor, întârziere
   ▼  (acceptat cu etichete)            (respins → eveniment de calitate, NU se înlocuiește nimic)
CandleBuilder     → bare 1m doar din tranzacții acceptate; minutele fără tranzacții nu au bară;
   │                bara cu gol de date are has_gaps = true; o tranzacție întârziată nu rescrie bara
   ▼
MarketDataWriter  → market_events_raw, market_ticks, market_quotes, market_book_updates,
   │                market_bars, data_quality_events (buffer; supraviețuiește căderii bazei de date)
   ▼
FeedMonitor       → stare per instrument (conexiune, prospețime, latență p50/p95, contoare, ultima problemă)
   │
   ├─ Redis (atlas:feed:{ROOT}, TTL 120 s) → citit de orice proces API
   └─ Hub WebSocket: evenimente "feed" (stare) și "market" (preț), canale abonabile din aplicație
```

Codul se află în `backend/atlas/marketdata/`:

| Fișier | Rol |
|---|---|
| `models.py` | Modelul unificat: `ProviderEvent`, `MarketEvent`, `QualityEvent`, `Bar`, `DataKind` (live/delayed/historical/simulated) |
| `provider.py` | Interfața `MarketDataProvider`, capabilități, erori recuperabile vs. de configurare |
| `symbols.py` | Maparea simbolurilor (ESZ6, ESZ26, ESZ2026) și detectarea referințelor continue (ES.c.0, ES.v.0, @ES, ES1!, ES.FUT) |
| `normalize.py`, `validation.py` | Normalizare și validare (secțiunile 3 și 4) |
| `candles.py`, `continuous.py` | Bare, agregare pe timeframe-uri, serii continue |
| `feed.py` | Monitorizarea fluxului, vederea pentru API, poarta de date `assess()` |
| `pipeline.py` | Bucla în timp real: reconectare cu backoff, heartbeat, detectare flux blocat, recuperarea golurilor din istoric, schimbarea contractului la roll |
| `repository.py` | Scriere în bază, cu buffer și reîncercare |
| `worker.py` | Procesul `python -m atlas.marketdata.worker` (serviciul `marketdata` din docker compose) |
| `ingest.py` | CLI: import fișier, import istoric de la furnizor, serii continue, sesiuni, reconciliere contracte |
| `providers/` | `simulator.py`, `file.py`, `databento.py`, `registry.py` |

## 2. Regula de bază: ce tip de date este

Fiecare tick, cotație, bară, eveniment WebSocket și răspuns API poartă `data_kind`:

| Tip | Sursă | Utilizabil pentru semnale |
|---|---|---|
| `live` | furnizor autorizat în timp real | doar dacă fluxul e sănătos și nu a existat un gol nerecuperat în ultimul minut |
| `delayed` | flux întârziat declarat de furnizor | nu |
| `historical` | import de fișier sau istoric de la furnizor | nu |
| `simulated` | simulatorul ATLAS | **niciodată** |

Fiecare rând din bază își păstrează tipul (coloana `data_kind` / `quality`), iar API-ul refuză să amestece furnizori diferiți în aceeași serie de bare. Un fișier CSV nu poate fi declarat `live` (adaptorul de fișiere refuză). Aplicația Android afișează sub fiecare preț care nu e live o frază de avertizare, de exemplu „SIMULAT — nu sunt date reale de piață”. Un flux căzut nu mai arată eticheta tipului de date, ci starea lui reală.

**Poarta de date** (`feed.assess`, câmpul `usable_for_signals` din API) este singura cale prin care fazele 3+ vor putea genera semnale. Condițiile sunt:
- datele sunt LIVE;
- starea fluxului e `ok`;
- nu există niciun gol nerecuperat în ultimele 60 s.

## 3. Normalizare

- **Timp:** totul în UTC. Un timestamp fără fus orar este respins, nu interpretat. Se păstrează și `ts_event` (timpul bursei/furnizorului) și `ts_recv` (când l-am primit). Latența este diferența dintre ele.
- **Zi de tranzacționare:** ziua Globex. Sesiunea care începe la 18:00 ET aparține zilei următoare; sărbătorile sunt sărite. Ziua e stocată pe fiecare tick și pe fiecare bară.
- **Preț:** `Decimal`, verificat pe grila de tick a instrumentului (ES/NQ 0.25, GC 0.10). Nu se rotunjește nimic în tăcere. Un preț în afara grilei e respins (`off_tick`).
- **Contract:** simbolul furnizorului devine contractul executabil (`ESZ6`), verificat față de rădăcinile abonate. Dacă furnizorul trimite un simbol continuu, evenimentul e respins (`continuous_not_executable`).
- **Sesiune:** fiecare eveniment primește sesiunea (RTH/ETH). O tranzacție în timpul pauzei zilnice sau cu piața închisă e respinsă. O cotație e păstrată, dar etichetată `outside_session` (cotațiile pre-deschidere sunt normale).

## 4. Validare și calitatea datelor

Fiecare problemă devine un rând în `data_quality_events`, tabel append-only (UPDATE și DELETE sunt interzise prin trigger). Problemele sunt și numărate în starea fluxului.

| Problemă | Detectare | Ce se întâmplă |
|---|---|---|
| Duplicat | același număr de secvență, sau același conținut când furnizorul nu are secvență | respins |
| Tick-uri lipsă | salt în secvența per contract (comună tranzacțiilor și cotațiilor) | acceptat cu `sequence_gap`; golul e urmărit și cerut din istoricul furnizorului (`gap_backfilled` / `gap_unrecovered`) |
| Ordine greșită | secvență mai mică decât ultima văzută | acceptat doar dacă umple un gol cunoscut (etichetat), altfel respins |
| Preț invalid / în afara tick-ului | ≤ 0 sau în afara grilei | respins |
| Salt de preț | > 3% față de ultima tranzacție | respins; acceptat după 3 tranzacții consecutive la noul nivel (`price_level_shift`) |
| Volum anormal | tranzacție peste prag (ES 3000, NQ 1500, GC 1000 contracte); bară anormală față de mediana barelor anterioare | etichetat |
| Cotație inversată / blocată / spread mare | bid > ask / bid = ask / > 20 tick-uri | respinsă / etichetată / etichetată |
| Timestamp din viitor | `ts_event` cu > 2 s după `ts_recv` | respins |
| Date întârziate | latență > 2 s (configurabil) | etichetat; starea fluxului devine `lagging` |
| Întreruperea fluxului | nicio dată cât timp piața e deschisă, peste `ATLAS_FEED_STALE_AFTER_S` | `feed_stale`; reconectare forțată dacă durează |
| Mapare greșită | rădăcină neabonată, simbol necunoscut, contract expirat | respins (`contract_mismatch` / `unknown_symbol` / `expired_contract`) |
| Persistență | baza de date indisponibilă / buffer plin | datele rămân în buffer și se scriu la revenire; la depășire se aruncă întâi evenimentele brute, cu eveniment critic |

O validare „secvență per contract” presupune că furnizorul numerotează fiecare contract separat (simulator, fișiere). La Databento, secvența e pe canal (mai multe simboluri), deci se detectează doar duplicatele, nu golurile (`SequenceScope.FEED`).

## 5. Contracte CME, calendar, sesiuni

**Specificații** (`domain/instruments.py`): tick-ul, valoarea tick-ului, multiplicatorul și lunile listate pentru NQ, ES și GC.

**Expirare și roll** (calculate):
- **ES/NQ:**
  - ultima zi de tranzacționare = a treia vineri din lună;
  - roll cu 8 zile înainte.
- **GC:**
  - ultima zi de tranzacționare = a 3-a ultimă zi lucrătoare a lunii;
  - first notice = ultima zi lucrătoare a lunii anterioare;
  - roll cu 2 zile lucrătoare înainte de first notice.

**Reconciliere:**
- `ingest reconcile --symbols ESZ6,...` compară datele calculate cu definițiile furnizorului (expirare, tick).
- Valorile furnizorului se salvează pe contract, iar diferențele devin evenimente `contract_metadata_mismatch`.
- `GET /market/{root}/calendar` arată rezultatul.

**Calendar și sesiuni:**
- **Globex:** duminică 18:00 ET – vineri 17:00 ET, cu pauza zilnică 17:00–18:00 ET.
- **RTH:** equity 09:30–16:00 ET; metale 08:20–13:30 ET.
- **ETH:** restul timpului de tranzacționare.
- **Sărbători:**
  - închise complet: Anul Nou, Vinerea Mare, Crăciunul;
  - cu sesiune scurtă (oprire la 13:00 ET): MLK, Presidents, Memorial, Juneteenth, Independence, Labor, Thanksgiving.
- **Închidere anticipată:** vinerea de după Thanksgiving (equity 13:15 ET, metale 13:45 ET).
- **Ora de vară (DST):** calculată prin `America/New_York`. Deschiderea de duminică e la 22:00 UTC vara și la 23:00 UTC iarna (testat pe 8 martie și 1 noiembrie 2026).

**Calendarul oficial câștigă.** Un administrator înregistrează un anunț CME prin `POST /market/calendar/overrides` (sursă `cme_official`/`provider`/`admin`, cu referința documentului). Înregistrarea înlocuiește ziua calculată, iar diferența față de calendarul calculat rămâne vizibilă. Tabelul `trading_sessions` păstrează orarul generat pentru fiecare zi (worker-ul îl regenerează pentru −7…+60 de zile).

**Ce NU este verificat față de CME:**
- Ora exactă a închiderii anticipate din vinerea de după Thanksgiving: 13:15 ET pentru equity provine dintr-o sursă terță, iar CME publica 12:45 CT în 2015.
- Orarul din Ajunul Crăciunului 2026: nu a fost găsit.
- Calendarul oficial de sărbători CME confirmă doar zilele: Thanksgiving 26–28 nov 2026 și Crăciun 24–26 dec ([cmegroup.com/tools-information/holiday-calendar.html](https://www.cmegroup.com/tools-information/holiday-calendar.html)).

Aceste ore trebuie confirmate din anunțurile CME și introduse ca overrides.

**Serii continue:** construite din barele contractelor individuale, `back_adjusted` sau `unadjusted`, cu punctul de roll din calendar.
- Ajustarea = închiderea noului contract − închiderea vechiului contract la ultima bară a vechiului.
- În baza de date, o bară continuă are `contract_symbol = ''` și `source_contract` obligatoriu.
- Un semnal nu poate referi un simbol continuu: o constrângere DB acceptă doar simboluri de forma `ESZ6`.

## 6. Furnizori de date CME: cercetare

Prețurile de mai jos sunt cele găsite în sursele publice citate (decembrie 2026). Se pot schimba; verifică-le înainte de a semna.

### Taxa bursei (CME Group), pentru orice furnizor

- **Top of book non-profesional:**
  - $1.60 / lună per piață (DCM) conform listelor din iunie 2026 și ianuarie 2027;
  - $1.55 în ianuarie 2026.
  - Surse: [iunie 2026](https://www.cmegroup.com/market-data/files/june-2026-market-data-fee-list.pdf), [ianuarie 2027](https://www.cmegroup.com/market-data/files/january-2027-market-data-fee-list.pdf).
- **Pachetul non-pro pentru toate bursele CME Group:** $4.65 (ianuarie 2026) / $4.80 (ianuarie 2027).
- **ES și NQ sunt pe CME, GC pe COMEX:** două DCM-uri, adică aproximativ **$3.20 / lună** pentru top of book non-pro la toate trei.
- **Adâncimea pieței (depth / market by order):** are taxe separate, necercetate aici.
- **Definiția „non-profesional” se schimbă:** [anunțul CME din 1 decembrie 2026](https://www.cmegroup.com/market-data/files/market-data-license-agreement-updates-december-1-2026.pdf). Statutul profesional / non-profesional trebuie declarat corect.
- **Redistribuire:** ATLAS afișează datele doar utilizatorilor proprii. Afișarea către terți (alți utilizatori ai aplicației) poate necesita licență de distribuitor. Nu a fost evaluat juridic.

### Comparație

| Furnizor | API | Cost găsit | Potrivire pentru ATLAS |
|---|---|---|---|
| **Databento** | Python SDK, live și istoric, format DBN, dataset `GLBX.MDP3` (toate CME/CBOT/NYMEX/COMEX), simbologie `raw_symbol` / `parent` / `continuous` (`ES.c.0`) | plan Standard **$179 / lună** pentru live CME (prețul pe consum pentru live CME a fost oprit în aprilie 2025); istoric de la $0.50 / GB; taxele de licență CME se adaugă | **recomandat**: același furnizor pentru istoric și live, Python nativ. Adaptorul există. [prețuri](https://databento.com/blog/introducing-new-cme-pricing-plans), [GC pe GLBX.MDP3](https://databento.com/datasets/GLBX.MDP3/futures/GC), [timeseries.get_range](https://databento.com/docs/api-reference-historical/timeseries/timeseries-get-range), [simbologie](https://databento.com/docs/standards-and-conventions/symbology) |
| **Rithmic** | R\|Protocol API (WebSocket + protobuf), R\|API+ (C++/.NET), R\|Diamond (latență mică) | prin broker; Ironbeam listează **$25 / lună + $0.10 / contract** pentru API | bun pentru live și execuție (faza 10), prin broker. Fără adaptor încă. [rithmic.com/apis](https://rithmic.com/apis), [Ironbeam](https://www.ironbeam.com/rithmic-api-futures-trading/), [Optimus](https://optimusfutures.com/Rithmic-API.php) |
| **CQG** | WEB API, FIX, CMS API | preț negăsit | posibil, prin broker. [Cannon Trading](https://www.CannonTrading.com/software/futures-trading-api) |
| Date revândute de brokeri | depinde de platformă | StoneX **$2.00**, AMP **$4.00** pentru date CME non-pro ([StoneX](https://futures.stonex.com/market-data-pricing), [AMP](https://www.ampfutures.com/trading-info/platform-data-fees/)) | doar împreună cu API-ul platformei brokerului |
| dxFeed, Interactive Brokers, Tradovate | — | necercetate în această fază | — |

**Recomandare:** Databento pentru date (istoric pentru backtest în faza 9, live pentru semnale), apoi un broker cu API pentru execuție în faza 10. Costul minim estimat pentru live: **$179 + ~$3.20 / lună**, plus TVA și eventuale taxe de distribuție. Decizia și contractele îi aparțin proprietarului proiectului.

## 7. Adaptorul Databento: ce face și cum se verifică

**Ce face** (`providers/databento.py`, scris după documentația publică; databento.com nu a fost accesibil din mediul de dezvoltare):
- **live:** `databento.Live(key)`, abonare `trades` și `mbp-1` cu `stype_in="raw_symbol"` pe contractele executabile (front + următorul), iterare asincronă;
- **traducere:** `TradeMsg` și `MBP1Msg` → `ProviderEvent`, cu prețurile convertite din scala 1e-9 (cu `UNDEF_PRICE` ca absent) și partea agresorului (`B` cumpărare, `A` vânzare);
- **istoric:** `Historical().timeseries.get_range`, rulat pe un thread separat; folosit pentru recuperarea golurilor și pentru `ingest provider`;
- **definiții:** `definition` → expirare și tick, pentru reconciliere.

Testele acoperă doar traducerea înregistrărilor, cu obiecte false construite după structura documentată. **Nicio conexiune reală nu a fost făcută.**

**Verificare după obținerea abonamentului** (în ordine, oprește-te la prima eroare):

```bash
cd atlas/backend
.venv/bin/pip install -e ".[databento]"
export ATLAS_MARKET_DATA_PROVIDER=databento ATLAS_DATABENTO_API_KEY=...   # doar pe server
# 1. definiții și reconciliere (diferențele apar în /market/ES/calendar)
.venv/bin/python -m atlas.marketdata.ingest reconcile --symbols ESH7,NQH7,GCG7
# 2. istoric scurt: verifică numărul de tranzacții, prețurile și orele față de o platformă de tranzacționare
.venv/bin/python -m atlas.marketdata.ingest provider --symbols ESH7 \
    --start 2026-12-14T14:30:00+00:00 --end 2026-12-14T14:35:00+00:00
# 3. live, cu piața deschisă: GET /api/v1/market/status trebuie să arate data_kind=live, health=ok,
#    latență plauzibilă și prețuri egale cu cele de pe platforma brokerului
.venv/bin/python -m atlas.marketdata.worker
```

Abia după acești pași se poate schimba `KNOWN["databento"]` din `providers/registry.py` în `verified: True`.

## 8. API și WebSocket

Toate rutele cer autentificare (`Authorization: Bearer`).

| Rută | Ce întoarce |
|---|---|
| `GET /api/v1/market/status` | starea agregată (`live`/`delayed`/`stale`/`historical`/`simulated`/`disconnected`/`not_configured`), furnizorul și vederea fiecărui instrument |
| `GET /api/v1/market/{root}/status` | un instrument: contract, sesiune, preț, bid/ask, latență, prospețime, contoare, `usable_for_signals` + motive |
| `GET /api/v1/market/providers` | adaptoarele existente și cât au fost verificate |
| `GET /api/v1/market/{root}/bars` | bare `timeframe` (1s…1d), `series` (contract / continuous_*), `contract`, `provider`, `start`/`end` (cu fus orar). Timeframe-urile mari sunt agregate din cel mai fin timeframe stocat. Furnizorii nu se amestecă (eroare 422 dacă există mai mulți și nu e ales unul). |
| `GET /api/v1/market/{root}/ticks` | ultimele tranzacții / cotații validate, pentru contractul executabil curent (implicit) |
| `GET /api/v1/market/quality` | jurnalul de calitate, cu filtre și contoare |
| `GET /api/v1/market/{root}/sessions` | zilele de tranzacționare cu segmentele lor (UTC) și sursa |
| `GET /api/v1/market/{root}/calendar` | zilele speciale calculate, overrides oficiale, diferențe, reconcilierea contractelor |
| `POST/DELETE /api/v1/market/calendar/overrides` | admin; auditat |

**WebSocket** `/api/v1/ws`:
- canal `feed`: aceeași structură ca `/market/{root}/status`, la schimbarea stării și periodic (5 s);
- canal `market`: preț și bid/ask ale contractului afișat, limitat în frecvență.

## 9. Rulare

```bash
# simulator (dezvoltare): procese separate, legate prin Redis
ATLAS_MARKET_DATA_PROVIDER=simulated python -m atlas.marketdata.worker
# sau totul într-un proces (doar dezvoltare):
ATLAS_MARKET_DATA_PROVIDER=simulated ATLAS_MARKET_DATA_IN_PROCESS=true uvicorn --factory atlas.main:app_factory

# import de fișier CSV (coloane: ts_event,symbol,kind,price,size,aggressor,bid,ask,bid_size,ask_size,seq,ts_recv)
python -m atlas.marketdata.ingest file --path export.csv
python -m atlas.marketdata.ingest continuous --root ES --timeframe 1m --provider file
python -m atlas.marketdata.ingest sessions --start 2026-12-01 --end 2027-01-31
```

Cu docker compose, serviciul `marketdata` pornește automat. Cu `ATLAS_MARKET_DATA_PROVIDER=none` se oprește imediat. La o eroare de configurare (de ex. cheie lipsă) rămâne pornit și publică starea „error”, ca aplicația să arate motivul. La oprire iese cu codul 2.
