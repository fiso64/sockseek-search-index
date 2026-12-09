# sockseek-search-index

The search suggestion index for [Sockseek](https://github.com/fiso64/sockseek): artists, albums and tracks ranked by how many people listen to them.

The data comes from [MusicBrainz](https://musicbrainz.org) and [ListenBrainz](https://listenbrainz.org), both CC0.

## Releases

Each release has a `manifest-<format>.json` that lists the index files, each with the release that holds it, its size and its SHA-256. Sockseek reads the latest release's manifest daily and downloads the files whose checksum changed.

- `index.db`: the artists and albums somebody listens to, and the tracks at least 10 people do. Sockseek's standard index.
- `long-tail.db`: everything else. The full index adds it.
- `recent.db`: what MusicBrainz gained since the two were built, ranked by its artists' listeners.

`index.db` and `long-tail.db` make the base index, rebuilt now and then. `recent.db` is rebuilt from each MusicBrainz dump, twice a week, by the Recent releases workflow. Its releases refer to the base files of the release that added them.

`build/layout.py` describes the files. Change `FORMAT` there, and the format Sockseek reads, whenever the files or the manifest change in a way Sockseek must know about.

## When a build stops

A build stops before publishing anything when the data looks wrong:

- **Schema change.** A MusicBrainz dump of another schema than `dump.SCHEMA`, or a table row with another number of columns. The builds read columns by position: check those they read against MusicBrainz's `admin/sql/CreateTables.sql`, then update `dump.SCHEMA` and `dump.COLUMNS`.
- **Doubtful rows.** A built file whose tables differ from `layout.SCHEMA`, or with rows `layout.CHECKS` doubts: missing titles, broken links, implausible years or lengths.
- **Base out of range.** A base index that cannot find a few well known releases, or whose files grew or shrank by more than a fifth.
- **Wrong base.** A recent build that finds more than a tenth of MusicBrainz's albums new, which means it read the wrong base.

A failed scheduled run is reported by GitHub's usual workflow failure notification.

To withdraw a published release, delete it: Sockseek follows the latest release, so it returns to the one before.

## Building the base index

The build needs Python 3 with SQLite 3.41 or newer, the `duckdb` package, `curl`, `lbzip2`, `brotli` and `gh`. It takes a few hours and about 40 GB in its work folder. Put SQLite's temporary files on an SSD: its large sorts are very slow on a spinning disk.

```sh
work=/path/to/work
python3 build/dump.py "$work" base

# Listener counts change slowly: refresh them every few months from ListenBrainz's latest spark dump.
# The dump is a few hundred GB and is streamed, not stored.
python3 build/listeners.py "$work" reduce https://data.metabrainz.org/pub/musicbrainz/listenbrainz/fullexport/<dump>/<spark-dump>.tar
python3 build/listeners.py "$work" count

SQLITE_TMPDIR=/path/on/ssd python3 build/base.py "$work"
python3 build/release.py publish "$work" base
```

`base.py` can also run single steps, for example `base.py "$work" pack`. Each script's header describes its inputs and outputs.

### Changing how names are spelled for search

`build/fold.py` decides which words and spellings the index holds. Sockseek splits what is typed the same way, in `SearchCompletionText.cs`: change both together. To publish the change without building the base again, rebuild only the search text of the latest base. This takes about an hour:

```sh
# The latest base's files in "$work/out", the artists.db of the build that made them in "$work",
# and the name of its MusicBrainz dump in "$work/mbdump/DUMP".
SQLITE_TMPDIR=/path/on/ssd python3 build/base.py "$work" reindex
python3 build/release.py publish "$work" base
```

The next scheduled run builds `recent.db` with the new spellings.
