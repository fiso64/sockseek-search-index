"""The base index: every artist, album and track MusicBrainz knows, ranked by ListenBrainz listeners.

usage: base.py <work-dir> [step ...]
Steps, in order, all by default: stage albums tracks artists covers deezer artistlinks pack. The reindex step,
never run by default, only rebuilds <work-dir>/out's search text, after a change to fold.py: it needs the files
in <work-dir>/out and the build's albums.db, tracks.db and artists.db. The relations step is the part of pack
that writes relations.db.
Reads <work-dir>/mbdump and <work-dir>/caa/mbdump (dump.py <work-dir> base) and <work-dir>/listeners.db
(listeners.py). Writes intermediates to <work-dir> and the index to <work-dir>/out/index.db and long-tail.db:
index.db holds the artists and albums somebody listens to and the tracks at least MIN_TRACK_LISTENERS people do;
long-tail.db everything else. relations.db says which of the two files' albums and tracks are whose. Takes a few hours and about 40 GB. Set SQLITE_TMPDIR to an SSD: the big sorts
crawl on a spinning disk.
"""
import os, re, shutil, sqlite3, sys

import layout
from covers import album_covers
from dump import fields, rows
from layout import log
from names import album_labels, song_writers

MIN_TRACK_LISTENERS = 10
# The standard index keeps MBIDs only where they matter: for the best known artists Deezer does not link.
STANDARD_MBID_RANKS = 200_000
WORK = sys.argv[1]
MBDUMP = os.path.join(WORK, "mbdump")

# The staged tables: table -> (column indexes to keep, staging columns).
STAGED = {
    "artist_credit": ([0, 1], "id INTEGER PRIMARY KEY, name TEXT"),
    "artist_credit_name": ([0, 2], "ac INT, artist INT"),
    "release_group": ([0, 1, 2, 3, 4], "id INTEGER PRIMARY KEY, gid TEXT, name TEXT, ac INT, type INT"),
    "release_group_primary_type": ([0, 1], "id INTEGER PRIMARY KEY, name TEXT"),
    "release_group_secondary_type": ([0, 1], "id INTEGER PRIMARY KEY, name TEXT"),
    "release_group_secondary_type_join": ([0, 1], "rg INT, st INT"),
    "release": ([0, 4, 5], "id INTEGER PRIMARY KEY, rg INT, status INT"),
    "release_country": ([0, 2], "release INT, year INT"),
    "release_unknown_country": ([0, 1], "release INT, year INT"),
    "medium": ([0, 1, 7, 2], "id INTEGER PRIMARY KEY, release INT, track_count INT, position INT"),
    "track": ([2, 3, 4], "recording INT, medium INT, position INT"),
    "recording": ([0, 1, 2, 3, 4, 8], "id INTEGER PRIMARY KEY, gid TEXT, name TEXT, ac INT, length INT, video INT"),
    # Labels and writers, which albums and tracks are found by.
    "artist": ([0, 2, 1], "id INTEGER PRIMARY KEY, name TEXT, gid TEXT"),
    "label": ([0, 2], "id INTEGER PRIMARY KEY, name TEXT"),
    "release_label": ([1, 2], "release INT, label INT"),
    "link": ([0, 1], "id INTEGER PRIMARY KEY, type INT"),
    "link_type": ([0, 6], "id INTEGER PRIMARY KEY, name TEXT"),
    "l_recording_work": ([2, 3], "recording INT, work INT"),
    "l_artist_work": ([1, 2, 3], "link INT, artist INT, work INT"),
}

# The year a release first came out, in any country.
RELEASE_YEAR = """CREATE TEMP TABLE release_year AS
            SELECT release, min(year) AS year FROM (SELECT * FROM s.release_country UNION ALL SELECT * FROM s.release_unknown_country)
            WHERE year IS NOT NULL GROUP BY release;
        CREATE INDEX temp.release_year_release ON release_year(release);"""


def connect(name, fresh=True):
    """An intermediate database with the staged dump attached as s."""
    path = os.path.join(WORK, name)
    if fresh and os.path.exists(path):
        os.remove(path)
    db = sqlite3.connect(path)
    # cache_size is per schema: the temporary tables need their own, or each lookup into them reads the disk.
    db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA cache_size=-2000000; PRAGMA temp.cache_size=-5000000; PRAGMA temp_store=FILE;")
    db.execute(f"ATTACH '{os.path.join(WORK, 'staging.db')}' AS s")
    return db


