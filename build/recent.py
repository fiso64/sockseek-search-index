"""recent.db: the albums, tracks and artists MusicBrainz gained since the base index was built, so a new
release is suggested days after it is added rather than at the next base build.

usage: recent.py <work-dir>
Reads <work-dir>/mbdump (dump.py <work-dir>) and the base index's files in <work-dir>/base
(release.py fetch-base); writes <work-dir>/out/recent.db, in the base files' layout. A release is new when
its release group is in no base file. Nobody has listened to a new release yet: it ranks as a share of its
best known artist's listeners, so a well known artist's new album comes first. The file also says which
artists its albums and tracks are by, for Sockseek's artist downloads. Covers, pictures and aliases are as in
the base files.
"""
import os, sqlite3, sys, uuid

import layout
from covers import album_covers
from deezer import album_deezer, artist_deezer, deezer_urls
from dump import rows
from layout import SORTED_DATE, log, stored_date
from names import album_labels, artist_aliases, song_writers

# A new album ranks as if a quarter of its artist's listeners had heard it, a new song as if a tenth had.
ALBUM_SHARE, TRACK_SHARE = 4, 10
work = sys.argv[1]
mbdump = os.path.join(work, "mbdump")
bases = [os.path.join(work, "base", name) for name in ("index.db", "long-tail.db")]


def table(name):
    return os.path.join(mbdump, name)


def load(db, name, columns, values):
    db.execute(f"CREATE TABLE {name} ({columns})")
    db.executemany(f"INSERT INTO {name} VALUES ({','.join('?' * len(columns.split(',')))})", values)
    return db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]


