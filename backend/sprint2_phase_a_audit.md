# Sprint 2 Backend Final Traceability Audit

Repository branch: `sprint-2/backend-foundation`
HEAD: `cc0052d`
Baseline: `origin/main` initial commit; final branch verification: `sprint-2/backend-foundation` at `cc0052d`. Local acceptance suite: Docker Compose PostgreSQL test database.

## Latest verification snapshot

- Verified branch HEAD: `cc0052d` (`test(security): add HTTPS redirect coverage and test settings`).
- Full local suite with `--settings=config.test_settings --keepdb`: 305 discovered, 303 passed, 2 skipped, 0 failures, 0 errors.
- GitHub Actions for the latest pushed Sprint 2 change: owner-confirmed green/success run.
- HTTPS redirect tests: 2 passed; production `SECURE_SSL_REDIRECT=True` remains enabled.
- Live OCR worker/Qdrant integration test: 1 passed with a dedicated temporary collection.
- This report distinguishes automated test evidence from deployment/operational checks that have not been executed.

## A. Mandatory Sprint 2 backend requirements

| ID | Requirement | Implementation | API | Existing test evidence | Verification | Status | Remaining action |
|---|---|---|---|---|---|---|---|
| S2-01 | Register PDF/EPUB resources with metadata and optional ISBN | `apps/resources/models.py`, `serializers.py`, `validators.py`, `services.py` | `POST /api/v1/resources/` | `resources/tests.py`: valid PDF/EPUB, invalid PDF/EPUB, missing ISBN-related cases | Docker suite | COMPLETE | None |
| S2-02 | Reject invalid content, extension, MIME, unsupported, and oversized files | `ResourceFile` validator and serializer | Resource create/update/bulk | `test_invalid_pdf_content`, `test_invalid_epub_mimetype`, `test_compressed_epub_mimetype`, `test_unsupported_file_extension`, `test_file_size_limit` | Docker suite | COMPLETE | File-limit value should remain documented in README/environment |
| S2-03 | Draft-to-published-to-archived lifecycle | `resources/services.py` | publish/archive/detail endpoints | `test_publish_archive_are_audited_and_archive_is_idempotent` | Docker suite | COMPLETE | None |
| S2-04 | Publication validates title, policy, active file, size, type, and SHA-256 | `validate_resource_for_publication()` | `POST /api/v1/resources/{id}/publish/` | `test_publish_requires_valid_policy_and_active_file` | Docker suite | COMPLETE | None |
| S2-05 | Librarian scope and Super Admin lifecycle authority | resource permissions and access service | resource lifecycle endpoints | `test_only_librarian_can_archive_or_publish`, `test_super_admin_can_download` | Docker suite | COMPLETE | Additional denied outside-scope librarian matrix remains advisable |
| S2-06 | Archived resources unavailable to ordinary users | `get_accessible_resources()`, permission service | detail/search/download | `test_archived_resource_is_not_searchable`, archived lifecycle tests | Docker suite | COMPLETE | None |
| S2-07 | Permanent deletion is audited and cleans files/search references | `delete_resource()` | `DELETE /api/v1/resources/{id}/` | `test_super_admin_delete_cleans_related_data_and_audits`, `test_regular_user_cannot_delete_resource` | Mocked Qdrant cleanup; actual file/database deletion | PARTIAL | Real Qdrant deletion was not executed; external cleanup remains unverified |
| S2-07A | Permanent deletion is restricted to Super Admin | `delete_resource()`, resource API view, Django ResourceAdmin | `test_super_admin_delete_cleans_related_data_and_audits`, `test_librarian_cannot_permanently_delete_resource` | Docker suite | COMPLETE | Librarian and normal-user deletion return 403 |
| S2-03A | A Librarian can create and complete a fileless draft | `ResourceSerializer.create()`, `register_resource()` | `test_librarian_can_create_fileless_draft`, `test_fileless_draft_cannot_be_published` | Docker suite | COMPLETE | Publication still requires title, policy and active file |
| S2-08 | SHA-256 duplicate detection independent of filename/title | resource validator/service, database unique constraint | resource create/bulk/replacement | duplicate replacement and SHA-256 tests | Docker suite | COMPLETE | Explicit identical-content/different-name test can be strengthened |
| S2-09 | Bulk registration independent per-row outcomes and cleanup | `BulkResourceRegistrationView`, resource serializer/service | `POST /api/v1/resources/bulk/` | `test_bulk_registration_returns_per_item_results`, failed-save cleanup test | Docker suite | COMPLETE | Repeated bulk idempotency request lacks a cross-request integration assertion |
| S2-10 | Separate metadata, preview, read, download, and manage operations | `AccessGrant.Operation`, permission service | resource and file endpoints | `access_control/tests.py` and `test_api.py` operation/grant tests | Docker suite | COMPLETE | Operation matrix is spread across tests; full five-operation matrix could be consolidated |
| S2-11 | Direct and group grants, collection grants, validity windows | `access_control/models.py`, `services/permissions.py` | grant/group admin APIs | direct, group, collection, expiry, and inactive-group tests | Docker suite | COMPLETE | Exact future-boundary tests can be expanded |
| S2-12 | Inactive users and inactive groups deny access | permission service and grant membership filter | protected resource/file/search APIs | `test_inactive_group_grant_is_denied`, `test_inactive_user_cannot_access_resource` | Docker suite | COMPLETE | None |
| S2-13 | Librarian outside scope denied; explicitly granted/owned allowed | permission service and resource permissions | lifecycle/detail/update | `test_librarian_cannot_access_another_librarians_draft`, valid-grant access, expired-grant denial, and public-resource management denial | Docker suite; explicit denial matrix added in `c25e5ff` | COMPLETE | None for the tested scope matrix |
| S2-14 | Super Admin active behavior and inactive denial | `User.is_super_admin()`, permission checks | admin and resource APIs | `test_super_admin_can_access_resource`, `test_super_admin_cannot_access_with_inactive_account` | Docker suite | COMPLETE | None |
| S2-15 | Subscription active/future/expired/cancelled/inactive-plan behavior | subscription models/services/views | my/admin subscription APIs | lifecycle tests in `subscriptions/tests.py` | Docker suite | COMPLETE | Concurrent renewal integration test remains absent |
| S2-16 | Exact expiration boundary denies access | `can_access_resource`, subscription `is_valid` | detail/search/download | `test_due_active_subscription_expires_at_boundary_and_is_audited`, expired tests | Docker suite | COMPLETE | Microsecond-level concurrent boundary test is not present |
| S2-17 | Renew active from old end date; renew expired/cancelled from now | `AdminSubscriptionActionView` | `POST /api/v1/admin/subscriptions/{id}/renew/` | active renew and added expired/cancelled renew tests | Docker suite | COMPLETE | No PostgreSQL thread-level concurrent renewal test |
| S2-18 | Plan mappings restrict only mapped resources/collections | permission and subscription mapping services | plan mapping and resource APIs | plan resource/collection restriction tests | Docker suite | COMPLETE | None |
| S2-19 | User can view/cancel only own subscription | subscription views | my-subscriptions APIs | own/cancel/IDOR tests | Docker suite | COMPLETE | None |
| S2-20 | Subscription cancellation/expiration immediate in subsequent requests | permission service plus status checks | detail/search/download | expired/cancelled tests | Docker suite | COMPLETE | A combined revoked-grant/search/cache integration test is not consolidated |
| S2-21 | Search metadata fields and OCR/EPUB text | `resources/search.py`, OCR models/services | `GET /api/v1/resources/search/` | metadata/OCR/EPUB search tests | Docker suite | COMPLETE | None |
| S2-22 | Combined filters, OR within one filter, AND between filters | `apply_resource_filters()` | search/AI search | resource search tests | Docker suite | COMPLETE | Explicit multi-language OR test is sparse |
| S2-23 | Persian normalization and diacritics/whitespace/half-space | `normalize_text()` and DB expression | search | Persian, diacritic, half-space tests | Docker suite | COMPLETE | None |
| S2-24 | Calendar type, year/range, sorting, stable unique tie-breaker | search filter/sort implementation | search | search filter/sort tests | Docker suite | COMPLETE | Full pagination stable-order acceptance test could be stronger |
| S2-25 | Invalid year/page/filter responses and empty results | search Paginator and filter parsing | search | invalid and empty-result tests are present in resource suite | Docker suite | COMPLETE | Verify test names before final claim in future audit |
| S2-26 | Search result visibility and count use permissions | `get_accessible_resources()`, `can_access_resource()` | search | permission-aware OCR/text and visibility tests | Docker suite | COMPLETE | None |
| S2-27 | OCR text never exposed without READ | search and retrieval permission checks | search/AI search/download | `test_ocr_text_is_not_exposed_without_read_permission` | Docker suite | COMPLETE | Real external vector service not used |
| S2-28 | Archived/revoked resources disappear subsequent search | search starts from accessible resources | search/detail/download | `test_grant_revocation_immediately_blocks_search_and_download` revokes READ and DOWNLOAD grants, then verifies search count becomes zero and download is denied | Docker suite; regression added in `4a9107c` | COMPLETE | None for the tested READ/DOWNLOAD revocation sequence |
| S2-29 | Active file only is indexed/searchable | OCR index and search logic | OCR/search | active-file and EPUB text tests | Docker suite | COMPLETE | Replacement stale-text test could be consolidated |
| S2-30 | OCR failure visible and retry-safe | OCR job status/error fields | OCR job APIs/worker | failure and retry tests | Docker suite | COMPLETE | Real worker/Qdrant retry not exercised |
| S2-31 | EPUB archive traversal/link/size protection | EPUB extraction implementation | OCR extraction | path traversal, symlink, entry count, expansion, malformed archive tests | Docker PostgreSQL test suite | COMPLETE | Live worker integration remains separate |
| S2-31A | EPUB path traversal, ZIP symlinks, entry count, and expansion are rejected | `document_processing/services/ocr_service.py` | OCR extraction | `document_processing/test_ocr.py`: path traversal, symlink, entry count, expansion, malformed archive tests | PostgreSQL-backed Docker test suite | COMPLETE | Live ZIP extraction never writes files to disk |
| S2-31B | Replaced/deleted files cannot continue into OCR indexing | `document_processing/services/ocr_service.py` | OCR worker and retry endpoint | `test_replaced_file_prevents_old_job_from_indexing`, `test_deleted_resource_job_is_not_indexed` | Docker test suite | COMPLETE | Live deletion concurrent with a running worker remains integration-unverified |
| S2-31C | Failed OCR/indexing jobs can be retried safely | `document_processing/views.py` | `POST /api/v1/ocr/{id}/retry/` | librarian retry and regular-user denial tests | Docker test suite | COMPLETE | Worker reprocessing behavior remains unit-tested |
| S2-31E | OCR worker survives deletion of an OCR job during processing | `process_ocr_jobs.py` | `test_worker_continues_when_job_is_deleted_during_processing` | Docker PostgreSQL test suite | COMPLETE | Real multi-worker interruption remains optional integration verification |
| S2-31F | Draft and archived resources are not indexed | `process_ocr_job()` | `test_draft_resource_job_is_not_indexed`, `test_archived_resource_job_is_not_indexed` | Docker suite | COMPLETE | Live Qdrant cleanup remains unverified |
| S2-31D | Real PostgreSQL concurrent publication, renewal, file replacement, duplicate registration, and bulk registration | `test_postgres_acceptance.py` | lifecycle/admin/bulk APIs | five dedicated `TransactionTestCase` thread tests | Docker PostgreSQL | COMPLETE | GitHub CI and live external Qdrant integration remain separate |
| S2-32 | Admin resource, user, group, grant, subscription, collection APIs | corresponding app APIs | `/api/v1/admin/*` | API test modules | Docker suite | COMPLETE | None |
| S2-33 | Audit actor/action/target/time/result and safe metadata | `access_control/audit.py`, `AuditLog` | sensitive operations | audit test modules | Docker suite | COMPLETE | Ordinary-user audit alteration should remain explicitly tested |
| S2-34 | Password change, password validation, no password output/audit | identity serializer/view | `POST /api/v1/auth/password/change/` | `apps/identity/test_security.py` | Docker suite after modification | COMPLETE | Existing access tokens remain valid until expiry by documented policy |
| S2-35 | Password change invalidates outstanding refresh tokens | password-change view plus token blacklist | password-change and refresh endpoints | password-change refresh invalidation test | Docker suite after modification | COMPLETE | Access-token invalidation not claimed |
| S2-36 | Logout blacklists refresh token | identity logout view | `POST /api/v1/auth/logout/` | logout success/invalid/refresh tests | Docker suite after modification | COMPLETE | None |
| S2-37 | Login/registration throttling | scoped DRF throttles and settings | login/register endpoints | identity throttle test | Docker suite after modification | COMPLETE | Configurable rates verify behavior |
| S2-38 | Inactive accounts denied protected endpoints | JWT user and permission checks | all authenticated endpoints | inactive user tests | Docker suite | COMPLETE | None |
| S2-39 | Production secrets, hosts, debug, cookies and headers | Django settings and Compose environment | all HTTP endpoints | Django check; no production startup test | Settings verified; live TLS not verified | PARTIAL | Live HTTPS/HSTS/CORS deployment not verified |
| S2-40 | Backup/restore PostgreSQL and media documented | README procedure | operational | no live backup test | Procedure documented; not executed | PARTIAL | Restore should be executed in staging before production use |
| S2-41 | OpenAPI/Swagger documents actual API | drf-spectacular configuration | `/api/schema/`, `/api/docs/` | schema generation and Django check | `drf-spectacular` installed; endpoint behavior not fully audited per contract | PARTIAL | Add explicit operation/permission/response documentation where missing |

