# ATLAS FUTURES AI: arhitectură

Documentul descrie arhitectura țintă și ce există deja. Fiecare modul are responsabilități, intrări, ieșiri și faza în care este livrat. Legendă pentru coloana „Stare”: ✅ implementat și testat, 🟡 fundație existentă, ⏳ planificat.

## Principii (din specificație, nenegociabile)

- **Exact 6 strategii:** Trend Following, Mean Reversion, Breakout, Liquidity & Order Flow, Statistical Momentum, Macro & Intermarket. Wyckoff, SMC, ML, Fourier, Wavelet, VWAP, Volume Profile etc. sunt **module analitice de suport**, nu strategii.
- Toate strategiile raportează unui singur **Global Decision Engine**. Nicio strategie nu execută singură.
- **Nu există un Risk Engine separat.** Protecțiile tehnice (cantitate maximă, SL obligatoriu, tick valid, marjă, slippage, idempotență, emergency stop, reconciliere) sunt integrate în **Execution Engine**.
- Decizia finală este exact una dintre **LONG**, **SHORT**, **NO TRADE**. NO TRADE este un rezultat valid.
- Modul implicit este **SIGNAL ONLY**. Execuția cere configurare explicită de administrator plus confirmare per tranzacție.
- Datele simulate, întârziate sau calculate sunt **etichetate**. Ele nu pot fi prezentate ca live, iar baza de date impune asta prin constrângeri.
- Seriile continue servesc doar analizei. Execuția folosește întotdeauna un **contract listat** (ex. `NQH7`).

## Componente fizice

```
┌───────────────────────┐  HTTPS / WSS  ┌──────────────────────────────────────────────┐
│ Android (Kotlin,      │ ────────────▶ │ FastAPI (atlas-backend)                      │
│ Jetpack Compose)      │ ◀──────────── │  REST /api/v1/*  ·  WebSocket /api/v1/ws     │
└───────────────────────┘   JWT Bearer  │  ├─ domain/ (instrumente, calendar CME)      │
         ▲  FCM (faza 7)                │  ├─ services/ (audit, sistem, pub/sub, ...)  │
         │                              │  └─ engines/ (fazele 2–10)                   │
         │                              └───────┬──────────────────────┬───────────────┘
         │                                      │                      │
         │                     PostgreSQL 16 + TimescaleDB     Redis 7 (pub/sub,
         │                     (market_bars = hypertable)      rate-limit, cache)
         │                                      │
         └──── Firebase Cloud Messaging ◀───────┘  (Notification Engine, faza 7)
Furnizor date CME (adaptor) ──▶ Market Data Engine        Broker (adaptor) ◀── Execution Engine
```

## Module

