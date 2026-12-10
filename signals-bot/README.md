# ⚡ Semnale Futures — aplicație de telefon (PWA)

Aplicație instalabilă pe telefon care scanează contractele **perpetue USDT-M** (Binance sau Bybit) și generează semnale LONG/SHORT cu intrare, stop loss, 3 take-profit-uri, levier sugerat și mărimea poziției. Rulează **complet pe telefon**: fără server, fără chei API, fără cont. Folosește doar date publice de piață.

> ⚠️ Nicio strategie nu garantează profit. Futures cu levier pot duce la pierderea întregii marje. Folosește Backtest-ul și Jurnalul ca să vezi cum se comportă botul înainte să riști bani reali. Nu e sfat financiar.

## Instalare pe telefon (din GitHub)

1. În repo pe GitHub: **Settings → Pages → Source: GitHub Actions** (o singură dată).
2. Fă merge pe `main`. Workflow-ul `Signals app (PWA)` rulează testele, construiește aplicația și o publică la `https://<user>.github.io/<repo>/`.
3. Deschide link-ul pe telefon:
   - **Android (Chrome):** meniul ⋮ → *Instalează aplicația* / *Adaugă pe ecranul de pornire*.
   - **iPhone (Safari):** Share → *Adaugă pe ecranul principal*.

Dacă exchange-ul blochează regiunea ta (eroare HTTP 451/403), schimbă exchange-ul din **Setări**.

## Cum decide botul

Strategie de **confluență multi-timeframe** (implicit semnal pe 1h, trend pe 4h). Fiecare semnal are un scor 0–100, iar aplicația arată exact de unde vine fiecare punct („De ce acest semnal?").

| Componentă | Puncte |
|---|---|
| Trend pe timeframe-ul mare: preț și EMA50 de aceeași parte a EMA200 (**obligatoriu**, altfel nu se face trade) | +20 |
| Forța trendului mare (ADX ≥ 25 / ≥ 20) | +15 / +10 |
| Panta EMA50 pe timeframe-ul mare | +5 |
| Aliniere EMA21/EMA50 pe timeframe-ul de semnal | +10 (−10 dacă e contra) |
| **Setup obligatoriu:** *pullback* (retragere la EMA21 + reluare, RSI resetat) sau *breakout* (închidere peste extrema de 20 bare cu volum z ≥ 1.5 și ADX în creștere) | +25 |
| RSI neutru (pullback) / ieșire din squeeze Bollinger (breakout) | +5 |
| Momentum MACD în direcția trade-ului | +10 / +5 (−10 contra) |
| Volum peste medie | +5 |
| RSI supra-extins | −15 |
| Prețul prea departe de EMA21 (> 2.5 ATR, intrare întârziată) | −15 |
| Volatilitate anormală (ATR% în afara intervalului) | −20 |
| Funding: poziție aglomerată / funding în favoarea ta (doar live) | −10 / +5 |

Semnalul apare doar dacă scorul ≥ pragul din Setări (implicit **70**). Botul preferă să nu dea niciun semnal decât să dea unul slab.

**Niveluri:**
- **Stop** structural: sub/peste swing-ul ultimelor 10 bare, limitat între 1 și 3 ATR.
- **TP1/TP2/TP3** la 1R / 2R / 3R.
- **Plan de management** (același în backtest și în jurnal): închizi 1/3 la fiecare TP, iar după TP1 muți stopul la breakeven. Ieșire forțată după 48 de bare.

**Mărimea poziției:**
- Riști un procent fix din capital (implicit 1%), comisioanele fiind incluse.
- Levierul sugerat e cel **mai mic** care încape în marja permisă, cu lichidarea estimată la cel puțin 2× distanța stopului.
- Dacă nu se poate, aplicația afișează un avertisment.

## Ecrane

- **Semnale:** scanare manuală sau automată la închiderea fiecărei lumânări (cât timp aplicația e deschisă), cu notificări pentru semnale noi și lista „aproape de semnal".
- **Jurnal:** fiecare semnal live e urmărit după emitere, cu aceleași reguli ca în backtest. Vezi rata de câștig reală și totalul în R.
- **Backtest:** descarcă istoricul (până la 2 ani, max 10 monede) și simulează strategia bară cu bară.
- **Setări:** exchange, timeframe-uri, listă de monede sau top N după volum, scor minim, capital, risc, levier maxim, comisioane.

## Corectitudinea backtest-ului

- **Fără look-ahead:** semnalul se calculează la închiderea barei, iar intrarea se face la deschiderea barei următoare. Timeframe-ul mare folosește doar bare complet închise. Un test verifică automat că trunchierea datelor viitoare nu schimbă trade-urile trecute.
- **Conservator:** dacă într-o bară sunt atinse și stopul, și un TP, se consideră stopul. Gap-urile peste stop se execută la deschidere.
- **Costuri incluse:** comision taker 0.05% și slippage 0.02% la fiecare execuție.
- **Limite:** funding-ul și open interest-ul nu intră în backtest (sunt folosite doar live). Rezultatele trecute nu garantează rezultate viitoare.

## Dezvoltare

```bash
cd signals-bot
npm install
npm run dev        # server local
npm test           # 29 teste (indicatori, aliniere timeframe, strategie, risc, backtest, jurnal, adaptoare exchange)
npm run build      # build de producție în dist/
```

Structură:
- `src/core/` — logica pură, fără DOM: indicatori, strategie, risc, backtest, urmărirea rezultatelor, adaptoare Binance/Bybit.
- `src/app/` — interfața de telefon.
