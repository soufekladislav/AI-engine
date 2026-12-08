# P0.1 – Fresh Chat uses the existing Engine credit account

Draft, disabled by default. Existing Fresh Account external ID is the only supported
mapping for this first pilot. Missing/disabled/unverified account or zero credits
blocks the paid model request; never match by email. Local testers need a separate
verified account-linking workflow before turning the flag on for all users.
No retroactive billing. Advisor still uses its existing website connector.

The dedicated Chat service key authenticates the backend. The Engine resolves the
user account, creates a stable billing attribution connector (no key exposed),
uses existing reserve/settle, and deduplicates paid synchronous requests by
account + Chat user + request UUID across text/search. Existing pricing, ledger,
topups, provider routing and invoice paths are unchanged.

Deploy Engine first, then compatible Chat UI; test in staging with small credit,
two accounts, zero balance, text/search, repeated IDs, provider failure, and
Advisor. Enable FRESH_CHAT_CUSTOMER_BILLING only after acceptance. Disable to
restore the previous unbilled pilot behavior; avoid using that fallback publicly.
Check production account link, settlement receipts and actual credit movements.
No production acceptance is claimed by this draft.
