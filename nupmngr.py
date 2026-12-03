#!/usr/bin/env python3
"""nupmngr: list, merge and split Switch 2 .nup packages (base game + updates).

    python nupmngr.py FOLDER                 scan, then ask what to do
    python nupmngr.py scan  FOLDER           show each game's titles and which file holds them
    python nupmngr.py merge FOLDER [-o DIR]  one layered .nup per game: base + every update found
    python nupmngr.py split FOLDER [-o DIR]  one .nup per title (base, each update)
    python nupmngr.py diff OLD NEW [-o DIR]  an update .nup from a newer full dump: what NEW changes against OLD
    python nupmngr.py extract NUP OUT [--version V] [--full]
                                             one title's files into OUT, or with --full the whole game at V

FOLDER may also be a single .nup file. Outputs default to FOLDER and are never overwritten.
diff and extract read zstd-compressed files, which needs Python 3.14+; the rest runs on 3.8+.
"""
import argparse
import hashlib
import re
import struct
import sys
from pathlib import Path

MAGIC = b"NUP\x01"
CHUNK = 16 << 20
NOTES = ("README.txt", "CHANGED-FILES.txt", "REMOVED-FILES.txt")


def pad16(n):
    return (n + 15) & ~15


# ---------------------------------------------------------------- reading

class Pkg:
    """A .nup's table of contents.

    Layout: a 0x80-byte header (magic, TOC offset, TOC size and its SHA-256), the TOC (titles, dirs, files, child
    lists, name pool), file data, then one META blob per title. A title points at its root dir and that root's exefs
    and romfs dirs; a file record holds size, offset, stored size, the content's SHA-256 and a codec (1 = zstd)."""

    def __init__(self, path):
        self.path = Path(path)
        with open(self.path, "rb") as f:
            head = f.read(0x80)
            if head[:4] != MAGIC:
                raise ValueError("not a NUP package")
            toc = struct.unpack_from("<I", head, 8)[0]
            f.seek(toc)
            th = f.read(0x30)
            if th[:4] != b"TOC\x01":
                raise ValueError("no table of contents")
            nt = struct.unpack_from("<I", th, 4)[0]
            self.nd, nf, self.pool, pool_size = struct.unpack_from("<QQQQ", th, 8)
            f.seek(toc)
            self.t = f.read(self.pool + pool_size)
        self.titles = []
        for i in range(nt):
            tid, root, ex, ro, ver = struct.unpack_from("<QIIII", self.t, 0x30 + i * 0x40)
            boff, bsize = struct.unpack_from("<QQ", self.t, 0x30 + i * 0x40 + 0x20)
            self.titles.append({"tid": tid, "root": root, "version": ver, "number": i, "pkg": self,
                                "blob": (self.path, boff, bsize) if bsize else None})
        self.titles.sort(key=lambda x: (x["version"], x["number"]))
        self.dirs = 0x30 + nt * 0x40
        self.files = self.dirs + self.nd * 24
        self.children = self.files + nf * 80

    def _name(self, rec):
        off, n = struct.unpack_from("<II", self.t, rec)
        return self.t[self.pool + off: self.pool + off + n].decode("utf-8")

    def tree(self, title) -> dict:
        """{path: (package, size, offset, stored, sha256, codec)} under the title's root, tools' extras left out."""
        out, stack = {}, [(title["root"], "")] if title["root"] < self.nd else []
        while stack:
            d, prefix = stack.pop()
            _, _, first, count = struct.unpack_from("<4I", self.t, self.dirs + d * 24)
            for k in range(first, first + count):
                c = struct.unpack_from("<I", self.t, self.children + k * 4)[0]
                if c < self.nd:
                    stack.append((c, prefix + self._name(self.dirs + c * 24) + "/"))
                    continue
                rec = self.files + (c - self.nd) * 80
                size, off, stored = struct.unpack_from("<QQQ", self.t, rec + 8)
                out[prefix + self._name(rec)] = (self.path, size, off, stored, self.t[rec + 0x20: rec + 0x40],
                                                 self.t[rec + 0x40])
        return {p: e for p, e in out.items() if not p.startswith("mkwdelta/")}


_handles = {}


