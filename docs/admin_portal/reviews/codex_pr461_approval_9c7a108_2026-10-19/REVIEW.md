# Codex delta-2 review — PR #461 / P01-F (ADM-008)

**Verdict: APPROVED at `9c7a108ccfdf061668b7fa902d51ffb5c876c36c`.**

19 October 2026. Technical review of this exact head, including the delta from `77e2f1f6617649103a7c231998589a30bce0665f`. The three previous blocking findings are resolved. No additional blocking defect was established in the demonstrated producer paths. The item-discount limitation below remains explicit; approval does not validate arbitrary combinations of discounts.

This is not Founder acceptance of P01-F, ADM-008 completion, APG-01 closure, population-field/backfill completion, staging verification, permission to resync customer data, or production authorization. No GitHub review, merge, provider operation, or staging action was performed by this review.

## Identity and current GitHub state

| Item | Independently checked |
|---|---|
| PR | https://github.com/rianray2012-coder/EquineSync-V5/pull/461 |
| Head | `9c7a108ccfdf061668b7fa902d51ffb5c876c36c` |
| Tree | `73db0501d577d28bd75b61c290d5ac98bdc5e74a` |
| Base and current main | `9d6f2972effd4c02c215e8f4c012ec774c60c539` |
| Final snapshot | 19 October 2026, 13:22 UTC; exact head/base unchanged |
| GitHub | OPEN, MERGEABLE, BLOCKED, REVIEW_REQUIRED; auto-merge null |
| Checks | All six reported checks successful; all three checks returned by `gh pr checks --required` passed |
| Delta | 14 authored files and 28 members of the previous review pack |

The six reported checks are the two backend checks, frontend component tests, frontend build, Vercel, and Vercel preview comments. GitHub's required-check query returned the two backend checks and frontend build. These are distinct observations, not six required checks.

Source was extracted from Git into a disposable directory. Every delta file was checked against its exact-head Git blob. The shared checkout was not changed. The stored previous pack verifies 27/27 hashes and all 28 members match the resident original, including its manifest. The P01-F build-record checksum verifies. The backlog retains 54 unique tasks, 27 columns, CRLF and complete gate membership. Authored whitespace is clean with the CRLF allowance and review archives excluded.

## Blocking-finding dispositions

| Finding | Disposition | Independent evidence |
|---|---|---|
| R-461-D01: expanded Customer persisted as `stripe_customer_id`, breaking detail and lookup | **Resolved** | All six persistence sites now normalize to the ID. Twelve string/expanded-input cases cover checkout, created, updated existing, updated bootstrap, invoice upsert and failed invoice. The subscription cases exercise real account-subscription synchronization, string-ID lookup and the actual billing-detail endpoint body. Expanded fields and the synthetic marker are absent. Nine additional `_ref_id` controls pass. The resync probe uses the pinned Stripe SDK through a local synthetic HTTP transport. |
| R-461-D02: inappropriate customer fallback after a subscription coupon is found inapplicable | **Resolved for the reported case and demonstrated paths** | The attached subscription scope is selected before product applicability. A 10,000-cent price, attached coupon restricted to another product, and a separate customer coupon now yields zero recurring discount and 10,000 cents actual. Controls retain customer inheritance when no attached discounts exist, subscription precedence, nonrecurring-coupon behavior, unknown stacked scopes, unexpanded item coupons and repeating expiry. See N-461-D2-01 for the broader item/customer claim. |
| R-461-D03: subscription counts labelled as workspace counts, global counts labelled USD | **Resolved** | The response declares count grain. Both surfaces label population counts as subscription rows classified through their billing workspace, expressly not unique workspaces/customers. Zero/unknown counts are separated from USD values. Six independent surface scenarios cover two subscriptions in one workspace, EUR zero, EUR unknown discount, missing currency, EUR past-due and conditional EUR past-due. |

The original seven findings remain addressed within their recorded limits. The contract probe again checks business rather than purchaser classification, unknown instead of assumed customer classification, independent unknown facts, separated conditional value, 100,000/100,001-row completeness, batched workspace joins, exhaustive catalog reads and the independently calculated 65,482-cent fixture subtotal. The delta adds count metadata without changing that arithmetic/classification implementation.

## Independent verification

