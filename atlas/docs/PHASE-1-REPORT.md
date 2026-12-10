# Raport Faza 1: infrastructură, bază de date, API, fundația Android

Data: 2026-12-10.

## 1. Fișiere create

**Backend:** `atlas/backend/`

| Zonă | Fișiere |
|---|---|
| Proiect | `pyproject.toml`, `Dockerfile`, `.dockerignore`, `alembic.ini` |
| Nucleu | `atlas/core/config.py`, `logging.py`, `security.py`, `errors.py`, `ratelimit.py` |
| Bază de date | `atlas/db/models.py`, `session.py`, `migrations/env.py`, `migrations/versions/0001_initial.py` |
| Domeniu | `atlas/domain/instruments.py` (NQ/ES/GC, contracte, roll, sesiuni), `calendar.py` (sărbători, zile lucrătoare) |
| Servicii | `atlas/services/audit.py`, `contracts.py`, `system.py`, `pubsub.py` |
| API | `atlas/api/deps.py`, `schemas.py`, `routes/health.py`, `auth.py`, `instruments.py`, `system.py`, `signals.py`, `ws.py`; `atlas/main.py` |
| Teste | `tests/conftest.py`, `test_calendar.py`, `test_security.py`, `test_api.py`, `test_db_integrity.py` |

**Android:** `atlas/android/`

| Zonă | Fișiere |
|---|---|
| Build | `settings.gradle.kts`, `build.gradle.kts`, `gradle/libs.versions.toml`, Gradle wrapper 8.14.3, `app/build.gradle.kts`, `app/lint.xml`, `proguard-rules.pro` |
| Date | `data/ApiModels.kt`, `AtlasApi.kt`, `TokenStore.kt` (Keystore), `LiveChannel.kt` (WebSocket), `ServerUrl.kt`, `StatusModel.kt` |
| UI | `MainActivity.kt`, `AtlasApplication.kt`, `MainViewModel.kt`, `ui/AtlasRoot.kt`, `Navigation.kt`, `Labels.kt`, `components/Components.kt`, `screens/Screens.kt`, `theme/Theme.kt` |
| Resurse | texte RO (`values/`) și EN (`values-en/`), temă, iconiță adaptivă, `network_security_config` (release: doar HTTPS; debug: HTTP local), reguli de backup |
| Teste | `AtlasApiTest.kt`, `ServerUrlTest.kt`, `StatusModelTest.kt` |

**Infrastructură:**
- `atlas/docker-compose.yml`, `atlas/.env.example`;
- `.github/workflows/atlas.yml` (CI plus APK descărcabil);
- `atlas/README.md`, `atlas/docs/ARCHITECTURE.md`.

## 2. Funcționalitate livrată

**Backend:**
- **Bază de date:** 8 tabele, cu migrație reversibilă. Integritatea e impusă la nivel de bază de date:
  - semnalele sunt imuabile; doar statusul se poate schimba, iar o revizie înseamnă un rând nou;
  - auditul și istoricul statusurilor sunt append-only;
  - datele simulate nu pot produce un semnal „real”;
  - o probabilitate e acceptată numai dacă e calibrată;
  - o serie continuă nu poate fi legată de un contract executabil;
  - OHLC trebuie să fie consistent.
- **TimescaleDB:** hypertable pe `market_bars` când extensia există; altfel funcționează pe Postgres simplu.
- **Contracte și sesiuni:**
  - mapare la contractul executabil curent: expirare, first notice, roll, lanț de contracte, parsare de simboluri;
  - sesiuni Globex (RTH/ETH/pauză/închis), inclusiv sărbători complete și sesiuni scurtate.
  - Toate sunt marcate `computed` până la conectarea unui furnizor.
- **Autentificare și roluri:**
  - JWT access + refresh, Argon2id, roluri admin/trader/viewer;
  - bootstrap pentru primul admin, protejat împotriva cursei între cereri concurente;
  - rate-limit pe login și pe API (Redis sau memorie);
  - audit pentru login (reușit sau eșuat), creare de utilizatori, schimbare de mod și emergency stop.
- **Mod de tranzacționare și emergency stop:**
  - implicit `SIGNAL_ONLY`;
  - `CONFIRM_AND_EXECUTE` cere admin și fraza exactă; chiar și atunci `execution_available` rămâne `false` fără broker conectat;
  - emergency stop-ul îl poate activa orice trader, dar îl poate dezactiva doar adminul.
- **Stare sistem sinceră:**
  - date de piață: `not_configured` / `disconnected` / `delayed` / `live` / `simulated`;
  - broker: `not_configured` / `disconnected` / `connected`.
- **WebSocket `/api/v1/ws`:** autentificare, abonare la canale, ping/pong. Evenimentele trec prin Redis pub/sub, deci funcționează cu mai mulți workeri. Un client lent pierde evenimente, dar nu blochează serverul.
- **Operare:** loguri JSON cu `request_id`, erori uniforme, `/health` (liveness), `/ready` (DB + Redis, cu 503 la degradare), imagine Docker non-root cu healthcheck.

