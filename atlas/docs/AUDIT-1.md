# Audit de sistem nr. 1 — ATLAS FUTURES AI (+ aplicația crypto `signals-bot`)

Data: 2026-12-10. Branch: `claude/best-futures-signals-bot-6ynzt1`.

## 0. Ce a fost auditat — și ce nu

Cererea de audit pornește de la premisa că „prima versiune completă” există. **Nu există.** În repo e livrată doar
**Faza 1** din 12 (infrastructură, bază de date, API, fundația Android), plus aplicația PWA de semnale crypto
`signals-bot`. Auditul de mai jos acoperă integral ce există. Pentru componentele care nu au fost încă scrise nu
există cod de auditat, iar raportul nu pretinde contrariul.

| Secțiune din cerere | Stare |
|---|---|
| 1. Audit de cod | **Făcut** pentru tot codul existent (backend, Android, signals-bot). |
| 2. Cele 6 strategii | **Nu se poate audita: nu există încă** (Faza 3). Nicio strategie nu poate executa ordine: nu există cod de execuție deloc. |
| 3. Global Decision Engine | **Nu există încă** (Faza 5). |
| 4. Specificații futures NQ/ES/GC | **Făcut** (tick, valoare tick, multiplicator, expirări, roll, sesiuni, sărbători). 1 defect găsit și reparat. |
| 5. Backtesting ATLAS | **Nu există încă** (Faza 9). Backtester-ul din `signals-bot` (crypto) a fost auditat: 1 defect în jurnal. |
| 6. Semnale | **Făcut la nivel de schemă și ciclu de viață** (nu există încă un generator de semnale). 4 defecte reparate. |
| 7. Android | **Făcut parțial**: build, lint, teste unitare, WebSocket și reconectare (testate cu un server real local). Ecranele și dimensiunile de ecran **nu au putut fi rulate** (vezi §6). Notificările FCM **nu există încă**. |
| 8. Execuție | **Nu există încă** (Faza 10). Nu s-a trimis niciun ordin, nici real, nici simulat. |
| 9. Performanță și securitate | **Făcut**: latență, memorie, recuperare la căderea DB și Redis, sonde de securitate. |

**Concluzie: ATLAS NU este gata de producție.** Nu există surse de date de piață, strategii, motor de decizie,
execuție sau notificări. În plus, rămân deschise limitările de securitate din §7.

## 1. Defecte descoperite și corectate

Severitate: **C** = critic (integritatea datelor de tranzacționare), **M** = mare, **m** = mediu, **s** = mic.
Fiecare corecție are un test de regresie. În afara celor marcate cu „verificat, nu era defect”, testul **a picat
înainte de corecție** și trece după.

### Backend (`atlas/backend`)