def read_stored(src) -> bytes:
    if src[0] == "text":
        return src[1]
    path, _, off, stored = src[:4]
    f = _handles.get(path) or _handles.setdefault(path, open(path, "rb"))
    f.seek(off)
    return f.read(stored)


def close(path):
    f = _handles.pop(path, None)
    if f:
        f.close()


def decompress(data: bytes) -> bytes:
    try:
        from compression import zstd
    except ImportError:
        raise SystemExit("this package stores files zstd-compressed: reading them needs Python 3.14 or newer")
    return zstd.decompress(data, options={zstd.DecompressionParameter.window_log_max: 31})


def read_data(src) -> bytes:
    """A file's contents (decompressed when the package stores it zstd)."""
    data = read_stored(src)
    return decompress(data) if src[0] != "text" and src[5] == 1 else data


def read_text(src):
    """A small file's text, or None when it is stored zstd and this Python has no zstd (3.14+ has)."""
    try:
        return read_data(src).decode("utf-8", "replace")
    except SystemExit:
        return None


def layered(titles, drop_removed=False):
    """(exefs, romfs) as a reader sees the titles stacked: each romfs path from the newest title that has it, the
    newest exefs whole. drop_removed also leaves out what an update's REMOVED-FILES.txt lists."""
    titles = sorted(titles, key=lambda t: t["version"])
    exefs, romfs = {}, {}
    base_notes = titles[0]["pkg"].tree(titles[0]) if titles and titles[0]["version"] == 0 else {}
    for t in titles:
        tree = t["pkg"].tree(t)
        if drop_removed and t["version"] != 0:
            for p in removed_by(t, tree, base_notes):
                romfs.pop(p, None)
        ex = {p[6:]: e for p, e in tree.items() if p.startswith("exefs/")}
        romfs.update({p[6:]: e for p, e in tree.items() if p.startswith("romfs/")})
        exefs = ex or exefs
    return exefs, romfs


def removed_by(t, tree, base_notes) -> list:
    """The romfs paths update t removes: its own REMOVED-FILES.txt, or the base root's when the base README names it
    (some dumps keep their update's notes there)."""
    if "REMOVED-FILES.txt" in tree:
        return read_data(tree["REMOVED-FILES.txt"]).decode("utf-8").splitlines()
    if "REMOVED-FILES.txt" in base_notes and "README.txt" in base_notes:
        m = re.search(r"update v(\d+)", read_data(base_notes["README.txt"]).decode("utf-8", "replace"))
        if m and int(m.group(1)) == t["version"]:
            return read_data(base_notes["REMOVED-FILES.txt"]).decode("utf-8").splitlines()
    return []


# ---------------------------------------------------------------- writing

