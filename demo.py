"""Create a new synthetic TASK Vault database. Never overwrites."""
import argparse
import os
from pathlib import Path
import sqlite3
from contextlib import closing

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument("destination",type=Path)
args=parser.parse_args()
fd=os.open(args.destination,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
os.close(fd)
try:
    with closing(sqlite3.connect(args.destination)) as db:
        db.execute("CREATE TABLE inventory (sku TEXT PRIMARY KEY, name TEXT, quantity INTEGER)")
        db.executemany("INSERT INTO inventory VALUES (?,?,?)",[
            ("D-001","Sample notebook",7),("D-002","Sample pencil",12)])
        db.commit()
except Exception:
    args.destination.unlink(missing_ok=True)
    raise
print(f"Created fictional sample database: {args.destination}")
