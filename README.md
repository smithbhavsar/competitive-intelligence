# Competitive intelligence

One FastAPI service and one reusable n8n research workflow compare a customer's product with two competitors. Gemini produces a structured analysis. The customer reviews the report and can request delivery from their own connected Gmail account to a separate recipient.

**Start here** · [Implementation note](docs/implementation.md) · [Demo and test evidence](docs/walkthrough.md) · [Research workflow](n8n/research.json) · [Configuration reference](.env.example)

| Customer | Request | Competitors | Reviewed output |
|---|---|---|---|
| A · Plausible | [Web analytics](examples/analytics.json) | Simple Analytics, Fathom Analytics | [HTML](examples/reports/analytics.html) · [JSON](examples/reports/analytics.json) |
| B · UptimeRobot | [Uptime monitoring](examples/uptime.json) | Better Stack, StatusCake | [HTML](examples/reports/uptime.html) · [JSON](examples/reports/uptime.json) |

Open the HTML files locally after cloning. Each is self-contained. The [redacted delivery record](examples/delivery-evidence.json) covers these reviewed examples. Fresh runs create AI drafts from current evidence. Wording and available sources can change.

## Run without external accounts

Use Python 3.12 and [uv](https://docs.astral.sh/uv/). The following commands run the test suite and a short, simulated delivery walkthrough. They do not contact Google or send mail.

```sh
git clone https://github.com/smithbhavsar/competitive-intelligence.git
cd competitive-intelligence
uv sync --locked
uv run --locked pytest -q
uv run --locked pytest -q -s tests/test_delivery.py::test_walkthrough
uv run --locked ruff check app tests scripts migrations
```

## Live setup

The demo runs on macOS or a Unix-like host with a POSIX shell, Node.js and npm for bootstrapping, Python 3.12, uv and two available loopback ports. FastAPI listens on 8000 and n8n on 5678. Use a dedicated test environment and a single API worker.

### 1. Prepare Google access

- In [Google Cloud](https://console.cloud.google.com/), enable Gmail API, configure an external OAuth app in Testing, and add both sender accounts as test users. Request `openid`, `email` and `https://www.googleapis.com/auth/gmail.send`. The recipient does not need to authorise the app.
- Create a **Web application** OAuth client. Register the exact redirect URI `http://localhost:8000/gmail/callback`. Download the client JSON outside this repository.
- Create a Gemini API key in [Google AI Studio](https://aistudio.google.com/) for a project with free-tier access to `gemini-3.1-flash-lite`. The application has no paid fallback. Keep billing disabled for the free demo. Check the project's available quota before a live run.
- Google limits external Testing projects to [100 listed test users](https://support.google.com/cloud/answer/15549945?hl=en). With Gmail send access, [refresh tokens in Testing expire after seven days](https://developers.google.com/identity/protocols/oauth2#expiration). Reconnect using the same Google identity if authorisation expires.

### 2. Initialise the database

Run from the repository root. Replace the client file path with your local download. Use the same absolute data directory in every terminal. The example environment file documents names only and is never loaded automatically.

```sh
export INTEL_DATA_DIR="$PWD/../intel-private"
export GOOGLE_CLIENT_FILE="$HOME/Downloads/google_credentials.json"
uv run --locked python -m app.setup
```

Setup creates a private directory, applies Alembic migrations to SQLite, and generates separate customer keys plus a Fernet encryption key. Reuse this directory on restart. If you choose an existing directory, it must have mode 700. Keep the original key with the data or the encrypted connections cannot be recovered.

Configure `GEMINI_API_KEY` through the backend environment or save the key alone as `$INTEL_DATA_DIR/gemini.key` with mode 600. Keep the value out of command history, source control, screenshots and n8n.

### 3. Install and provision n8n

From the same terminal run the initial install and provisioning **with the demo n8n server stopped**. This provisions fixed workflow and credential IDs in an isolated profile. Use a fresh profile to avoid replacing any existing workflow with those IDs.

```sh
./n8n/local install
uv run --locked python -m app.setup_n8n
./n8n/local start
```

The launcher pins Node 24.24.0 and n8n 2.50.14. The default profile lives under the ignored `.n8n-local`. Set `INTEL_N8N_HOME` to an absolute directory before installation if a different location is needed. Use that same location for provisioning and startup. On later starts run only `./n8n/local start`.

Open [n8n](http://localhost:5678) and initialise the local owner account if prompted. The importer creates two header credentials and publishes [research](n8n/research.json) and [a diagnostic callback](n8n/check.json). Both customers share the research workflow. No Gmail credential belongs in n8n.

### 4. Start the API and connect both accounts

In a second terminal, repeat the data directory and Google client exports, and configure the Gemini key if using an environment variable.

```sh
export INTEL_DATA_DIR="$PWD/../intel-private"
export GOOGLE_CLIENT_FILE="$HOME/Downloads/google_credentials.json"
uv run --locked python -m app.serve
```

1. Open [Connect Gmail](http://localhost:8000/) on this computer. Use `localhost` throughout the OAuth flow.
2. In a third terminal set `INTEL_DATA_DIR` as above. On macOS, copy A’s key privately with `pbcopy < "$INTEL_DATA_DIR/customer-A.key"`. On other systems use a secure local clipboard tool. Paste the **customer key** into the local form and verify the customer label.
3. Connect A's Gmail and approve the requested scopes. Check the saved sender. Repeat for B with `customer-B.key` and a different Gmail account. Clear the clipboard. Connecting an account never sends a report.

## API walkthrough

[Interactive API documentation](http://localhost:8000/docs) is available while FastAPI is running. The examples below use Bash or zsh and curl. Run them from the repository root in the third terminal. The helper reads a customer key into a header without putting the value in curl's arguments.

```sh
export INTEL_DATA_DIR="$PWD/../intel-private"
api=http://localhost:8000
customer_request() {
    customer_label="$1"
    shift
    printf 'X-API-Key: %s\n' "$(cat "$INTEL_DATA_DIR/customer-$customer_label.key")" | curl -fsS -H @- "$@"
}
curl -fsS "$api/health"
customer_request A "$api/gmail/status"
customer_request B "$api/gmail/status"
customer_request A -X POST "$api/integrations/n8n/check"
customer_request A "$api/research/sites"
```

### Submit and inspect

The sample requests use reserved example addresses. They work for analysis only. **For real email delivery**, edit private copies of the JSON first. Replace each `recipient` with a permitted destination distinct from its connected sender. Use those copies in the POST requests.

```sh
customer_request A -H 'Content-Type: application/json' --data-binary @examples/analytics.json "$api/analyses"
customer_request B -H 'Content-Type: application/json' --data-binary @examples/uptime.json "$api/analyses"
customer_request A "$api/analyses"
```

A 202 response contains an `analysis_id` and a `status_url`. Set the ID below to A's returned UUID. Poll the status until it reaches `completed` or `failed`. For B, substitute B's label and ID together.

```sh
analysis_id="REPLACE_WITH_RETURNED_UUID"
job="$api/analyses/$analysis_id"
customer_request A "$job"
customer_request A "$job/research"
customer_request A "$job/insights"
customer_request A "$job/report?format=json"
customer_request A "$job/report?format=html&download=true" -o "$INTEL_DATA_DIR/$analysis_id.html"
```

The first report request saves both formats. Later downloads reuse the result. Review the cited vendor pages, pricing limits and `review_flags` in the insights response. To retry a failed synthesis after fixing a key or quota problem, use `POST /analyses/{analysis_id}/insights`. Successful analyses are reused. A failed research job needs a new submission.

### Preview and deliver

The following reads require a connected Gmail account and a real saved destination. Check the sender, recipient, subject and message body before delivery.

```sh
customer_request A "$job/email"
customer_request A "$job/email/preview" -o "$INTEL_DATA_DIR/$analysis_id-email.html"
```

**The following POST sends real email.** The request takes only authentication and an idempotency key. The server rejects address overrides. Call it only for an approved delivery.

```sh
delivery_key="$(uuidgen)"
customer_request A -X POST -H "Idempotency-Key: $delivery_key" "$job/email"
customer_request A "$job/email"
```

The email status is separate from analysis status. Check the JSON response even on HTTP 200. Reusing a key retrieves its attempt. A new key is permitted only after a definite failure. An ambiguous outcome blocks further sends to prevent duplicates.

### Automated live check

For a separate live test, set `TEST_RECIPIENT` to a permitted destination different from both senders. Run `uv run --locked python scripts/check_workflow.py --run demo01`. It submits two jobs concurrently, uses Gemini quota, checks the shared workflow, verifies isolation in both directions and compares previews. It does **not** send mail. Reusing the label resumes stored jobs in `$INTEL_DATA_DIR/workflow-demo01`. A missing job is submitted. Use the explicit email endpoint for delivery.

## Boundaries

The catalogue covers six approved domains and their listed public pages. See [source configuration](app/sites.json). A description-only submission keeps the brief local and compares the two researched competitors. It cannot establish the customer's public capabilities. The app uses static HTML, skips blocked sources and limits processing after download. Public claims can change and need review. A local SQLite file, file-backed keys, background tasks and a single worker keep this proof of concept small. It is intended for local evaluation.
