"""Publishes index releases, and fetches the latest release's base files for a recent build.

usage: release.py pending
       release.py fetch-base <work-dir>
       release.py publish <work-dir> base|recent [long-tail-quality]
pending prints dump=<name> when MusicBrainz has a dump newer than the latest release was built from.
fetch-base unpacks the latest release's base files into <work-dir>/base.
publish compresses <work-dir>/out's files, checks them, writes manifest-<FORMAT>.json and creates a release
named after the dump in <work-dir>/mbdump/DUMP. A base release has index.db, long-tail.db and relations.db (the
last two at quality 9 unless given; 5 is about 25 times faster for about 9% more). A recent release has recent.db and
refers to the latest release's base files, which Sockseek then keeps. Either also gets the latest release's manifests
of older formats, for the Sockseek versions that read those. Needs brotli, curl, and gh signed in.
"""
import hashlib, json, os, sqlite3, subprocess, sys, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor

from dump import latest
from layout import FORMAT, check as check_layout, check_relations, log

REPO = "fiso64/sockseek-search-index"
DOWNLOADS = f"https://github.com/{REPO}/releases"
# The format Sockseek 4.0 reads. Every release has a manifest of each format from this one on.
OLDEST_FORMAT = 4
# The oldest format whose readers can read the files of this one: format 5 only added dates.
READABLE_FROM = 4
# The files with suggestions, and all a base release holds.
INDEX_FILES = ("index.db", "long-tail.db")
BASE_FILES = INDEX_FILES + ("relations.db",)
# An artist whose albums relations.db must know: (MBID, an album of theirs).
KNOWN_ARTIST = ("a74b1b7f-71a5-4011-9441-d0b5e4122711", "OK Computer")
# Searches a base index must answer: (table, indexed words, title, artist) with the release among the first matches.
# The last three need fold.py's other spellings: symbols as letters, numbers by value and names of symbols alone.
KNOWN = [("artist", "radiohead", None, "Radiohead"), ("album", "ok computer", "OK Computer", "Radiohead"),
         ("track", "bohemian rhapsody", "Bohemian Rhapsody", "Queen"), ("album", "pink funhouse", "Funhouse", "P!nk"),
         ("album", "led zeppelin 4", "[Led Zeppelin IV]", "Led Zeppelin"), ("artist", "sym212121", None, "!!!"),
         # Found by a label and by a writer, which they do not show.
         ("album", "sub pop nevermind", "Nevermind", "Nirvana"), ("track", "max martin baby one more time", "…Baby One More Time", "Britney Spears")]


def manifest(format=FORMAT):
    """The latest release's manifest, or None if it has none of this format."""
    try:
        with urllib.request.urlopen(f"{DOWNLOADS}/latest/download/manifest-{format}.json", timeout=60) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


def older_manifests():
    """The latest release's manifests of formats that cannot read the new files, by file name. Sockseek looks for its format in the latest
    release only, so each release repeats them; they name the older releases that hold their files."""
    older = {f"manifest-{format}.json": manifest(format) for format in range(OLDEST_FORMAT, READABLE_FROM)}
    if lost := [name for name, content in older.items() if content is None]:
        sys.exit(f"The latest release lacks {', '.join(lost)}, which older Sockseek versions read")
    return older


def sha256(stream):
    digest = hashlib.sha256()
    while chunk := stream.read(1 << 20):
        digest.update(chunk)
    return digest.hexdigest()


def pending():
    current, dump = manifest(), latest()
    if current is None or current["musicbrainz"] < dump:
        print(f"dump={dump}")


def fetch_base(work):
    os.makedirs(os.path.join(work, "base"), exist_ok=True)
    for file in manifest()["files"]:
        if file["name"] not in BASE_FILES:
            continue
        path = os.path.join(work, "base", file["name"])
        with open(path, "wb") as output:
            download = subprocess.Popen(["curl", "-sSfL", "--retry", "5", f"{DOWNLOADS}/download/{file['release']}/{file['asset']}"],
                                        stdout=subprocess.PIPE)
            subprocess.run(["brotli", "-dc"], stdin=download.stdout, stdout=output, check=True)
            if download.wait():
                sys.exit(f"Could not download {file['asset']} of {file['release']}")
        with open(path, "rb") as unpacked:
            if sha256(unpacked) != file["sha256"]:
                sys.exit(f"{file['name']} of {file['release']} does not match its checksum")
        log(f"{file['name']} of {file['release']}: {os.path.getsize(path):,} bytes")


