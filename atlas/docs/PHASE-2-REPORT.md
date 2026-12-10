# ATLAS: raport faza 2 (Market Data Engine și validarea datelor)

Data: 10 decembrie 2026. Branch: `claude/best-futures-signals-bot-6ynzt1`.

## Concluzie

Arhitectura de date de piață este implementată și testată de la un capăt la altul cu simulatorul și cu fișiere, inclusiv procese separate legate prin Redis și Postgres. **Criteriul „integrare în timp real cu un furnizor autorizat” NU este îndeplinit:** nu există abonament la un furnizor de date CME. Adaptorul Databento este scris, dar nu a fost conectat niciodată. Toate celelalte criterii sunt îndeplinite (tabelul de mai jos).

Nu s-a început faza 3. Nu există strategii și nici semnale.

## 1. Fișiere

56 de fișiere față de commit-ul de audit `61e66f7`: 34 noi, 22 modificate.

**Backend nou: `atlas/backend/atlas/marketdata/`**

| Fișiere | Conținut |
|---|---|
| `models.py`, `provider.py`, `symbols.py` | Model unificat, interfața furnizorilor, maparea simbolurilor |
| `normalize.py`, `validation.py` | Normalizare și validare |
| `candles.py`, `continuous.py` | Bare și serii continue |
| `feed.py`, `pipeline.py`, `repository.py` | Monitorizare, bucla în timp real, persistență |
| `worker.py`, `ingest.py` | Procesul worker și CLI-ul |
| `providers/simulator.py`, `providers/file.py`, `providers/databento.py`, `providers/registry.py` | Adaptoarele de furnizori |

**Alte fișiere backend noi:**
- `services/market_calendar.py`, `services/market_status.py`;
- `api/routes/market.py`;
- `migrations/versions/0003_market_data.py`.

**Teste noi:**
- `tests/marketdata/` (5 fișiere);
- `tests/test_market_api.py`;
- `tests/data/es_nq_sample.csv` + `tests/data/README.md` (set de date reproductibil, cu defecte cunoscute).

**Backend modificat:**
- `domain/calendar.py`: overrides oficiale;
- `domain/instruments.py`: închideri anticipate, orarul pe zile;
- `core/config.py`: setări noi;
- `db/models.py`;
- `main.py`: registry pentru starea fluxului, pipeline în proces (opțional), router;
- `api/routes/ws.py`: canalul `feed`;
- `api/routes/system.py`, `services/system.py`: starea reală a datelor;
- `pyproject.toml`: extra opțional `databento`;
- `Dockerfile`: `ATLAS_EXTRAS`;
- `tests/conftest.py`;
- `tests/test_db_integrity.py`.

**Android modificat:**
- `data/ApiModels.kt`, `data/AtlasApi.kt`, `data/StatusModel.kt`;
- `MainViewModel.kt`;
- `ui/Labels.kt`, `ui/screens/Screens.kt`;
- `res/values*/strings.xml`.

**Android nou:** `test/.../MarketModelTest.kt`.

**Infrastructură și documentație:**
- `docker-compose.yml`: serviciul `marketdata`;
- `.env.example`;
- `docs/MARKET-DATA.md` (nou);
- acest raport;
- `README.md`, `docs/ARCHITECTURE.md`.

## 2. Arhitectură

Descrierea completă este în [MARKET-DATA.md](MARKET-DATA.md). Pe scurt, fluxul este:
1. furnizor;
2. normalizare: UTC, contract executabil, zi Globex, sesiune;
3. validare;
4. bare 1m, doar din tranzacții acceptate;
5. persistență cu buffer;
6. monitorizarea fluxului;
7. Redis + WebSocket;
8. API și Android.