def steps(db, script):
    """Runs a script statement by statement, logging each, so a long build shows where it is."""
    for statement in re.split(r";\s*\n", script):
        if statement.strip():
            log(" ".join(line.strip() for line in statement.strip().splitlines() if not line.strip().startswith("--"))[:90])
            db.execute(statement)


def stage():
    """The dump's tables the ranking needs, and the listener counts, in one database."""
    path = os.path.join(WORK, "staging.db")
    if os.path.exists(path):
        os.remove(path)
    db = sqlite3.connect(path)
    db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA cache_size=-2000000; PRAGMA temp_store=FILE;")
    for table, (keep, columns) in STAGED.items():
        db.execute(f"CREATE TABLE {table} ({columns})")
        # The dump lists rows in storage order: inserting them by id straight away seeks for each row once the table
        # outgrows the cache. They go to a temporary table, then over in order.
        db.execute(f"CREATE TEMP TABLE raw AS SELECT * FROM main.{table} WHERE 0")
        db.executemany(f"INSERT INTO raw VALUES ({','.join('?' * len(keep))})", rows(os.path.join(MBDUMP, table), keep))
        db.execute(f"INSERT INTO main.{table} SELECT * FROM raw ORDER BY 1")
        db.execute("DROP TABLE raw")
        db.commit()
        log(f"{table}: {db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]:,} rows")
    db.execute(f"ATTACH '{os.path.join(WORK, 'listeners.db')}' AS l")
    db.executescript("""
        CREATE TABLE recording_listeners (id INTEGER PRIMARY KEY, listeners INT);
        INSERT INTO recording_listeners SELECT id, listeners FROM l.recording_listeners;
        CREATE TABLE rg_listeners (id INTEGER PRIMARY KEY, listeners INT);
        INSERT INTO rg_listeners SELECT id, listeners FROM l.rg_listeners;
        CREATE INDEX release_rg ON release(rg);
        CREATE INDEX credit_artist ON artist_credit_name(ac, artist);
        CREATE INDEX medium_release ON medium(release);
        CREATE INDEX track_recording ON track(recording);
        CREATE INDEX rgst_rg ON release_group_secondary_type_join(rg);
        CREATE INDEX recording_work_recording ON l_recording_work(recording);
        CREATE INDEX artist_work_work ON l_artist_work(work);
    """)
    db.commit()
    log("staged")


def albums():
    db = connect("albums.db")
    db.executescript(f"""
        CREATE TEMP TABLE release_tracks AS SELECT release, sum(track_count) AS tracks FROM s.medium GROUP BY release;
        {RELEASE_YEAR}
        -- A group is a bootleg when all its releases are (status 3).
        CREATE TEMP TABLE rg_stats AS
            SELECT r.rg, count(*) AS releases, min(y.year) AS year, min(coalesce(r.status, 0) = 3) AS bootleg_only
            FROM s.release r LEFT JOIN release_year y ON y.release = r.id GROUP BY r.rg;
        CREATE TEMP TABLE counts AS
            SELECT r.rg, t.tracks, count(*) AS n FROM s.release r JOIN release_tracks t ON t.release = r.id GROUP BY r.rg, t.tracks;
        -- The span of the track counts that at least a tenth of the group's releases share,
        -- always including the commonest: deluxe editions count, single box sets do not.
        CREATE TEMP TABLE rg_tracks AS
            SELECT rg, min(tracks) AS min_tracks, max(tracks) AS max_tracks FROM (
                SELECT rg, tracks, n, sum(n) OVER (PARTITION BY rg) AS total,
                       row_number() OVER (PARTITION BY rg ORDER BY n DESC, tracks) AS number FROM counts)
            WHERE number = 1 OR n * 10 >= total GROUP BY rg;
        CREATE TEMP TABLE rg_secondary AS
            SELECT j.rg, group_concat(t.name, '+') AS secondary
            FROM s.release_group_secondary_type_join j JOIN s.release_group_secondary_type t ON t.id = j.st GROUP BY j.rg;
        CREATE TEMP TABLE rg_labels AS {album_labels("s.")};
        CREATE INDEX temp.rg_labels_rg ON rg_labels(rg);
        CREATE TABLE album (rank INTEGER PRIMARY KEY, mbid TEXT, title TEXT, artist TEXT, type INT, secondary TEXT, bootleg INT, year INT,
                            listeners INT, releases INT, min_tracks INT, max_tracks INT, labels TEXT);
        INSERT INTO album (mbid, title, artist, type, secondary, bootleg, year, listeners, releases, min_tracks, max_tracks, labels)
            SELECT g.gid, g.name, a.name, g.type, x.secondary, st.bootleg_only, st.year, coalesce(l.listeners, 0), st.releases, t.min_tracks, t.max_tracks,
                   n.names
            FROM s.release_group g
            JOIN s.artist_credit a ON a.id = g.ac
            JOIN rg_stats st ON st.rg = g.id
            LEFT JOIN rg_tracks t ON t.rg = g.id
            LEFT JOIN rg_secondary x ON x.rg = g.id
            LEFT JOIN s.rg_listeners l ON l.id = g.id
            LEFT JOIN rg_labels n ON n.rg = g.id
            ORDER BY coalesce(l.listeners, 0) DESC, st.releases DESC, g.id;
        CREATE TABLE album_type AS SELECT id, name FROM s.release_group_primary_type;
    """)
    db.commit()
    log(f"album rows: {db.execute('SELECT count(*), sum(listeners > 0) FROM album').fetchone()}")