def stage(db):
    """The dump's rows about new release groups, found from the groups outwards."""
    known = set()
    for base in bases:
        with sqlite3.connect(f"file:{base}?mode=ro", uri=True) as source:
            known.update(mbid for (mbid,) in source.execute("SELECT mbid FROM album"))
    log(f"base albums: {len(known):,}")
    groups = load(db, "release_group", "id INTEGER PRIMARY KEY, gid TEXT, name TEXT, ac INT, type INT",
                  rows(table("release_group"), [0, 1, 2, 3, 4], lambda p: uuid.UUID(p[1]).bytes not in known))
    log(f"new release groups: {groups:,}")
    if groups > len(known) / 10:
        sys.exit(f"{groups:,} of the dump's release groups are not in the base index: is it the right base?")
    new = {id for (id,) in db.execute("SELECT id FROM release_group")}
    load(db, "release", "id INTEGER PRIMARY KEY, rg INT, status INT, gid TEXT", rows(table("release"), [0, 4, 5, 1], lambda p: int(p[4]) in new))
    releases = {id for (id,) in db.execute("SELECT id FROM release")}
    load(db, "release_event", "release INT, year INT, month INT, day INT",
         [*rows(table("release_country"), [0, 2, 3, 4], lambda p: int(p[0]) in releases),
          *rows(table("release_unknown_country"), [0, 1, 2, 3], lambda p: int(p[0]) in releases)])
    load(db, "medium", "id INTEGER PRIMARY KEY, release INT, track_count INT", rows(table("medium"), [0, 1, 7], lambda p: int(p[1]) in releases))
    mediums = {id for (id,) in db.execute("SELECT id FROM medium")}
    load(db, "track", "recording INT, medium INT", rows(table("track"), [2, 3], lambda p: int(p[3]) in mediums))
    recordings = {id for (id,) in db.execute("SELECT recording FROM track")}
    load(db, "recording", "id INTEGER PRIMARY KEY, name TEXT, ac INT, length INT",
         rows(table("recording"), [0, 2, 3, 4], lambda p: int(p[0]) in recordings and p[8] == "f"))
    load(db, "release_group_primary_type", "id INTEGER PRIMARY KEY, name TEXT", rows(table("release_group_primary_type"), [0, 1]))
    load(db, "release_group_secondary_type", "id INTEGER PRIMARY KEY, name TEXT", rows(table("release_group_secondary_type"), [0, 1]))
    load(db, "release_group_secondary_type_join", "rg INT, st INT",
         rows(table("release_group_secondary_type_join"), [0, 1], lambda p: int(p[0]) in new))
    # The new releases' labels and the new recordings' writers, which they are found by.
    load(db, "release_label", "release INT, label INT", rows(table("release_label"), [1, 2], lambda p: int(p[1]) in releases))
    labels = {label for (label,) in db.execute("SELECT label FROM release_label")}
    load(db, "label", "id INTEGER PRIMARY KEY, name TEXT", rows(table("label"), [0, 2], lambda p: int(p[0]) in labels))
    load(db, "l_recording_work", "recording INT, work INT", rows(table("l_recording_work"), [2, 3], lambda p: int(p[2]) in recordings))
    works = {work for (work,) in db.execute("SELECT work FROM l_recording_work")}
    load(db, "l_artist_work", "link INT, artist INT, work INT", rows(table("l_artist_work"), [1, 2, 3], lambda p: int(p[3]) in works))
    links = {link for (link,) in db.execute("SELECT link FROM l_artist_work")}
    load(db, "link", "id INTEGER PRIMARY KEY, type INT", rows(table("link"), [0, 1], lambda p: int(p[0]) in links))
    load(db, "link_type", "id INTEGER PRIMARY KEY, name TEXT", rows(table("link_type"), [0, 6]))
    credits = {ac for (ac,) in db.execute("SELECT ac FROM release_group UNION SELECT ac FROM recording")}
    load(db, "artist_credit", "id INTEGER PRIMARY KEY, name TEXT", rows(table("artist_credit"), [0, 1], lambda p: int(p[0]) in credits))
    load(db, "artist_credit_name", "ac INT, artist INT", rows(table("artist_credit_name"), [0, 2], lambda p: int(p[0]) in credits))
    artists = {artist for (artist,) in db.execute("SELECT artist FROM artist_credit_name UNION SELECT artist FROM l_artist_work")}
    load(db, "artist", "id INTEGER PRIMARY KEY, gid TEXT, name TEXT, comment TEXT",
         rows(table("artist"), [0, 1, 2, 13], lambda p: int(p[0]) in artists))
    load(db, "alias", "artist INT, name TEXT", rows(table("artist_alias"), [1, 2], lambda p: int(p[1]) in artists))
    log(f"new releases: {len(releases):,}, recordings: {len(recordings):,}, artists: {len(artists):,}")


