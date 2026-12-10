import type { RiskConfig } from './settings.js';
import type { PositionSizing, Side } from './types.js';

/**
 * Fixed-fractional sizing: lose at most riskPct of equity if the stop is hit
 * (fees included), then pick the lowest isolated leverage that fits the margin
 * cap while keeping the liquidation price well beyond the stop.
 */
export function sizePosition(
  side: Side,
  entry: number,
  stopLoss: number,
  risk: RiskConfig,
  takerFee: number,
): PositionSizing {
  const warnings: string[] = [];
  const stopDist = Math.abs(entry - stopLoss);
  const riskAmount = (risk.equity * risk.riskPct) / 100;
  // Loss at stop per unit = price distance + entry and exit fees.
  const lossPerUnit = stopDist + takerFee * (entry + stopLoss);
  const quantity = riskAmount / lossPerUnit;
  const notional = quantity * entry;
  const stopPct = stopDist / entry;

  // Isolated liquidation distance ~ 1/L - mmr. Require it >= minLiqToStop * stopPct.
  const maxSafeLev = 1 / (risk.minLiqToStop * stopPct + risk.maintenanceMarginRate);
  const minLevForMargin = notional / (risk.equity * risk.maxMarginFraction);
  let leverage = Math.max(1, Math.ceil(minLevForMargin));
  const cap = Math.max(1, Math.min(risk.maxLeverage, Math.floor(maxSafeLev)));
  if (leverage > cap) {
    warnings.push(
      `Poziția cere levier ${leverage}x pentru marja disponibilă, dar maxim sigur e ${cap}x. Redu riscul sau sari peste trade.`,
    );
    leverage = cap;
  }
  const marginRequired = notional / leverage;
  if (marginRequired > risk.equity) warnings.push('Marja necesară depășește capitalul.');
  const liqDistPct = Math.max(0, 1 / leverage - risk.maintenanceMarginRate);
  const liquidationPrice = side === 'LONG' ? entry * (1 - liqDistPct) : entry * (1 + liqDistPct);
  const liqToStopRatio = stopPct > 0 ? liqDistPct / stopPct : Infinity;
  if (liqToStopRatio < risk.minLiqToStop) {
    warnings.push(`Lichidarea e doar la ${liqToStopRatio.toFixed(1)}× distanța stopului.`);
  }
  return {
    equity: risk.equity,
    riskPct: risk.riskPct,
    riskAmount,
    quantity,
    notional,
    leverage,
    marginRequired,
    liquidationPrice,
    liqToStopRatio,
    warnings,
  };
}