def tracks():
    db = connect("tracks.db")
    steps(db, f"""
        CREATE TEMP TABLE uses AS SELECT recording, count(*) AS n FROM s.track GROUP BY recording;
        CREATE TEMP TABLE candidates AS
            SELECT r.id AS recording, r.name AS title, a.name AS artist, r.length, coalesce(l.listeners, 0) AS listeners, coalesce(u.n, 0) AS uses,
                   lower(a.name) || char(10) || lower(r.name) AS song
            FROM s.recording r JOIN s.artist_credit a ON a.id = r.ac
            LEFT JOIN uses u ON u.recording = r.id LEFT JOIN s.recording_listeners l ON l.id = r.id
            WHERE r.video = 'f';
        CREATE TEMP TABLE songs AS
            SELECT song, recording, title, artist, length, listeners, total FROM (
                SELECT song, recording, title, artist, length, max(listeners * 1000000 + uses) AS lead, listeners, sum(uses) AS total
                FROM candidates GROUP BY song);
        CREATE INDEX temp.songs_song ON songs(song);
        -- The span of lengths among recordings with at least a tenth of the leader's listeners,
        -- such as a remaster's: a radio edit nobody plays does not widen it.
        CREATE TEMP TABLE spans AS
            SELECT c.song, min(c.length) AS min_length, max(c.length) AS max_length
            FROM candidates c JOIN songs t ON t.song = c.song
            WHERE c.listeners > 0 AND c.listeners * 10 >= t.listeners AND c.length IS NOT NULL GROUP BY c.song;
        CREATE INDEX temp.spans_song ON spans(song);
        -- Who wrote the song, as any of its recordings credits them.
        CREATE TEMP TABLE writers AS {song_writers("s.", "candidates")};
        CREATE INDEX temp.writers_song ON writers(song);
        -- A recording belongs to every release it appears on: a song dates from the first of them,
        -- and its album is the one it first came out on, an official studio album where there is one.
        -- A release of the song's own artists comes before anyone else's: a single before the
        -- compilation that later took the song up.
        {RELEASE_YEAR}
        CREATE TEMP TABLE leader_release AS
            SELECT DISTINCT t.recording, m.release FROM s.track t JOIN s.medium m ON m.id = t.medium
            WHERE t.recording IN (SELECT recording FROM songs);
        CREATE TEMP TABLE recording_year AS
            SELECT l.recording, min(y.year) AS year FROM leader_release l JOIN release_year y ON y.release = l.release GROUP BY l.recording;
        CREATE INDEX temp.recording_year_recording ON recording_year(recording);
        CREATE TEMP TABLE rg_secondary AS SELECT DISTINCT rg FROM s.release_group_secondary_type_join;
        CREATE INDEX temp.rg_secondary_rg ON rg_secondary(rg);
        CREATE TEMP TABLE recording_album AS
            SELECT recording, gid FROM (
                SELECT l.recording, g.gid, row_number() OVER (PARTITION BY l.recording ORDER BY
                    g.ac != c.ac AND NOT EXISTS (SELECT 1 FROM s.artist_credit_name mine JOIN s.artist_credit_name theirs
                        ON theirs.ac = g.ac AND theirs.artist = mine.artist WHERE mine.ac = c.ac),
                    coalesce(r.status, 0) != 1, CASE g.type WHEN 1 THEN 0 WHEN 3 THEN 1 WHEN 2 THEN 2 ELSE 3 END,
                    x.rg IS NOT NULL, y.year IS NULL, y.year, g.id) AS number
                FROM leader_release l JOIN s.recording c ON c.id = l.recording
                JOIN s.release r ON r.id = l.release JOIN s.release_group g ON g.id = r.rg
                LEFT JOIN release_year y ON y.release = l.release LEFT JOIN rg_secondary x ON x.rg = g.id)
            WHERE number = 1;
        CREATE INDEX temp.recording_album_recording ON recording_album(recording);
        CREATE TABLE track (rank INTEGER PRIMARY KEY, title TEXT, artist TEXT, year INT, length INT, min_length INT, max_length INT,
                            listeners INT, uses INT, recording INT, album TEXT, writers TEXT);
        -- One row per artist and title; its best-known recording gives spelling and length.
        -- Listeners of separate recordings may overlap, so the song takes its leader's count.
        INSERT INTO track (title, artist, year, length, min_length, max_length, listeners, uses, recording, album, writers)
            SELECT t.title, t.artist, ry.year, t.length, p.min_length, p.max_length, t.listeners, t.total, t.recording, ra.gid, w.names
            FROM songs t LEFT JOIN spans p ON p.song = t.song LEFT JOIN recording_year ry ON ry.recording = t.recording
            LEFT JOIN recording_album ra ON ra.recording = t.recording LEFT JOIN writers w ON w.song = t.song
            ORDER BY t.listeners DESC, t.total DESC;
        -- Every recording's song, for listing what is on an album.
        CREATE INDEX track_recording ON track(recording);
        CREATE TABLE recording_track (recording INTEGER PRIMARY KEY, track INT NOT NULL);
        INSERT INTO recording_track
            SELECT c.recording, t.rank FROM candidates c JOIN songs s ON s.song = c.song JOIN track t ON t.recording = s.recording
            ORDER BY c.recording;
    """)
    db.commit()
    log(f"track rows: {db.execute('SELECT count(*), sum(listeners > 0) FROM track').fetchone()}")


