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
- Librarians may create, complete, publish, archive and manage resources within their scope, but only a Super Admin can permanently delete a resource.
- A Librarian or registered user can create an incomplete draft; publication remains blocked until a title, access policy and valid active file are present.
- OCR and vector indexing are only valid for active files belonging to published resources.
- `DELETE /api/v1/resources/{id}/` permanently removes an authorized resource, its files, OCR jobs, chunks, grants, and other cascading relations. It records a `RESOURCE_DELETED` audit snapshot and attempts Qdrant cleanup before database deletion. File storage cleanup runs after transaction commit.

Main resource endpoints:

- `GET, POST /api/v1/resources/`
- `GET, PATCH, PUT, DELETE /api/v1/resources/{id}/`
- `POST /api/v1/resources/{id}/publish/`
- `POST /api/v1/resources/{id}/archive/`
- `GET /api/v1/resources/{id}/files/{file_id}/download/`
- `GET /api/v1/resources/{id}/files/{file_id}/read/`
- `GET /api/v1/resources/search/`
- `POST /api/v1/resources/bulk/`

Online reading requires the independent `READ` permission; it does not grant `DOWNLOAD` access, and download permission does not grant reading access. The read endpoint serves PDF/EPUB files inline and supports single-byte-range requests (`206 Partial Content`). Unsatisfiable ranges return `416`; multiple ranges currently fall back to a full `200` response.

Publish/archive requests include `expected_updated_at` in the request body. Bulk registration accepts multipart form data with an `items` JSON array. Each item names its uploaded file using `file_key`; the response reports success or a validation failure per item. Registration uses the regular serializer and file validation, including SHA-256 duplicate detection.

## Search and management filters

Resource search supports query matching over resource metadata and readable extracted text, pagination, category/category IDs, language, file type, year or year range with calendar, access status, and sorting (`relevance`, `title`, `publication_year`, `created_at`). Query text can match title, publisher, keywords, description, authors, category, tags, and readable extracted content.

Authenticated Librarians and Super Admins may additionally request lifecycle status (`DRAFT`, `PUBLISHED`, `ARCHIVED`) and latest active-file `ocr_status` / `indexing_status` filters. These management filters are rejected for ordinary users. File type, category, language, year/calendar and sort validation is shared with Agentic AI retrieval. OCR text and snippets are selected only after READ permission is established.

The Django Resource admin also provides status, access policy, active file type, and OCR processing filters, with title/publisher/ISBN/keyword search.

## Files, OCR, EPUB, and vector indexing

Resource files are validated as PDF or EPUB, have SHA-256 duplicate checks and monotonically increasing versions, and allow one active file per resource. File replacement deactivates the previous version and activates the validated replacement.

Create an extraction job for an active file with:

`POST /api/v1/resources/{resource_file_id}/ocr/`

Retry a failed extraction or indexing job with:

`POST /api/v1/ocr/{job_id}/retry/`

Retry is restricted to Librarians and Super Admins with management scope for the resource. It resets the OCR and indexing state to pending and clears prior error text.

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

## Authentication and account security

- `POST /api/v1/auth/register/` creates a registered user. Registration is throttled with `DRF_REGISTRATION_THROTTLE_RATE`.
- `POST /api/v1/auth/login/` obtains access and refresh JWTs. Login is throttled with `DRF_LOGIN_THROTTLE_RATE`.
- `POST /api/v1/auth/refresh/` rotates only the access-token contract as configured; existing refresh behavior is preserved.
- `POST /api/v1/auth/password/change/` requires authentication and JSON fields `current_password` and `new_password`. Django password validators are applied and password values are never returned or written to the audit log.
- A successful password change blacklists all outstanding refresh tokens for the user. Existing access tokens remain valid only until their configured JWT expiry; the system does not currently add access-token revocation state.
- `POST /api/v1/auth/logout/` requires authentication and a `refresh` token. The refresh token is added to the JWT blacklist and cannot be refreshed again.

Invalid or already-blacklisted refresh tokens return a validation response and are not exposed in logs.

## Production security configuration

For development, `DJANGO_ENV=development` and `DJANGO_DEBUG=False` are safe defaults. Development can use the local secret fallback.

For production:

