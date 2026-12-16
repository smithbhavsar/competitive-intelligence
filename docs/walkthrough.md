# Evaluation walkthrough

## Inspect the saved runs

Two accounts ran through the same `PublicResearch01` workflow and FastAPI service. The two test senders used the same permitted review inbox, which was separate from both senders. Each request stores its own destination. The public sample requests use different placeholder recipients to illustrate that choice.

| Customer | Sender alias | Destination alias | Reviewed example | Gmail acceptance on 16 December 2026, IST |
|---|---|---|---|---|
| A | sender-a@example.test | reviewer@example.test | [Plausible](../examples/reports/analytics.html) | 17:25:57 |
| B | sender-b@example.test | reviewer@example.test | [UptimeRobot](../examples/reports/uptime.html) | 17:25:58 |

The [redacted delivery export](../examples/delivery-evidence.json) records one accepted attempt per example. The export was checked against the owner’s connected account, original destination and saved HTML. It includes SHA-256 digests of the reports and provider message IDs. The digests allow comparison against the private records in a walkthrough. They do not independently establish inbox delivery. The destination inbox was not verified.

A **second live run** used fresh evidence and automatic drafts. The two submissions entered the queue together at 17:29:32 IST. Each generated three actions with success metrics. After a review filter left one summary blank, the renderer was corrected and both drafts were regenerated using the original saved synthesis. Both jobs remained available after API restart.

| Check | A · Web analytics | B · Uptime |
|---|---|---|
| Vendor pages collected | 5 of 5 | 6 of 6 |
| Time from submission to synthesis completion | 17 seconds | 20 seconds |
| Gemini requests | 1 | 1 |
| Referenced excerpts | 44 | 46 |
| Cross-customer reads denied | 7 of 7 | 7 of 7 |
| Gmail acceptance, IST | 17:32:11 | 17:32:13 |

The seven checks covered status, research, insights, both report formats, delivery status and email preview. History also excluded the other customer's job. The separately recorded Gmail attempts were accepted once each.

## Demonstrate a failure without sending mail

From the project root run

```sh
uv run --locked pytest -q -s tests/test_delivery.py::test_walkthrough
```

This test runs the real FastAPI delivery routes over an isolated SQLite database with simulated Google responses. It requires no existing account. It verifies both directions of access denial, then reproduces revoked consent for A. The relevant fields of the status response are

```json
{
  "status": "completed",
  "email_status": "failed",
  "email_error": "Reconnect the same Gmail account and check its send permission."
}
```

The associated delivery has no Gmail message ID. The report still returns HTTP 200. The test simulates restoring consent, retries with a new key and verifies that replaying a successful request sends no duplicate. It repeats sender selection for B. See [delivery tests](../tests/test_delivery.py) for the concurrent and uncertain-outcome cases.

## Five-minute live walkthrough

1. Show the [workflow export](../n8n/research.json) and the single published research workflow in the local n8n editor. Point out the separate diagnostic webhook.
2. Authenticate each customer in turn. Show the two verified senders through `GET /gmail/status` and the different inputs. Keep keys, OAuth URLs and private addresses off shared screens.
3. Submit a request for each owner or retrieve saved jobs from `GET /analyses`. Show the research and synthesis states, original URLs, report JSON and rendered HTML. Explain a comparison and its first experiment.
4. Show the delivery state and the destination matching the saved input. Use the redacted evidence above for a public demo. Only request another send when a fresh test is authorised.
5. Run the offline walkthrough above. Explain why customer B receives 404 for A's report, why revoked consent leaves analysis completed, and why an unknown Gmail outcome blocks resubmission.

[Return to setup and sample requests](../README.md)