def artists():
    db = connect("artists.db")
    db.executescript("""
        CREATE TEMP TABLE artist_raw (id INTEGER PRIMARY KEY, name TEXT, comment TEXT);
        CREATE TEMP TABLE alias (artist INT, name TEXT);
        CREATE TEMP TABLE credit (ac INT, artist INT);
    """)
    db.executemany("INSERT INTO artist_raw VALUES (?, ?, ?)", rows(os.path.join(MBDUMP, "artist"), [0, 2, 13]))
    db.executemany("INSERT INTO alias VALUES (?, ?)", rows(os.path.join(MBDUMP, "artist_alias"), [1, 2]))
    db.executemany("INSERT INTO credit VALUES (?, ?)", rows(os.path.join(MBDUMP, "artist_credit_name"), [0, 2]))
    log("loaded artists, aliases and credits")
    db.executescript("""
        CREATE INDEX temp.credit_ac ON credit(ac);
        CREATE INDEX temp.alias_artist ON alias(artist);
        -- An artist is as well known as their best known release group or recording, credited alone or with others.
        CREATE TEMP TABLE known AS
            SELECT c.artist, max(l.listeners) AS listeners FROM s.release_group g
            JOIN s.rg_listeners l ON l.id = g.id JOIN credit c ON c.ac = g.ac GROUP BY c.artist
            UNION ALL
            SELECT c.artist, max(l.listeners) FROM s.recording r
            JOIN s.recording_listeners l ON l.id = r.id JOIN credit c ON c.ac = r.ac GROUP BY c.artist;
        CREATE TABLE artist (rank INTEGER PRIMARY KEY, name TEXT, comment TEXT, listeners INT, id INT);
        -- Various Artists (id 1) and special purpose artists such as [unknown] name nobody.
        INSERT INTO artist (name, comment, listeners, id)
            SELECT a.name, nullif(a.comment, ''), coalesce(k.listeners, 0), a.id FROM artist_raw a
            LEFT JOIN (SELECT artist, max(listeners) AS listeners FROM known GROUP BY artist) k ON k.artist = a.id
            WHERE a.id != 1 AND a.name NOT LIKE '[%]'
            ORDER BY coalesce(k.listeners, 0) DESC, a.id;
        -- Aliases make names in other scripts and spellings findable.
        ALTER TABLE artist ADD COLUMN aliases TEXT;
        UPDATE artist SET aliases = (SELECT group_concat(name, ' ') FROM (
            SELECT DISTINCT name FROM alias WHERE alias.artist = artist.id AND name != artist.name LIMIT 20));
    """)
    db.commit()
    log(f"artist rows: {db.execute('SELECT count(*), sum(listeners > 0) FROM artist').fetchone()}")