| # | Sev. | Defect | Corecție | Test |
|---|---|---|---|---|
| D9 | C | Statusul semnalelor nu avea mașină de stări. Un semnal **expirat putea fi trecut în ACTIVE**, iar unul CLOSED/INVALIDATED putea fi redeschis. Istoricul statusurilor depindea de codul aplicației. | Migrația `0002_signal_lifecycle`, prin trigger-e Postgres: tranziții permise NEW→ACTIVE/MODIFIED/INVALIDATED/EXPIRED și ACTIVE→MODIFIED/INVALIDATED/CLOSED; stările finale nu se mai schimbă. Activarea după `expires_at` e refuzată, la fel inserarea unui semnal deja expirat. Fiecare schimbare e scrisă automat în `signal_events`. | `test_expired_signal_cannot_be_activated`, `test_terminal_signal_status_is_final`, `test_status_changes_are_recorded_as_events`, `test_cannot_insert_already_expired_signal` |
| D10 | C | Nivelurile nu erau validate față de direcție: un LONG cu SL **peste** intrare sau TP sub intrare era acceptat. La fel, un semnal NQ pe contractul `ESH7`. | Constrângeri `ck_signal_levels` (LONG: SL < intrare < TP1 ≤ TP2 ≤ TP3; SHORT invers, inclusiv pentru zonă de intrare), `ck_signal_contract_root` și `ck_signal_rr_positive`. | `test_levels_on_wrong_side_rejected` (4 cazuri), `test_contract_must_belong_to_instrument` |
| D1 | M | `/instruments/overview` și `/contracts` alegeau contractul front după **data UTC**. În sesiunea de seară (de la 18:00 ET până la miezul nopții UTC), în ziua de roll, raportau contractul vechi. Exemplu: 9 dec 2026, 18:30 ET → ESZ6 în loc de ESH7. | Contractul se alege după **data de tranzacționare Globex** (`front_contract_at`, `session_at().trading_date`). | `test_front_contract_uses_globex_trading_date` |
| D15 | m | În zilele de sărbătoare cu sesiune scurtată (MLK, Presidents etc.) nu există decontare, deci tranzacțiile aparțin zilei lucrătoare următoare. Codul raporta data sărbătorii. | Data de tranzacționare sare peste toate zilele fără decontare. Detecția închiderii complete (de ex. joi seara înainte de Vinerea Mare) a fost păstrată și testată separat. | `test_trade_date_skips_abbreviated_holiday`, `test_closed_before_full_holiday_still_detected` |
| D6 | M | WebSocket: un mesaj JSON care nu e obiect (de ex. `[1,2,3]`) sau `channels` care nu e listă arunca excepție în handler și conexiunea cădea. | Validare strictă: obiect JSON de maximum 4 KB, `channels` listă de șiruri. La orice abatere se răspunde cu `{"type":"error"}`, fără căderea conexiunii. | `test_ws_rejects_non_object_messages_without_crashing` |
| D7 | M | WebSocket: conexiunea **trăia oricât după expirarea tokenului**. Un utilizator dezactivat continua să primească evenimente live. | Serverul închide cu codul 4401 la expirarea tokenului. Clientul poate prelungi conexiunea cu un token nou (`{"type":"auth"}`), dar numai pentru același utilizator. | `test_ws_closes_when_token_expires` (înainte de corecție testul **se bloca**) |
| D12 | M | Releul Redis pub/sub murea definitiv la orice deconectare Redis. Actualizările live se opreau în tăcere până la repornirea API-ului. | Buclă de reconectare cu backoff (0,1 s → 5 s), payload-uri invalide ignorate. Verificat și pe serverul pornit, cu `CLIENT KILL TYPE pubsub`. | `test_hub_relay_reconnects_after_redis_drop` |
| D16 | m | La căderea bazei de date, API-ul răspundea 500 cu `request_id: null`. | Răspunde 503 `service_unavailable` cu ID-ul cererii. Orice eroare neprevăzută păstrează acum ID-ul cererii, fără detalii interne în răspuns. | `test_database_outage_returns_503_with_request_id`, `test_unhandled_error_keeps_request_id` |
| D13 | m | O cădere Redis după commit (la publicarea evenimentului) transforma o schimbare **deja salvată** (mod de tranzacționare, emergency stop) într-un HTTP 500. | Publicarea e „best effort”: eșecul se loghează, iar clienții se resincronizează prin REST la reconectare. | `test_publish_failure_is_not_fatal` |
| D14 | m | Login-ul era limitat doar pe IP: credential stuffing distribuit pe multe IP-uri trecea. `/auth/refresh` nu avea nicio limită. | Limită suplimentară pe cont și limită pe `/auth/refresh`. | `test_login_rate_limited_per_account` |
| D4 | m | Rate limiter-ul din proces nu uita niciodată cheile, deci memoria creștea nelimitat cu fiecare IP nou. Pe calea Redis, membrul `"{now}:{id(p)}"` putea coincide la aceeași milisecundă și număra mai puține cereri. | Cheile inactive sunt măturate, cu plafon de 50.000 de chei (peste plafon cererile sunt refuzate). Pe Redis, membrul e un UUID. | `test_local_rate_limiter_forgets_idle_keys` |
| D11 | m | Un semnal NEW expirat rămânea afișat ca NEW la nesfârșit (nu exista proces de expirare). | Serviciul `expire_stale_signals` rulează la 15 s, iar tranziția e înregistrată cu motivul ei. | `test_expiry_sweep_moves_stale_signals_to_expired` |
| D2 | m | Schema OpenAPI era publică în producție. | Dezactivată în producție (verificat și în containerul Docker: 404). | `test_openapi_hidden_in_production` |
| D3 | m | În producție erau acceptate credențialele implicite de dezvoltare ale bazei de date (`atlas:atlas`). | Pornirea e refuzată (verificat și în container). | `test_default_database_credentials_rejected_in_production` |
| D17 | s | `X-Request-ID` venit de la client era logat și returnat nevalidat (injecție în loguri, antet de 5.000 de caractere). | Acceptat doar `[A-Za-z0-9._-]{1,64}`; altfel se generează un ID nou. Verificat cu sonde pe serverul pornit. | sondă manuală (§4) |
| D18 | s | Conflictul (409) avea codul generic `http_error`. | Cod `conflict`. | `test_conflict_has_specific_error_code` |
| — | — | Token JWT cu `alg=none` | Verificat, **nu era defect**: e respins. | `test_unsigned_token_rejected` |
| — | — | Semnale duplicate | Verificat, **nu era defect**: `dedupe_key` unic e impus în baza de date. | `test_duplicate_signal_rejected` |

