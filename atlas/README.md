# ATLAS FUTURES AI

Platformă de analiză pentru futures CME (**NQ, ES, GC**), cu backend propriu (Python/FastAPI) și aplicație **Android** (Kotlin, Jetpack Compose).

> ⚠️ ATLAS nu garantează profit și nu oferă sfaturi de investiții. Modul implicit este **DOAR SEMNALE**. Nicio tranzacție reală nu este trimisă fără configurare explicită și confirmare.

**Stare:**
- ✅ **Faza 1 este completă**: infrastructură, bază de date, API, WebSocket, securitate și fundația aplicației Android.
- 🟡 **Faza 2 (date de piață și validare) este implementată și testată**, cu o excepție: **nicio conexiune LIVE sau DELAYED nu e verificată.**
  - Singura sursă reală verificată este Massive, planul gratuit Basic: bare de 1 minut vechi de ~8 ore, etichetate ISTORIC.
  - Adaptoarele IBKR (întârziat gratuit, cu TWS-ul tău), Massive plătit, Tradovate și Databento sunt scrise, dar neverificate.
  - Nimic din toate acestea nu poate produce semnale, pentru că semnalele cer date LIVE.
  - Detalii: [docs/PROVIDERS.md](docs/PROVIDERS.md) (comparație, limite gratuite, licențe, dovezi), [docs/FREE-DATA-REPORT.md](docs/FREE-DATA-REPORT.md), [docs/PHASE-2-REPORT.md](docs/PHASE-2-REPORT.md) și [docs/MARKET-DATA.md](docs/MARKET-DATA.md).
- 🟡 **Faza 3 (cele 6 strategii) este implementată și testată pe date ISTORICE**, doar pentru cercetare.
  - 12 luni de bare de 1 minut de la Massive (gratuit) pentru NQ, ES, GC și ZN (doar referință); extensibil la 24 de luni.
  - Cele 6 strategii rulează ca module analitice separate, cu jurnal append-only, API și ecran Android. **Nu generează semnale și nu raportează performanță** (fără profit/pierdere, costuri sau execuție: faza 9).
  - Detalii: [docs/STRATEGIES.md](docs/STRATEGIES.md) și [docs/PHASE-3-REPORT.md](docs/PHASE-3-REPORT.md).
