# nupmngr

Merge and split Switch 2 `.nup` packages.

A `.nup` can hold one title (a base game or one update) or several stacked
together (base + updates, each in its own folder inside the package). A reader
takes each file from the newest title that has it. nupmngr lets you go either
way:

- **merge**: base + updates in separate files → one `.nup` with every title.
- **split**: one `.nup` with several titles → one `.nup` per title.

Nothing is decompressed, re-encoded or dropped. Each title keeps its files, its
notes and its META blob, and every output is read back and compared with its
source before it's kept.

## Requirements

Python 3.8 or newer. There are no dependencies.

## Usage

```
python nupmngr.py FOLDER                 # list what's there, then choose merge or split
python nupmngr.py scan  FOLDER           # only list
python nupmngr.py merge FOLDER [-o DIR]  # one stacked .nup per game
python nupmngr.py split FOLDER [-o DIR]  # one .nup per title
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
  update removed is still readable from an older title. Updates that list their
  removals in `REMOVED-FILES.txt` let you delete those files by hand after
  extracting.
- A merge needs as much free disk space as all its inputs together.
