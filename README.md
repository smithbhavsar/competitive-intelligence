# Competitive intelligence

Compare a product with two competitors, check the sources and send the report from the customer's own Gmail account. Two customers share one FastAPI service and one n8n workflow. Each can open and send only their own reports.

[Sample reports](#sample-reports) · [Local test results](#local-test-results) · [Quick start](#run-without-external-accounts) · [Live setup](#live-setup) · [Implementation note](docs/implementation.md)

## Watch the demo

Can customer B send customer A’s report? Follow both reports from Gmail sign-in through research and delivery, then watch the API block a cross-account request.

**56 seconds** · 720p · English captions · Unmute the player to hear the narration.

https://github.com/user-attachments/assets/10abf4f7-7452-48d9-aadf-443601796e3b

## How the workflow keeps customers separate

![Plausible and UptimeRobot share FastAPI, n8n and Gemini. After review, each report goes through its owner's Gmail account to the saved recipient.](docs/assets/customer-flow.svg)

## Sample reports

Select either preview to open the full three-page PDF on GitHub. Each report includes a comparison table, buyer profiles, competitive risks, three prioritised experiments and links to the original vendor pages.

| A · Plausible | B · UptimeRobot |
| --- | --- |
| [![Plausible executive summary. Open the full web analytics report.](docs/assets/analytics.png)](examples/reports/analytics.pdf) | [![UptimeRobot executive summary. Open the full monitoring report.](docs/assets/uptime.png)](examples/reports/uptime.pdf) |
| **Competitors** · Simple Analytics and Fathom Analytics | **Competitors** · Better Stack and StatusCake |
| **First experiment** · Show GA4 users how to investigate a traffic discrepancy. Measure trial signups per visitor. | **First experiment** · Show free users an alert with response-time context. Measure visits to the upgrade page per exposed user. |
| [Full PDF](examples/reports/analytics.pdf) · [HTML](examples/reports/analytics.html) · [JSON](examples/reports/analytics.json) · [Request](examples/analytics.json) | [Full PDF](examples/reports/uptime.pdf) · [HTML](examples/reports/uptime.html) · [JSON](examples/reports/uptime.json) · [Request](examples/uptime.json) |

These are reviewed examples. The API generates HTML and JSON. The PDFs are print copies of the saved HTML. Fresh runs produce AI drafts for review.

## Inside the n8n workflow

![Eight research nodes in order, from webhook and run claim through page retrieval, response checks, text extraction, evidence selection and the callback to FastAPI.](docs/assets/n8n-research.svg)

FastAPI sends an opaque run ID to the [eight-node research workflow](n8n/research.json). n8n claims the job, fetches approved public pages and returns evidence with source URLs. The recipient and Gmail credentials stay in FastAPI.

Gemini compares numbered excerpts. FastAPI checks the citations, withholds unsupported passages and saves the report under its owner. The owner reviews the report and requests delivery. [See the full request sequence](docs/implementation.md#request-and-workflow).

## Local test results

**46 automated tests passed** in a clean checkout. Two live runs also exercised the local services with real vendor pages, Gemini and two connected Gmail accounts.

### Live research and delivery

On 16 December 2026, both customers submitted fresh requests at 17:29:32 IST. The chart stops when synthesis completed. Report review and email delivery happened later.

![Plausible took 7 seconds for dispatch and research plus 10 seconds for synthesis. UptimeRobot took 10 seconds for each stage.](docs/assets/live-runs.svg)

| Observed in the concurrent run | A · Plausible | B · UptimeRobot |
| --- | ---: | ---: |
| Vendor pages collected | 5 of 5 | 6 of 6 |
| Referenced excerpts | 44 | 46 |
| Gemini requests | 1 | 1 |
| Time to complete analysis | 17 s | 20 s |
| Other customer's read requests denied | 7 of 7 | 7 of 7 |
| Gmail acceptance (IST) | 17:32:11 | 17:32:13 |

**Which account sent each report?** In the earlier run with the reviewed examples above, Gmail accepted one message from each connected sender. Both customers selected the same authorised test inbox, separate from either sender. The addresses below are aliases.

| Reviewed report | From | To | Gmail response (IST) |
| --- | --- | --- | --- |
| Plausible | `sender-a@example.test` | `reviewer@example.test` | Accepted at 17:25:57 |
| UptimeRobot | `sender-b@example.test` | `reviewer@example.test` | Accepted at 17:25:58 |

The [redacted delivery record](examples/delivery-evidence.json) ties each HTML report to a distinct Gmail message ID using hashes. Inbox placement was not verified. [View the run notes](docs/walkthrough.md) or [repeat the live check without sending email](#automated-live-check).

### What happens when Gmail access is revoked?

The offline walkthrough simulates revoked consent. The report stays readable, the email attempt has no message ID, and the API returns separate statuses.

```json
{
  "status": "completed",
  "email_status": "failed",
  "email_error": "Reconnect the same Gmail account and check its send permission."
}
```

<details>
<summary>See the local test output for access denial, recovery and duplicate prevention</summary>

```text
Offline simulation with isolated SQLite and a fake Google provider
Customer B -> A's report and send request: 404, 404
Analysis completed | Email failed | Report still readable | Reconnect the same Gmail account and check its send permission.
Customer A | Plausible competitive analysis · 01 Jan 2026 | simulated sender A | accepted
Customer A -> B's report and send request: 404, 404
Customer B | UptimeRobot competitive analysis · 01 Jan 2026 | simulated sender B | accepted
Two distinct simulated senders, two accepted messages, no duplicates
```

[Delivery tests](tests/test_delivery.py) · [Research tests](tests/test_research.py) · [Gemini and report tests](tests/test_gemini.py) · [OAuth tests](tests/test_connections.py) · [Example checks](tests/test_examples.py)

</details>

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

Run from the repository root. Replace the client file path with your local download. Use the same absolute data directory in every terminal. The [environment template](.env.example) explains all five settings and their defaults. The app reads exported variables. To use a local copy, edit it and run `set -a; . ./.env; set +a` from the repository root. Keep credentials outside Git.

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
