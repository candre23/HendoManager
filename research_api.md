# Research agent API

HendoMusic Manager exposes an optional authenticated HTTP API for **reading event/catalog context and submitting research proposals**. It can be used with locally hosted language models, cloud models, conventional automation, or a human-operated script. The API has **no model-specific dependency** and does not require Hermes.

**An agent does not approve, publish, delete, or directly edit catalog records.** Proposals wait for review in **Match & approve → Agent proposals** in the local Manager WebUI. This division is intentional: research may be automated, but acceptance remains a human decision.

This guide documents the implementation in `manager/agent_api.py` (API version **1**, SQLite schema **13**) and the optional example client in `agent/hendomusic_client.py`.

## Contents

1. [Enable and secure the service](#enable-and-secure-the-service)
2. [HTTP conventions](#http-conventions)
3. [Read endpoints](#read-endpoints)
4. [Unified artist research queue](#unified-artist-research-queue)
5. [Submitting proposals](#submitting-proposals)
6. [Proposal examples](#proposal-examples)
7. [Artwork upload protocol](#artwork-upload-protocol)
8. [Human review and proposal lifecycle](#human-review-and-proposal-lifecycle)
9. [Agent integration patterns](#agent-integration-patterns)
10. [Recommended research-agent prompt](#recommended-research-agent-prompt)

## Enable and secure the service

The Manager WebUI normally runs at `http://127.0.0.1:8765`. The **separate Agent API** normally runs at **`http://127.0.0.1:8766`**. The API does not start automatically with the WebUI.

### Start the API

On Windows, run `Start-HendoMusic-Agent-API.cmd`. On Linux, run `./start-agent-api.sh`. These launchers bind to the local loopback interface by default.

The core CLI also supports:

```bash
python -m manager serve-agent-api --project-root . --host 127.0.0.1 --port 8766
```

A fresh installation initializes the API token automatically. An existing installation may need:

```bash
python -m manager setup-agent-api --project-root .
```

The token is stored locally in `instance/secrets/hermes_api_token.txt`. The filename is retained for database-era compatibility and **does not imply a Hermes dependency**. The API verifies that the database is at schema 13 and that the token is present before starting.

### Security requirements

- Every API request, **including health checks**, requires `Authorization: Bearer <token>`.
- Default binding is **localhost only**. To connect from another computer or container, deliberately change the bind address and restrict access with firewall rules or a VPN.
- The built-in HTTP listener does **not** provide HTTPS. Bearer tokens sent over plain HTTP can be intercepted on an untrusted network. Use a secure VPN or a properly configured HTTPS reverse proxy for remote access.
- The API rejects requests containing browser `Origin` headers and does not enable CORS. It is intended for trusted server-side clients, not direct browser JavaScript from another origin.
- Never put the token in the agent prompt, research evidence, logs, example JSON, or a public repository.
- The API implements per-source-IP request throttling (180 authenticated requests per 60 seconds). Design clients to back off and avoid rapid polling.

Example environment setup (Linux/macOS shell):

```bash
export HENDOMUSIC_API_URL="http://127.0.0.1:8766"
export HENDOMUSIC_API_TOKEN="<read-from-local-secret-store>"
```

For PowerShell:

```powershell
$env:HENDOMUSIC_API_URL = 'http://127.0.0.1:8766'
$env:HENDOMUSIC_API_TOKEN = '<read-from-local-secret-store>'
```

Replace the placeholder using your own protected token mechanism. Avoid storing the actual token in a shell script committed to Git.

## HTTP conventions

All endpoints use the `/api/v1/` prefix. `GET` endpoints return JSON; proposal submission uses `POST` with `Content-Type: application/json`; image uploads use raw binary POST bodies.

Typical headers:

```http
Authorization: Bearer <token>
Accept: application/json
Content-Type: application/json
```

The maximum JSON submission body is **32,768 bytes**. Searches and pagination are deliberately bounded. The API does not offer arbitrary database queries or general-purpose filesystem access.

Common response status codes:

| Status | Meaning |
|---|---|
| `200 OK` | Successful read |
| `201 Created` | Candidate artwork stored for a pending proposal |
| `202 Accepted` | JSON proposal queued, **not applied** |
| `400 Bad Request` | Invalid parameters, fields, revision, JSON, or payload |
| `401 Unauthorized` | Missing/incorrect bearer token |
| `403 Forbidden` | Browser-origin request denied |
| `404 Not Found` | Unknown path or requested resource |
| `405 Method Not Allowed` | Unsupported operation |
| `409 Conflict` | Artwork upload to a proposal no longer eligible for it |
| `413 Payload Too Large` | Request or artwork exceeds limits |
| `415 Unsupported Media Type` | Incorrect content type |
| `429 Too Many Requests` | Rate limit exceeded |
| `500 Internal Server Error` | Unexpected Manager-side failure |

The API never authorizes `DELETE`, `PUT`, or `PATCH` for direct catalog mutation. Human review is performed through the WebUI, not by sending an approval command to the API.

## Read endpoints

All of the following require the bearer token.

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/v1/health` | API/schema health; returns `status`, `api_version`, `schema_version` |
| `GET` | `/api/v1/capabilities` | Supported proposal types, limits, and research endpoints |
| `GET` | `/api/v1/workspaces` | Recent workspaces, date ranges, event counts |
| `GET` | `/api/v1/artists?q=NAME&limit=30` | Search canonical active artists |
| `GET` | `/api/v1/artists/{id}` | Artist record including revision and metadata |
| `GET` | `/api/v1/venues?q=NAME&limit=30` | Search venues |
| `GET` | `/api/v1/venues/{id}` | Venue record including revision |
| `GET` | `/api/v1/events?workspace=N&q=TEXT&limit=40&offset=0` | Search active events in a workspace |
| `GET` | `/api/v1/events/{id}` | Event with performer data |
| `GET` | `/api/v1/events/{id}/observations` | Original source observations for evidence/context |
| `GET` | `/api/v1/proposals?status=pending&limit=50&offset=0` | Current proposal summaries; status may be `all` |
| `GET` | `/api/v1/workspaces/{id}/new-artists?limit=50&offset=0` | **Unified artist research queue** |

The legacy `/api/v1/research/existing-artists?limit=50&offset=0` endpoint remains for compatibility, but is **not** an additional queue to poll. Existing-artist tasks are included in the unified workspace endpoint.

Example with curl:

```bash
curl --fail-with-body -sS \
  -H "Authorization: Bearer $HENDOMUSIC_API_TOKEN" \
  "$HENDOMUSIC_API_URL/api/v1/workspaces"
```

Search results contain `items` arrays. Workspace and event IDs must come from the API or review context; do not guess or manufacture IDs. The list of workspaces is limited to recent entries. Artist and venue name searches return an empty list for a blank query.

### Optional reference client

The included `agent/hendomusic_client.py` is a plain Python HTTP client, not a required part of the Manager. It uses Python 3.10+ and the two environment variables above.

```bash
python agent/hendomusic_client.py health
python agent/hendomusic_client.py capabilities
python agent/hendomusic_client.py workspaces
python agent/hendomusic_client.py artists "Example Band"
python agent/hendomusic_client.py venues "Example Venue"
python agent/hendomusic_client.py events 2 --query "jazz"
python agent/hendomusic_client.py event EVENT_ID
python agent/hendomusic_client.py observations EVENT_ID
python agent/hendomusic_client.py proposals --status pending
python agent/hendomusic_client.py research-queue 2 --limit 50 --offset 0
python agent/hendomusic_client.py submit proposal.json
```

The name of the sample directory is historical. The client speaks the same neutral API that any other harness can use.

## Unified artist research queue

The queue is generated from **explicit human research requests**, not every incomplete catalog entry. It includes:

- New advertised performer names marked **New artist, research later** in Quick matching.
- Existing artist records explicitly sent to research under **Existing artists missing information** or the recovery page.

Query:

```http
GET /api/v1/workspaces/{workspace_id}/new-artists?limit=50&offset=0
```

Maximum `limit` is 100. Continue fetching pages until `offset + len(items) >= total`. The response includes:

```json
{
  "workspace_id": 2,
  "start_date": "2026-11-25",
  "end_date": "2026-12-02",
  "total": 2,
  "new_count": 1,
  "existing_count": 1,
  "limit": 50,
  "offset": 0,
  "items": [
    {"type": "artist_create", "advertised_name": "Example Group", "appearances": []},
    {"type": "artist_metadata", "artist_id": "EXISTING_ARTIST_UUID", "expected_revision": 0, "appearances": []}
  ]
}
```

This is a **shape illustration**, not a complete literal response: actual items contain additional identifying fields and event details.

### New artist task: `artist_create`

A new task includes `advertised_name`, `advertised_names`, `name_key`, `status`, `appearance_count`, and `appearances`. Appearance context can include the complete title, date, start/end times, venue, advertised venue, town, source URL, other performers, original listing text, and event ID. Use it to establish *which* artist the request concerns.

Submit `artist_create` only if no suitable existing canonical record exists. If the act is a duo or combined bill, distinguish the actual performer identities before proposing a new catalog record. Do not assign one artist's website or image to all performers in a lineup.

### Existing artist task: `artist_metadata`

An existing-artist item includes the catalog `artist_id`/`id`, saved display name, website, genre, image filename, `expected_revision`, research request date, and linked event examples. **Reuse that exact artist ID.** Do not send `artist_create` for it.

For a verified finding, provide the researched fields in an `artist_metadata` proposal. For an unsuccessful but completed search, submit:

```json
{
  "type": "artist_metadata",
  "workspace_id": 2,
  "summary": "No reliable public information found for the local performer",
  "payload": {
    "id": "EXISTING_ARTIST_UUID",
    "expected_revision": 0,
    "fields": {
      "research_status": "no_reliable_information_found"
    }
  },
  "evidence": [
    {"note": "Searched the venue listing and local artist sources; no verified identity found"}
  ]
}
```

The Manager can accept a genuine no-information result. Never fill missing genres, websites, or photos with guesses. Approved existing-artist proposals retain the catalog ID and existing event associations.

### Queue lifecycle

A submitted new-artist proposal does not remove the name until the human accepts it and links the workspace occurrence. An existing-artist request is temporarily hidden when its proposal is submitted and can return after rejection. Check pending proposals before submitting duplicates. Only the human reviewer can resolve proposals, cancel queued requests, or send an entry back to research.

## Submitting proposals

Endpoint:

```http
POST /api/v1/proposals
Content-Type: application/json
Authorization: Bearer <token>
```

Common JSON envelope:

```json
{
  "type": "artist_create",
  "workspace_id": 2,
  "summary": "Verified performer identity against the listed venue event",
  "submitted_by": "research-agent",
  "payload": {},
  "evidence": [
    {"url": "https://example.org/artist", "note": "Official page confirms the performance"}
  ]
}
```

`type`, `summary`, and `payload` are required; `workspace_id` is required for event creation, artist matching, and creation of artist/venue records. Event metadata also requires a workspace ID. Explicitly queued existing-artist metadata research should supply its workspace ID so the proposal appears in the correct weekly review.

`summary` is a nonempty string (up to 400 characters); `submitted_by` is optional (default `agent`, up to 80 characters). `evidence` may contain up to 12 objects with optional HTTP(S) `url` and/or a short `note` (up to 500 characters). For `event_add`, at least one evidence item is **required**. Metadata proposals require the current `expected_revision`.

Successful submission returns HTTP **202**, for example:

```json
{"id": 137, "status": "pending", "duplicate_submission": false}
```

If `duplicate_submission` is `true`, the same normalized proposal and evidence were already received. The proposal fingerprint prevents duplicate submissions; creating a cosmetically different request just to bypass that check is not appropriate.

### Supported proposal types

| Type | Target and purpose | Payload requirements |
|---|---|---|
| `event_add` | Propose a new event | `title`, `date`, venue name or `venue_id`; optional times, `event_type`, `acts`; `workspace_id` and evidence required |
| `artist_match` | Match advertised act to catalog artist | `advertised_name`, existing `artist_id`, `workspace_id` |
| `artist_create` | Create newly identified performer | `advertised_name`, optional distinct `canonical_name` and `display_name`, website, genre, candidate image; `workspace_id` |
| `venue_create` | Create unlinked venue | `advertised_name`, optional display name, town, website, maps URL; `workspace_id` |
| `artist_metadata` | Enrich existing artist | `id`, `expected_revision`, `fields`, optional `image_candidate_url` |
| `venue_metadata` | Enrich existing venue | `id`, `expected_revision`, `fields`, optional `image_candidate_url` |
| `event_metadata` | Adjust existing event extras | `id`, `expected_revision`, `fields`, `workspace_id` |

`artist_metadata` field names include `display_name`, `website_url`, `image_url`, `style_text`, `research_status`, and `image_filename`. The API also accepts `genre` as an alias for `style_text`, but do not submit conflicting values for both.

`venue_metadata` field names include `display_name`, `website_url`, `maps_url`, `town`, `image_url`, `research_status`, and `image_filename`.

`event_metadata` fields include `event_url`, `artwork_url`, `description`, `image_preference`, and `artwork_filename`.

All metadata field values must be strings. Supply only credible changes. Empty or invalid IDs, changed revisions, forbidden fields, and malformed URLs are rejected.

## Proposal examples

### Create an artist identified from a new workspace occurrence

```json
{
  "type": "artist_create",
  "workspace_id": 2,
  "summary": "Verified the listed local bluegrass group",
  "payload": {
    "advertised_name": "The Fretliners - Autumn Tour",
    "canonical_name": "The Fretliners",
    "display_name": "The Fretliners",
    "website_url": "https://example.org/the-fretliners",
    "genre": "bluegrass / Americana",
    "image_candidate_url": "https://example.org/the-fretliners/photo.jpg",
    "image_filename": ""
  },
  "evidence": [
    {"url": "https://example.org/the-fretliners", "note": "Verified local concert on official site"}
  ]
}
```

The **advertised name** must match the workspace occurrence. The **canonical/display name** identifies the artist for the catalog. The event title and daily billing remain separate.

### Match a newly advertised spelling to an existing artist

```json
{
  "type": "artist_match",
  "workspace_id": 2,
  "summary": "Venue confirms the advertised act is the existing catalog artist",
  "payload": {
    "advertised_name": "The Fretliners Acoustic Set",
    "artist_id": "EXISTING_ARTIST_UUID"
  },
  "evidence": [
    {"url": "https://example.org/venue-show", "note": "Lineup identifies the performer"}
  ]
}
```

Do not match a combined lineup to one performer merely because that performer appears in it.

### Update existing artist metadata

```json
{
  "type": "artist_metadata",
  "workspace_id": 2,
  "summary": "Confirmed website and style for existing catalog artist",
  "payload": {
    "id": "EXISTING_ARTIST_UUID",
    "expected_revision": 3,
    "fields": {
      "display_name": "Example Artist",
      "website_url": "https://example.org/example-artist",
      "style_text": "folk / roots",
      "research_status": "confirmed"
    },
    "image_candidate_url": "https://example.org/example-artist/press.jpg"
  },
  "evidence": [
    {"url": "https://example.org/example-artist", "note": "Official site lists matching venue appearances"}
  ]
}
```

Get `expected_revision` immediately before submission from `GET /api/v1/artists/{id}` or the queued task. A stale revision means the record has changed; re-read it rather than forcing your edit.

### Add an event with multiple acts

```json
{
  "type": "event_add",
  "workspace_id": 2,
  "summary": "New show found on official venue calendar",
  "payload": {
    "title": "Artist One with Artist Two",
    "date": "2026-11-28",
    "event_type": "multi_act",
    "venue": "Example Venue",
    "start_time": "19:00",
    "end_time": "21:00",
    "event_url": "https://example.org/events/9821",
    "acts": [
      {"name": "Artist One", "title_link": true},
      {"name": "Artist Two", "title_link": true}
    ]
  },
  "evidence": [
    {"url": "https://example.org/events/9821", "note": "Venue page supplies date, start time and lineup"}
  ]
}
```

Valid event types are `ordinary`, `multi_act`, `festival`, `generic`, and `special`. The date must be inside the selected workspace. Times, if present, use local 24-hour `HH:MM`. The event's venue must be specified by name or ID. The maximum performer count is 24. `title_link: true` requires the corresponding act name to appear exactly once in the title.

### Create a venue

```json
{
  "type": "venue_create",
  "workspace_id": 2,
  "summary": "Verified the advertised location and its official website",
  "payload": {
    "advertised_name": "Example Music Hall",
    "display_name": "Example Music Hall",
    "town": "Exampletown",
    "website_url": "https://example.org/music-hall",
    "maps_url": "https://example.org/visit"
  },
  "evidence": [
    {"url": "https://example.org/music-hall", "note": "Official venue page confirms its name and location"}
  ]
}
```

For `venue_metadata` and `event_metadata`, use the same `id` + `expected_revision` + `fields` structure as `artist_metadata`, with the relevant allowed fields listed above.

### Submit the JSON using the example client

Save your proposal JSON locally as `proposal.json`, then run:

```bash
python agent/hendomusic_client.py submit proposal.json
```

Or send it using curl:

```bash
curl --fail-with-body -sS \
  -H "Authorization: Bearer $HENDOMUSIC_API_TOKEN" \
  -H "Content-Type: application/json" \
  --data-binary @proposal.json \
  "$HENDOMUSIC_API_URL/api/v1/proposals"
```

## Artwork upload protocol

An agent may submit a candidate thumbnail and/or original photo **after creating a pending artist proposal**. Images are staged privately for review. They are not immediately imported into the public artist catalog.

### 1. Upload a proposed 200 × 200 crop

```http
POST /api/v1/proposals/{proposal_id}/thumbnail
Content-Type: image/jpeg
X-Original-Image-URL: https://example.org/artist/photo.jpg
Authorization: Bearer <token>
```

The body is **raw JPEG bytes**, exactly **200 × 200 pixels**, no larger than **1.5 MB**. The source-image URL header is optional but strongly recommended when available.

```bash
curl --fail-with-body -sS \
  -H "Authorization: Bearer $HENDOMUSIC_API_TOKEN" \
  -H "Content-Type: image/jpeg" \
  -H "X-Original-Image-URL: https://example.org/artist/photo.jpg" \
  --data-binary @artist-200x200.jpg \
  "$HENDOMUSIC_API_URL/api/v1/proposals/137/thumbnail"
```

### 2. Optionally upload the uncropped original

```http
POST /api/v1/proposals/{proposal_id}/source-image
Content-Type: image/webp
X-Original-Image-URL: https://example.org/artist/original.webp
Authorization: Bearer <token>
```

Supported formats are JPEG, PNG, and WebP, up to **6 MB** and **8000 × 8000 pixels**. Match the `Content-Type` to the actual image bytes. The Manager's crop editor can use the original for manual framing and zoom.

The artwork routes return **201** when the upload passes validation. Uploads are accepted only for **pending** `artist_create` and `artist_metadata` proposals. A rejected, failed, or already approved proposal cannot receive new candidate artwork without being reopened appropriately in the local workflow.

Do **not** put an external image URL in `image_filename`. That field represents a Manager-managed local media filename. Use `image_candidate_url` for a public source image and provide evidence that the photo belongs to the correct performer.

## Human review and proposal lifecycle

Typical lifecycle:

1. Agent discovers a task or new event and reads current catalog/event context.
2. Agent researches public sources, preserving evidence and uncertainty.
3. Agent submits JSON and optionally a candidate image.
4. The reviewer opens **Match & approve → Agent proposals**, checks the evidence, edits fields, and/or crops an image.
5. The reviewer **approves**, **rejects**, or returns the relevant event/name to matching. The Manager applies approved data and records its review history.

Proposal statuses include `pending`, `processing`, `approved`, `rejected`, and `failed`. Both rejected and failed proposals have recovery paths in the WebUI. An agent does not obtain approval authority by submitting more JSON.

An artist can be legitimately marked `no_reliable_information_found`. This records a research result without adding guessed web links or unverified photos. It can be researched again later by a new explicit human request.

## Agent integration patterns

### Local model or orchestration harness

Run the optional API on the Manager host. Use the example client or a small trusted adapter to retrieve workspaces, queue items, event observations, and submit proposals. Pass only relevant source/context data to the model. Do not pass the API token itself into the model's ordinary text context when the orchestrator can hold it privately.

### Remote/cloud model

A cloud-hosted model should interact through a trusted application or tool adapter that enforces the documented API methods. Use a secure VPN or HTTPS endpoint and restrict allowed access. Avoid directly exposing `8766` to the internet. The agent still has **read and propose** permissions only.

### Recommended sequence

1. `GET /api/v1/health`, then `/api/v1/capabilities`.
2. `GET /api/v1/workspaces` to find the correct inclusive date range.
3. Fetch the unified artist queue (all pages), if handling explicit research tasks.
4. For each task, inspect event observations plus artist and venue candidates before searching the web.
5. Verify each identity against *local event context*, not name similarity alone. A performer with a common name might be an unrelated artist elsewhere.
6. Submit one well-supported proposal per action. Prefer sparse, verified metadata updates to an invented complete profile.
7. Optionally upload a candidate crop and original photo to the returned proposal ID.
8. Check pending proposals before retrying. Leave approval and correction to the human reviewer.

## Recommended research-agent prompt

The following is intended as a **system or task prompt** for a research model used behind a trusted tool adapter. Supply the API base URL and credential to the adapter privately rather than embedding the token in the prompt. Give the model this document or relevant sections and the current workspace ID.

```text
You are a research assistant for HendoMusic Manager, a local live-music
catalog and event publishing system. You are not the database owner.

You have read-and-propose access to the Manager HTTP API v1 through an
approved tool/client. You do not have approval, publishing, deletion,
direct SQLite, or general Manager filesystem access. Never attempt to
circumvent a rejected proposal or obtain additional credentials.

Use research_api.md as the exact protocol reference. API host and token
are supplied securely to the tool adapter, not to your language-model
prompt or output. Submit proposals using the documented client/HTTP
routes, not raw database commands.

Workflow:
1. Read GET /api/v1/health and /api/v1/capabilities, then workspaces.
   Work only in the assigned workspace and its inclusive date range.
2. Read the unified queue:
   GET /api/v1/workspaces/{workspace_id}/new-artists?limit=50&offset=0.
   Page until all items are retrieved. The queue includes both
   artist_create and artist_metadata tasks. Do not poll the legacy queue.
3. For each task, read relevant event details and source observations.
   Search existing artists/venues before proposing new records.
4. Verify real-world identity using the local appearance's date, venue,
   full advertised lineup, and reliable public sources. Names alone are
   insufficient. Prefer official websites, venue schedules, and credible
   directly attributable announcements.
5. Preserve the event's advertised title and performer spelling.
   A canonical artist name is for catalog identity, not a replacement
   for an individual event's wording.
6. Split/identify multi-act bills conceptually; do not treat an entire
   lineup, festival, or generic event title as one artist.
7. For artist_create, use the EXACT queued advertised_name and only
   propose a new canonical artist if a suitable existing catalog ID
   cannot be found. For artist_metadata, ALWAYS keep the queued
   artist_id and expected_revision and update only researched fields.
8. Research display name, verified website, genre/style, and an
   appropriate photograph. Do not fabricate missing values. If no
   trustworthy data exists for an existing-artist task, submit
   research_status=no_reliable_information_found.
9. Before submitting, check pending proposals for duplicates. Include a
   clear short summary and evidence URL(s) and notes. For event_add,
   evidence is required. If a record revision changed, fetch it again.
10. Submit one well-supported proposal per distinct change using POST
    /api/v1/proposals. Capture proposal IDs. If attaching an image,
    first submit JSON, then upload a real 200x200 JPEG to /thumbnail;
    optionally upload an original JPEG/PNG/WebP to /source-image.
    Image identity must be supported by source evidence.
11. Treat HTTP 202 as "awaiting human approval", not as publication.
    Never attempt to approve or apply changes yourself.

Quality rules:
- Do not hallucinate artist identity, location, genre, website, images,
  times, or event relationships.
- A blank result is valid if no reliable information is available.
- Explain uncertainty rather than silently guessing.
- Keep research summaries concise and factual, with enough source detail
  for a human to review the result.
- Keep credentials, private paths, and personal information out of
  submissions and logs.
- Report inaccessible sources, parser failures, and uncertain matches.

At the end of each run report: task IDs examined, proposals submitted,
image uploads completed, items left unresolved, and reasons. Do not claim
that any proposal has been approved or published.
```

The optional reference client is [`agent/hendomusic_client.py`](agent/hendomusic_client.py). It works with the documented API and is not tied to any particular model or agent framework.