| Run | Result | Scope |
|---|---|---|
| P01-F, P01-G, six-month billing, store subscription source model, service-register/doc guards | **130 passed, 0 failed, 0 skipped** | Exact extracted source; local test environment. P01-F's isolated-Mongo cases ran. Four deprecation warnings. |
| Recurring KPI, unavailable KPI, recurring billing-dashboard Jest suites | **3 suites, 16 passed**, no failures or skips | Serial CI-mode run on the exact source, existing local dependencies. |
| Customer-ID probes | **12 persistence cases + 9 helper controls** | In-memory collections; actual SDK serialization via local transport; real account sync and endpoint function. Dunning side effect stubbed. Not a live HTTP or provider test. |
| Discount probes | **9 cases/control receipts** | Offline producer + contract; includes the bounded latent item/customer case below, not nine live-provider confirmations. |
| Surface probes | **6 scenarios passed** | Exact React fragment rendered through ReactDOMServer and billing helper functions; not a browser screenshot or deployment. |
| Contract counterexamples | Passed | Offline, including exhaustive 100,001-row inventory. |
| Primary reruns of delegate probes | Identical JSON receipts | ID, discount, surface fixture and surface renderer receipts compared structurally. |

The full backend suite, full frontend suite, frontend production build and builder's 128 local-API cases were not independently rerun here. Their reported results are not added to these counts. Current-head CI provides separate build and component-suite evidence.

## Non-blocking notes and limits

### N-461-D2-01 — item/customer precedence is not established by the corrected subscription case

`backend/routes/subscriptions_webhook_handlers.py:276`–285, the item case in PR-17 (`backend/tests/test_recurring_revenue_p01f.py:674`–677), and `PACKET_P01-F_ADM-008.md:195`–204 additionally say an item-only discount suppresses customer inheritance. Do not treat that assertion as verified Stripe behavior.

Stripe documents customer inheritance in terms of the subscription-level discount field and describes item discounts as preceding subscription discounts. Those descriptions do not establish the additional item-only override rule. The pinned SDK comments agree with these descriptions. [Subscription creation](https://docs.stripe.com/api/subscriptions/create), [Subscription item object](https://docs.stripe.com/api/subscription_items/object).

The offline probe with a fully expanded 10% item coupon, empty subscription discounts and a 20% customer coupon reports 9,000 cents actual. That is a latent helper-contract issue: the customer scope has been discarded without establishing that it is ineffective. The safe bounded treatment of the combined case is unknown, unless its effective parent scope and composition are independently established. This review does not claim a live invoice with a particular alternative amount.

**Why this is non-blocking here:** the current modern resync's declared expansions leave the nested item coupon as an ID, and the demonstrated input reports `unknown:item_coupon_unexpanded`. A current provider response or configured webhook version supplying the fully expanded problematic item shape was not established. The wrong helper-level assertion is not counted as provider evidence, and the approval does not expand supported item-discount coverage.

Record this as a follow-up and keep it visible before packet acceptance. Before enabling or claiming fully expanded item-discount valuation, make item plus inherited customer discount unknown (also when the needed customer scope is unobserved), replace the item-override test with that boundary, and narrow the code/packet wording. Add controls for observed-empty customer, observed nonempty customer, and unobserved customer. Preserve the passing original subscription-coupon case. Do not implement general stacking merely to close this note.

### N-461-D2-02 — persistence inventory wording

The builder handoff and build record say seven `stripe_customer_id` writes. The AST/source inventory finds **six** normalized persistence sites. The payment-intent branch contains a customer-ID lookup, not a seventh persistence write. At the next substantive records touch, correct the count and the packet's payment-intent-mirror description. No additional runtime mutation is requested by this note.

### N-461-D2-03 — fixture-table grain wording

`APG-00_FIXTURES.md:127` still says population coverage is “at the workspace grain.” The classification is workspace-based, but those 23/2/2 counts are subscription rows. Use “all 27 subscription rows, classified through their billing workspaces,” matching the repaired UI and contract. This is a wording correction; the values and fixture arithmetic stay unchanged.

Carry the notes and this pack with the next substantive records/follow-up work. A pack-only or wording-only push is not required before merging the reviewed head. A new code change, rebase or push still requires review of its new head.

## Next step for the builder

Immediately before arming, recheck the full head, base/current main and required checks. If they still match this report and checks pass, the standing process permits squash auto-merge pinned to `9c7a108ccfdf061668b7fa902d51ffb5c876c36c`, with the Founder's GitHub approval last. If main or head changes, return the new head for review; approval does not carry forward.

After merge, verify the merged tree against this exact head and record the actual merge SHA. Store this pack with the next substantive records touch. Founder acceptance, the deferred discount limitation, publication/population requirements and deployment authority remain separate.