### Android (`atlas/android`)

| # | Sev. | Defect | Corecție | Test |
|---|---|---|---|---|
| A1 | M | Când serverul închidea WebSocket-ul, clientul nu răspundea la cadrul de închidere (lipsea `onClosing`). Fluxul **rămânea blocat la nesfârșit, afișat „conectat”, și nu se mai reconecta**. | Clientul răspunde la închidere și transmite codul serverului. | `LiveChannelTest.serverInitiatedCloseEndsTheFlowWithItsCode`: înainte de corecție a picat cu `TimeoutCancellationException` după 10 s (verificat prin revenire temporară la codul vechi). |
| A2 | M | După expirarea tokenului de acces (15 min), aplicația se reconecta în buclă cu **același token expirat**, iar datele live nu mai reveneau. | La închiderea cu 4401 tokenul e reîmprospătat, apoi urmează reconectarea imediată. Un refresh refuzat închide sesiunea, cu mesaj. | acoperit de A1 + logica din `MainViewModel.ensureLive` (vezi §6: nu există test de ViewModel) |
| A3 | M | Un răspuns 200 care nu e JSON-ul așteptat (portal Wi-Fi, proxy) arunca `SerializationException` neprinsă și **aplicația se închidea**. | Transformat în `ApiException("bad_response")`, afișat ca eroare. | `AtlasApiTest.nonJsonSuccessBodyBecomesApiExceptionNotACrash` |
| A4 | m | Parola stătea în `rememberSaveable`, deci intra în Bundle-ul de stare salvat de sistem. | `remember`: parola nu mai e persistată nicăieri. | revizie de cod |
| A5 | m | O cheie Keystore devenită inutilizabilă (upgrade de OS, backup restaurat) închidea aplicația la login. | Cheia e recreată o dată. Dacă nici așa nu merge, apare un mesaj clar. Niciodată fallback la text clar. | revizie de cod (Keystore nu există în JVM-ul de test) |
| A6 | s | Mai multe cereri cu 401 simultane porneau refresh-uri paralele. | Un `Mutex`: un singur refresh, pe care ceilalți îl refolosesc. | revizie de cod |
| A7 | s | JSON-ul de autentificare WebSocket era construit prin interpolare de șiruri (tokenul nu era escapat). | Construit cu `buildJsonObject`. | `LiveChannelTest.authAndSubscribeAreValidJsonEvenWithOddTokens` |
| A8 | s | Se crea un `OkHttpClient` nou la fiecare reconectare. | Un singur client. | revizie de cod |

### Aplicația crypto (`signals-bot`)

| # | Sev. | Defect | Corecție | Test |
|---|---|---|---|---|
| S1 | M | Jurnalul cerea „ultimele N lumânări”. Pentru semnale mai vechi de ~50 de bare, rezultatul (TP/SL/R) era calculat pe **o fereastră greșită**, care începea mult după intrare. Rezultatele afișate erau false. | `fetchOutcome` cere exact barele de după semnal, până la time-stop (`history(start, end)`). | `fetchOutcome (journal window)`: testul arată că metoda veche dădea `skipped`, iar cea corectă dă `tp3`, +2R. |

## 2. Specificații futures — verificare

Verificat în cod și în teste. Calendarul este **calculat** (marcat `source=computed` în API), nu preluat dintr-un
flux oficial CME.

