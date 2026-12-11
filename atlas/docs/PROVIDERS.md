# Furnizori de date CME pentru ATLAS: comparație, limite gratuite, licențe, dovezi

Stare la **11 decembrie 2026**. Prețurile și condițiile sunt cele găsite în sursele citate. Se schimbă des; verifică-le înainte de orice decizie.

**Rezumat:**
- **Date LIVE:** nicio sursă gratuită și autorizată nu a fost găsită și nicio conexiune live nu a fost verificată.
- **Date ÎNTÂRZIATE (DELAYED):**
  - gratuit doar prin Interactive Brokers, cu TWS / IB Gateway pornit pe calculatorul tău;
  - neverificat aici, pentru că TWS / IB Gateway nu poate rula în containerul de dezvoltare.
- **Date ISTORICE (HISTORICAL):**
  - gratuit prin Massive, planul Futures Basic;
  - **verificat cu conexiune reală** (11 decembrie 2026, `docs/proof/`).

ATLAS nu folosește scraping, nu ocolește abonamente sau licențe și nu a activat niciun serviciu plătit.

## 1. Ce înseamnă etichetele

| Etichetă | Sens | Poate produce semnale? |
|---|---|---|
| `live` | date în timp real de la o sursă autorizată pentru timp real | da, dacă sănătatea fluxului e `ok` |
| `delayed` | date reale, întârziate intenționat de furnizor (CME: de obicei 10 minute) | **nu** |
| `historical` | bare reale, dar vechi (Massive Basic: ~8 ore) sau import din fișier | **nu** |
| `simulated` | generat, nu este piață | **nu**; izolat prin configurare, refuzat în producție |

**Reguli de etichetare:**
- Eticheta vine de la adaptor, din ce raportează furnizorul, și poate fi doar coborâtă, niciodată urcată:
  - IBKR raportează `marketDataType` pentru fiecare cerere: 1/2 = live, 3/4 = delayed;
  - Massive dă eticheta după planul configurat.
- O sursă `live` care întârzie peste prag e afișată ca `delayed` (`effective_kind`).

## 2. Comparație

| Furnizor | API real | Gratuit? | Ce dă gratuit | Live | Redistribuire | Adaptor ATLAS | Verificat |
|---|---|---|---|---|---|---|---|
| **Massive** (fost Polygon) | REST + WebSocket | **da, plan Basic $0** | bare de 1 minut, **vechi de ~8 ore**; 5 cereri/minut; 2 ani istoric; definiții contracte | Advanced **$199/lună** (non-pro) | uz individual; afișarea către terți cere acord separat | `massive` (REST pentru Basic, WS pentru Starter/Developer/Advanced) | **HISTORICAL: da** (Basic). WS: nu (fără abonament; host blocat aici) |
| **Interactive Brokers** | TWS API (socket local la TWS / IB Gateway) | **da, date întârziate** | CME întârziat 10 min, fără abonament (`reqMarketDataType(3)`) | abonament CME pe cont finanțat; contul paper folosește abonamentele contului live | interzisă: datele sunt pentru titularul contului | `ibkr` (ib_async) | **nu**: TWS / Gateway cere login interactiv + 2FA pe calculatorul tău |
| **Tradovate / NinjaTrader** | REST + WebSocket (`md-demo` / `md`) | **nu** pentru API | contul demo are date, dar accesul API e add-on plătit | prin API, timp real cere înregistrare ca sub-vendor CME | interzisă prin acordul de licență API | `tradovate` (refuză pornirea fără `ATLAS_TRADOVATE_MD_LICENSED=true`) | **nu** (fără cont/cheie; hosturile răspund) |
| **Databento** | Python SDK, istoric HTTP, live TCP | credite **$125** pentru istoric | istoric GLBX.MDP3 până la epuizarea creditelor | Standard **$179/lună** + taxe CME | după licența CME | `databento` | **nu** (fără cheie; API răspunde 401) |
| Barchart OnDemand | REST | neclar | pagina „getHistory/free” există; condițiile pentru futures nu sunt clare | plătit | după contract | — | — |
| Yahoo Finance, TradingView, cmegroup.com | fără API autorizat pentru acest uz | — | — | — | **nepermis** (scraping sau termeni care interzic) | **nu și nu va exista** | — |

