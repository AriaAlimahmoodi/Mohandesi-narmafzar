# Sprint 3 Backend Completion Report

## 1. Scope

This report documents the Backend work for Sprint 3 of the Digital Library Management and Archiving System.

The Backend team is responsible for APIs, server-side access control, file delivery, persistence, automated tests, and technical documentation. The React frontend and its user interface are handled separately by the Frontend team.

## 2. Sprint 3 objectives

- Provide permission-controlled online reading for PDF and EPUB resources.
- Keep reading and downloading permissions independent.
- Support HTTP byte-range requests for partial file delivery.
- Record reading activity and expose reading statistics in the dashboard.
- Verify the implementation through automated tests.
- Update API and project documentation.

## 3. Online reading API

The following endpoint was added:

`GET /api/v1/resources/{resource_id}/files/{file_id}/read/`

The endpoint:

- Checks resource access using the READ operation before serving the file.
- Returns 404 when the resource, active file, or required permission is unavailable.
- Serves PDF and EPUB files inline with their corresponding MIME types.
- Uses streaming responses and reads file data in chunks of up to 64 KiB.
- Closes the underlying file handle when the response is closed.

### HTTP Range support

Single byte-range requests are supported:

- Valid ranges return `206 Partial Content`.
- `Content-Range`, `Content-Length`, and `Accept-Ranges` are provided.
- Unsatisfiable ranges return `416 Range Not Satisfiable`.
- Multiple ranges currently fall back to a complete `200 OK` response.

## 4. Access control and activity tracking

READ and DOWNLOAD are independent operations:

- READ permission does not grant download access.
- DOWNLOAD permission does not grant online reading access.
- Access checks are performed on the server, not merely by hiding frontend controls.

Successful online reading creates a `READ` resource activity record. Authenticated users are associated with their activity; anonymous reads are recorded without a user association.

The dashboard was updated to include reading totals and reading counts in popular-resource statistics.

## 5. Database changes

The `ResourceActivity.EventType` choices were extended with the `READ` event.

Migration:

`apps/resources/migrations/0009_alter_resourceactivity_event_type.py`

## 6. Automated test results

The full Backend test suite was executed using the dedicated Django test settings:

- Tests discovered: 313
- Passed: 311
- Skipped: 2
- Failures: 0
- Errors: 0
- Duration: 113.572 seconds

The focused resource access test class was also executed separately:

- Tests discovered: 15
- Passed: 15
- Failures: 0
- Errors: 0
## 7. Continuous integration

The Backend CI workflow was updated to define checkout and Python setup as separate steps, with Python dependency caching configured.
Both `sprint-2/backend-foundation` and `sprint-3/backend-foundation` are configured as push and pull-request branch filters.

The Sprint 3 workflow configuration has been updated locally. A successful GitHub Actions run for Sprint 3 has not yet been claimed.
## 8. Known limitations and responsibility boundaries

- Multiple HTTP byte ranges are not implemented; such requests currently receive the complete file response.
- The Backend provides the authorized reading endpoint. The React reading interface and browser-side presentation remain the Frontend team's responsibility.
- This report documents the tested Backend implementation and does not claim completion of frontend functionality.
## 9. Related documentation

- `README.md`: API endpoints, access behavior, and latest local test results.
- `docs/backup-restore-validation.md`: PostgreSQL backup and isolated restore validation.