| | NQ | ES | GC |
|---|---|---|---|
| Tick / valoare tick / multiplicator | 0,25 / 5 USD / 20 ✓ | 0,25 / 12,50 USD / 50 ✓ | 0,10 / 10 USD / 100 ✓ |
| tick × multiplicator = valoare tick | ✓ | ✓ | ✓ |
| Luni listate (pentru front) | H M U Z | H M U Z | G J M Q V Z (luni active) |
| Exemple | NQM7: LTD 2027-06-17 (a treia vineri, 18 iun, e Juneteenth observat → ziua lucrătoare anterioară) | ESZ6: LTD 2026-12-18, roll 2026-12-10; ESH7: LTD 2027-03-19 | GCG7: FND 2027-01-29, LTD 2027-02-24, roll 2027-01-27; GCZ6: roll 2026-11-25 (sare peste Thanksgiving) |

Datele de expirare din API trebuie confirmate față de calendarul oficial CME după conectarea unui furnizor.
Furnizorul are prioritate: `sync_contract_calendar` nu suprascrie niciodată datele venite de la el.

## 3. Rezultatele testelor automate (rulate efectiv, 2026-12-10)

| Suită | Rezultat |
|---|---|
| Backend pytest (Postgres 16 + Redis 7 reale) | **83 passed**, 0 failed (înainte de audit: 56; 27 de teste noi) |
| Backend ruff check + format | curat |
| Migrații Alembic upgrade → downgrade base → upgrade | OK (0001, 0002) |
| Android `testDebugUnitTest` | **16/16** (înainte: 13) |
| Android `lintDebug` | 0 erori, 21 avertismente (18 versiuni de dependențe mai noi disponibile, 3 versiune AGP) |
| signals-bot vitest | **31/31** (înainte: 29) |
| signals-bot `tsc --noEmit` | curat |

## 4. Build, performanță, securitate

**Build:**
- APK debug: 17,2 MB. APK release: nesemnat, minificat, 1,3 MB.
- Imaginea Docker se construiește și rulează ca uid 10001. Am rulat migrațiile în container și am pornit API-ul în
  modul producție: `/ready` = ok, `/openapi.json` = 404.
- Mediul de lucru a necesitat un context de build temporar cu CA-ul proxy-ului. `Dockerfile`-ul din repo **nu** a
  fost modificat.
- `vite build` pentru signals-bot: OK.

**Latență** (un singur worker uvicorn, local, 400 de cereri, concurență 20):

| Endpoint | p50 | p95 | p99 | cereri/s |
|---|---|---|---|---|
| `/health` | 22 ms | 72 ms | 113 ms | 666 |
| `/ready` (DB + Redis) | 35 ms | 90 ms | 133 ms | 454 |
| `/instruments/overview` | 54 ms | 118 ms | 165 ms | 338 |
| `/system/status` | 61 ms | 83 ms | 108 ms | 314 |
| `/signals` | 50 ms | 89 ms | 124 ms | 361 |

Cifrele sunt orientative pentru un mediu de dezvoltare, nu o garanție pentru producție.

**Memorie:** RSS 92,5 MB la pornire și 97,0 MB după 6.500 de cereri. Ultimele 3 runde de câte 1.500 de cereri au
adăugat doar 0,3 MB, deci nu se observă scurgeri de memorie.

**Recuperare după căderi** (pe serverul pornit):
- Postgres oprit: `/ready` → 503 „degraded” în 5 ms, fără blocaj. După repornire, `/ready` → 200 și `/signals` →
  200, fără restart de API.
- Redis pub/sub deconectat forțat: releul s-a reconectat automat.

**Sonde de securitate:**

| Sondă | Rezultat |
|---|---|
| fără token | 401 |
| token invalid | 401 |
| token `alg=none` | 401 |
| SQL injection în cale | 404 |
| JSON stricat | 422 |
| `X-Request-ID` de 5.000 de caractere sau cu injecție | înlocuit cu un ID generat |
| activare execuție fără fraza de confirmare | 422 |
| antete | `nosniff` și `no-store` prezente |

**Secrete:**
- Niciun secret nu e în cod sau în aplicația Android.
- `.env.example` conține doar valori exemplu, iar aplicația refuză valoarea „change-me”.
- Aplicația Android nu stochează parola; tokenurile sunt criptate cu AES-GCM, cu cheia în Android Keystore.

## 5. Funcționalitate verificată (cu teste sau rulare reală)

- **Autentificare:** bootstrap admin unic, login/refresh, roluri admin/trader/viewer, limitare pe IP și pe cont.
- **Mod de tranzacționare:** implicit SIGNAL_ONLY; CONFIRM_AND_EXECUTE cere admin și fraza exactă.
- **Emergency stop:** orice trader îl poate activa, doar adminul îl poate dezactiva. Totul se trece în audit
  append-only.