## B. Sprint 3 / secondary requirements

| ID | Requirement | Status | Evidence/remaining action |
|---|---|---|---|
| S3-01 | Agentic AI RAG answer pipeline | NOT APPLICABLE/BONUS | Existing Ollama/Qdrant retrieval is implemented but remains bonus unless specification makes complete pipeline mandatory |
| S3-02 | OCR/AI citation page/chunk location | PARTIAL | Citations and chunk IDs exist in tests; real external-vector and page-location integration unverified |
| S3-03 | Payment gateway integration | NOT APPLICABLE/BONUS | Mock payment functionality exists; real gateway not required in known Sprint 2 scope |
| S3-04 | Frontend/PWA/UI features | NOT APPLICABLE | Backend-only responsibility; no frontend implementation changed |

## C. Optional/bonus features

| ID | Feature | Status | Notes |
|---|---|---|---|
| O-01 | Live Ollama integration | BLOCKED/OPTIONAL | No live Ollama integration claim; unit tests use mocks |
| O-02 | Live Qdrant integration | BLOCKED/OPTIONAL | Qdrant service exists locally, but cleanup/retrieval integration is not claimed verified |
| O-03 | Search benchmark | MISSING | Add measured benchmark with dataset size and environment; no inventing data |
| O-04 | Real-time OCR progress UI | NOT APPLICABLE | Frontend concern |

## Security verification policy

- Password change invalidates all outstanding refresh tokens for the user.
- Refresh/logout tokens are blacklisted.
- Access tokens are short-lived and remain valid until configured expiry; password change does not claim access-token revocation unless a custom token-version mechanism is added.
- Blacklisted, malformed, expired refresh tokens are rejected by SimpleJWT.
- Audit events never include passwords or JWT values.

## External integrations

- PostgreSQL is used by Docker test execution.
- Ollama/Qdrant ordinary unit tests use mocks or isolated stubs.
- Live Ollama integration: verified reachable; `bge-m3:latest` embedding and `qwen3:4b` chat both returned HTTP 200.
- Live Qdrant integration: verified upsert, search and point deletion against the running Docker Qdrant service.
- Live Tesseract integration: verified Tesseract 5.5.0 against `ocr_scan.png`.
- Live PDF extraction: verified against `downloaded_resource.pdf` with 1963 extracted characters.
- GitHub Actions: the repository owner confirmed a green/success run for the latest pushed Sprint 2 change; the workflow is active on `sprint-2/backend-foundation`.
