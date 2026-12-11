# Cele 6 strategii ATLAS (faza 3)

> **Cercetare, nu semnale.** Strategiile sunt module analitice. Niciuna nu trimite ordine, nu are cantitate
> și nu decide singură o tranzacție. Rezultatele lor merg la motorul de decizie global (faza 5). Pe orice
> date care nu sunt LIVE, `usable_for_signals = false`, iar poarta de semnal rămâne închisă.
> Scorul `strength` (0–1) **nu este o probabilitate** (`confidence_calibrated = false` întotdeauna).

Cod: `backend/atlas/strategies/`. Indicatori și statistici: `backend/atlas/analysis/`.

## Contractul comun (`strategies/contracts.py`)

Fiecare strategie primește un `MarketSnapshot` și întoarce un `StrategyOutput`:

| Câmp | Sens |
|---|---|
| `module` | unul dintre cele 6 nume; baza de date refuză orice alt nume |
| `instrument`, `contract` | rădăcina (NQ/ES/GC) și contractul **executabil** la momentul `as_of` (nu seria continuă) |
| `status` | `ok`, `partial` (lipsesc intrări, listate în dovezi), `insufficient_data`, `data_unavailable`, `error` |
| `direction` | `bullish`, `bearish`, `neutral`; un modul neevaluat e mereu `neutral`, scor 0, fără configurație |
| `strength` | scor 0–1, **nu probabilitate** |
| `regime` | regimul văzut de strategie (de ex. `trend`, `range`, `stop_run`, `balance`) |
| `setup` | opțional: zonă de intrare, nivel de invalidare, ținte, interval, orizont. Prețuri pe grila de tick. **Nu e ordin:** fără cantitate, tip de ordin sau durată |
| `evidence` | listă `{name, value, note}`; intrările lipsă apar cu nota `data_unavailable` |
| `invalidation` | condiții în cuvinte |
| `data_kind`, `usable_for_signals` | tipul datelor; `usable_for_signals` e adevărat **doar** pe LIVE |

Reguli verificate prin teste:
- **fără look-ahead:** fiecare indicator folosește doar barele închise până la `as_of`; testele compară ieșirea pe istoricul trunchiat cu ieșirea pe istoricul complet;
- **izolare:** o strategie care aruncă o excepție devine `status = error`; celelalte rulează normal;
- **exact 6:** `STRATEGY_CLASSES` este verificat egal cu `STRATEGY_NAMES`; migrația 0004 refuză alte module;
- **fără execuție:** un test verifică faptul că pachetul `strategies` nu importă nimic din execuție, broker sau semnale.

## Datele de intrare (`services/strategy_data.py`)

- Bare de 1 minut din `market_bars` (calitatea `historical`, furnizor Massive), pe contractul front la fiecare moment.
- **Serie lipită la roll:** ultimele 4 contracte sunt ajustate prin diferență la contractul executabil de la `as_of`, folosind diferența de preț la ultimul minut comun dinaintea roll-ului. Se folosesc doar roll-uri din trecut. Fără suprapunere, istoricul se taie (nu se inventează diferența).
- Intervale construite din minute: 5m, 15m, 1h (ferestre UTC, fără a amesteca zile de tranzacționare) și 1d (închiderea zilei CME).
- Referințe pentru strategia 6: celelalte două instrumente și, opțional, ZN (randamentele Trezoreriei, **ne-tranzacționabil**, doar referință).

## Strategiile

### 1. Urmărirea trendului (`trend.py`, v1.0)
- **1h decide dacă există trend:** structură confirmată HH/HL sau LH/LL, EMA 20/50 aliniate, ADX ≥ 20 cu DI în aceeași direcție, efficiency ratio.
- **5m trebuie să confirme:** EMA aliniate și preț de partea corectă a VWAP-ului sesiunii. Altfel: NEUTRU („5m contrazice trendul de 1h”).
- **Epuizare:** preț la peste 3 ATR de EMA20 sau RSI extrem → scorul se înjumătățește și apare în dovezi.
- **Configurație:** pullback la EMA20 pe 5m; invalidare dincolo de ultimul swing confirmat (sau stop de volatilitate); ținte 1.5R și 3R.

### 2. Revenire la medie (`mean_reversion.py`, v1.0)
- Cere abatere ≥ 2 deviații standard față de VWAP **și** z-score Bollinger ≥ 2, în aceeași direcție.
- **Blocaje (NEUTRU cu motiv):** 1h în trend (ADX ≥ 20); randamente 5m persistente (variance ratio > 1 la p < 0.05); fără atracție spre medie (timp de înjumătățire Ornstein-Uhlenbeck infinit sau > 60 bare); volum anormal (z ≥ 3) cu închidere în afara intervalului recent → „posibil breakout structural”.
- **Configurație:** intrare lângă preț; invalidare dincolo de extrema abaterii; ținte VWAP, apoi partea opusă a VWAP-ului.

### 3. Breakout (`breakout.py`, v1.0)
- **Consolidare înainte:** pe ultimele 36 bare de 5m, interval ≤ 6 ATR și volatilitate contractată (ATR14/ATR100 < 0.85 sau lățimea Bollinger în primele 25 de percentile).
- **Breakout:** închidere dincolo de interval, cu true range ≥ 1.2 ATR și volum ≥ 1.5 × media.
- **Breakout eșuat** (a depășit, dar a închis înapoi în interval) → NEUTRU; inversările după stop run aparțin strategiei 4.
- **Retest** în ultimele 6 bare, care ține → ideea rămâne validă.
- **Configurație:** intrare între margine și închidere; invalidare la mijlocul intervalului; ținte 1× și 2× înălțimea intervalului.

