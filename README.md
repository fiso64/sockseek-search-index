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