def rank(db):
    """The new albums, songs and artists, with their estimated listeners, as the base build ranks them."""
    for number, base in enumerate(bases):
        db.execute(f"ATTACH '{base}' AS base{number}")
    db.execute(f"ATTACH '{os.path.join(work, 'base', 'relations.db')}' AS relations")
    db.executescript(f"""
        CREATE INDEX release_rg ON release(rg);
        CREATE INDEX medium_release ON medium(release);
        CREATE INDEX track_medium ON track(medium);
        CREATE INDEX credit_name_ac ON artist_credit_name(ac);
        CREATE INDEX alias_artist ON alias(artist);
        CREATE TABLE first_date AS SELECT release, min({SORTED_DATE}) AS date FROM release_event WHERE year IS NOT NULL GROUP BY release;
        -- An artist is as well known as the base index says; a credit as its best known artist. relations.db has the
        -- base's artists by MBID: names and comments are shared, and edited after the base was built.
        CREATE TABLE known_artist AS
            SELECT a.id, coalesce(b0.listeners, b1.listeners) AS listeners FROM artist a
            JOIN relations.artist r ON r.mbid = unhex(replace(a.gid, '-', ''))
            LEFT JOIN base0.artist b0 ON r.ref % 2 = 0 AND b0.rank = r.ref / 2
            LEFT JOIN base1.artist b1 ON r.ref % 2 = 1 AND b1.rank = r.ref / 2;
        CREATE TABLE credit_listeners AS
            SELECT n.ac, max(coalesce(k.listeners, 0)) AS listeners FROM artist_credit_name n
            LEFT JOIN known_artist k ON k.id = n.artist GROUP BY n.ac;
        CREATE TABLE release_tracks AS SELECT release, sum(track_count) AS tracks FROM medium GROUP BY release;
        CREATE TABLE counts AS
            SELECT r.rg, t.tracks, count(*) AS n FROM release r JOIN release_tracks t ON t.release = r.id GROUP BY r.rg, t.tracks;
        CREATE TABLE new_album AS
            SELECT g.id, g.gid, g.ac, g.name AS title, c.name AS artist, g.type, x.secondary, s.bootleg, {stored_date("s.date")} AS date, t.min_tracks, t.max_tracks,
                   coalesce(l.listeners, 0) / {ALBUM_SHARE} AS listeners, n.names AS labels
            FROM release_group g JOIN artist_credit c ON c.id = g.ac
            LEFT JOIN ({album_labels("")}) n ON n.rg = g.id
            JOIN (SELECT r.rg, min(coalesce(r.status, 0) = 3) AS bootleg, min(y.date) AS date
                  FROM release r LEFT JOIN first_date y ON y.release = r.id GROUP BY r.rg) s ON s.rg = g.id
            LEFT JOIN (SELECT rg, min(tracks) AS min_tracks, max(tracks) AS max_tracks FROM (
                    SELECT rg, tracks, n, sum(n) OVER (PARTITION BY rg) AS total,
                           row_number() OVER (PARTITION BY rg ORDER BY n DESC, tracks) AS number FROM counts)
                WHERE number = 1 OR n * 10 >= total GROUP BY rg) t ON t.rg = g.id
            LEFT JOIN (SELECT j.rg, group_concat(t.name, '+') AS secondary FROM release_group_secondary_type_join j
                       JOIN release_group_secondary_type t ON t.id = j.st GROUP BY j.rg) x ON x.rg = g.id
            LEFT JOIN credit_listeners l ON l.ac = g.ac;
        -- A song's album is its first new one, its artist's own and an official studio album where there is one, and a
        -- bootleg only where there is nothing else.
        CREATE TABLE song_album AS
            SELECT recording, rg, date FROM (
                SELECT t.recording, r.rg, y.date, row_number() OVER (PARTITION BY t.recording ORDER BY coalesce(r.status, 0) = 3,
                    g.ac != c.ac AND NOT EXISTS (SELECT 1 FROM artist_credit_name mine JOIN artist_credit_name theirs
                        ON theirs.artist = mine.artist WHERE mine.ac = c.ac AND theirs.ac = g.ac),
                    coalesce(r.status, 0) != 1, CASE g.type WHEN 1 THEN 0 WHEN 3 THEN 1 WHEN 2 THEN 2 ELSE 3 END,
                    x.rg IS NOT NULL, y.date IS NULL, y.date, g.id) AS number
                FROM track t JOIN recording c ON c.id = t.recording
                JOIN medium m ON m.id = t.medium JOIN release r ON r.id = m.release JOIN release_group g ON g.id = r.rg
                LEFT JOIN first_date y ON y.release = r.id
                LEFT JOIN (SELECT DISTINCT rg FROM release_group_secondary_type_join) x ON x.rg = g.id)
            WHERE number = 1;
        -- One song per artist and title, unless the base index has it already, as a new compilation's songs mostly are.
        -- min() picks the recording: a DJ mix's excerpt of the song only where there is no other.
        CREATE TABLE new_song AS
            SELECT r.id AS recording, r.ac, r.name AS title, c.name AS artist, r.length, s.rg, {stored_date("s.date")} AS date,
                   coalesce(l.listeners, 0) / {TRACK_SHARE} AS listeners, lower(c.name) || char(10) || lower(r.name) AS song,
                   min(s.rg IN (SELECT j.rg FROM release_group_secondary_type_join j JOIN release_group_secondary_type t ON t.id = j.st
                                WHERE t.name = 'DJ-mix')) AS excerpt
            FROM recording r JOIN artist_credit c ON c.id = r.ac JOIN song_album s ON s.recording = r.id
            LEFT JOIN credit_listeners l ON l.ac = r.ac
            GROUP BY lower(c.name), lower(r.name);
        CREATE INDEX new_song_song ON new_song(song);
        DELETE FROM new_song WHERE song IN (
            SELECT lower(c.name) || char(10) || lower(t.title) FROM base0.track t JOIN base0.credit c ON c.id = t.credit
            WHERE lower(c.name) || char(10) || lower(t.title) IN (SELECT song FROM new_song)
            UNION ALL
            SELECT lower(c.name) || char(10) || lower(t.title) FROM base1.track t JOIN base1.credit c ON c.id = t.credit
            WHERE lower(c.name) || char(10) || lower(t.title) IN (SELECT song FROM new_song));
        ALTER TABLE new_song ADD COLUMN writers TEXT;
        UPDATE new_song SET writers = w.names FROM ({song_writers("", "new_song")}) w WHERE w.song = new_song.song;
        -- The new albums' and songs' artists added after the base was built. MusicBrainz numbers artists as they are
        -- added; an older one the base lacks was left out of it, as Various Artists is.
        CREATE TABLE new_artist AS
            SELECT a.id, a.gid, a.name, nullif(a.comment, '') AS comment, {artist_aliases("a")} AS aliases FROM artist a
            WHERE a.id > (SELECT max(id) FROM known_artist)
            AND a.id IN (SELECT artist FROM artist_credit_name WHERE ac IN (SELECT ac FROM new_album UNION SELECT ac FROM new_song));
    """)
    covers = album_covers(db, os.path.join(work, "caa", "mbdump"), "release", "first_date", "release_group",
                          {id for (id,) in db.execute("SELECT id FROM release")})
    urls = deezer_urls(mbdump)
    load(db, "artist_deezer", "id INTEGER PRIMARY KEY, deezer INT", artist_deezer(mbdump, urls).items())
    links = album_deezer(db, mbdump, urls, "release", "first_date", "release_group")
    log(f"new album covers: {covers:,}, Deezer links: {links:,}")
    log(f"new albums, songs and artists: {[db.execute(f'SELECT count(*) FROM new_{kind}').fetchone()[0] for kind in ('album', 'song', 'artist')]}")