- **Semnale:** imuabile; ciclul de viață e impus de baza de date (expirate neactivabile, stări finale, istoric
  automat, niveluri corecte față de direcție, contract al instrumentului corect, fără duplicate). Semnalele
  expirate sunt trecute automat în EXPIRED.
- **Instrumente:** NQ/ES/GC, contract front după data Globex, lanț de contracte, sesiuni RTH/ETH/mentenanță/weekend/
  sărbători.
- **WebSocket:** autentificare în maximum 10 s, validarea mesajelor, închidere la expirarea tokenului,
  reautentificare, releu Redis cu reconectare.
- **Android:** client API, WebSocket cu închidere corectă și reconectare cu refresh de token, validarea URL-ului
  serverului (release: doar HTTPS), stocare securizată a sesiunii.
- **signals-bot:** indicatori, strategie, backtest fără look-ahead, jurnal pe fereastra corectă.

## 6. Ce nu a putut fi verificat în acest mediu

- **Ecranele Android, navigarea și dimensiunile de ecran** nu au rulat: mediul nu are virtualizare (`/dev/kvm`)
  pentru emulator. Testele Robolectric au eșuat în Faza 1 (Maven Central a răspuns 429), iar în acest audit nu am
  reîncercat. Codul e compilat, trece lint și testele unitare, dar nu a fost văzut pe ecran.
- **Logica de reconectare din `MainViewModel`** (A2) nu are test automat: ViewModel-ul depinde de `Application` și
  Keystore. Este verificată doar prin revizie și prin testul de transport (A1).
- **Notificările push (FCM)** nu există încă.
- **TimescaleDB în `docker compose`** nu a fost rulat: Docker Hub a răspuns 429 în Faza 1. Testele rulează pe
  Postgres 16 simplu, iar migrația tratează lipsa TimescaleDB. Varianta cu TimescaleDB va fi verificată în CI.
- **GitHub Actions** nu au rulat încă: Actions par dezactivate pe fork.
- **Date live crypto** nu au putut fi verificate: Binance (451) și Bybit (403) blochează geografic serverul de
  lucru. Verificarea se face de pe telefon.

## 7. Limitări rămase (nereparate în acest audit)

| Sev. | Limitare | Când se rezolvă |
|---|---|---|
| M | Tokenurile de refresh nu se pot revoca (nu există logout pe server și nici rotație cu detectarea refolosirii). Un token de refresh furat rămâne valabil 7 zile, dacă utilizatorul nu e dezactivat. | Faza 11 (securitate) |
| M | `docker compose` nu include terminare TLS. Pentru producție e obligatoriu un reverse proxy cu HTTPS (aplicația release acceptă doar HTTPS). | Faza 12 |
| M | Calendarul CME e calculat, nu oficial. Datele trebuie reconciliate cu furnizorul de date. | Faza 2 |
| m | Lipsesc backup automat și monitorizare (metrici, alerte). | Fazele 11–12 |
| m | Nu există ecran de administrare a utilizatorilor în aplicație (doar prin API). | Faza 8 |
| — | Strategii, motor de decizie, generare de semnale, backtesting și paper trading ATLAS, execuție și broker, date de piață, macro și știri, grafice, notificări | Fazele 2–10 (neîncepute) |

## 8. Cum se rulează

Pașii completi sunt în `atlas/README.md`. Pe scurt:

```bash
# Backend: teste (au nevoie de Postgres și Redis)
cd atlas/backend
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
ATLAS_TEST_DATABASE_URL=postgresql+asyncpg://postgres@127.0.0.1:5432/atlas_test \
ATLAS_TEST_REDIS_URL=redis://127.0.0.1:6379/1 .venv/bin/pytest -q
.venv/bin/ruff check . && .venv/bin/ruff format --check .

# Tot sistemul în Docker
cd atlas && cp .env.example .env   # completează ATLAS_JWT_SECRET și parolele
docker compose up -d --build       # rulează migrațiile 0001 și 0002, apoi API-ul pe :8000

# Android
cd atlas/android && ./gradlew testDebugUnitTest lintDebug assembleDebug

# Aplicația crypto
cd signals-bot && npm ci && npx vitest run && npx tsc --noEmit && npm run build
```
