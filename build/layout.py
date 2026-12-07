"""The layout of the index files Sockseek reads (Sockseek.Server/SearchCompletions/SearchCompletionService.cs).

Every file has the same tables. Rowids follow popularity in every table, so a full-text match limited to the
first rows finds the best known. Bump FORMAT whenever the layout or the manifest changes in a way Sockseek must
know about: Sockseek reads manifest-<FORMAT>.json, so older versions keep the releases they understand.
"""
import os, sqlite3, time

from fold import search_text

FORMAT = 3
# The two- and three-letter prefix indexes keep short prefixes fast.
FTS = "fts5(text, content='', tokenize='unicode61 remove_diacritics 2', detail=none, columnsize=0, prefix='2 3')"
SCHEMA = """
    -- Each file stands alone: it has its own credit names.
    CREATE TABLE credit (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
    -- MusicBrainz's primary types by number; secondary types, such as Live+Compilation, by name.
    CREATE TABLE album_type (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
    CREATE TABLE album (rank INTEGER PRIMARY KEY, title TEXT NOT NULL, credit INT NOT NULL, year INT,
        type INT, secondary TEXT, bootleg INT NOT NULL, min_tracks INT, max_tracks INT, listeners INT NOT NULL, mbid BLOB NOT NULL,
        -- The front cover's release and image in the Cover Art Archive, and the album on Deezer, when known.
        cover_release BLOB, cover_image INT, deezer INT);
    -- An artist's MBID and Deezer artist find its picture.
    CREATE TABLE artist (rank INTEGER PRIMARY KEY, name TEXT NOT NULL, comment TEXT, listeners INT NOT NULL, mbid BLOB, deezer INT);
    -- A track's usual length in seconds, and how much shorter and longer its common recordings run; album is the album's rank.
    CREATE TABLE track (rank INTEGER PRIMARY KEY, title TEXT NOT NULL, credit INT NOT NULL, year INT, album INT,
        length INT, shorter INT, longer INT, listeners INT NOT NULL);
"""
started = time.time()


def log(message):
    print(f"[{time.time() - started:7.1f}s] {message}", flush=True)


def create(path):
    """A new index file, written as path.part until finish()."""
    for leftover in (path, path + ".part"):
        if os.path.exists(leftover):
            os.remove(leftover)
    db = sqlite3.connect(path + ".part")
    db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA cache_size=-2000000;" + SCHEMA)
    return db


def fill(db, table, rows):
    """Indexes the text of the rows selected as (rank, artist, title or aliases)."""
    db.execute(f"CREATE VIRTUAL TABLE {table}_fts USING {FTS}")
    cursor = db.execute(rows)
    while batch := cursor.fetchmany(200_000):
        db.executemany(f"INSERT INTO {table}_fts(rowid, text) VALUES (?, ?)", ((r, search_text(*parts)) for r, *parts in batch))
    db.execute(f"INSERT INTO {table}_fts({table}_fts) VALUES ('optimize')")
    log(f"{table}: {db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]:,} rows")


def finish(db, path):
    db.commit()
    for (name,) in db.execute("SELECT name FROM pragma_database_list WHERE name NOT IN ('main', 'temp')").fetchall():
        db.execute(f"DETACH {name}")
    db.execute("VACUUM")
    db.close()
    os.replace(path + ".part", path)
    log(f"{os.path.basename(path)}: {os.path.getsize(path) / 1e6:,.0f} MB")
