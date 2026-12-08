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

## Production pilot (0.8.8)
Keep the existing dedicated Chat service key. Use FRESH_CHAT_CUSTOMER_BILLING=true
and FRESH_CHAT_CUSTOMER_BILLING_FRESH_IDS=<verified Fresh Account user IDs,
comma separated> to test selected accounts only. This is the Fresh Crackers ID
shown in Fresh Chat Superadmin, not the local Chat ID or Engine UUID. All other
users keep prior unbilled behavior temporarily. Empty list with billing=true
activates charging for everyone and rejects accounts without verified mapping.
Do not use the unbilled mode permanently. A false billing flag switches the
pilot off without deleting credits or undoing transactions. Advisor unchanged.