Principii impuse în cod:
- **Nimic nu se inventează.** Minutele fără tranzacții nu au bară, golurile se marchează (`has_gaps`) și se cer din istoricul furnizorului, iar ce nu se recuperează rămâne raportat (`gap_unrecovered`).
- **Tipul datelor se păstrează peste tot.** LIVE/DELAYED/HISTORICAL/SIMULATED apare pe fiecare tick, bară, răspuns API și eveniment WebSocket. Aplicația pune un avertisment sub orice preț care nu e live.
- **Poarta de date.** `usable_for_signals` e adevărat doar pentru date LIVE, un flux `ok` și niciun gol nerecuperat în ultimul minut. Simulatorul nu trece niciodată.
- **Seriile continue nu sunt executabile.** În bază, `contract_symbol = ''` și `source_contract` sunt obligatorii, iar `signals` acceptă doar simboluri de forma `ESZ6`.
- **Calendarul oficial câștigă** în fața celui calculat; diferențele rămân vizibile.

## 3. Starea integrării cu furnizorii

| Furnizor | Stare | Ce s-a verificat |
|---|---|---|
| `simulated` | funcțional | end-to-end: worker separat → Redis → API → WebSocket; etichetat SIMULAT; injecție de defecte (duplicate, goluri, reordonare, prețuri greșite, deconectare, blocare) |
| `file` (CSV) | funcțional | import → bază → bare → API, cu numere exacte pe setul de test |
| `databento` | **implementat, NEVERIFICAT** | doar traducerea înregistrărilor (TradeMsg/MBP1Msg) cu obiecte false și raportarea erorii de configurare. **Nicio conexiune reală.** databento.com nu a fost accesibil din mediul de dezvoltare, iar SDK-ul nu e instalat aici. |
| Rithmic, CQG | neimplementate | cercetare documentată în MARKET-DATA.md §6 |

Costul minim estimat pentru live: Databento Standard $179 / lună + taxa CME non-pro pentru top of book, ~$1.60 / lună per bursă (ES/NQ pe CME, GC pe COMEX). Detalii și surse: MARKET-DATA.md §6.

## 4. Baza de date (migrația 0003)

**Tabele noi:**

| Tabel | Conținut |
|---|---|
| `market_events_raw` | evenimentele brute de la furnizor (payload JSON + acceptat/respins) |
| `market_ticks` | tranzacții validate (unic pe furnizor/contract/timp/seq/preț/mărime; preț > 0, mărime > 0) |
| `market_quotes` | top of book validat (constrângere: bid ≤ ask) |
| `market_book_updates` | depth, când există |
| `data_quality_events` | jurnalul de calitate, append-only prin trigger |
| `trading_sessions` | orarul pe zile: tip, deschidere, închidere, segmente, sursă |
| `calendar_overrides` | calendarul oficial: sursa `cme_official`/`provider`/`admin` și referința documentului |

**Tabele modificate:**
- `market_bars`: `trading_date`, `trade_count`, `has_gaps`, `complete`, `source_contract` + constrângerea `ck_bar_source_contract`;
- `contracts`: valorile furnizorului și reconcilierea;
- `signals`: constrângerea `ck_signal_executable_symbol`.

**Specific TimescaleDB:**
- Hypertables pentru tabelele de evenimente, create doar dacă extensia `timescaledb` e instalată.
- Toți indecșii unici includ coloana de timp, cum cere TimescaleDB.
- **Netestat pe TimescaleDB** (doar Postgres 16 simplu); CI-ul folosește imaginea Timescale.

**Verificat:** migrarea în sus, în jos până la bază și din nou în sus, pe Postgres 16.

**Test din faza 1 modificat (intenționat):** `test_continuous_series_cannot_carry_a_contract` trimite acum `source_contract`, pentru că migrația 0003 îl cere la barele continue. Am adăugat și cazul respins.

## 5. Teste automate (rulate efectiv)

**Backend:** 195 de teste, toate trecute, pe Postgres 16 și Redis 7 reale (`195 passed in 29.86s`). Lint `ruff` fără erori.

