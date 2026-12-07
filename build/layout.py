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


# Each check's query counts the rows it doubts. Structural ones allow none. The others allow a few odd entries,
# as MusicBrainz has some, but fail when a misread column spoils many: (query, share of rows allowed, problem).
CHECKS = {
    "album": [
        ("title = '' OR length(mbid) != 16 OR credit NOT IN (SELECT id FROM credit) OR listeners < 0", 0, "albums without a title, MBID or credit"),
        ("type IS NOT NULL AND type NOT IN (SELECT id FROM album_type)", 0, "albums of an unknown type"),
        ("min_tracks > max_tracks OR cover_release IS NOT NULL AND length(cover_release) != 16 OR deezer <= 0", 0, "albums with impossible track counts or cover links"),
        ("year IS NOT NULL AND year NOT BETWEEN 1800 AND CAST(strftime('%Y') AS INT) + 2", 0.001, "albums with implausible years"),
        ("max_tracks > 500", 0.001, "albums with implausible track counts"),
    ],
    "artist": [
        ("name = '' OR listeners < 0 OR mbid IS NOT NULL AND length(mbid) != 16 OR deezer <= 0", 0, "artists without a name or with impossible links"),
    ],
    "track": [
        ("title = '' OR credit NOT IN (SELECT id FROM credit) OR album IS NOT NULL AND album NOT IN (SELECT rank FROM album) OR listeners < 0",
         0, "tracks without a title or credit, or with a missing album"),
        ("year IS NOT NULL AND year NOT BETWEEN 1800 AND CAST(strftime('%Y') AS INT) + 2", 0.001, "tracks with implausible years"),
        ("length IS NOT NULL AND length NOT BETWEEN 1 AND 6 * 3600 OR shorter < 0 OR longer < 0", 0.001, "tracks with implausible lengths"),
    ],
}


def check(path):
    """The problems that make a built file unfit to publish: a layout other than SCHEMA's, or doubtful rows."""
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    expected = sqlite3.connect(":memory:")
    expected.executescript(SCHEMA)
    problems = []
    for (table,) in expected.execute("SELECT name FROM sqlite_schema WHERE type = 'table'"):
        columns = lambda source: source.execute(f"SELECT name, type, \"notnull\" FROM pragma_table_info('{table}')").fetchall()
        if columns(db) != columns(expected):
            problems.append(f"{table} has columns {columns(db)}, where the layout has {columns(expected)}")
    if problems:
        return problems
    for table, checks in CHECKS.items():
        total = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        for where, allowed, problem in checks:
            doubtful = db.execute(f"SELECT count(*) FROM {table} WHERE {where}").fetchone()[0]
            if doubtful > allowed * total:
                example = db.execute(f"SELECT * FROM {table} WHERE {where} LIMIT 1").fetchone()
                problems.append(f"{doubtful:,} of {total:,} {problem}, such as {example}")
    return problems