### Massive: planuri futures (massive.com/futures)

| Plan | Preț | Date | Transport | Etichetă ATLAS |
|---|---|---|---|---|
| Basic | $0 | agregate de 1 min, istoric 2 ani, **„8-hour historical”**, 5 cereri/min, uz individual | REST | `historical` |
| Starter | $29/lună | **întârziat 10 min**, agregate pe secundă și minut | REST + WebSocket `delayed.massive.com` | `delayed` (600 s) |
| Developer | $79/lună | ca Starter + tranzacții și cotații, 5 ani | REST + WebSocket | `delayed` (600 s) |
| Advanced | $199/lună | **timp real**, doar non-profesional | WebSocket `socket.massive.com` | `live` |

- Massive permite o singură conexiune WebSocket per clasă de active.
- Taxele CME se pot adăuga.

### Interactive Brokers: ce e gratuit exact

- `reqMarketDataType`: 1 = live, 2 = frozen, 3 = delayed, 4 = delayed-frozen. Datele întârziate nu cer abonament.
- **CME întârziat cu 10 minute.** FAQ-ul IBKR o spune explicit; documentația generală dă 15–20 de minute pentru alte burse.
- Datele întârziate **nu au tick-by-tick**. ATLAS primește doar cotații (bid/ask/last), fără tranzacții individuale.
- Datele live cer:
  - abonament CME pe un cont finanțat;
  - non-pro de la aproximativ $1.55 / piață, după lista CME.
- **API-ul nu e un serviciu web.** Clientul se conectează la TWS sau IB Gateway, pornite și logate cu 2FA pe calculatorul utilizatorului (porturi 7497 / 4002 pentru paper).

### Tradovate / NinjaTrader: de ce nu e o sursă gratuită

- **Accesul API** este un add-on plătit. O sursă terță (danetrades) spune ~$25/lună și un cont finanțat cu $1.000. Aceste cifre nu au fost confirmate oficial.
- **Datele de piață în timp real prin API** cer înregistrare ca sub-vendor CME:
  - aplicația Tradovate afișează avertismentul;
  - un fir din comunitatea Tradovate citează $290/lună, apoi „mai aproape de $500”.
- **Acordul de licență API NinjaTrader** interzice redistribuirea datelor.
- **Limite tehnice:** tokenul expiră după 80 de minute și sunt permise maximum 2 sesiuni simultane.

### Taxe CME (pentru orice furnizor de timp real)

- **Utilizator non-profesional:** top of book ~$1.55–$1.60 / lună per bursă (DCM). ES și NQ sunt pe CME, GC pe COMEX, deci ~$3.20 / lună pentru toate trei.
- **Distribuitor**, adică ATLAS afișând date altor utilizatori: real-time **$610 / lună**, întârziat **$304 / lună** (lista CME, ianuarie 2026).
- **De la 12 decembrie 2026,** cmegroup.com nu mai afișează cotații întârziate vizitatorilor nelogați. Oricum, site-ul CME nu a fost niciodată o sursă de date autorizată pentru o aplicație.

## 3. Ce înseamnă asta pentru ATLAS

1. **Pentru semnale** e nevoie de date live autorizate. Nu există variantă gratuită. Cele mai ieftine căi găsite:
   - **IBKR live:** cont finanțat + abonament CME (~$3.20+/lună), cu TWS pe calculatorul tău. Datele sunt doar pentru tine.
   - **Massive Advanced:** $199/lună, non-pro, uz individual.
   - **Databento:** $179/lună + taxe CME.
2. **Ca alternativă permanentă gratuită:**
   - IBKR întârziat (10 min), dacă ai cont IBKR;
   - Massive Basic istoric (8 ore), cu dovadă de funcționare.
   - Ambele sunt afișate cu eticheta lor și **nu produc semnale**.
3. **Redistribuirea:** dacă ATLAS va avea alți utilizatori în afară de tine, toate variantele de mai sus devin insuficiente. Afișarea datelor CME către terți cere licență de distribuitor (vezi taxele CME de mai sus).

## 4. Arhitectura cu mai multe surse

