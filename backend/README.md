# Digital Library Backend

Django REST Framework backend for the digital library. This document covers backend behavior only. Run commands from this directory (`backend`).

## Services and runtime

Docker Compose defines:

- `web`: Django API and development server
- `db`: PostgreSQL
- `qdrant`: vector database for indexed resource chunks
- `worker`: continuously processes queued PDF OCR and EPUB extraction/indexing jobs

The API uses Ollama for embedding/chat services through `OLLAMA_BASE_URL`; Ollama is an external service and is not started by this Compose file. Uploaded files are stored under Django media storage. PostgreSQL and Qdrant data use named Compose volumes.

Configure `.env` from `.env.example`, including `DJANGO_SECRET_KEY` and database credentials. Start the stack with `docker compose up --build -d` and inspect it with `docker compose ps`.

## Resource lifecycle and access

Resources follow `DRAFT -> PUBLISHED -> ARCHIVED`.

- Librarians can create resources, and can list/retrieve/manage drafts they created or have an active `MANAGE_RESOURCE` grant for.
- Super Admin can manage resources in every lifecycle state.
- Ordinary users see only published resources allowed by the resource access policy and grants/subscriptions. Drafts and archived resources do not appear in public search or ordinary retrieval.
- Generic resource updates require `expected_updated_at` and cannot change `status`. Publication and archive are separate audited operations.
- Publication requires a current version timestamp, a non-blank title, a valid access policy, and an active, readable, supported file whose type, size, and SHA-256 match its stored metadata.
- Archive is allowed for published resources. Repeating archive is idempotent.
- `DELETE /api/v1/resources/{id}/` permanently removes an authorized resource, its files, OCR jobs, chunks, grants, and other cascading relations. It records a `RESOURCE_DELETED` audit snapshot and attempts Qdrant cleanup before database deletion. File storage cleanup runs after transaction commit.

Main resource endpoints:

- `GET, POST /api/v1/resources/`
- `GET, PATCH, PUT, DELETE /api/v1/resources/{id}/`
- `POST /api/v1/resources/{id}/publish/`
- `POST /api/v1/resources/{id}/archive/`
- `GET /api/v1/resources/{id}/files/{file_id}/download/`
- `GET /api/v1/resources/search/`
- `POST /api/v1/resources/bulk/`

Publish/archive requests include `expected_updated_at` in the request body. Bulk registration accepts multipart form data with an `items` JSON array. Each item names its uploaded file using `file_key`; the response reports success or a validation failure per item. Registration uses the regular serializer and file validation, including SHA-256 duplicate detection.

## Search and management filters

Resource search supports query matching over resource metadata and readable extracted text, pagination, category/category IDs, language, file type, year or year range with calendar, access status, and sorting (`relevance`, `title`, `publication_year`, `created_at`). Query text can match title, publisher, keywords, description, authors, category, tags, and readable extracted content.

Authenticated Librarians and Super Admins may additionally request lifecycle status (`DRAFT`, `PUBLISHED`, `ARCHIVED`) and latest active-file `ocr_status` / `indexing_status` filters. These management filters are rejected for ordinary users. File type, category, language, year/calendar and sort validation is shared with Agentic AI retrieval. OCR text and snippets are selected only after READ permission is established.

The Django Resource admin also provides status, access policy, active file type, and OCR processing filters, with title/publisher/ISBN/keyword search.

## Files, OCR, EPUB, and vector indexing

Resource files are validated as PDF or EPUB, have SHA-256 duplicate checks and monotonically increasing versions, and allow one active file per resource. File replacement deactivates the previous version and activates the validated replacement.

Create an extraction job for an active file with:

`POST /api/v1/resources/{resource_file_id}/ocr/`

The worker processes PDF text/OCR and EPUB XHTML/HTML text. EPUB extraction reads manifest documents in spine order without extracting archive paths to disk, rejects invalid archives, symbolic links, excessive entry counts, and archives expanding beyond the configured extraction limit. Extracted text is chunked and indexed using the existing Qdrant pipeline. The resource search path searches completed extraction jobs and applies the same READ permission checks to PDF and EPUB text.

The worker claims pending jobs with database row locking. Run one job for diagnosis with `docker compose exec web python manage.py process_ocr_jobs --once`; the Compose worker normally polls continuously.

## Subscriptions and audit

Subscription access checks require an active user, active plan, `ACTIVE` subscription, and a current date range. Expiration synchronization changes due `ACTIVE` records to `EXPIRED`, leaves cancelled records unchanged, and writes system audit events. It runs when subscription lists are read and can be scheduled with:

`docker compose exec web python manage.py expire_subscriptions`

Renewal, activation and cancellation use the existing subscription endpoints and audit conventions. Access checks still enforce `end_date` even before a synchronization run.

API operations such as resource creation, file replacement, publication, archival, deletion, bulk registration, taxonomy updates, and subscription changes use the shared AuditLog service. Historical AI citations preserve title and excerpt snapshots.

## AI Search

`POST /api/v1/ai-search/` parses the query intent and attempts vector retrieval. It applies shared Advanced Search filters, filters inactive files, checks READ before returning chunk text, and stores citations. Retrieval exceptions use Advanced Search fallback while preserving parsed filters. The response contract includes `query`, `answer`, `citations`, `results_count`, `search_mode`, `fallback_used`, `notice`, and `think`.

## API documentation

With `web` running:

- Swagger UI: http://127.0.0.1:8000/api/docs/
- OpenAPI schema: http://127.0.0.1:8000/api/schema/
- Django admin: http://127.0.0.1:8000/admin/

## Checks, migrations, and tests

Run Django checks and migration consistency checks in the web container:

```bash
docker compose exec -T web python manage.py check
docker compose exec -T web python manage.py makemigrations --check --dry-run
```

Run focused tests or the full backend suite through Docker Compose:

```bash
docker compose exec -T web python manage.py test apps.resources apps.access_control
docker compose exec -T web python manage.py test apps.ai_search apps.document_processing
docker compose exec -T web python manage.py test
```

Do not use `docker compose down -v` unless intentionally deleting development database and vector data.
