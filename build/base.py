"""The base index: every artist, album and track MusicBrainz knows, ranked by ListenBrainz listeners.

usage: base.py <work-dir> [step ...]
Steps, in order, all by default: stage albums tracks artists covers deezer artistlinks pack.
Reads <work-dir>/mbdump and <work-dir>/caa/mbdump (dump.py <work-dir> base) and <work-dir>/listeners.db
(listeners.py). Writes intermediates to <work-dir> and the index to <work-dir>/out/index.db and long-tail.db:
index.db holds the artists and albums somebody listens to and the tracks at least MIN_TRACK_LISTENERS people do;
long-tail.db everything else. Takes a few hours and about 40 GB. Set SQLITE_TMPDIR to an SSD: the big sorts
crawl on a spinning disk.
"""
import os, re, sqlite3, sys

import layout
from dump import rows
from layout import log

MIN_TRACK_LISTENERS = 10
# The standard index keeps MBIDs only where they matter: for the best known artists Deezer does not link.
STANDARD_MBID_RANKS = 200_000
WORK = sys.argv[1]
MBDUMP = os.path.join(WORK, "mbdump")

# The staged tables: table -> (column indexes to keep, staging columns).
STAGED = {
    "artist_credit": ([0, 1], "id INTEGER PRIMARY KEY, name TEXT"),
    "release_group": ([0, 1, 2, 3, 4], "id INTEGER PRIMARY KEY, gid TEXT, name TEXT, ac INT, type INT"),
    "release_group_primary_type": ([0, 1], "id INTEGER PRIMARY KEY, name TEXT"),
    "release_group_secondary_type": ([0, 1], "id INTEGER PRIMARY KEY, name TEXT"),
    "release_group_secondary_type_join": ([0, 1], "rg INT, st INT"),
    "release": ([0, 4, 5], "id INTEGER PRIMARY KEY, rg INT, status INT"),
    "release_country": ([0, 2], "release INT, year INT"),
    "release_unknown_country": ([0, 1], "release INT, year INT"),
    "medium": ([0, 1, 7], "id INTEGER PRIMARY KEY, release INT, track_count INT"),
    "track": ([2, 3], "recording INT, medium INT"),
    "recording": ([0, 1, 2, 3, 4, 8], "id INTEGER PRIMARY KEY, gid TEXT, name TEXT, ac INT, length INT, video INT"),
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
    db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA cache_size=-2000000;")
    for table, (keep, columns) in STAGED.items():
        db.execute(f"CREATE TABLE {table} ({columns})")
        db.executemany(f"INSERT INTO {table} VALUES ({','.join('?' * len(keep))})", rows(os.path.join(MBDUMP, table), keep))
        db.commit()
        log(f"{table}: {db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]:,} rows")
    db.execute(f"ATTACH '{os.path.join(WORK, 'listeners.db')}' AS l")
    db.executescript("""
        CREATE TABLE recording_listeners (id INTEGER PRIMARY KEY, listeners INT);
        INSERT INTO recording_listeners SELECT id, listeners FROM l.recording_listeners;
        CREATE TABLE rg_listeners (id INTEGER PRIMARY KEY, listeners INT);
        INSERT INTO rg_listeners SELECT id, listeners FROM l.rg_listeners;
        CREATE INDEX release_rg ON release(rg);
        CREATE INDEX medium_release ON medium(release);
        CREATE INDEX track_recording ON track(recording);
        CREATE INDEX rgst_rg ON release_group_secondary_type_join(rg);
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
        CREATE TABLE album (rank INTEGER PRIMARY KEY, mbid TEXT, title TEXT, artist TEXT, type INT, secondary TEXT, bootleg INT, year INT,
                            listeners INT, releases INT, min_tracks INT, max_tracks INT);
        INSERT INTO album (mbid, title, artist, type, secondary, bootleg, year, listeners, releases, min_tracks, max_tracks)
            SELECT g.gid, g.name, a.name, g.type, x.secondary, st.bootleg_only, st.year, coalesce(l.listeners, 0), st.releases, t.min_tracks, t.max_tracks
            FROM s.release_group g
            JOIN s.artist_credit a ON a.id = g.ac
            JOIN rg_stats st ON st.rg = g.id
            LEFT JOIN rg_tracks t ON t.rg = g.id
            LEFT JOIN rg_secondary x ON x.rg = g.id
            LEFT JOIN s.rg_listeners l ON l.id = g.id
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
        -- A recording belongs to every release it appears on: a song dates from the first of them,
        -- and its album is the one it first came out on, an official studio album where there is one.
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
                    coalesce(r.status, 0) != 1, CASE g.type WHEN 1 THEN 0 WHEN 3 THEN 1 WHEN 2 THEN 2 ELSE 3 END,
                    x.rg IS NOT NULL, y.year IS NULL, y.year, g.id) AS number
                FROM leader_release l JOIN s.release r ON r.id = l.release JOIN s.release_group g ON g.id = r.rg
                LEFT JOIN release_year y ON y.release = l.release LEFT JOIN rg_secondary x ON x.rg = g.id)
            WHERE number = 1;
        CREATE INDEX temp.recording_album_recording ON recording_album(recording);
        CREATE TABLE track (rank INTEGER PRIMARY KEY, title TEXT, artist TEXT, year INT, length INT, min_length INT, max_length INT,
                            listeners INT, uses INT, recording INT, album TEXT);
        -- One row per artist and title; its best-known recording gives spelling and length.
        -- Listeners of separate recordings may overlap, so the song takes its leader's count.
        INSERT INTO track (title, artist, year, length, min_length, max_length, listeners, uses, recording, album)
            SELECT t.title, t.artist, ry.year, t.length, p.min_length, p.max_length, t.listeners, t.total, t.recording, ra.gid
            FROM songs t LEFT JOIN spans p ON p.song = t.song LEFT JOIN recording_year ry ON ry.recording = t.recording
            LEFT JOIN recording_album ra ON ra.recording = t.recording
            ORDER BY t.listeners DESC, t.total DESC;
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
        ALTER TABLE artist DROP COLUMN id;
    """)
    db.commit()
    log(f"artist rows: {db.execute('SELECT count(*), sum(listeners > 0) FROM artist').fetchone()}")


def covers():
    """Each album's front cover in the Cover Art Archive, chosen as the archive chooses it: the
    release editors picked for the album, else the earliest release with a front image."""
    db = connect("albums.db", fresh=False)
    caa = os.path.join(WORK, "caa", "mbdump")
    db.executescript("""
        DROP TABLE IF EXISTS album_cover;
        CREATE TEMP TABLE front_type (image INTEGER PRIMARY KEY);
        CREATE TEMP TABLE image (id INTEGER PRIMARY KEY, release INT, ordering INT);
        CREATE TEMP TABLE chosen (rg INTEGER PRIMARY KEY, release INT);
        CREATE TEMP TABLE release_gid (id INTEGER PRIMARY KEY, gid TEXT);
    """)
    db.executemany("INSERT INTO front_type VALUES (?)", rows(f"{caa}/cover_art_archive.cover_art_type", [0], lambda p: p[1] == "1"))
    db.executemany("INSERT INTO image VALUES (?, ?, ?)", rows(f"{caa}/cover_art_archive.cover_art", [0, 1, 4]))
    db.executemany("INSERT OR IGNORE INTO chosen VALUES (?, ?)", rows(f"{caa}/cover_art_archive.release_group_cover_art", [0, 1]))
    db.executemany("INSERT INTO release_gid VALUES (?, ?)", rows(os.path.join(MBDUMP, "release"), [0, 1]))
    log("loaded cover art and release ids")
    db.executescript(f"""
        {RELEASE_YEAR}
        CREATE TEMP TABLE release_front AS
            SELECT release, id AS image FROM (
                SELECT i.release, i.id, row_number() OVER (PARTITION BY i.release ORDER BY i.ordering, i.id) AS number
                FROM image i JOIN front_type f ON f.image = i.id)
            WHERE number = 1;
        CREATE INDEX temp.release_front_release ON release_front(release);
        CREATE TABLE album_cover (mbid TEXT PRIMARY KEY, release TEXT NOT NULL, image INT NOT NULL) WITHOUT ROWID;
        INSERT INTO album_cover
            SELECT g.gid, x.gid, f.image FROM (
                SELECT r.rg, r.id, row_number() OVER (PARTITION BY r.rg ORDER BY c.release IS NULL, y.year IS NULL, y.year, r.id) AS number
                FROM release_front f0 JOIN s.release r ON r.id = f0.release
                LEFT JOIN chosen c ON c.rg = r.rg AND c.release = r.id
                LEFT JOIN release_year y ON y.release = r.id) best
            JOIN release_front f ON f.release = best.id
            JOIN release_gid x ON x.id = best.id
            JOIN s.release_group g ON g.id = best.rg
            WHERE best.number = 1;
    """)
    db.commit()
    log(f"album covers: {db.execute('SELECT count(*) FROM album_cover').fetchone()[0]:,}")


def deezer_links(kind):
    """URL id -> Deezer id, for MusicBrainz's links to Deezer albums or artists."""
    pattern = re.compile(rf"https?://(?:www\.)?deezer\.com/(?:[a-z]{{2}}/)?{kind}/(\d+)$")
    found = {}
    with open(os.path.join(MBDUMP, "url"), encoding="utf-8") as lines:
        for line in lines:
            parts = line.split("\t", 3)
            if match := pattern.match(parts[2]):
                found[parts[0]] = int(match.group(1))
    return found


def relations(table):
    """(entity id, url id) of a l_<entity>_url table."""
    with open(os.path.join(MBDUMP, table), encoding="utf-8") as lines:
        for line in lines:
            parts = line.split("\t", 4)
            yield parts[2], parts[3]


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
        CREATE TEMP TABLE suggested AS SELECT max(rank) AS albums FROM album;
        {album} WHERE NOT a.{others_where} AND a.{referenced} ORDER BY a.rank;
        ALTER TABLE artist ADD COLUMN source INT;
        INSERT INTO artist (name, comment, listeners, source)
            SELECT name, comment, listeners, rank FROM artists.artist WHERE {others_where} ORDER BY rank;
    """)
    # Only the albums this file suggests are searchable; the others follow them, unindexed.
    layout.fill(db, "album", "SELECT a.rank, c.name, a.title FROM album a JOIN credit c ON c.id = a.credit "
                             "WHERE a.rank <= (SELECT albums FROM temp.suggested) ORDER BY a.rank")
    # Aliases make names in other scripts and spellings findable.
    layout.fill(db, "artist", "SELECT a.rank, s.name, coalesce(s.aliases, '') FROM artist a JOIN artists.artist s ON s.rank = a.source ORDER BY a.rank")
    db.execute("ALTER TABLE artist DROP COLUMN source")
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
    layout.fill(db, "track", "SELECT t.rank, c.name, t.title FROM track t JOIN credit c ON c.id = t.credit ORDER BY t.rank")
    db.executescript("DROP INDEX album_mbid; DROP INDEX credit_name;")
    layout.finish(db, path)


def pack():
    os.makedirs(os.path.join(WORK, "out"), exist_ok=True)
    # Whatever nobody listens to waits in the optional long tail.
    tier("index.db", f"listeners >= {MIN_TRACK_LISTENERS}", "listeners > 0")
    tier("long-tail.db", f"listeners < {MIN_TRACK_LISTENERS}", "listeners = 0")


STEPS = {"stage": stage, "albums": albums, "tracks": tracks, "artists": artists, "covers": covers,
         "deezer": deezer, "artistlinks": artist_links, "pack": pack}

if __name__ == "__main__":
    for step in sys.argv[2:] or STEPS:
        log(f"step {step}")
        STEPS[step]()
