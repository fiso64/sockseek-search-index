"""How many people listen to each recording and album, from ListenBrainz's full dump.

usage: listeners.py <work-dir> reduce <spark-dump-url> [byte-offset]
       listeners.py <work-dir> count
reduce streams the spark dump (a tar of Parquet files, a few hundred GB) and keeps each file's distinct
(MBID, user) pairs in <work-dir>/lb; the dump itself is never stored. A broken stream resumes from a byte
offset, rounded down to a multiple of 512, at the next file in the archive; files already reduced are skipped.
count turns the pairs into <work-dir>/listeners.db: distinct listeners by MusicBrainz's recording and release
group ids, which stay valid for later dumps. It needs the recording and release tables of a dump in
<work-dir>/mbdump (dump.py). Popularity barely moves within months: this needs running only now and then.
Needs curl and the duckdb Python package.
"""
import shutil, sqlite3, subprocess, sys, tarfile, tempfile
from pathlib import Path

import duckdb

from dump import COLUMNS
from layout import log

KINDS = ("recording", "release")
PARTS = 32
work = Path(sys.argv[1])
tmp = Path(tempfile.mkdtemp(prefix="listeners-", dir=work))


def connect():
    con = duckdb.connect()
    con.execute("SET memory_limit='6GB'")
    con.execute(f"SET temp_directory='{tmp}'")
    con.execute("SET preserve_insertion_order=false")
    return con


class FromTarHeader:
    """A stream from the first tar header on, for a download that starts at a 512-byte boundary inside the archive."""

    def __init__(self, source):
        self.source = source
        while not self.valid(block := source.read(512)):
            if len(block) < 512:
                sys.exit("No tar header in the rest of the archive")
        self.pending = block

    @staticmethod
    def valid(block):
        if len(block) != 512 or block[257:262] != b"ustar":
            return False
        try:
            stored = int(block[148:156].split(b"\0")[0].strip() or b"0", 8)
        except ValueError:
            return False
        return stored == sum(block[:148]) + 8 * 32 + sum(block[156:])

    def read(self, size=-1):
        if self.pending:
            block, self.pending = self.pending, b""
            return block
        return self.source.read(size)


def reduce(url, offset):
    out = work / "lb"
    for kind in KINDS:
        (out / kind).mkdir(parents=True, exist_ok=True)
    start = offset - offset % 512
    download = subprocess.Popen(["curl", "-sSfL", "--retry", "5", "-r", f"{start}-", url], stdout=subprocess.PIPE, bufsize=16 << 20)
    stream = FromTarHeader(download.stdout) if start else download.stdout
    con = connect()
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for member in archive:
            if not member.name.endswith(".parquet"):
                continue
            stem = f"{Path(member.name).parent.name}-{Path(member.name).stem}"
            if all((out / kind / f"{stem}.parquet").exists() for kind in KINDS):
                continue
            extracted = tmp / f"{stem}.parquet"
            with archive.extractfile(member) as reader, extracted.open("wb") as writer:
                shutil.copyfileobj(reader, writer, 16 << 20)
            for kind in KINDS:
                target = out / kind / f"{stem}.parquet"
                con.execute(f"""COPY (SELECT DISTINCT {kind}_mbid AS mbid, user_id FROM read_parquet('{extracted}')
                                WHERE {kind}_mbid IS NOT NULL) TO '{target}.part' (FORMAT parquet)""")
                Path(f"{target}.part").rename(target)
            extracted.unlink()
            log(f"{member.name}: {member.size / 1e6:,.0f} MB")
    if download.wait():
        sys.exit("The download broke off: resume from the offset of the last file logged")


def tsv(table):
    # Strict: a row without the schema's columns stops the count.
    names = ", ".join(f"'column{i}': 'VARCHAR'" for i in range(COLUMNS[table]))
    return f"read_csv('{work / 'mbdump' / table}', delim='\\t', header=false, quote='', escape='', columns={{{names}}})"


def count():
    con = connect()
    # Recordings by their own id; releases by their group's, so an album's editions share listeners.
    con.execute(f"CREATE TABLE recording_map AS SELECT column1 AS gid, column0::BIGINT AS id FROM {tsv('recording')}")
    con.execute(f"CREATE TABLE release_map AS SELECT column1 AS gid, column4::BIGINT AS id FROM {tsv('release')}")
    target = sqlite3.connect(work / "listeners.db.part")
    for kind, table in (("recording", "recording_listeners"), ("release", "rg_listeners")):
        parts = tmp / f"parts-{kind}"
        # One scan maps each MBID to its counted id, partitioned by that id, so each partition's distinct count fits in memory.
        con.execute(f"""COPY (SELECT m.id, l.user_id, m.id % {PARTS} AS part
                         FROM read_parquet('{work / 'lb' / kind / '*.parquet'}') l JOIN {kind}_map m ON m.gid = l.mbid)
                         TO '{parts}' (FORMAT parquet, PARTITION_BY (part))""")
        target.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, listeners INT NOT NULL)")
        for part in range(PARTS):
            if (parts / f"part={part}").exists():
                target.executemany(f"INSERT INTO {table} VALUES (?, ?)", con.execute(
                    f"SELECT id, count(DISTINCT user_id) FROM read_parquet('{parts}/part={part}/*.parquet') GROUP BY id").fetchall())
        target.commit()
        log(f"{table}: {target.execute(f'SELECT count(*), max(listeners) FROM {table}').fetchone()}")
    target.close()
    (work / "listeners.db.part").replace(work / "listeners.db")


try:
    if sys.argv[2] == "reduce":
        reduce(sys.argv[3], int(sys.argv[4]) if len(sys.argv) > 4 else 0)
    else:
        count()
finally:
    shutil.rmtree(tmp, ignore_errors=True)
