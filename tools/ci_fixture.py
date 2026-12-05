"""Synthetic, tiny dictionary for CI; never downloaded from third parties."""
import pathlib, sqlite3, sys
from contextlib import closing
ROOT=pathlib.Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'tests'))
from test_game import SCHEMA,row
path=pathlib.Path(sys.argv[1] if len(sys.argv)>1 else 'data/dictionary.sqlite3');path.parent.mkdir(parents=True,exist_ok=True)
if path.exists():raise SystemExit('Refusing to overwrite dictionary')
with closing(sqlite3.connect(path)) as db,db:
    db.executescript(SCHEMA);db.executemany('INSERT INTO words VALUES(?,?,?,?,?,?,?,?,?,?)',[row('j:1','しし','しし'),row('j:2','しらし','しらし'),row('j:3','りす','りす'),row('j:4','しりとり','しりとり')])