### 4. Lichiditate și flux de ordine (`liquidity.py`, v1.0)
- **Ce pot arăta barele:** niveluri de lichiditate (maxim/minim al zilei anterioare, swing-uri confirmate), sweep (depășire și închidere înapoi, cu volum peste medie), acceptare în afara zonei de valoare a zilei anterioare (POC/VAH/VAL din profil de volum construit din bare).
- **Ce NU pot arăta și sunt raportate ca indisponibile, nu estimate:** delta, delta cumulată, absorbție, dezechilibre bid/ask, footprint, schimbări DOM. Furnizorul istoric actual nu are partea agresorului și nici carnetul de ordine, deci strategia e **mereu PARȚIAL**.
- **Decizii:** sweep la un maxim respins → bearish; la un minim → bullish. Altfel, acceptare proaspătă în afara valorii → în acea direcție. Altfel → NEUTRU (licitație echilibrată).
- Lichiditatea afișată în DOM, când va exista, nu e tratată niciodată ca lichiditate executabilă.

### 5. Momentum statistic (`momentum.py`, v1.0)
- **Momentum ajustat la volatilitate:** suma ultimelor 24 randamente log de 1h / (volatilitate × √24), cu |z| ≥ 2.
- **Pantă de regresie** pe 48 de ore, același semn, |t| ≥ 2.
- **Regim de persistență:** variance ratio (Lo-MacKinlay, robust) pe 480 de ore. Anti-persistent semnificativ → blocat.
- **Stabilitate:** variance ratio pe cele două jumătăți ale ferestrei nu se poate contrazice semnificativ.
- **Robustețe:** fără barele extreme (MAD), momentumul trebuie să rămână semnificativ; altfel „mișcarea depinde de bare extreme”.
- Fourier (testul g al lui Fisher) și energia wavelet Haar sunt **doar dovezi**, nu decid direcția.
- **Configurație:** intrare lângă preț; invalidare la 2 ATR(1h); ținte 2 și 4 ATR(1h).

### 6. Macro și intermarket (`macro_intermarket.py`, v1.0)
- **Macro** (Fed, dobânzi, inflație, ocupare, evenimente, surprize) vine din motoarele fazei 6. Până atunci strategia e **PARȚIAL** și listează fiecare intrare lipsă.
- **Intermarket, calculat acum:** corelația randamentelor zilnice pe ultimele 20 de zile față de cele 60 dinainte, cu test Fisher pentru ruptură. O piață corelată contează doar dacă corelația recentă e semnificativă **și** nu s-a rupt; contribuția ei = semnul corelației × trendul ei (|t| ≥ 2).
- Nu presupune corelații stabile; rupturile apar în dovezi.
- **Fără niveluri de preț** (`setup` mereu gol): spune doar dacă piețele legate confirmă sau contrazic.

## Ce NU fac strategiile în faza 3
- Nu combină rezultatele (faza 5: motorul de decizie global).
- Nu generează semnale (faza 7, și doar cu date LIVE).
- Nu calculează profit/pierdere, costuri sau execuție simulată (faza 9: backtest complet).
- Parametrii sunt valori inițiale de lucru, **nevalidate statistic**. Validarea out-of-sample și walk-forward vine în faza 9.

## Jurnalul de evaluări (migrația 0004)
- `strategy_runs`: o rulare (reluare pe istoric sau evaluare punctuală), cu eticheta de cercetare, furnizorul, tipul datelor și perioada.
- `strategy_evaluations`: o linie per (rulare, instrument, moment, strategie). **Append-only:** un trigger refuză UPDATE și DELETE. Constrângeri în baza de date: doar cele 6 module; scor în [0, 1]; necalibrat; `usable_for_signals` doar pe LIVE; un modul neevaluat sau neutru nu are configurație.

## API (doar citire, autentificat)
- `GET /api/v1/strategies`: catalogul (exact 6, `executes_orders = false`, poarta de semnal închisă).
- `GET /api/v1/strategies/runs`: rulările.
- `GET /api/v1/strategies/{root}/latest`: cele 6 evaluări de la ultimul moment al ultimei rulări, cu numărul de bullish/bearish/neutre; `combined_decision` e mereu `null` (faza 5).
- `GET /api/v1/strategies/{root}/evaluations?module=&run_id=&before=&limit=`: istoricul evaluărilor.

## Rulare
```bash
cd backend
# 12 luni de bare de 1 minut de la Massive (cheia e injectată de mediu; Basic = 5 cereri/minut)
python -m atlas.marketdata.ingest history --roots NQ,ES,GC --months 12 --reference ZN --report history.json
# extindere la 24 de luni: doar perioada lipsă se descarcă
python -m atlas.marketdata.ingest history --roots NQ,ES,GC --months 24 --reference ZN
# reluarea de diagnostic (o evaluare pe oră, toate cele 6 strategii)
python -m atlas.services.strategy_replay replay --roots NQ,ES,GC --start 2025-12-10 --end 2026-12-10 --report replay.json
```
