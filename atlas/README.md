# ATLAS FUTURES AI

Platformă de analiză pentru futures CME (**NQ, ES, GC**), cu backend propriu (Python/FastAPI) și aplicație **Android** (Kotlin, Jetpack Compose).

> ⚠️ ATLAS nu garantează profit și nu oferă sfaturi de investiții. Modul implicit este **DOAR SEMNALE**. Nicio tranzacție reală nu este trimisă fără configurare explicită și confirmare.

**Stare:**
- ✅ **Faza 1 este completă**: infrastructură, bază de date, API, WebSocket, securitate și fundația aplicației Android.
- ⏳ Fazele 2–12 urmează: date de piață, cele 6 strategii, motorul de decizie, semnale, backtest și execuție.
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
│   │   ├── services/   audit, stare sistem, sincronizare contracte, pub/sub
│   │   └── api/        rute REST + WebSocket
│   ├── migrations/     schema bazei de date (Alembic)
│   └── tests/          56 teste (unit + integrare pe Postgres/Redis reale)
├── android/            aplicația (Kotlin, Compose, Material 3)
├── docs/               arhitectură, rapoarte de fază
├── docker-compose.yml  TimescaleDB + Redis + migrații + API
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

## API (faza 1)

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
| WS | `/api/v1/ws` | autentificare prin primul mesaj `{"type":"auth","token":...}`; serverul închide cu 4401 la expirarea tokenului, iar clientul poate trimite din nou `auth` cu un token nou |