`ATLAS_MARKET_DATA_PROVIDERS=ibkr,massive` pornește câte un pipeline Faza 2 pentru fiecare sursă, cu aceeași normalizare, validare, scriere și monitorizare.

**Cum se alege sursa afișată:**
- `sources.combine()` alege pentru fiecare instrument sursa cea mai bună sănătoasă: **live > delayed > historical**.
- Câmpuri raportate:
  - `active_source` și `effective_kind`;
  - `fallback=true`, cu motivul, când o sursă mai bună e configurată dar indisponibilă;
  - lista tuturor surselor, cu starea fiecăreia.
- **Nicio substituire tăcută:**
  - câmpul `data_kind` arată mereu tipul sursei afișate;
  - prețurile de la sursele inactive nu ajung în aplicație (`GatedHub`);
  - fiecare schimbare de sursă e înregistrată ca eveniment de calitate `source_switched`.
- **Revenire automată:** când sursa mai bună își revine, ATLAS trece înapoi la ea.

**Reconectare:**
- fiecare pipeline se reconectează singur, cu backoff;
- IBKR: o schimbare de tip de date (de exemplu live → delayed) forțează reconectarea și reetichetarea;
- Tradovate: reconectare înainte de expirarea tokenului.

**Simulatorul:** nu poate fi combinat cu alte surse (eroare de configurare) și e refuzat în producție.

**Contracte și sesiuni:**
- Contractul se alege din calendarul ATLAS, nu din furnizor.
- Pasul de preț e verificat la fiecare tick și fiecare bară. Barele care nu respectă grila sunt respinse, nu rotunjite.
- Barele din afara sesiunii sunt respinse.

## 5. Dovezi de conexiune reală

Fișiere în `docs/proof/`:
- `provider-probe-2026-12-11.json`: `python -m atlas.marketdata.probe`, cereri reale, 06:16 UTC.
- `e2e-ibkr-massive-market-status-2026-12-11.json`: răspunsul real `/api/v1/market/status` cu API + worker pornite, sursele `ibkr,massive`.

| Tip | Sursă | Rezultat | Dovadă |
|---|---|---|---|
| **LIVE** | — | **neverificat.** Niciun abonament live; hostul WS Massive Advanced (`socket.massive.com`) e blocat de rețeaua mediului de dezvoltare | probe: `reached: false`, proxy 403 |
| **DELAYED** | IBKR | **neverificat.** Niciun TWS / Gateway pe 127.0.0.1:4002 (conexiune refuzată); cere contul tău | probe: `unreachable` |
| **DELAYED** | Massive Starter | **neverificat.** Plan plătit, neactivat; host `delayed.massive.com` blocat aici | probe: proxy 403 |
| **HISTORICAL** | Massive Basic | **verificat** | probe: `verified_data` |
| — | Databento | API răspunde, 401 fără cheie | probe: `reachable_no_creds` |
| — | Tradovate demo | hosturile REST și MD răspund; fără cont | probe: `reachable_no_creds` |

**Detalii Massive Basic** (proba din 11.12.2026, 06:16 UTC):
- **Contracte:** ESH7, NQH7 (ultima zi 2027-03-19, tick 0.25, XCME), GCG7 (ultima zi 2027-02-24, tick 0.1, XCEC). Toate **coincid cu calendarul ATLAS** (`matches_atlas: true`).
- **Cea mai nouă bară:** 2026-12-10 21:59 UTC (ES 7103.25, NQ 26201.75, GC 3705.4). Avea **~29.800 s (~8,3 h)** la momentul probei.
  - Asta confirmă întârzierea de 8 ore a planului gratuit.
  - Între 22:00 și 23:00 UTC piața e închisă (pauza zilnică CME), deci 21:59 era ultima bară din fereastra de 8 ore.
- **Rulare end-to-end** (06:10 UTC):
  - ATLAS a importat 120 de bare reale per instrument;
  - a raportat `data_kind: historical`, `fallback: true`, cu motivul „ibkr (delayed: disconnected)”;
  - a raportat `usable_for_signals: false`, cu vârsta datelor de ~29.400 s.

**Testele automate** (`tests/marketdata/test_adapters.py`, `test_multi_source.py`, `test_sources.py`):
- folosesc servere WebSocket locale, `httpx.MockTransport` și un client IB fals;
- verifică traducerea mesajelor, erorile, reconectarea și alegerea sursei;
- **nu sunt dovezi de conexiune** și nu marchează nimic ca verificat.

