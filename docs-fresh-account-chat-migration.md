# Fresh Chat identity rollout
Engine creates a central credit account only after independently verifying the
Fresh Account profile (stable user ID + verified status) via its existing
WordPress service. An existing Engine account with a separate local password
must be linked using the existing Engine login/link flow. Never merge by email.
The new dedicated Chat endpoint creates a Fresh Key binding to the existing
Chat ID and migrates a previous local reporting marker without changing job IDs.
No credits are granted, no passwords copied, and no existing ledger altered.
Existing local Chat users prove both their local login and verified central SSO.
The Chat migration CLI reports pending local/conflict accounts and provisions
already verified central users on request. No work tool activation is required.
