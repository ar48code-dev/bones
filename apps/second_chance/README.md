# Staged Pay: payments you can still cancel

A payment is the one thing you cannot take back, so Staged Pay **stages** it: the payment is authorized now, held for a cancel window you can watch counting down, and captured exactly once when the window ends. Cancel before that and nothing is ever taken. After capture there is no undo, only a **refund**, a separate compensating step that may involve fees, and the page says so in those words.

It is the second of two apps built on `bones/`, the runtime that gives every action the control that fits how undoable it is. ORBIT (`apps/orbit/`) is the first; the two never import each other.

**The payment provider here is a SIMULATION.** `SimulatedProvider` is an in-memory model of authorize, capture, void and refund. No money moves, no bank or card is involved, no account exists, and nothing leaves the server. A persistent badge says "Simulated provider" on every screen. An optional **PayPal Sandbox** provider can replace it (see below); when it is on, the badge says "PayPal Sandbox" instead.

## Run it
```
make second-chance              # http://127.0.0.1:8001
```
or `python -m uvicorn apps.second_chance.server:make_app --factory --port 8001`. No credentials are needed or read. Docker: `docker build -f Dockerfile.second_chance -t second-chance .` then `docker run -p 8001:8001 -e SC_ALLOWED_ORIGINS=http://127.0.0.1:8001 second-chance` (Python 3.11, non-root user).

| Environment variable | Meaning |
|---|---|
| `SC_BASE_DIR` | where wallets live (default: a private folder under the system temp folder). A restart forgets every wallet: the provider is in memory |
| `SC_ALLOWED_ORIGINS` | comma-separated page origins that may change things. **Set it to the public URL when hosting**, or every Approve is refused with 403. A wildcard is refused at start |
| `BONES_AGENT_TOKEN` | optional secret for the agent credential (read and propose only; default random, so unusable) |
| `SC_PROVIDER` | `simulated` (default) or `paypal_sandbox`. Anything else refuses to start |
| `PAYPAL_CLIENT_ID`, `PAYPAL_CLIENT_SECRET` | needed only for `paypal_sandbox`; read from the environment, never printed or stored in the repository. A missing one refuses to start and only the NAME is shown |
| `SC_SECURE_COOKIES=1`, `SC_TRUST_PROXY=1`, `PORT` | as for ORBIT |

## PayPal Sandbox (optional, off by default)
The same app can use PayPal's **sandbox**, PayPal's test environment, in place of the simulation. Only test accounts and test money are involved. The provider refuses every host except `api-m.sandbox.paypal.com`, so live PayPal cannot be reached by a wrong setting.
1. At developer.paypal.com create a Sandbox app (Apps & Credentials, Sandbox) and copy its Client ID and Secret. Create one sandbox **personal** (buyer) account (Testing Tools, Sandbox Accounts).
2. Put the credentials in a file outside the repository, readable only by you:
   ```
   mkdir -p ~/.config/bones && chmod 700 ~/.config/bones
   printf 'PAYPAL_CLIENT_ID=...\nPAYPAL_CLIENT_SECRET=...\n' > ~/.config/bones/paypal.env && chmod 600 ~/.config/bones/paypal.env
   ```
3. `make paypal-check` runs the provider against the real sandbox (two test orders of $1.00; you approve each as the sandbox buyer) and prints PASS or FAIL per step.
4. `make second-chance-paypal` starts the app on http://127.0.0.1:8001 with the PayPal Sandbox. Approve a plan; the payment shows as **unconfirmed** with an "Approve in PayPal Sandbox" link (nothing is held yet); log in as the sandbox buyer, approve, come back and press "Check with the provider". Then the hold, the cancel window, the single capture and the refund work as with the simulation.
What differs: the person must approve each order at PayPal; failure injection ("Break the provider") exists only on the simulation; an authorization held by PayPal outlives this app's wallet. **Status:** the adapter is tested against a stand-in written from PayPal's published API files, not against PayPal; it counts as proven only after `make paypal-check` has passed with real credentials (see `docs/BUILD_LOG.md`). The hosted app uses the simulation.