Câmpul `verified` din `/api/v1/market/providers`:
- e `true` doar pentru o combinație adaptor + plan cu dovadă în `docs/proof/` (azi: `massive` cu `basic`);
- un test verifică faptul că fișierul de dovadă există.

## 6. Ce trebuie făcut pentru LIVE sau DELAYED verificat

**IBKR întârziat (gratuit, cu contul tău):**
1. Pornește TWS sau IB Gateway pe calculatorul tău, logat (paper merge).
2. Activează API: Configure → API → Settings → „Enable ActiveX and Socket Clients”. Portul e 4002 pentru Gateway paper.
3. Pe serverul ATLAS (aceeași mașină sau rețea), setează:
   - `ATLAS_MARKET_DATA_PROVIDERS=ibkr,massive`
   - `ATLAS_IBKR_HOST`, `ATLAS_IBKR_PORT`
   - `pip install '.[ibkr]'`
4. Rulează `python -m atlas.marketdata.probe --providers ibkr`. Rezultatul așteptat e `delayed`, cu marketDataType 3.

**IBKR live:** abonament CME pe contul finanțat, apoi `ATLAS_IBKR_MARKET_DATA_TYPE=1`. Eticheta devine `live` doar dacă IBKR confirmă tipul 1.

**Massive Starter / Advanced:**
- Necesită aprobarea ta pentru plată ($29 / $199 pe lună).
- Necesită adăugarea hosturilor `delayed.massive.com` / `socket.massive.com` în rețeaua mediului.
- Apoi setezi `ATLAS_MASSIVE_PLAN=starter` sau `advanced` și rulezi proba.

## 7. Surse

**Massive:**
- [massive.com/futures](https://massive.com/futures)
- [docs futures](https://massive.com/docs/futures)
- [contracts](https://massive.com/docs/rest/futures/contracts.md)
- [WS aggregates per minute](https://massive.com/docs/websocket/futures/aggregates-per-minute.md)
- [anunț futures](https://www.massive.com/blog/futures-data-has-arrived)

**Interactive Brokers:**
- [market data type](https://interactivebrokers.github.io/tws-api/market_data_type.html)
- [delayed data](https://www.interactivebrokers.com/docs/tws-api/doc/md/delayed-data)
- [FAQ întârziere](https://www.interactivebrokers.com/support/faq/content/delayed-market-data-timing-1112366071)
- [prețuri date](https://investors.interactivebrokers.com/en/pricing/market-data-pricing.php)
- [configurare TWS API](https://www.interactivebrokers.com/docs/tws-api/doc/tws-settings/tws-configuration-for-api-use/introduction)

**Tradovate / NinjaTrader:**
- [medii API](https://partner.tradovate.com/resources/reference/environments)
- [market data WebSocket](https://docs.ninjatrader.com/market-data/websockets)
- [autentificare](https://docs.ninjatrader.com/market-data/authentication)
- [licență API](https://partner.ninjatrader.com/connect/resources/legal/ninja-trader-api-license-agreement)
- [comunitate: date timp real](https://community.tradovate.com/t/request-realtime-market-data/9709)
- [danetrades (terț)](https://danetrades.freshdesk.com/support/solutions/articles/202000104289-tradovate-api-requirements-and-subscription)

**Databento:**
- [planuri CME](https://databento.com/blog/introducing-new-cme-pricing-plans)
- [API live](https://databento.com/docs/api-reference-live)

**CME:**
- [taxe ianuarie 2026](https://www.cmegroup.com/market-data/files/january-2026-market-data-fee-list.pdf)
- [taxe ianuarie 2027](https://www.cmegroup.com/market-data/files/january-2027-market-data-fee-list.pdf)
- [schimbări licență 1 decembrie 2026](https://www.cmegroup.com/market-data/files/market-data-license-agreement-updates-december-1-2026.pdf)
- [politica de acces online](https://www.cmegroup.com/articles/2026/update-to-our-market-data-online-access-policy.html)

**Barchart:** [getHistory free](https://www.barchart.com/ondemand/api/getHistory/free)
