// FD-2026-09-27-36 as amended by FD-2026-09-27-37 (27 Sep 2026): the trainer
// sets what they receive; the Platform Service Fee is 7% of that, rounded UP
// to the cent, no cap; the Package Price (proceeds plus fee) is the regular
// price shown everywhere. This mirrors core/trainer_billing_packages.py for
// the live preview on the trainer's form only. The API's figures are the ones
// displayed once a package exists.
export const PLATFORM_SERVICE_FEE_BPS = 700;
export const MIN_TRAINER_PROCEEDS_CENTS = 1000;
// FD-2026-09-28-39: $2.00 minimum fee on any rail.
export const MIN_PLATFORM_SERVICE_FEE_CENTS = 200;

export function platformServiceFeeCents(proceedsCents) {
  const p = Math.max(0, Math.trunc(Number(proceedsCents) || 0));
  return Math.ceil((p * PLATFORM_SERVICE_FEE_BPS) / 10000);
}

export function packagePricing(proceedsCents) {
  const proceeds = Math.max(0, Math.trunc(Number(proceedsCents) || 0));
  const fee = proceeds > 0 ? Math.max(platformServiceFeeCents(proceeds), MIN_PLATFORM_SERVICE_FEE_CENTS) : 0;
  return { trainer_proceeds_cents: proceeds, platform_service_fee_cents: fee, package_price_cents: proceeds + fee };
}

export function dollarsToCents(value) {
  const n = Number(value);
  if (!Number.isFinite(n) || n <= 0) return 0;
  return Math.round(n * 100);
}

export const centsToMoney = (cents) => `$${(Number(cents || 0) / 100).toFixed(2)}`;
