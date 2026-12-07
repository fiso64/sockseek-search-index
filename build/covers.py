"""Each album's front cover in the Cover Art Archive, chosen as the archive chooses it: the release editors
picked for the album, else the earliest release with a front image. Reads the archive's own dump, in
<work-dir>/caa/mbdump (dump.py)."""
from dump import rows


def album_covers(db, caa, releases, years, groups, wanted=None):
    """Creates album_cover(mbid, release, image) in db from the tables named: releases(id, rg, gid),
    years(release, year) and groups(id, gid). wanted limits the archive's rows read to these release ids."""
    keep = (lambda id: True) if wanted is None else (lambda id: int(id) in wanted)
    db.executescript("""
        DROP TABLE IF EXISTS album_cover;
        CREATE TEMP TABLE image (id INTEGER PRIMARY KEY, release INT, ordering INT);
        CREATE TEMP TABLE front_type (image INTEGER PRIMARY KEY);
        CREATE TEMP TABLE chosen (rg INTEGER PRIMARY KEY, release INT);
    """)
    db.executemany("INSERT INTO image VALUES (?, ?, ?)", rows(f"{caa}/cover_art_archive.cover_art", [0, 1, 4], lambda p: keep(p[1])))
    images = None if wanted is None else {id for (id,) in db.execute("SELECT id FROM image")}
    db.executemany("INSERT INTO front_type VALUES (?)", rows(f"{caa}/cover_art_archive.cover_art_type", [0],
                                                             lambda p: p[1] == "1" and (images is None or int(p[0]) in images)))
    db.executemany("INSERT OR IGNORE INTO chosen VALUES (?, ?)",
                   rows(f"{caa}/cover_art_archive.release_group_cover_art", [0, 1], lambda p: keep(p[1])))
    db.executescript(f"""
        CREATE TEMP TABLE release_front AS
            SELECT release, id AS image FROM (
                SELECT i.release, i.id, row_number() OVER (PARTITION BY i.release ORDER BY i.ordering, i.id) AS number
                FROM image i JOIN front_type f ON f.image = i.id)
            WHERE number = 1;
        CREATE INDEX temp.release_front_release ON release_front(release);
        CREATE TABLE album_cover (mbid TEXT PRIMARY KEY, release TEXT NOT NULL, image INT NOT NULL) WITHOUT ROWID;
        INSERT INTO album_cover
            SELECT g.gid, r.gid, f.image FROM (
                SELECT r.rg, r.id, row_number() OVER (PARTITION BY r.rg ORDER BY c.release IS NULL, y.year IS NULL, y.year, r.id) AS number
                FROM release_front f0 JOIN {releases} r ON r.id = f0.release
                LEFT JOIN chosen c ON c.rg = r.rg AND c.release = r.id
                LEFT JOIN {years} y ON y.release = r.id) best
            JOIN release_front f ON f.release = best.id
            JOIN {releases} r ON r.id = best.id
            JOIN {groups} g ON g.id = best.rg
            WHERE best.number = 1;
    """)
    return db.execute("SELECT count(*) FROM album_cover").fetchone()[0]
