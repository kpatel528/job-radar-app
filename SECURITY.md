# Security

**Report a problem privately:** use "Report a vulnerability" under this repository's Security tab. Please don't open a public issue.

## What is protected, and how

| Risk | What the code does | Where |
|---|---|---|
| One account reading another's data | Every database query is limited to the signed-in account in one place, not route by route. Stored files and keys are separated the same way. | `app/tenancy.py` |
| Stolen API keys | macOS Keychain, or encrypted in the database (Fernet, `JR_MASTER_KEY`). Never sent back to the browser. The LaTeX compiler runs without them. | `app/secrets.py`, `app/latex.py` |
| Stolen ChatGPT sign-in | Kept only on the owner's Mac, in a file with owner-only access (0600), never in the database, logs, exports or browser. OAuth with PKCE, a one-time `state` and a checked ID token; sign-out also ends it at OpenAI. Only the owner's own requests use it. | `app/chatgpt.py` |
| Script injection | `Content-Security-Policy` allows only this site's own script files: no inline scripts or handlers. | `app/security.py` |
| Forged requests from other sites | State-changing calls need an `X-JR` header, and the session cookie is `SameSite=Lax`. | `app/main.py` |
| Stolen or old sign-ins | Signed `HttpOnly`, `Secure`, `__Host-` cookie; 30 days. "Sign out everywhere" and a password change end the others. | `app/routes_extra.py` |
| Password guessing | scrypt; limits per network and per account; same reply time whether or not an account exists. | `app/routes_extra.py` |
| The server being sent to a private address | Links typed by people are resolved and checked first, the checked address is the one used, and every redirect is checked again. | `app/security.py` (`fetch_public`) |
| Files read through a LaTeX template | Accounts other than the owner may use only a short list of commands. Shell escape is off for everyone. | `app/texguard.py` |
| Large or endless requests | 12 MB body limit; counted limits on routes that cost money or processor time. | `app/security.py` |
| Discord button clicks | Ed25519 signature check, and only the owner's Discord account is obeyed. | `app/discord_bot.py` |

CI runs the tests on SQLite and Postgres, `ruff`, `bandit`, `pip-audit`, `gitleaks`, Trivy and CodeQL. GitHub Actions are pinned to exact commits.

## Known limits

- There is no two-factor sign-in. A forgotten password is reset with a recovery code shown at sign-up, or a one-time link the owner makes; no email is sent. The owner can disable an account, and people can delete their own.
- Data is not end-to-end encrypted: whoever runs the server can reach what is stored on it. The site says so at `/privacy`.
- Behind your own proxy, make sure it overwrites `X-Forwarded-For`. The per-network limits trust it (Vercel overwrites it).
- `style-src` allows inline styles.
- On your own Mac, without `JR_PASSWORD`, the app has no sign-in and listens on 127.0.0.1 only.
