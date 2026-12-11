# ATLAS: grafice (TradingView Lightweight Charts)

Ecranul **Grafice** din aplicația Android desenează lumânări cu **TradingView Lightweight Charts™ 5.4.0**. Biblioteca e oficială TradingView, gratuită, cu licență Apache 2.0, și e inclusă în aplicație în `android/app/src/main/assets/charts/`.

## Ce este și ce nu este

- **Este:** biblioteca de desenare a TradingView. Prețurile vin **doar de la serverul ATLAS** (`GET /api/v1/market/{root}/bars`), din sursa pe care ATLAS o afișează pentru instrument (`active_source`).
- **Nu este:** o conexiune la contul sau la datele TradingView.
  - TradingView nu oferă un API public de date de piață.
  - Termenii TradingView interzic extragerea datelor de pe site.
  - ATLAS nu citește și nu trimite nimic către tradingview.com.
- **Widget-ul TradingView** (graficul complet de pe tradingview.com, încorporat) ar afișa datele TradingView, nu ale ATLAS:
  - prețurile din grafic n-ar mai corespunde cu cele analizate de ATLAS;
  - pentru CME, TradingView arată de obicei date întârziate fără abonament.
  - De aceea nu e folosit.

## Ce arată

- **Contract și timeframe:**
  - lumânări pentru contractul executabil curent (de ex. ESH7);
  - timeframe-uri 1m, 5m, 15m, 30m, 1h, 4h, 1d (agregate de server din barele stocate).
- **Golurile nu sunt completate:**
  - minutele fără tranzacții nu au bară;
  - barele cu goluri de date au culoare estompată.
- **Indicatori și volum:** EMA 20 și EMA 50 (calculate în aplicație din închideri), volum.
- **Semnale:**
  - semnalele deschise (NEW / ACTIVE / MODIFIED) pe același contract apar ca niveluri: intrare, SL, TP1–TP3;
  - fiecare semnal apare ca marcaj pe bara în care a fost creat;
  - semnalele simulate au eticheta „SIM”.
- **Eticheta tipului de date**, mereu vizibilă: LIVE / ÎNTÂRZIATE / ISTORICE / SIMULATE, plus vârsta datelor și „nu pentru semnale” când e cazul.
  - Eticheta e cea mai puțin „reală” dintre tipul barelor stocate și tipul raportat acum de flux.
  - De exemplu, o sursă live care întârzie apare ca ÎNTÂRZIATE.
- **Actualizare:**
  - la 15 s pentru surse live / întârziate, la 60 s pentru cele istorice;
  - între încărcări, ultima lumânare se mișcă doar cu prețuri de la aceeași sursă și același contract, și doar în intervalul ei.

## Securitate

- **Fără rețea:**
  - pagina se încarcă prin `WebViewAssetLoader` (`https://appassets.androidplatform.net/assets/charts/chart.html`);
  - orice altă cerere e refuzată (403), plus Content-Security-Policy `default-src 'none'`.
- **Fără date sensibile:** pagina nu primește tokenul de sesiune. Aplicația descarcă barele și le trimite paginii.
- **Fără acces la fișiere:** `allowFileAccess` / `allowContentAccess` sunt dezactivate.
- **Link-uri:** link-ul TradingView din logo se deschide în browser; nimic nu navighează în interiorul graficului.

## Licență

- Apache 2.0, textul complet în `assets/charts/LICENSE.txt`.
- Atribuirea cerută de TradingView:
  - nota din `assets/charts/NOTICE.txt`, afișată și în Setări → Licențe și sub grafic;
  - logo-ul cu link spre tradingview.com (`attributionLogo: true`), care rămâne activ.

## Verificare

- **Teste unitare** (`ChartModelTest`, 9 teste):
  - conversia barelor reale;
  - precizia după tick;
  - eticheta tipului de date;
  - EMA;
  - fereastra de timp;
  - nivelurile și marcajele semnalelor.
- **Pagina rulată în Chromium (Playwright)** cu barele reale Massive (ESH7, NQH7, GCG7 din 10.12.2026):
  - fără erori în consolă;
  - nicio cerere externă;
  - `tick()` respinge prețurile din afara ultimei lumânări și pe cele mai vechi.
- **Neverificat:** graficul n-a fost văzut în aplicația instalată pe un telefon, pentru că mediul de dezvoltare nu are emulator.