**Android:**
- **Autentificare:** URL-ul serverului e validat (HTTPS obligatoriu în release). Token-ul e criptat cu o cheie din Android Keystore, iar parola nu se salvează. La 401 se face refresh automat de token.
- **Navigare:** toate cele **15 ecrane** din specificație sunt în meniu.
  - Funcționale în faza 1: Panou principal, Piețe, NQ, ES, GC (specificații, contract executabil, lanț, sesiune), Semnale, Setări, Stare conexiuni.
  - Celelalte afișează onest faza în care vor fi livrate; nu există date demonstrative.
- **Panou principal:**
  - starea feed-ului, brokerului, modului, emergency stop-ului și canalului live;
  - instrumentele cu contractul executabil și sesiunea;
  - numărul de semnale active.
  - Afișează **FĂRĂ DECIZIE** până când există un motor de decizie real.
- **WebSocket live:** reconectare cu backoff exponențial; evenimentele de status declanșează reîmprospătarea.
- **Interfață:** temă întunecată instituțională, texte în română, iar engleza e complet tradusă (`values-en`).

## 3. Teste rulate (rezultate reale)

| Suită | Comandă | Rezultat |
|---|---|---|
| Backend: unit + integrare (Postgres 16 + Redis 7 reale) | `pytest -q` | **56 passed** |
| Backend: lint/format | `ruff check`, `ruff format --check` | **0 probleme** |
| Migrații | upgrade → downgrade → upgrade (manual și în test) | **OK** |
| Server real | `uvicorn` + bootstrap + login + overview + status | **OK**: ES/NQ în RTH, GC în ETH la 13:57 ET; status `not_configured` |
| Imagine Docker backend | `docker build` + rulare | **construită**, rulează ca uid 10001; `/ready` raportează corect DB indisponibil |
| Android: unit | `./gradlew :app:testDebugUnitTest` | **13 passed, 0 failed** |
| Android: lint | `./gradlew :app:lintDebug` | **0 erori**; doar avertismente despre versiuni mai noi de dependențe |
| Android: build | `assembleDebug`, `assembleRelease` | **OK**: debug 17 MB, release minificat 1,3 MB (nesemnat) |

## 4. Probleme nerezolvate / neverificate

1. **`docker compose up` complet nu a fost rulat.** Docker Hub a răspuns cu 429 la descărcarea imaginii `timescale/timescaledb` în acest mediu. Testele backend au rulat pe PostgreSQL 16 fără extensia TimescaleDB, deci ramura `create_hypertable` din migrație se verifică abia în CI (workflow-ul folosește imaginea TimescaleDB).
2. **Aplicația Android nu a rulat pe un dispozitiv sau emulator:** mediul nu are KVM. Testele de captură de ecran (Robolectric) nu au putut descărca o dependență (429 de la Maven Central) și au fost scoase, ca să nu rămână teste neverificate. UI-ul e compilat și verificat de lint, dar nu a fost văzut rulând.
3. **CI-ul GitHub nu a rulat încă.** Push-ul spre repo a fost refuzat: aplicația Claude GitHub nu are drept de scriere. Codul e salvat local în commit.
4. **Calendarul CME e calculat, nu oficial.** Nu modelează ora exactă a închiderilor anticipate (de ex. după Thanksgiving) și nici excepțiile anunțate ad-hoc de CME (de ex. o sesiune de Vinerea Mare). Datele unui furnizor vor avea prioritate (`date_source = provider`).
5. **Fără date de piață și fără broker.** Ambele necesită conturi și licențe (vezi ARCHITECTURE.md). Faza 2 cere decizia privind furnizorul.
6. **Notificări push (FCM)** sunt programate pentru faza 7 și necesită un proiect Firebase al utilizatorului.

## 5. Dependențe confirmate

- **Backend:** fastapi 0.167, sqlalchemy 2.1, asyncpg, alembic, pydantic 2 + pydantic-settings, pyjwt, argon2-cffi, redis-py, email-validator; pentru dezvoltare: pytest, pytest-asyncio, httpx, ruff.
- **Android:**
  - toolchain: AGP 8.7.3, Kotlin 2.0.21, Gradle 8.14.3, compileSdk/targetSdk 35, minSdk 26;
  - biblioteci: Compose BOM 2024.12.01, Material 3, Navigation Compose, OkHttp 4.12, kotlinx-serialization 1.7.3, coroutines 1.9.
- **Infrastructură:** PostgreSQL 16 (+ TimescaleDB 2.17 în Docker/CI), Redis 7.

## 6. Cum se rulează

Vezi [README.md](../README.md): Docker sau local, bootstrap admin, teste, APK din GitHub Actions.

## 7. Decizii necesare înainte de Faza 2

- **Furnizorul de date CME** (ex. Databento, Rithmic, CQG, dxFeed): cost, tip de licență (non-profesional sau profesional), date istorice incluse.
- **Brokerul** pentru modul CONFIRM & EXECUTE (ex. Interactive Brokers, Tradovate), cu cont de test (paper) pentru verificare.
- **Unde rulează backend-ul permanent** (VPS cu HTTPS), ca aplicația să funcționeze și în afara rețelei de acasă.