| # | Modul | Responsabilitate | Intrări → ieșiri | Fază | Stare |
|---|---|---|---|---|---|
| 1 | Market Data Engine | Feed-uri real-time și istorice prin interfața `MarketDataProvider`; sesiuni, contracte, roll, reconectare, latență | provider → `market_bars`, tick-uri, evenimente | 2 | 🟡 implementat (`atlas/marketdata`): simulator, fișiere, adaptor Databento **neverificat**; fără furnizor autorizat conectat. Vezi [MARKET-DATA.md](MARKET-DATA.md) |
| 2 | Data Validation & Normalization | Duplicat, lipsă, timestamp, OHLC consistent, calitate (live/delayed/historical/simulated) | bare brute → bare validate + etichetă de calitate | 2 | ✅ normalizare + validare + jurnal de calitate append-only; poarta de date `usable_for_signals` |
| 3 | Market Structure Intelligence | HH/HL, BOS/CHoCH, zone de lichiditate | bare → `ModuleOutput` | 4 | ⏳ |
| 4 | Macro Intelligence Engine | Fed, rate, inflație, ocupare, creștere: mediu favorabil/neutru/nefavorabil per instrument | serii macro → context macro | 6 | ⏳ |
| 5 | Global News Intelligence | Ingestie din surse verificate, deduplicare, relevanță, sentiment, prospețime | știri → evenimente clasificate | 6 | ⏳ |
| 6 | Economic Surprise & Expectations | Valoare reală vs. consens vs. anterior vs. revizuiri; FOMC/CPI/PCE/NFP | calendar → avertismente de eveniment | 6 | ⏳ |
| 7 | Technical Analysis Engine | Indicatori cauzali (fără look-ahead) | bare → serii de indicatori | 3 | ✅ `atlas/analysis`: EMA/ATR/ADX/RSI/Bollinger/VWAP/regresie/pivoturi, statistici (variance ratio, Fisher, OU, Hurst), profil de volum; teste de cauzalitate |
| 8 | Volume & Order Flow Intelligence | Delta, CVD, absorbție, imbalance, Volume Profile, POC/VAH/VAL | tick-uri/bid-ask → structură de flux | 4 | ⏳ |
| 9 | Quantitative Analysis Engine | Regim, volatilitate, corelații, distribuții | serii → statistici | 4 | ⏳ |
| 10 | AI Prediction & Validation | Modele ML **doar ca validare**, cu calibrare explicită | caracteristici → scor (necalibrat implicit) | 4 | ⏳ |
| 11 | Six Strategy Engines | Cele 6 strategii, fiecare cu direcție, forță, dovezi, invalidare | module → `StrategyOutput` | 3 | 🟡 cele 6 implementate (`atlas/strategies`), jurnal append-only, API, ecran Android; rulate doar pe date ISTORICE (cercetare), parametri nevalidați. Vezi [STRATEGIES.md](STRATEGIES.md) |
| 12 | Global Decision Engine | Combină cele 6 strategii plus contextul, cu ponderi configurabile și validate istoric; dezacordul rămâne vizibil | `StrategyOutput`×6 + context → LONG/SHORT/NO TRADE | 5 | ⏳ |
| 13 | Signal Generation Engine | Semnal complet (Partea IX), deduplicare, expirare, statusuri, revizii imuabile | decizie → `signals` + `signal_events` | 7 | 🟡 schema completă + imutabilitate impusă în DB |
| 14 | Execution Engine (cu protecții) | SIGNAL ONLY / CONFIRM & EXECUTE; protecții tehnice integrate; adaptor broker | semnal + confirmare → ordin → reconciliere | 10 | 🟡 mod de tranzacționare, emergency stop, audit |
| 15 | Backtesting & Simulation | OHLCV/tick, comisioane, slippage, roll, walk-forward, Monte Carlo, paper trading | istoric → rezultate reproductibile | 9 | ⏳ |
| 16 | Performance Analytics | PF, expectancy, DD, Sharpe/Sortino, MAE/MFE, defalcări | tranzacții → metrici | 9 | ⏳ |
| 17 | Notification Engine | FCM push, WebSocket, deduplicare | evenimente → notificări | 7 | 🟡 hub WebSocket + Redis pub/sub; canale `feed` și `market` |
| 18 | Android Application | 15 ecrane, autentificare, status sincer | API → UI | 1→8 | 🟡 fundație + 9 ecrane funcționale (inclusiv Grafice și Cele 6 strategii); starea datelor de piață (LIVE/ÎNTÂRZIAT/ISTORIC/SIMULAT) pe Piețe, NQ/ES/GC, Stare conexiuni |

### Contract standard pentru modulele analitice (fazele 3–4)

Fiecare modul analitic și fiecare strategie produce aceeași structură (spec. Partea VI):

```json
{
  "module": "market_structure",
  "instrument": "NQ",
  "direction": "bullish | bearish | neutral",
  "strength": 0.78,
  "confidence_calibrated": false,
  "timestamp": "ISO-8601",
  "evidence": [],
  "invalidation": []
}
```

`strength` este un scor, **nu o probabilitate**. O probabilitate apare într-un semnal numai dacă `probability_calibrated = true`. Baza de date respinge o probabilitate necalibrată (`ck_signal_probability_only_if_calibrated`).

## Modelul de date (faza 1, `migrations/versions/0001_initial.py`)

| Tabel | Rol | Garanții impuse de DB |
|---|---|---|
| `users` | conturi; roluri `admin` / `trader` / `viewer` | email unic; parolă Argon2 |
| `instruments` | NQ, ES, GC: tick, valoare tick, multiplicator, luni listate | valori > 0 |
| `contracts` | contracte executabile: expirare, first notice, roll, sursa datelor | roll ≤ expirare; datele `provider` nu sunt suprascrise de cele `computed` |
| `market_bars` | OHLCV (hypertable TimescaleDB dacă extensia există) | OHLC consistent; o serie continuă **nu poate** avea simbol de contract și invers |
| `signals` | semnalul complet din Partea IX | nivelurile sunt **imuabile** (se poate schimba doar statusul); nu se poate șterge; date simulate ⇒ `is_simulated`; probabilitate ⇒ calibrată; expirare > creare |
| `signal_events` | istoricul statusurilor | append-only |
| `audit_log` | toate acțiunile sensibile (login, mod, emergency stop, utilizatori) | append-only |
| `system_settings` | `trading_mode` (implicit `SIGNAL_ONLY`), `emergency_stop` | — |