def covers():
    db = connect("albums.db", fresh=False)
    db.execute("CREATE TEMP TABLE release_gid (id INTEGER PRIMARY KEY, rg INT, gid TEXT)")
    db.executemany("INSERT INTO release_gid VALUES (?, ?, ?)", rows(os.path.join(MBDUMP, "release"), [0, 4, 1]))
    db.executescript(RELEASE_YEAR)
    count = album_covers(db, os.path.join(WORK, "caa", "mbdump"), "release_gid", "release_year", "s.release_group")
    db.commit()
    log(f"album covers: {count:,}")


def deezer_links(kind):
    """URL id -> Deezer id, for MusicBrainz's links to Deezer albums or artists."""
    pattern = re.compile(rf"https?://(?:www\.)?deezer\.com/(?:[a-z]{{2}}/)?{kind}/(\d+)$")
    return {parts[0]: int(match.group(1)) for parts in fields(os.path.join(MBDUMP, "url")) if (match := pattern.match(parts[2]))}


def relations(table):
    """(entity id, url id) of a l_<entity>_url table."""
    return ((parts[2], parts[3]) for parts in fields(os.path.join(MBDUMP, table)))


def deezer():
    """Each album's Deezer album, when MusicBrainz links one: the album's own link, else its earliest linked release's."""
    db = connect("albums.db", fresh=False)
    db.executescript("""
        DROP TABLE IF EXISTS album_deezer;
        CREATE TEMP TABLE deezer_url (url INTEGER PRIMARY KEY, album INT);
        CREATE TEMP TABLE release_url (release INT, url INT);
        CREATE TEMP TABLE group_url (rg INT, url INT);
    """)
    db.executemany("INSERT INTO deezer_url VALUES (?, ?)", deezer_links("album").items())
    db.executemany("INSERT INTO release_url VALUES (?, ?)", relations("l_release_url"))
    db.executemany("INSERT INTO group_url VALUES (?, ?)", relations("l_release_group_url"))
    log("loaded Deezer links")
    db.executescript(f"""
        {RELEASE_YEAR}
        CREATE TABLE album_deezer (mbid TEXT PRIMARY KEY, deezer INT NOT NULL) WITHOUT ROWID;
        INSERT INTO album_deezer
            SELECT g.gid, d.album FROM (
                SELECT rg, album, row_number() OVER (PARTITION BY rg ORDER BY preference, year IS NULL, year, album) AS number FROM (
                    SELECT u.rg, d.album, 0 AS preference, NULL AS year FROM group_url u JOIN deezer_url d ON d.url = u.url
                    UNION ALL
                    SELECT r.rg, d.album, 1, y.year FROM release_url u JOIN deezer_url d ON d.url = u.url
                    JOIN s.release r ON r.id = u.release LEFT JOIN release_year y ON y.release = r.id)) d
            JOIN s.release_group g ON g.id = d.rg
            WHERE d.number = 1;
    """)
    db.commit()
    log(f"albums with a Deezer link: {db.execute('SELECT count(*) FROM album_deezer').fetchone()[0]:,}")


