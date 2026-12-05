"""Durable round aggregates. Never copy individual voters or security identifiers."""

def initialize_round_archive(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS round_results (
        attempt INTEGER PRIMARY KEY,
        round INTEGER NOT NULL,
        letter TEXT NOT NULL,
        opened_at INTEGER NOT NULL,
        recorded_at INTEGER NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('voted','automatic','skipped_impaired','skipped_no_candidate')),
        winner_id TEXT,
        total_votes INTEGER NOT NULL,
        candidate_count INTEGER NOT NULL,
        participants INTEGER NOT NULL,
        observed_participants INTEGER,
        top_tie_count INTEGER NOT NULL,
        impaired INTEGER NOT NULL,
        missed_slots_before INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS round_results_opened_at ON round_results(opened_at);
    CREATE TABLE IF NOT EXISTS round_candidates (
        attempt INTEGER NOT NULL REFERENCES round_results(attempt),
        rank INTEGER NOT NULL,
        word_id TEXT NOT NULL,
        word TEXT NOT NULL,
        reading TEXT NOT NULL,
        votes INTEGER NOT NULL,
        PRIMARY KEY(attempt, rank)
    ) WITHOUT ROWID;
    ''')


def archive_round(db, state, rows, result, recorded_at, observed, impaired, aligned):
    """Called in the same transaction as history and state, after tallying.

    rows are the final randomized rank order, including a zero-vote automatic
    winner if selected. Only genuinely voted candidates count towards the tally.
    Missed slots between recorded attempts are counted, not replayed.
    """
    winner = rows[0] if rows else None
    total = result['total']
    count = len(rows) if total else 0
    tied = sum(r['n'] == winner['n'] for r in rows) if total else 0
    status = ('voted' if total else 'automatic') if winner else ('skipped_impaired' if impaired else 'skipped_no_candidate')
    missed = 0
    if aligned:
        prev = db.execute('SELECT opened_at FROM round_results ORDER BY attempt DESC LIMIT 1').fetchone()
        if prev is not None:
            missed = max(0, (result['started'] - prev[0]) // 30000 - 1)
    db.execute('''INSERT INTO round_results VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)''', (
        state['attempt'], state['round'], state['letter'], result['started'], recorded_at,
        status, winner['id'] if winner else None, total, count, result['participants'],
        observed, tied, int(impaired), missed))
    db.executemany('INSERT INTO round_candidates VALUES(?,?,?,?,?,?)', (
        (state['attempt'], rank, r['id'], r['word'], r['reading'], r['n'])
        for rank, r in enumerate(rows, 1)))