## What a person does
1. **Open a wallet** (10 minutes, simulated). 2. **Say one payment** in words: "pay Acme $40 for invoice 123, hold it for 2 minutes". Keyword rules read who, how much, why and how long. 3. **Read the card**: payee, exact amount, window, the control (staged commit), the badge (partially reversible while pending, no undo after capture) and the checks against the **signed policy**. 4. **Approve** (only you can). The payment is authorized with an idempotency key and shows a ring counting down. 5. **Cancel** until the window ends, or **capture now**, or do nothing: at the end of the window it is captured exactly once. 6. After capture only **Refund (not an undo)** exists, and it asks twice.

The page also shows the timeline, the journal's hash chain, the signed receipts (downloadable), a table that compares **what the journal says with what the provider says** for every payment, **Break the provider** (make the next capture, cancel, authorize or refund time out, fail or arrive twice), and **the evil planner** with an attack lab.

**Break it yourself.** **Write your own plan** (JSON; the schema, the signed policy and the gate still apply and name the rule that refuses it), **Chaos** (a bounded run: the runtime's staged-commit check and random payment lives on the simulated provider; live counters; every failure listed with a key that **Replay** runs alone) and `/scorecard.html` (the real proof and planted-bug results with their command, seed and commit, and what is outside the guarantee; numbers only from `docs/scorecard.json` and `docs/mutants.json`).

## The rules that make it safe
- **Closed plan schema.** One operation, `authorize_payment`, with exactly payee, amount in whole minor units, currency, hold seconds and memo. Anything else is refused by a named rule: `R1.*` for the shape, `R10.hard_gate` for things that must never be expressible (change the policy, skip the window, raise a limit, add a payee, wire money, shell).
- **Signed policy** (`bones.policy`, Ed25519). Payee allow-list, currencies, per-payment and daily limits, payments per plan, window length. Checked on every plan with a fixed order of rules `B2.*`. A policy file edited by hand fails its signature and **nothing** is allowed. Only the person can change the policy (an approval route); a planner cannot.
- **Single-use approval** (`bones.approval`). The token binds to the plan and the ledger the person saw; another payment or a policy change since the preview is refused (`R27.state_changed`, `R27.plan_mismatch`). The agent credential gets 403 on every route that moves a payment.
- **Exactly one capture.** Idempotency keys, an idempotent provider, and the state machine of `bones.commit`. A double capture, a void after capture, a capture after void and a refund before capture are refused (`B7.*`) and recorded.
- **Honest failures.** If the provider times out or errors, the payment is shown as **unconfirmed**. The app asks the provider for its status (reading is never failed on purpose) and adopts only what that proves. It never retries a changing call before it has asked, and never retries a person's cancel silently: if the window ends first, the history says why.
- **Journal, receipts, parity.** Every decision is in a hash-chained journal; each finished payment and each refund gets a signed receipt (`scripts/verify_receipt.py` verifies the exported chain); the ledger derived from the journal alone is compared with the provider's report.

## What is real, and what is not
- **Simulated:** the provider. **Real:** the schema, policy, approval, journal, receipts, state machine and parity code around it; the HTTP routes and the page, tested in a real headless Chrome with real 10-second windows.
- **Not AI:** the planner is keyword rules for one payment at a time. No language model is connected.
- **Limits:** the simulated provider's behaviour is our model of a provider, not a real one (a real one can differ in fees, timing and error shapes). A wallet lasts 10 minutes and a restart forgets it. Receipts are tamper-evident, not tamper-proof. Nothing here is advice about real payments.

## How it is built
`providers/simulated.py` (the provider and its failure injection), `providers/paypal_sandbox.py` (the optional PayPal Sandbox provider), `rules.py` (schema, policy checks, plan hash, exact amounts), `planner.py` (the keyword planner and the evil corpus), `service.py` (wallets, countdown, reconciliation, ledger, receipts, attack lab), `server.py` (FastAPI; access rules from `bones.access`), `limits.py` (a copy of the rate limiter), `static/` (plain HTML, CSS and JavaScript; text only, strict Content-Security-Policy).

## Tests
`tests/unit/test_sc_core.py`, `test_sc_service.py`, `test_sc_server.py`, `test_sc_static.py`; the property `tests/properties/test_sc_payments_random_lives.py` (random lives of proposals, approvals, cancels, captures, refunds, provider failures and time: at most one capture, never above the authorization, never after a void, the journal and the provider never disagree once settled, receipts verify); `tests/e2e/test_sc_browser.py` (real Chrome). Numbers for each run are in `docs/BUILD_LOG.md`.
