"""The layout of the index files Sockseek reads (Sockseek.Server/SearchCompletions/SearchCompletionService.cs).

Every file has the same tables. Rowids follow popularity in every table, so a full-text match limited to the
first rows finds the best known. Bump FORMAT whenever the layout or the manifest changes in a way Sockseek must
know about: Sockseek reads manifest-<FORMAT>.json, so older versions keep the releases they understand.
"""
import os, sqlite3, time

from fold import search_text

FORMAT = 5
# A dump's date columns as one number that sorts, YYYYMMDD. An unknown month or day is 99 while the first of several
# dates is picked, so that a more exact one comes first, as MusicBrainz picks it.
SORTED_DATE = "year * 10000 + coalesce(month * 100 + coalesce(day, 99), 9999)"


def stored_date(date):
    """SQL for a date as the files have it, from one of SORTED_DATE: an unknown month or day is 00."""
    return f"{date} - ({date} % 100 = 99) * 99 - ({date} / 100 % 100 = 99) * 9900"


# The two- and three-letter prefix indexes keep short prefixes fast.
FTS = "fts5(text, content='', tokenize='unicode61 remove_diacritics 2', detail=none, columnsize=0, prefix='2 3')"
SCHEMA = """
    -- Each file stands alone: it has its own credit names.
    CREATE TABLE credit (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
    -- MusicBrainz's primary types by number; secondary types, such as Live+Compilation, by name.
    CREATE TABLE album_type (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
    -- An album's or track's date is when it first came out, as YYYYMMDD with 00 for an unknown month or day.
    -- Sockseek 4.0 reads the year, which takes no space.
    CREATE TABLE album (rank INTEGER PRIMARY KEY, title TEXT NOT NULL, credit INT NOT NULL, date INT,
        year INT AS (date / 10000), type INT, secondary TEXT, bootleg INT NOT NULL, min_tracks INT, max_tracks INT, listeners INT NOT NULL, mbid BLOB NOT NULL,
        -- The front cover's release and image in the Cover Art Archive, and the album on Deezer, when known.
        cover_release BLOB, cover_image INT, deezer INT);
    -- An artist's MBID and Deezer artist find its picture.
    CREATE TABLE artist (rank INTEGER PRIMARY KEY, name TEXT NOT NULL, comment TEXT, listeners INT NOT NULL, mbid BLOB, deezer INT);
    -- A track's usual length in seconds, and how much shorter and longer its common recordings run; album is the album's rank.
    CREATE TABLE track (rank INTEGER PRIMARY KEY, title TEXT NOT NULL, credit INT NOT NULL, date INT, year INT AS (date / 10000), album INT,
        length INT, shorter INT, longer INT, listeners INT NOT NULL);
"""
# relations.db: which of index.db's and long-tail.db's rows belong together. It names a row of either by a
# reference: twice its rank in index.db, or twice its rank in long-tail.db plus one. An album is referred to
# in the file that suggests it. The three files are of one build and are only read together.
RELATIONS = """
    -- The files the references are into, by the bit that tells them apart, and how many rows each has:
    -- a reader that finds other files beside this one must not follow its references.
    CREATE TABLE base (file INTEGER PRIMARY KEY, artists INT NOT NULL, albums INT NOT NULL, tracks INT NOT NULL);
    CREATE TABLE artist (mbid BLOB PRIMARY KEY, ref INT NOT NULL) WITHOUT ROWID;
    -- A suggested artist is known by its row.
    CREATE UNIQUE INDEX artist_ref ON artist(ref);
    -- The albums and tracks an artist is credited for, alone or with others.
    CREATE TABLE artist_album (artist INT NOT NULL, album INT NOT NULL, PRIMARY KEY (artist, album)) WITHOUT ROWID;
    CREATE TABLE artist_track (artist INT NOT NULL, track INT NOT NULL, PRIMARY KEY (artist, track)) WITHOUT ROWID;
    -- The tracks of all an album's releases, in the order of the releases that first have them.
    CREATE TABLE album_track (album INT NOT NULL, number INT NOT NULL, track INT NOT NULL, PRIMARY KEY (album, number)) WITHOUT ROWID;
"""
# recent.db alone says whose its albums and tracks are, by the artist's MBID and its own ranks: relations.db
# is of the base build and knows nothing newer.
RECENT_RELATIONS = """
    CREATE TABLE artist_album (artist BLOB NOT NULL, album INT NOT NULL, PRIMARY KEY (artist, album)) WITHOUT ROWID;
    CREATE TABLE artist_track (artist BLOB NOT NULL, track INT NOT NULL, PRIMARY KEY (artist, track)) WITHOUT ROWID;
"""
started = time.time()


