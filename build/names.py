"""The names a suggestion is found by without showing them: an album's labels, a song's writers and an artist's aliases.

Both builds read them from their own copies of the dump's tables: the base from its staging schema, the recent
build from its own. A name the credited artist already holds adds nothing. At most CAP names, those on the most
releases or recordings, keep a row from being found by everyone who ever reissued or covered it.
"""
CAP = 10
WRITERS = ("composer", "lyricist", "writer", "librettist")


def artist_aliases(artists):
    """SQL for the aliases of a row of artists(id, name), from alias(artist, name)."""
    return f"""(SELECT group_concat(name, ' ') FROM (
            SELECT DISTINCT name FROM alias WHERE alias.artist = {artists}.id AND name != {artists}.name LIMIT 20))"""


def capped(rows, key):
    """Each key's names, CAP at most, as one text. rows has the key, a name and the name's uses."""
    return f"""SELECT {key}, group_concat(name, ' ') AS names FROM (
                SELECT {key}, name, row_number() OVER (PARTITION BY {key} ORDER BY uses DESC, name) AS number FROM ({rows}))
            WHERE number <= {CAP} GROUP BY {key}"""


def album_labels(schema):
    """rg, names: the labels of a release group's releases. [no label] and [unknown] name nobody."""
    return capped(f"""SELECT r.rg, l.name, count(*) AS uses FROM {schema}release_label rl
                JOIN {schema}release r ON r.id = rl.release JOIN {schema}label l ON l.id = rl.label
                JOIN {schema}release_group g ON g.id = r.rg JOIN {schema}artist_credit a ON a.id = g.ac
                WHERE l.name NOT IN ('[no label]', '[unknown]') AND instr(lower(a.name), lower(l.name)) = 0 GROUP BY r.rg, l.name""", "rg")


def song_writers(schema, recordings):
    """song, names: who wrote the works the song's recordings perform. recordings has song, recording and artist."""
    return capped(f"""SELECT c.song, a.name, count(DISTINCT c.recording) AS uses FROM {recordings} c
                JOIN {schema}l_recording_work rw ON rw.recording = c.recording
                JOIN {schema}l_artist_work aw ON aw.work = rw.work
                JOIN {schema}link k ON k.id = aw.link JOIN {schema}link_type y ON y.id = k.type
                JOIN {schema}artist a ON a.id = aw.artist
                WHERE y.name IN {WRITERS} AND instr(lower(c.artist), lower(a.name)) = 0 GROUP BY c.song, a.name""", "song")
