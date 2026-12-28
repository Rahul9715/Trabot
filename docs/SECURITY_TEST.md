# Security test, 28 December 2026

Tested by Claude (AI) on a local copy of `main` (c0f1e12), then again after the fixes in this change. This is not an independent review by a security firm. No outside service was tested: not Oracle, Tailscale, Upstox, Alpaca or GitHub.

"Shown" means the attack was carried out against the running app. "Code" means it was found by reading.

| # | Problem before | Risk | Found by | Now |
|---|---|---|---|---|
| 1 | No login: anyone who could reach the API could start the bot, release the kill switch and read the ledger | Critical | Shown | Every path needs a signed-in session, except the login itself and `/api/health` |
| 2 | Another website open in the same browser could release the kill switch | High | Shown | Writes and WebSockets from other sites are refused |
| 3 | A daily loss limit of `Infinity` was accepted, which switches the limit off | High | Shown | Refused everywhere, along with NaN and overflowing numbers |
| 4 | Closing a trade at `Infinity` made the status, account and orders pages fail until a restart | High | Shown | Refused; prices and amounts have upper bounds |
| 5 | Parallel orders passed the open-position limit: 2 were accepted with a limit of 1 | High | Shown | Limits are checked and the order recorded as one step |
| 6 | Parallel closes of one trade could count its profit or loss more than once | High | Test with a slowed ledger | One close succeeds |
| 7 | Any website could read the live price stream | Medium | Shown | Needs a session from the same site, and stops at sign-out |
| 8 | Text in the backtest `interval` or date fields could point a request carrying the Upstox token at other Upstox pages | Medium | Shown with a fake broker | Only known intervals and real dates are accepted |
| 9 | Upstox sign-in requests never expired and were not tied to a person | Medium | Code | They last 10 minutes, work once, and only for the session that started them |
| 10 | Request size was unlimited (a 40 MB body was read) | Medium | Shown | 1 MB limit, 20 MB for backtest candles, 8 KB for the login |
| 11 | Most control changes went ahead when the audit ledger was broken | Medium | Code | Refused. Stop, kill switch, halt and revoking approval still work |
| 12 | Exported CSV cells could run as spreadsheet formulas | Low | Shown | Such cells are quoted |
| 13 | API documentation was open; the live-order acknowledgement travelled in the URL | Low | Shown / code | Documentation is off; the URL parameter is gone |
| 14 | Search results could contain links that are not web pages | Low | Code | Only http and https links are kept |

Also checked: no known vulnerabilities in the installed Python or npm packages (`pip-audit`, `npm audit`), and no API keys in the Git history (pattern search only).

## Attacks tried on the login

Forged cookies, path tricks (`//api/status`, encoded characters, trailing slashes), spoofed proxy headers, reusing a code, using one code eight times at once, guessing, taking a copied cookie after sign-out, setting up a second login, and hiding `Infinity` in UTF-16. All were refused. During 400 parallel sign-in attempts, a signed-in owner's kill switch answered in 0.08 seconds.

`backend/tests/test_login.py` and `backend/tests/test_hardening.py` repeat these checks. One of them walks every route, so a new route that is open without a login fails the tests.

## Real-money code (pull request 8), tested together with this login

All seven routes that turn on real money, loosen its limits or correct its records refuse an old code. Halting, returning to paper and selling do not ask for one. Two problems were found:

- With a broken audit ledger, this login's rules blocked selling a real position and returning to paper. Fixed here.
- Correcting a suspected share split on a real position moves its stop price but needed only the normal login. Fixed in pull request 8 and tested again.

No order was sent to Upstox. The broker was a pretend one.

## How the login works

- One owner account: a password of at least 12 characters (stored as a scrypt hash) plus a 6-digit authenticator code. Each code works once. There are 10 single-use recovery codes.
- Creating the login needs a setup code that the backend prints when it starts, so a stranger who finds the page first cannot claim it.
- After 5 failures in a row, sign-in waits 30 seconds, doubling up to 15 minutes. People already signed in are not affected.
- A session ends after 2 hours without use or 24 hours in total (`SESSION_IDLE_HOURS`, `SESSION_MAX_HOURS`). An open dashboard tab counts as use.
- Selecting real money needs a code entered in the last 5 minutes. New routes that add real-money risk should use `Depends(require_recent_mfa)` from `app/auth.py`. Never put it on anything that stops trading.

Lost phone and recovery codes: run `python -m app.auth reset` in `backend/` on the machine that runs Trabot. Locked out by failed attempts: `python -m app.auth unlock`.

## What remains

- Someone who controls the server, or has malware on a signed-in computer, can still act as the owner. The authenticator secret is stored unencrypted in `auth.sqlite3`, readable only by the account that runs Trabot, and is left out of the server's backups.
- An authenticator code can be phished by a fake copy of the login page. A passkey would prevent that.
- Someone who can reach the login page can keep new sign-ins waiting. Keep the dashboard on the private network as well.
- `backend/requirements.txt` gives minimum versions, so an update can bring in untested packages. Pinning exact versions is recommended before real money is used.
- The Upstox callback still shows the access token in the browser. The live orders work replaces this.
- The server setup (Tailscale, Caddy) has not been attacked, because the server does not exist yet.
