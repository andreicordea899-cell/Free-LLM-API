# Raportul fazei 3: cele 6 strategii

Data: 2026-12-11. Branch: `claude/best-futures-signals-bot-6ynzt1`.

> **Cercetare pe date istorice, NU performanță.** Faza 3 nu calculează profit/pierdere, costuri sau execuție
> simulată (decizia 1 a aprobării: acestea rămân în faza 9). Nicio strategie nu a generat vreun semnal:
> poarta de semnal cere date LIVE, iar singura sursă reală conectată (Massive Basic) este ISTORICĂ.
> Niciun rezultat de mai jos nu arată că vreo strategie câștigă bani.

## 1. Stare pe scurt

| Criteriu din plan | Stare |
|---|---|
| Exact 6 strategii, module analitice independente, fără execuție | ✅ verificat prin teste și constrângeri în baza de date |
| Contract comun (direcție, scor necalibrat, dovezi, invalidare, configurație pe grila de tick) | ✅ |
| Indicatori cauzali, fără look-ahead | ✅ teste de cauzalitate pentru fiecare indicator și fiecare strategie |
| Teste automate pentru fiecare decizie importantă | ✅ 41 de scenarii deterministe plus proprietăți comune |
| 12 luni de istoric Massive (NQ, ES, GC), extensibil la 24 de luni | ✅ importat; extinderea descarcă doar perioada lipsă (testat) |
| ZN doar ca referință, ne-tranzacționabil | ✅ importat (gratuit la Massive Basic); nu e instrument ATLAS |
| Reluare de diagnostic pe 12 luni, jurnal append-only | ✅ rulată pe datele reale |
| Generarea semnalelor oprită fără date LIVE | ✅ `signals_generated = 0`, `usable_for_signals = false` peste tot |
| API doar citire + ecran Android | ✅ |
| Arhitectura fazelor 1–2 păstrată | ✅ toate cele 249 de teste anterioare trec; două așteptări de calendar corectate (vezi 4) |

## 2. Fișiere

**Noi (backend):**
- `atlas/analysis/indicators.py`, `stats.py`, `profile.py`: indicatori cauzali, statistici (variance ratio, teste Fisher, OU, Hurst, Fisher g, Haar), profil de volum.
- `atlas/strategies/`: `contracts.py`, `series.py` (bare, intervale, lipire la roll), `common.py`, cele 6 strategii (`trend.py`, `mean_reversion.py`, `breakout.py`, `liquidity.py`, `momentum.py`, `macro_intermarket.py`), `runner.py`.
- `atlas/marketdata/history.py` (import istoric pe ferestre de contract, reluabil), `reference.py` (ZN), `observed_calendar.py`.
- `atlas/services/strategy_data.py` (snapshot din baza de date), `strategy_replay.py` (reluare + CLI).
- `atlas/api/routes/strategies.py`.
- `migrations/versions/0004_strategy_evaluations.py`.
- Teste: `tests/analysis/`, `tests/strategies/` (inclusiv `synth.py`, piețe sintetice deterministe), `tests/marketdata/test_history.py`.

**Modificate (backend):** `providers/massive.py` (paginare, ritm 5 cereri/minut pe Basic, reîncercare la 429), `ingest.py` (comenzile `history` și `observed-calendar`), `domain/instruments.py` (calendarul metalelor), `main.py` (ruta nouă), `pyproject.toml` (numpy), `tests/conftest.py`, două teste de calendar.

**Android:** `data/StrategyModel.kt`, `ui/screens/StrategiesScreen.kt`, `test/.../StrategyModelTest.kt` (noi); `AtlasApi.kt`, `MainViewModel.kt`, `AtlasRoot.kt`, `Navigation.kt` (faza curentă 3), `strings.xml` RO și EN.

**Documentație:** `docs/STRATEGIES.md` (nou), `README.md`, `ARCHITECTURE.md`, `MARKET-DATA.md`; dovezi în `docs/proof/history-import-2026-12-11.json` și `docs/proof/strategy-replay-2026-12-11.json` (doar numărători, fără date ale furnizorului).

## 3. Date

