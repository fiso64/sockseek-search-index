# sockseek-search-index

The search suggestion index for [Sockseek](https://github.com/fiso64/sockseek): artists, albums and tracks ranked by how many people listen to them, and each artist's releases.

The data comes from [MusicBrainz](https://musicbrainz.org) and [ListenBrainz](https://listenbrainz.org), both CC0.

## Releases

Each release has a `manifest-<format>.json` listing the index files, each with the release that holds it, its size and its SHA-256. Sockseek reads the latest release's manifest daily and downloads the files whose checksum changed.

| File | Holds |
|---|---|
| `index.db` | The artists and albums somebody listens to, and the tracks at least 10 people do. |
| `long-tail.db` | Everything else. |
| `relations.db` | Each artist's albums and tracks, and each album's tracks, as rows of the two files above. |
| `recent.db` | What MusicBrainz gained since the other three were built, with the artists its albums and tracks are by. |

`index.db`, `long-tail.db` and `relations.db` are the base index. They are built together and read together, from the same release.

`recent.db` is built by the Recent releases workflow, which runs daily and publishes when MusicBrainz has a new dump. Its releases refer to the base files of the release that added them.

`build/layout.py` describes the files. When the files or the manifest change in a way Sockseek must know about, change `FORMAT` there and the format Sockseek reads.

When the readers of an older format can read the new files too, a release has a manifest of each format from `READABLE_FROM` in `build/release.py` on. It repeats the previous release's manifests of formats before that, so Sockseek versions that read those keep their last index and can still download it. Keep the releases that hold those files: the `release` of each file in a manifest names them.

## Building the base index

Requirements: Python 3 with SQLite 3.41 or newer, the `duckdb` package, `curl`, `lbzip2`, `brotli` and `gh`. The build takes a few hours and about 40 GB in its work folder. Point `SQLITE_TMPDIR` at an SSD.

```sh
work=/path/to/work
python3 build/dump.py "$work"
SQLITE_TMPDIR=/path/on/ssd python3 build/base.py "$work"
python3 build/release.py publish "$work" base
```

`base.py` also runs single steps, for example `base.py "$work" pack`. Each script's header describes its inputs and outputs.

### Listener counts

The build reads listener counts from `listeners.db` in the work folder. Refresh it every few months from ListenBrainz's latest spark dump, which is a few hundred GB and is streamed:

```sh
python3 build/listeners.py "$work" reduce https://data.metabrainz.org/pub/musicbrainz/listenbrainz/fullexport/<dump>/<spark-dump>.tar
python3 build/listeners.py "$work" count
```

### Changing how names are spelled for search

`build/fold.py` decides which words and spellings the index holds. Sockseek splits what is typed the same way, in `SearchCompletionText.cs`. Change both together.

To publish such a change, rebuild the search text of the latest base. This takes about an hour.

The work folder needs:

- the latest base's files in `out`,
- the `albums.db`, `tracks.db` and `artists.db` of the build that made them,
- the name of its MusicBrainz dump in `mbdump/DUMP`.

```sh
SQLITE_TMPDIR=/path/on/ssd python3 build/base.py "$work" reindex
python3 build/release.py publish "$work" base
```

The next scheduled run builds `recent.db` with the new spellings.

## When a build stops

A build stops before publishing anything when the data looks wrong.

| Cause | What it means |
|---|---|
| Schema change | The MusicBrainz dump has another schema than `dump.SCHEMA`, or a table row has another number of columns. |
| Doubtful rows | A built file's tables differ from `layout.SCHEMA`, or it has rows `layout.CHECKS` doubts: missing titles, broken links, implausible years or lengths. |
| Base out of range | The base index cannot find a few well known releases, or its files grew or shrank by more than a fifth. |
| Wrong base | A recent build finds more than a tenth of MusicBrainz's albums new, so it read the wrong base. |

After a schema change, check the columns the builds read against MusicBrainz's `admin/sql/CreateTables.sql`, then update `dump.SCHEMA` and `dump.COLUMNS`.

GitHub reports a failed scheduled run with its usual workflow failure notification.

To withdraw a published release, delete it. Sockseek follows the latest release, so it returns to the one before.