- Set `DJANGO_ENV=production`.
- Set a strong, externally managed `DJANGO_SECRET_KEY`; startup fails when it is missing.
- Set `DJANGO_DEBUG=False`; startup fails if debug is enabled.
- Set `DJANGO_ALLOWED_HOSTS` to an explicit comma-separated host list; wildcard hosts are rejected.
- Set `DJANGO_SECURE_SSL_REDIRECT=True` behind HTTPS as appropriate.
- Set `DJANGO_SECURE_HSTS_SECONDS` to a positive value only after HTTPS and domain rollout are verified.
- Use secure cookies and HTTPS termination; the settings enforce secure cookies in production.
- Keep database credentials and external-service credentials out of source control.

Development throttling and environment limits are configurable with `DRF_LOGIN_THROTTLE_RATE`, `DRF_REGISTRATION_THROTTLE_RATE`, `DRF_ANON_THROTTLE_RATE`, and `DRF_USER_THROTTLE_RATE`.

## Backup and restore

Do not run destructive volume commands. The existing Compose volumes are `postgres_data` and `qdrant_data`.

Create a PostgreSQL backup without stopping the stack:

```bash
docker compose exec -T db pg_dump -U library -d digital_library -Fc > digital_library.dump
```

Verify and restore it into an isolated test database first:

```bash
docker compose exec -T db createdb -U library digital_library_verify
docker compose exec -T db pg_restore -U library -d digital_library_verify --clean --if-exists < digital_library.dump
docker compose exec -T db psql -U library -d digital_library_verify -c "SELECT count(*) FROM django_migrations;"
```

Drop the verification database only after checking it:

```bash
docker compose exec -T db dropdb -U library digital_library_verify
```

Back up uploaded resource files from the backend media directory:

```bash
tar -czf digital-library-media.tgz -C backend/media .
```

Restore media into an isolated directory first and verify checksums and file counts before replacing live media:

```bash
mkdir verify-media
tar -tzf digital-library-media.tgz
tar -xzf digital-library-media.tgz -C verify-media
find verify-media -type f -print0 | sort -z | xargs -0 sha256sum
```

Never restore only PostgreSQL or only media without verifying both against the same backup point.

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
docker compose exec -T web python manage.py test apps.resources.test_postgres_acceptance
docker compose exec -T web python manage.py test
```

Do not use `docker compose down -v` unless intentionally deleting development database and vector data.

## Last verified backend test run

Verification branch: `sprint-3/backend-foundation`
Verified commits: b833f62 and 6713284 contain the online-reading implementation and permission tests. The final file-handle cleanup adjustment, CI updates, and Sprint 3 documentation remain in the local working tree.

Run the full suite with the dedicated test settings. These settings disable HTTPS redirection only for Django's test client; production settings remain unchanged:

```bash
docker compose exec -T web python manage.py test --settings=config.test_settings --keepdb --verbosity 1
```

Latest local Docker/PostgreSQL result:

- Tests discovered: 313
- Passed: 311
- Skipped: 2
- Failures: 0
- Errors: 0
- Duration: 113.572 seconds

Additional checks previously completed:

- Django system check: passed, 0 issues
- Migration consistency check: passed, no model changes detected
- HTTPS redirect security tests: 2 passed
- Live OCR worker/Qdrant integration test: 1 passed

The test suite includes mocked Ollama/Qdrant failure and OCR/indexing exceptions for fallback and failure-state coverage. Live integration checks are listed separately below. Test totals are local verification results; consult the GitHub Actions run for the CI result on the pushed commit.

## External integration verification

On the current Docker environment:

- PostgreSQL 19 was available and the real PostgreSQL concurrency acceptance tests passed.
- Qdrant live upsert, search and point-delete operations passed.
- Ollama was reachable and `bge-m3:latest` embedding plus `qwen3:4b` chat requests returned HTTP 200.
- Tesseract 5.5.0 recognized text from the existing OCR image.
- Live PDF text extraction returned 1963 characters from `downloaded_resource.pdf`.
- GitHub Actions workflow `.github/workflows/backend-ci.yml` is configured for `sprint-2/backend-foundation` and `sprint-3/backend-foundation`.
- The repository owner confirmed that the workflow run for the latest pushed Sprint 2 change completed with a green/success status. The run is separate from the local Docker test result.
