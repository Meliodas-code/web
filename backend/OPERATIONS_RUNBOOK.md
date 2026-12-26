# Sorcerer Intelligence — rollout and operations checklist

This runbook covers the safe hand-off from the current feature branch to a later bot deployment. It does not configure Discord credentials, create secrets, merge branches, or deploy the application.

## Current verified state

- Backend parser, repository, service and analytics core are in `feature/sorcerer-intelligence-core`.
- Supabase migrations for W/F/L semantics, atomic message persistence and atomic unknown-emoji discovery have been applied and verified on the linked project.
- Backend tests and the Vite build passed on the latest recorded feature-branch commit.
- No real Discord messages have been ingested yet; analytics and predictions therefore have no live market sample.
- The daily analytics workflow is intentionally gated for scheduled runs by `vars.SI_ANALYTICS_ENABLED == 'true'`.
- The feature branch has not been merged into `main` and no production deployment has been triggered.

## Before the Discord adapter is run

- [ ] Implement the adapter using `BOT_IMPLEMENTATION_PROMPT.md` and `ADAPTER_CONTRACT.md`.
- [ ] Use an official Discord bot account, Python 3.11+, and `discord.py`; never use a userbot.
- [ ] Rotate any Discord bot token that has ever been pasted into a chat, issue, commit, log or other shared location. Store the replacement only in the trusted runtime's secret manager. Never send it in chat or commit it.
- [ ] Configure the bot runtime with `DISCORD_TOKEN`, `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`. Keep the service-role key exclusively on the trusted backend; it must never be in Vite variables or browser code.
- [ ] Enable only the required Discord intents and channel permissions. Do not grant Administrator.
- [ ] Confirm the adapter calls the core service methods and does not parse messages or write directly to Supabase.

## Outage recovery

- [ ] Keep `DISCORD_RECOVERY_ENABLED=false` for the first live run unless recovery is explicitly needed.
- [ ] If enabled, begin with a 24-hour lookback and a 500-message per-channel cap; never exceed the hard 1000 cap.
- [ ] Confirm recovery scans oldest-to-newest and do not overlap with another scan.
- [ ] Confirm a scan that hits its cap is reported incomplete and never runs deletion reconciliation.
- [ ] Confirm only a complete scan compares stored non-deleted candidates with Discord history; a stored message is soft-deleted only after Discord returns definitive NotFound from `fetch_message`.
- [ ] Confirm W/F/L recovery sends current counts, including zeros, with a UTC capture timestamp.
- [ ] Remember that messages created and deleted entirely during downtime cannot be recovered from Discord history.

## Prediction evaluation recovery

- [ ] Confirm the daily output includes `prediction_evaluation.failed`.
- [ ] If the daily job fails because evaluation rows failed, inspect the Actions
  logs and correct the underlying database/connectivity/permission issue.
- [ ] Re-run the workflow after the issue is corrected. Failed rows remain
  `PENDING`; successful rows are not overwritten by concurrent workers.
- [ ] Evaluation processes at most 1000 pending rows per run and reports
  `has_more` when the batch limit is reached.
- [ ] Verify evaluation uses the audited official value at exact maturity and
  ignores value changes recorded after that maturity.

## W/F/L and analytics partial-failure recovery

- [ ] Treat `RETRY_ANALYTICS` as an incomplete event, even though its message
  or reaction snapshot may already have been persisted.
- [ ] Retry the original idempotent event within the adapter's bounded policy;
  for W/F/L preserve the original gateway `captured_at`.
- [ ] Check the `analytics_refresh.units_failed` count in service results.
- [ ] Confirm incremental refresh continues after one unit fails.
- [ ] Confirm the daily full reconciliation reports `PARTIAL` and the GitHub
  Actions job fails visibly when one or more units cannot be published.
- [ ] Re-run the daily workflow after fixing transient connectivity or schema/
  permission issues; never interpret a partial publication as success.

## Durable pending-message recovery

- [ ] Confirm the adapter calls `service.reprocess_pending_queue(limit=200)`
  after startup and periodically (recommended every 60 seconds).
- [ ] Confirm a row remains `PENDING` when parsing/discovery persistence fails
  after the initial message save, and that a later pass can process it.
- [ ] Confirm one failing message does not block later pending messages.
- [ ] Keep `REVIEW` separate: only rerun the manual review queue after a
  verified emoji mapping or other owner correction.
