# Card 24 - Database Backup and Restore Validation

**Execution date:** 2026-12-02
**Environment:** Local Docker Compose staging environment
**Database:** `digital_library`
**Database engine:** PostgreSQL 19

## Backup

- Created with `pg_dump` using custom archive format (`-Fc`).
- Backup file: `Desktop\library-staging-backups\digital_library_20261202.dump`
- File size: 257,634 bytes (approximately 252 KiB).
- The backup was copied into the database container at `/tmp/digital_library_20261202.dump`.

## Backup Archive Validation

- Validated the archive using `pg_restore --list`.
- The archive was readable and contained 354 table-of-contents entries.
- The archive used custom format with gzip compression.
- The dump was created using PostgreSQL 19.0 tools.

## Isolated Restore

- Created a separate database named `digital_library_staging_restore`.
- Restored the backup into this staging database using PostgreSQL 19 tools inside the database container.
- Used `--no-owner`, `--no-privileges`, and `--exit-on-error`.
- The restore completed without errors.
- The restored staging database contained 36 tables.

## Verification

The following selected table row counts matched between the original and restored databases:

| Table | Original | Restored |
|---|---:|---:|
| `identity_user` | 9 | 9 |
| `resources_resource` | 104 | 104 |
| `resources_resourcefile` | 5 | 5 |
| `document_processing_ocrjob` | 2 | 2 |
| `django_migrations` | 56 | 56 |

This verifies selected record counts and the restored table structure. It does not represent a full row-by-row comparison of every table.

## Notes

- The original database was not used as the restore target.
- The backup file was kept outside the Git repository.
- The pgAdmin bundled `pg_restore` version 18.6 was not used because of the PostgreSQL 19 version mismatch. PostgreSQL 19 utilities inside the database container were used instead.
