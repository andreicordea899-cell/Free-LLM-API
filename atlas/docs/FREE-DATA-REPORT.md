# ATLAS: integrarea datelor gratuite (raport de livrare)

Data: 11 decembrie 2026. Comparația furnizorilor, licențele și sursele sunt în [`PROVIDERS.md`](PROVIDERS.md).

## Concluzie

| Tip | Stare | Dovadă |
|---|---|---|
| **LIVE** | **neverificat.** Nu există o sursă live CME gratuită și autorizată. Nu a fost activat niciun abonament. | `proof/provider-probe-2026-12-11.json` |
| **DELAYED** | **neverificat.** IBKR (gratuit) cere TWS / IB Gateway logat pe calculatorul tău. Massive Starter e plătit. | idem (`ibkr: unreachable`, `delayed.massive.com`: blocat de rețea) |
| **HISTORICAL** | **verificat, conexiune reală**: Massive Futures Basic ($0), bare de 1 minut pentru ESH7 / NQH7 / GCG7, vechi de ~8 ore | idem (`massive: verified_data`) + `proof/e2e-ibkr-massive-market-status-2026-12-11.json` |

Nicio dată întârziată, istorică sau simulată nu e etichetată LIVE, iar niciuna nu poate produce semnale (`usable_for_signals: false`). Nu s-a folosit scraping și nu s-a plătit nimic.

## Ce s-a construit

**Adaptoare noi** (`backend/atlas/marketdata/providers/`), toate pe interfața existentă din faza 2:

- **`massive.py`:**
  - planul `basic` face polling REST pe barele de 1 minut, cu eticheta HISTORICAL;
  - `starter` / `developer` folosesc WebSocket întârziat, cu eticheta DELAYED (600 s);
  - `advanced` folosește WebSocket live, cu eticheta LIVE.
  - Doar contractele față (front) sunt cerute; barele nu sunt transformate în tranzacții.
  - Cheie greșită → eroare de configurare, fără reîncercare. Limită de rată → reîncercare cu backoff.
- **`ibkr.py`** (ib_async, prin TWS / Gateway-ul utilizatorului):
  - eticheta vine din `marketDataType` raportat de IBKR (1/2 = live, 3/4 = delayed);
  - datele întârziate dau doar cotații; datele live dau și tranzacții tick-by-tick;
  - când IBKR schimbă tipul de date, adaptorul se reconectează și reetichetează;
  - erorile de permisiune sunt erori de configurare.
- **`tradovate.py`:**
  - autentificare, reînnoirea tokenului, protocolul WebSocket (heartbeat, autorizare, cotații);
  - **refuză pornirea** până când operatorul confirmă licența CME (`ATLAS_TRADOVATE_MD_LICENSED=true`).

**Arhitectura cu mai multe surse** (`sources.py`, `multi.py`, `worker.py`):
- `ATLAS_MARKET_DATA_PROVIDERS=ibkr,massive` pornește câte un pipeline complet (faza 2) pentru fiecare sursă.
- Prioritate per instrument: **live > delayed > historical**.
- Câmpul `fallback` și motivul lui sunt vizibile în API și în aplicație.
- Fiecare schimbare de sursă e înregistrată (`source_switched`).
- Prețurile surselor inactive nu ajung la aplicație.
- Revenirea la sursa mai bună e automată.
- Simulatorul nu poate fi combinat cu date reale și e refuzat în producție.

**Pipeline (păstrat, extins):**
- evenimente `BAR` validate pe grila de tick, coerența OHLC și volum;
- prag de întârziere dependent de tip;
- prospețimea surselor istorice se măsoară după heartbeat, iar vârsta datelor apare separat (`data_age_s`).

**Proba reală** (`python -m atlas.marketdata.probe`):
- face cereri reale către fiecare furnizor;
- compară contractele furnizorului cu calendarul ATLAS;
- scrie dovada JSON.

**API / Android:**
- `/market/status` arată `active_source`, `effective_kind`, `fallback` și lista surselor.
- `/market/providers` are `verified` per plan, doar cu dovadă în `docs/proof/`.
- Aplicația afișează avertismentul de fallback, vârsta datelor, închiderea ultimei bare și sursele.
- Aplicația ignoră prețurile de la sursele inactive.

## Contracte, timp, tick, sesiuni