- [ ] If the initial message save fails before a row exists, retain/retry the
  gateway event and use bounded Discord history recovery after non-resumable
  reconnects. Never acknowledge a raised service call as success.
- [ ] If incremental analytics fails after parsing commits, use the daily
  analytics reconciliation as the backstop.

## First controlled ingestion

Use a small, supervised test in the configured channels:

1. Send one known trade listing with mapped unit emojis and a clear FOR separator. Confirm the message is stored and parsed as `OFFER`.
2. Send a listing containing an unknown emoji. Confirm it remains in `REVIEW` and appears in emoji discovery for manual mapping.
3. Map that emoji in Supabase, verify it, and call `service.reprocess_review_queue(limit=200)`. Confirm the message is reprocessed without inventing either side.
4. Send one completed-trades report. Confirm it is stored as `AGREEMENT`, not `TRADE_CONFIRMED`.
5. Add/remove the configured W/F/L reactions and confirm the adapter sends current reaction counts, not deltas. Confirm these reactions do not write to `unit_votes`.
6. Edit and delete a test message. Confirm old unit associations are recalculated and deleted messages no longer contribute.
7. Confirm no bot event changes `units.valor` or `unit_votes`.

Do not treat this smoke test as evidence of market-wide prediction quality. The minimum sample is currently 10 distinct offer messages per unit; W/F/L sentiment requires at least 5 reactions.

## Analytics workflow activation

The scheduled workflow runs at 03:20 UTC only after the feature is merged into the default branch and the repository variable `SI_ANALYTICS_ENABLED` is exactly `true`. It also requires Actions secrets `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`.

- Keep the variable unset/false until the backend adapter and first ingestion checks are accepted.
- Manual `workflow_dispatch` bypasses the scheduled-run gate. Do not manually dispatch it until both Supabase secrets are configured and a controlled run is intended.
- The frontend uses only the public anon key and reads active, non-expired rows with sufficient data.

## Release gate

Before merging or deploying, review the complete diff against `main`, require both backend tests and web build to pass, inspect Supabase RLS/advisors, verify all runtime secrets are stored outside source control, and explicitly approve the release. A green build alone is not approval to merge or deploy.

## Stop / rollback

If the adapter behaves unexpectedly, stop its process first. Disable the scheduled analytics variable if necessary. Preserve database records for diagnosis; do not delete message history, trades, emoji discoveries or prediction history as a quick rollback. Revert the adapter or feature changes on a separate reviewed commit, then rerun backend tests and the web build.


## Supabase failure handling

- [ ] Treat thrown transient API/connection errors as retryable only through the
  bounded core retry policy; do not retry permission, schema or validation errors.
- [ ] Confirm the adapter does not mark a Discord event complete when a service
  call raises, and that recovery can replay the event in order.
- [ ] Do not add generic retries around non-idempotent INSERT operations.
- [ ] W/F/L snapshots use an idempotent RPC and generated UTC-second key;
  confirm stale/out-of-order observations do not replace newer counts.
- [ ] Analytics publication uses one transactional RPC per unit. If a worker
  stops, rerun the same daily calculation; same-day publication is idempotent.


## Atomic analytics publication

- [ ] Confirm migration `20261226020000_sorcerer_analytics_atomicity.sql` and
  `20261226021000_sorcerer_analytics_expiry_alignment.sql` are applied.
- [ ] Daily analytics must publish through `si_publish_unit_analytics(...)`;
  do not restore the former sequence of individual table writes.
- [ ] The RPC is transactional and same-day idempotent. Verify one market
  history row, one statistics row, one active prediction, one pending
  evaluation and one active recommendation per unit/day after a rerun.
- [ ] Keep execution restricted to `service_role`; the function is
  `SECURITY INVOKER` and must not be exposed to anon/authenticated.
- [ ] Never let analytics write `units.valor` or `unit_votes`.


## W/F/L snapshot deduplication

- [ ] Confirm migration `20261226030000_sorcerer_reaction_snapshot_idempotency.sql` is applied.
- [ ] The adapter must send the current full W/F/L count and the UTC timestamp captured when the gateway event arrived.
- [ ] Duplicate events in the same UTC second update one snapshot row; an older out-of-order event returns `STALE` and must not trigger analytics refresh.
- [ ] Source message existence, channel match and deletion state are rechecked inside the RPC.
- [ ] Do not insert directly into `trade_reaction_snapshots`; use the core repository method.