def write_package(dst: Path, titles: list) -> Path:
    """titles: [{"tid", "version", "files": {path: src}, "blob"}] in order. Each title's root and its subdirs are
    numbered depth first, a dir's children sorted by name (dirs and files mixed), files in that order, as dumps are.
    Data is copied as stored; files with the same content (SHA-256, sizes, codec) share one copy, as dumps do.
    check_and_keep() compares every file's bytes afterwards, so a shared copy that differed would be caught.
    Returns the written .part file."""
    dirs, files, children, pool, names, roots = [], [], [], bytearray(), {}, []

    def pname(s):
        if s not in names:
            b = s.encode("utf-8")
            names[s] = (len(pool), len(b))
            pool.extend(b)
        return names[s]

    for t in titles:
        tree = {}
        for p in t["files"]:
            node = tree
            *ds, leaf = p.split("/")
            for d in ds:
                node = node.setdefault(d, {})
            node[leaf] = p

        def number(name, node):
            me = len(dirs)
            dirs.append(None)
            kids = []
            for n in sorted(node, key=lambda s: s.encode("utf-8")):
                if isinstance(node[n], dict):
                    kids.append(("d", number(n, node[n])))
                else:
                    files.append((n, t["files"][node[n]]))
                    kids.append(("f", len(files) - 1))
            dirs[me] = (name, kids)
            return me

        root = number("", tree)
        top = {dirs[i][0]: i for k, i in dirs[root][1] if k == "d"}
        roots.append((root, top.get("exefs"), top.get("romfs")))

    nd, nf, nt = len(dirs), len(files), len(titles)
    dir_recs = []
    for name, kids in dirs:
        off, n = pname(name)
        dir_recs.append(struct.pack("<4I8x", off, n, len(children), len(kids)))
        children += [i if k == "d" else nd + i for k, i in kids]
    file_names = [pname(n) for n, _ in files]
    pool_off = 0x30 + nt * 0x40 + nd * 24 + nf * 80 + len(children) * 4
    toc_size = pad16(pool_off + len(pool))

    at, placed, file_recs, plan = 0x80 + toc_size, {}, [], []
    for (noff, n), (_, src) in zip(file_names, files):
        if src[0] == "text":
            size = stored = len(src[1])
            h, codec, key = hashlib.sha256(src[1]).digest(), 0, None
        else:
            _, size, _, stored, h, codec = src
            key = (h, size, stored, codec)  # same content, stored the same way: written once, across inputs too
        if key in placed:
            off = placed[key]
        else:
            off = at
            plan.append((at, src))
            if key:
                placed[key] = at
            at = pad16(at + stored)
        file_recs.append(struct.pack("<IIQQQ", noff, n, size, off, stored) + h + bytes([codec]) + bytes(15))
    end, title_recs = at, []
    for i, (t, (root, ex, ro)) in enumerate(zip(titles, roots)):
        bsize = t["blob"][2] if t["blob"] else 0
        title_recs.append(struct.pack("<QIIIIIIQQ", t["tid"], root, nd if ex is None else ex, nd if ro is None else ro,
                                      t["version"], i, 0, end if bsize else 0, bsize).ljust(0x40, b"\0"))
        end += bsize

    toc = ((b"TOC\x01" + struct.pack("<IQQQQ", nt, nd, nf, pool_off, len(pool))).ljust(0x30, b"\0") +
           b"".join(title_recs) + b"".join(dir_recs) + b"".join(file_recs) +
           struct.pack(f"<{len(children)}I", *children) + bytes(pool)).ljust(toc_size, b"\0")
    hdr = bytearray(0x80)
    hdr[0:12] = MAGIC + struct.pack("<II", 0x10080, 0x80)
    struct.pack_into("<Q", hdr, 0x10, toc_size)
    hdr[0x18:0x38] = hashlib.sha256(toc).digest()
    struct.pack_into("<QQQ", hdr, 0x38, 0x80 + toc_size, end, nt)

    part = dst.with_name(dst.name + ".part")
    with open(part, "wb") as o:
        o.write(hdr + toc)
        for n, (off, src) in enumerate(plan):
            o.write(bytes(off - o.tell()))
            if src[0] == "text":
                o.write(src[1])
                continue
            f = _handles.get(src[0]) or _handles.setdefault(src[0], open(src[0], "rb"))
            f.seek(src[2])
            left = src[3]
            while left:
                buf = f.read(min(left, CHUNK))
                if not buf:
                    raise IOError(f"{src[0]}: short read")
                o.write(buf)
                left -= len(buf)
            if n % 2000 == 0:
                print(f"    {o.tell() / 2**30:6.2f} / {end / 2**30:.2f} GiB", end="\r", file=sys.stderr)
        o.write(bytes(at - o.tell()))
        for t in titles:
            if t["blob"]:
                path, boff, bsize = t["blob"]
                o.write(read_stored((path, 0, boff, bsize)))
    print(" " * 40, end="\r", file=sys.stderr)
    return part


def check_and_keep(part: Path, dst: Path, titles: list):
    """Read the written package back: every title must hold the same files, records, bytes and META blob."""
    print("    checking...")
    got = Pkg(part)
    for want, g in zip(titles, got.titles):
        have = got.tree(g)
        if set(have) != set(want["files"]):
            raise SystemExit(f"v{want['version']}: file list differs; kept {part.name} for a look")
        for p, src in sorted(have.items(), key=lambda x: x[1][2]):
            if read_stored(src) != read_stored(want["files"][p]):
                raise SystemExit(f"v{want['version']}: {p} differs; kept {part.name} for a look")
        if want["blob"] and read_stored((part, 0, g["blob"][1], g["blob"][2])) != \
                read_stored((want["blob"][0], 0, want["blob"][1], want["blob"][2])):
            raise SystemExit(f"v{want['version']}: META blob differs; kept {part.name} for a look")
    close(part)
    part.replace(dst)
    print(f"    ok: {dst.name} ({dst.stat().st_size / 2**30:.2f} GiB)")


