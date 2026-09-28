# Platform fee schedule across surfaces: recommendation for founder decision, 28 September 2026

From the Claude Code session for the founder, Rian Ray. Supersedes the "7% across the board" instruction of 28 Sep as a proposal, on the founder's direction that fees need not be universal but must be profitable and competitive. Cowork's break-even figure for 7% (about $23) and the session's ($21) agree: at 7% with no minimum, card tickets below about $21 lose money.

## The cost the schedule must clear

Platform-paid Stripe costs on a destination charge: card 2.9% of the amount charged plus $0.30; payout to the connected account 0.25% plus $0.25; $2 a month per active connected account (spread here over ten transactions). ACH Direct Debit 0.8% capped at $5. Stripe keeps its processing fee on refunds; disputes cost $15.

The losses at small tickets come from the fixed cents, not the percentage. A **minimum fee of $2.00** makes every card ticket from $5 upward profitable on every surface, and lets each rate be set for competitiveness rather than for the worst small ticket.

## Recommended schedule

All fees buyer-paid and built into the displayed regular price (FD-2026-09-27-37 presentation, extended to every surface). Bank transfer is a discount of two points off the regular price, taken from the fee only. No caps. Fee rounded up to the cent. Minimum fee $2.00 on any rail.

| Surface | Card | Bank transfer | Why this rate |
| --- | --- | --- | --- |
| Trainer packages | 7% | 5% | Decided (FD-36/37). Service-marketplace norm is 8 to 12% all-in; 7% is competitive and clears cost from $21 up, $2 minimum covers below. $10 floor stays. |
| Provider invoices (vet, farrier, other providers) | 6% | 4% | Providers also pay the $15 plan. Competing practice software charges a subscription plus processing pass-through (about 2.9% + 30c); 6% all-in with the workspace and reminders is defensible, 7% starts to look like a tax on top of a subscription. |
| Barn invoices (board and barn services) | 4.5% | 2.5% | Board is large, recurring and relationship-sensitive; barn software norm is processing pass-through only. 4.5% is 1.5 points above pass-through for invoicing, reminders and the ledger; 2.5% by bank transfer is the rate barns will steer boarders to, and it is the most profitable line on the sheet. |

Net per ticket at the recommended rates (fee less Stripe cost, $2.00 minimum applied):

| Ticket | Trainer card / bank | Provider card / bank | Barn card / bank |
| --- | --- | --- | --- |
| $25 | +$0.41 / +$1.28 | +$0.42 / +$1.28 | +$0.42 / +$1.28 |
| $50 | +$1.07 / +$1.51 | +$0.59 / +$1.01 | +$0.36 / +$1.01 |
| $150 | +$4.72 / +$5.42 | +$3.26 / +$3.93 | +$1.08 / +$1.70 |
| $300 | +$10.19 / +$11.28 | +$7.28 / +$8.30 | +$2.91 / +$3.84 |
| $800 | +$28.43 / +$32.55 | +$20.66 / +$24.55 | +$9.01 / +$12.55 |
| $2,000 | +$72.19 / +$89.55 | +$52.77 / +$69.55 | +$23.64 / +$39.55 |

Every cell is positive. Barn card at 4.5% is the thinnest line; if board relationships need it lower, 3.5% card / 1.5% bank is still positive from $150 up but negative at $50 to $100 card, so the $2.00 minimum would need to become $3.00 there.

## What this retires and what it keeps

- Retires the provider fee tiers (2.0 / 1.5 / 1.0%), the $40 cap, the 2% ordinary ceiling and the negotiated enterprise 0.5 to 0.75%. One rate per surface, no per-provider assignment. The Fee tiers admin tab goes.
- Retires the barn 0.75% / $25-cap schedule.
- Keeps: fee-inclusive presentation everywhere; Option C refunds; $25 returned-payment fee on ACH; the $10 floor on trainer packages; clinical export never depends on a plan.
- Refunds: Stripe keeps processing fees on refunds, so Option C's retained fee is what covers the cost of a refunded sale. Disputes at $15 are covered by the 4.3.1 allocation.

## Competitiveness references (approximate, from general knowledge, for orientation not citation)

Service marketplaces all-in: Etsy about 9.5% + 25c; Gumroad 10%; Patreon 8 to 12% plus processing; Substack 10% plus processing; Rover 20%. Scheduling and practice software: Square Appointments processing only 2.6% + 10c with $0 to $69 plans; Jane, Mindbody and similar charge a monthly plan plus about 2.9% + 30c. Barn software (BarnManager, Stable Secretary, Paddock Pro) passes Stripe processing through on top of a subscription.

## Decisions requested

1. Accept the schedule as tabled, or amend any rate.
2. Minimum fee $2.00 on every surface and rail.
3. Fee-inclusive, buyer-paid presentation on provider and barn invoices, as on trainer packages.
4. Tiers, caps and the enterprise rate retired.

On acceptance the session records FD-2026-09-28-39, Cowork writes the cross-surface terms addendum, and the fee derivation for provider and barn invoices is built on the trainer-package pattern (proceeds in cents, fee rounded up, minimum applied, rail chooser, settlement gate).
