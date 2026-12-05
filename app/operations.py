"""Persistent operator controls, shared with the SSH-only CLI."""
def initialize(db):
    db.executescript('''CREATE TABLE IF NOT EXISTS operator_control(singleton INTEGER PRIMARY KEY CHECK(singleton=1),revision INTEGER NOT NULL DEFAULT 0,paused INTEGER NOT NULL DEFAULT 0,resume_at INTEGER,message TEXT NOT NULL DEFAULT '');
    INSERT OR IGNORE INTO operator_control(singleton) VALUES(1);
    CREATE TABLE IF NOT EXISTS blocked_words(id TEXT PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS blocked_spellings(word TEXT PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS blocked_readings(reading TEXT PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS operator_log(at INTEGER NOT NULL,action TEXT NOT NULL,detail TEXT NOT NULL);''')
    if 'pause_at' not in {r[1] for r in db.execute('PRAGMA table_info(operator_control)')}:
        db.execute('ALTER TABLE operator_control ADD COLUMN pause_at INTEGER')

def control(db,t):
    rev,paused,resume,message,pause_at=db.execute('SELECT revision,paused,resume_at,message,pause_at FROM operator_control WHERE singleton=1').fetchone()
    maintenance=bool(paused and (pause_at is None or t>=pause_at) and (resume is None or t<resume))
    # Only deployment drain schedules an owned pause_at; manual pauses do not.
    return {'revision':rev,'maintenance':maintenance,'deploymentMaintenance':maintenance and pause_at is not None and resume is None,'resumeAt':resume,'announcement':message}


def trim_operator_log(db,t,days=365,maximum=10000):
    db.execute('DELETE FROM operator_log WHERE at<?',(t-days*86400000,))
    db.execute('DELETE FROM operator_log WHERE rowid IN (SELECT rowid FROM operator_log ORDER BY rowid DESC LIMIT -1 OFFSET ?)',(maximum,))

# Every selection path uses the same exact-match policy, including new dictionary IDs.
ELIGIBLE = " AND NOT EXISTS (SELECT 1 FROM blocked_words b WHERE b.id=w.id) AND NOT EXISTS (SELECT 1 FROM blocked_spellings b WHERE b.word=w.word) AND NOT EXISTS (SELECT 1 FROM blocked_readings b WHERE b.reading=w.reading)"

def migrate(db):
    version=db.execute('PRAGMA user_version').fetchone()[0]
    if version>1:raise RuntimeError('Database schema newer than this application')
    # Existing schema initializers are idempotent, including legacy databases.
    db.execute('PRAGMA user_version=1')
