# nupmngr

Merge and split Switch 2 `.nup` packages.

A `.nup` can hold one title (a base game or one update) or several stacked
together (base + updates, each in its own folder inside the package). A reader
takes each file from the newest title that has it. nupmngr lets you go either
way:

- **merge**: base + updates in separate files → one `.nup` with every title.
- **split**: one `.nup` with several titles → one `.nup` per title.
- **diff**: a full dump of a newer version (base and update already flattened
  into one title) → an update-only `.nup` with just what changed.
- **extract**: a title, or the whole game at a given version → plain files in
  a folder.

merge, split and diff copy file data as it's stored: nothing is re-encoded or
dropped. Each title keeps its files, its notes and its META blob, and every
`.nup` written is read back and compared with its source before it's kept.

## Requirements

Python 3.8 or newer. There are no dependencies. `diff` and `extract` read
zstd-compressed files, and that needs Python 3.14 or newer.

## Usage

```
python nupmngr.py FOLDER                 # list what's there, then choose merge or split
python nupmngr.py scan  FOLDER           # only list
python nupmngr.py merge FOLDER [-o DIR]  # one stacked .nup per game
python nupmngr.py split FOLDER [-o DIR]  # one .nup per title
python nupmngr.py diff OLD NEW [-o DIR]  # update .nup: what full dump NEW changes against OLD
python nupmngr.py extract NUP OUT [--version V] [--full]
```

`FOLDER` is a folder of `.nup` files, or a single `.nup` file. Outputs go to
`FOLDER` unless you give `-o`. Existing files are never overwritten.

### Example

```
> python nupmngr.py scan "D:\Switch 2"

Mario Kart World  [0400C3F00006E000]
  v0        base    205665 files   21.40 GiB  in Mario Kart World [0400C3F00006E000][v0].nup
  v917504   update    8233 files    0.38 GiB  in Mario Kart World [0400C3F00006E800][v917504].nup
  v983040   update     585 files    0.18 GiB  in Mario Kart World [0400C3F00006E800][v983040].nup

> python nupmngr.py merge "D:\Switch 2"

merging v0 + v917504 + v983040 -> Mario Kart World [0400C3F00006E000][v983040].nup
    checking...
    ok: Mario Kart World [0400C3F00006E000][v983040].nup (21.95 GiB)
```

`split` on that merged file gives back the three original files, byte for byte.

### A new version arrives as a full dump

Say you have the base and 1.8.0, and the 1.9.0 dump has everything flattened
into one title:

```
> python nupmngr.py diff "D:\Switch 2" "Mario Kart World 1.9.0.nup" --from 1.8.0 --to 1.9.0

1.8.0 -> 1.9.0: 576 romfs files added or changed, 136 removed, exefs 6 files
writing Mario Kart World [0400C3F00006E800][v983040].nup
```

`OLD` can be a single `.nup` or a folder. diff uses every title of that game
older than the new version. The update's version is read from the dump's
`meta/*.cnmt`; if the dump doesn't have one, pass `--version`. The update holds
the whole new exefs, the romfs files that are new or changed (compared by
SHA-256), and `README.txt`, `CHANGED-FILES.txt` and `REMOVED-FILES.txt`. Run
`merge` afterwards to stack it on the others.

### Getting plain files out

```
python nupmngr.py extract GAME.nup OUT                      # the newest title, as stored in it
python nupmngr.py extract GAME.nup OUT --version 917504     # one particular title
python nupmngr.py extract GAME.nup OUT --full               # the whole game, newest version
python nupmngr.py extract GAME.nup OUT --full --version 917504
```

`--full` writes `exefs\` and `romfs\` the way the game sees them at that
version: base, then each update on top. Files listed in an update's
`REMOVED-FILES.txt` are left out. If a run is stopped, running it again skips
files that are already complete.

## How files are grouped and named

- Titles are grouped into games by title ID. A base game and its updates share
  the ID except for the last three hex digits. DLC has an ID of its own, so it's
  grouped separately.
- The game name is the part of a file name before the first ` [`.
- Outputs are named `Name [TITLEID][vVERSION].nup`. A merged file takes the base
  ID and its newest version. A split update takes the base ID + `800`, the ID the
  update is published under.
- If the same version shows up in two files, `scan` warns you, and `merge` uses
  the first file it read.
- Some dumps keep an update's notes (`README.txt`, `CHANGED-FILES.txt`,
  `REMOVED-FILES.txt`) in the base game's folder. If the base `README.txt` names
  the update (`update vN`), `split` moves those notes into that update's file.

## Limits

- A stacked package can add or replace files but can't delete them. A file an
  update removed is still readable from an older title. `extract --full` leaves
  out the files listed in `REMOVED-FILES.txt`.
- A merge needs as much free disk space as all its inputs together.