Import real Massive Basic (gratuit), bare de 1 minut, perioada 2025-12-10 – 2026-12-10, plus 14 zile de încălzire:

| | Valoare |
|---|---|
| Cereri HTTP | 45 |
| Bare primite / acceptate / respinse | 1.607.901 / 1.605.380 / 2.521 |
| Contracte | 24 (NQZ5–NQH7, ESZ5–ESH7, GCG6–GCG7, ZNH6–ZNH7) |
| Bare în baza de date | ES 409.231 · GC 421.943 · NQ 397.259 · ZN 377.324 |

Toate cele 2.521 de respingeri erau `outside_session`: tranzacții reale la ore pe care calendarul ATLAS le considera închise. Au dus la corecțiile din secțiunea 4. După corecturi, reimportul GC pe 12 luni: 422.636 primite, 422.636 acceptate, 0 respinse; reimportul ES/NQ pentru Vinerea Mare: 0 probleme de calitate.

## 4. Defecte găsite și reparate

**Găsite pe datele reale:**
1. **Oprirea de sărbătoare la metale** era 13:00 ET; tranzacțiile GC arată 14:30 ET. Corectat per clasă de instrument.
2. **Vinerea de după Thanksgiving la metale** era 13:45 ET; datele arată 14:45 ET. Corectat.
3. **Vinerea Mare 2026 (3 aprilie, zi cu NFP):** ATLAS o considera închisă complet; ES/NQ au tranzacționat până la 09:15 ET. Adăugată ca override observat (sursa `provider`).
4. Confirmarea oficială CME nu a fost posibilă: site-ul CME a refuzat accesul automat (403, cu trimitere la termenii de utilizare a datelor). Nu am reîncercat. Rămâne de confirmat manual.

**Găsite de teste în timpul dezvoltării:**
5. Variance ratio: statistica z nu avea factorul √n (testele de semnificație ar fi fost greșite). Reparat și adăugat un test de mărime (~5% respingeri false sub ipoteza nulă).
6. `volume_z` întorcea NaN pe un istoric constant. Reparat.
7. Lichiditate: zona de intrare la acceptare putea avea 50 de puncte, iar o acceptare veche era numărată. Reparat: intrare limitată și doar acceptare proaspătă.
8. Momentum: pragul de robustețe la barele extreme era prea permisiv (z_min/2). Acum z_min.
9. Valori NaN/inf în dovezi ar fi produs JSON invalid. Reparat (`json_safe`).
10. Importul reluabil: extinderea la 24 de luni ar fi sărit începutul unor ferestre. Reparat (segmente de cap și coadă) și testat.

## 5. Reluarea de diagnostic pe 12 luni

O evaluare pe fiecare bară de 1h închisă, toate cele 6 strategii, pe contractul executabil de la acel moment. Rulare #1 pe baza de date locală: **17.807 momente × 6 = 106.842 evaluări** în 462 s. Timp median per evaluare: 1,2–6,9 ms. Semnale generate: **0**.

Partea de timp în care fiecare strategie a avut o direcție (nu NEUTRU):

| Strategie | NQ | ES | GC | Observații |
|---|---|---|---|---|
| 1. Trend | 17,6% | 15,2% | 19,7% | |
| 2. Revenire la medie | 0,6% | 0,5% | 0,4% | foarte selectivă (blocată în trend, persistență sau breakout) |
| 3. Breakout | 3,6% | 3,3% | 3,5% | multe schimbări de direcție (~100) |
| 4. Lichiditate | 13,7% | 14,2% | 11,1% | **mereu PARȚIAL** (fără delta/carnet de ordine); cele mai multe schimbări de direcție (~300–400) |
| 5. Momentum | 2,8% | 2,5% | 4,0% | primele ~22 de zile: date insuficiente (cere 500 de ore) |
| 6. Macro/intermarket | 52,8% | 54,6% | 27,1% | **mereu PARȚIAL** (macro e faza 6); primele ~60 de zile: date insuficiente |

Acord între strategii, când amândouă au direcție (ES): trend–momentum 73/73, trend–breakout 30/31, revenire–breakout 0/7 (logici opuse, așteptat). Dezacordul rămâne vizibil; combinarea e treaba fazei 5.