| Fișier | Teste | Acoperă |
|---|---|---|
| `marketdata/test_normalize_validate.py` | 38 | mapare simboluri, referințe continue, normalizare, duplicate, goluri, reordonare, off-tick, salturi de preț și confirmarea noului nivel, volum anormal, cotații inversate/blocate, timestamp din viitor, întârziere, regresii |
| `marketdata/test_candles_continuous.py` | 12 | bare din tranzacții, goluri marcate, tranzacție târzie care nu rescrie, agregare, bare zilnice pe zi Globex, volum anormal fără look-ahead, serii continue back-adjusted/unadjusted |
| `marketdata/test_sessions_calendar.py` | 25 | DST (martie/noiembrie), RTH/ETH, pauza zilnică, weekend, sărbători, închidere anticipată, overrides, roll ES/NQ/GC |
| `marketdata/test_providers.py` | 17 | simulator și defecte, erori de format CSV, traducerea Databento, monitorul nu amestecă prețuri între contracte |
| `marketdata/test_pipeline_db.py` | 12 | import fișier cap-coadă (numere exacte), simulator în buclă, deconectare + recuperarea golurilor din istoric, flux blocat → stale → reconectare, eroare de configurare, cădere a bazei de date fără pierderi, buffer plin raportat, registry Redis cu expirare, sesiuni + overrides, serii continue din bază, semnal cu simbol continuu respins, CLI |
| `test_market_api.py` | 8 | autentificare, stare fără furnizor / fără worker, bare (1m și 5m agregat), tick-uri, calitate, refuzul de a amesteca furnizori, sesiuni, calendar și overrides (drepturi, 409, audit), simulator în proces prin WebSocket, precedența stării agregate |
| teste faza 1 + audit | 83 | neschimbate, cu excepția testului de la §4 |

Fără bază de date: 137 trec, 58 sunt sărite (cer Postgres).

**Android:** 22 de teste unitare, toate trecute (5 noi în `MarketModelTest`, pe JSON copiat din răspunsuri reale ale backend-ului). Lint: 0 erori; 21 de avertismente, toate despre versiuni de dependențe mai noi.

**End-to-end manual (procese reale):**
- uvicorn + `python -m atlas.marketdata.worker` (simulator) + Redis + Postgres, plus un client WebSocket real;
- rezultat: stare `simulated` pe NQ/ES/GC, prețuri și bid/ask din același contract, bare 1m în bază, evenimente `feed` și `market` pe WebSocket;
- după oprirea worker-ului, API-ul a raportat `not_running` în ~12 s, iar starea agregată `disconnected`;
- Databento fără SDK/cheie: eroare în log, stare `error` publicată, cod de ieșire 2.

### Defecte găsite de testele fazei 2 și reparate

1. Un eveniment respins pentru conținut (ex. preț în afara tick-ului) era raportat și ca „lipsă” la evenimentul următor. Acum secvența se consumă la sosire.
2. Secvența era urmărită separat pe tranzacții și cotații, deși sursele numerotează pe contract. Rezulta un val de goluri false, iar recuperarea nu reușea niciodată.
3. Modelul ORM declara `calendar_overrides.kind` ca text, deși în bază e enum. Adăugarea unui override dădea eroarea 500.
4. Un override duplicat dădea 500; acum dă 409.
5. Starea per instrument amesteca prețuri din contracte diferite: ultimul preț din ESH7, bid/ask din ESZ6.
6. Tick-urile fără parametrul `contract` amestecau contractele. Acum implicit e contractul executabil curent.
7. Starea agregată arăta „simulated” cu worker-ul oprit. Acum deconectarea are prioritate.
8. Worker-ul cu configurație greșită ieșea cu codul 0, fără log de eroare. Acum loghează eroarea, publică starea „error” și iese cu codul 2.
9. `ingest --help` cădea fără variabile de mediu.
10. Android: un flux căzut putea afișa eticheta „LIVE” (în roșu). Acum arată starea reală.
11. Setul de date de test avea un total greșit în descriere (6 în loc de 7 evenimente acceptate). Descrierea a fost corectată după verificarea manuală a fiecărui rând.

## 6. Build

| Ce | Rezultat |
|---|---|
| Android `testDebugUnitTest`, `lintDebug`, `assembleDebug`, `assembleRelease` | reușit (APK debug 17 MB, release nesemnat 1.3 MB) |
| Backend import/pornire (uvicorn) și migrări | reușit |
| Imagine Docker / `docker compose` | **nerulat în această fază.** Dockerfile-ul a primit un `ARG` opțional; compose are un serviciu nou. |
| GitHub Actions | nerulat (Actions nu au fost activate pe repo) |