# ---------------------------------------------------------------- the commands

def load(folder: Path):
    """{game id: [title, ...] oldest first} of every .nup in folder (or the one file). A base game and its updates
    share the id but for the low 12 bits; DLC is another id, so it groups on its own."""
    paths = [folder] if folder.is_file() else sorted(folder.glob("*.nup"))
    games = {}
    for p in paths:
        try:
            pkg = Pkg(p)
        except (ValueError, OSError) as e:
            print(f"skipping {p.name}: {e}")
            continue
        for t in pkg.titles:
            games.setdefault(t["tid"] & ~0xFFF, []).append(t)
    for ts in games.values():
        ts.sort(key=lambda t: t["version"])
    return games


def game_name(titles) -> str:
    """The file name's part before its first ' [', from the base title's file when there is one."""
    return re.split(r"\s*\[", titles[0]["pkg"].path.stem, maxsplit=1)[0].strip() or f"{titles[0]['tid']:016X}"


def label(v):
    return "base" if v == 0 else "update"


def scan(games):
    if not games:
        print("no .nup packages found")
    for gid, ts in games.items():
        print(f"\n{game_name(ts)}  [{gid:016X}]")
        for t in ts:
            files = t["pkg"].tree(t)
            gib = sum(e[3] for e in files.values() if e[0] != "text") / 2**30
            print(f"  v{t['version']:<8} {label(t['version']):6} {len(files):>7} files {gib:7.2f} GiB  "
                  f"in {t['pkg'].path.name}" + (f" (title {t['number'] + 1} of {len(t['pkg'].titles)})"
                                                if len(t["pkg"].titles) > 1 else ""))
        dup = sorted({t["version"] for t in ts if [x["version"] for x in ts].count(t["version"]) > 1})
        if dup:
            print(f"  ! version(s) {dup} appear in more than one file: merge takes the first file's")


def merge(games, out: Path):
    for gid, ts in games.items():
        seen, use = set(), []
        for t in ts:
            if t["version"] not in seen:
                seen.add(t["version"])
                use.append(t)
        if len(use) < 2:
            print(f"\n{game_name(ts)}: only one title, nothing to merge")
            continue
        if use[0]["version"] != 0:
            print(f"\n{game_name(ts)}: note, no base game (v0) found; merging the updates alone")
        dst = out / f"{game_name(ts)} [{gid:016X}][v{use[-1]['version']}].nup"
        if dst.exists() or any(t["pkg"].path.resolve() == dst.resolve() for t in use):
            print(f"\n{dst.name} already exists, skipping")
            continue
        print(f"\nmerging {' + '.join('v%d' % t['version'] for t in use)} -> {dst.name}")
        titles = [{"tid": t["tid"], "version": t["version"], "files": t["pkg"].tree(t), "blob": t["blob"]}
                  for t in use]
        check_and_keep(write_package(dst, titles), dst, titles)


def split(games, out: Path):
    for gid, ts in games.items():
        for pkg in {id(t["pkg"]): t["pkg"] for t in ts if len(t["pkg"].titles) > 1}.values():
            print(f"\nsplitting {pkg.path.name}")
            trees = {t["version"]: pkg.tree(t) for t in pkg.titles}
            # some dumps keep their update's notes in the base root; they belong to the update they name
            base = trees.get(0, {})
            if "README.txt" in base:
                text = read_text(base["README.txt"]) or ""
                m = re.search(r"update v(\d+)", text)
                v = int(m.group(1)) if m else None
                if v in trees and v != 0 and not any(n in trees[v] for n in NOTES):
                    for n in NOTES:
                        if n in base:
                            trees[v][n] = base.pop(n)
                    print(f"  the base root's notes describe v{v}: they go with it")
            for t in pkg.titles:
                v = t["version"]
                cid = (t["tid"] & ~0xFFF) | (0 if v == 0 else 0x800)
                dst = out / f"{game_name(ts)} [{cid:016X}][v{v}].nup"
                if dst.exists():
                    print(f"  {dst.name} already exists, skipping")
                    continue
                print(f"  v{v} -> {dst.name}")
                titles = [{"tid": t["tid"], "version": v, "files": trees[v], "blob": t["blob"]}]
                check_and_keep(write_package(dst, titles), dst, titles)
        if all(len(t["pkg"].titles) == 1 for t in ts):
            print(f"\n{game_name(ts)}: every title is already in its own file")


