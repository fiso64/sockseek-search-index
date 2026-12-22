"""The Deezer albums and artists MusicBrainz links, which Sockseek finds covers and pictures by. Reads the dump's
url and l_<entity>_url tables (dump.py)."""
import os, re

from dump import fields

URL = re.compile(r"https?://(?:www\.)?deezer\.com/(?:[a-z]{2}/)?(album|artist)/(\d+)$")


def deezer_urls(mbdump):
    """URL id -> Deezer id, for the links to albums and for those to artists."""
    found = {"album": {}, "artist": {}}
    for parts in fields(os.path.join(mbdump, "url")):
        if match := URL.match(parts[2]):
            found[match.group(1)][parts[0]] = int(match.group(2))
    return found


def linked(mbdump, entity, urls):
    """(entity id, Deezer id) for each of the entity's links to one of urls."""
    return ((int(parts[2]), urls[parts[3]]) for parts in fields(os.path.join(mbdump, f"l_{entity}_url")) if parts[3] in urls)


def artist_deezer(mbdump, urls):
    """Artist id -> Deezer artist: the lowest, when MusicBrainz links several."""
    found = {}
    for artist, deezer in linked(mbdump, "artist", urls["artist"]):
        found[artist] = min(deezer, found.get(artist, deezer))
    return found


def album_deezer(db, mbdump, urls, releases, years, groups):
    """Creates album_deezer(mbid, deezer) in db: the album's own link, else its earliest linked release's. The tables
    named are releases(id, rg), years(release, year) and groups(id, gid)."""
    db.executescript("""
        DROP TABLE IF EXISTS album_deezer;
        CREATE TEMP TABLE release_deezer (release INT, album INT);
        CREATE TEMP TABLE group_deezer (rg INT, album INT);
    """)
    db.executemany("INSERT INTO release_deezer VALUES (?, ?)", linked(mbdump, "release", urls["album"]))
    db.executemany("INSERT INTO group_deezer VALUES (?, ?)", linked(mbdump, "release_group", urls["album"]))
    db.executescript(f"""
        CREATE TABLE album_deezer (mbid TEXT PRIMARY KEY, deezer INT NOT NULL) WITHOUT ROWID;
        INSERT INTO album_deezer
            SELECT g.gid, d.album FROM (
                SELECT rg, album, row_number() OVER (PARTITION BY rg ORDER BY preference, year IS NULL, year, album) AS number FROM (
                    SELECT rg, album, 0 AS preference, NULL AS year FROM group_deezer
                    UNION ALL
                    SELECT r.rg, d.album, 1, y.year FROM release_deezer d
                    JOIN {releases} r ON r.id = d.release LEFT JOIN {years} y ON y.release = r.id)) d
            JOIN {groups} g ON g.id = d.rg
            WHERE d.number = 1;
    """)
    return db.execute("SELECT count(*) FROM album_deezer").fetchone()[0]
