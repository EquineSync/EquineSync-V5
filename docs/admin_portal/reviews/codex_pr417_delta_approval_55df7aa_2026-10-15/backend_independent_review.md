# PR #417 backend delta review at 55df7aa

Reviewed exact head `55df7aaae07fbadb73a48d8cccdeb724f1c26cf9` against prior reviewed `6af0294`. No blocking backend findings in this delta.

## Dispositions

- **R-417-01 resolved.** `integrations.py:99-105` and `174-180` select the producer's `STATUS_OK` and sort by `processed_at`. The actual finalizer (`subscriptions_webhook_handlers.py:359-371`) writes that terminal status and timestamp. The response now separates handler completion (`observed.last_valid_observation_at` / `last_processed_at`) from the selected row's event-created timestamp (`last_successful_event_at`), at `integrations.py:129-144` and `187-201`. The independent probe deliberately reversed event creation and processing order and confirmed both slugs select the latest completed event. Eight producer status values were checked on both slugs: only `ok` produces healthy, the two replay statuses produce attention, and other outcomes do not masquerade as successful processing. Read failure still prevents healthy.
- **R-417-03 resolved.** `_observations.py:74-88` returns null `_data_through` with zero successful reads while retaining `_generated_at`. All-failed KPI, subscription-health and the three report responses independently returned null data-through and correct 0/N coverage. Successful reads remain observations even when their values are genuine zero. The cache path at `dashboard.py:201-213` retains original timestamps on a valid cache hit; after expiration an all-failed computation is returned with null freshness and is not cached; a following successful computation recovers immediately.
- **N-417-01 subscription-health correction works.** `dashboard.py:233-288` applies the same null/named-failure/coverage contract to all 12 reads. Independently verified subscription-collection failure gives 10 null counts and two independently observed webhook zeroes; a single apple-provider query failure gives only `provider.apple` null and 11/12 coverage; total failure gives 0/12 and unknown data-through. Existing query predicates and role gate are unchanged.

## Independent evidence

`probe.py` runs the real router and actual webhook finalizer against fixture collections. It contains **31 passing cases**, recorded in `probe_results.json`. Every socket connect is blocked and environment is replaced with explicit synthetic test configuration. No app startup, provider API, staging/database calls, source edits, git changes or PR actions occurred. Checkout remained clean.

The parent reviewer owns aggregate pytest/component suites, browser checks and records review; this evidence does not claim those executions. Builder mutation counts were not repeated here.

## Limits retained

- No durable last-good history is introduced for metrics; after all reads fail, freshness is honestly unknown. Partial metric freshness describes surviving successful live reads, not failed reads or a transactional Mongo snapshot.
- Integration healthy means the stated local ledger observations and retry counts meet the implemented rule. It does not prove present provider availability or external delivery.
- Background job configuration remains a declared intent, not effective worker state. The new basis text at `integrations.py:208-219` states this limitation and no job heartbeat is claimed.
- This is a bounded source/local check, not Founder acceptance, ADM-009 completion, APG-01 closure, deployment or release authority.