def artist_links():
    """Each artist's MBID and Deezer artist (the lowest, when MusicBrainz links several), keyed by name and
    disambiguation, which MusicBrainz keeps unique."""
    db = sqlite3.connect(os.path.join(WORK, "artists.db"))
    db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA cache_size=-1000000; DROP TABLE IF EXISTS artist_link;")
    urls = deezer_links("artist")
    linked = {}
    for artist, url in relations("l_artist_url"):
        if (found := urls.get(url)) is not None:
            linked[artist] = min(found, linked.get(artist, found))
    log(f"artists with a Deezer link: {len(linked):,}")
    db.execute("CREATE TABLE artist_link (name TEXT NOT NULL, comment TEXT, mbid TEXT NOT NULL, deezer INT)")
    db.executemany("INSERT INTO artist_link VALUES (?, ?, ?, ?)",
                   ((name, comment or None, mbid, linked.get(id)) for id, mbid, name, comment in rows(os.path.join(MBDUMP, "artist"), [0, 1, 2, 13])))
    db.execute("CREATE INDEX artist_link_name ON artist_link(name, comment)")
    db.commit()
    log(f"artist links: {db.execute('SELECT count(*) FROM artist_link').fetchone()[0]:,}")


# The files: what selects each one's tracks, and its albums and artists.
TIERS = [("index.db", f"listeners >= {MIN_TRACK_LISTENERS}", "listeners > 0"),
         ("long-tail.db", f"listeners < {MIN_TRACK_LISTENERS}", "listeners = 0")]


# What each file's rows are found by beyond their names: an artist's aliases, an album's labels, a track's writers.
# The intermediates keep them, and select a file's rows in the order the file numbers them.
FOUND_BY = {"artist": ("artists", "name", "aliases", 1), "album": ("albums", "title", "labels", 1), "track": ("tracks", "title", "writers", 0)}


def sources(db, tracks_where, others_where):
    """temp.<table>_source: each table's rows the file indexes, as the intermediates have them, numbered as the file
    numbers them. Needs the intermediates attached as artists, albums and tracks."""
    for table, (source, name, found_by, others) in FOUND_BY.items():
        db.executescript(f"""
            DROP TABLE IF EXISTS temp.{table}_source;
            CREATE TEMP TABLE {table}_source (rank INTEGER PRIMARY KEY, name TEXT, found_by TEXT);
            INSERT INTO temp.{table}_source (name, found_by) SELECT {name}, {found_by} FROM {source}.{table}
                WHERE {others_where if others else tracks_where} ORDER BY rank;
        """)


def search(db, tracks_where, others_where):
    """Indexes a file's search text. Needs the intermediates attached as artists, albums and tracks."""
    sources(db, tracks_where, others_where)
    # Only the albums the file suggests are searchable, as only they have a source; those its tracks came out on follow them, unindexed.
    for table, (_, name, _, _) in FOUND_BY.items():
        named = "t.name" if table == "artist" else f"c.name, t.{name}"
        credit = "" if table == "artist" else "JOIN credit c ON c.id = t.credit"
        layout.fill(db, table, f"SELECT t.rank, {named}, coalesce(s.found_by, '') FROM {table} t {credit} "
                               f"JOIN temp.{table}_source s ON s.rank = t.rank ORDER BY t.rank")


