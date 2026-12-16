# Implementation note

## Request and workflow

```mermaid
sequenceDiagram
    participant C as Customer
    participant A as FastAPI + SQLite
    participant N as Shared n8n workflow
    participant W as Approved websites
    participant G as Gemini
    participant M as Connected Gmail
    C->>A: Submit company, two competitors, priorities and recipient
    A->>A: Authenticate owner and save queued analysis
    A-->>C: 202 with analysis ID
    A->>N: Start with opaque run ID
    N->>A: Claim run and request allowed pages
    A-->>N: Source IDs and approved URLs
    N->>W: Fetch public HTML
    N->>A: Return excerpts and source statuses
    A->>G: Compare numbered public excerpts
    G-->>A: Structured findings and recommendations
    C->>A: Retrieve JSON or HTML report
    C->>A: Request email with idempotency key
    A->>M: Verify owner and submit message as me
    M-->>A: Message ID or error
    A-->>C: Separate delivery outcome
```

**Persistence.** SQLite provides transactions, foreign keys and unique indexes without a database server. Alembic creates the schema. The local workload needs one API worker and a small number of writes. For multiple workers, move durable job execution to a queue and use a shared database.

**Workflow reuse.** [FastAPI](../app/research.py) dispatches an opaque run ID. The [same n8n workflow](../n8n/research.json) claims either customer's run and calls back with results. This lets Python validate and store evidence without polling the editor. A conditional update permits one claim. Results must match the entire requested set of source IDs and URLs. Separate header credentials protect the two directions. Customers poll FastAPI for queued, running, completed or failed states.

**Research.** The [catalogue](../app/sites.json) covers the vendors’ product and pricing pages. Python checks DNS and robots rules before releasing a URL. n8n spaces requests by 1.2 seconds within a run, disables redirects, checks HTTP responses and extracts visible evidence. Blocked, empty or inaccessible pages remain visible in source status. A researched company with no usable page fails the run. There is no login, paid search, paywall bypass or browser rendering. Review terms and access policies before extending the catalogue.

**Synthesis.** [Gemini](../app/gemini.py) receives public excerpts, approved company labels and recognised priority categories. Private descriptions and addresses stay out of model input. For a description-only customer, the backend restores the name locally and marks facts without sources unavailable. Output uses a typed schema and excerpt IDs. The backend verifies profile order, company attribution and numeric support, then maps citations back to saved URLs. It permits one corrective request for an invalid draft. Monetary amounts are withheld from the model. Exact starting prices appear only when the source description meets conservative pricing checks. Citation validation cannot establish the truth of a vendor claim.

**Reports.** [The renderer](../app/reports.py) separates offers from buyer interpretations and experiments. Flagged passages are withheld. An independently cited experiment can replace an unsupported summary. JSON and escaped HTML are saved together. The reviewed examples include editorial changes to the model drafts. The email template uses the same document with linked sources and a plain-text alternative.

**Identity and delivery.** The API hashes the presented customer key, resolves the owner, and queries an analysis by both ID and owner. A different customer receives 404 for reading or sending. The OAuth browser flow binds a single-use cookie to state, nonce and PKCE. Google subject and email are verified. The stored refresh token is encrypted with Fernet. Service credentials, keys, SQLite and the local n8n profile are excluded from the repository. The encryption key lives alongside the private database for this demo. Production would separate key management and rotate credentials.

[Delivery](../app/delivery.py) rechecks the saved recipient against the sender, including Gmail aliases. It refreshes that owner's token, verifies scope, subject and email, then submits a MIME message through [Gmail users.messages.send](https://developers.google.com/workspace/gmail/api/guides/sending). Only the saved recipient is used. No shared Gmail account or inbox read permission is involved.

## Failure handling

| Event | Observable behaviour |
|---|---|
| Dispatch fails or no callback within five minutes | Research fails with a safe explanation. Late or duplicate callbacks cannot overwrite the job. |
| Gemini quota failure, invalid output or abandoned synthesis | Evidence remains available. A stale synthesis expires after three minutes. The owner can request a retry. |
| Missing connection or invalid recipient | Delivery is rejected before submission. |
| Revoked permission or definitive rejection | Email fails independently. The report remains readable. Reconnect or correct the failure, then retry with a fresh key. |
| Duplicate request | A unique attempt key and partial unique index prevent multiple active or accepted sends. |
| Timeout after Gmail submission | Status becomes unknown and further sends are blocked. Check an authorised mailbox before resolving it. |
| Gmail returns a message ID | Status becomes accepted. Inbox placement is a separate check. |

Expiry is evaluated during startup and status checks. The prototype does not run a separate durable scheduler.
