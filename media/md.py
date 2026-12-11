#!/usr/bin/env python3
"""Media handout pipeline: a multi-speaker recording without slides (podcast, video, panel talk)
-> manuscript -> offline HTML + A4 PDF in the lecture pipeline's form.

The lecture tool (lecture/hd.py) does the building, thread packing, text checks, render and PDF.
This tool imports it unchanged and adds what a slide-less, multi-speaker source needs: an ASR
transcript ingest (speaker turns), a speaker map, an ASR correction table, verified quotes and
collected images with provenance. Run it through the wrapper, which brings the Python packages:
    bash media/md.sh <command> <run-dir> [...]

Commands
    ingest <transcript.txt> <run>  turns of an ASR transcript ('<speaker label> MM:SS' + lines) -> <run>/source
    turns <run>                    the transcript with resolved speakers and ASR corrections -> <run>/work/turns.md
    images <run>                   check images/manifest.yaml, record sha256 and size, contact sheet and 5% grids
                                   -> <run>/work/images-N.png, <run>/work/grid/
    crop <run>                     cut the figures in doc/figures.yaml from <run>/images -> <run>/doc/fig/
    sheet <run>                    crops with their numbered boxes -> <run>/work/sheet-N.png
    build <run>                    doc/handout.md -> out/handout.src.html, with every lecture text check and the
                                   speaker, quote, ASR and image checks
    render <run>                   crop, sheet, build, then typeset -> out/handout.html, handout.pdf, pages/pNN.png
    check <run>                    all gates -> out/check.json
    metrics <html | run>           reading metrics (JSON)
    help                           this list
The manuscript format is in media/FORMAT.md; the procedure in media/WRITE.md; the writing in media/STYLE.md.
"""
from __future__ import annotations

import argparse
import datetime
import difflib
import hashlib
import html as html_mod
import importlib.util
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load_lecture():
    """The lecture tool: lecture/hd.py next to this folder (repository layout) or pipeline/hd.py
    (the lecture folder installed under the name the lecture documents use)."""
    for d in (HERE.parent / "lecture", HERE.parent / "pipeline"):
        p = d / "hd.py"
        if p.exists():
            spec = importlib.util.spec_from_file_location("hd", p)
            mod = importlib.util.module_from_spec(spec)
            sys.modules["hd"] = mod
            spec.loader.exec_module(mod)
            return mod
    raise SystemExit("the lecture pipeline is missing: put lecture/ (or pipeline/) next to media/")


hd = _load_lecture()
LECTURE_CSS = hd.CSS_FILE


class _Css:
    """The lecture stylesheet plus media.css (quotes, cast, image credits)."""
    def read_text(self, encoding="utf-8"):
        return LECTURE_CSS.read_text(encoding=encoding) + "\n\n" + (HERE / "media.css").read_text(encoding=encoding)


hd.CSS_FILE = _Css()
hd.BLOCKS = tuple(hd.BLOCKS) + ("quote",)

# ================================================================ ingest

TURN_RE = re.compile(r"^(?P<label>\S.{0,40}?)\s+(?P<t>\d{1,2}:\d\d(?::\d\d)?)\s*$")
DOMAIN_ONLY = re.compile(r"^[\w.-]+\.(?:com|net|org|io|ai|kr|co)$", re.I)
DURATION_RE = re.compile(r"(?:(\d+)\s*시간\s*)?(\d+)\s*분\s*(\d+)\s*초|\b(\d{1,2}):(\d\d):(\d\d)\b")