def tier(name, tracks_where, others_where):
    """One file: the tracks, albums and artists the conditions select, numbered best known first."""
    path = os.path.join(WORK, "out", name)
    db = layout.create(path)
    for source in ("tracks", "albums", "artists"):
        db.execute(f"ATTACH '{os.path.join(WORK, source + '.db')}' AS {source}")
    # The albums its tracks came out on, beyond those it suggests, are kept for naming them.
    referenced = f"mbid IN (SELECT album FROM tracks.track WHERE {tracks_where})"
    # The credited names the file uses, best known first.
    db.executescript(f"""
        INSERT INTO credit (name) SELECT artist FROM (
            SELECT artist, listeners FROM tracks.track WHERE {tracks_where}
            UNION ALL SELECT artist, listeners FROM albums.album WHERE {others_where} OR {referenced})
            GROUP BY artist ORDER BY max(listeners) DESC;
        CREATE INDEX credit_name ON credit(name);
        INSERT INTO album_type SELECT id, name FROM albums.album_type;
    """)
    album = """INSERT INTO album (title, credit, year, type, secondary, bootleg, min_tracks, max_tracks, listeners, mbid, cover_release, cover_image, deezer)
            SELECT a.title, c.id, a.year, a.type, a.secondary, a.bootleg, a.min_tracks, a.max_tracks, a.listeners,
                   unhex(replace(a.mbid, '-', '')), unhex(replace(v.release, '-', '')), v.image, z.deezer
            FROM albums.album a JOIN credit c ON c.name = a.artist LEFT JOIN albums.album_cover v ON v.mbid = a.mbid
            LEFT JOIN albums.album_deezer z ON z.mbid = a.mbid"""
    db.executescript(f"""
        {album} WHERE a.{others_where} ORDER BY a.rank;
        {album} WHERE NOT a.{others_where} AND a.{referenced} ORDER BY a.rank;
        INSERT INTO artist (name, comment, listeners) SELECT name, comment, listeners FROM artists.artist WHERE {others_where} ORDER BY rank;
    """)
    # An artist's picture: its Deezer artist, and its MBID for the fallback: every artist's in the long tail,
    # the best known ones' without a Deezer link in the standard index.
    keep = "1" if name == "long-tail.db" else f"l.deezer IS NULL AND artist.rank <= {STANDARD_MBID_RANKS}"
    db.execute(f"""UPDATE artist SET deezer = l.deezer, mbid = CASE WHEN {keep} THEN unhex(replace(l.mbid, '-', '')) END
        FROM artists.artist_link l WHERE l.name = artist.name AND l.comment IS artist.comment""")
    log(f"artist pictures: {db.execute('SELECT count(deezer), count(mbid) FROM artist').fetchone()}")
    db.execute("CREATE INDEX album_mbid ON album(mbid)")
    db.execute(f"""INSERT INTO track (title, credit, year, album, length, shorter, longer, listeners)
        SELECT t.title, c.id, t.year, al.rank, round(t.length / 1000.0),
               round(t.length / 1000.0) - round(t.min_length / 1000.0), round(t.max_length / 1000.0) - round(t.length / 1000.0),
               t.listeners
        FROM (SELECT * FROM tracks.track WHERE {tracks_where}) t JOIN credit c ON c.name = t.artist
        LEFT JOIN album al ON al.mbid = unhex(replace(t.album, '-', '')) ORDER BY t.rank""")
    db.executescript("DROP INDEX album_mbid; DROP INDEX credit_name;")
    search(db, tracks_where, others_where)
    layout.finish(db, path)


def references(db, source, table, where):
    """SQL for a row's reference from its rank in the intermediate, formatted with the rank. Both files number
    their rows in the intermediate's order, and the standard index's rows come first in it."""
    standard, last = db.execute(f"SELECT count(*), max(rank) FROM {source}.{table} WHERE {where}").fetchone()
    if standard != last:
        sys.exit(f"{source}.db does not list the standard index's {table}s first")
    return f"CASE WHEN {{0}} <= {standard} THEN {{0}} * 2 ELSE ({{0}} - {standard}) * 2 + 1 END"