def log(message):
    print(f"[{time.time() - started:7.1f}s] {message}", flush=True)


def create(path, schema=SCHEMA):
    """A new index file, written as path.part until finish()."""
    for leftover in (path, path + ".part"):
        if os.path.exists(leftover):
            os.remove(leftover)
    db = sqlite3.connect(path + ".part")
    db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA cache_size=-2000000;" + schema)
    return db


def fill(db, table, rows):
    """Indexes the text of the rows selected as (rank, then the names it is found by: artist, title, hidden names)."""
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
IMPLAUSIBLE_DATE = ("date IS NOT NULL AND (date / 10000 NOT BETWEEN 1800 AND CAST(strftime('%Y') AS INT) + 2 "
                    "OR date / 100 % 100 > 12 OR date % 100 > 31)")
CHECKS = {
    "album": [
        ("title = '' OR length(mbid) != 16 OR credit NOT IN (SELECT id FROM credit) OR listeners < 0", 0, "albums without a title, MBID or credit"),
        ("type IS NOT NULL AND type NOT IN (SELECT id FROM album_type)", 0, "albums of an unknown type"),
        ("min_tracks > max_tracks OR cover_release IS NOT NULL AND length(cover_release) != 16 OR deezer <= 0", 0, "albums with impossible track counts or cover links"),
        (IMPLAUSIBLE_DATE, 0.001, "albums with implausible dates"),
        ("max_tracks > 500", 0.001, "albums with implausible track counts"),
    ],
    "artist": [
        ("name = '' OR listeners < 0 OR mbid IS NOT NULL AND length(mbid) != 16 OR deezer <= 0", 0, "artists without a name or with impossible links"),
    ],
    "track": [
        ("title = '' OR credit NOT IN (SELECT id FROM credit) OR album IS NOT NULL AND album NOT IN (SELECT rank FROM album) OR listeners < 0",
         0, "tracks without a title or credit, or with a missing album"),
        (IMPLAUSIBLE_DATE, 0.001, "tracks with implausible dates"),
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
        columns = lambda source: source.execute(f"SELECT name, type, \"notnull\" FROM pragma_table_xinfo('{table}')").fetchall()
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


def check_relations(path, files):
    """The problems that make relations.db unfit to publish: another layout than RELATIONS', or references to
    rows the two index files, given standard first, do not have."""
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    expected = sqlite3.connect(":memory:")
    expected.executescript(RELATIONS)
    tables = lambda source: source.execute("SELECT name, sql FROM sqlite_schema ORDER BY name").fetchall()
    if tables(db) != tables(expected):
        return [f"relations.db has the tables {[name for name, _ in tables(db)]}, or other columns than the layout's"]
    counts = {}
    problems = []
    for bit, file in enumerate(files):
        with sqlite3.connect(f"file:{file}?mode=ro", uri=True) as index:
            for table in ("artist", "album", "track"):
                counts[table, bit] = index.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        if db.execute("SELECT artists, albums, tracks FROM base WHERE file = ?", (bit,)).fetchone() != tuple(counts[t, bit] for t in ("artist", "album", "track")):
            problems.append(f"relations.db was not built for {os.path.basename(file)}")
    for table, column, kind in (("artist", "ref", "artist"), ("artist_album", "artist", "artist"), ("artist_album", "album", "album"),
                                ("artist_track", "artist", "artist"), ("artist_track", "track", "track"),
                                ("album_track", "album", "album"), ("album_track", "track", "track")):
        for bit in (0, 1):
            low, high = db.execute(f"SELECT min({column}), max({column}) FROM {table} WHERE {column} % 2 = {bit}").fetchone()
            if low is not None and not (low >= 2 and high // 2 <= counts[kind, bit]):
                problems.append(f"{table}.{column} refers to {kind} {high // 2} of file {bit}, which has {counts[kind, bit]:,}")
    for table in ("base", "artist", "artist_album", "artist_track", "album_track"):
        if not db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
            problems.append(f"{table} is empty")
    return problems