**Ce înseamnă și ce nu înseamnă:** aceste cifre descriu *comportamentul* strategiilor (cât de des și cât de stabil se pronunță), nu dacă au dreptate. Nu există niciun calcul de câștig.

**Observații pentru fazele următoare (nu modificate acum, pentru că ar însemna schimbarea parametrilor fără validare):**
- Strategia 6 ia o direcție când **o singură** piață corelată are trend; de aici procentul mare. Ponderea ei trebuie validată în faza 5/9.
- Strategia 4 își schimbă des direcția; fără date de flux reale e cea mai slabă ca informație.
- Cu doar 12 luni de istoric, strategiile care cer ferestre lungi (6 și 5) pierd începutul perioadei. Extinderea la 24 de luni rezolvă asta fără schimbări de structură.

## 6. Teste și build

| | Rezultat |
|---|---|
| Backend (Postgres 16 + Redis reale) | **351/351** (249 anterioare + 102 noi), `ruff check` și `ruff format` curate |
| Migrația 0004 | upgrade → downgrade → upgrade pe o bază goală: OK |
| Android teste unitare | **44/44** (33 anterioare + 11 noi, pe răspunsuri reale ale API-ului) |
| Android lint | 0 erori; 24 de avertismente, niciunul în codul nou |
| APK debug și release | compilate |
| API pornit pe datele reale | `/strategies` → exact 6, poarta închisă; fără token → 401; modul inexistent → 422 |

Testele noi includ: valori de referință (RSI Wilder calculat de mână), cauzalitatea fiecărui indicator, câte un scenariu pentru fiecare decizie a fiecărei strategii, absența look-ahead-ului, izolarea erorilor, numărul exact de 6 strategii, interdicția de import a execuției, refuzurile bazei de date (modul străin, scor > 1, scor calibrat, `usable_for_signals` pe date istorice, UPDATE/DELETE pe jurnal).

## 7. Ce nu a fost verificat / limitări

- **Fără date LIVE** → fără semnale. Neschimbat față de fazele 1–2.
- **Parametrii strategiilor nu sunt validați statistic.** Sunt valori de lucru. Validarea out-of-sample, walk-forward și analiza de sensibilitate sunt în faza 9.
- **Lichiditate și flux de ordine:** delta, delta cumulată, absorbție, dezechilibre, footprint și DOM nu există în datele Massive pe 1 minut; sunt raportate ca indisponibile, nu estimate.
- **Macro:** lipsește până în faza 6.
- **Calendarul CME:** corecturile din secțiunea 4 se bazează pe tranzacțiile observate; confirmarea oficială CME rămâne de făcut manual.
- **Ecranul Android Strategii** nu a fost văzut pe un telefon (mediul nu are emulator); e acoperit de teste unitare ale modelului și compilat.
- **TimescaleDB:** migrația a fost verificată pe PostgreSQL 16, nu pe imaginea TimescaleDB.
- Rezultatele din `docs/proof/` provin dintr-o bază de date locală a mediului de dezvoltare; se pot reproduce cu comenzile din secțiunea 8.

## 8. Rulare

```bash
cd atlas/backend
alembic upgrade head
# 12 luni de date (cheia Massive se configurează în mediu; Basic = 5 cereri/minut, ~10 minute)
python -m atlas.marketdata.ingest observed-calendar
python -m atlas.marketdata.ingest history --roots NQ,ES,GC --months 12 --reference ZN --report history.json
# reluarea de diagnostic (~8 minute pentru 12 luni)
python -m atlas.services.strategy_replay replay --roots NQ,ES,GC --start 2025-12-10 --end 2026-12-10 --report replay.json
# teste
pytest -q
```

Aplicația Android: meniu → **Cele 6 strategii** (NQ/ES/GC). Are nevoie de backend pornit.

## 9. Următorul pas

Faza 4 (module analitice de sprijin: structura pieței, Wyckoff, SMC, profil de volum, regim, volatilitate, corelații). Nu a fost începută: conform aprobării, fazele continuă în ordine, după validarea fazei 3.