def check_known(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    for table, text, title, artist in KNOWN:
        match = " ".join(f'"{word}"' for word in text.split())
        if table == "artist":
            found = db.execute("SELECT t.name FROM artist_fts f JOIN artist t ON t.rank = f.rowid "
                               "WHERE artist_fts MATCH ? ORDER BY f.rowid LIMIT 1", (match,)).fetchall()
            ok = found == [(artist,)]
        else:
            found = db.execute(f"SELECT t.title, c.name FROM {table}_fts f JOIN {table} t ON t.rank = f.rowid "
                               f"JOIN credit c ON c.id = t.credit WHERE {table}_fts MATCH ? ORDER BY f.rowid LIMIT 20", (match,)).fetchall()
            ok = (title, artist) in found
        if not ok:
            sys.exit(f"{os.path.basename(path)}: searching {table}s for '{text}' finds {found[:5]}")


def check_known_artist(out):
    """relations.db must lead from a well known artist to one of their albums in the standard index."""
    mbid, title = KNOWN_ARTIST
    db = sqlite3.connect(f"file:{os.path.join(out, 'index.db')}?mode=ro", uri=True)
    db.execute(f"ATTACH 'file:{os.path.join(out, 'relations.db')}?mode=ro' AS r")
    found = db.execute("""SELECT 1 FROM r.artist a JOIN r.artist_album x ON x.artist = a.ref
        JOIN album b ON b.rank = x.album / 2 AND x.album % 2 = 0 WHERE a.mbid = unhex(replace(?, '-', '')) AND b.title = ?""",
        (mbid, title)).fetchone()
    if not found:
        sys.exit(f"relations.db does not lead from artist {mbid} to '{title}'")


def check(work, build, previous):
    out = os.path.join(work, "out")
    for name in (INDEX_FILES if build == "base" else ("recent.db",)):
        if problems := check_layout(os.path.join(out, name)):
            sys.exit(f"{name} is unfit to publish:\n" + "\n".join(problems))
    if build == "base":
        check_known(os.path.join(out, "index.db"))
        if problems := check_relations(os.path.join(out, "relations.db"), [os.path.join(out, name) for name in INDEX_FILES]):
            sys.exit("relations.db is unfit to publish:\n" + "\n".join(problems))
        check_known_artist(out)
        # A dump that lost or gained much is more likely broken than real.
        for file in (previous or {}).get("files", []):
            if file["name"] in BASE_FILES and not 0.8 <= os.path.getsize(os.path.join(out, file["name"])) / file["diskBytes"] <= 1.25:
                sys.exit(f"{file['name']} is {os.path.getsize(os.path.join(out, file['name'])):,} bytes; it was {file['diskBytes']:,}")
    else:
        db = sqlite3.connect(f"file:{os.path.join(out, 'recent.db')}?mode=ro", uri=True)
        albums = db.execute("SELECT count(*) FROM album").fetchone()[0]
        if not 0 < albums <= 200_000:
            sys.exit(f"recent.db has {albums:,} albums")


def compress(work, tag, name, index, quality):
    path, packed = os.path.join(work, "out", name), os.path.join(work, "release", name + ".br")
    with open(path, "rb") as file:
        checksum = sha256(file)
    log(f"compressing {name} ({os.path.getsize(path):,} bytes) at quality {quality}")
    subprocess.run(["brotli", "-q", str(quality), "-w", "24", "-f", "-o", packed, path], check=True)
    # Sockseek checks the unpacked file against the manifest; check it here first.
    with subprocess.Popen(["brotli", "-dc", packed], stdout=subprocess.PIPE) as unpack:
        unpacked = sha256(unpack.stdout)
    if unpack.returncode != 0 or unpacked != checksum:
        sys.exit(f"{packed} does not unpack to {name}")
    log(f"{name}.br: {os.path.getsize(packed):,} bytes")
    return {"name": name, "index": index, "release": tag, "asset": name + ".br",
            "downloadBytes": os.path.getsize(packed), "diskBytes": os.path.getsize(path), "sha256": checksum}


def publish(work, build, long_tail_quality):
    with open(os.path.join(work, "mbdump", "DUMP")) as file:
        dump = file.read().strip()
    previous, manifests = manifest(), older_manifests()
    check(work, build, previous)
    existing = set(subprocess.run(["gh", "release", "list", "--repo", REPO, "--limit", "1000", "--json", "tagName", "--jq", ".[].tagName"],
                                  check=True, capture_output=True, text=True).stdout.split())
    # Named after the dump's date; a second release from one dump gets a number.
    tag = date = f"{dump[:4]}-{dump[4:6]}-{dump[6:8]}"
    number = 1
    while tag in existing:
        number += 1
        tag = f"{date}.{number}"
    os.makedirs(os.path.join(work, "release"), exist_ok=True)
    if build == "base":
        with ThreadPoolExecutor(2) as pool:
            files = list(pool.map(lambda file: compress(work, tag, *file),
                                  [("index.db", "standard", 9), ("long-tail.db", "full", long_tail_quality), ("relations.db", "relations", long_tail_quality)]))
        notes = f"Built from MusicBrainz dump {dump} and ListenBrainz listener counts."
    else:
        base = [file for file in previous["files"] if file["name"] in BASE_FILES]
        files = base + [compress(work, tag, "recent.db", "standard", 9)]
        notes = f"Releases added to MusicBrainz up to dump {dump}, on top of the base index of {base[0]['release']}."
    for format in range(READABLE_FROM, FORMAT + 1):
        manifests[f"manifest-{format}.json"] = {"version": tag, "musicbrainz": dump, "files": files}
    for name, content in manifests.items():
        with open(os.path.join(work, "release", name), "w") as file:
            json.dump(content, file, indent=2)
    assets = [os.path.join(work, "release", name) for name in [*manifests, *(f["asset"] for f in files if f["release"] == tag)]]
    subprocess.run(["gh", "release", "create", tag, *assets, "--repo", REPO, "--title", f"Search index {tag}", "--notes", notes], check=True)
    log(f"published {tag}")


if __name__ == "__main__":
    command = sys.argv[1]
    if command == "pending":
        pending()
    elif command == "fetch-base":
        fetch_base(sys.argv[2])
    else:
        publish(sys.argv[2], sys.argv[3], int(sys.argv[4]) if len(sys.argv) > 4 else 9)
