# Kraken Equity History

The Trading Stage has an explicit **Check Kraken Equity** action. It reads the
account balance, prices non-USD holdings with fresh Kraken USD bids, then reads
the Kraken spot ledger over a bounded window. No order is submitted and no
background polling is started. The API key needs **Data - Query ledger entries**
in addition to the existing Limited Live read/trade permissions. Kraken's
ledger endpoint returns up to 50 entries per page and supports cursor paging;
the client rejects missing error/cursor metadata, conflicting IDs, repeated
IDs/cursors, and windows exceeding its 20-page safety bound.

An opt-in **Collect read-only equity checks automatically** toggle uses the
same validation path roughly every 55 minutes while the app is running. It is
off by default, requires Kraken credentials in the vault, skips when the last
successful checkpoint is recent, and waits at least five minutes before
retrying a failed attempt. Manual and scheduled checks cannot overlap. Turning
the toggle off stops future scheduled attempts; an already-running read may
finish. Failed checks save no checkpoint. This collector makes no trade or
order-validation request and does not change the `risk_authoritative` value.

The ledger request includes the full second containing the balance observation.
Any returned entry later than that observation rejects the checkpoint instead
of silently omitting the last fractional second. This is still not an atomic
balance-and-ledger read; an event not returned by Kraken cannot be ruled out.
The app reads balances again after ledger paging and discards the checkpoint if
any asset total or available balance changed. An exchange request failure also
discards it. It then reads the same ledger window again and rechecks balances;
an added, removed, or changed event discards the checkpoint even if offsetting
activity leaves balances equal. This doubles the bounded ledger read and still
does not make the requests atomic. Equal reads cannot prove that no activity
occurred between them, so this remains advisory evidence only.
Ledger paging is limited to the newest 25-hour evidence window once the first
checkpoint ages out. Previously recorded events inside the overlap must still
be present and unchanged. Older ledger events remain stored for audit, but are
not re-fetched indefinitely; a gap or missing event in the current window
still invalidates the new checkpoint.
New checkpoints also retain the ID, type, asset, amount, and time of trade
ledger events. A later overlapping check rejects a missing or changed event,
including a trade. Older checkpoints are not retroactively given this evidence.

Only USD/ZUSD deposits and withdrawals are treated as external cash flows.
Trade entries are not external flows. Transfers, adjustments, staking entries,
non-USD deposits/withdrawals, malformed values, and missing previously seen
flows block the entire checkpoint transaction. Exchange flow IDs are unique and
immutable across repeated checks. These records do not use the manual deposit
tracker, paper portfolio, or ordinary portfolio chart snapshots.

After two successful checkpoints, the app can display an **observed**
cash-flow-adjusted change: latest equity minus first equity minus external USD
flows between those observations. This is not a return percentage, a daily-loss
limit, a tax calculation, or an authoritative drawdown series. Snapshot and
ledger requests are not atomic, and additional coverage/continuity checks are
needed before this history may inform a live risk decision. The `risk_authoritative`
field remains false, and Limited Live remains locked even after successful
checks. Do not add the ledger permission or enable live orders merely to test
this feature.

The 24-hour coverage report requires a checkpoint no more than five minutes old,
a checkpoint within one hour before the 24-hour baseline, no gap over one hour,
and ledger coverage back to that baseline. Only then does it display sampled
cash-flow-adjusted daily loss and peak-to-trough drawdown. These observations
can miss intrahour price moves and are not risk-authoritative; the live order
gate still receives no daily-loss or drawdown baseline.
The report also exposes the exchange-observed starting equity and the highest
cash-flow-adjusted observed equity as explicit sampled baselines. If coverage
is incomplete, both values are unavailable. Readiness reports whether the
missing evidence is checkpoint coverage or the remaining non-atomic and
intrahour uncertainty. These values are not verified risk baselines and do not
unlock Limited Live.

Reference: [Kraken Get Ledgers Info](https://docs.kraken.com/api-reference/account-data/get-ledgers-info)
and [Kraken Get API Key Info permissions](https://docs.kraken.com/api/docs/rest-api/get-api-key-info).