def artist_maps():
    """relations.db: an artist's albums and tracks, and an album's tracks, as rows of the two index files."""
    path = os.path.join(WORK, "out", "relations.db")
    db = layout.create(path, layout.RELATIONS)
    db.executescript("PRAGMA temp_store=FILE; PRAGMA temp.cache_size=-3000000;")
    for source in ("tracks", "albums", "artists", "staging"):
        db.execute(f"ATTACH '{os.path.join(WORK, source + '.db')}' AS {'s' if source == 'staging' else source}")
    artist = references(db, "artists", "artist", TIERS[0][2])
    album = references(db, "albums", "album", TIERS[0][2])
    track = references(db, "tracks", "track", TIERS[0][1])
    for bit, (name, _, _) in enumerate(TIERS):
        with sqlite3.connect(f"file:{os.path.join(WORK, 'out', name)}?mode=ro", uri=True) as index:
            db.execute("INSERT INTO base VALUES (?, ?, ?, ?)",
                       (bit, *(index.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in ("artist", "album", "track"))))
    # The intermediates are far larger than memory and may be on a slow disk: every join below reads its big
    # tables in their own order, which CROSS JOIN fixes, and looks up only what fits in memory.
    steps(db, f"""
        CREATE TEMP TABLE artist_ref (id INTEGER PRIMARY KEY, ref INT NOT NULL);
        INSERT INTO artist_ref SELECT a.id, {artist.format("a.rank")} FROM artists.artist a ORDER BY a.id;
        INSERT INTO artist SELECT unhex(replace(m.gid, '-', '')), r.ref FROM s.artist m JOIN artist_ref r ON r.id = m.id ORDER BY 1;
        CREATE TEMP TABLE album_ref (gid TEXT PRIMARY KEY, ref INT NOT NULL) WITHOUT ROWID;
        INSERT INTO album_ref SELECT a.mbid, {album.format("a.rank")} FROM albums.album a ORDER BY a.mbid;
        -- An album is its release group's artists'; a song its best known recording's.
        INSERT INTO artist_album
            SELECT DISTINCT r.ref, b.ref FROM s.release_group g JOIN s.artist_credit_name n ON n.ac = g.ac
            JOIN artist_ref r ON r.id = n.artist JOIN album_ref b ON b.gid = g.gid ORDER BY 1, 2;
        -- The songs by their recordings, so the recordings are read in order.
        INSERT INTO artist_track
            SELECT DISTINCT r.ref, {track.format("t.rank")} FROM tracks.track t INDEXED BY track_recording
            CROSS JOIN s.recording c ON c.id = t.recording CROSS JOIN s.artist_credit_name n ON n.ac = c.ac
            CROSS JOIN artist_ref r ON r.id = n.artist ORDER BY 1, 2;
        -- An album's songs are those of all its releases, each where a release first has it.
        CREATE TEMP TABLE recording_song (recording INTEGER PRIMARY KEY, track INT NOT NULL);
        INSERT INTO recording_song SELECT recording, track FROM tracks.recording_track ORDER BY recording;
        CREATE TEMP TABLE group_song AS
            SELECT r.rg, x.track, min(coalesce(m.position, 0) * 100000 + coalesce(k.position, 0)) AS place
            FROM s.track k CROSS JOIN recording_song x ON x.recording = k.recording
            CROSS JOIN s.medium m ON m.id = k.medium CROSS JOIN s.release r ON r.id = m.release GROUP BY r.rg, x.track;
        INSERT INTO album_track
            SELECT b.ref, row_number() OVER (PARTITION BY b.ref ORDER BY p.place, p.track), {track.format("p.track")}
            FROM group_song p CROSS JOIN s.release_group g ON g.id = p.rg CROSS JOIN album_ref b ON b.gid = g.gid ORDER BY 1, 2;
    """)
    layout.finish(db, path)


def pack():
    os.makedirs(os.path.join(WORK, "out"), exist_ok=True)
    # Whatever nobody listens to waits in the optional long tail.
    for name, tracks_where, others_where in TIERS:
        tier(name, tracks_where, others_where)
    artist_maps()


def reindex():
    for name, tracks_where, others_where in TIERS:
        path = os.path.join(WORK, "out", name)
        shutil.copyfile(path, path + ".part")
        db = sqlite3.connect(path + ".part")
        db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA cache_size=-2000000;")
        for source in ("tracks", "albums", "artists"):
            db.execute(f"ATTACH '{os.path.join(WORK, source + '.db')}' AS {source}")
        # The intermediates must be the ones the file was built from, or aliases, labels and writers would go to the wrong rows.
        sources(db, tracks_where, others_where)
        for table, (source, field, _, _) in FOUND_BY.items():
            if mismatched := db.execute(f"""SELECT count(*) FROM temp.{table}_source s LEFT JOIN {table} t ON t.rank = s.rank
                    WHERE t.{field} IS NOT s.name""").fetchone()[0]:
                sys.exit(f"{name}: {mismatched:,} {table}s differ from {source}.db's")
        for table in FOUND_BY:
            db.execute(f"DROP TABLE {table}_fts")
        search(db, tracks_where, others_where)
        layout.finish(db, path)


STEPS = {"stage": stage, "albums": albums, "tracks": tracks, "artists": artists, "covers": covers,
         "deezer": deezer, "artistlinks": artist_links, "pack": pack}
# Steps of other steps, for running alone.
PARTS = {"reindex": reindex, "relations": artist_maps}

if __name__ == "__main__":
    for step in sys.argv[2:] or STEPS:
        log(f"step {step}")
        (STEPS | PARTS)[step]()