## Instrumente și contracte (`atlas/domain`)

- Specificațiile CME sunt în `instruments.py`:
  - **NQ:** tick 0.25 = $5, multiplicator $20;
  - **ES:** tick 0.25 = $12.50, multiplicator $50;
  - **GC:** tick 0.10 = $10, 100 oz.
- **Expirare:**
  - ES/NQ: a treia vineri a lunii de contract; dacă nu e zi lucrătoare, ziua lucrătoare anterioară.
  - GC: a treia zi lucrătoare de la sfârșitul lunii.
- **First notice (GC):** ultima zi lucrătoare a lunii precedente.
- **Roll:**
  - ES/NQ: cu 8 zile calendaristice înainte de expirare;
  - GC: cu 2 zile lucrătoare înainte de first notice.
- **Sesiuni Globex:** duminică 18:00 ET → vineri 17:00 ET, cu pauză zilnică 17:00–18:00. Sesiunea regulată (RTH) e 09:30–16:00 pentru indici și 08:20–13:30 pentru aur.
- **Sărbători:**
  - închidere completă: Anul Nou, Vinerea Mare, Crăciun;
  - sesiune scurtată, cu oprire la 13:00 ET: MLK, Presidents, Memorial, Juneteenth, 4 iulie, Labor, Thanksgiving.
- Tot ce e calculat poartă `source = "computed"`. Când există un furnizor de date, valorile oficiale (`provider`) au prioritate.

## Securitate (implementat în faza 1)

- **Autentificare:**
  - JWT HS256 cu `iss`, `exp`, `typ`;
  - access token de 15 minute, refresh token de 7 zile;
  - un tip de token nu poate fi folosit în locul celuilalt.
- **Parole:** Argon2id, minimum 12 caractere. Login-ul răspunde uniform (fără enumerare de utilizatori) și e protejat cu rate-limit.
- **Autorizare pe roluri:**
  - doar adminul schimbă modul de tranzacționare, și doar cu fraza `ENABLE CONFIRM & EXECUTE`;
  - orice trader poate activa emergency stop-ul, dar doar adminul îl poate dezactiva.
- **Rate limiting:** Redis, partajat între workeri, cu fallback în memorie.
- **Erori și antete:**
  - erori JSON uniforme, cu `request_id`;
  - antetele `X-Content-Type-Options` și `Cache-Control: no-store`.
- **Secrete:** doar din variabile de mediu. Aplicația refuză un `ATLAS_JWT_SECRET` care conține placeholderul din `.env.example`.
- **Android:**
  - token criptat AES-256-GCM cu cheie în Android Keystore, iar parola nu e salvată;
  - doar HTTPS în release; HTTP doar spre adrese locale în debug;
  - backup-ul cloud e dezactivat pentru datele de sesiune;
  - `FLAG_SECURE` în release.
- **Fără credențiale de broker în aplicația mobilă.** Ele vor sta exclusiv în backend (faza 10).

## Furnizori de date și brokeri

Faza 2: cercetarea furnizorilor, costurile și adaptoarele sunt în [MARKET-DATA.md](MARKET-DATA.md). Recomandarea pentru date este Databento; alegerea și abonamentul îi aparțin proprietarului proiectului.

Datele CME în timp real sunt licențiate: necesită un furnizor autorizat și acordurile de exchange aferente (profesional sau non-profesional). Opțiuni uzuale, toate cu cont și cost:

- **Date:** Databento, Rithmic, CQG, dxFeed.
- **Brokeri cu API:** Interactive Brokers, Tradovate, NinjaTrader, AMP + Rithmic/CQG.

ATLAS va avea interfețe interschimbabile:
- `MarketDataProvider`;
- `BrokerAdapter`;
- un simulator **clar etichetat** pentru teste.

Nimic nu va fi prezentat drept conectare reală fără credențiale reale verificate.