def diff(old_src: Path, new_path: Path, out: Path, version=None, frm=None, to=None):
    """An update-only .nup holding what NEW (a full dump of a newer version) changes against OLD's titles."""
    new = Pkg(new_path)
    newest = new.titles[-1]
    gid = newest["tid"] & ~0xFFF
    if version is None:  # the dump's content meta: title id (u64), then version (u32)
        for t in new.titles:
            for p, e in t["pkg"].tree(t).items():
                if p.startswith("meta/") and p.endswith(".cnmt"):
                    version = struct.unpack_from("<I", read_data(e), 8)[0]
        if version is None:
            raise SystemExit("NEW has no meta/*.cnmt to read its version from: give --version")
    old, seen = [], set()
    for t in load(old_src).get(gid, []):
        if t["version"] < version and t["version"] not in seen:
            seen.add(t["version"])
            old.append(t)
    if not old:
        raise SystemExit(f"no titles of game {gid:016X} older than v{version} in {old_src}")
    o_ex, o_ro = layered(old)
    n_ex, n_ro = layered(new.titles)
    if not n_ex:
        raise SystemExit("NEW has no exefs")
    changed = sorted((p for p, e in n_ro.items() if p not in o_ro or o_ro[p][1:2] + o_ro[p][4:5] != e[1:2] + e[4:5]),
                     key=lambda s: s.encode())
    removed = sorted((p for p in o_ro if p not in n_ro), key=lambda s: s.encode())
    frm = frm or f"v{old[-1]['version']}"
    to = to or f"v{version}"
    print(f"{frm} -> {to}: {len(changed)} romfs files added or changed, {len(removed)} removed, "
          f"exefs {len(n_ex)} files (an update carries the exefs whole)")
    nl = "\r\n"
    readme = nl.join([
        f"{game_name([newest])} {frm} -> {to} (update v{version}): only what changed.",
        "",
        f"Built by nupmngr, comparing (SHA-256) every romfs file of {frm} against {to} ({new_path.name}).",
        "",
        f"  romfs\\              {len(changed)} files that {to} added or changed",
        f"  exefs\\              the whole {to} exefs ({', '.join(sorted(n_ex))})",
        "  CHANGED-FILES.txt   those romfs paths",
        f"  REMOVED-FILES.txt   {len(removed)} romfs paths that {frm} has and {to} does not",
        "",
        f"To turn a copy of {frm} into {to}:",
        f"  1. Copy exefs\\ and romfs\\ over the {frm} folder, replacing files.",
        "  2. Delete the files listed in REMOVED-FILES.txt (paths relative to romfs\\).",
        f"  The result is the same {len(n_ro)}-file romfs as {to}.",
        "",
    ]).encode("utf-8")
    files = {"README.txt": ("text", readme),
             "CHANGED-FILES.txt": ("text", "".join(p + nl for p in changed).encode("utf-8")),
             "REMOVED-FILES.txt": ("text", "".join(p + nl for p in removed).encode("utf-8"))}
    files.update({"exefs/" + p: e for p, e in n_ex.items()})
    files.update({"romfs/" + p: n_ro[p] for p in changed})
    dst = out / f"{game_name([newest])} [{gid | 0x800:016X}][v{version}].nup"
    if dst.exists():
        raise SystemExit(f"{dst.name} already exists")
    print(f"writing {dst.name}")
    titles = [{"tid": newest["tid"], "version": version, "files": files, "blob": newest["blob"]}]
    check_and_keep(write_package(dst, titles), dst, titles)