## 7. Limitări rămase

1. **Fără furnizor autorizat:** nu există date live reale, iar adaptorul Databento este neverificat. Pașii de verificare sunt în MARKET-DATA.md §7.
2. **TimescaleDB:** hypertables și indecșii unici nu au fost testați pe Timescale, doar pe Postgres.
3. **Calendar:**
   - orele închiderii anticipate (vinerea de după Thanksgiving) nu sunt confirmate dintr-o sursă CME curentă;
   - orarul din Ajunul Crăciunului 2026 nu e cunoscut;
   - trebuie introduse ca overrides din anunțurile CME.
4. **Secvențe la Databento:** se detectează doar duplicatele. Golurile nu, pentru că secvența e pe canal; detectarea lor ar cere logica de recuperare MDP3 a furnizorului.
5. **Depth / order book:** schema și adaptorul există (opțional), dar nu au fost testate cu date reale. Simulatorul nu generează depth.
6. **Tick-by-tick la 1 secundă:** barele pot fi construite la `1s`, dar sunt stocate implicit la `1m`.
7. **Recuperarea golurilor:** se recuperează doar tranzacțiile; cotațiile pierdute rămân pierdute (raportat).
8. **Ecranele Android:** nu au fost văzute pe un telefon sau emulator. Mediul nu are emulator; există doar build, lint și teste unitare.
9. **Licențiere:** afișarea datelor CME către mai mulți utilizatori poate cere licență de distribuitor. Nu a fost evaluat juridic.
10. **Cifrele de cost:** sunt cele publice găsite, nu oferte.

## 8. Rulare (faza 2)

```bash
cd atlas/backend
.venv/bin/alembic upgrade head
# API
.venv/bin/uvicorn --factory atlas.main:app_factory --host 0.0.0.0 --port 8000
# worker de date (alt terminal); simulator = date generate, etichetate SIMULAT
ATLAS_MARKET_DATA_PROVIDER=simulated .venv/bin/python -m atlas.marketdata.worker
# verificare
curl -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/v1/market/status
```

Cu Docker: setează `ATLAS_MARKET_DATA_PROVIDER` în `.env`, apoi `docker compose up -d --build`. Serviciul `marketdata` pornește singur.

În aplicația Android, starea datelor apare în:
- **Piețe** (card per instrument);
- **Analiză NQ/ES/GC**;
- **Stare conexiuni** (toate fluxurile);
- **Panoul principal** (etichetă per instrument).

## Criterii de acceptare (din cerința fazei 2)

| Criteriu | Stare |
|---|---|
| Arhitectura de date implementată | ✅ |
| NQ, ES, GC mapate corect | ✅ testat (inclusiv simboluri cu 1/2/4 cifre ale anului, continue respinse) |
| Metadatele contractelor validate | 🟡 calculate și testate; reconcilierea cu furnizorul e implementată, dar neexecutată cu un furnizor real |
| Ingestia istorică funcționează | ✅ din fișiere; 🟡 din furnizor (cod scris, neverificat) |
| Adaptoare în timp real implementate | ✅ simulator; 🟡 Databento implementat, neverificat |
| Monitorizarea calității datelor | ✅ |
| Calculul sesiunilor testat | ✅ (DST, sărbători, închideri anticipate) |
| Integrare API și WebSocket | ✅ testat și end-to-end |
| Android afișează starea conexiunii la piață | ✅ build + teste unitare; ❌ nevăzut pe dispozitiv |
| Teste automate trec | ✅ 195 backend + 22 Android |
| Documentație completă | ✅ |
| Integrare în timp real verificată cu un furnizor autorizat | ❌ nu există abonament |

**Faza 2 nu poate fi declarată complet încheiată** până nu există o conexiune verificată la un furnizor autorizat. Restul fazei este gata. Decizia de a trece la faza 3 fără acest pas îi aparține proprietarului proiectului. Strategiile pot fi dezvoltate și testate pe date istorice, dar nu pot produce semnale fără date live.
