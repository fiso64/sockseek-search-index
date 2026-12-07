"""MusicBrainz's full export: which dump is the latest, and the tables a build reads from it.

usage: dump.py <work-dir> base|recent [dump]
Streams the dump (the latest unless named) through lbzip2 and tar, checks it against MusicBrainz's SHA256SUMS,
and keeps only the tables the build reads: <work-dir>/mbdump, and for a base build the Cover Art Archive's in
<work-dir>/caa/mbdump. Writes the dump's name to <work-dir>/mbdump/DUMP. Needs curl, lbzip2 and tar.
"""
import hashlib, os, re, subprocess, sys, urllib.request

EXPORT = "https://data.metabrainz.org/pub/musicbrainz/data/fullexport"
RECENT = ["artist", "artist_credit", "artist_credit_name", "release_group", "release_group_primary_type",
          "release_group_secondary_type", "release_group_secondary_type_join", "release", "release_country",
          "release_unknown_country", "medium", "track", "recording"]
BASE = RECENT + ["artist_alias", "url", "l_release_url", "l_release_group_url", "l_artist_url"]
COVERS = ["cover_art_archive.cover_art", "cover_art_archive.cover_art_type", "cover_art_archive.release_group_cover_art"]
ESCAPES = {"\\\\": "\\", "\\t": "\t", "\\n": "\n", "\\r": "\r"}


def latest():
    with urllib.request.urlopen(f"{EXPORT}/LATEST", timeout=60) as response:
        return response.read().decode().strip()


def value(text):
    """A field of PostgreSQL's COPY format."""
    if text == "\\N":
        return None
    return re.sub(r"\\[\\tnr]", lambda m: ESCAPES[m.group(0)], text) if "\\" in text else text


def rows(path, keep, where=None):
    """The kept columns of each row of a dumped table, optionally only rows whose raw fields pass where."""
    with open(path, encoding="utf-8") as lines:
        for line in lines:
            parts = line.rstrip("\n").split("\t")
            if where is None or where(parts):
                yield [value(parts[i]) for i in keep]


def fetch(dump, archive, members, target):
    with urllib.request.urlopen(f"{EXPORT}/{dump}/SHA256SUMS", timeout=60) as response:
        sums = dict(reversed(line.split(" *", 1)) for line in response.read().decode().splitlines() if " *" in line)
    os.makedirs(target, exist_ok=True)
    download = subprocess.Popen(["curl", "-sSfL", "--retry", "5", f"{EXPORT}/{dump}/{archive}"], stdout=subprocess.PIPE)
    unpack = subprocess.Popen(["sh", "-c", 'lbzip2 -dc | tar -x -C "$0" "$@"', target, *(f"mbdump/{m}" for m in members)],
                              stdin=subprocess.PIPE)
    digest = hashlib.sha256()
    while chunk := download.stdout.read(1 << 20):
        digest.update(chunk)
        unpack.stdin.write(chunk)
    unpack.stdin.close()
    if download.wait() or unpack.wait():
        sys.exit(f"Could not fetch {archive} of {dump}")
    if digest.hexdigest() != sums[archive]:
        sys.exit(f"{archive} of {dump} does not match its checksum")
    print(f"{archive}: {len(members)} tables", flush=True)


if __name__ == "__main__":
    work, build = sys.argv[1], sys.argv[2]
    dump = sys.argv[3] if len(sys.argv) > 3 else latest()
    fetch(dump, "mbdump.tar.bz2", BASE if build == "base" else RECENT, work)
    if build == "base":
        fetch(dump, "mbdump-cover-art-archive.tar.bz2", COVERS, os.path.join(work, "caa"))
    with open(os.path.join(work, "mbdump", "DUMP"), "w") as file:
        file.write(dump)