- ⏳ Fazele 4–12 urmează: module analitice de sprijin, motorul de decizie, macro și știri, semnale, backtest și execuție.
- Detalii: [docs/PHASE-1-REPORT.md](docs/PHASE-1-REPORT.md) și [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
- Audit de sistem nr. 1 (defecte găsite și reparate, rezultate de teste, limitări): [docs/AUDIT-1.md](docs/AUDIT-1.md). **ATLAS nu este gata de producție.**

## Structură

```
atlas/
├── backend/            Python 3.12+, FastAPI, SQLAlchemy 2 (async), Alembic
│   ├── atlas/
│   │   ├── core/       config, logging JSON, securitate (JWT/Argon2), erori, rate-limit
│   │   ├── db/         modele ORM, sesiune
│   │   ├── domain/     specificații CME, calendar contracte/roll/sesiuni/sărbători
│   │   ├── marketdata/ furnizori, normalizare, validare, bare, serii continue, flux în timp real, worker, CLI, import istoric
│   │   ├── analysis/   indicatori cauzali, statistici, profil de volum (faza 3)
│   │   ├── strategies/ cele 6 strategii + runner (faza 3)
│   │   ├── services/   audit, stare sistem, calendar și stare date de piață, pub/sub, date și reluare strategii
│   │   └── api/        rute REST + WebSocket
│   ├── migrations/     schema bazei de date (Alembic)
│   └── tests/          351 teste (unit + integrare pe Postgres/Redis reale)
├── android/            aplicația (Kotlin, Compose, Material 3)
├── docs/               arhitectură, rapoarte de fază
├── docker-compose.yml  TimescaleDB + Redis + migrații + API + worker date de piață
└── .env.example        configurare fără secrete reale
```

## Aplicația Android din GitHub

Workflow-ul `.github/workflows/atlas.yml` construiește APK-ul la fiecare push care modifică `atlas/`. Pași:

1. Deschide pe GitHub **Actions → ATLAS (backend + Android)** și alege ultima rulare verde.
2. Descarcă artefactul **atlas-android-debug-apk**, apoi dezarhivează `app-debug.apk`.
3. Instalează APK-ul pe telefon. Android va cere permisiunea „instalare din surse necunoscute”.
4. Deschide aplicația și introdu adresa serverului ATLAS.
   - **Build-ul debug** acceptă `http://` doar către adrese locale (ex. `http://192.168.1.20:8000`, PC-ul tău din aceeași rețea Wi-Fi).
   - **Build-ul release** acceptă doar `https://`.

Ecranul **Grafice** folosește TradingView Lightweight Charts™ (inclus în aplicație) cu datele serverului ATLAS, nu datele TradingView. Detalii: [docs/CHARTS.md](docs/CHARTS.md).

## Pornire backend

### Varianta A: Docker (recomandat)

```bash
cd atlas
cp .env.example .env
# editează .env: ATLAS_JWT_SECRET (python3 -c "import secrets; print(secrets.token_urlsafe(48))") și POSTGRES_PASSWORD
docker compose up -d --build
curl http://localhost:8000/api/v1/ready
```

### Varianta B: local (dezvoltare)

```bash
cd atlas/backend
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
export ATLAS_DATABASE_URL=postgresql+asyncpg://USER:PAROLA@localhost:5432/atlas
export ATLAS_REDIS_URL=redis://localhost:6379/0          # opțional
export ATLAS_JWT_SECRET=$(python3 -c "import secrets; print(secrets.token_urlsafe(48))")
.venv/bin/alembic upgrade head
.venv/bin/uvicorn --factory atlas.main:app_factory --host 0.0.0.0 --port 8000
```

### Date de piață

Furnizorul se alege cu `ATLAS_MARKET_DATA_PROVIDER`:
- `none`: implicit;
- `simulated`: date generate, etichetate SIMULAT;
- `file`: reluare CSV, etichetată ISTORIC;
- `massive`: plan `basic` gratuit = ISTORIC (~8 h), **verificat**; `starter`/`developer` = ÎNTÂRZIAT, `advanced` = LIVE, plătite, neverificate;
- `ibkr`: TWS / IB Gateway propriu, ÎNTÂRZIAT gratuit sau LIVE cu abonament, neverificat (`pip install '.[ibkr]'`);
- `tradovate`: neverificat; cere licență CME pentru date prin API;
- `databento`: neverificat.

Mai multe surse simultan, cu fallback afișat ca atare (niciodată ca LIVE): `ATLAS_MARKET_DATA_PROVIDERS=ibkr,massive`. Proba reală a furnizorilor: `python -m atlas.marketdata.probe --providers massive,ibkr`.

Worker-ul rulează separat de API:

```bash
ATLAS_MARKET_DATA_PROVIDER=simulated .venv/bin/python -m atlas.marketdata.worker
.venv/bin/python -m atlas.marketdata.ingest --help     # import fișiere / istoric, serii continue, sesiuni, reconciliere
```

Cu Docker pornește automat, ca serviciul `marketdata`. Detalii: [docs/MARKET-DATA.md](docs/MARKET-DATA.md). Furnizori și costuri: [docs/PROVIDERS.md](docs/PROVIDERS.md).

### Primul administrator

Endpoint-ul de bootstrap funcționează doar cât timp nu există niciun utilizator:

```bash
curl -X POST http://localhost:8000/api/v1/auth/bootstrap \
  -H 'content-type: application/json' \
  -d '{"email":"tu@exemplu.ro","password":"o-parola-lunga-si-unica"}'
```

Documentația interactivă a API-ului (doar în afara producției) e la `http://localhost:8000/api/v1/docs`.

## Teste

```bash
# backend (necesită Postgres; Redis opțional)
cd atlas/backend
ATLAS_TEST_DATABASE_URL=postgresql+asyncpg://USER:PAROLA@localhost:5432/atlas_test \
ATLAS_TEST_REDIS_URL=redis://localhost:6379/1 .venv/bin/pytest -q
.venv/bin/ruff check atlas tests migrations

# android (JDK 17+, Android SDK 35)
cd atlas/android
./gradlew :app:testDebugUnitTest :app:lintDebug :app:assembleDebug
```

Atenție: testele backend **șterg datele** din baza de test la fiecare rulare. Nu le rula pe baza de producție.

## API

| Metodă | Rută | Acces |
|---|---|---|
| GET | `/api/v1/health`, `/api/v1/ready` | public |
| POST | `/api/v1/auth/bootstrap` | doar când nu există utilizatori |
| POST | `/api/v1/auth/login`, `/api/v1/auth/refresh` | public (cu rate-limit) |
| GET | `/api/v1/auth/me` | autentificat |
| GET/POST | `/api/v1/users` | admin |
| GET | `/api/v1/instruments`, `/overview`, `/{root}`, `/{root}/contracts`, `/{root}/session` | autentificat |
| GET | `/api/v1/system/status`, `/api/v1/system/trading-mode` | autentificat |
| PUT | `/api/v1/system/trading-mode` | admin + frază de confirmare |
| PUT | `/api/v1/system/emergency-stop` | trader activează / admin dezactivează |
| GET | `/api/v1/signals`, `/signals/{id}`, `/signals/{id}/events` | autentificat |
| GET | `/api/v1/market/status`, `/market/providers`, `/market/{root}/status` | autentificat |
| GET | `/api/v1/market/{root}/bars`, `/market/{root}/ticks`, `/market/quality` | autentificat |
| GET | `/api/v1/market/{root}/sessions`, `/market/{root}/calendar` | autentificat |
| POST/DELETE | `/api/v1/market/calendar/overrides` | admin (auditat) |
| WS | `/api/v1/ws` | autentificare prin primul mesaj `{"type":"auth","token":...}`; canale `status`, `signals`, `feed` (starea fluxului per instrument), `market` (preț); serverul închide cu 4401 la expirarea tokenului, iar clientul poate trimite din nou `auth` cu un token nou |
