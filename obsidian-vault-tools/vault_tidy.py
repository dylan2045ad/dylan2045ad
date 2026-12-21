#!/usr/bin/env python3
"""vault_tidy: audit and clean an Obsidian vault so it syncs cleanly.

Dry run by default. Nothing changes until you pass --apply.
Every change is logged so `--undo` puts it back.

    python3 vault_tidy.py ~/Documents/"Dylan Brain"            # report only
    python3 vault_tidy.py ~/Documents/"Dylan Brain" --apply    # fix
    python3 vault_tidy.py ~/Documents/"Dylan Brain" --undo     # revert last apply

What it fixes (only when safe):
  * root notes that are byte-identical copies of a note elsewhere -> .trash/
  * sync conflict copies identical to their original              -> .trash/
  * empty notes nobody links to                                   -> .trash/
  * "Untitled N" notes -> renamed from their title/first line (links updated)
  * file names that break sync on Windows/iOS/Android or break Obsidian
    links (: * ? " < > | # ^ [ ] trailing dot/space) -> renamed (links updated)
  * markdown links/embeds whose target moved -> repointed
  * path-style [[Folder/Note]] links whose target moved -> [[Note]]

What it only reports: notes with the same name in different folders,
case-only name clashes, unresolved conflicts, git conflict markers,
unresolved links (top targets), orphan attachments, oversized files.

Standard library only. Reads every file once.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import quote, unquote

SKIP_DIRS = {".obsidian", ".git", ".trash", ".vault_tidy", "node_modules"}
REPORT_NAME = "_vault_health.md"
STATE_DIR = ".vault_tidy"
NOTE_EXT = ".md"
BIG_FILE = 5 * 1024 * 1024  # Obsidian Sync Standard per-file limit

FENCE_RE = re.compile(r"^(```|~~~).*?^\1[^\n]*$", re.M | re.S)
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
WIKI_RE = re.compile(r"(!?)\[\[([^\]\|#\^\n]*)((?:#|\^)[^\]\|\n]*)?(\|[^\]\n]*)?\]\]")
MD_RE = re.compile(r"(!?)\[([^\]\n]*)\]\((<[^>\n]+>|[^)\s]+)((?:\s+\"[^\"]*\")?)\)")
ATTACH_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,5}$")
FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)
TITLE_RE = re.compile(r"^title:\s*[\"']?(.+?)[\"']?\s*$", re.M)
UNTITLED_RE = re.compile(r"^Untitled(?: \d+)?$")
CONFLICT_RE = re.compile(
    r"^(?P<base>.+?)(?:\.sync-conflict-\d{8}-\d{6}-\w+"  # Syncthing
    r"| \([^)]*conflicted copy[^)]*\)"                     # Dropbox
    r"| \(Conflicted copy[^)]*\)"                          # generic
    r"| \d)$"                                              # iCloud "Note 2"
)
BAD_CHARS_RE = re.compile(r'[\\:*?"<>|#^\[\]]')
GIT_MARKER_RE = re.compile(r"^(<{7}|>{7}) ", re.M)
EXTERNAL_RE = re.compile(r"^[a-z][a-z0-9+.-]*:", re.I)


# ---------------------------------------------------------------- scanning

class Vault:
    def __init__(self, root: Path):
        self.root = root
        self.files: list[str] = []            # vault-relative posix paths
        self.text: dict[str, str] = {}         # note path -> content
        self.by_name: dict[str, list[str]] = defaultdict(list)  # lower key -> paths
        self.links: list[dict] = []            # every link occurrence
        self.inbound: Counter = Counter()      # path -> resolved inbound links
        self.unresolved: Counter = Counter()   # target text -> count
        self.config = self._read_config()

    def _read_config(self) -> dict:
        try:
            return json.loads((self.root / ".obsidian" / "app.json").read_text("utf-8"))
        except (OSError, ValueError):
            return {}

    def scan(self) -> "Vault":
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            rel_dir = Path(dirpath).relative_to(self.root)
            for fn in filenames:
                rel = (rel_dir / fn).as_posix()
                if rel == REPORT_NAME:
                    continue
                self.files.append(rel)
                self.by_name[name_key(rel)].append(rel)
                if fn.lower().endswith(NOTE_EXT):
                    try:
                        self.text[rel] = (self.root / rel).read_text("utf-8")
                    except UnicodeDecodeError:
                        self.text[rel] = (self.root / rel).read_text("utf-8", "replace")
        self.files.sort()
        self.file_set = set(self.files)
        self.file_lower = {f.lower(): f for f in self.files}
        for path, body in self.text.items():
            self._parse_links(path, body)
        return self

    def resolve_wiki(self, target: str) -> str | None:
        t = target.strip().replace("\\", "/")
        if not t:
            return None
        cand = with_ext(t)
        if cand == t and not t.lower().endswith(NOTE_EXT):
            hit = self.resolve_wiki_exact(t)
            return hit or self.resolve_wiki_exact(t + NOTE_EXT)  # "v2.0" may be a note
        return self.resolve_wiki_exact(cand)

    def resolve_wiki_exact(self, cand: str) -> str | None:
        t = cand
        if "/" in t:
            hit = self.file_lower.get(cand.lower().lstrip("/"))
            if hit:
                return hit
            suffix = "/" + cand.lower().lstrip("/")
            hits = [f for f in self.by_name.get(name_key(cand), [])
                    if ("/" + f.lower()).endswith(suffix)]
            return hits[0] if len(hits) == 1 else None
        hits = self.by_name.get(name_key(cand), [])
        if not hits:
            return None
        # Obsidian prefers the shortest path when names collide.
        return min(hits, key=lambda p: (p.count("/"), p))

    def resolve_md(self, note: str, target: str) -> str | None:
        t = unquote(target.split("#", 1)[0])
        if not t:
            return None
        base = Path(note).parent
        for c in ((base / t).as_posix(), t.lstrip("/")):
            norm = os.path.normpath(c).replace("\\", "/")
            hit = self.file_lower.get(norm.lower())
            if hit:
                return hit
        return None

    def _parse_links(self, path: str, body: str) -> None:
        for start, seg in code_free_segments(body):
            for m in WIKI_RE.finditer(seg):
                target = m.group(2)
                if not target.strip():
                    continue  # [[#heading]] self link
                hit = self.resolve_wiki(target)
                self.links.append(dict(note=path, kind="wiki", start=start + m.start(),
                                       end=start + m.end(), m=m.groups(), target=target, hit=hit))
                self._count(hit, target)
            for m in MD_RE.finditer(seg):
                target = bare(m.group(3))
                if EXTERNAL_RE.match(target) or target.startswith("#"):
                    continue
                hit = self.resolve_md(path, target)
                self.links.append(dict(note=path, kind="md", start=start + m.start(),
                                       end=start + m.end(), m=m.groups(), target=target, hit=hit))
                self._count(hit, unquote(target))

    def _count(self, hit, target):
        if hit:
            self.inbound[hit] += 1
        else:
            self.unresolved[target.strip()] += 1


def with_ext(t: str) -> str:
    """[[Note]] means Note.md; [[pic.png]] means pic.png."""
    return t if ATTACH_EXT_RE.search(t) and not t.lower().endswith(NOTE_EXT) or \
        t.lower().endswith(NOTE_EXT) else t + NOTE_EXT


def bare(target: str) -> str:
    return target[1:-1] if target.startswith("<") and target.endswith(">") else target


def name_key(rel: str) -> str:
    """Obsidian matches links on file name, case-insensitive, .md optional."""
    name = Path(rel).name.lower()
    return name[:-3] if name.endswith(NOTE_EXT) else name


def code_free_segments(body: str):
    """Yield (offset, text) for parts of body outside code blocks/spans."""
    spans = [(m.start(), m.end()) for m in FENCE_RE.finditer(body)]
    pos = 0
    for s, e in spans + [(len(body), len(body))]:
        chunk = body[pos:s]
        cpos = 0
        for m in INLINE_CODE_RE.finditer(chunk):
            yield pos + cpos, chunk[cpos:m.start()]
            cpos = m.end()
        yield pos + cpos, chunk[cpos:]
        pos = e


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def strip_frontmatter(body: str) -> str:
    m = FRONTMATTER_RE.match(body)
    return body[m.end():] if m else body


def safe_stem(stem: str) -> str:
    s = BAD_CHARS_RE.sub("-", stem)
    s = re.sub(r"\s+", " ", s).strip().rstrip(". ")
    s = re.sub(r"-{2,}", "-", s)
    while len(s.encode("utf-8")) > 120:
        s = s[:-1]
    return s.rstrip(". ") or "Note"


# ---------------------------------------------------------------- planning

class Plan:
    def __init__(self, vault: Vault):
        self.v = vault
        self.trash: dict[str, str] = {}      # path -> reason
        self.rename: dict[str, str] = {}     # old -> new
        self.edits: dict[str, list] = defaultdict(list)  # note -> [(start,end,new)]
        self.report: dict[str, list] = defaultdict(list)
        self.taken = {f.lower() for f in vault.files}
        self.twin: dict[str, str] = {}       # trashed duplicate -> kept copy

    def build(self) -> "Plan":
        self._broken_links()
        self._duplicates_and_conflicts()
        self._empty_notes()
        self._untitled_and_bad_names()
        self._rename_links()
        self._reports()
        return self

    # identical root copies + sync conflict copies
    def _duplicates_and_conflicts(self):
        v = self.v
        hashes: dict[str, str] = {}

        def h(p):
            if p not in hashes:
                hashes[p] = sha(v.root / p)
            return hashes[p]

        for key, paths in v.by_name.items():
            if len(paths) < 2:
                continue
            roots = [p for p in paths if "/" not in p]
            others = [p for p in paths if "/" in p]
            for r in roots:
                twin = next((o for o in others if h(o) == h(r)), None)
                if twin:
                    self.trash[r] = f"identical copy of `{twin}`"
                    self.twin[r] = twin
                else:
                    self.report["Same name, different content (rename one by hand)"].append(
                        f"`{r}` vs " + ", ".join(f"`{o}`" for o in others))
        for f in v.files:
            p = Path(f)
            m = CONFLICT_RE.match(p.stem)
            if not m or f in self.trash:
                continue
            orig = (p.parent / (m.group("base") + p.suffix)).as_posix()
            if orig not in v.file_set:
                continue
            if h(orig) == h(f):
                self.trash[f] = f"identical sync copy of `{orig}`"
                self.twin[f] = orig
            elif not re.search(r" \d$", p.stem):  # don't flag "Note 2" that differs
                self.report["Sync conflicts to merge by hand"].append(f"`{f}` vs `{orig}`")

    def _empty_notes(self):
        for path, body in self.v.text.items():
            if path in self.trash or self.v.inbound[path]:
                continue
            if not strip_frontmatter(body).strip():
                self.trash[path] = "empty, no links point to it"

    def _claim(self, old: str, stem: str) -> str | None:
        p = Path(old)
        for i in range(0, 50):
            name = f"{stem}{'' if i == 0 else f' {i + 1}'}{p.suffix}"
            new = (p.parent / name).as_posix()
            if new.lower() == old.lower() and new != old:
                pass  # case-only rename is fine
            elif new.lower() in self.taken:
                continue
            self.taken.add(new.lower())
            return new
        return None

    def _untitled_and_bad_names(self):
        for f in self.v.files:
            if f in self.trash:
                continue
            p = Path(f)
            stem = p.stem
            new_stem = None
            if f in self.v.text and UNTITLED_RE.match(stem):
                body = self.v.text[f]
                fm = FRONTMATTER_RE.match(body)
                t = TITLE_RE.search(fm.group(1)) if fm else None
                if t:
                    new_stem = t.group(1)
                else:
                    first = next((ln for ln in strip_frontmatter(body).splitlines() if ln.strip()), "")
                    new_stem = re.sub(r"^[#>\-*\s]+", "", first)[:80]
                new_stem = safe_stem(new_stem) if new_stem else None
            elif BAD_CHARS_RE.search(stem) or stem != stem.rstrip(". "):
                new_stem = safe_stem(stem)
            if new_stem and new_stem != stem:
                new = self._claim(f, new_stem)
                if new:
                    self.rename[f] = new

    def _broken_links(self):
        v = self.v
        for ln in v.links:
            if ln["hit"]:
                continue
            target = ln["target"]
            if ln["kind"] == "md":
                name = Path(unquote(target.split("#", 1)[0])).name
                hits = v.by_name.get(name_key(name), [])
                if len(hits) == 1:
                    ln["hit"] = hits[0]
                    v.inbound[hits[0]] += 1
                    bang, label, _, title = ln["m"]
                    anchor = "#" + target.split("#", 1)[1] if "#" in target else ""
                    self.edits[ln["note"]].append(
                        (ln["start"], ln["end"],
                         f"{bang}[{label}]({md_path(ln['note'], hits[0])}{anchor}{title})"))
            elif "/" in target:
                hits = v.by_name.get(name_key(with_ext(target.split("/")[-1])), [])
                if len(hits) == 1:
                    ln["hit"] = hits[0]
                    v.inbound[hits[0]] += 1
                    bang, _, sub, alias = ln["m"]
                    self.edits[ln["note"]].append(
                        (ln["start"], ln["end"],
                         f"{bang}[[{wiki_name(hits[0], v)}{sub or ''}{alias or ''}]]"))
        v.unresolved = Counter()
        for ln in v.links:
            if not ln["hit"]:
                v.unresolved[unquote(ln["target"]).strip()] += 1

    def _rename_links(self):
        """Point links at renamed files to the new name, and links at
        trashed duplicates to the copy that stays."""
        v = self.v
        for ln in v.links:
            new = self.rename.get(ln["hit"])
            if not new and ln["hit"] in self.twin:
                if ln["kind"] == "wiki" and "/" not in ln["target"]:
                    continue  # [[Name]] already falls through to the twin
                new = self.twin[ln["hit"]]
            if not new:
                continue
            # drop any edit already planned for this exact span
            self.edits[ln["note"]] = [e for e in self.edits[ln["note"]] if e[0] != ln["start"]]
            note_after = self.rename.get(ln["note"], ln["note"])
            if ln["kind"] == "wiki":
                bang, _, sub, alias = ln["m"]
                text = f"{bang}[[{wiki_name(new, v)}{sub or ''}{alias or ''}]]"
            else:
                bang, label, _, title = ln["m"]
                anchor = "#" + ln["target"].split("#", 1)[1] if "#" in ln["target"] else ""
                text = f"{bang}[{label}]({md_path(note_after, new)}{anchor}{title})"
            self.edits[ln["note"]].append((ln["start"], ln["end"], text))

    def _reports(self):
        v = self.v
        dirs_lower = defaultdict(list)
        for f in v.files:
            dirs_lower[f.lower()].append(f)
        for group in dirs_lower.values():
            if len(group) > 1:
                self.report["Case-only name clashes (break on Mac/Windows)"].append(
                    ", ".join(f"`{g}`" for g in group))
        for path, body in v.text.items():
            if GIT_MARKER_RE.search(body):
                self.report["Git conflict markers inside note"].append(f"`{path}`")
        referenced = set(v.inbound)
        for f in v.files:
            full = v.root / f
            if not f.lower().endswith(NOTE_EXT) and f not in referenced and not f.lower().endswith(
                    (".canvas", ".base", ".json", ".css", ".js")):
                self.report["Attachments nothing links to"].append(f"`{f}`")
            try:
                if full.stat().st_size > BIG_FILE:
                    self.report["Files over 5 MB (slow/blocked on Obsidian Sync Standard)"].append(
                        f"`{f}` ({full.stat().st_size // 1048576} MB)")
            except OSError:
                pass


def md_path(note: str, target: str) -> str:
    rel = os.path.relpath(target, Path(note).parent.as_posix() or ".").replace("\\", "/")
    return quote(rel, safe="/._-()'!,&+=@~;$") if " " not in rel and "%" not in rel \
        else rel.replace("%", "%25").replace(" ", "%20")


def wiki_name(path: str, v: Vault) -> str:
    """Shortest link text that still points at path."""
    name = Path(path).stem if path.lower().endswith(NOTE_EXT) else Path(path).name
    clash = [p for p in v.by_name.get(name_key(path), []) if p != path]
    if clash and v.resolve_wiki(name) != path:
        return path[:-3] if path.lower().endswith(NOTE_EXT) else path
    return name


# ---------------------------------------------------------------- applying

def apply(plan: Plan) -> Path:
    root = plan.v.root
    stamp = time.strftime("%Y%m%d-%H%M%S")
    state = root / STATE_DIR / stamp
    (state / "originals").mkdir(parents=True, exist_ok=True)
    log = {"stamp": stamp, "edited": [], "moved": []}

    for note, edits in plan.edits.items():
        if not edits:
            continue
        body = plan.v.text[note]
        backup = state / "originals" / note
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_text(body, "utf-8")
        for s, e, new in sorted(edits, key=lambda x: x[0], reverse=True):
            body = body[:s] + new + body[e:]
        (root / note).write_text(body, "utf-8")
        log["edited"].append(note)

    moves = [(src, f".trash/{src}") for src in plan.trash]
    moves += [(src, dst) for src, dst in plan.rename.items()]
    for src, dst in moves:
        d = root / dst
        if d.exists() and d.resolve() != (root / src).resolve():
            d = d.with_name(f"{d.stem} {stamp}{d.suffix}")
            dst = d.relative_to(root).as_posix()
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(root / src), str(d))
        log["moved"].append([src, dst])

    (state / "log.json").write_text(json.dumps(log, indent=1), "utf-8")
    return state


def undo(root: Path) -> str:
    base = root / STATE_DIR
    runs = sorted(p for p in base.glob("*/log.json")) if base.exists() else []
    if not runs:
        return "Nothing to undo."
    log_path = runs[-1]
    log = json.loads(log_path.read_text("utf-8"))
    for src, dst in reversed(log["moved"]):
        if (root / dst).exists():
            (root / src).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(root / dst), str(root / src))
    for note in log["edited"]:
        shutil.copyfile(log_path.parent / "originals" / note, root / note)
    log_path.rename(log_path.with_suffix(".undone"))
    return f"Undid run {log['stamp']}: {len(log['moved'])} moves, {len(log['edited'])} edits."


# ---------------------------------------------------------------- report

def write_report(plan: Plan, applied: bool) -> Path:
    v = plan.v
    notes = len(v.text)
    lines = [
        "# Vault health",
        "",
        f"Run: {time.strftime('%Y-%m-%d %H:%M')} · {'APPLIED' if applied else 'DRY RUN'}",
        "",
        f"- Notes: **{notes}** · other files: **{len(v.files) - notes}**",
        f"- Links: **{len(v.links)}** · unresolved: **{sum(v.unresolved.values())}** "
        f"({len(v.unresolved)} distinct targets)",
        f"- To trash: **{len(plan.trash)}** · to rename: **{len(plan.rename)}** · "
        f"notes with link fixes: **{sum(1 for e in plan.edits.values() if e)}**",
        "",
    ]

    def section(title, items, limit=200):
        if not items:
            return
        lines.append(f"## {title} ({len(items)})")
        lines.extend(f"- {i}" for i in items[:limit])
        if len(items) > limit:
            lines.append(f"- … {len(items) - limit} more")
        lines.append("")

    section("Moved to .trash", [f"`{k}`: {r}" for k, r in sorted(plan.trash.items())])
    section("Renamed", [f"`{k}` → `{n}`" for k, n in sorted(plan.rename.items())])
    section("Notes with repaired links", sorted(f"`{k}`" for k, e in plan.edits.items() if e))
    for title, items in plan.report.items():
        section(title, sorted(items))
    top = [f"`{t}` ×{c}" for t, c in v.unresolved.most_common(50)]
    section("Top unresolved link targets (create the note or fix the link)", top)
    out = v.root / REPORT_NAME
    out.write_text("\n".join(lines), "utf-8")
    return out


# ---------------------------------------------------------------- cli

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("vault", type=Path)
    ap.add_argument("--apply", action="store_true", help="make the changes (default: dry run)")
    ap.add_argument("--undo", action="store_true", help="revert the most recent --apply")
    a = ap.parse_args(argv)
    root = a.vault.expanduser().resolve()
    if not root.is_dir():
        print(f"Not a folder: {root}", file=sys.stderr)
        return 2
    if a.undo:
        print(undo(root))
        return 0
    if not (root / ".obsidian").is_dir():
        print(f"Warning: no .obsidian folder in {root}. Is this the vault root?", file=sys.stderr)

    t0 = time.time()
    plan = Plan(Vault(root).scan()).build()
    state = apply(plan) if a.apply else None
    report = write_report(plan, bool(state))
    v = plan.v
    print(f"Scanned {len(v.text)} notes, {len(v.files)} files, {len(v.links)} links in {time.time() - t0:.1f}s")
    print(f"Trash: {len(plan.trash)} · Rename: {len(plan.rename)} · "
          f"Link fixes in: {sum(1 for e in plan.edits.values() if e)} notes")
    print(f"Unresolved links: {sum(v.unresolved.values())}")
    for title, items in plan.report.items():
        print(f"{title}: {len(items)}")
    print(f"Report: {report}")
    if state:
        print(f"APPLIED. Undo with: python3 {Path(__file__).name} \"{root}\" --undo")
    else:
        print("DRY RUN. Nothing changed. Add --apply to make these changes.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