def pack(staged, path):
    db = layout.create(path)
    db.execute(f"ATTACH '{staged}' AS s")
    db.executescript("""
        INSERT INTO credit (name) SELECT artist FROM (SELECT artist, listeners FROM s.new_album UNION ALL SELECT artist, listeners FROM s.new_song)
            GROUP BY artist ORDER BY max(listeners) DESC;
        CREATE INDEX credit_name ON credit(name);
        INSERT INTO album_type SELECT id, name FROM s.release_group_primary_type;
        INSERT INTO album (title, credit, date, type, secondary, bootleg, min_tracks, max_tracks, listeners, mbid, cover_release, cover_image, deezer)
            SELECT a.title, c.id, a.date, a.type, a.secondary, a.bootleg, a.min_tracks, a.max_tracks, a.listeners,
                   unhex(replace(a.gid, '-', '')), unhex(replace(v.release, '-', '')), v.image, z.deezer
            FROM s.new_album a JOIN credit c ON c.name = a.artist LEFT JOIN s.album_cover v ON v.mbid = a.gid
            LEFT JOIN s.album_deezer z ON z.mbid = a.gid
            ORDER BY a.listeners DESC, a.id;
        INSERT INTO artist (name, comment, listeners, mbid, deezer)
            SELECT a.name, a.comment, 0, unhex(replace(a.gid, '-', '')), d.deezer
            FROM s.new_artist a LEFT JOIN s.artist_deezer d ON d.id = a.id ORDER BY a.id;
        CREATE INDEX album_mbid ON album(mbid);
        INSERT INTO track (title, credit, date, album, length, shorter, longer, listeners)
            SELECT t.title, c.id, t.date, al.rank, round(t.length / 1000.0), 0, 0, t.listeners
            FROM s.new_song t JOIN credit c ON c.name = t.artist
            LEFT JOIN s.release_group g ON g.id = t.rg LEFT JOIN album al ON al.mbid = unhex(replace(g.gid, '-', ''))
            ORDER BY t.listeners DESC, t.recording;
        DROP INDEX album_mbid;
        DROP INDEX credit_name;
    """)
    # Labels, writers and aliases, numbered as the albums, tracks and artists are.
    db.executescript("""
        CREATE TEMP TABLE album_source (rank INTEGER PRIMARY KEY, found_by TEXT);
        INSERT INTO album_source (found_by) SELECT labels FROM s.new_album ORDER BY listeners DESC, id;
        CREATE TEMP TABLE track_source (rank INTEGER PRIMARY KEY, found_by TEXT);
        INSERT INTO track_source (found_by) SELECT writers FROM s.new_song ORDER BY listeners DESC, recording;
        CREATE TEMP TABLE artist_source (rank INTEGER PRIMARY KEY, found_by TEXT);
        INSERT INTO artist_source (found_by) SELECT aliases FROM s.new_artist ORDER BY id;
    """)
    # Whose the new albums and songs are: their credits' artists.
    db.executescript(layout.RECENT_RELATIONS + """
        CREATE TEMP TABLE track_recording (rank INTEGER PRIMARY KEY, recording INT);
        INSERT INTO track_recording (recording) SELECT recording FROM s.new_song ORDER BY listeners DESC, recording;
        INSERT INTO artist_album
            SELECT DISTINCT unhex(replace(m.gid, '-', '')), al.rank FROM s.new_album a JOIN s.artist_credit_name n ON n.ac = a.ac
            JOIN s.artist m ON m.id = n.artist JOIN album al ON al.mbid = unhex(replace(a.gid, '-', '')) ORDER BY 1, 2;
        INSERT INTO artist_track
            SELECT DISTINCT unhex(replace(m.gid, '-', '')), k.rank FROM track_recording k JOIN s.new_song t ON t.recording = k.recording
            JOIN s.artist_credit_name n ON n.ac = t.ac JOIN s.artist m ON m.id = n.artist ORDER BY 1, 2;
    """)
    layout.fill(db, "album", "SELECT a.rank, c.name, a.title, coalesce(s.found_by, '') FROM album a JOIN credit c ON c.id = a.credit "
                             "JOIN album_source s ON s.rank = a.rank ORDER BY a.rank")
    layout.fill(db, "artist", "SELECT a.rank, a.name, coalesce(s.found_by, '') FROM artist a JOIN artist_source s ON s.rank = a.rank ORDER BY a.rank")
    layout.fill(db, "track", "SELECT t.rank, c.name, t.title, coalesce(s.found_by, '') FROM track t JOIN credit c ON c.id = t.credit "
                             "JOIN track_source s ON s.rank = t.rank ORDER BY t.rank")
    layout.finish(db, path)


staged = os.path.join(work, "recent-staging.db")
if os.path.exists(staged):
    os.remove(staged)
db = sqlite3.connect(staged)
db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA cache_size=-1000000;")
stage(db)
rank(db)
db.commit()
db.close()
os.makedirs(os.path.join(work, "out"), exist_ok=True)
pack(staged, os.path.join(work, "out", "recent.db"))
os.remove(staged)