def hms(t: str) -> str:
    """'05:31' or '1:05:31' -> '00:05:31' / '01:05:31' (the lecture tool's time form)."""
    parts = [int(x) for x in t.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    h, m, s = parts
    return f"{h:02d}:{m:02d}:{s:02d}"


def short_time(t: str) -> str:
    """'00:05:31' -> '05:31'; '01:05:31' stays."""
    return t[3:] if t.startswith("00:") else t


def parse_transcript(text: str) -> tuple[str, list[dict], list[str], str | None]:
    """(title, turns, dropped header lines, duration). A turn starts at a line '<label> <time>'
    ('참석자 2 00:48', 'Speaker 1 1:02:03') and runs to the next one. The lines before the first turn
    other than the title are dropped: transcript apps put the uploader's account there."""
    lines = text.replace("\r\n", "\n").replace("﻿", "").split("\n")
    first = next((i for i, l in enumerate(lines) if TURN_RE.match(l.strip())), None)
    if first is None:
        raise SystemExit("no speaker turns found: a turn starts with a line '<speaker label> MM:SS'")
    head = [l.strip() for l in lines[:first] if l.strip()]
    title = head[0] if head else ""
    duration = None
    for l in head[1:]:
        m = DURATION_RE.search(l)
        if m:
            if m.group(2):
                duration = f"{int(m.group(1) or 0):02d}:{int(m.group(2)):02d}:{int(m.group(3)):02d}"
            else:
                duration = hms(m.group(0))
            break
    turns, cur = [], None
    for l in lines[first:]:
        s = l.strip()
        m = TURN_RE.match(s)
        if m:
            cur = {"label": m.group("label").strip(), "start": hms(m.group("t")), "lines": []}
            turns.append(cur)
        elif s and not DOMAIN_ONLY.match(s):
            cur["lines"].append(s)
    for k, t in enumerate(turns, 1):
        t["n"] = k
        t["text"] = " ".join(t.pop("lines"))
    return title, turns, head[1:], duration


def cmd_ingest(a) -> None:
    src = Path(a.src).resolve()
    run = Path(a.run)
    dst = run / "source"
    if (dst / "manifest.json").exists():
        raise SystemExit(f"{dst} already holds a source; a run ingests once")
    dst.mkdir(parents=True, exist_ok=True)
    title, turns, dropped, duration = parse_transcript(src.read_text(encoding="utf-8"))
    for i, t in enumerate(turns):
        nxt = turns[i + 1]["start"] if i + 1 < len(turns) else duration
        t["end"] = nxt
    # transcript.txt: title and turns only (no header lines); transcript.md: the lecture source form, so the
    # lecture checks that count how the source spells a term read the spoken text
    txt = [title, ""] + [f"{t['label']} {short_time(t['start'])}\n{t['text']}\n" for t in turns]
    (dst / "transcript.txt").write_text("\n".join(txt), encoding="utf-8")
    md = [f"# {title}", ""]
    for t in turns:
        md += [f"## §{t['n']} {t['label']} [{t['start']}–{t['end'] or t['start']}]", "", t["text"], ""]
    (dst / "transcript.md").write_text("\n".join(md), encoding="utf-8")
    secs = [{"n": t["n"], "title": t["label"], "label": t["label"], "start": t["start"], "end": t["end"],
             "chars": len(t["text"]), "ops": False, "ops_why": "", "images": [], "text": t["text"]} for t in turns]
    labels = {}
    for t in turns:
        x = labels.setdefault(t["label"], {"turns": 0, "chars": 0})
        x["turns"] += 1
        x["chars"] += len(t["text"])
    man = {"origin": src.name, "file": "transcript.md", "title": title, "sha256": hd.sha256(src),
           "duration": duration, "sections": secs, "images": {}, "labels": labels, "kind": "media"}
    (dst / "manifest.json").write_text(json.dumps(man, ensure_ascii=False, indent=1), encoding="utf-8")
    out = [f"{title}", f"turns {len(turns)}, words {sum(len(t['text'].split()) for t in turns)}"
           + (f", length {duration}" if duration else ""), ""]
    for lab, x in labels.items():
        out.append(f"{lab}: {x['turns']} turns, {x['chars']} chars")
    out.append("")
    for t in turns:
        words = len(t["text"].split())
        out.append(f"§{t['n']} [{short_time(t['start'])}–{short_time(t['end']) if t['end'] else '?'}] {t['label']} "
                   f"({words} words) {t['text'][:90]}{'…' if len(t['text']) > 90 else ''}")
    (dst / "sections.txt").write_text("\n".join(out) + "\n", encoding="utf-8")
    for d in ("doc/fig", "work", "out", "images"):
        (run / d).mkdir(parents=True, exist_ok=True)
    sp = run / "doc" / "speakers.yaml"
    if not sp.exists():
        sk = ["# who is who: fill people, map every label, fix the turns diarization got wrong (media/FORMAT.md 2)",
              "people: []", "labels:"] + [f"  {json.dumps(l, ensure_ascii=False)}: ?" for l in labels] + ["fixes: []", "uncertain: []", ""]
        sp.write_text("\n".join(sk), encoding="utf-8")
    print(f"{src.name}: {len(turns)} turns, {len(labels)} speaker labels -> {dst}")
    if dropped:
        print(f"  dropped {len(dropped)} header line(s) before the first turn (they may hold the uploader's account)")
    if not duration:
        print("  warning: no length in the header; the last turn has no end time")
    print(f"outline: {dst / 'sections.txt'}; next: fill doc/speakers.yaml and doc/asr.yaml, then 'turns'")


# ================================================================ run files: speakers, ASR table, image manifest

ROLES = {"host": "진행", "guest": "출연", "other": "참여"}
NUM_WORDS = {str(i): w for i, w in enumerate("zero one two three four five six seven eight nine ten".split())}


def toks(s: str) -> list[str]:
    s = s.lower().replace("’", "'").replace("‘", "'")
    s = re.sub(r"[-–—/]", " ", s)
    out = []
    for w in re.findall(r"[a-z0-9']+", s):
        w = w.strip("'")
        if w:
            out.append(NUM_WORDS.get(w, w))
    return out


def load_asr(run: Path) -> tuple[list[dict], list[str]]:
    p = run / "doc" / "asr.yaml"
    if not p.exists():
        return [], ["doc/asr.yaml missing: the ASR correction table ('[]' when the transcript needs none)"]
    raw = hd.load_yaml_file(p) or []
    errs, out = [], []
    if not isinstance(raw, list):
        return [], ["doc/asr.yaml: a list of '- {asr: <regex>, fix: <corrected form>, ref: <evidence>}'"]
    for e in raw:
        if not isinstance(e, dict) or not e.get("asr") or "fix" not in e:
            errs.append(f"asr.yaml: each entry needs asr (a regular expression) and fix: {str(e)[:60]}")
            continue
        if not str(e.get("ref") or "").strip():
            errs.append(f"asr.yaml: '{e['asr']}' -> '{e['fix']}' has no ref (a URL or 'official transcript' that shows the right form)")
        try:
            e["_re"] = re.compile(str(e["asr"]))
        except re.error as x:
            errs.append(f"asr.yaml: '{e['asr']}' is not a valid regular expression ({x})")
            continue
        out.append(e)
    return out, errs


def correct(text: str, asr: list[dict]) -> str:
    for e in asr:
        text = e["_re"].sub(str(e["fix"]), text)
    return text


def load_speakers(run: Path, man: dict) -> tuple[dict, list[str]]:
    p = run / "doc" / "speakers.yaml"
    if not p.exists():
        return {}, ["doc/speakers.yaml missing (media/FORMAT.md 2)"]
    sp = hd.load_yaml_file(p) or {}
    errs = []
    people = {}
    for x in sp.get("people") or []:
        pid = str(x.get("id", ""))
        miss = [k for k in ("id", "name", "ko", "role", "about") if not str(x.get(k) or "").strip()]
        if miss:
            errs.append(f"speakers.yaml: person {pid or '?'} lacks {', '.join(miss)}")
        if x.get("role") not in ROLES:
            errs.append(f"speakers.yaml: person {pid}: role is one of {', '.join(ROLES)}")
        if not x.get("evidence"):
            errs.append(f"speakers.yaml: person {pid}: evidence (how the label was matched to this person) missing")
        people[pid] = x
    if not any(x.get("role") == "guest" for x in people.values()):
        errs.append("speakers.yaml: no guest among the people")
    labels = {str(k): str(v) for k, v in (sp.get("labels") or {}).items()}
    for lab in man.get("labels", {}):
        if lab not in labels:
            errs.append(f"speakers.yaml: label '{lab}' is not mapped (labels: {{'{lab}': <person id>}})")
        elif labels[lab] not in people:
            errs.append(f"speakers.yaml: label '{lab}' maps to '{labels[lab]}', not a person id")
    sp["_people"], sp["_labels"] = people, labels
    sp["_fixes"] = []
    for f in sp.get("fixes") or []:
        n = f.get("turn")
        if not isinstance(n, int) or not 1 <= n <= len(man["sections"]):
            errs.append(f"speakers.yaml fixes: turn {n} does not exist (turns are §1–§{len(man['sections'])})")
            continue
        if f.get("speaker") not in people:
            errs.append(f"speakers.yaml fixes: turn {n}: speaker '{f.get('speaker')}' is not a person id")
        if not str(f.get("why") or "").strip():
            errs.append(f"speakers.yaml fixes: turn {n}: why missing (the evidence that someone else said it)")
        sp["_fixes"].append(f)
    sp["_uncertain"] = {}
    for u in sp.get("uncertain") or []:
        n = u.get("turn") if isinstance(u, dict) else u
        if not isinstance(n, int):
            errs.append(f"speakers.yaml uncertain: give turn numbers ({u})")
            continue
        sp["_uncertain"][n] = (u.get("why") if isinstance(u, dict) else "") or ""
    return sp, errs


def _find(seq: list[str], sub: list[str], start: int = 0) -> int:
    for i in range(start, len(seq) - len(sub) + 1):
        if seq[i:i + len(sub)] == sub:
            return i
    return -1


def turn_segments(n: int, tt: list[str], sp: dict, errs: list[str] | None = None) -> list[tuple[int, int, str]]:
    """[(token start, token end, person id)] of turn n: the label's person, except the stretches that
    a fix ('from' phrase up to the 'to' phrase, or to the end of the turn) gives to someone else."""
    man_label = sp.get("_turn_labels", {}).get(n)
    base = sp["_labels"].get(man_label, "?")
    cuts = []
    for f in sp["_fixes"]:
        if f.get("turn") != n:
            continue
        ft = toks(str(f.get("from") or ""))
        i = _find(tt, ft) if ft else 0
        if i < 0:
            if errs is not None:
                errs.append(f"speakers.yaml fixes: turn {n}: 'from' phrase not found in the turn: {f.get('from')}")
            continue
        j = len(tt)
        if f.get("to"):
            k = _find(tt, toks(str(f["to"])), i + 1)
            if k < 0:
                if errs is not None:
                    errs.append(f"speakers.yaml fixes: turn {n}: 'to' phrase not found after 'from': {f.get('to')}")
                continue
            j = k
        cuts.append((i, j, f["speaker"]))
    segs, pos = [], 0
    for i, j, who in sorted(cuts):
        if i > pos:
            segs.append((pos, i, base))
        segs.append((i, j, who))
        pos = j
    if pos < len(tt):
        segs.append((pos, len(tt), base))
    return segs


def load_images(run: Path) -> tuple[dict, list[str], list[str]]:
    """images/manifest.yaml: one entry per collected image file (media/FORMAT.md 7)."""
    p = run / "images" / "manifest.yaml"
    if not p.exists():
        return {}, [], []
    raw = hd.load_yaml_file(p) or []
    errs, warns, out = [], [], {}
    if not isinstance(raw, list):
        return {}, ["images/manifest.yaml: a list of image entries ('- file: …')"], []
    for e in raw:
        if not isinstance(e, dict) or not e.get("file"):
            errs.append(f"images/manifest.yaml: each entry needs file: {str(e)[:60]}")
            continue
        f = str(e["file"])
        miss = [k for k in ("what", "page", "url", "owner", "license", "retrieved", "why", "credit") if not str(e.get(k) or "").strip()]
        if miss:
            errs.append(f"images/manifest.yaml {f}: {', '.join(miss)} missing")
        if e.get("retrieved") and not re.fullmatch(r"\d{4}-\d\d-\d\d", str(e["retrieved"])):
            errs.append(f"images/manifest.yaml {f}: retrieved is a date YYYY-MM-DD")
        if len(str(e.get("why") or "")) < 15:
            errs.append(f"images/manifest.yaml {f}: why is one sentence on what the image shows that text cannot")
        if e.get("redistribute") not in ("yes", "no", "unknown"):
            errs.append(f"images/manifest.yaml {f}: redistribute is yes, no or unknown (may the image travel with a shared handout?)")
        q = run / "images" / f
        if not q.exists():
            errs.append(f"images/manifest.yaml {f}: no such file in images/")
        elif e.get("sha256") and e["sha256"] != hd.sha256(q):
            errs.append(f"images/manifest.yaml {f}: the file changed since 'images' recorded it: run images again (and check the provenance)")
        elif not e.get("sha256"):
            errs.append(f"images/manifest.yaml {f}: no sha256: run 'bash media/md.sh images <run>'")
        out[f] = e
    for q in sorted((run / "images").glob("*")):
        if q.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif") and q.name not in out:
            warns.append(f"images/{q.name} has no manifest entry (add one, or move the file out of images/)")
    return out, errs, warns


# ================================================================ lecture hooks

_lecture_load_figures = hd.load_figures


def load_figures(run: Path):
    """The lecture figure checks, with images/ (manifest.yaml) as the image source."""
    man = hd.manifest(run)
    imgs, _, _ = load_images(run)
    saved = hd.manifest
    hd.manifest = lambda r: {**man, "images": {k: "" for k in imgs}}
    try:
        figs, errs = _lecture_load_figures(run)
    finally:
        hd.manifest = saved
    if (run / "doc" / "figures.yaml").exists() is False and imgs:
        errs = [e for e in errs if "missing" not in e] + ["doc/figures.yaml missing (write [] if the handout uses no image)"]
    return figs, [e.replace("is not a source image", "is not in images/manifest.yaml") for e in errs]


hd.load_figures = load_figures


def cmd_crop(a) -> None:
    from PIL import Image, ImageDraw
    run = hd.run_dir(a.run)
    figs, errs = load_figures(run)
    if errs:
        raise SystemExit("figures.yaml:\n  " + "\n  ".join(errs))
    out = run / "doc" / "fig"
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.png"):
        if old.stem not in {f["name"] for f in figs}:
            old.unlink()
    for f in figs:
        with Image.open(run / "images" / f["image"]) as im:
            im = im.convert("RGB")
            w, h = im.size
            if f.get("mask"):
                d = ImageDraw.Draw(im)
                for ml, mt, mr, mb in f["mask"]:
                    d.rectangle([w * ml / 100, h * mt / 100, w * mr / 100, h * mb / 100], fill=(255, 255, 255))
            l, t, r, b = f["box"]
            c = im.crop((round(w * l / 100), round(h * t / 100), round(w * r / 100), round(h * b / 100)))
            if c.width > MAX_W:
                c = c.resize((MAX_W, round(c.height * MAX_W / c.width)), Image.LANCZOS)
            c.save(out / f"{f['name']}.png", optimize=True)
    print(f"{len(figs)} figures -> {out}")


MAX_W = 1600          # crops wider than this are scaled down (the page shows at most ~1100 px)
MIN_W, GOOD_W = 700, 1000  # crop width in source pixels: below MIN_W fails, below GOOD_W warns


def _quote_items(doc: dict):
    """(place, item) for every ':::quote' block; place is the act number for act posts, else the section."""
    for a in doc["acts"]:
        for it in a["items"]:
            if it["type"] == "quote":
                yield a["num"], it
        for s in a["sections"]:
            for it in s["items"]:
                if it["type"] == "quote":
                    yield s["num"], it


QUOTE_HEAD = re.compile(r"^(?:§(?P<n>\d+)|(?P<t>\d{1,2}:\d\d(?::\d\d)?))\s+(?P<who>[a-z0-9_-]+)$")


def parse_quote(it: dict) -> dict:
    m = QUOTE_HEAD.match(it["arg"].strip())
    ko = [l.strip() for l in it["lines"] if l.strip() and not l.strip().startswith("en:")]
    en = [l.strip()[3:].strip() for l in it["lines"] if l.strip().startswith("en:")]
    return {"head": m, "arg": it["arg"], "ko": ko, "en": en[0] if len(en) == 1 else None, "n_en": len(en)}


_CTX: dict = {}  # the run being built: speakers, images, turns (set by build)


def render_quote(it: dict) -> str:
    q = parse_quote(it)
    sp = _CTX.get("speakers") or {}
    who = (q["head"].group("who") if q["head"] else "?")
    person = sp.get("_people", {}).get(who, {})
    t = it.get("_time") or (q["head"].group("t") if q["head"] and q["head"].group("t") else "")
    ko = "\n".join(hd.inline(l) for l in q["ko"])
    en = html_mod.escape(q["en"] or "", quote=False)
    name = html_mod.escape(str(person.get("ko") or who))
    return (f'<figure class="pull">\n<blockquote>\n<p>\n{ko}\n</p>\n</blockquote>\n'
            f'<figcaption><span class="who">{name}</span><span class="when">{html_mod.escape(short_time(hms(t)) if t else "")}</span></figcaption>\n'
            f'<p class="orig" lang="en">“{en}”</p>\n</figure>')


def _with_credit(it: dict) -> dict:
    """The figure caption the reader sees: the writer's line, then the credit and licence from the image manifest."""
    figs = _CTX.get("figs") or {}
    imgs = _CTX.get("images") or {}
    f = figs.get(it["arg"])
    e = imgs.get(f["image"]) if f else None
    if not e:
        return it
    lines, done = [], False
    for ln in it["lines"]:
        if not done and ln.strip() and not re.match(r"^\d+\s*\|", ln.strip()):
            ln = f"{ln.strip()} · 출처: {e['credit']} ({e['license']})"
            done = True
        lines.append(ln)
    return {**it, "lines": lines}


_lecture_render_items = hd.render_items


def render_items(items: list[dict], figs: dict, run: Path, prose_cls: str = "prose") -> str:
    out, chunk = [], []
    for it in items:
        if it["type"] == "quote":
            if chunk:
                out.append(_lecture_render_items(chunk, figs, run, prose_cls))
                chunk = []
            out.append(render_quote(it))
        else:
            chunk.append(_with_credit(it) if it["type"] == "figure" else it)
    if chunk:
        out.append(_lecture_render_items(chunk, figs, run, prose_cls))
    return "\n".join(x for x in out if x)


hd.render_items = render_items


def check_captions(doc: dict, figs: dict, man: dict, warns: list[str] | None = None) -> list[str]:
    """A media caption is what the image shows; the credit is added from images/manifest.yaml, so the
    writer does not write sources or slide pages into it."""
    errs = []
    for a in doc["acts"]:
        for it in a["items"] + [x for s in a["sections"] for x in s["items"]]:
            if it["type"] != "figure" or it.get("arg") not in figs:
                continue
            cap = next((l.strip() for l in it["lines"] if l.strip() and not re.match(r"^\d+\s*\|", l.strip())), "")
            if not cap:
                errs.append(f"figure {it['arg']}: no caption line")
            elif re.search(r"출처|©|CC BY|\bp\.\s?\d", cap):
                errs.append(f"figure {it['arg']}: write only what the image shows; the build adds the credit from images/manifest.yaml: {cap[:50]}")
    return errs


hd.check_captions = check_captions


# ================================================================ media gates

QUOTE_MIN_RATIO = 0.8
QUOTE_MAX_WORDS = 70


def quote_gates(doc: dict, man: dict, sp: dict, asr: list[dict]) -> tuple[list[str], list[str], int]:
    errs, warns = [], []
    turns = man["sections"]
    by_start = {}
    for t in turns:
        by_start.setdefault(t["start"], []).append(t)
    spans, per_place = [], {}
    nsec = sum(len(a["sections"]) for a in doc["acts"])
    count = 0
    for place, it in _quote_items(doc):
        count += 1
        q = parse_quote(it)
        where = f"quote '{q['arg']}' ({place})"
        per_place[place] = per_place.get(place, 0) + 1
        if not q["head"]:
            errs.append(f"{where}: the head is ':::quote MM:SS <person id>' or ':::quote §N <person id>'")
            continue
        who = q["head"].group("who")
        if who not in sp.get("_people", {}):
            errs.append(f"{where}: '{who}' is not a person id in speakers.yaml")
        if not q["ko"] or len(q["ko"]) > 3:
            errs.append(f"{where}: 1–3 Korean lines (the translated line), then one 'en:' line")
        if q["n_en"] != 1:
            errs.append(f"{where}: exactly one 'en:' line with the original words")
            continue
        if any(re.search(r"[\"“”]", l) for l in q["ko"]) or re.search(r"[\"“”]", q["en"]):
            errs.append(f"{where}: no quotation marks inside a quote block (the page adds them)")
        if re.search(r"[가-힣]", q["en"]):
            errs.append(f"{where}: the en: line holds the original English words")
        qt = toks(correct(q["en"], asr))
        if len(qt) > QUOTE_MAX_WORDS:
            errs.append(f"{where}: {len(qt)} words; a quote is one line worth emphasising (at most {QUOTE_MAX_WORDS}), not a passage")
        if q["head"].group("n"):
            cands = [turns[int(q["head"].group("n")) - 1]] if 1 <= int(q["head"].group("n")) <= len(turns) else []
        else:
            cands = by_start.get(hms(q["head"].group("t")), [])
        if not cands:
            errs.append(f"{where}: no turn starts at that time (sections.txt lists the turns and their times)")
            continue
        best = None
        for t in cands:
            tt = toks(correct(t["text"], asr))
            ratio, span = match_span(qt, tt)
            if best is None or ratio > best[0]:
                best = (ratio, span, t, tt)
        ratio, span, t, tt = best
        it["_time"] = t["start"]
        if ratio < QUOTE_MIN_RATIO or span is None:
            errs.append(f"{where}: the en: line is not in turn §{t['n']} ({short_time(t['start'])}): "
                        f"{ratio:.0%} of its words match (needs {QUOTE_MIN_RATIO:.0%}). Quote the turn's own words "
                        "(ASR errors corrected by asr.yaml); do not paraphrase or join turns")
            continue
        segs = turn_segments(t["n"], tt, sp)
        whos = {s[2] for s in segs if s[0] < span[1] and span[0] < s[1]}
        if len(whos) > 1:
            errs.append(f"{where}: the line crosses a change of speaker inside turn §{t['n']} (speakers.yaml fixes)")
        elif whos and who not in whos:
            errs.append(f"{where}: turn §{t['n']} at that point is {', '.join(sorted(whos))}, not {who} (speakers.yaml)")
        if t["n"] in sp.get("_uncertain", {}):
            errs.append(f"{where}: turn §{t['n']} has an uncertain speaker (speakers.yaml uncertain): do not quote it")
        for n2, a2, b2, w2 in spans:
            if n2 == t["n"] and a2 < span[1] and span[0] < b2:
                errs.append(f"{where}: overlaps another quote of turn §{t['n']} ({w2})")
        spans.append((t["n"], span[0], span[1], q["arg"]))
    limit = max(3, nsec)
    if count > limit:
        errs.append(f"{count} quotes; at most one per section on average ({limit} for {nsec} sections): keep the lines worth emphasising")
    for place, k in per_place.items():
        if k > 2:
            errs.append(f"{place}: {k} quotes; at most 2 in one section (or act prologue)")
    if count == 0:
        warns.append("no quotes: a conversation usually has a few lines worth quoting in the speaker's words (STYLE.md 3)")
    return errs, warns, count


def match_span(qt: list[str], tt: list[str]) -> tuple[float, tuple[int, int] | None]:
    """How much of the quote's words appear, in order, in the turn; and the turn stretch they come from.
    Lone one-word matches far from the rest (a 'the' elsewhere in the turn) do not stretch the span."""
    if not qt or not tt:
        return 0.0, None
    sm = difflib.SequenceMatcher(None, tt, qt, autojunk=False)
    blocks = [b for b in sm.get_matching_blocks() if b.size]
    while len(blocks) > 1 and blocks[0].size == 1 and blocks[1].a - (blocks[0].a + 1) > 3:
        blocks.pop(0)
    while len(blocks) > 1 and blocks[-1].size == 1 and blocks[-1].a - (blocks[-2].a + blocks[-2].size) > 3:
        blocks.pop()
    if not blocks:
        return 0.0, None
    matched = sum(b.size for b in blocks)
    a0, a1 = blocks[0].a, blocks[-1].a + blocks[-1].size
    if a1 - a0 > 1.6 * len(qt) + 4:
        return matched / len(qt) * 0.5, (a0, a1)  # scattered over the turn: not one line
    return matched / len(qt), (a0, a1)


LONG_INLINE_QUOTE = re.compile(r"[“\"]([^”\"]{26,})[”\"]")


def text_gates(doc: dict, html: str, asr: list[dict]) -> list[str]:
    errs = []
    for place, line in hd._body_lines(doc):
        m = LONG_INLINE_QUOTE.search(line)
        if m:
            errs.append(f"{place}: a long direct quote inside a post: put a speaker's words in a ':::quote' block "
                        f"(verified against the transcript): {m.group(0)[:40]}")
    main = html[html.index("<main"):html.index("</main>")]
    main = re.sub(r'<p class="orig"[\s\S]*?</p>', " ", main)  # the original English lines are checked as quotes
    text = html_mod.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<(style|script)[\s\S]*?</\1>", " ", main)))
    for e in asr:
        if e.get("check") is False:
            continue
        for m in e["_re"].finditer(text):
            if m.group(0) == e["fix"]:
                continue  # a pattern that also matches the corrected spelling
            errs.append(f"ASR form '{m.group(0)}' on the page (asr.yaml: write '{e['fix']}'): ..."
                        f"{text[max(0, m.start() - 25):m.end() + 25].strip()}...".replace("\n", " "))
    return errs


def image_gates(run: Path, figs: dict, imgs: dict) -> tuple[list[str], list[str]]:
    from PIL import Image
    errs, warns = [], []
    used = {f["image"] for f in figs.values()}
    for name, f in figs.items():
        p = run / "images" / str(f.get("image"))
        if not p.exists():
            continue
        with Image.open(p) as im:
            w = im.size[0]
        cw = w * (f["box"][2] - f["box"][0]) / 100
        if cw < MIN_W:
            errs.append(f"figure {name}: the crop is {cw:.0f} px wide (at least {MIN_W}): find a larger copy of the image")
        elif cw < GOOD_W:
            warns.append(f"figure {name}: the crop is {cw:.0f} px wide; under {GOOD_W} px it may look soft in print")
    for k in sorted(set(imgs) - used):
        warns.append(f"images/{k} is in the manifest but no figure uses it")
    return errs, warns


def add_cast(html: str, sp: dict) -> str:
    people = sorted(sp.get("_people", {}).values(), key=lambda x: (x.get("role") != "guest", x.get("role") != "host"))
    if not people:
        return html
    lis = "".join(
        f'<li><span class="c-role {html_mod.escape(str(x["role"]))}">{ROLES.get(x["role"], "")}</span>'
        f'<span class="c-name">{html_mod.escape(str(x["ko"]))}</span><span class="c-en">{html_mod.escape(str(x["name"]))}</span>'
        f'<span class="c-about">{hd.inline(str(x["about"]))}</span></li>' for x in people)
    cast = f'<div class="cast"><div class="cast-h">말하는 사람</div><ul>{lis}</ul></div>'
    return re.sub(r"</ol>\s*</header>", lambda m: "</ol>\n" + cast + "\n</header>", html, count=1)


_lecture_build = hd.build


def build(run: Path):
    man = hd.manifest(run)
    if man.get("kind") != "media":
        raise SystemExit("this run was not ingested by the media tool (source/manifest.json)")
    sp, sp_errs = load_speakers(run, man)
    sp["_turn_labels"] = {t["n"]: t["label"] for t in man["sections"]}
    asr, asr_errs = load_asr(run)
    imgs, img_errs, img_warns = load_images(run)
    figs_list, _ = load_figures(run)
    _CTX.clear()
    _CTX.update(speakers=sp, images=imgs, figs={f.get("name"): f for f in figs_list if isinstance(f, dict)})
    html, errs, warns, doc = _lecture_build(run)
    errs = list(errs) + [f"[speakers] {e}" for e in sp_errs] + [f"[asr] {e}" for e in asr_errs] + [f"[images] {e}" for e in img_errs]
    warns = list(warns) + img_warns
    if sp.get("_people"):
        fx = []
        for t in man["sections"]:
            turn_segments(t["n"], toks(correct(t["text"], asr)), sp, fx)
        errs += [f"[speakers] {e}" for e in fx]
    if isinstance(doc, dict) and doc.get("acts") is not None:
        qe, qw, nq = quote_gates(doc, man, sp, asr)
        errs += [f"[quotes] {e}" for e in qe]
        warns += qw
        doc["quotes"] = nq
        ie, iw = image_gates(run, _CTX["figs"], imgs)
        errs += [f"[images] {e}" for e in ie]
        warns += iw
        if html is not None:
            # the quote times were resolved by quote_gates: render again so the page shows each turn's time
            try:
                html2 = hd.build_page(doc, _CTX["figs"], run, man)
                html2 = hd.bind_math_particles(hd.thread_lines(html2))
                html = add_cast(html2, sp)
            except hd.ParseError as e:
                errs.append(str(e))
            errs += [f"[text] {e}" for e in text_gates(doc, html, asr)]
            (run / "out" / "handout.src.html").write_text(html, encoding="utf-8")
    return html, errs, warns, doc


hd.build = build


def cmd_turns(a) -> None:
    run = hd.run_dir(a.run)
    man = hd.manifest(run)
    sp, errs = load_speakers(run, man)
    sp["_turn_labels"] = {t["n"]: t["label"] for t in man["sections"]}
    asr, aerrs = load_asr(run)
    for e in errs + aerrs:
        print("warning:", e)
    people = sp.get("_people", {})
    out = [f"# {man.get('title', '')}", "", "Speakers resolved from doc/speakers.yaml; ASR forms corrected by doc/asr.yaml.",
           "A '→ name' line marks where a fix hands part of a turn to someone else. Quote from this text.", ""]
    for t in man["sections"]:
        text = correct(t["text"], asr)
        words = text.split()
        tt = toks(text)
        segs = turn_segments(t["n"], tt, sp) if people else [(0, len(tt), sp.get("_labels", {}).get(t["label"], "?"))]
        unc = " (uncertain)" if t["n"] in sp.get("_uncertain", {}) else ""
        first = people.get(segs[0][2], {}).get("ko", segs[0][2]) if segs else "?"
        out.append(f"## §{t['n']} {short_time(t['start'])} {first}{unc}  [{t['label']}]")
        if len(segs) > 1:
            # word positions of the segment starts, by token count (close enough to read)
            acc, pieces = 0, []
            for i, j, who in segs:
                pieces.append((i, people.get(who, {}).get("ko", who)))
            wtoks = [toks(w) for w in words]
            bounds, k, c = [], 0, 0
            for wi, wt in enumerate(wtoks):
                bounds.append(c)
                c += len(wt)
            text_parts = []
            for idx, (i, name) in enumerate(pieces):
                w0 = next((wi for wi, b in enumerate(bounds) if b >= i), len(words))
                w1 = next((wi for wi, b in enumerate(bounds) if idx + 1 < len(pieces) and b >= pieces[idx + 1][0]), len(words))
                text_parts.append(("" if idx == 0 else f"→ {name}: ") + " ".join(words[w0:w1]))
            out += text_parts
        else:
            out.append(text)
        out.append("")
    p = run / "work" / "turns.md"
    p.write_text("\n".join(out), encoding="utf-8")
    print(f"{len(man['sections'])} turns -> {p}")


def cmd_images(a) -> None:
    """Check the image manifest, record each file's sha256 and pixel size, and draw a contact sheet
    (work/images-N.png) and 5% grids (work/grid/) to choose crops from."""
    import yaml
    from PIL import Image, ImageDraw
    run = hd.run_dir(a.run)
    p = run / "images" / "manifest.yaml"
    if not p.exists():
        raise SystemExit(f"{p} missing: list each collected image (media/FORMAT.md 7)")
    raw = hd.load_yaml_file(p) or []
    changed = False
    for e in raw:
        q = run / "images" / str(e.get("file"))
        if q.exists():
            h = hd.sha256(q)
            with Image.open(q) as im:
                size = f"{im.size[0]}x{im.size[1]}"
            if e.get("sha256") != h or e.get("size") != size:
                e["sha256"], e["size"] = h, size
                changed = True
    if changed:
        p.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False, width=200), encoding="utf-8")
    imgs, errs, warns = load_images(run)
    for w in warns:
        print("warning:", w)
    grid = run / "work" / "grid"
    grid.mkdir(parents=True, exist_ok=True)
    tiles = []
    for name, e in imgs.items():
        q = run / "images" / name
        if not q.exists():
            continue
        with Image.open(q) as src:
            im = src.convert("RGB")
        g = im.copy()
        g.thumbnail((1400, 1400))
        w, h = g.size
        d = ImageDraw.Draw(g)
        for k in range(1, 20):
            x, y = w * k / 20, h * k / 20
            major = k % 2 == 0
            col = hd.GRID if major else (240, 170, 220)
            d.line([(x, 0), (x, h)], fill=col, width=1)
            d.line([(0, y), (w, y)], fill=col, width=1)
            if major:
                d.text((x + 3, 2), str(k * 5), fill=hd.GRID, font=hd.font(14))
                d.text((3, y + 2), str(k * 5), fill=hd.GRID, font=hd.font(14))
        g.save(grid / (Path(name).stem + ".png"))
        th = im.copy()
        th.thumbnail((420, 300))
        tile = Image.new("RGB", (420, 360), (255, 255, 255))
        tile.paste(th, ((420 - th.width) // 2, 0))
        dd = ImageDraw.Draw(tile)
        dd.text((4, 304), f"{name}  {e.get('size', '')}", fill=(180, 0, 0), font=hd.font(14))
        dd.text((4, 324), f"{str(e.get('license', ''))[:30]} · {str(e.get('owner', ''))[:28]}", fill=(0, 0, 0), font=hd.font(13))
        tiles.append(tile)
    for old in (run / "work").glob("images-*.png"):
        old.unlink()
    for k, i in enumerate(range(0, len(tiles), 12), 1):
        group = tiles[i:i + 12]
        rows = (len(group) + 3) // 4
        sheet = Image.new("RGB", (4 * 430 + 10, rows * 370 + 10), (210, 210, 210))
        for j, t in enumerate(group):
            sheet.paste(t, (10 + (j % 4) * 430, 10 + (j // 4) * 370))
        sheet.save(run / "work" / f"images-{k}.png")
    for e in errs:
        print("error:", e)
    print(f"{len(imgs)} images in the manifest -> work/images-N.png, work/grid/" + (" (sha256 and size recorded)" if changed else ""))
    if errs:
        raise SystemExit(1)


def cmd_check(a) -> None:
    hd.cmd_check(a)


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] in ("help", "-h", "--help"):
        print(__doc__.strip())
        raise SystemExit(0)
    hd.cmd_crop = cmd_crop  # render calls crop through the lecture module
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("ingest"); p.add_argument("src"); p.add_argument("run"); p.set_defaults(func=cmd_ingest)
    for name, fn in (("turns", cmd_turns), ("images", cmd_images), ("crop", cmd_crop), ("sheet", hd.cmd_sheet),
                     ("build", hd.cmd_build), ("render", hd.cmd_render), ("check", hd.cmd_check)):
        p = sub.add_parser(name); p.add_argument("run"); p.set_defaults(func=fn)
    p = sub.add_parser("metrics"); p.add_argument("html"); p.set_defaults(func=hd.cmd_metrics)
    a = ap.parse_args()
    a.func(a)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
