from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).parent


class VaultCliTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.base=Path(self.temp.name)
        self.source=self.base/"source.sqlite"
        self.root=self.base/"backups"
        self.dest=self.base/"recovered.sqlite"
        p=subprocess.run([sys.executable,str(ROOT/"demo.py"),str(self.source)],
                         capture_output=True,text=True,timeout=15)
        self.assertEqual(p.returncode,0,p.stderr)

    def tearDown(self):
        self.temp.cleanup()

    def run_vault(self,*args,success=True):
        proc=subprocess.run([sys.executable,str(ROOT/"vault.py"),*map(str,args)],
                            capture_output=True,text=True,timeout=40)
        self.assertEqual(proc.returncode,0 if success else 2,proc.stderr)
        return json.loads(proc.stdout) if success else proc.stderr

    def backup(self,name="daily"):
        self.assertTrue(self.run_vault("backup",self.source,self.root,name)["verified"])
        return self.root/name

    def rows(self,path):
        with closing(sqlite3.connect(path)) as conn:
            return conn.execute("SELECT * FROM inventory ORDER BY sku").fetchall()

    def test_roundtrip_and_listing(self):
        bundle=self.backup()
        self.assertTrue(self.run_vault("verify",bundle)["verified"])
        self.assertEqual(self.run_vault("list",self.root)[0]["name"],"daily")
        self.assertTrue(self.run_vault("restore",bundle,self.dest)["verified"])
        self.assertEqual(self.rows(self.source),self.rows(self.dest))

    def test_live_wal_backup(self):
        with closing(sqlite3.connect(self.source)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("INSERT INTO inventory VALUES ('D-003','Synthetic WAL item',23)")
            conn.commit()
            self.assertTrue(Path(str(self.source)+"-wal").exists())
            bundle=self.backup("wal")
            self.run_vault("restore",bundle,self.dest)
            self.assertEqual(self.rows(self.source),self.rows(self.dest))
            self.assertEqual(len(self.rows(self.dest)),3)

    def test_snapshot_is_point_in_time(self):
        bundle=self.backup()
        with closing(sqlite3.connect(self.source)) as conn:
            conn.execute("UPDATE inventory SET quantity=999")
            conn.commit()
        self.run_vault("restore",bundle,self.dest)
        self.assertNotEqual(self.rows(self.source),self.rows(self.dest))
        self.assertEqual(self.rows(self.dest)[0][2],7)

    def test_backup_collision(self):
        bundle=self.backup()
        manifest=(bundle/"manifest.json").read_bytes()
        self.run_vault("backup",self.source,self.root,"daily",success=False)
        self.assertEqual((bundle/"manifest.json").read_bytes(),manifest)

    def test_restore_collision(self):
        bundle=self.backup()
        self.dest.write_bytes(b"existing")
        self.assertIn("already exists",self.run_vault("restore",bundle,self.dest,success=False))
        self.assertEqual(self.dest.read_bytes(),b"existing")

    def test_existing_sidecar_refused(self):
        bundle=self.backup()
        sidecar=Path(str(self.dest)+"-wal")
        sidecar.write_bytes(b"old wal")
        self.assertIn("sidecar",self.run_vault("restore",bundle,self.dest,success=False))
        self.assertFalse(self.dest.exists())
        self.assertEqual(sidecar.read_bytes(),b"old wal")

    def test_tampered_snapshot(self):
        bundle=self.backup()
        snapshot=bundle/"snapshot.sqlite"
        with snapshot.open("ab") as file:
            file.write(b"tampered")
        self.assertIn("SHA-256 mismatch",self.run_vault("verify",bundle,success=False))
        self.assertIn("SHA-256 mismatch",self.run_vault("restore",bundle,self.dest,success=False))
        self.assertFalse(self.dest.exists())
        self.assertFalse(list(self.base.glob(".vault-restore-*")))

    def test_corruption_even_with_rehashed_manifest(self):
        bundle=self.backup()
        bad=b"not sqlite"
        (bundle/"snapshot.sqlite").write_bytes(bad)
        path=bundle/"manifest.json"
        manifest=json.loads(path.read_text())
        manifest.update(size_bytes=len(bad),sha256=hashlib.sha256(bad).hexdigest())
        path.write_text(json.dumps(manifest))
        self.run_vault("verify",bundle,success=False)
        self.run_vault("restore",bundle,self.dest,success=False)
        self.assertFalse(self.dest.exists())

    def test_invalid_source_cleanup(self):
        self.source.write_bytes(b"not a database")
        self.run_vault("backup",self.source,self.root,"bad",success=False)
        self.assertFalse((self.root/"bad").exists())

    def test_path_traversal_name(self):
        self.assertIn("backup name",self.run_vault("backup",self.source,self.root,"../outside",success=False))
        self.assertFalse((self.base/"outside").exists())

    def test_manifest_path_injection(self):
        bundle=self.backup()
        manifest=bundle/"manifest.json"
        doc=json.loads(manifest.read_text())
        doc["filename"]="../source.sqlite"
        manifest.write_text(json.dumps(doc))
        self.assertIn("invalid manifest",self.run_vault("verify",bundle,success=False))

    def test_partial_backup_listed_but_never_restored(self):
        partial=self.root/"partial"
        partial.mkdir(parents=True)
        (partial/"snapshot.sqlite").write_bytes(self.source.read_bytes())
        listing=self.run_vault("list",self.root)
        self.assertIn("incomplete",listing[0]["status"])
        self.run_vault("restore",partial,self.dest,success=False)
        self.assertFalse(self.dest.exists())

    def test_symlink_restore_refused(self):
        bundle=self.backup()
        self.dest.symlink_to(self.source)
        original=self.source.read_bytes()
        self.run_vault("restore",bundle,self.dest,success=False)
        self.assertEqual(self.source.read_bytes(),original)


if __name__=="__main__":
    unittest.main()