def extract(path: Path, out: Path, version=None, full=False):
    """One title's files as stored in it, or (full) the whole game at that version, into out as plain files."""
    pkg = Pkg(path)
    pick = pkg.titles[-1] if version is None else next((t for t in pkg.titles if t["version"] == version), None)
    if pick is None:
        raise SystemExit(f"no v{version} in {path.name}; titles: {', '.join('v%d' % t['version'] for t in pkg.titles)}")
    if full:
        exefs, romfs = layered([t for t in pkg.titles if t["version"] <= pick["version"]], drop_removed=True)
        files = {"exefs/" + p: e for p, e in exefs.items()}
        files.update({"romfs/" + p: e for p, e in romfs.items()})
        what = f"the whole game at v{pick['version']}: {len(exefs)} exefs, {len(romfs)} romfs files"
    else:
        files = pkg.tree(pick)
        what = f"title v{pick['version']}: {len(files)} files"
    print(f"extracting {what} -> {out}")
    for n, (rel, e) in enumerate(sorted(files.items()), 1):
        dst = out / rel
        if dst.is_file() and dst.stat().st_size == e[1]:
            continue  # done by an earlier run
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.name + ".part")
        with open(tmp, "wb") as o:
            if e[5] == 1:
                o.write(read_data(e))
            else:
                f = _handles.get(e[0]) or _handles.setdefault(e[0], open(e[0], "rb"))
                f.seek(e[2])
                left = e[3]
                while left:
                    buf = f.read(min(left, CHUNK))
                    if not buf:
                        raise SystemExit(f"{rel}: short read")
                    o.write(buf)
                    left -= len(buf)
        if tmp.stat().st_size != e[1]:
            raise SystemExit(f"{rel}: {tmp.stat().st_size} bytes, the package says {e[1]}")
        tmp.replace(dst)
        if n % 1000 == 0:
            print(f"    {n}/{len(files)}", end="\r", file=sys.stderr)
    print(f"    done: {len(files)} files")


def version_arg(s):
    return int(s.lower().lstrip("v"))


def main():
    argv = sys.argv[1:]
    if argv and argv[0] not in ("scan", "merge", "split", "diff", "extract") and not argv[0].startswith("-"):
        argv = ["ask"] + argv
    ap = argparse.ArgumentParser(prog="nupmngr", description=__doc__.splitlines()[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="\n".join(__doc__.splitlines()[1:]))
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("ask", "scan", "merge", "split"):
        p = sub.add_parser(c)
        p.add_argument("folder", type=Path)
        p.add_argument("-o", "--out", type=Path, help="where to write (default: FOLDER)")
    p = sub.add_parser("diff")
    p.add_argument("old", type=Path, help="the older version: a .nup or a folder of them")
    p.add_argument("new", type=Path, help="a full dump of the newer version")
    p.add_argument("-o", "--out", type=Path, help="where to write (default: NEW's folder)")
    p.add_argument("--version", type=version_arg, help="the update's version (default: read from NEW)")
    p.add_argument("--from", dest="frm", help="the older version's name for README.txt, e.g. 1.8.0")
    p.add_argument("--to", help="the newer version's name for README.txt, e.g. 1.9.0")
    p = sub.add_parser("extract")
    p.add_argument("nup", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--version", type=version_arg, help="which title (default: the newest)")
    p.add_argument("--full", action="store_true", help="the whole game at that version instead of the title alone")
    a = ap.parse_args(argv)

    if a.cmd == "diff":
        for p in (a.old, a.new):
            if not p.exists():
                sys.exit(f"{p}: not found")
        out = a.out or a.new.parent
        out.mkdir(parents=True, exist_ok=True)
        return diff(a.old, a.new, out, a.version, a.frm, a.to)
    if a.cmd == "extract":
        if not a.nup.is_file():
            sys.exit(f"{a.nup}: not found")
        return extract(a.nup, a.out, a.version, a.full)

    if not a.folder.exists():
        sys.exit(f"{a.folder}: not found")
    out = a.out or (a.folder.parent if a.folder.is_file() else a.folder)
    out.mkdir(parents=True, exist_ok=True)
    games = load(a.folder)
    cmd = a.cmd
    if cmd in ("scan", "ask"):
        scan(games)
    if cmd == "ask" and games:
        choice = input("\n[m]erge, [s]plit or [q]uit? ").strip().lower()[:1]
        cmd = {"m": "merge", "s": "split"}.get(choice)
    if cmd == "merge":
        merge(games, out)
    elif cmd == "split":
        split(games, out)


if __name__ == "__main__":
    main()
