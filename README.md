# TASK Vault v1.0

**SOXTA GROUPS · R&D portfolio · AI-assisted local SQLite backup prototype**

TASK Vault creates a consistent local SQLite snapshot, records a SHA-256 manifest, verifies its integrity, and restores it into a new file. Learn a full backup and recovery workflow without touching a production database.

```text
Source SQLite ── backup API ──> Snapshot ── SHA-256 + integrity check
                                       └─> Manifest
Snapshot + manifest ── verify ──> New recovered SQLite database
```

## Quick start

Requires Python 3.10+; no dependencies, cloud account, or internet access. Run in the project directory.

```bash
python demo.py demo.sqlite
python vault.py backup demo.sqlite backups demo-001
python vault.py list backups
python vault.py verify backups/demo-001
python vault.py restore backups/demo-001 recovered.sqlite
```

Use `python3` instead of `python` if that is your installed command. The optional demo creates two fictional inventory records. The demo and restore commands never overwrite existing files. For another trial, choose a new backup name and new destination filename.

To inspect the recovered data:

```bash
python -c "import sqlite3; c=sqlite3.connect('recovered.sqlite'); print(c.execute('SELECT * FROM inventory ORDER BY sku').fetchall()); c.close()"
```

Expected rows:

```text
[('D-001', 'Sample notebook', 7), ('D-002', 'Sample pencil', 12)]
```

## Commands

| Command | Purpose |
|---|---|
| backup SOURCE ROOT NAME | Create a new named snapshot bundle |
| list ROOT | List manifest status; does not perform full verification |
| verify BUNDLE | Check SHA-256, file size and SQLite integrity |
| restore BUNDLE DESTINATION | Verify a staged copy and restore to a new destination |

A completed backup looks like:

```text
backups/
  demo-001/
    snapshot.sqlite
    manifest.json
```

Backup names must contain 1–64 letters, digits, hyphens, underscores or dots, starting with a letter/digit. The manifest contains the backup format, UTC creation timestamp, fixed snapshot filename, byte count and SHA-256 digest. Invalid names and unexpected manifest fields are rejected. Commands print JSON results; errors print to stderr and return exit status 2.

## Safety and consistency

- SQLite's online backup API reads the source database in read-only mode and copies a consistent committed snapshot including committed WAL content. It is not a raw copy of a live database. A progress callback bounds prolonged backup retries to roughly 30 seconds.
- A new directory is exclusively reserved for each backup. A staged database is checked and written before the manifest is atomically renamed into position. An interrupted process may leave an incomplete bundle, which cannot be restored and is marked incomplete by list. Name collisions are never silently reused.
- Restore copies bytes to a new temporary file in the destination directory, validates the exact copied SHA-256, checks SQLite integrity, then atomically hard-links to a new destination. Existing destinations, including SQLite sidecar files and symlinks, are refused. Hard-link support is required; failure is reported without falling back to overwriting.
- File data is flushed before publication; the original database is not deleted or modified by this tool. Snapshots are treated as standalone read-only files during verification.

## Verification

```bash
python -m unittest -v
```

Integration tests execute the actual demo and vault CLI commands using temporary synthetic databases. They cover round-trip recovery, committed WAL content while a live connection is open, point-in-time recovery, name and restore collisions, stale sidecars, tampered files, invalid SQLite even with a recalculated hash, manifest path injection, incomplete backup handling, and invalid input cleanup. See TEST-RESULTS.txt for actual output.

## Scope and limitations

This project was built with AI assistance for the SOXTA GROUPS R&D portfolio. It is a local educational prototype, not a production backup system. Files contain plaintext SQLite data and should not be publicly committed or used for confidential customer data. SHA-256 detects accidental corruption or modifications relative to a trusted manifest, but an attacker who can replace both snapshot and manifest can forge it; no digital signatures or encryption are implemented. The tool assumes a trusted local filesystem, one operator and no concurrent destination manipulation. It does not implement retention schedules, off-site backups, continuous streaming, system-wide access control, directory-level power-loss recovery guarantees, or replication, and does not support other database engines. Restores require a filesystem supporting hard links; behavior was verified in the local development environment, not every operating system. Validate your recovery process independently before relying on any backup product for important data.
