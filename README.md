# Jobhunter

Jobhunter is a local-first job search assistant. It collects a job profile through a guided chat, stores listings, ranks them against the profile, and can send alerts through opted-in channels.

## Run locally

Create the virtual environment and install dependencies once:

```powershell
if (-not (Test-Path .\venv)) { python -m venv .\venv }
.\venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Configure the Twilio credentials in `.env`. Also set `NGROK_AUTHTOKEN` to a
fresh token from the ngrok dashboard and `NGROK_DOMAIN` to your assigned HTTPS
domain (hostname only). Keep both values private. From the project root, start
the app, isolated webhook, and HTTPS tunnel together:

```powershell
.\run_local.bat
```

The launcher prints the current Twilio Sandbox webhook URL. Open
[http://127.0.0.1:8000](http://127.0.0.1:8000) for the profile chat and
[http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs) for the API. Press
Ctrl+C in the same terminal to stop all three services.

To create an account, enter an email and WhatsApp number and verify the one-time code. The account is not saved until the phone is verified. Existing users can enter the WhatsApp number associated with their account in the "Continue with my profile" form and verify a code to sign in; the database ID is never required.

The assistant asks for target roles, skills, locations, seniority, work modes, notification channels, and a minimum salary. Users can also answer the same guided profile prompts directly in WhatsApp. Send `ayuda` for commands, `actualizar perfil` to restart the profile questions, or `buscar empleos` to search in the background and receive new listings in WhatsApp batches. Incoming messages require a WhatsApp-verified account and the Twilio webhook configured below. Profile and manual-search routes require a bearer session obtained by verifying a WhatsApp code. Manual search stores new listings, displays up to 500 saved results ordered by compatibility (including results below the profile threshold), and sends the requesting user all currently sourced listings not already delivered over WhatsApp in batches of at most five offers per message. Scheduled searches continue notifying users according to their configured channels and record successful deliveries per channel so a failed channel can be retried without resending to channels that already succeeded.

Job search reads We Work Remotely and RemoteOK RSS feeds, and the Jobicy, Himalayas, and Arbeitnow APIs. Himalayas is paginated to retrieve up to 60 recent listings per search. Magneto listings are parsed from its job cards with a Schema.org ItemList fallback; Computrabajo supports its offer cards and Schema.org JobPosting data. Greenhouse public job boards can be added with the optional `GREENHOUSE_BOARDS` setting, without an API key:

```dotenv
GREENHOUSE_BOARDS="Example Company=example-board,Another Company=another-board"
```

Each entry maps a display name to the board token from the company's public Greenhouse board URL. Jobhunter reads listings and descriptions from Greenhouse's public Job Board API, caches each board for one hour, and does not submit applications. See [Greenhouse Job Board API documentation](https://docs.greenhouse.io/job-board.html). The technology filter includes technical support, systems, QA, data, cloud, and software roles, and does not treat "remote" alone as a technology match. Each source is independent, so an unavailable page does not stop results from other sources. Computrabajo may return HTTP 403 depending on network/site access; this is logged and the rest of the search continues. LinkedIn is not scraped because it does not expose a general public jobs API.

After signing in, upload a PDF or DOCX CV (up to 5 MB) to receive local suggestions for target roles, skills, locations, and seniority. Skills are read from the full text and from common skills-section headings, including skills not in the built-in keyword list. Review and edit the suggestions before applying them; work-mode, salary, notification, and match-score preferences are not changed. The original file is not retained in the profile or sent to an external service. Scanned PDFs that contain only images are not supported.

In the recommendations area, users can set a separate base city for proximity ranking. The app estimates straight-line distance between supported Colombian city centers locally (without sending location data to a geocoding service). Results are ordered by profile/CV match first and distance second; remote, unsupported, or unknown job locations remain visible without a distance, and no offers are removed by radius.

## Configure notifications

Put credentials in the local `.env` file only. Do not commit it or paste secrets into chat.

- **WhatsApp:** configure `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, and `TWILIO_WHATSAPP_FROM`. `OTP_SECRET` is optional; when unset, the Twilio auth token is used to hash short-lived login codes. The Twilio sender and recipient must be enabled for WhatsApp. OTP requests log the Twilio message SID and delivery-state changes; failures include Twilio's error code. Logs mask the recipient and never include the OTP. The hourly request limit and 60-second cooldown are enabled by default; set `OTP_RATE_LIMIT_ENABLED=false` in the local `.env` only for isolated testing, and restore `true` before exposing the app.
- Twilio error `63038` means the Twilio account has reached its daily WhatsApp message quota. This is separate from Jobhunter's local OTP limits and cannot be disabled with `OTP_RATE_LIMIT_ENABLED`; wait for Twilio's quota renewal or review the account's messaging limits with Twilio.
- **Telegram:** configure `TELEGRAM_BOT_TOKEN`. The user must start the bot and provide their chat ID.
- **Email:** configure `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, and `SMTP_FROM`.

### Link WhatsApp Sandbox participants

The Sandbox can identify a participant by a Twilio WhatsApp address such as `whatsapp:CO...`, while Jobhunter uses the phone number for account lookup. To link them for multiple users, Twilio must send inbound-message webhooks to Jobhunter. The webhook validates Twilio's signature and associates the webhook's `WaId` with its `From` address.

The Sandbox always displays Twilio's shared sender identity/logo and cannot be branded. A Jobhunter display name and business profile require registering a production WhatsApp sender under a WhatsApp Business Account; Meta reviews sender details. See [Twilio's Sandbox limitations](https://www.twilio.com/docs/whatsapp/sandbox) and [sender registration](https://www.twilio.com/docs/whatsapp/self-sign-up).

The launcher starts the main app on `127.0.0.1:8000` and the isolated webhook
on `127.0.0.1:8001`. `ngrok-fastapi` ties the ngrok endpoint to the webhook
app's startup and shutdown, and exposes only port 8001. The launcher builds
the exact `/webhooks/twilio/whatsapp` callback URL from `NGROK_DOMAIN` for
Twilio signature validation. Set the printed address as the Sandbox's
**When a message comes in** URL with method `POST`. Keep port 8000 private.
Send `vincular` from each participant's WhatsApp to the Sandbox and wait for
the confirmation.

The app uses Truststore to verify TLS against the operating system's certificate store; it does not turn off certificate validation. On Windows, if a company proxy or antivirus intercepts HTTPS, its root certificate must be trusted by Windows. `REQUESTS_CA_BUNDLE` can point to an actual PEM bundle when necessary; do not set it to an example or nonexistent path.

If ngrok reports `x509: certificate signed by unknown authority`, its TLS
connection is being intercepted or its issuer is not trusted. Ask IT/security
for the official certificate and have it trusted by Windows; do not disable
TLS verification or trust an unverified certificate.

## Scope and safety

Profile chat, CV extraction, and ranking are guided and rules-based, not powered by a generative LLM. CV extraction uses local text parsing, section parsing, and keyword matching; detected fields should be reviewed before applying. This keeps scoring explainable and needs no external AI key.

User profile, chat, recommendation, and manual-search routes require a WhatsApp-verified session. Registration and the test-message endpoint are still intended for local development; do not expose the app publicly until those endpoints receive appropriate authorization, rate limiting, and production secret management. Job sources should be used in accordance with their terms and published access methods.

## Tests

```powershell
.\venv\Scripts\python.exe -m unittest discover -s tests -v
```