- **Verificat pe datele reale Massive:**
  - ESH7 / NQH7: ultima zi 2027-03-19, tick 0.25, XCME;
  - GCG7: ultima zi 2027-02-24, tick 0.1, XCEC;
  - toate trei identice cu calendarul ATLAS.
- **Barele reale** au trecut validarea pe grila de tick (0 respinse din 360). Ultima bară e la 21:59 UTC, adică înainte de pauza zilnică CME 22:00–23:00 UTC.
- **Pentru IBKR și Tradovate**, contractul cerut e cel din calendarul ATLAS, nu al furnizorului. Prețurile din afara grilei sunt respinse, nu rotunjite.

## Teste

| Suită | Rezultat |
|---|---|
| Backend, toate (Postgres 16 + Redis reale) | **249 passed** |
| din care noi | `test_adapters.py` 23, `test_multi_source.py` 4, `test_sources.py` 13, plus 2 în `test_market_api.py` și 1 în `test_pipeline_db.py` |
| Ruff (lint + format) | fără erori |
| Android unit tests | **24/24** (2 noi, pe JSON real capturat din backend) |
| Android lint | 0 erori (21 de avertismente, existente) |
| Build Android | `assembleDebug` și `assembleRelease` OK |

**Ce verifică testele noi:**
- traducerea mesajelor fiecărui furnizor;
- autentificarea și erorile;
- reconectarea;
- reetichetarea IBKR;
- fallback live → delayed și revenirea;
- blocarea prețurilor surselor inactive;
- izolarea simulatorului;
- persistarea barelor reale-format în baza de date.

Testele folosesc servere WebSocket locale, `httpx.MockTransport` și un client IB fals. **Nu sunt dovezi de conexiune reală.** Dovezile reale sunt doar în `docs/proof/`.

## Defecte găsite și reparate în timpul lucrului

1. O sursă istorică apărea „stale” după 30 s, deși proba reușea. Acum prospețimea se măsoară după heartbeat, iar pragul e per sursă.
2. Interogarea de contracte Massive întorcea rânduri duplicate (endpoint point-in-time). Am adăugat parametrul `date`.
3. Fallback-ul nu era semnalat când sursa mai bună era moartă cu tip necunoscut. Reparat, cu test de regresie.
4. Pornirea era înregistrată ca schimbare de sursă. Reparat.
5. `httpx` era doar dependență de dezvoltare, deși adaptoarele îl folosesc la rulare. Mutat în dependențele de bază (plus `websockets`). Am adăugat extra-ul `ibkr`.

## Limitări rămase

- **LIVE și DELAYED nu sunt verificate.** ATLAS nu poate produce semnale până nu există o sursă live autorizată.
- **IBKR** nu poate fi testat în containerul de dezvoltare, pentru că cere TWS / Gateway cu login interactiv și 2FA.
- **Massive WebSocket** (`delayed.massive.com`, `socket.massive.com`) e blocat de rețeaua mediului de dezvoltare, iar planurile respective sunt plătite.
- **Planul gratuit Massive** are limita de 5 cereri/minut. Polling-ul de 60 s pentru 3 instrumente o respectă, dar proba și worker-ul nu trebuie rulate simultan cu aceeași cheie.
- **`/market/{root}/bars`** are fereastra implicită terminată acum. Pentru barele Massive Basic (vechi de 8 ore) trimite `start`.
- **Redistribuirea:** dacă aplicația va avea și alți utilizatori, e nevoie de licență de distribuitor CME. Nu a fost evaluat juridic.
- **TimescaleDB, GitHub Actions și aplicația Android pe un telefon real** rămân neverificate (vezi rapoartele anterioare).

## Rulare

```bash
cd atlas/backend
pip install -e '.[ibkr]'
# probă reală
ATLAS_JWT_SECRET=... ATLAS_MASSIVE_API_KEY=... python -m atlas.marketdata.probe --providers massive,ibkr
# worker cu două surse (IBKR întârziat dacă TWS rulează, altfel fallback istoric Massive)
ATLAS_MARKET_DATA_PROVIDERS=ibkr,massive ATLAS_MASSIVE_API_KEY=... python -m atlas.marketdata.worker
```

Pașii completi pentru IBKR și Massive plătit: `PROVIDERS.md` §6.
