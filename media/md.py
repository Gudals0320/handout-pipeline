#!/usr/bin/env python3
"""Media handout pipeline: a multi-speaker recording without slides (podcast, video, panel talk)
-> manuscript -> offline HTML + A4 PDF in the lecture pipeline's form.

The lecture tool (lecture/hd.py) does the building, thread packing, text checks, render and PDF.
This tool imports it unchanged and adds what a slide-less, multi-speaker source needs: an ASR
transcript or caption ingest (speaker turns), a speaker map, an ASR correction table, verified quotes,
collected images with provenance, and writing checks driven by language cues (media/cues.yaml). Run it through the wrapper, which brings the Python packages:
    bash media/md.sh <command> <run-dir> [...]

Commands
    ingest <transcript> <run> [--title T] [--cuts F] [--again] [--turn-words N] [--turn-words-max N]
                                   turns of an ASR transcript ('<speaker label> MM:SS' + lines) or of captions
                                   (WebVTT, SRT, time lines; '>>' marks a new speaker; long stretches are cut
                                   into paragraph turns; --cuts gives the writer's turn starts) -> <run>/source
    transcribe <run> <url | audio> [--lang en,ko] [--terms T] [--model M]
                                   the recording (yt-dlp for a URL) -> Soniox speech-to-text with speaker
                                   diarization (key: env SONIOX_API_KEY) -> speaker turns, self-check, ingest
    turns <run>                    the transcript with resolved speakers and ASR corrections -> <run>/work/turns.md
    voice <run> [--audio F]        optional: check the speakers given to turns against the recording's voices
                                   (resemblyzer in a venv of its own, ffmpeg) -> <run>/work/voice.md, cuts-voice.tsv
    refs <run>                     look up every DOI the run cites at Crossref -> <run>/work/refs.md (title beside the citing line)
    transcribe-check <run>          write work/transcribe-check.md again from source/soniox.json (no Soniox call)
    recheck <run> <MM:SS> [--len S] [--pad S] [--engine soniox|whisper]
                                   recognize a few seconds of the recording again: Soniox without context terms
                                   (env SONIOX_API_KEY) or faster-whisper (local, no key) -> <run>/work/recheck/;
                                   fills asr-review heard: and numbers confirmed: slots
    images <run>                   check images/manifest.yaml, record sha256 and size, contact sheet and 5% grids
                                   -> <run>/work/images-N.png, <run>/work/grid/
    fetch <run> <url | file> [--page N] [--name F] [--from-page URL] [--url URL]
                                   download an image (or render a PDF page at 300 dpi) into images/ and append
                                   a manifest skeleton to fill; a file saved in a browser needs --url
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
import math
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

CUE_TIME = re.compile(r"^\s*((?:\d{1,2}:)?\d{1,2}:\d\d)(?:[.,]\d+)?\s*-->\s*((?:\d{1,2}:)?\d{1,2}:\d\d)(?:[.,]\d+)?")
TIME_ONLY = re.compile(r"^\s*((?:\d{1,2}:)?\d{1,2}:\d\d)\s*$")
TURN_MARK = re.compile(r"(?:^|\s)(?:>>|&gt;&gt;|- (?=[A-Z\[]))\s*")
NAMED_MARK = re.compile(r"^([A-Z][A-Za-z.'\- ]{1,30}|[가-힣]{2,6}(?: [가-힣]{1,4})?):\s+")
UNLABELED = "?"


def is_captions(text: str) -> bool:
    """WebVTT, SRT, or a caption listing whose time stamps stand on lines of their own."""
    head = text.lstrip("\ufeff").lstrip()
    if head.startswith("WEBVTT") or any(CUE_TIME.match(l) for l in text.splitlines()[:40]):
        return True
    lines = [l for l in text.splitlines() if l.strip()]
    return sum(1 for l in lines[:80] if TIME_ONLY.match(l)) >= 5 and not any(TURN_RE.match(l.strip()) for l in lines[:80])


def _tsec(s: str) -> float:
    p = s.replace(",", ".").split(":")
    while len(p) < 3:
        p.insert(0, "0")
    return int(p[0]) * 3600 + int(p[1]) * 60 + float(p[2])


def _sec_hms(x: float) -> str:
    x = int(x)
    return f"{x // 3600:02d}:{x // 60 % 60:02d}:{x % 60:02d}"


CUE_FULL = re.compile(r"^\s*((?:\d{1,2}:)?\d{1,2}:\d\d(?:[.,]\d+)?)\s*-->\s*((?:\d{1,2}:)?\d{1,2}:\d\d(?:[.,]\d+)?)")
WORD_TIME = re.compile(r"<((?:\d{1,2}:)?\d{1,2}:\d\d\.\d+)>")


def _caption_cues(text: str) -> list[dict]:
    cues, cur = [], None
    for raw in text.replace("\r\n", "\n").replace("\ufeff", "").split("\n"):
        l = raw.strip()
        m = CUE_FULL.match(l) or TIME_ONLY.match(l)
        if m:
            cur = {"start": _tsec(m.group(1)), "end": _tsec(m.group(2)) if m.re is CUE_FULL else None, "lines": []}
            cues.append(cur)
            continue
        if cur is None or not l or l.isdigit() and not cur["lines"] or l.startswith(("NOTE", "STYLE", "Kind:", "Language:")):
            continue
        cur["lines"].append(l)
    for i, c in enumerate(cues):
        if c["end"] is None:
            c["end"] = cues[i + 1]["start"] if i + 1 < len(cues) else c["start"] + 2
    return cues


def _clean(l: str) -> str:
    return html_mod.unescape(re.sub(r"<[^>]+>", "", l)).strip()


def caption_words(text: str) -> tuple[list[tuple[float, str]], list[tuple[float, str]]]:
    """Two readings of the same captions: (word-timed reading, line reading), each a list of (seconds, word).
    Word-timed: auto captions carry '<00:01:02.345><c> word</c>' tags on the newest line of each cue (the
    line above it repeats the previous cue); an untimed new line (often a single word) is taken once, at
    the cue start. Line reading: lines not already shown by the previous cue, their words spread over the
    cue. The first is used when the captions carry word times; the counts of the two are compared."""
    cues = _caption_cues(text)
    timed = any(WORD_TIME.search(l) for c in cues for l in c["lines"])
    lw, last = [], []
    for c in cues:
        new = [l for l in (_clean(x) for x in c["lines"]) if l and l not in last]
        last = [_clean(x) for x in c["lines"]] or last
        ws = [w for l in new for w in l.split()]
        for k, w in enumerate(ws):
            lw.append((c["start"] + (c["end"] - c["start"]) * k / max(1, len(ws)), w))
    if not timed:
        return lw, lw
    tw, prev = [], ""
    for c in cues:
        if not c["lines"]:
            continue
        line = c["lines"][-1]
        clean = _clean(line)
        if not WORD_TIME.search(line):
            if clean and clean != prev:
                tw += [(c["start"], w) for w in clean.split()]
            prev = clean
            continue
        prev = clean
        head = _clean(line.split("<", 1)[0])
        tw += [(c["start"], w) for w in head.split()]
        for ts, w in re.findall(r"<((?:\d{1,2}:)?\d{1,2}:\d\d\.\d+)>(?:<c[^>]*>)?([^<]*)", line):
            tw += [(_tsec(ts), x) for x in _clean(w).split()]
    return tw, lw


def _norm_w(w: str) -> str:
    return re.sub(r"[\W_]+", "", w.lower())


def read_cuts(path: Path) -> list[tuple[float, list[str], str]]:
    """Turn starts the writer decided: one line per turn, 'MM:SS<TAB>first words[<TAB>label[<TAB>evidence]]'."""
    out = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        f = [x.strip() for x in re.split(r"\t|\s{2,}", ln.strip())]
        is_t = [bool(re.match(r"^(?:\d+:)?\d+:\d\d(?:\.\d+)?$", x)) for x in f]
        if len(f) >= 2 and is_t[0]:
            out.append((_tsec(f[0]), f[1].split(), f[2] if len(f) > 2 and f[2] else UNLABELED))
        elif len(f) >= 3 and is_t[1]:  # 'label<TAB>MM:SS<TAB>first words'
            out.append((_tsec(f[1]), f[2].split(), f[0] or UNLABELED))
        else:
            raise SystemExit(f"{path.name}: 'MM:SS<TAB>first words[<TAB>label]' per line, got: {ln[:60]}")
    return out


def paragraphs(ws: list[tuple[float, str]], i: int, j: int, soft: int, hard: int) -> list[tuple[int, int]]:
    """Cut one speaker's long stretch into turns as ASR apps cut paragraphs: after soft words, at the next pause
    of 0.8 s or a sentence end; at hard words, at the longest pause among the last 50 words. A piece keeps 25+ words."""
    def gap(k):
        return (ws[k + 1][0] - ws[k][0] if k + 1 < len(ws) else 9) + (1.0 if re.search(r"[.?!]$", ws[k][1]) else 0)
    cuts, a, k = [], i, i
    while k < j:
        n = k - a + 1
        if n >= soft and j - (k + 1) >= 25 and gap(k) >= 0.8:
            cuts.append((a, k + 1)); a = k + 1
        elif n >= hard and j - (k + 1) >= 25:
            best = max(range(max(a + 1, k - 50), k + 1), key=gap)
            cuts.append((a, best + 1)); a = best + 1; k = a
            continue
        k += 1
    cuts.append((a, j))
    return [c for c in cuts if c[1] > c[0]]


def parse_captions(text: str, title: str, cuts: list | None = None, soft: int = 70, hard: int = 170
                   ) -> tuple[str, list[dict], list[str], str | None]:
    """Captions (WebVTT, SRT, or time lines followed by text, as a video site's transcript panel copies) -> turns.
    A turn starts at a '>>' mark (the caption convention for a change of speaker) or a '- ' at the start of a
    caption line; a 'NAME:' right after the mark becomes the label. With cuts (the writer's turn starts, see
    read_cuts) the cuts alone decide the turns. Each speaker's stretch is then cut into paragraphs (soft/hard
    words). Turns without a label are '?': the writer gives them speakers (speakers.yaml assign)."""
    tw, lw = caption_words(text)
    ws = tw
    nt, nl = (sum(1 for _, w in x if w not in (">>", "-")) for x in (tw, lw))
    if abs(nt - nl) > max(3, 0.01 * nl):
        print(f"  warning: the word-timed reading has {nt} words, the line reading {nl}: compare the captions by hand")
    # marks: '>>' anywhere, '-' as the first word of a caption line (line reading only carries line starts poorly, so
    # the word stream checks the token itself)
    starts = []  # (index, label)
    if cuts:
        pos = 0
        for at, first, label in cuts:
            key = [_norm_w(x) for x in first]
            hit = next((i for i in range(pos, len(ws)) if ws[i][0] >= at - 8 and [_norm_w(w) for _, w in ws[i:i + len(key)]] == key), None)
            if hit is None:
                raise SystemExit(f"cuts: turn start not found near {_sec_hms(at)}: '{' '.join(first)}'")
            starts.append((hit, label)); pos = hit + 1
        if starts[0][0] != 0:
            starts.insert(0, (0, UNLABELED))
        clean = [(t, w) for t, w in ws]
    else:
        clean, i = [], 0
        for t, w in ws:
            if w in (">>", "&gt;&gt;", "-") and (w != "-" or not clean or re.search(r"[.?!]$", clean[-1][1])):
                starts.append((len(clean), None))
                continue
            if starts and starts[-1][0] == len(clean) and starts[-1][1] is None and re.match(r"^[A-Z][A-Za-z.'-]{1,20}:$|^[가-힣]{2,6}:$", w):
                starts[-1] = (len(clean), w[:-1])
                continue
            clean.append((t, w))
        starts = [(k, lab or UNLABELED) for k, lab in starts]
        if not starts or starts[0][0] != 0:
            starts.insert(0, (0, UNLABELED))
        dedup = {}
        for k, lab in starts:
            dedup[k] = lab if dedup.get(k, UNLABELED) == UNLABELED else dedup[k]
        starts = sorted(dedup.items())
    turns = []
    for s_i, (k, lab) in enumerate(starts):
        j = starts[s_i + 1][0] if s_i + 1 < len(starts) else len(clean)
        for a, b in paragraphs(clean, k, j, soft, hard):
            turns.append({"label": lab, "start": _sec_hms(clean[a][0]),
                          "text": " ".join(w for _, w in clean[a:b])})
    for n, x in enumerate(turns, 1):
        x["n"] = n
    cues = _caption_cues(text)
    duration = _sec_hms(max(c["end"] for c in cues)) if cues else None
    print(f"  {len(clean)} words ({'word-timed' if tw is not lw else 'line'} reading; the other reading has {nl}), "
          f"{len(starts)} speaker turns -> {len(turns)} turns of at most ~{hard} words")
    return title, turns, [], duration

def cmd_ingest(a) -> None:
    src = Path(a.src).resolve()
    run = Path(a.run)
    dst = run / "source"
    if (dst / "manifest.json").exists():
        if not getattr(a, "again", False):
            raise SystemExit(f"{dst} already holds a source; a run ingests once (--again before the handout is written)")
        if (run / "doc" / "handout.md").exists():
            raise SystemExit("doc/handout.md exists: ingesting again would renumber the turns under it")
        for f in ("manifest.json", "transcript.txt", "transcript.md", "sections.txt", "words.tsv"):
            (dst / f).unlink(missing_ok=True)
    dst.mkdir(parents=True, exist_ok=True)
    raw = src.read_text(encoding="utf-8")
    if is_captions(raw):
        cuts = read_cuts(Path(a.cuts)) if getattr(a, "cuts", None) else None
        print(f"{src.name}: captions" + (f", {len(cuts)} turn starts from {Path(a.cuts).name}" if cuts else ""))
        title, turns, dropped, duration = parse_captions(raw, getattr(a, "title", None) or src.stem, cuts,
                                                         a.turn_words, a.turn_words_max)
        tw, _ = caption_words(raw)
        (dst / "words.tsv").write_text("".join(f"{t:.2f}\t{w}\n" for t, w in tw if w not in (">>", "&gt;&gt;")), encoding="utf-8")
    else:
        title, turns, dropped, duration = parse_transcript(raw)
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
              "people: []", "labels:"] + [f"  {json.dumps(l, ensure_ascii=False)}: ?" for l in labels if l != UNLABELED] + (
            ["assign: []   # captions without speaker labels: - {turns: '1-4,9', speaker: <id>, why: <evidence>}"] if UNLABELED in labels else []
        ) + ["fixes: []", "uncertain: []", ""]
        sp.write_text("\n".join(sk), encoding="utf-8")
    print(f"{src.name}: {len(turns)} turns, {len(labels)} speaker labels -> {dst}")
    if dropped:
        print(f"  dropped {len(dropped)} header line(s) before the first turn (they may hold the uploader's account)")
    if not duration:
        print("  warning: no length in the header; the last turn has no end time")
    print(f"outline: {dst / 'sections.txt'}; next: fill doc/speakers.yaml and doc/asr.yaml, then 'turns'")





# ================================================================ recheck: recognize a short stretch again (Soniox, no context)

def load_rechecks(run: Path) -> list[tuple[float, str]]:
    out = []
    for p in sorted((run / "work" / "recheck").glob("*.json")) if (run / "work" / "recheck").exists() else []:
        try:
            r = json.loads(p.read_text(encoding="utf-8"))
            out.append((float(r["at"]), str(r["words"])))
        except (ValueError, KeyError):
            continue
    return out


def cmd_recheck(a) -> None:
    """Cut a stretch of the run's audio and recognize it again without the run's context terms, so a word the
    context may have pulled in (or out) is heard on its own. The result is a second reading, not proof."""
    import os
    import subprocess
    import tempfile
    import time
    run = hd.run_dir(a.run)
    key = os.environ.get("SONIOX_API_KEY", "").strip()
    if a.engine == "soniox" and not key:
        raise SystemExit("recheck with Soniox needs the environment variable SONIOX_API_KEY (or use --engine whisper)")
    if not a.lang:   # the run's language: Soniox's language hints, else the transcript's own
        sj = run / "source" / "soniox.json"
        hints = (json.loads(sj.read_text(encoding="utf-8")).get("request") or {}).get("language_hints") if sj.exists() else None
        a.lang = ",".join(hints) if hints else lang_of(" ".join(t["text"] for t in hd.manifest(run)["sections"][:20]))
    audio = Path(a.audio) if a.audio else next((p for p in sorted((run / "source").glob("*"))
                                                 if p.suffix.lower() in (".mp3", ".m4a", ".wav", ".opus", ".webm", ".flac")), None)
    if not audio or not audio.exists():
        raise SystemExit("no audio in source/ (give --audio <file>)")
    at = _tsec(a.at) if ":" in a.at else float(a.at)
    start = max(0.0, at - a.pad)
    with tempfile.TemporaryDirectory() as td:
        clip = Path(td) / "clip.mp3"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-ss", f"{start:.2f}", "-t", f"{a.len + 2 * a.pad:.2f}",
                        "-i", str(audio), "-ac", "1", str(clip)], check=True)
        if a.engine == "whisper":
            wav = Path(td) / "clip.wav"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(clip), "-ar", "16000", "-ac", "1",
                            "-c:a", "pcm_s16le", str(wav)], check=True)
            words = _whisper_words(wav, a.whisper_model, a.lang.split(",")[0].strip())
            _save_recheck(run, at, start, a.len + 2 * a.pad, f"faster-whisper {a.whisper_model}", words)
            return
        body, ctype = _multipart("file", clip.name, clip.read_bytes())
        fid = _soniox("POST", "/files", key, body, ctype)["id"]
        req = {"model": a.model, "file_id": fid, "language_hints": [x.strip() for x in a.lang.split(",") if x.strip()],
               "enable_speaker_diarization": False}
        tid = _soniox("POST", "/transcriptions", key, json.dumps(req).encode(), "application/json")["id"]
        try:
            for _ in range(120):
                st = _soniox("GET", f"/transcriptions/{tid}", key)
                if st.get("status") in ("completed", "error"):
                    break
                time.sleep(2)
            if st.get("status") != "completed":
                raise SystemExit(f"recheck: transcription {st.get('status')}: {st.get('error_message') or ''}")
            tr = _soniox("GET", f"/transcriptions/{tid}/transcript", key)
        finally:
            for path in (f"/transcriptions/{tid}", f"/files/{fid}"):
                try:
                    _soniox("DELETE", path, key)
                except SystemExit:
                    pass
    words = " ".join(w["w"] for w in soniox_words(tr.get("tokens") or []))
    _save_recheck(run, at, start, a.len + 2 * a.pad, f"soniox {a.model}, no context", words)


def _save_recheck(run: Path, at: float, start: float, length: float, engine: str, words: str) -> None:
    d = run / "work" / "recheck"
    d.mkdir(parents=True, exist_ok=True)
    name = _sec_hms(at).replace(":", "") + ("-w" if engine.startswith("faster-whisper") else "")
    (d / f"{name}.json").write_text(json.dumps({"at": at, "start": start, "len": length, "engine": engine,
                                                "words": words}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"recheck ({engine}) {_sec_hms(start)}+{length:.0f}s: {words}")
    print(f"-> work/recheck/{name}.json (asr-review heard: and numbers confirmed: slots near this time fill themselves "
          "when the word or number is in it)")


WHISPER_SCRIPT = r'''
import json, sys
from faster_whisper import WhisperModel
clip, model, lang = sys.argv[1], sys.argv[2], sys.argv[3]
import wave
import numpy as np
with wave.open(clip, "rb") as w:   # 16 kHz mono PCM made by ffmpeg; decoding here avoids PyAV version issues
    audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
m = WhisperModel(model, device="cpu", compute_type="int8")
segs, _ = m.transcribe(audio, language=lang or None, beam_size=5)
print(json.dumps(" ".join(s.text.strip() for s in segs)))
'''


def _whisper_words(clip: Path, model: str, lang: str) -> str:
    """A third recognizer with no key: faster-whisper on the CPU (the model downloads on first use)."""
    import subprocess
    r = subprocess.run(["uv", "run", "--quiet", "--with", "faster-whisper", "--with", "numpy", "python", "-c", WHISPER_SCRIPT,
                        str(clip), model, lang], capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise SystemExit("recheck --engine whisper failed (needs uv and a network for the first model download):\n"
                         + r.stderr[-800:])
    return json.loads(r.stdout.strip().splitlines()[-1])


# ================================================================ spelled numbers (numbers.md, asr-review)

_UNITS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                       "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * i for i, w in enumerate("_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()) if w != "_"}
_SCALES = {"dozen": 12, "hundred": 100, "thousand": 1000, "million": 10 ** 6, "billion": 10 ** 9, "trillion": 10 ** 12}
_ORD = {"half": 0.5, "third": 3, "thirds": 3, "quarter": 4, "quarters": 4, "fifth": 5, "tenth": 10, "tenths": 10,
        "hundredth": 100, "hundredths": 100, "thousandth": 1000, "thousandths": 1000, "millionth": 10 ** 6}


def spelled_numbers(text: str) -> list[str]:
    """Numbers an English speech-to-text wrote as words ('seven', 'twenty twenty', 'one one thousandth'), as digits.
    A pair of two-digit groups ('nineteen seventy six', 'twenty twenty') is read as a year."""
    low = text.lower().replace("-", " ")
    # 'two point five' -> 2.5; 'twenty oh five' -> 2005
    low = re.sub(r"\b(zero|one|two|three|four|five|six|seven|eight|nine) point (zero|one|two|three|four|five|six|seven|eight|nine)\b",
                 lambda m: f" {_UNITS[m.group(1)]}.{_UNITS[m.group(2)]} ", low)
    low = re.sub(r"\b(nineteen|twenty) oh (one|two|three|four|five|six|seven|eight|nine)\b",
                 lambda m: f" {19 if m.group(1) == 'nineteen' else 20}0{_UNITS[m.group(2)]} ", low)
    pre = [x for x in re.findall(r"\b\d+(?:\.\d+)?\b", low) if x not in re.findall(r"\b\d+(?:\.\d+)?\b", text)]
    low = re.sub(r"\ba couple(?: of)?\b", " two ", low)
    ws = re.findall(r"[a-z]+", low)
    out, i = list(pre), 0
    while i < len(ws):
        w = ws[i]
        if w in _ORD and i > 0 and ws[i - 1] not in _UNITS and ws[i - 1] not in _TENS:
            out.append(str(_ORD[w]))
            i += 1
            continue
        if w not in _UNITS and w not in _TENS and not (w == "a" and i + 1 < len(ws) and ws[i + 1] in _SCALES):
            i += 1
            continue
        j, groups, cur = i, [], []
        while j < len(ws) and (ws[j] in _UNITS or ws[j] in _TENS or ws[j] in _SCALES or ws[j] in _ORD
                               or (ws[j] == "a" and j == i) or (ws[j] == "and" and cur)):
            cur.append(ws[j])
            j += 1
        words = [x for x in cur if x != "and"]
        # a year said in two parts: 'nineteen seventy six', 'twenty twenty', 'twenty oh five'
        two = []
        k = 0
        while k < len(words) and len(two) < 3:
            if words[k] in _TENS and k + 1 < len(words) and words[k + 1] in _UNITS and 0 < _UNITS[words[k + 1]] < 10:
                two.append(_TENS[words[k]] + _UNITS[words[k + 1]]); k += 2
            elif words[k] in _TENS or (words[k] in _UNITS and _UNITS[words[k]] >= 10):
                two.append(_TENS.get(words[k], _UNITS.get(words[k]))); k += 1
            else:
                break
        if len(two) == 2 and k == len(words) and 10 <= two[0] <= 29:
            out.append(f"{two[0]}{two[1]:02d}")
            i = j
            continue
        total, part = 0, 0
        for x in words:
            if x == "a":
                part = 1
            elif x in _UNITS:
                if part % 10 or (part and part < 20 and _UNITS[x] < 10 and part >= 10):
                    out.append(str(total + part)); total, part = 0, 0  # 'one one': two numbers
                part += _UNITS[x]
            elif x in _TENS:
                if part % 100:
                    out.append(str(total + part)); total, part = 0, 0
                part += _TENS[x]
            elif x in _SCALES:
                if _SCALES[x] in (12, 100):
                    part = (part or 1) * _SCALES[x]
                else:
                    total += (part or 1) * _SCALES[x]; part = 0
            elif x in _ORD:
                if total + part:
                    out.append(str(total + part))
                out.append(str(_ORD[x])); total, part = 0, 0
        if total + part:
            out.append(str(total + part))
        scale = [x for x in words if x in _SCALES and _SCALES[x] >= 1000]
        if scale and words[0] in _UNITS:  # 'two billion' is also said as its first part
            out.append(str(_UNITS[words[0]]))
        i = max(j, i + 1)
    return out


def _ko_scaled(v: str) -> list[str]:
    """The forms a Korean line writes a large number in: 2000000000 -> 20 (억), 2000000 -> 200 (만)."""
    out = []
    try:
        n = float(v)
    except ValueError:
        return out
    for unit in (10 ** 4, 10 ** 8, 10 ** 12):
        if n >= unit:
            q = n / unit
            out.append(str(int(q)) if q == int(q) else f"{q:g}")
    return out


NAME_NUM = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]+-?\d[\w-]*|\^\{?-?\d+\}?|\d+(?=[A-Za-z]+\d)")  # A-380, H2O, 10^{11}


def plain_numbers(text: str) -> str:
    """The text without numbers that are part of a name or an exponent (A-380, H2O, cm^{-3})."""
    return NAME_NUM.sub(" ", text)


def numbers_in(text: str) -> list[str]:
    """Digits as written and numbers spelled in English words, with the Korean-unit forms of large ones."""
    base = [d.replace(",", "") for d in re.findall(r"\d+(?:[.,]\d+)*", text)] + spelled_numbers(text)
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(thousand|million|billion|trillion)\b", text, re.I):
        v = float(m.group(1)) * _SCALES[m.group(2).lower()]
        base.append(str(int(v)) if v == int(v) else str(v))
    return base + [x for v in base for x in _ko_scaled(v)]


# ================================================================ transcribe: audio -> speaker turns (Soniox)

SONIOX_API = "https://api.soniox.com/v1"


def _soniox(method: str, path: str, key: str, body: bytes | None = None, ctype: str | None = None) -> dict:
    import urllib.error
    import urllib.request
    req = urllib.request.Request(SONIOX_API + path, data=body, method=method,
                                 headers={"Authorization": f"Bearer {key}", **({"Content-Type": ctype} if ctype else {})})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            raw = r.read()
    except urllib.error.HTTPError as x:
        detail = x.read().decode("utf-8", "replace")[:300]
        raise SystemExit(f"Soniox {method} {path}: HTTP {x.code} {detail}")
    return json.loads(raw) if raw else {}


def _multipart(field: str, name: str, data: bytes) -> tuple[bytes, str]:
    import uuid
    b = uuid.uuid4().hex
    head = (f"--{b}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{name}\"\r\n"
            "Content-Type: application/octet-stream\r\n\r\n").encode()
    return head + data + f"\r\n--{b}--\r\n".encode(), f"multipart/form-data; boundary={b}"


def soniox_words(tokens: list[dict]) -> list[dict]:
    """Soniox tokens -> words: a token that starts with a space starts a new word; sub-word pieces join.
    Each word keeps its first start, last end, the speaker of its first piece and the lowest confidence."""
    words, space = [], False
    for t in tokens:
        txt = t.get("text") or ""
        if not txt.strip():
            space = True  # a token of spaces alone: the next token starts a word
            continue
        if not words or space or txt[:1].isspace() or (t.get("speaker") and t.get("speaker") != words[-1]["speaker"]):
            space = False
            words.append({"w": txt.strip(), "start": t["start_ms"] / 1000, "end": t["end_ms"] / 1000,
                          "speaker": str(t.get("speaker") or "?"), "conf": t.get("confidence", 1.0)})
        else:
            w = words[-1]
            w["w"] += txt.strip()
            w["end"] = t["end_ms"] / 1000
            w["conf"] = min(w["conf"], t.get("confidence", 1.0))
    return words


def soniox_turns(words: list[dict], soft: int, hard: int) -> list[dict]:
    """Speaker changes start turns; a long stretch of one speaker is cut into paragraph turns (see paragraphs)."""
    ws = [(w["start"], w["w"]) for w in words]
    turns, i = [], 0
    while i < len(words):
        j = i
        while j < len(words) and words[j]["speaker"] == words[i]["speaker"]:
            j += 1
        for a, b in paragraphs(ws, i, j, soft, hard):
            turns.append({"label": f"Speaker {words[a]['speaker']}", "start": words[a]["start"], "end": words[b - 1]["end"],
                          "text": " ".join(w["w"] for w in words[a:b]), "words": b - a})
        i = j
    return turns


def langs_first(s: str) -> str:
    """The original-language caption tracks only ('ko,ko-orig'): 'ko.*' also asks for machine-translated tracks
    ('ko-en-US'), which the site rate-limits (HTTP 429)."""
    l = s.split(",")[0].strip() or "en"
    return f"{l},{l}-orig"


def _soniox_run(a, run: Path, src: Path):
    import os
    import shutil
    import subprocess
    import time
    key = os.environ.get("SONIOX_API_KEY", "").strip()
    if not key:
        raise SystemExit("SONIOX_API_KEY is not set: put your Soniox API key in that environment variable (https://console.soniox.com)")
    src.mkdir(parents=True, exist_ok=True)
    info = {}
    if re.match(r"^https?://", a.media):
        if not shutil.which("ffmpeg"):
            raise SystemExit("ffmpeg is needed to extract the audio")
        cmd = ["uvx", "yt-dlp", "--no-progress", "--js-runtimes", "node", "-x", "--audio-format", "mp3", "--audio-quality", "0",
               "--write-info-json", "--write-auto-subs", "--sub-langs", langs_first(a.lang), "--sub-format", "vtt",
               "-o", str(src / "%(id)s.%(ext)s"), a.media]  # the captions stay as a second recognizer for numbers
        print("audio:", " ".join(cmd[:-1]), "<url>")
        r_ = subprocess.run(cmd)
        if r_.returncode != 0 and not list(src.glob("*.mp3")):
            # the captions are optional (a second recognizer): try once more for the audio alone
            print("warning: yt-dlp failed; retrying without captions")
            subprocess.run([c for c in cmd if c not in ("--write-auto-subs", "--sub-langs", langs_first(a.lang), "--sub-format", "vtt")],
                           check=True)
        infos = sorted(src.glob("*.info.json"), key=lambda p: p.stat().st_mtime)
        if infos:
            info = json.loads(infos[-1].read_text(encoding="utf-8"))
        audio = next((p for p in sorted(src.glob("*.mp3"), key=lambda p: p.stat().st_mtime, reverse=True)), None)
        if not audio:
            raise SystemExit("yt-dlp produced no mp3 in source/")
    else:
        audio = Path(a.media)
        if not audio.exists():
            raise SystemExit(f"no such audio file: {audio}")
        side = [p for p in (audio.with_suffix(".info.json"), audio.parent / (audio.stem.split(".")[0] + ".info.json")) if p.exists()]
        if audio.resolve().parent != src.resolve():
            shutil.copy2(audio, src / audio.name)
            for p in side[:1]:
                shutil.copy2(p, src / p.name)
            audio = src / audio.name
        # a downloaded recording: the downloader's info.json (title, channel, description) gives Soniox its context
        infos = side[:1] or sorted(src.glob("*.info.json"), key=lambda p: p.stat().st_mtime)
        if infos:
            info = json.loads(infos[-1].read_text(encoding="utf-8"))
            print(f"context from {infos[-1].name}")
    title = a.title or info.get("title") or audio.stem
    # context: what the recording is about, the names and terms it will use
    terms = [t.strip() for t in (a.terms or "").split(",") if t.strip()]
    for f in (run / "doc" / "glossary.yaml",):
        if f.exists():
            terms += [str(e.get("term")) for e in hd.load_yaml_file(f) or [] if isinstance(e, dict) and e.get("term")]
    general = [{"key": k, "value": str(v)} for k, v in (("title", title), ("channel", info.get("channel") or info.get("uploader"))) if v]
    ctx = {"general": general, "text": str(info.get("description") or "")[:6000], "terms": sorted(set(terms))[:300]}
    ctx = {k: v for k, v in ctx.items() if v}
    langs = [x.strip() for x in a.lang.split(",") if x.strip()]
    print(f"Soniox: upload {audio.name} ({audio.stat().st_size // 1024} KB)")
    body, ctype = _multipart("file", audio.name, audio.read_bytes())
    up = _soniox("POST", "/files", key, body, ctype)
    req = {"model": a.model, "file_id": up["id"], "language_hints": langs, "enable_speaker_diarization": True,
           "enable_language_identification": len(langs) > 1, "client_reference_id": run.name[:256]}
    if ctx:
        req["context"] = ctx
    tr = _soniox("POST", "/transcriptions", key, json.dumps(req).encode(), "application/json")
    tid = tr["id"]
    t0 = time.time()
    while True:
        st = _soniox("GET", f"/transcriptions/{tid}", key)
        if st.get("status") in ("completed", "error"):
            break
        if time.time() - t0 > a.wait * 60:
            raise SystemExit(f"Soniox: still {st.get('status')} after {a.wait} min; transcription id {tid}")
        time.sleep(5)
    if st["status"] == "error":
        raise SystemExit(f"Soniox: {st.get('error_type')}: {st.get('error_message')}")
    res = _soniox("GET", f"/transcriptions/{tid}/transcript", key)
    raw = {"request": req, "status": st, "transcript": res}
    (src / "soniox.json").write_text(json.dumps(raw, ensure_ascii=False, indent=1), encoding="utf-8")
    if not a.keep_remote:
        for path in (f"/transcriptions/{tid}", f"/files/{up['id']}"):
            try:
                _soniox("DELETE", path, key)
            except SystemExit as x:
                print("warning:", x)
    return title, langs, req, st, res


def write_transcribe_check(run: Path, raw: dict, turns: list[dict], model: str = "") -> None:
    """work/transcribe-check.md from a saved Soniox result: token text against the words, long silences, short speaker
    flips, low confidence. 'transcribe' writes it; 'transcribe-check <run>' writes it again from source/soniox.json."""
    req, st = raw.get("request") or {}, raw.get("status") or {}
    toks_ = (raw.get("transcript") or {}).get("tokens") or []
    words = soniox_words(toks_)
    langs = req.get("language_hints") or []
    model = model or req.get("model") or ""
    dur = (st.get("audio_duration_ms") or int(words[-1]["end"] * 1000 if words else 0)) / 1000
    a = argparse.Namespace(model=model)
    # self-check: token text against the words, long silences, short speaker flips, low confidence
    joined = "".join(t.get("text") or "" for t in toks_).split()
    out = ["# 전사 자기 점검", "", f"Soniox {a.model}, 언어 힌트 {', '.join(langs)}, 길이 {_sec_hms(dur)}", "",
           f"- 토큰을 이은 낱말 {len(joined)}개, 차례로 옮긴 낱말 {sum(t['words'] for t in turns)}개"
           + ("" if len(joined) == sum(t['words'] for t in turns) else " (다르다: 토큰 나눔을 확인한다)")]
    per = {}
    for w in words:
        per[w["speaker"]] = per.get(w["speaker"], 0) + 1
    out.append("- 화자별 낱말: " + ", ".join(f"Speaker {k} {v}" for k, v in sorted(per.items())))
    gaps = [(words[k]["end"], words[k + 1]["start"]) for k in range(len(words) - 1) if words[k + 1]["start"] - words[k]["end"] >= 5]
    out += ["", "## 5초 넘게 말이 없는 자리", ""] + ([f"- {short_time(_sec_hms(x))}–{short_time(_sec_hms(y))}" for x, y in gaps] or ["- 없음"])
    runs_ = []
    for w in words:
        if runs_ and runs_[-1]["speaker"] == w["speaker"]:
            runs_[-1]["end"], runs_[-1]["n"] = w["end"], runs_[-1]["n"] + 1
            runs_[-1]["text"] += " " + w["w"]
        else:
            runs_.append({"speaker": w["speaker"], "start": w["start"], "end": w["end"], "n": 1, "text": w["w"]})
    flips = [r for k, r in enumerate(runs_) if 0 < k < len(runs_) - 1 and r["end"] - r["start"] < 2.0
             and not (len(r["text"].split()) <= 3 and speech_cue("assent", r["text"]).search(r["text"].strip()))]
    out += ["", "## 2초가 안 되는 화자 전환", "",
            "맞장구일 수도, 화자 분리의 실수일 수도 있다. 녹음을 듣고 틀린 것은 speakers.yaml의 fixes로 고친다.", ""]
    out += [f"- {short_time(_sec_hms(r['start']))} Speaker {r['speaker']}: {r['text'][:60]}" for r in flips] or ["- 없음"]
    low = [w for w in words if w["conf"] < 0.5]
    out += ["", f"## 신뢰도 0.5 미만 낱말 ({len(low)}개)", ""] + [f"- {short_time(_sec_hms(w['start']))} {w['w']}" for w in low[:80]]
    (run / "work").mkdir(parents=True, exist_ok=True)
    (run / "work" / "transcribe-check.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"{len(words)} words, {len(per)} speakers, {len(turns)} turns, {len(flips)} short flips, {len(low)} low-confidence words")


def cmd_transcribe_check(a) -> None:
    run = hd.run_dir(a.run)
    p = run / "source" / "soniox.json"
    if not p.exists():
        raise SystemExit(f"{p} is missing: transcribe-check reads a saved Soniox result (a run made from captions has none)")
    raw = json.loads(p.read_text(encoding="utf-8"))
    words = soniox_words((raw.get("transcript") or {}).get("tokens") or [])
    write_transcribe_check(run, raw, soniox_turns(words, a.turn_words, a.turn_words_max))
    print("-> work/transcribe-check.md")


def cmd_transcribe(a) -> None:
    """A video URL or an audio file -> the recording in source/, a Soniox transcript with speaker diarization
    (raw JSON kept in source/), the transcript text ingest takes, a self-check, then ingest.
    The key comes from the environment variable SONIOX_API_KEY."""
    import os
    import shutil
    import subprocess
    import time
    run = Path(a.run)
    src = run / "source"
    if a.media.lower().endswith("soniox.json"):  # re-cut the turns from a saved transcript, without calling Soniox
        raw = json.loads(Path(a.media).read_text(encoding="utf-8"))
        req, st, res = raw["request"], raw["status"], raw["transcript"]
        raw_ = raw
        infos = sorted(src.glob("*.info.json"))
        info = json.loads(infos[-1].read_text(encoding="utf-8")) if infos else {}
        title = a.title or info.get("title") or run.name
        langs = req.get("language_hints") or []
        again = True
    else:
        if (src / "manifest.json").exists():
            raise SystemExit(f"{src} already holds a source; transcribe into a new run folder")
        title, langs, req, st, res = _soniox_run(a, run, src)
        again = False
    toks_ = res.get("tokens") or []
    words = soniox_words(toks_)
    turns = soniox_turns(words, a.turn_words, a.turn_words_max)
    dur = (st.get("audio_duration_ms") or int(words[-1]["end"] * 1000 if words else 0)) / 1000
    hh, mm, ss = int(dur) // 3600, int(dur) // 60 % 60, int(dur) % 60
    lines = [title, (f"{hh}시간 " if hh else "") + f"{mm}분 {ss}초", ""]  # the length line ASR apps write
    for t in turns:
        lines += [f"{t['label']} {short_time(_sec_hms(t['start']))}", t["text"], ""]
    tx = src / "transcript-soniox.txt"
    tx.write_text("\n".join(lines), encoding="utf-8")
    write_transcribe_check(run, raw_ if again else json.loads((src / "soniox.json").read_text(encoding="utf-8")), turns, a.model)
    print(f"-> {tx.name}, work/transcribe-check.md")
    a.src, a.cuts, a.again = str(tx), None, again
    cmd_ingest(a)


# ================================================================ sentence ends on the page
# The lecture tool puts each sentence of a post on its own line, splitting after '.', '?' or '!'. Media notes
# cite papers and units ('Phys. Rev. X', 'et al.', 'Dr.', '1,000!'), where the mark does not end a sentence.

ABBREV_END = re.compile(r"(?:\b[A-Za-z]{1,4}\.|\d!)$")


def sentence_parts(s: str) -> list[str]:
    """Split a line at sentence ends, but not after a short Latin word with a period (an abbreviation:
    'Phys.', 'al.', 'Dr.', 'e.g.') or a '!' after a digit (a factorial)."""
    parts, a = [], 0
    for m in re.finditer(r"(?<=[.?!])\s+(?=\S)", s):
        head = s[a:m.start()]
        if ABBREV_END.search(head) or (re.search(r"\b[A-Z][a-z]{1,7}\.$", head) and re.match(r"[A-Za-z(]", s[m.end():])
                                       and re.search(r"[가-힣]", s)):
            continue
        parts.append(head)
        a = m.end()
    parts.append(s[a:])
    return parts


def _thread_segments(inner: str):
    segs = []
    for block in re.split(r"<br>\s*", inner):
        for line in (l.strip() for l in block.split("\n")):
            if not line:
                continue
            prot, restore = hd._protect_math(line)
            for part in sentence_parts(prot):
                part = restore(part)
                text = re.sub(r"<[^>]+>", "", part).rstrip()
                segs.append([part, bool(re.search(r"(?:[.?!:\]]|[.?!]\))$", text))])
        if segs:
            segs[-1][1] = True  # an authored <br> (before ①, ②, …) stays a hard break
    return segs


hd._thread_segments = _thread_segments

_lecture_lint = hd.manuscript_lint


def _media_lint(text: str):
    """A quote's original lines are the speaker's words: several sentences may share one orig: line."""
    errs, warns = _lecture_lint(text)
    body = text.split("\n---", 1)[1] if text.startswith("---") else text
    orig_no = {no for no, line in enumerate(body.split("\n"), 1) if re.match(r"\s*(?:orig|en):", line)}
    errs = [e for e in errs if not (re.match(r"line ~(\d+): two sentences", e) and int(re.match(r"line ~(\d+)", e).group(1)) in orig_no)]
    return errs, warns


hd.manuscript_lint = _media_lint

# lecture's calque table is one course's terms (circuit words such as 용량 = capacitance, 버퍼, 경로). A talk can be
# about anything, so media starts from no default calques; a run lists its own in doc/terms.yaml (calque:).
hd.SOURCE_TERM_CALQUES = []
_lecture_load_terms = hd.load_terms


def _media_load_terms(run):
    entries, allows, errs = _lecture_load_terms(run)
    return entries, allows, [e for e in errs if "matches no default calque" not in e]


hd.load_terms = _media_load_terms

_lecture_run_numbers = hd.run_numbers


def _media_run_numbers(run, notes=None):
    """A talk seldom works numbers out. doc/calc.py is optional; when it exists it runs and its asserts must hold,
    but there is no count to reach (a count filled calc.py with meaningless asserts)."""
    p = run / "doc" / "calc.py"
    if not p.exists():
        if notes is not None:
            notes.append("no doc/calc.py: the handout works out no numbers (write one with an assert per worked number when it does)")
        return []
    old = hd.CALC_MIN_ASSERTS
    hd.CALC_MIN_ASSERTS = 0
    try:
        errs = _lecture_run_numbers(run, notes)
    finally:
        hd.CALC_MIN_ASSERTS = old
    if notes is not None:
        notes[:] = [re.sub(r", 1 required\)", ")", x) for x in notes]
    return [e for e in errs if "asserts (at least" not in e]


hd.run_numbers = _media_run_numbers

_lecture_split_commas = hd._split_commas


def _media_split_commas(s: str) -> list[str]:
    """Commas of a list (names, short items) are not places to break a line: a short piece stays with the next one
    while the two still fit a narrow line, so 'A, B, C는 …' does not print one name per line."""
    parts = _lecture_split_commas(s)
    short, fit = limit("comma_piece_em", 12), limit("comma_join_em", 40)
    out = []
    for p in parts:
        if out and hd._em_width(out[-1]) < short and hd._em_width(out[-1] + " " + p) <= fit:
            out[-1] = out[-1] + " " + p
        else:
            out.append(p)
    return out


hd._split_commas = _media_split_commas

# ================================================================ language cues (media/cues.yaml, doc/cues.yaml)

CUES_FILE = HERE / "cues.yaml"
CUES: dict = {}


def load_cues(run: Path | None = None) -> list[str]:
    """The pipeline's cue lists merged with the run's doc/cues.yaml (lists appended, limits replaced).
    Sets CUES and the page regexes the gates use. Returns errors (a pattern that does not compile)."""
    base = hd.load_yaml_file(CUES_FILE) or {}
    errs = []
    extra = {}
    if run is not None and (run / "doc" / "cues.yaml").exists():
        extra = hd.load_yaml_file(run / "doc" / "cues.yaml") or {}
    for top in ("speech", "page"):
        for k, v in (extra.get(top) or {}).items():
            if top == "speech":
                for kk, vv in (v or {}).items():
                    base.setdefault("speech", {}).setdefault(k, {}).setdefault(kk, []).extend(vv or [])
            else:
                base.setdefault("page", {}).setdefault(k, []).extend(v or [])
    base["strength"] = list(base.get("strength") or []) + list(extra.get("strength") or [])
    for e in extra.get("allow") or []:
        if not (isinstance(e, dict) and e.get("word") and str(e.get("why") or "").strip()):
            errs.append(f"cues: allow entries are {{word, why}} (why the word is literal in this topic): {str(e)[:60]}")
    base["allow"] = [e for e in (base.get("allow") or []) + (extra.get("allow") or []) if isinstance(e, dict) and e.get("why")]
    base["limits"] = {**(base.get("limits") or {}), **(extra.get("limits") or {})}
    base["weak_sources"] = list(base.get("weak_sources") or []) + list(extra.get("weak_sources") or [])

    def comp(pats, flags=0, where=""):
        pats = [str(p) for p in pats or []]
        for p in pats:
            try:
                re.compile(p)
            except re.error as x:
                errs.append(f"cues: {where}: '{p}' is not a valid regular expression ({x})")
                return re.compile(r"(?!x)x")
        return re.compile("|".join(f"(?:{p})" for p in pats), flags) if pats else re.compile(r"(?!x)x")

    CUES.clear()
    CUES["speech"] = {lang: {k: comp(v, re.I, f"speech.{lang}.{k}") for k, v in d.items()} for lang, d in (base.get("speech") or {}).items()}
    CUES["page"] = {k: comp(v, 0, f"page.{k}") for k, v in (base.get("page") or {}).items()}
    CUES["weak_sources"] = comp(base["weak_sources"], re.I, "weak_sources") if base["weak_sources"] else None
    CUES["strength"] = []
    for e in base["strength"]:
        if not isinstance(e, dict) or not e.get("said") or not (e.get("strong") or e.get("missing")):
            errs.append(f"cues: strength entries are {{said, strong or missing, advice}}: {str(e)[:60]}")
            continue
        CUES["strength"].append((comp([e["said"]], re.I, "strength.said"),
                                 comp([e["strong"]], 0, "strength.strong") if e.get("strong") else None,
                                 comp([e["missing"]], 0, "strength.missing") if e.get("missing") else None,
                                 str(e.get("advice") or f"'{e['said']}' is weaker than the Korean word")))
    CUES["limits"] = base["limits"]
    CUES["allow"] = base["allow"]
    CUES["note_strength"] = [e for e in base.get("note_strength") or [] if isinstance(e, dict) and e.get("note") and e.get("snippet")]
    g = globals()
    for name, key in (("ASK_RE", "narration"), ("ANSWER_RE", "answer"), ("ATTITUDE_RE", "attitude"),
                      ("CLAIM_VERB_RE", "claim_verb"), ("NARR2_RE", "narration_noun")):
        g[name] = CUES["page"].get(key) or re.compile(r"(?!x)x")
    g["ATTRIB_VERB"] = CUES["page"].get("attrib_verb", re.compile(r"(?!x)x")).pattern
    return errs


def lang_of(text: str) -> str:
    """'ko' when Hangul makes up a third of the letters, else 'en' (the cue lists of that language)."""
    letters = re.findall(r"[^\W\d_]", text)
    if not letters:
        return "en"
    ko = sum(1 for c in letters if "\uac00" <= c <= "\ud7a3")
    return "ko" if ko / len(letters) >= 1 / 3 else "en"


def speech_cue(key: str, text: str, lang: str | None = None):
    """The cue regex of this key for the language of the text (or a regex that never matches)."""
    lang = lang or lang_of(text)
    return (CUES.get("speech", {}).get(lang) or CUES.get("speech", {}).get("en") or {}).get(key) or re.compile(r"(?!x)x")


def limit(key: str, default: float) -> float:
    return float((CUES.get("limits") or {}).get(key, default))


load_cues()


# ================================================================ run files: speakers, ASR table, image manifest

ROLES = {"host": "진행", "guest": "출연", "other": "참여"}
NUM_WORDS = {str(i): w for i, w in enumerate("zero one two three four five six seven eight nine ten".split())}


def toks_pairs(s: str) -> list[tuple[str, str]]:
    """(normalised, original) word pairs: lower case, digits as words, dashes and slashes split."""
    s = s.replace("’", "'").replace("‘", "'")
    s = re.sub(r"[-–—/]", " ", s)
    out = []
    for w in re.findall(r"[^\W_]+(?:'[^\W_]+)*", s):
        w = w.strip("'")
        if w:
            out.append((NUM_WORDS.get(w.lower(), w.lower()), w))
    return out


def toks(s: str) -> list[str]:
    return [n for n, _ in toks_pairs(s)]


def load_asr(run: Path) -> tuple[list[dict], list[str]]:
    p = run / "doc" / "asr.yaml"
    if not p.exists():
        return [], ["doc/asr.yaml missing: the ASR correction table ('[]' when the transcript needs none)"]
    raw = hd.load_yaml_file(p) or []
    errs, out = [], []
    if not isinstance(raw, list):
        return [], ["doc/asr.yaml: a list of '- {asr: <regex>, fix: <corrected form>, ref: <evidence>}'"]
    for e in raw:
        if isinstance(e, dict) and e.get("decide"):
            # a decision on a place where the ASR and the official transcript differ (FORMAT.md 3)
            if e.get("use") not in ("asr", "official") or not str(e.get("why") or "").strip() or not e.get("official"):
                errs.append(f"asr.yaml: decision '{e.get('decide')}' needs official: <its words>, use: asr|official and why")
                continue
            e["_decision"] = True
            if e["use"] == "official":
                e.setdefault("ref", "official transcript")
                e["asr"] = re.escape(str(e["decide"]))
                e["fix"] = str(e["official"])
                e["check"] = e.get("check", False)
            else:
                e["asr"], e["fix"] = re.escape(str(e["decide"])), str(e["decide"])
                e["check"] = False
                e.setdefault("ref", "official transcript (kept the ASR words)")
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
    labels = {str(k): str(v) for k, v in (sp.get("labels") or {}).items() if v not in (None, "?", "")}
    # assign: speakers of turns by number, for captions without speaker labels ('?')
    sp["_assign"] = {}
    turn_label = {t["n"]: t["label"] for t in man.get("sections", [])}
    weak, voice_res = {}, None
    for e in sp.get("assign") or []:
        lab_ = e.get("label")
        try:
            nums = hd.parse_src_ranges(str(e.get("turns") or "")) if e.get("turns") else \
                (sorted(n for n, l in turn_label.items() if l == str(lab_)) if lab_ else [])
        except Exception:
            nums = []
        if lab_ is not None:
            # a label inside a range: only the turns the recognizer gave that label ('Speaker 5' in §17–180)
            nums = [n for n in nums if turn_label.get(n) == str(lab_)]
        by_voice = e.get("speaker") == "voice"
        if not nums or not (by_voice or e.get("speaker") in people) or not str(e.get("why") or "").strip():
            errs.append(f"speakers.yaml assign: each entry is {{turns: '3-5,9', speaker: <person id>, why: <evidence>}}, "
                        f"or {{label: 'Speaker 2', turns: '10-80', speaker: <id or voice>, why: …}}: {str(e)[:60]}")
            continue
        if by_voice:
            # each turn to the nearest seeded voice in work/voice-out.json (bash media/md.sh voice), when the margin is clear
            if voice_res is None:
                vp_ = run / "work" / "voice-out.json"
                voice_res = json.loads(vp_.read_text(encoding="utf-8")) if vp_.exists() else {}
            seeded_ = set(voice_res.get("seeded") or [])
            if not voice_res or not seeded_:
                errs.append("speakers.yaml assign speaker: voice needs work/voice-out.json from 'voice' run with voice:/anchor: "
                            "seeds for each person (an unseeded reference is circular)")
                continue
            vt = {r["n"]: r for r in voice_res.get("turns") or []}
            m_min = float((e.get("margin") if e.get("margin") is not None else None) or 0.05)
            for n in nums:
                r_ = vt.get(n) or {}
                if r_.get("voice") in seeded_ and r_.get("voice") in people and (r_.get("margin") or 0) >= m_min:
                    weak[n] = r_["voice"]
            continue
        if lab_ is not None:
            for n in nums:
                weak[n] = e["speaker"]
            continue
        for n in nums:
            if n in sp["_assign"] and sp["_assign"][n] != e["speaker"]:
                errs.append(f"speakers.yaml assign: turn {n} is given to both {sp['_assign'][n]} and {e['speaker']}; keep one "
                            "(a turn shared by two people is split with fixes: from/to)")
            sp["_assign"][n] = e["speaker"]
    # label-wide and voice entries yield to entries that name their turns
    for n, w in weak.items():
        sp["_assign"].setdefault(n, w)
    lab_turns = {}
    for t in man.get("sections", []):
        lab_turns.setdefault(t["label"], []).append(t["n"])
    for lab in man.get("labels", {}):
        unc = {u.get("turn") if isinstance(u, dict) else u for u in sp.get("uncertain") or []}
        left = [n for n in lab_turns.get(lab, []) if n not in sp["_assign"] and n not in unc]
        if lab not in labels and left:
            if lab == UNLABELED:
                errs.append(f"speakers.yaml: {len(left)} turns have no speaker label (captions); give each its speaker in "
                            f"assign: (first: {_src_text(left[:8])}) or list it as uncertain")
                continue
            errs.append(f"speakers.yaml: label '{lab}' is not mapped (labels: {{'{lab}': <person id>}})")
        elif lab in labels and labels[lab] not in people:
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
    base = sp.get("_assign", {}).get(n) or sp["_labels"].get(man_label, "?")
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
        miss = [k for k in ("what", "shows", "matches_claim", "page", "url", "owner", "license", "retrieved", "why", "credit")
                if not str(e.get(k) or "").strip()]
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
    meta = {}
    ko = []
    for l in (x.strip() for x in it["lines"]):
        mm = re.match(r"^(en|orig|relay|why):\s*(.*)$", l)
        if mm:
            meta.setdefault(mm.group(1), []).append(mm.group(2).strip())
        elif l:
            ko.append(l)
    orig = meta.get("orig", [])
    # orig: the words in the spoken language, one line per sentence (joined); en: one line, kept for English
    en = meta.get("en", []) + ([" ".join(orig)] if orig else [])
    if not ko and orig and not meta.get("en") and lang_of(" ".join(orig)) == "ko":
        ko = list(orig)  # Korean speech: the original lines are the lines shown
    return {"head": m, "arg": it["arg"], "ko": ko, "en": en[0] if len(en) == 1 else None, "n_en": len(en),
            "relay": (meta.get("relay") or [""])[0], "why": (meta.get("why") or [""])[0]}


_CTX: dict = {}  # the run being built: speakers, images, turns (set by build)


def render_quote(it: dict) -> str:
    q = parse_quote(it)
    sp = _CTX.get("speakers") or {}
    who = (q["head"].group("who") if q["head"] else "?")
    person = sp.get("_people", {}).get(who, {})
    t = it.get("_time") or (q["head"].group("t") if q["head"] and q["head"].group("t") else "")
    ko = "\n".join(hd.inline(l) for l in q["ko"])
    en = html_mod.escape(q["en"] or "", quote=False)
    name = str(person.get("ko") or who)
    if q["relay"]:
        name = f"{name}{josa(name, '이', '가')} 옮긴 {q['relay']}의 말"
    name = html_mod.escape(name)
    return ((f'<figure class="pull">\n<blockquote>\n<p>\n{ko}\n</p>\n</blockquote>\n'
            f'<figcaption><span class="who">{name}</span><span class="when">{html_mod.escape(short_time(hms(t)) if t else "")}</span></figcaption>\n')
            + (f'<p class="orig" lang="{lang_of(q["en"] or "")}">“{en}”</p>\n' if q["en"] and toks(" ".join(q["ko"])) != toks(q["en"]) else "")
            + (f'<p class="orig">받아쓰기로만 확인한 말: {html_mod.escape(", ".join(sorted(set(it["_unverified"]))))}</p>\n'
               if it.get("_unverified") else "")
            + '</figure>')


def _with_credit(it: dict) -> dict:
    """The figure caption the reader sees: the writer's line, then the credit and license from the image manifest."""
    figs = _CTX.get("figs") or {}
    imgs = _CTX.get("images") or {}
    f = figs.get(it["arg"])
    e = imgs.get(f["image"]) if f else None
    if not e:
        return it
    lines, done = [], False
    for ln in it["lines"]:
        if not done and ln.strip() and not re.match(r"^\d+\s*\|", ln.strip()):
            mark = {"no": " · 재배포 불가", "unknown": " · 재배포 미확인"}.get(str(e.get("redistribute")), "")
            ln = f"{ln.strip()} · 출처: {e['credit']} ({e['license']}){mark}"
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




def _place_src(doc: dict) -> dict:
    """place ('1.2', '01', '00') -> set of turn numbers its src lists (sections; acts get the union)."""
    out = {}
    for a in doc["acts"]:
        for s in a["sections"]:
            out[s["num"]] = set(s.get("_src") or [])
        out[a["num"]] = set(a.get("_src") or [])
    return out


def quote_gates(doc: dict, man: dict, sp: dict, asr: list[dict], off: dict | None = None) -> tuple[list[str], list[str], int]:
    errs, warns = [], []
    turns = man["sections"]
    by_start = {}
    for t in turns:
        by_start.setdefault(t["start"], []).append(t)
    spans, per_place = [], {}
    nsec = sum(len(a["sections"]) for a in doc["acts"])
    place_src = _place_src(doc)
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
            errs.append(f"{where}: 1–3 Korean lines (the translated line), then one 'en:' or 'orig:' line")
        if q["n_en"] != 1:
            errs.append(f"{where}: the original words are missing or doubled: one 'en:' line, or 'orig:' lines (one per sentence) "
                        "in the spoken language")
            continue
        if any(re.search(r"[\"“”]", l) for l in q["ko"]) or re.search(r"[\"“”]", q["en"]):
            errs.append(f"{where}: no quotation marks inside a quote block (the page adds them)")
        if lang_of(q["en"]) == "ko" and lang_of(" ".join(q["ko"])) != "ko":
            errs.append(f"{where}: the original line is Korean but the shown lines are not")
        nq = CUES["page"]["not_quantity"]   # stage and ordinal names (2상, 9번 염색체, 3차) are names, not quantities
        if re.search(r"\d", nq.sub(" ", q["en"])) or re.search(r"\d", nq.sub(" ", " ".join(q["ko"]))):
            warns.append(f"{where}: a number in a quote; numbers go in the body, a quote carries an attitude or judgement")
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
        # words of the turn skipped inside the quoted stretch: an ellipsis shows the cut; a cut hedge is not allowed
        sm_ = difflib.SequenceMatcher(None, tt[span[0]:span[1]], qt, autojunk=False)
        gaps = [(b1.a + b1.size, b2.a) for b1, b2 in zip(sm_.get_matching_blocks(), sm_.get_matching_blocks()[1:])
                if b2.size and b2.a - (b1.a + b1.size) >= 3]
        for g0, g1 in gaps:
            skipped = " ".join(tt[span[0] + g0:span[0] + g1])
            if speech_cue("hedge", skipped).search(skipped) or speech_cue("condition", skipped).search(skipped):
                errs.append(f"{where}: the line skips '{skipped[:60]}', which hedges or conditions what is quoted; keep it in")
            elif not re.search(r"…|\.\.\.", q["en"]):
                warns.append(f"{where}: the line skips '{skipped[:50]}' without '…'; mark the cut")
        if lang_of(q["en"]) == "ko":
            # a Korean quote of Korean speech shows the original (fillers out), never a polished rewrite in quotation marks
            norm_ = lambda s_: re.sub(r"[\s.,!?…'\"“”‘’]", "", " ".join(w for w in s_.split() if w not in KO_FILLER))
            if q["ko"] and norm_(" ".join(q["ko"])) != norm_(q["en"]):
                errs.append(f"{where}: the shown lines are a rewrite of the Korean words; a quote of Korean speech shows the "
                            "orig: words themselves (fillers may go): drop the rewritten lines, or move the point into the body")
            # Korean orig: lines are shown as they are: every word is the turn's (after asr.yaml); only fillers may go
            ops = difflib.SequenceMatcher(None, tt[span[0]:span[1]], qt, autojunk=False).get_opcodes()
            seg_ = tt[span[0]:span[1]]
            changed = [(" ".join(seg_[i1:i2]), " ".join(qt[j1:j2])) for op, i1, i2, j1, j2 in ops if op in ("replace", "insert")]
            dropped = [w for op, i1, i2, j1, j2 in ops if op == "delete" for k, w in enumerate(seg_[i1:i2], i1)
                       if w not in KO_FILLER and not (k > 0 and seg_[k - 1] == w) and not (k + 1 < len(seg_) and seg_[k + 1] == w)]
            if changed:
                errs.append(f"{where}: the orig: words differ from turn §{t['n']}: " + "; ".join(f"'{b}' for '{a}'" if a else f"'{b}' added"
                            for a, b in changed[:3]) + ". Korean quotes are shown as spoken: correct a mishearing in asr.yaml "
                            "(with ref), otherwise quote the words as they are")
            elif dropped and not re.search(r"…|\.\.\.", q["en"]):
                errs.append(f"{where}: the orig: line leaves out '{' '.join(dropped[:4])}' of turn §{t['n']}; only fillers may go "
                            "silently (mark any other cut with '…')")
        if q["relay"] and lang_of(t["text"]) == "ko":
            ctx_ = " ".join(x["text"] for x in turns if t["n"] - 2 <= x["n"] <= t["n"])
            rs = _ko_stems(q["relay"]) | _anchors(q["relay"], {})
            if rs and not rs & (_ko_stems(ctx_) | _anchors(ctx_, {})):
                errs.append(f"{where}: relay: '{q['relay']}' names no one the turn names; use the turn's own words for whose words "
                            "they are (a mood the speaker describes is their own account, not a relay)")
        src = place_src.get(place) or set()
        if place != "00" and t["n"] not in src:
            errs.append(f"{where}: turn §{t['n']} is not in the src of {place} ({hd.rec_text(sorted(src), man) or 'no src'})")
        segs = turn_segments(t["n"], tt, sp)
        whos = {s[2] for s in segs if s[0] < span[1] and span[0] < s[1]}
        if len(whos) > 1:
            errs.append(f"{where}: the line crosses a change of speaker inside turn §{t['n']} (speakers.yaml fixes)")
        elif whos and who not in whos:
            errs.append(f"{where}: turn §{t['n']} at that point is {', '.join(sorted(whos))}, not {who} (speakers.yaml)")
        if t["n"] in sp.get("_uncertain", {}):
            errs.append(f"{where}: turn §{t['n']} has an uncertain speaker (speakers.yaml uncertain): do not quote it")
        before = " ".join(tt[max(0, span[0] - 10):span[0]])
        m_rel = speech_cue("relay_other", before).search(before)
        if m_rel and not q["relay"]:
            errs.append(f"{where}: the words follow '{m_rel.group(0)}': the speaker is relaying someone else's words. "
                        "Add 'relay: <whose words>' (the page shows '<speaker>가 옮긴 <whose>의 말') or quote another line")
        if off:
            r2 = official_quote_ratio(off, t["n"], span, qt)
            if r2 is None:
                warns.append(f"{where}: the line could not be placed in the official transcript")
            elif r2 < QUOTE_MIN_RATIO:
                errs.append(f"{where}: only {r2:.0%} of the en: words match the official transcript there; where the ASR is noisy, "
                            "write the words as the official transcript has them (needs both)")
        for n2, a2, b2, w2 in spans:
            if n2 == t["n"] and a2 < span[1] and span[0] < b2:
                errs.append(f"{where}: overlaps another quote of turn §{t['n']} ({w2})")
        spans.append((t["n"], span[0], span[1], q["arg"]))
    cap = max(3, round(limit("quote_per_section", 0.7) * nsec))
    if count > cap:
        errs.append(f"{count} quotes for {nsec} sections: at most {cap} (about {limit('quote_per_section', 0.7)} per section), and that "
                    "is a ceiling, not a target: keep the lines whose wording matters")
    for place, k in per_place.items():
        if k > 2:
            errs.append(f"{place}: {k} quotes; at most 2 in one section (or act prologue)")
    if count == 0:
        warns.append("no quotes: a conversation usually has a few lines worth quoting in the speakers' own words")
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
        if cw < MIN_W and str((imgs.get(f.get("image")) or {}).get("no_larger") or "").strip():
            # no larger copy exists (the manifest says where it was looked for): print it smaller rather than not at all
            if float(f.get("width") or 100) > 100 * cw / GOOD_W + 1:
                warns.append(f"figure {name}: the crop is {cw:.0f} px wide and no larger copy exists; print it smaller "
                             f"(figures.yaml width: {int(100 * cw / GOOD_W)} or less)")
        elif cw < MIN_W:
            errs.append(f"figure {name}: the crop is {cw:.0f} px wide (at least {MIN_W}): find a larger copy of the image, or "
                        "say in the manifest where you looked (no_larger:) and print it smaller")
        elif cw < GOOD_W and not str((imgs.get(f.get("image")) or {}).get("no_larger") or "").strip():
            warns.append(f"figure {name}: the crop is {cw:.0f} px wide; under {GOOD_W} px it may look soft in print "
                         "(find a larger copy, or write in the manifest 'no_larger: <where you looked>')")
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


# ================================================================ official transcript (FORMAT.md 2)

OFFICIAL = Path("source") / "reference" / "official-transcript.md"
OFF_SPEAKER = re.compile(r"^\**\s*([A-Z][\w.'’-]*(?: [A-Z][\w.'’-]*){0,3})\s*:\**\s*")
NONVERBAL = re.compile(r"[\[(](laughs?|laughter|laughing|chuckles?|sighs?|inaudible|crosstalk|웃음|한숨)[\])]", re.I)


def load_official(run: Path, sp: dict) -> dict | None:
    """The publisher's speaker-labelled transcript: paragraphs from the first 'Name:' paragraph to the next
    '## ' heading. Returns tokens with their speaker and the non-verbal marks ([laughs])."""
    p = run / OFFICIAL
    if not p.exists():
        return None
    names = {}
    for pid, x in sp.get("_people", {}).items():
        for nm in [x.get("name")] + list(x.get("aka") or []):
            if nm:
                names[str(nm).lower()] = pid
    toks_, who_, orig_, marks, unknown = [], [], [], [], set()
    cur, started = None, False
    for ln in p.read_text(encoding="utf-8").replace("\r\n", "\n").split("\n"):
        s = ln.strip()
        if started and re.match(r"^##\s", s):
            break
        m = OFF_SPEAKER.match(s)
        if m and (m.group(1).lower() in names or s.startswith("*")):
            nm = m.group(1).strip()
            cur = names.get(nm.lower())
            if cur is None:
                unknown.add(nm)
                cur = "?" + nm
            started = True
            s = s[m.end():]
        if not started or not s or s.startswith("#"):
            continue
        s = s.strip("*").strip()
        for piece in NONVERBAL.split(s):
            if NONVERBAL.fullmatch(f"[{piece}]"):
                marks.append((len(toks_), cur, piece.lower()))
                continue
            for n, o in toks_pairs(piece):
                toks_.append(n)
                orig_.append(o)
                who_.append(cur)
    return {"toks": toks_, "who": who_, "orig": orig_, "marks": marks, "unknown": sorted(unknown)}


def align_official(man: dict, asr: list[dict], off: dict) -> None:
    """Align the corrected ASR words with the official words (difflib). Fills off['amap'] (ASR index ->
    official index), off['offset'] (turn -> first ASR index), off['a_turn'] and the opcodes."""
    import difflib
    a_tok, a_turn, a_orig, offset = [], [], [], {}
    for t in man["sections"]:
        offset[t["n"]] = len(a_tok)
        for n, o in toks_pairs(correct(t["text"], asr)):
            a_tok.append(n)
            a_orig.append(o)
            a_turn.append(t["n"])
    sm = difflib.SequenceMatcher(None, a_tok, off["toks"], autojunk=False)
    amap = {}
    for b in sm.get_matching_blocks():
        for k in range(b.size):
            amap[b.a + k] = b.b + k
    off.update(a_tok=a_tok, a_turn=a_turn, a_orig=a_orig, offset=offset, amap=amap, ops=sm.get_opcodes())


def official_window(off: dict, n: int, i: int, j: int, pad: int = 6) -> tuple[int, int] | None:
    g0 = off["offset"].get(n, 0)
    hits = [off["amap"][g] for g in range(g0 + i, g0 + j) if g in off["amap"]]
    if not hits:
        return None
    return max(0, min(hits) - pad), min(len(off["toks"]), max(hits) + pad + 1)


def official_quote_ratio(off: dict, n: int, span: tuple[int, int], qt: list[str]) -> float | None:
    w = official_window(off, n, span[0], span[1], pad=max(6, len(qt) // 2))
    if not w:
        return None
    ratio, _ = match_span(qt, off["toks"][w[0]:w[1]])
    return ratio


def official_speaker_gates(man: dict, sp: dict, asr: list[dict], off: dict) -> list[str]:
    """Every stretch of a turn (after fixes) must have the speaker the official transcript gives it; an
    'uncertain' turn the official transcript attributes must be resolved."""
    errs = []
    people = sp.get("_people", {})
    for nm in off["unknown"]:
        errs.append(f"official transcript speaker '{nm}' is not a person in speakers.yaml (name or aka)")
    for t in man["sections"]:
        tt = toks(correct(t["text"], asr))
        g0 = off["offset"][t["n"]]
        segs = turn_segments(t["n"], tt, sp)
        for i, j, who in segs:
            got = [off["who"][off["amap"][g]] for g in range(g0 + i, g0 + j) if g in off["amap"]]
            if not got:
                continue
            top = max(set(got), key=got.count)
            share = got.count(top) / len(got)
            words = " ".join(tt[i:i + 6])
            if t["n"] in sp.get("_uncertain", {}):
                if share >= 0.8 and top in people:
                    errs.append(f"§{t['n']} ({short_time(t['start'])}) is listed as uncertain but the official transcript gives it to "
                                f"{top}: map it (labels or fixes) and drop it from 'uncertain'")
                continue
            if len(got) >= 4 and share >= 0.6 and top != who:
                errs.append(f"§{t['n']} ({short_time(t['start'])}) '{words}…' is {who} in speakers.yaml but the official transcript "
                            f"gives it to {top}: add a fix (turn {t['n']}, from: '{words}')")
    return errs


# capitalised words that are not names: a sentence start in one transcript is no disagreement on a name
_COMMON = set("""a an and as at be but by do for from go he her here his how i i'd i'll i'm i've if in is it it's its
just like look maybe me model models my no not now of oh ok okay on one or our out right she side so strong such that
that's the their them then there these they this those to two up us was we we're well what when where which who why
will with yeah yes you your ii""".split())


def _overlaps(x: str, y: str) -> bool:
    """One phrase holds the other (tokens), so a decision on 'model weights' covers a difference on 'model'."""
    a, b = toks(x), toks(y)
    return bool(a and b) and (_find(a, b) >= 0 or _find(b, a) >= 0)


def _name_like(w: str) -> bool:
    """An acronym, a word with an inner capital or digit, or a capitalised word that is not a common word."""
    w = w.strip(".,;:!?\"'()[]")
    if not w or not w[:1].isalpha():
        return False
    if re.search(r"[A-Z0-9]", w[1:]) and not w.isupper() or (w.isupper() and len(w) >= 2 and w not in ("II", "OK")):
        return True
    return w[:1].isupper() and w.lower() not in _COMMON


def official_reports(run: Path, man: dict, asr: list[dict], off: dict, doc: dict) -> tuple[list[str], list[str]]:
    """work/official-only.md: passages only the official transcript has (ASR drop-outs), each with a 'use:'
    slot the writer fills; work/official-diff.md: words where the two differ on a name or a capitalised word,
    which asr.yaml must decide. Filled slots survive rebuilds."""
    errs, warns = [], []
    turns = {t["n"]: t for t in man["sections"]}
    covered = set()
    for a in doc.get("acts", []):
        covered |= set(a.get("_src") or [])
        for s in a["sections"]:
            covered |= set(s.get("_src") or [])
    p = run / "work" / "official-only.md"
    keep = {}
    if p.exists():
        cur = None
        for ln in p.read_text(encoding="utf-8").splitlines():
            mb = re.match(r"^all \((.+?)\):\s*(\S.*)$", ln.strip())
            if mb:   # close every slot of one marker with one reason (a speaker's habit)
                bulk[mb.group(1)] = mb.group(2).strip()
                continue
            m = re.match(r"^- \[§(\d+)[^\]]*\] (.+)$", ln)
            if m:
                cur = m.group(2).strip()
            elif cur and ln.strip().startswith("use:"):
                keep[cur] = ln.strip()[4:].strip()
                cur = None
    only, diffs = [], []
    decided = [e for e in asr if e.get("_decision")]
    for op, i1, i2, j1, j2 in off["ops"]:
        if op not in ("insert", "replace"):
            continue
        n = off["a_turn"][min(i1, len(off["a_turn"]) - 1)] if off["a_turn"] else 0
        b_orig = off["orig"][j1:j2]
        a_orig = off["a_orig"][i1:i2]
        if j2 - j1 >= 6 and (i2 - i1) <= 2:
            only.append((n, " ".join(b_orig)))
        elif op == "replace" and 1 <= j2 - j1 <= 4 and 1 <= i2 - i1 <= 4:
            if toks(" ".join(a_orig)) == toks(" ".join(b_orig)) or n not in covered:
                continue  # a difference of case only, or in a turn the handout does not use
            caps = [w for w in a_orig + b_orig if _name_like(w)]
            if caps:
                a_txt, b_txt = " ".join(a_orig), " ".join(b_orig)
                ok = any(_overlaps(a_txt, str(e.get("decide") or "")) and _overlaps(b_txt, str(e.get("official") or ""))
                         for e in decided)
                ok = ok or any(toks(str(e.get("fix"))) == toks(b_txt) for e in asr)
                diffs.append((n, a_txt, b_txt, ok))
    out = ["# 공식 녹취록에만 있는 말", "",
           "빌드가 다시 쓴다. ASR이 놓친 말이다. 각 줄의 use: 뒤에 이 말을 어디에 썼는지(예: 2.1) 또는 'skip: <까닭>'을 적는다.",
           "본문에 쓰는 차례(절 src) 안의 말은 use:가 비면 빌드가 실패한다. 적어 둔 use:는 다음 빌드에도 남는다.", ""]
    for n, txt in only:
        u = keep.get(txt, "")
        t = turns.get(n, {})
        out += [f"- [§{n} {short_time(t.get('start', '00:00:00'))}] {txt}", f"  use: {u}"]
        if not u and n in covered:
            errs.append(f"§{n}: the official transcript has words the ASR missed ('{txt[:50]}…'): "
                        "say in work/official-only.md where they are used or why they are skipped")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(out) + "\n", encoding="utf-8")
    d = ["# ASR과 공식 녹취록이 다른 낱말(이름이나 대문자 낱말)", "",
         "빌드가 다시 쓴다. 정하지 않은 줄은 doc/asr.yaml에 '- {decide: <ASR 말>, official: <공식 말>, use: asr|official, why: …}'로 정한다.", ""]
    open_ = 0
    for n, a_txt, b_txt, ok in diffs:
        d.append(f"- [§{n}] {'정함' if ok else '안 정함'}: ASR '{a_txt}' / 공식 '{b_txt}'")
        open_ += not ok
    (run / "work" / "official-diff.md").write_text("\n".join(d) + "\n", encoding="utf-8")
    if open_:
        warns.append(f"{open_} places where the ASR and the official transcript differ on a name or capitalised word are undecided "
                     "(work/official-diff.md; decide them in asr.yaml)")
    return errs, warns


# ================================================================ manuscript hooks: section src, cut list

_lecture_parse = hd.parse_manuscript


def _src_text(nums: list[int]) -> str:
    nums = sorted(set(nums))
    parts, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        parts.append(str(nums[i]) if i == j else f"{nums[i]}-{nums[j]}")
        i = j + 1
    return ",".join(parts)


def parse_manuscript(text: str) -> dict:
    """The lecture parser, then the media rules: every section has src (turns); an act's src is the union of
    its sections' src; front matter 'cut:' turns (with a why) join 'omit' for the coverage check."""
    doc = _lecture_parse(text)
    errs = doc["errors"]
    man = _CTX.get("man") or {}
    by = {t["n"]: t for t in man.get("sections", [])}
    for a in doc["acts"]:
        union = []
        for s in a["sections"]:
            try:
                s["_src"] = hd.parse_src_ranges(s["attrs"].get("src"))
            except hd.ParseError as e:
                errs.append(f"section {s['num']}: {e}")
                s["_src"] = []
            if a["num"] != "00" and not s["_src"]:
                errs.append(f"section {s['num']}: src=\"…\" missing (the turns this section is written from, e.g. src=\"17-20,24\")")
            union += s["_src"]
            st = [by[n]["start"] for n in s["_src"] if n in by]
            en = [by[n]["end"] for n in s["_src"] if n in by]
            if st and en and not s["attrs"].get("pg"):
                s["attrs"]["pg"] = "녹취 " + time_ranges(s["_src"], man)
        if a["num"] == "00":
            try:
                a["_src"] = hd.parse_src_ranges(a["attrs"].get("src"))
            except hd.ParseError as e:
                errs.append(f"prologue: {e}")
                a["_src"] = []
            continue
        given = a["attrs"].get("src")
        if given:
            try:
                g = sorted(set(hd.parse_src_ranges(given)))
            except hd.ParseError:
                g = []
            if union and g != sorted(set(union)):
                errs.append(f"act {a['num']}: src=\"{given}\" differs from the union of its sections' src ({_src_text(union)}); "
                            "leave the act src out, it is computed")
        if union:
            a["attrs"]["src"] = _src_text(union)
        a["_src"] = sorted(set(union))
    cut = doc["meta"].get("cut") or []
    cut_nums = []
    for c in cut if isinstance(cut, list) else [cut]:
        if not isinstance(c, dict) or not str(c.get("why") or "").strip() or not c.get("turns"):
            errs.append(f"front matter cut: each entry is '- {{turns: \"103-109\", why: <reason>}}', got {str(c)[:50]}")
            continue
        try:
            cut_nums += hd.parse_src_ranges(str(c["turns"]))
        except hd.ParseError as e:
            errs.append(f"front matter cut: {e}")
    if cut_nums:
        omit = str(doc["meta"].get("omit") or "")
        doc["meta"]["omit"] = ",".join(x for x in (omit, _src_text(cut_nums)) if x)
    doc["_cut"] = sorted(set(cut_nums))
    return doc


hd.parse_manuscript = parse_manuscript


# ================================================================ writing gates (STYLE.md 3)



def _names(sp: dict) -> dict:
    """Korean name forms -> person id: the full name and the last word (the surname used after first mention)."""
    out = {}
    for pid, x in sp.get("_people", {}).items():
        ko = str(x.get("ko") or "").strip()
        if ko:
            out[ko] = pid
            out[ko.split()[-1]] = pid
    return out


def _has_name(ln: str, nm: str) -> bool:
    """The name as a word: '황' in '민지 황은' but not in '상황'."""
    return re.search(rf"(?<![가-힣A-Za-z]){re.escape(nm)}(?=[은는이가을를의과와도만에께]|[\s,.)'\"]|$)", ln) is not None


def _bigrams(s: str) -> set:
    s = re.sub(r"[^\w가-힣]", "", s)
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _sim(a: str, b: str) -> float:
    x, y = _bigrams(a), _bigrams(b)
    return 2 * len(x & y) / (len(x) + len(y)) if x and y else 0.0


def _sections_lines(doc: dict):
    for a in doc["acts"]:
        for s in a["sections"]:
            yield a, s, [ln for pl, ln in hd._body_lines({"acts": [{**a, "sections": [s], "items": [], "lead": None}]})]


def writing_gates(doc: dict, man: dict, sp: dict, asr: list[dict], off: dict | None, run: Path) -> tuple[list[str], list[str]]:
    errs, warns = [], []
    names = _names(sp)
    hosts = {pid for pid, x in sp.get("_people", {}).items() if x.get("role") == "host"}
    who_in = {}  # turn -> set of speakers (after fixes)
    for t in man["sections"]:
        tt = toks(correct(t["text"], asr))
        who_in[t["n"]] = {w for _, _, w in turn_segments(t["n"], tt, sp)}
    # dialogue relay narration and attitude marks, every body line
    for place, ln in hd._body_lines(doc):
        if ASK_RE.search(ln) and (ANSWER_RE.search(ln) or "진행자" in ln or any(_has_name(ln, n) for n, p in names.items() if p in hosts)):
            errs.append(f"{place}: the line narrates the conversation ('X가 묻자 Y가 답한다'): the lead asks, the body explains: {ln[:60]}")
    # per section: people named must speak in the section's src; attitude marks need [laughs] in the official transcript
    for a, s, lines in _sections_lines(doc):
        src = set(s.get("_src") or [])
        speakers = set().union(*[who_in.get(n, set()) for n in src]) if src else set()
        for ln in lines:
            for nm, pid in names.items():
                if _has_name(ln, nm) and pid not in speakers and src:
                    errs.append(f"section {s['num']}: '{nm}' is named but does not speak in its src ({_src_text(sorted(src))}): "
                                f"widen src or move the line: {ln[:50]}")
                    break
            if ATTITUDE_RE.search(ln):
                ok = False
                if off and src:
                    ranges = [official_window(off, n, 0, len(toks(correct(by_turn(man, n)["text"], asr))), pad=3) for n in src]
                    for nm, pid in names.items():
                        if _has_name(ln, nm):
                            ok = ok or any(w and w[0] <= k <= w[1] and who == pid and "laugh" in mk
                                           for k, who, mk in off["marks"] for w in ranges)
                if not ok and not off and src:
                    ok = any(NONVERBAL.search(by_turn(man, n)["text"]) for n in src)
                if not ok:
                    errs.append(f"section {s['num']}: an attitude ('웃으며', '농담', …) needs a non-verbal mark of that person in the official "
                                f"transcript (or in the captions when there is none) within the section's src: {ln[:60]}")
    # repetition: prologue vs body, act lead vs section leads, section lead vs its quotes, across acts
    pro = [a for a in doc["acts"] if a["num"] == "00"]
    body = [(a["num"], s["num"], ln) for a, s, lines in _sections_lines(doc) for ln in lines]
    if pro:
        pl = [ln for _, ln in hd._body_lines({"acts": [pro[0]]})]
        for x in pl:
            for an, sn, y in body:
                if len(x) > 20 and _sim(x, y) >= 0.6:
                    warns.append(f"prologue and {sn} say the same thing; point to the section instead of retelling: '{x[:40]}' / '{y[:40]}'")
    for a in doc["acts"]:
        if not a.get("lead"):
            continue
        for s in a["sections"]:
            for x in a["lead"]["lines"]:
                for y in ([s["lead"]["q"]] + s["lead"]["lines"]) if s.get("lead") else []:
                    if _sim(x, y) >= 0.6:
                        warns.append(f"act {a['num']} lead repeats section {s['num']} lead: '{x[:40]}' / '{y[:40]}'")
        for s in [a] + a["sections"]:
            lead = (s.get("lead") or {}).get("lines", [])
            for it in s["items"]:
                if it["type"] != "quote":
                    continue
                kq = " ".join(parse_quote(it)["ko"])
                for x in lead:
                    if _sim(x, kq) >= 0.45:
                        warns.append(f"{s['num']}: the lead gives away the quote '{kq[:30]}…'; let the quote say it")
    seen = {}
    for an, sn, y in body:
        y = re.sub(r"https?://\S+|doi:\S+|\b10\.\d{4,}/\S+", "", y).strip()   # a shared source is not a shared conclusion
        if len(y) < 25:
            continue
        for (an2, sn2), ys in seen.items():
            if an2 == an:
                continue
            for y2 in ys:
                if _sim(y, y2) >= 0.62:
                    warns.append(f"{sn2} and {sn} repeat a conclusion: '{y2[:40]}' / '{y[:40]}'; say it once")
        seen.setdefault((an, sn), []).append(y)
    blines = [ln for _, ln in hd._body_lines(doc)]
    # per post, not per document: a document-wide ratio pushed names off claims and turned them into facts;
    # work/claims.md checks the other direction
    for a, s in [(a, s) for a in doc["acts"] for s in a["sections"]]:
        for p in _paras(s):
            k = sum(1 for ln in p if CLAIM_VERB_RE.search(ln.strip()))
            if len(p) >= 3 and k >= 3 and k / len(p) > limit("claim_verb_post", 0.6):
                warns.append(f"section {s['num']}: {k} of {len(p)} lines of one post end in a saying verb ('~라고 본다/말한다'): "
                             "write the shared background as exposition and keep the name on the speaker's own claims "
                             f"(work/claims.md lists them): {p[0][:40]}")
    # no document-wide name ratio: a name belongs where the source sentence is a view (pair_gates 1 and 21)
    # coverage: every turn is in a section src, the prologue src, omit or cut
    covered = set()
    for a in doc["acts"]:
        covered |= set(a.get("_src") or [])
    try:
        covered |= set(hd.parse_src_ranges(str(doc["meta"].get("omit") or "")))
    except hd.ParseError:
        pass
    left = [t for t in man["sections"] if t["n"] not in covered]
    if left:
        errs.append("turns in no section src, omit or cut: " + ", ".join(f"§{t['n']} {short_time(t['start'])}" for t in left[:12])
                    + (" …" if len(left) > 12 else "") + " (front matter 'cut: - {turns, why}' for content left out on purpose)")
    # causes: every cause sentence has a source (FORMAT.md 4)
    p = run / "work" / "causes.md"
    if p.exists():
        cur, miss = None, []
        for ln in p.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^- \[([^\]]*)\] (.+)$", ln)
            if m:
                cur = (m.group(1), m.group(2))
            elif cur and ln.strip().startswith("source:"):
                v = ln.strip()[7:].strip()
                if not v or (v.startswith("일반 지식") and len(v.split(":", 1)[-1].strip()) < 4):
                    miss.append(cur)
                elif not re.match(r"^(§\d|일반 지식|https?://|paper|논문|arXiv|blog)", v):
                    miss.append(cur)
                cur = None
        for place, s_ in miss:
            errs.append(f"{place}: a cause without a source (work/causes.md): '{s_[:50]}': write 'source: §N', a URL/paper, "
                        "or '일반 지식: <why it is textbook>', or cut the sentence")
    # glossary: one spelling per term
    gp = run / "doc" / "glossary.yaml"
    if gp.exists():
        text = "\n".join(ln for _, ln in hd._body_lines(doc))
        for e in hd.load_yaml_file(gp) or []:
            for av in (e.get("avoid") or []):
                for m in re.finditer(str(av), text):
                    errs.append(f"glossary: '{m.group(0)}' on the page; this handout writes '{e.get('use')}' ({e.get('term')})")
    return errs, warns


# ================================================================ alpha.3 gates (STYLE.md 3, 6, 7)

def _secs(t: str) -> int:
    p = [int(x) for x in str(t).split(":")]
    while len(p) < 3:
        p.insert(0, 0)
    return p[0] * 3600 + p[1] * 60 + p[2]


def _groups(nums: list[int]) -> list[tuple[int, int]]:
    out = []
    for n in sorted(set(nums)):
        if out and n == out[-1][1] + 1:
            out[-1] = (out[-1][0], n)
        else:
            out.append((n, n))
    return out


def _follow_up(q: str, before: str) -> bool:
    """A host question that follows the answer before it (a short probe, or one that picks up the answer's words)
    does not open a new topic."""
    words = re.findall(r"[A-Za-z']+|[가-힣]+", q)
    if len(words) < limit("follow_up_words", 12):
        return True
    def anc(t):
        return {w.lower()[:6] for w in re.findall(r"[A-Za-z]{4,}|[가-힣]{2,}", t)} - {"that", "this", "what", "with", "have", "about", "there"}
    return len(anc(q) & anc(before)) >= 3


def _minutes(nums: list[int], man: dict) -> int:
    by = {t["n"]: t for t in man.get("sections", [])}
    sec = sum(max(0, _secs(by[n]["end"]) - _secs(by[n]["start"])) for n in set(nums) if n in by and by[n].get("end"))
    return max(1, round(sec / 60)) if sec else 0


def media_rec_text(secs: list[int], man: dict) -> str:
    """Act head: the minutes of the turns actually used and their ranges (not first-to-last, which overlaps)."""
    if not secs:
        return ""
    groups = ", ".join(f"§{a}" if a == b else f"§{a}–§{b}" for a, b in _groups(secs))
    m = _minutes(secs, man)
    return f"녹취 {m}분 ({groups})" if m else f"녹취 {groups}"


hd.rec_text = media_rec_text


def time_ranges(nums: list[int], man: dict) -> str:
    by = {t["n"]: t for t in man.get("sections", [])}
    out = []
    for a, b in _groups(nums):
        if a in by and b in by:
            out.append(f"{short_time(by[a]['start'])}–{short_time(by[b]['end'])}")
    return ", ".join(out)




def _attrib(ln: str, names: dict) -> bool:
    if "에 따르면" in ln and any(_has_name(ln, n) for n in names):
        return True
    for n in names:
        if re.search(rf"(?<![가-힣A-Za-z]){re.escape(n)}(?:은|는|이|가)\s", ln) and re.search(ATTRIB_VERB, ln):
            return True
    return False


def _paras(node: dict):
    for it in node["items"]:
        if it["type"] == "para":
            lines = [l.strip() for l in it["lines"] if l.strip() and not re.fullmatch(r"\[[^\]]+\]", l.strip())]
            if lines:
                yield lines


def recording_date(run: Path, man: dict):
    """The recording's date: manifest 'date', else the downloader's info.json (release or upload date)."""
    import datetime
    for v in [man.get("date")] + [None]:
        if v:
            try:
                return datetime.date.fromisoformat(str(v)[:10])
            except ValueError:
                pass
    for p in sorted((run / "source").glob("*.info.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            continue
        for k in ("release_date", "upload_date"):
            v = str(d.get(k) or "")
            if re.fullmatch(r"\d{8}", v):
                return datetime.date(int(v[:4]), int(v[4:6]), int(v[6:]))
    return None


_LETTER_FINAL = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "00000000000111000100000000"))  # L 엘, M 엠, N 엔, R 알 end in a final consonant
_DIGIT_FINAL = dict(zip("0123456789", "1110001110"))   # 영 일 이 삼 사 오 육 칠 팔 구 -> 0 has ㅇ; 1 ㄹ; 3 ㅁ; 6 ㄱ; 7 ㄹ; 8 ㄹ
_DIGIT_FINAL.update({"0": "1", "1": "1", "2": "0", "3": "1", "4": "0", "5": "0", "6": "1", "7": "1", "8": "1", "9": "0"})
_PARTICLE = {"은": ("은", "는"), "는": ("은", "는"), "이": ("이", "가"), "가": ("이", "가"),
             "을": ("을", "를"), "를": ("을", "를"), "과": ("과", "와"), "와": ("과", "와")}


def _final(syl: str) -> bool:
    return "가" <= syl <= "힣" and (ord(syl) - 0xAC00) % 28 != 0


def particle_warnings(doc: dict, run: Path) -> list[str]:
    """'Spirit와' -> 'Spirit과': a particle after a Latin name or a number agrees with the Korean reading. The reading
    comes from glossary.yaml 'ko_reading', or from the letters of an acronym (LLM: 엠) or the last digit (3: 삼)."""
    readings = {}
    gp = run / "doc" / "glossary.yaml"
    if gp.exists():
        try:
            for e in hd.load_yaml_file(gp) or []:
                if isinstance(e, dict) and e.get("term") and e.get("ko_reading"):
                    readings[str(e["term"]).lower()] = str(e["ko_reading"])
        except Exception:
            pass
    out = []
    for place, ln in hd._body_lines(doc):
        for m in re.finditer(r"(?<![A-Za-z0-9.])([A-Za-z][A-Za-z0-9.+-]*|\d+)(은|는|이|가|을|를|과|와)(?![가-힣])", ln):
            w, p = m.group(1).rstrip("."), m.group(2)
            if w.lower() in readings:
                fin, how = _final(readings[w.lower()][-1]), readings[w.lower()]
            elif re.fullmatch(r"[A-Z]{2,6}", w):
                fin, how = _LETTER_FINAL[w[-1]] == "1", "its letters"
            elif w[-1].isdigit():
                fin, how = _DIGIT_FINAL[w[-1]] == "1", "its last digit"
            else:
                continue
            want = _PARTICLE[p][0 if fin else 1]
            msg = (f"{place}: '{w}{p}' -> '{w}{want}' (read by {how}; add ko_reading to glossary.yaml if it is read otherwise)")
            if p != want and msg not in out:
                out.append(msg)
    return out[:10]


def calc_derived_numbers(run: Path) -> set:
    """Numbers doc/calc.py works out by arithmetic (a block whose '# source:' says arithmetic and names no turn):
    they are the document's, not the speaker's, so no recognizer needs to confirm them."""
    p = run / "doc" / "calc.py"
    out = set()
    if not p.exists():
        return out
    for block in re.split(r"\n\s*\n", p.read_text(encoding="utf-8")):
        src = " ".join(re.findall(r"#\s*source:(.*)", block))
        if re.search(r"(?i)arithmetic|산술|계산", src) and not re.search(r"§\d", src):
            for ln in block.splitlines():
                if ln.strip().startswith("assert"):
                    out |= {x.replace(",", "") for x in re.findall(r"\d+(?:[.,]\d+)*", ln)}
    return out


def primary_words(run: Path, man: dict) -> list:
    """The transcript's own words with times: Soniox tokens or the caption words (words.tsv); [] for a text."""
    src = run / "source"
    origin = str(man.get("origin") or "").lower()
    if "soniox" in origin and (src / "soniox.json").exists():
        raw = json.loads((src / "soniox.json").read_text(encoding="utf-8"))
        return [(w["start"], w["w"]) for w in soniox_words(raw["transcript"].get("tokens") or [])]
    if (src / "words.tsv").exists():
        out = []
        for ln in (src / "words.tsv").read_text(encoding="utf-8").splitlines():
            t, _, w = ln.partition("\t")
            try:
                out.append((float(t), w))
            except ValueError:
                pass
        return out
    return []


def confirm_number(d: str, turn: dict, nxt: dict | None, prim: list, other: list, rechecks: list) -> str:
    """'auto: …' when another reading has the same number at the same moment (within 6 s of where the transcript
    says it), else ''. Without word times the whole turn is the window."""
    t0 = _secs(turn["start"])
    t1 = _secs(turn["end"]) if turn.get("end") else (_secs(nxt["start"]) if nxt else t0 + 120)
    at = []
    for i, (t, w) in enumerate(prim):
        if t0 - 2 <= t <= t1 + 2 and re.search(r"\d|[a-z]", w.lower()):
            win = " ".join(x for _, x in prim[max(0, i - 3):i + 4])
            if d in numbers_in(plain_numbers(win)) and (d in numbers_in(w) or not re.search(r"\d", win)):
                at.append(t)
    spans = [(t - 6, t + 6) for t in at] or [(t0 - 5, t1 + 5)]
    where = f" at {short_time(_sec_hms(at[0]))}" if at else ""
    for a, b in spans:
        near = " ".join(w for t, w in other if a <= t <= b)
        if near and d in numbers_in(plain_numbers(near)):
            return f"auto: {getattr(other, 'name', '') or 'second recognizer'} also has {d}{where}"
    for r_at, ws in rechecks:
        if any(a - 15 <= r_at <= b + 15 for a, b in spans) and d in numbers_in(plain_numbers(ws)):
            return f"auto: recheck {short_time(_sec_hms(r_at))} also has {d}"
    return ""


class _Reading(list):
    name = ""


def second_reading(run: Path, man: dict) -> list:
    """Another recognizer's words with times, to confirm numbers: the captions when the transcript came from a
    speech-to-text service, or the speech-to-text words when the run was ingested from captions."""
    src = run / "source"
    origin = str(man.get("origin") or "")
    out = _Reading()
    caps = [p for p in sorted(src.glob("*")) if p.suffix.lower() in (".vtt", ".srt") and p.name != origin]
    sj = src / "soniox.json"
    # only a different recognizer counts: captions against a speech-to-text transcript, or the reverse (a text
    # converted from the same captions would only agree with itself)
    if caps and "soniox" in origin.lower():
        tw, _ = caption_words(caps[0].read_text(encoding="utf-8"))
        out.extend(tw)
        out.name = "captions"
    elif sj.exists() and origin.lower().endswith((".vtt", ".srt")):
        raw = json.loads(sj.read_text(encoding="utf-8"))
        out.extend((w["start"], w["w"]) for w in soniox_words(raw["transcript"].get("tokens") or []))
        out.name = "Soniox"
    return out


def polish_gates(doc: dict, man: dict, sp: dict, asr: list[dict], off: dict | None, run: Path,
                 figs: dict, imgs: dict) -> tuple[list[str], list[str]]:
    errs, warns = [], []
    names = _names(sp)
    people = sp.get("_people", {})
    hosts = {pid for pid, x in people.items() if x.get("role") == "host"}
    by = {t["n"]: t for t in man["sections"]}
    who_in = {}
    for t in man["sections"]:
        who_in[t["n"]] = {w for _, _, w in turn_segments(t["n"], toks(correct(t["text"], asr)), sp)}
    secs = [(a, s) for a in doc["acts"] for s in a["sections"]]

    # 1. attribution density: name + saying verb, or 'X에 따르면'
    total = 0
    for a, s in secs:
        lines = [l for p in _paras(s) for l in p]
        # a view line ('X는 ~로 본다') is attribution the claims check asks for; only narration counts here
        k = sum(_attrib(l, names) and not CUES["page"]["view_verb"].search(l) for l in lines)
        total += k
        for p in _paras(s):
            for nm in {n for n in names}:
                if sum(1 for l in p if _attrib(l, {nm: names[nm]}) ) >= 2:
                    warns.append(f"section {s['num']}: one post names {nm} twice ('{p[0][:30]}…'); name once with the view mood, the "
                                 "post's next view lines carry it")
                    break
    doc["attributions"] = total

    # 2. narration: 'X의 답은', '이 물음은 X가 던진', host line followed by another person's line
    body = list(hd._body_lines(doc))
    for i, (place, ln) in enumerate(body):
        if NARR2_RE.search(ln) and any(_has_name(ln, n) for n in names):
            errs.append(f"{place}: the line narrates the conversation (question, answer): {ln[:60]}")
        if i + 1 < len(body) and body[i + 1][0] == place:
            nxt = body[i + 1][1]
            h = [n for n, p in names.items() if p in hosts and _has_name(ln, n)]
            g = [n for n, p in names.items() if p not in hosts and re.match(rf"{re.escape(n)}(?:은|는|의)\s", nxt)]
            if h and g and CUES["page"]["host_lead"].search(ln):
                warns.append(f"{place}: a host line followed by a guest's answer reads as a transcript: '{ln[:30]}…' / '{nxt[:30]}…'")

    # 3. relayed speech in the body: a host turn that relays the guest ('you said …') is the guest's account
    for a, s in secs:
        relays = [n for n in s.get("_src") or [] if who_in.get(n, set()) & hosts
                  and speech_cue("relay_listener", by[n]["text"]).search(by[n]["text"])]
        if not relays:
            continue
        for ln in [l for p in _paras(s) for l in p]:
            for n, pid in names.items():
                if pid in hosts and re.search(rf"(?<![가-힣]){re.escape(n)}(?:은|는|이|가)\s", ln) and not CUES["page"]["relayed"].search(ln):
                    errs.append(f"section {s['num']}: §{relays[0]} relays the guest's words ('you said …'); the body makes {n} "
                                f"the source: write it as the guest's account ('~라고 했다고 전한다'): {ln[:50]}")
                    break

    # 4. hedges: every hedge in a used guest turn gets a use: slot (work/hedges.md)
    used = set()
    for a in doc["acts"]:
        used |= set(a.get("_src") or [])
    p = run / "work" / "hedges.md"
    keep, bulk = {}, {}
    if p.exists():
        cur = None
        for ln in p.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^- \[§(\d+)[^\]]*\] (.+)$", ln)
            if m:
                cur = m.group(2).strip()
            elif cur and ln.strip().startswith("use:"):
                keep[cur] = ln.strip()[4:].strip()
                cur = None
    out = ["# 말하는 사람의 유보", "",
           "빌드가 다시 쓴다. 본문이 쓰는 차례에서 출연자가 단 유보다. 각 줄의 use: 뒤에 그 유보를 살린 자리(예: 'kept 3.2: ~로 추산한다')나",
           "'not used: <그 말을 본문에 쓰지 않음>', 'filler: <말버릇>'을 적는다. 빈 칸이면 빌드가 실패한다. 적어 둔 use:는 다음 빌드에도 남는다.",
           "한 표지가 그 사람의 말버릇이면 맨 위에 'all (<표지>): <까닭>' 한 줄로 그 표지의 칸을 모두 닫는다(다른 줄은 지우지 않는다).", ""]
    out[2:2] = [f"all ({k}): {v}" for k, v in bulk.items()] + ([""] if bulk else [])
    for n in sorted(used):
        t = by.get(n)
        if not t or not (who_in.get(n, set()) - hosts):
            continue
        txt = correct(t["text"], asr)
        for m in speech_cue("hedge", txt).finditer(txt):
            ctx = txt[max(0, m.start() - 40):m.end() + 50].replace("\n", " ").strip()
            key = f"({m.group(0)}) …{ctx}…"
            u = keep.get(key, "") or (f"all: {bulk[m.group(0)]}" if m.group(0) in bulk else "")
            out += [f"- [§{n} {short_time(t['start'])}] {key}", f"  use: {u}"]
            if not u:
                errs.append(f"§{n}: hedge '{m.group(0)}' has no use: slot in work/hedges.md (kept where, or why not used)")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(out) + "\n", encoding="utf-8")

    # 5. translation strength and 'or': quotes against their en line, body lines against their section's turns
    for place, it in _quote_items(doc):
        q = parse_quote(it)
        ko = " ".join(q["ko"])
        if not q["en"]:
            continue   # quote_gates reports the missing original
        if speech_cue("either", q["en"]).search(q["en"]) and not CUES["page"]["either"].search(ko):
            warns.append(f"quote '{q['arg']}': the original gives alternatives ('or') but the Korean joins both as true; use '-거나'")
        for w in strength_warnings(q["en"], ko):
            warns.append(f"quote '{q['arg']}': {w}")

    # 6. repetition: a lead and the first body line of the same section; one statement made five times
    for a in doc["acts"]:
        for node in [a] + a["sections"]:
            lead = (node.get("lead") or {}).get("lines", [])
            first = next(_paras(node), [])
            for x in lead:
                for y in first[:3]:
                    if _sim(x, y) >= limit("lead_repeat", 0.55):
                        errs.append(f"{node['num']}: the first post repeats the lead ('{y[:40]}'); start where the lead stops")
    # a source in parentheses (URL, site) is not the statement: notes citing one page are not one statement
    flat = [(pl, ln_) for pl, ln_ in ((pl, re.sub(r"\((?:https?://|[^()]*\.[a-z]{2,6}\b)[^()]*\)|https?://\S+", "", ln).strip())
                                       for pl, ln in body) if len(ln_) >= 20]
    seen_warn = set()
    for i, (pl, ln) in enumerate(flat):
        like = [pl2 for j, (pl2, ln2) in enumerate(flat) if j != i and _sim(ln, ln2) >= 0.5]
        if len(like) + 1 >= limit("statement_repeat", 5) and ln[:20] not in seen_warn:
            seen_warn.add(ln[:20])
            warns.append(f"one statement appears {len(like) + 1} times ({', '.join(sorted(set([pl] + like)))}): '{ln[:40]}'; say it once")

    # 7. section topic: a section built from two or more host questions needs join="<why>"; the act lead covers each section
    for a, s in secs:
        qs = [n for n in s.get("_src") or [] if n in by and who_in.get(n, set()) <= hosts and who_in.get(n) and "?" in by[n]["text"]
              and not _follow_up(by[n]["text"], by.get(n - 1, {}).get("text", ""))]
        if len(qs) >= 2 and not str(s["attrs"].get("join") or "").strip():
            errs.append(f"section {s['num']}: its src answers {len(qs)} host questions ({', '.join('§' + str(n) for n in qs)}); "
                        "split it or say why they are one topic with join=\"…\"")
    for a in doc["acts"]:
        if a["num"] == "00" or not a.get("lead"):
            continue
        # the act lead asks the act's question and points at the answer; a run of flat conclusions reads as a summary of
        # the act (and states forecasts as facts). Sections belong to the act's question.
        flat = [x for x in a["lead"]["lines"] if re.search(r"다[.]?$", x.strip()) and not CUES["page"]["stance"].search(x)
                and not any(_has_name(x, nm) for nm in names)]
        if len(flat) > 2:
            warns.append(f"act {a['num']}: the lead states {len(flat)} conclusions flat; ask the act's question and say where the "
                         f"answer lies (forecasts keep the speaker and the mood): {flat[0][:40]}")
        aq = _ko_stems(a["lead"]["q"] + " " + str(a["attrs"].get("summary") or "")) | _anchors(a["lead"]["q"], {})
        for s in a["sections"]:
            sq = (s.get("lead") or {}).get("q", "") + " " + s["title"]
            if aq and not (aq & (_ko_stems(sq) | _anchors(sq, {}))) and len(a["sections"]) > 1:
                warns.append(f"section {s['num']}: its question shares no word with act {a['num']}'s question; it may belong to another "
                             "act (an act answers one question; a different topic can be an act of its own)")

    # 8. images: decorative figures, matches_claim pointing at a section, the considered list
    used_in = {}
    for a in doc["acts"]:
        for node in [a] + a["sections"]:
            for it in node["items"]:
                if it["type"] == "figure":
                    used_in[it["arg"]] = node["num"]
                    f = figs.get(it["arg"]) or {}
                    e = imgs.get(f.get("image")) or {}
                    pointers = [l for l in it["lines"] if re.match(r"^\d+\s*\|", l.strip())]
                    if not pointers and not str(e.get("no_pointers") or "").strip():
                        warns.append(f"figure {it['arg']}: no pointer notes; a figure the text does not read is decoration "
                                     "(add pointers, or say in the manifest 'no_pointers: <what the text uses it for>')")
                    if node["num"] not in str(e.get("matches_claim") or "") and node["num"] != "00":
                        warns.append(f"figure {it['arg']}: matches_claim does not name the section it supports ({node['num']})")
                    if f.get("kind") == "chart" and float(f.get("width") or 100) < limit("chart_width", 60):
                        warns.append(f"figure {it['arg']} (chart): width {f.get('width')}% prints the axis text small; give it {limit('chart_width', 60):.0f}% or more")
    cp = run / "images" / "considered.yaml"
    if imgs and not cp.exists():
        warns.append("images/considered.yaml is missing: list the images on the pages you already cite that you did not use, and why")
    elif cp.exists():
        for e in hd.load_yaml_file(cp) or []:
            if isinstance(e, dict) and "searched" in e:   # the publication search record (FORMAT.md 7), not a candidate
                if not e.get("searched"):
                    errs.append("images/considered.yaml: 'searched:' lists where you searched and what you found")
                continue
            if not isinstance(e, dict) or not str(e.get("why") or "").strip() or not e.get("page"):
                errs.append(f"images/considered.yaml: each entry needs page, what and why, got {str(e)[:50]}")

    # fragments: a line the page would cut at a period that ends no sentence
    for place, ln in body:
        for part in sentence_parts(ln)[1:]:
            if len(re.sub(r"[^가-힣A-Za-z0-9]", "", part)) <= 3:
                warns.append(f"{place}: the page would put '{part}' on a line of its own; reword: {ln[:50]}")

    # 9. quote balance: a guest who spoke 30% of the words has at least one quote of their own
    words = {}
    for t in man["sections"]:
        tt = toks(correct(t["text"], asr))
        for i, j, w in turn_segments(t["n"], tt, sp):
            words[w] = words.get(w, 0) + (j - i)
    allw = sum(words.values()) or 1
    own = {}
    for place, it in _quote_items(doc):
        q = parse_quote(it)
        if q["head"] and not q["relay"]:
            own[q["head"].group("who")] = own.get(q["head"].group("who"), 0) + 1
    for pid, x in people.items():
        pass   # no quote quota per guest: a quote is chosen for its wording (review pass), not to fill a share

    # 10. calc.py: every assert has a source comment in its block
    cpth = run / "doc" / "calc.py"
    if cpth.exists():
        block_src = False
        for i, ln in enumerate(cpth.read_text(encoding="utf-8").splitlines(), 1):
            if not ln.strip():
                block_src = False
                continue
            if "source:" in ln:
                block_src = True
            if ln.strip().startswith("assert") and not block_src:
                errs.append(f"doc/calc.py:{i}: an assert without a 'source:' comment in its block (paper, URL, §N, or 'arithmetic')")

    # 11. numbers in a post attributed to someone must be in that section's turns (or the post is not theirs)
    for a, s in secs:
        src_txt = " ".join(correct(by[n]["text"], asr) for n in s.get("_src") or [] if n in by)
        src_digits = set(re.findall(r"\d+", src_txt.replace(",", "")))
        for p in _paras(s):
            if not any(_attrib(l, names) for l in p):
                continue
            for l in p:
                for d in re.findall(r"\d[\d,]*(?![\d,]*\s?[만억조])", l):
                    d2 = d.replace(",", "")
                    if len(d2) >= 2 and d2 not in src_digits and not re.match(r"(19|20)\d\d$", d2):
                        warns.append(f"section {s['num']}: '{d}' sits in a post attributed to a speaker but is not in the section's "
                                     f"turns; move it to its own post with a note: {l[:40]}")

    # 13. ASR corrections whose only evidence is the context ('ref: context: …'): each place they change in a
    # used turn is listed in work/asr-review.md with a 'heard:' slot (what the recording says there)
    ctx = [e for e in asr if not e.get("_decision") and (re.match(r"(?i)\s*(?:context|문맥)", str(e.get("ref") or ""))
                                                       or e.get("check") is False and not re.search(r"(?i)official|공식", str(e.get("ref") or "")))]
    rp = run / "work" / "asr-review.md"
    if ctx:
        at_start = {t["start"]: t["n"] for t in man["sections"]}
        qtext = {}
        for _, it in _quote_items(doc):
            n_ = at_start.get(it.get("_time"))
            qtext[n_] = qtext.get(n_, "") + " " + (parse_quote(it)["en"] or "").lower()
        heard = {}
        if rp.exists():
            cur = None
            for ln in rp.read_text(encoding="utf-8").splitlines():
                m = re.match(r"^- \[§\d+[^\]]*\] (.+)$", ln)
                if m:
                    cur = m.group(1).strip()
                elif cur and ln.strip().startswith("heard:"):
                    heard[cur] = ln.strip()[6:].strip()
                    cur = None
        out = ["# 문맥만으로 고친 ASR", "",
               "빌드가 다시 쓴다. asr.yaml에서 문맥으로만 정한 교정(check: false, 또는 ref가 'context'로 시작)이 본문이 쓰는 차례에서 바꾼 자리다.",
               "heard: 뒤에 확인한 것을 적는다. 녹음을 들었으면 들린 말('heard: code'), 다시 인식했으면 'recheck MM:SS: <들린 말>'",
               "(md.sh recheck), 들을 수 없으면 'unverifiable: <까닭>'(그 말이 든 인용에 '받아쓰기로만 확인한 말' 표시가 붙는다).",
               "다른 받아쓰기(자막, Soniox)나 recheck 결과에 고친 말이 있으면 빌드가 'auto:'로 채운다. 인용 차례의 칸이 비면 빌드가 실패한다.", ""]
        empty = 0
        other_ = second_reading(run, man)
        rechecks = load_rechecks(run)
        for n in sorted(used):
            t = by.get(n)
            if not t:
                continue
            for e in ctx:
                for m in e["_re"].finditer(t["text"]):
                    snip = t["text"][max(0, m.start() - 30):m.end() + 30].replace("\n", " ")
                    key = f"'{m.group(0)}' -> '{e['_re'].sub(str(e['fix']), m.group(0))}' …{snip}…"
                    h = heard.get(key, "")
                    if h.startswith("auto:"):
                        h = ""
                    fixw = _norm_w(str(e["fix"]))
                    if not h and fixw:
                        t0 = _secs(t["start"])
                        t1 = _secs(t["end"]) if t.get("end") else t0 + 120
                        near = _norm_w(" ".join(w for tt_, w in other_ if t0 - 5 <= tt_ <= t1 + 5))
                        if near and fixw in near:
                            h = f"auto: second recognizer ({other_.name}) has '{e['fix']}'"
                        for at, words in rechecks:
                            if not h and t0 - 5 <= at <= t1 + 5 and fixw in _norm_w(words):
                                h = f"auto: recheck {short_time(_sec_hms(at))} has '{e['fix']}'"
                    out += [f"- [§{n} {short_time(t['start'])}] {key}", f"  heard: {h}"]
                    if h.lower().startswith("unverifiable"):
                        for _, it in _quote_items(doc):
                            if at_start.get(it.get("_time")) == n and str(e["fix"]).lower() in (parse_quote(it)["en"] or "").lower():
                                it.setdefault("_unverified", []).append(str(e["fix"]))
                    if not h:
                        if str(e["fix"]).lower() in qtext.get(n, ""):
                            errs.append(f"§{n} (quoted): the context-only ASR fix '{m.group(0)}' -> '{e['fix']}' has no heard: slot in work/asr-review.md "
                                        "(listen; or 'md.sh recheck <run> MM:SS'; or 'unverifiable: <why>', which marks the quote)")
                        else:
                            empty += 1
        rp.write_text("\n".join(out) + "\n", encoding="utf-8")
        if empty:
            warns.append(f"work/asr-review.md: {empty} context-only ASR fixes in used turns not yet checked by ear (heard:)")

    # 14. numbers heard by one recognizer only: with no official transcript, every number in the body or a quote that
    # comes from the section's turns needs a confirmation (a second recognizer, the speaker's paper, the audio)
    if off is None:
        other = second_reading(run, man)
        np_ = run / "work" / "numbers.md"
        conf = read_confirmed(np_.read_text(encoding="utf-8")) if np_.exists() else {}
        out = ["# 한 인식기만 들은 숫자", "",
               "빌드가 다시 쓴다. 공식 녹취록이 없을 때, 본문과 인용에 쓴 숫자 가운데 그 절의 차례에서 온 것이다.",
               "자동 받아쓰기는 숫자, 단위, 연도를 잘못 듣는다. confirmed: 뒤에 확인한 근거를 적는다:",
               "'paper: <출처>', 'audio MM:SS: <들린 말>', 'recheck …', 'unverified: <까닭>'. 다른 받아쓰기(자막, Soniox, recheck)가",
               "같은 때(±6초)에 같은 수를 들었으면 빌드가 'auto:'로 채운다. unverified는 막지 않고 경고로 센다(인용 속 숫자에는 표시가 붙는다).",
               "계산(calc.py)의 결과가 말한 사람의 정성적 표현과 어긋나면 그 숫자부터 다시 듣는다. 빈 칸이면 빌드가 실패한다.", ""]
        seen_k = set()
        derived = calc_derived_numbers(run)
        prim = primary_words(run, man)
        rechecks_ = load_rechecks(run)
        unverified = 0
        for a_, s in secs:
            src = [n for n in s.get("_src") or [] if n in by]
            spoken = {}
            for n in src:
                for d in numbers_in(plain_numbers(correct(by[n]["text"], asr))):
                    spoken.setdefault(d, []).append(n)
            lines = [l for p in _paras(s) for l in p] + [parse_quote(it)["en"] or "" for it in s["items"] if it["type"] == "quote"]
            for l in lines:
                clean = plain_numbers(re.sub(r"\d+(?:\.\d+)*절|§\d+|\(\d+(?:\.\d+)?절\)", " ", l))
                for d in re.findall(r"\d+(?:[.,]\d+)*", clean):
                    d2 = d.replace(",", "")
                    if d2 not in spoken or d2 in derived or d2 in ("0", "1") \
                            or (len(d2) == 1 and not re.search(re.escape(d) + r"\s?(?:[A-Za-z%°μ]|배|년|개|명|분|초|도|만|억)", clean)):
                        continue
                    n = spoken[d2][0]
                    key = number_key(s["num"], d, n, short_time(by[n]["start"]), l)
                    if key in seen_k:
                        continue
                    seen_k.add(key)
                    c = conf.get(key, "")
                    if not c:
                        c = next((x for x in (confirm_number(d2, by[k], by.get(k + 1), prim, other, rechecks_)
                                              for k in dict.fromkeys(spoken[d2])) if x), "")
                    out += [f"- [{s['num']}] {key}", f"  confirmed: {c}"]
                    if c.lower().startswith("unverified"):
                        unverified += 1
                        for it in s["items"]:
                            if it["type"] == "quote" and d in " ".join(parse_quote(it)["ko"]):
                                it.setdefault("_unverified", []).append(d)
                    if not c:
                        errs.append(f"section {s['num']}: the number '{d}' rests on one recognizer (§{n}); confirm it in work/numbers.md "
                                    "('paper: …', 'recheck …', or 'unverified: <why>')")
        np_.write_text("\n".join(out) + "\n", encoding="utf-8")
        if unverified:
            warns.append(f"work/numbers.md: {unverified} number(s) marked unverified; the reader sees them as the speaker's words only")

    # 15. a 'why' lead needs a cause with a source in that section (work/causes.md)
    cpath = run / "work" / "causes.md"
    cause_secs = set()
    if cpath.exists():
        cur = None
        for ln in cpath.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^- \[([^\]]+)\]", ln)
            if m:
                cur = m.group(1)
            elif cur and ln.strip().startswith("source:") and ln.strip()[7:].strip():
                cause_secs.add(cur.split()[0])
    for a_, s in secs:
        q = (s.get("lead") or {}).get("q", "")
        mech = any(CUES["page"]["mechanism"].search(l) for p in _paras(s) for l in p) or any(
            speech_cue("cause", parse_quote(it)["en"] or "") for it in s["items"] if it["type"] == "quote")
        if re.search(r"왜|까닭|어째서|무엇 때문", q) and s["num"] not in cause_secs and not mech:
            warns.append(f"section {s['num']}: the lead asks why ('{q[:30]}') but the section states no cause with a source; "
                         "explain the mechanism (general knowledge is a source) or ask a different question")

    # 16. (alpha.6) the why: kind prefix is gone: the reader review asks what a paraphrase would lose (REVIEW.md)

    # 17. a figure plan per act: an act with no figure says why (nofig="…")
    for a_ in doc["acts"]:
        if a_["num"] == "00":
            continue
        has = any(it["type"] == "figure" for node in [a_] + a_["sections"] for it in node["items"])
        if not has and not str(a_["attrs"].get("nofig") or "").strip():
            errs.append(f"act {a_['num']}: no figure; find one (the speaker's papers and talks, photos of the thing discussed) "
                        "or say why none fits with nofig=\"…\"")

    # 12. glossary: a Korean 'use' form makes the original word an error outside parentheses
    gp = run / "doc" / "glossary.yaml"
    if gp.exists():
        gl = [e for e in hd.load_yaml_file(gp) or [] if isinstance(e, dict)]
        for e in gl:
            use, term = str(e.get("use") or ""), str(e.get("term") or "")
            longer = [str(x.get("term")) for x in gl if str(x.get("term") or "") != term and term.lower() in str(x.get("term") or "").lower()]
            if re.search(r"[가-힣]", use) and re.fullmatch(r"[A-Za-z][A-Za-z -]+", term):
                for place, ln in body:
                    spans = [(x.start(), x.end()) for lt in longer for x in re.finditer(re.escape(lt), ln, re.I)]
                    for m in re.finditer(rf"(?<![A-Za-z(-]){re.escape(term)}(?![A-Za-z-])", ln, re.I):
                        if any(a <= m.start() and m.end() <= b for a, b in spans):
                            continue  # part of a longer glossary term (a device or method name)
                        pre = ln[:m.start()]
                        if pre.count("(") > pre.count(")") or pre.count("$") % 2 == 1:
                            continue  # the original in parentheses or inside a formula
                        errs.append(f"glossary: '{m.group(0)}' in {place}; this handout writes '{use}' (the original only in parentheses)")
    return errs, warns



# ================================================================ alpha.4: gates paired with the failure their fix creates

def strength_warnings(said: str, ko: str) -> list[str]:
    out = []
    for en_re, strong, missing, why in CUES["strength"]:
        m = en_re.search(said)
        if not m:
            continue
        if strong is not None and strong.search(ko) and not CUES["page"]["soft"].search(ko):
            out.append(f"'{m.group(0)}': {why}")
        elif missing is not None and not missing.search(ko):
            out.append(f"'{m.group(0)}': {why}")
    return out


ANCHOR_STOP = {"the", "and", "for", "that", "this", "with", "from", "are", "was", "were", "you", "they", "but", "not",
               "have", "has", "its", "our", "can", "will", "just", "like", "very", "also", "into", "then", "than"}


def _anchors(s: str, gloss: dict) -> set:
    """Words a Korean line and the English it renders share: Latin words, numbers, and glossary terms."""
    out = {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9+-]{1,}", s)}
    out |= set(re.findall(r"\d+(?:\.\d+)?", s))
    for use, term in gloss.items():
        if use and use in s:
            out |= {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9+-]{1,}", term)}
    return {w for w in out if w not in ANCHOR_STOP and (len(w) >= 3 or w.isupper() or w.isdigit())}


KO_STOP = set("그리고 그래서 그런데 하지만 그러니까 이것 그것 저것 이거 그거 우리 저희 여기 거기 이제 정말 진짜 지금 그냥 이렇게 그렇게 "
              "어떻게 무엇 뭔가 사람 경우 정도 때문 생각 이런 그런 저런 아주 너무 조금 많이 사실 부분 이번 다음 처음 가장 계속".split())
KO_JOSA = re.compile(r"(?:으로써|으로서|에서는|에서도|이라는|이라고|으로는|에게서|에서|에게|으로|부터|까지|처럼|보다|이나|에는|에도|와는|과는|"
                     r"라는|라고|은|는|이|가|을|를|의|에|와|과|도|만|로|나|요)$")
KO_VERBAL = re.compile(r"(?:다|요|니다|어요|아요|죠|지요|고|는데|니까|어서|아서|면|지만|으며|하는|되는|하고|해서|했던|하던|된|한|할|될|던)$")


def _ko_base(s: str) -> str:
    """Hangul syllables without their final consonant (낚싯 -> 낚시): a compound's ㅅ and the like."""
    return "".join(chr(0xAC00 + (ord(c) - 0xAC00) // 28 * 28) if "가" <= c <= "힣" else c for c in s)


def _ko_like(a: str, b: str) -> bool:
    """Two Korean stems that share their first two syllables once final consonants are set aside (낚시 / 낚싯대)."""
    if not (re.match(r"[가-힣]{2}", a) and re.match(r"[가-힣]{2}", b)):
        return False
    return a[0] == b[0] and _ko_base(a[:2]) == _ko_base(b[:2])


KO_FILLER = {"그", "이", "저", "뭐", "어", "음", "아", "이제", "인제", "막", "그냥", "뭔가", "그런", "요", "네", "예", "지금", "좀", "약간", "그러니까", "이렇게"}


def _ko_stems(s: str) -> set:
    """Korean content words, particles off and verb forms dropped, cut to four syllables (compounds vary)."""
    out = set()
    for w in re.findall(r"[가-힣]{2,}", s):
        if KO_VERBAL.search(w) and not KO_JOSA.search(w):
            continue
        w2 = KO_JOSA.sub("", w)
        if len(w2) >= 2 and w2 not in KO_STOP:
            out.add(w2[:4])
    return out


def _sentences(text: str, size: int = 25) -> list[str]:
    """Sentences; text without punctuation (captions) is cut into overlapping windows of about 'size' words."""
    out = []
    for x in sentence_parts(re.sub(r"\s+", " ", text)):
        w = x.split()
        if len(w) < 4:
            continue
        if len(w) <= 1.6 * size:
            out.append(x.strip())
        else:
            out += [" ".join(w[k:k + size]) for k in range(0, len(w) - size // 2, size * 4 // 5)]
    return out


def claim_pairs(doc: dict, man: dict, sp: dict, asr: list[dict], run: Path) -> list[tuple]:
    """Each body line with the source sentence (in its section's turns) it most likely renders.
    English sources: shared Latin words, numbers and glossary terms weighted by rarity; Korean sources: bigram
    similarity. Returns (section, post lines, line index, sentence, turn, score)."""
    gloss = {}
    gp = run / "doc" / "glossary.yaml"
    if gp.exists():
        for e in hd.load_yaml_file(gp) or []:
            if isinstance(e, dict) and e.get("use") and e.get("term") and lang_of(str(e["use"])) == "ko":
                gloss[str(e["use"])] = str(e["term"])
    by = {t["n"]: t for t in man["sections"]}
    out = []
    for a in doc["acts"]:
        # the act's lead (and the prologue's own posts) are paired against the act's turns too
        act_node = {"num": a["num"], "_src": a.get("_src") or [], "lead": a.get("lead"),
                    "items": a["items"] if a["num"] == "00" else []}
        for s in [act_node] + a["sections"]:
            sents = []
            for n in s.get("_src") or []:
                if n in by:
                    sents += [(n, x) for x in _sentences(correct(by[n]["text"], asr))]
            if not sents:
                continue
            ko_src = lang_of(" ".join(x for _, x in sents[:20])) == "ko"
            df = {}
            anc = []
            # a sentence that carries a view, hearsay, example or condition marker pairs on less shared wording: a
            # line that drops the marker usually rewrites the rest too
            marked = [ko_src and any(speech_cue(k_, x, "ko").search(x) for k_ in ("claim", "hearsay", "example", "condition", "predict"))
                      for _, x in sents]
            for n, x in sents:
                aa = _anchors(x, {}) if not ko_src else (_anchors(x, {}) | _ko_stems(x))
                anc.append(aa)
                for w in aa:
                    df[w] = df.get(w, 0) + 1
            lead_ = [x.strip() for x in (s.get("lead") or {}).get("lines") or [] if x.strip() and not x.strip().endswith("?")]
            intro_ = [[x.strip() for x in it.get("lines") or [] if x.strip()] for it in s["items"] if it["type"] == "intro"]
            for p in ([lead_] if lead_ else []) + list(_paras(s)) + [x for x in intro_ if x]:
                for i, ln in enumerate(p):
                    cands = []
                    if ln.startswith("|") or ln.startswith("?"):
                        continue
                    if ko_src:   # shared content words weighted by rarity, as for English (bigram similarity found few pairs)
                        la = _anchors(ln, {}) | _ko_stems(ln)
                        for (n, x), aa, mk in zip(sents, anc, marked):
                            common = la & aa
                            sc = sum(1 / df[w] for w in common)
                            if (len(common) >= 3 and sc >= limit("ko_pair_score", 1.0)) or \
                                    (mk and len(common) >= 2 and sc >= limit("ko_marked_pair_score", 0.6)):
                                cands.append((sc, n, x, common))
                    else:
                        la = _anchors(ln, gloss)
                        if not la:
                            continue
                        for (n, x), aa in zip(sents, anc):
                            common = la & aa
                            sc = sum(1 / df[w] for w in common)
                            if len(common) >= 2 or sc >= 0.75:
                                cands.append((sc, n, x, common))
                    if cands:
                        top = max(c[0] for c in cands)
                        # near-ties: the line may render any of them; the checks look at each
                        out.append((s, p, i, sorted([c for c in cands if c[0] >= 0.8 * top], key=lambda c: -c[0])[:4]))
    return out


def _scoped(sent: str, m, common, span: int = 15):
    """The marker governs the line only when a shared word follows it within a clause's reach."""
    if m is None:
        return None
    if common is None:
        return m
    after = [w.lower().strip(".,?!") for w in sent[m.end():].split()[:span]]
    if lang_of(sent) == "ko":
        # Korean ends a clause on its marker ('…줄어드는 것 같아요', '…라고들 하더라고요'): the words it governs come
        # before it; a marker that opens the clause ('만약에 …', '예를 들면 …') governs the words after it
        after += [w.strip(".,?!") for w in sent[:m.start()].split()[-span:]]
        return m if any(any(c == w or c in w or (len(w) >= 2 and w in c) for w in after) for c in common) else None
    return m if any(any(c == w or (len(c) > 3 and c in w) for w in after) for c in common) else None


def number_key(sec: str, d: str, n: int, at: str, line: str) -> str:
    """The key of a number in work/numbers.md. The line excerpt is cut and then stripped: a key that ended in a space
    was written with it but read back without it, so its confirmed: line never matched."""
    return f"{sec} '{d}' (§{n} {at}): {line.strip()[:60].rstrip()}"


def read_confirmed(text: str) -> dict:
    """work/numbers.md -> {key: confirmed value}; the build's own 'auto:' findings are made again each time."""
    conf, cur = {}, None
    for ln in text.splitlines():
        m = re.match(r"^- \[[^\]]+\] (.+)$", ln)
        if m:
            cur = m.group(1).strip()
        elif cur and ln.strip().startswith("confirmed:"):
            v = ln.strip()[10:].strip()
            if not v.startswith("auto:"):
                conf[cur] = v
            cur = None
    return conf


def review_quotes(ans: str) -> list[str]:
    """The quoted parts of a review answer: one quote, or several ('"…" / "…"'); unquoted, the whole answer."""
    qs = [a or b for a, b in re.findall(r'"([^"]+)"|“([^”]+)”', ans)] or [ans]
    # several sentences joined by ' / ' inside one pair of quotes are checked one by one too
    return [p.strip() for q in qs for p in q.split(" / ") if p.strip()]


def measure_conflicts(lines: list[str]) -> list[tuple[str, list[str]]]:
    """Nouns given two or more decimal values ('규모 7.6', '규모 7.5') that may be one measure stated two ways. Not a
    conflict: thresholds ('규모 3.0 이상'), values whose own qualifier differs ('기상청 규모 7.6, 모멘트 규모 7.5'),
    values on lines about different years (different events), or a line that names the scale or definition."""
    vals = {}
    for ln in lines:
        years = frozenset(re.findall(r"(?<!\d)(?:1[0-9]|20)\d\d(?=년|\b)", ln))
        for m_ in re.finditer(r"(?<![가-힣])(?:([가-힣A-Za-z]{2,})\s)?([가-힣]{2,4}) (\d+\.\d+)(?![\d–-])(\s?(?:이상|이하|미만|초과|부터|까지|안팎))?", ln):
            if m_.group(4):
                continue
            q_ = m_.group(1) or ""
            if re.search(r"(?:은|는|이|가|을|를|의|에|에서|로|으로|도|와|과|만)$", q_):
                q_ = ""   # a subject or object word before the noun is not a scale's name
            old_ = vals.setdefault(m_.group(2), {}).get(m_.group(3))
            # a value said twice keeps the years of all its lines (one line may name the year, another not)
            vals[m_.group(2)][m_.group(3)] = (old_[0], old_[1] or q_, old_[2] | years) if old_ else (ln, q_, years)
    out = []
    for noun, vv in vals.items():
        if len(vv) < 2:
            continue
        quals = [q for _, q, _ in vv.values()]
        if all(quals) and len(set(quals)) == len(quals):
            continue
        yrs = [y for _, _, y in vv.values()]
        if all(yrs) and len(set(yrs)) == len(yrs):
            continue
        if any(re.search(rf"{noun}[^.]{{0,12}}(?:\(|[A-Za-z]{{1,3}}\b)|척도|기준으로|정의", ln) for ln, _, _ in vv.values()):
            continue
        out.append((noun, list(vv)))
    return out


KO_PARTICLE = r"(?:의|은|는|이|가|을|를|에|에서|로|으로|도|와|과|만|까지|부터)$"


def self_corrections(text: str) -> list[tuple[str, str]]:
    """Words a speaker corrects at once ('원자의, 아니 원자핵의 1만분의 1', 'three, sorry, four'): (said first, meant)."""
    out = []
    pats = [r"([^\s,.…]+)\s*[,.…]*\s*(?:아니|아니요|아니고|아니 그러니까|아 아니|정정하면|정확히는)\s*[,.…]*\s*([^\s,.…?]+)",
            r"([^\s,.…]+),?\s+(?:sorry|I mean|no,|rather|correction)\s*,?\s+([^\s,.…?]+)"]
    for pat in pats:
        for m in re.finditer(pat, text):
            old, new = (re.sub(KO_PARTICLE, "", x) for x in (m.group(1), m.group(2)))
            if not old or not new or old == new:
                continue
            nw_ = set(NUM_WORDS.values()) | {"eleven", "twelve", "twenty", "thirty", "forty", "fifty", "hundred", "thousand", "million", "billion"}
            num = (re.fullmatch(r"[\d,.]+[%a-zA-Z가-힣]{0,3}", old) and re.fullmatch(r"[\d,.]+[%a-zA-Z가-힣]{0,3}", new)) or \
                (old.lower() in nw_ and new.lower() in nw_)
            kin = len(old) >= 2 and len(new) >= 2 and (old[0] == new[0] or old in new or new in old)
            if num or kin:
                out.append((old, new))
    return out


def superlative_conflict(line: str, rows: list[tuple[str, float]]) -> str | None:
    """A superlative ('2상이 가장 낮다') against every row of the source's table [(label, value)]: the row the line
    names must be the extreme one. Returns the row that beats it, or None."""
    m = re.search(r"(?:가장|제일|최고로|최저로)\s*(높|낮|많|적|크|작|길|짧)|(최고|최저|최대|최소)|\b(highest|lowest|largest|smallest|most|least)\b", line)
    if not m or len(rows) < 2:
        return None
    w = next(x for x in m.groups() if x)
    low = w in ("낮", "적", "작", "짧", "최저", "최소", "lowest", "smallest", "least")
    head = line[:m.start()]
    def label_hit(lb):
        toks_ = [t for t in re.findall(r"[A-Za-z]+|\d+|[가-힣]+", lb) if t.lower() not in ("phase", "the", "of")]
        return any(re.search(rf"(?<![\d]){re.escape(t)}(?![\d])", head) for t in toks_ if t)
    named = [r for r in rows if label_hit(r[0])]
    if len(named) != 1:
        return None
    lb, v = named[0]
    beat = [r for r in rows if r is not named[0] and ((r[1] < v) if low else (r[1] > v))]
    return f"{beat[0][0]} {beat[0][1]:g}" if beat else None


def table_rows(notes_line: str) -> list[tuple[str, float]]:
    """A notes.md 'table:' line ('table: "Phase 1 70%" | "Phase 2 33%" | "Phase 3 25-30%"') -> [(label, value)]; a range
    counts by its middle."""
    m = re.search(r"table:\s*(.+)$", notes_line)
    if not m:
        return []
    rows = []
    for part in re.split(r"\s*\|\s*", m.group(1)):
        part = part.strip().strip("\"“”'")
        nums = re.findall(r"\d+(?:\.\d+)?(?:\s?[–-]\s?\d+(?:\.\d+)?)?\s?%?", part)
        if not nums:
            continue
        lastn = nums[-1]
        vals = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", lastn)]
        label = part[:part.rfind(lastn.strip())].strip(" :—-")
        if label and vals:
            rows.append((label, sum(vals) / len(vals)))
    return rows


# a site named in words ('영문 위키백과', 'Wikipedia') stands for its domain
SITE_WORDS = [(r"위키백과|[Ww]ikipedia", "wikipedia.org")]


def _src_keys(t):
    """A note's sources: URLs (and their hosts), bare domains (nssdc.gsfc.nasa.gov) and author citations ('Hecht 외')."""
    keys = [u.rstrip(".,;)") for u in re.findall(r"https?://[^\s)'\"”]+", t)]
    keys += [re.sub(r"^www\.", "", re.match(r"https?://([^/]+)", u).group(1)) for u in keys if re.match(r"https?://([^/]+)", u)]
    keys += [d for d in re.findall(r"(?<![\w.@])(?:[a-z0-9-]+\.)+[a-z]{2,6}(?![\w.])", re.sub(r"https?://\S+", " ", t))
             if re.search(r"\.(?:org|gov|com|edu|int|net|io|[a-z]{2})$", d) and not re.fullmatch(r"(?:[a-z]\.)+[a-z]{1,2}", d)]
    keys += [m_.group(1) for m_ in re.finditer(r"\b([A-Z][A-Za-z-]{2,})(?: 외| et al\.?| and [A-Z])", t)]
    keys += [m_.group(1) for m_ in re.finditer(r"(?<![가-힣])([가-힣]{2,4})(?: 외|·[가-힣]{2,4})", t)]
    # a named journal, agency or outlet with a year ('Nature 2021', 'Reuters 2026-01-21')
    keys += [m_.group(1) for m_ in re.finditer(r"\b([A-Z][A-Za-z&.]{2,}(?: [A-Z][A-Za-z&.]+){0,3}),? (?:19|20)\d\d\b", t)]
    # an institution's own release or page named in words ('한빛연구원 보도자료', 'Example Institute press release')
    keys += [m_.group(1) for m_ in re.finditer(r"([가-힣A-Za-z]{2,}(?:연구원|연구소|기상청|[가-힣]{1,4}청|대학교|학회|재단|Institute|Survey|Agency))"
                                              r"\s?(?:의\s)?(?:보도자료|발표|자료|누리집|press release)", t)]
    keys += [dom for pat, dom in SITE_WORDS if re.search(pat, t)]
    return keys


def snippets_for(keys: list[str], notes_lines: list[tuple[str, list[str]]]) -> list[str]:
    """Saved source words for a note's source keys. A URL or domain key matches a notes.md line with that URL or
    domain; a name key ('Geology', 'sciencedaily', '박충선') matches a notes.md line that names it as a word."""
    out = []
    for k in keys:
        k = k.rstrip("/").lower()
        for ln, sn in notes_lines:
            lk = [x.rstrip("/").lower() for x in _src_keys(ln)]
            if any(k2 == k or k2.endswith(k) or k.endswith(k2) for k2 in lk) or \
                    ("." not in k and "/" not in k and re.search(rf"(?<![\w가-힣]){re.escape(k)}(?![\w가-힣])", ln.lower())):
                out += sn
    return out


def pair_gates(doc: dict, man: dict, sp: dict, asr: list[dict], off: dict | None, run: Path,
               figs: dict, imgs: dict) -> tuple[list[str], list[str]]:
    """Each 'reduce X' gate has a partner that catches what its easy fix breaks (FORMAT.md 8):
    fewer names -> claims become facts or lose their conditions; fewer warnings about topics -> too many small
    sections; hedge and lead slots -> sentences about hedges and pointers instead of content."""
    errs, warns = [], []
    names = _names(sp)
    by = {t["n"]: t for t in man["sections"]}
    stance, cond_ko = CUES["page"]["stance"], CUES["page"]["condition"]

    # 1. claim as fact, condition lost, strength: body lines against the source sentence they render
    rows = ["# 주장과 조건", "",
            "빌드가 다시 쓴다. 본문 줄과 그 줄이 옮긴 것으로 보이는 원문 문장(같은 절의 차례)이다. 원문은 생각, 예측,",
            "조건을 표시했는데 본문 줄이 그 사람도, 전망의 어투(~로 본다, ~할 것이다, ~할 수 있다)도, 조건도 없이 평서문으로",
            "쓴 곳을 적는다. 이름을 지워 말한 사람 표시를 줄이면 여기 걸린다. 고치거나, check: 뒤에 까닭을 적는다",
            "('wrong pair: 다른 문장을 옮겼다', 'fact: <출처>로 확인한 사실'). 적어 둔 check:는 다음 빌드에도 남는다.", ""]
    flagged = 0
    seen_ln = set()
    cp_ = run / "work" / "claims.md"
    keep = {}
    if cp_.exists():
        cur = None
        for x in cp_.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^- \[[^\]]+\] (.+)$", x)
            if m:
                cur = m.group(1).strip()
            elif cur and x.strip().startswith("check:"):
                keep[cur] = x.strip()[6:].strip()
                cur = None
    for s, p, i, cands in claim_pairs(doc, man, sp, asr, run):
        a0, b0 = i, i   # a sentence may run over several lines ('…에너지가,' / '…보다 크다.')
        while a0 > 0 and not re.search(r"[.?!]$", p[a0 - 1]):
            a0 -= 1
        while b0 < len(p) - 1 and not re.search(r"[.?!]$", p[b0]):
            b0 += 1
        ln = " ".join(p[a0:b0 + 1])
        said_claim = said_cond = None
        for sc, n, sent, common in cands:
            said_claim = next((m for m in list(speech_cue("claim", sent).finditer(sent)) + list(speech_cue("predict", sent).finditer(sent))
                                + list(speech_cue("record", sent).finditer(sent)) if _scoped(sent, m, common)), None)
            said_cond = next((m for m in speech_cue("condition", sent).finditer(sent) if _scoped(sent, m, common)), None)
            if said_claim or said_cond:
                break
        else:
            sc, n, sent, common = cands[0]
        lang = lang_of(sent)
        owned = stance.search(ln) or any(_has_name(ln, nm) for nm in names) or CUES["page"]["speaker_ref"].search(ln) \
            or any(any(_has_name(x, nm) for nm in names) and stance.search(x) for x in p[:a0])
        notes = []
        if said_claim and not owned:
            if speech_cue("record", sent).search(said_claim.group(0)):
                notes.append(f"'{said_claim.group(0)}': the speaker reports a record (who decided, signed, found, when); verify it "
                             "(check: verified <URL>) or give it to the speaker")
            else:
                notes.append(f"'{said_claim.group(0)}': the original is a view or forecast; the line states it as fact")
        if said_cond and not cond_ko.search(ln) and not any(cond_ko.search(x) for x in p[max(0, a0 - 1):a0]):
            notes.append(f"'{said_cond.group(0)}': the original has a condition the line drops")
        said_ex = next((m for m in speech_cue("example", sent).finditer(sent) if _scoped(sent, m, common)), None)
        if said_ex and not (CUES["page"].get("example") or cond_ko).search(ln) and not stance.search(ln):
            notes.append(f"'{said_ex.group(0)}': the original gives it as an example or a supposition; the line states it as fact")
        notes += [w for w in strength_warnings(sent, ln) if not (said_claim and said_claim.group(0) in w)]
        hs = speech_cue("hearsay", sent).search(sent)
        if hs and _scoped(sent, hs, common) and not CUES["page"]["hearsay"].search(ln) and not stance.search(ln):
            notes.append(f"'{hs.group(0)}': the speaker passes on what others say or recalls it; the line gives it as fact or as "
                         "the speaker's own estimate ('~라고들 한다', '~로 기억한다')")
        hosts_ = {pid for pid, x in sp.get("_people", {}).items() if x.get("role") == "host"}
        tw_ = {w for _, _, w in turn_segments(n, toks(correct(by[n]["text"], asr)), sp)}
        # a pronoun ('그는', '그에 따르면') points at the last name before it; the source turn should be that person's
        if re.search(r"(?:^|\s)그(?:는|의|가|에 따르면|에게|도)\s", ln) and not any(_has_name(ln, nm) for nm in names):
            prev_nm = None
            for x in reversed(p[:a0]):
                hit = [(x.rfind(nm), nm) for nm in names if _has_name(x, nm)]
                if hit:
                    prev_nm = max(hit)[1]
                    break
            if prev_nm and tw_ and names[prev_nm] not in tw_:
                notes.append(f"'그' points at {prev_nm} (the last name before it), but the source turn §{n} is "
                             f"{', '.join(sorted(tw_))}'s; name the speaker")
        # the speaker passes on what they read or saw (a web page, an article): the line makes it the speaker's own
        rs_ = speech_cue("relay_source", sent).search(sent)
        if rs_ and any(_has_name(ln, nm) for nm in names) and re.search(r"(?:비유|말|설명|주장|강조)한다|본다", ln) \
                and not re.search(r"기사|홈페이지|자료|보도|책|논문|에 따르면|읽|봤", ln):
            notes.append(f"'{rs_.group(0)}': the speaker passes on something they read or saw; say whose it is "
                         "(the article, the site) or verify it")
        host_names = [nm for nm, pid in names.items() if pid in hosts_]
        if tw_ and tw_ <= hosts_ and (speech_cue("relay_other", sent).search(sent) or speech_cue("hearsay", sent).search(sent)
                                       or speech_cue("hedge", sent).search(sent) or speech_cue("claim", sent).search(sent)) \
                and not any(_has_name(ln, nm) for nm in host_names) and not re.search(r"진행자|host", ln) \
                and not CUES["page"]["hearsay"].search(ln):
            notes.append(f"the source sentence is the host's (§{n}: passed on, guessed or a view); the line states it as fact. "
                         "Give it to the host, verify it (check: verified <URL>), or cut it")
        nxt = by.get(n + 1)
        if tw_ and tw_ <= hosts_ and nxt and len(toks(nxt["text"])) <= limit("assent_words", 8) \
                and speech_cue("assent", nxt["text"]).search(nxt["text"].strip()):
            notes.append(f"the words are the host's summary (§{n}); the guest only agreed (§{n + 1}: '{nxt['text'].strip()[:30]}'). "
                         "Give the summary to the host, or write that the guest agreed")
        if notes:
            flagged += 1
            who = ", ".join(sorted({w for _, _, w in turn_segments(n, toks(correct(by[n]["text"], asr)), sp)}))
            if ln in seen_ln:
                continue
            seen_ln.add(ln)
            c = keep.get(ln, "")
            rows += [f"- [{s['num']}] {ln}", f"  원문 §{n} {short_time(by[n]['start'])} ({who}): {sent[:220]}"]
            rows += [f"  - {x}" for x in notes] + [f"  check: {c}"]
            if not c:
                warns.append(f"section {s['num']}: {notes[0]} (§{n}): {ln[:50]} (work/claims.md)")
    (run / "work").mkdir(exist_ok=True)
    (run / "work" / "claims.md").write_text("\n".join(rows + ["", f"{flagged} line(s)."]) + "\n", encoding="utf-8")

    # 2. size: acts, sections by the recording's length; one-post and short sections are merge candidates
    used = sorted({n for a in doc["acts"] for n in (a.get("_src") or [])})
    # the recording the handout uses: cut and omitted turns (a Q&A corner on another topic) do not count
    used_set = set(used)
    mins = sum(max(0.0, (_secs(t.get("end") or t["start"]) or 0) - (_secs(t["start"]) or 0)) for t in man["sections"]
               if t["n"] in used_set) / 60 if man.get("sections") else 0
    nacts = sum(1 for a in doc["acts"] if a["num"] != "00")
    nsec = sum(len(a["sections"]) for a in doc["acts"] if a["num"] != "00")
    if mins:
        amax = max(2, math.ceil(mins / limit("act_minutes", 10)))
        smax = max(3, math.ceil(mins / limit("section_minutes", 3.3)))
        if nacts > amax or nsec > smax:
            warns.append(f"size: {nacts} acts and {nsec} sections for {mins:.0f} minutes (at most about {amax} and {smax}, STYLE.md 8): "
                         "merge sections that answer one question; a short topic is a post in a neighbouring section")
    for a in doc["acts"]:
        for s in a["sections"]:
            posts = list(_paras(s))
            nlines = sum(len(p) for p in posts)
            if a["num"] != "00" and (len(posts) <= 1 or nlines < limit("short_section_lines", 5)):
                warns.append(f"section {s['num']}: {len(posts)} post(s), {nlines} body lines: a merge candidate (STYLE.md 8)")

    # 3. sentences about a hedge, and lines that point at a place instead of saying the content
    for place, ln in hd._body_lines(doc):
        if CUES["page"]["meta_hedge"].search(ln):
            warns.append(f"{place}: a sentence about a hedge; carry it in the Korean mood ('~로 본다', '~쯤', '~일 것이다'): {ln[:50]}")
        if CUES["page"]["pointer"].search(ln):
            warns.append(f"{place}: the line points at a place ('below', 'this section's quote') instead of saying it: {ln[:50]}")
    for a in doc["acts"]:
        for node in [a] + a["sections"]:
            ld = node.get("lead") or {}
            for x in [ld.get("q", "")] + list(ld.get("lines", [])):
                if x and (CUES["page"]["pointer"].search(x) or CUES["page"]["meta_hedge"].search(x)):
                    warns.append(f"{node['num']}: the lead points at a place or a hedge instead of answering: {x[:50]}")

    # 4. asr.yaml decisions the body contradicts: a word the decision rejected is still in that section
    for e in asr:
        if not e.get("_decision") or e.get("use") != "official":
            continue
        rejected = {w for w in re.findall(r"[A-Za-z][A-Za-z0-9-]{1,}", str(e.get("decide") or ""))} - \
                   {w for w in re.findall(r"[A-Za-z][A-Za-z0-9-]{1,}", str(e.get("official") or ""))}
        rejected = {w for w in rejected if w.lower() not in ANCHOR_STOP}
        if not rejected:
            continue
        for a in doc["acts"]:
            for s in a["sections"]:
                if not any(n in by and str(e.get("decide")) in by[n]["text"] for n in s.get("_src") or []):
                    continue
                for ln in [l for p in _paras(s) for l in p]:
                    hit = [w for w in rejected if re.search(rf"(?<![A-Za-z]){re.escape(w)}(?![A-Za-z])", ln)]
                    if hit:
                        warns.append(f"section {s['num']}: asr.yaml chose '{e.get('official')}' over '{e.get('decide')}', "
                                     f"but the body still says '{hit[0]}': {ln[:50]}")

    # 5. quotes follow the official transcript where it differs from the ASR
    if off:
        for place, it in _quote_items(doc):
            if "_time" not in it:
                continue
            q = parse_quote(it)
            qt = toks(correct(q["en"], asr))
            t = next((x for x in man["sections"] if x["start"] == it["_time"]), None)
            if not t:
                continue
            tt = toks(correct(t["text"], asr))
            r, span = match_span(qt, tt)
            w = official_window(off, t["n"], span[0], span[1], pad=max(6, len(qt) // 2)) if span else None
            if not w:
                continue
            ow = set(off["toks"][w[0]:w[1]])
            joined = "".join(off["toks"][w[0]:w[1]])
            extra = [x for x in qt if x not in ow and x not in joined]
            if extra:
                warns.append(f"quote '{q['arg']}': '{' '.join(extra[:5])}' is not in the official transcript there; "
                             "write the official words where the ASR is noisy")

    # 6. join: host questions far apart in one section are two topics
    for a in doc["acts"]:
        for s in a["sections"]:
            if not str(s["attrs"].get("join") or "").strip():
                continue
            src = [n for n in s.get("_src") or [] if n in by]
            if src and _secs(by[max(src)]["start"]) - _secs(by[min(src)]["start"]) > 60 * limit("join_gap_minutes", 10):
                warns.append(f"section {s['num']}: join= ties turns {short_time(by[min(src)]['start'])} and "
                             f"{short_time(by[max(src)]['start'])}, more than {limit('join_gap_minutes', 10):.0f} minutes apart; split it")

    # 7. figures spread over the recording: acts with no figure hold at most half the used time
    tot = _minutes(used, man) or 1
    bare = [a for a in doc["acts"] if a["num"] != "00" and str(a["attrs"].get("nofig") or "").strip()]
    bare_min = sum(_minutes(list(a.get("_src") or []), man) for a in bare)
    if bare and bare_min / tot > limit("nofig_share", 0.5):
        warns.append(f"acts with no figure ({', '.join(a['num'] for a in bare)}) hold {bare_min} of {tot} minutes: "
                     "look again (curves the speakers drew, figures from their papers, openly licensed reproductions) "
                     "and list what you looked at in images/considered.yaml with 'act:'")
    cp = run / "images" / "considered.yaml"
    seen_acts = {str(e.get("act")) for e in (hd.load_yaml_file(cp) or []) if isinstance(e, dict) and e.get("act")} if cp.exists() else set()
    miss = [a["num"] for a in bare if a["num"] not in seen_acts]
    if miss:
        warns.append(f"nofig acts {', '.join(miss)}: images/considered.yaml lists no candidate with act: for them")

    # 8. a glossary term used before the line that explains it
    gp = run / "doc" / "glossary.yaml"
    if gp.exists():
        body = [ln for _, ln in hd._body_lines(doc)]
        for e in hd.load_yaml_file(gp) or []:
            if isinstance(e, dict) and e.get("define") is False and re.fullmatch(r"[A-Z0-9][A-Za-z0-9-]{1,9}", str(e.get("use") or "")) \
                    and not str(e.get("why") or "").strip() and any(re.search(rf"(?<![A-Za-z]){re.escape(str(e['use']))}", ln) for ln in body):
                warns.append(f"glossary '{e['use']}': define: false on an abbreviation; say at its first use what it is and does "
                             "(a reader outside the field does not know it), or give why: the reader knows it")
            if not isinstance(e, dict) or not e.get("use") or e.get("define") is False:
                continue
            use, term = str(e["use"]), str(e.get("term") or "")
            pat = rf"(?<![A-Za-z가-힣]){re.escape(use)}"
            hits = [i for i, ln in enumerate(body) if re.search(pat, ln)]
            defs = [i for i in hits if re.search(pat + r"(?:\([^)]*\))?(?:은|는|이란|란|이라는 것은)\s", body[i])
                    and re.search(r"(?:이다|뜻한다|가리킨다|말한다|부른다|일이다|것이다)[.]?$", body[i])
                    or (term and re.search(pat + r"\s?\(" + re.escape(term), body[i], re.I))]
            if hits and defs and hits[0] < defs[0]:
                warns.append(f"glossary: '{use}' is used before the line that explains it: {body[hits[0]][:50]}")
            if e.get("define") is True:
                # a term the page defines: the definition is checked against a reference definition (a textbook, an agency)
                ref = str(e.get("define_ref") or "")
                if not ref.strip():
                    errs.append(f"glossary '{use}': define: true needs define_ref: the reference definition and its source "
                                "('\"…\" — textbook / agency URL'); the page's definition is checked against it")
                elif defs:
                    rq = " ".join(re.findall(r"[\"“]([^\"”]+)[\"”]", ref)) or ref
                    shared = (_ko_stems(rq) | _anchors(rq, {})) & (_ko_stems(body[defs[0]]) | _anchors(body[defs[0]], {}))
                    if len(shared - {use.lower(), use}) < 2:
                        warns.append(f"glossary '{use}': the page's definition shares little with define_ref; check it: {body[defs[0]][:50]}")

    # 10. a cause cited to a turn: the turn has a causal word and shares a word with the sentence (work/causes.md)
    cpath = run / "work" / "causes.md"
    if cpath.exists():
        gloss = {}
        if gp.exists():
            gloss = {str(e["use"]): str(e.get("term") or "") for e in (hd.load_yaml_file(gp) or [])
                     if isinstance(e, dict) and e.get("use") and lang_of(str(e["use"])) == "ko"}
        cur = None
        for x in cpath.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^- \[([^\]]+)\] (.+)$", x)
            if m:
                cur = (m.group(1), m.group(2).strip())
                continue
            if not (cur and x.strip().startswith("source:")):
                continue
            src = x.strip()[7:].strip()
            sec, sent = cur
            cur = None
            if not src or re.match(r"(?:일반 지식|general|논문|paper|https?:)", src, re.I):
                continue
            nums = [int(v) for v in re.findall(r"§(\d+)", src.split("(")[0] if "(" in src else src)] or [int(v) for v in re.findall(r"§(\d+)", src)]
            nums = [n for n in nums if n in by]
            if not nums:
                continue
            said = " ".join(correct(by[n]["text"], asr) for n in nums)
            causal = speech_cue("cause", said).search(said)
            sent_ = re.sub(r"\d+(?:\.\d+)?절|§\d+", " ", sent)
            la = _anchors(sent_, gloss)
            sa = _anchors(said, {})
            if lang_of(said) == "ko":   # Korean turns: compare Korean words and the glossary's Korean forms too
                la |= _ko_stems(sent_) | {u[:4] for u in gloss if u in sent_}
                sa |= _ko_stems(said)
            # word forms differ (placement / place, LLM / LLMs): a shared stem of five letters counts
            # and an acronym matches its spelled-out words (LLM / large language models)
            initials = "".join(w[0] for w in re.findall(r"[a-z]+", said.lower()))
            shared = {w for w in la if any(w == v or (len(w) >= 4 and len(v) >= 4 and w[:5] == v[:5]) or _ko_like(w, v) for v in sa)
                      or (len(w) >= 3 and w.isalpha() and w.rstrip("s") in initials)} if la else None
            analogy = CUES["page"]["analogy"].search(sent)   # an analogy explains by likeness, not by cause
            if analogy and shared:
                continue
            if (not causal and not analogy) or shared == set():
                why = "says no 'because/so/that's why'" if not causal else f"shares none of {', '.join(sorted(la)[:4])}"
                warns.append(f"causes.md [{sec}]: the cited turn {', '.join('§' + str(n) for n in nums)} {why}; cite the turn that "
                             f"states this cause, or general knowledge, or cut it: {sent[:50]}")

    # 13. the floor: each claim the handout relays has the textbook mechanism under it, planned in
    # work/mechanisms.md (claim -> mechanism -> source -> where on the page) and visible on the page
    mp = run / "work" / "mechanisms.md"
    secs_ = [(a, s) for a in doc["acts"] for s in a["sections"]]
    # the floor the outline lists for a section ('floor: 혈액 응고, 비타민 K' / '바닥: …'): each item is explained on the page
    olines_ = (run / "work" / "outline.md").read_text(encoding="utf-8").splitlines() if (run / "work" / "outline.md").exists() else []
    floor_of = {}
    for a, s in secs_:
        for x in _outline_block(olines_, s["num"]).splitlines():
            mf = re.search(r"(?:floor|바닥)\s*:\s*(.+)", x)
            if mf:
                ftxt = re.split(r"[.。]\s|\s(?:그림|인용|figure|quote|chain|사슬)\s*:", mf.group(1))[0]
                floor_of.setdefault(s["num"], []).extend(t.strip(" .") for t in re.split(r"[,，;、/]|\s→\s", ftxt) if t.strip(" ."))
    for a, s in secs_:
        pg_ = _section_page_text(s)
        for item in floor_of.get(s["num"], []):
            st_ = _ko_stems(item) | _anchors(item, {})
            if st_ and not any(w in pg_ or w.lower() in pg_.lower() for w in st_ if len(w) >= 2):
                errs.append(f"work/outline.md {s['num']}: the floor item '{item[:30]}' is not explained on the page; explain it "
                            "(what it is and how it works) or take it off the floor list")
    if not mp.exists():
        warns.append("work/mechanisms.md is missing: for each claim the handout relays, write the textbook mechanism under it, "
                     "its source and where the page explains it (WRITE.md 2)")
    else:
        ments, cur = [], None
        for ln in mp.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^- \[([^\]]+)\]\s*(claim|none):\s*(.*)$", ln.strip())
            if m:
                cur = {"sec": m.group(1).split()[0], "kind": m.group(2), "claim": m.group(3).strip()}
                ments.append(cur)
            elif cur and re.match(r"^\s+(mechanism|source|where):", ln):
                k, _, v = ln.strip().partition(":")
                cur[k] = v.strip().strip("'\"")
        have = {e["sec"] for e in ments}
        planned = [e for e in ments if e["kind"] == "claim"]
        if ments and not planned and len(secs_) >= 2 and not floor_of:
            errs.append("work/mechanisms.md plans no mechanism at all (every item is none): the floor plan is the point of the "
                        "step. Write each claim's mechanism at textbook-concept level (what happens and why, no synthesis, "
                        "reagents or procedures, WRITE.md 3), and keep 'none: <why>' for sections that relay no claim")
        elif ments and len(planned) * 2 < len([e for e in ments if e["sec"] != "00"]):
            warns.append(f"work/mechanisms.md plans a mechanism for {len(planned)} of {len(ments)} items; most sections relay "
                         "claims: plan their mechanisms at textbook-concept level (WRITE.md 3)")
        miss = [s["num"] for a, s in secs_ if s["num"] not in have and sum(len(p) for p in _paras(s)) >= 4]
        if miss:
            warns.append(f"work/mechanisms.md has no line for section(s) {', '.join(miss[:10])}{' …' if len(miss) > 10 else ''}: "
                         "name the mechanism under each claim, or '- [N] none: <why>' when the section relays no claim")
        page_of = {s["num"]: re.sub(r"\s+", " ", " ".join(l for p in _paras(s) for l in p) + " " +
                                    " ".join(" ".join(it.get("lines") or []) for it in s["items"] if it["type"] in ("note", "figure")))
                   for a, s in secs_}
        for e in ments:
            if e["kind"] == "none":
                s_ = next((s for a, s in secs_ if s["num"] == e["sec"]), None)
                said_ = " ".join(correct(by[n]["text"], asr) for n in (s_ or {}).get("_src") or [] if n in by)
                mc = speech_cue("cause", said_).search(said_) if said_ else None
                if mc and not floor_of.get(e["sec"]):
                    errs.append(f"work/mechanisms.md [{e['sec']}] none: the section's turns give causes ('{mc.group(0)}'); plan the "
                                "mechanism under them (none is for a section that relays no claim). If the plan cannot be written "
                                "(a tool refusal), list the section's floor in outline.md ('floor: A, B') and explain them on the page")
                continue
            if not e.get("mechanism") or not e.get("source"):
                warns.append(f"work/mechanisms.md [{e['sec']}] '{e['claim'][:40]}': needs mechanism: and source: (general knowledge or a paper)")
                continue
            if re.search(r"(?i)general|일반 지식|교과서", e["source"]) and \
                    re.search(r"\b[A-Z][A-Za-z0-9-]*[A-Z0-9][A-Za-z0-9-]*\b|\b[A-Z][a-z]{3,}\b", e["mechanism"] + " " + e["claim"]):
                warns.append(f"work/mechanisms.md [{e['sec']}] '{e['claim'][:40]}': a device or a named thing needs its own paper as "
                             "the source (the speaker's or collaborators' first); a general word can mean another thing there")
            w_ = re.sub(r"\s+", " ", e.get("where") or "")
            mstem = {x for x in (_ko_stems(e["mechanism"]) | _anchors(e["mechanism"], {})) if len(x) >= 2}
            if w_ and mstem and not any(x in w_ or x.lower() in w_.lower() for x in mstem):
                warns.append(f"work/mechanisms.md [{e['sec']}] '{e['claim'][:40]}': the where: phrase shares no word with the "
                             "mechanism: the page explains something else there; quote the line that explains this mechanism")
            if not w_ or w_ not in page_of.get(e["sec"], ""):
                warns.append(f"work/mechanisms.md [{e['sec']}] '{e['claim'][:40]}': the mechanism is not on the page "
                             f"('where:' quotes a phrase of section {e['sec']} that explains it)")

    # 14. Latin letters crowding the Korean (a gate that pushed settled Korean words out shows up here)
    lat = han = 0
    for ln in [ln for _, ln in hd._body_lines(doc)] + [" ".join(it.get("lines") or []) for a, s in secs_ for it in s["items"]
                                                        if it["type"] in ("note", "figure")]:
        ln = re.sub(r"https?://\S+|\b10\.\d{4,}/\S+|(?:[a-z0-9-]+\.)+[a-z]{2,6}\b", " ", ln)   # sources are not prose
        lat += len(re.findall(r"[A-Za-z]", ln))
        han += len(re.findall(r"[가-힣]", ln))
    _CTX["latin_share"] = round(lat / max(1, lat + han), 3)
    if lat + han and lat / (lat + han) > limit("latin_share", 0.2):
        warns.append(f"Latin letters are {lat / (lat + han):.0%} of the body letters: write settled Korean words in Korean "
                     "(STYLE.md 5); keep Latin for names and terms Korean has no word for")

    # 14b. a glossary that keeps a Latin word where a settled Korean word exists (rover over 로버): usually the trace
    # of a banned-word gate; the run's allow list is the way out, not the Latin form
    gp_ = run / "doc" / "glossary.yaml"
    if gp_.exists():
        try:
            gl_ = hd.load_yaml_file(gp_) or []
        except Exception:
            gl_ = []
        for e in gl_ if isinstance(gl_, list) else []:
            if not isinstance(e, dict):
                continue
            use, av = str(e.get("use") or ""), [str(x) for x in (e.get("avoid") or [])]
            ko_av = [x for x in av if re.search(r"[가-힣]", x) and not re.search(r"[?*+()\[\]\\]", x)]
            if use and not re.search(r"[가-힣]", use) and ko_av and not e.get("why") \
                    and not re.fullmatch(r"[A-Z0-9][A-Z0-9-]*[A-Z0-9]", use):   # an acronym: its Korean 'avoid' is an ASR form
                warns.append(f"glossary.yaml '{e.get('term')}': uses the Latin '{use}' and avoids the Korean '{ko_av[0]}'; a settled "
                             "Korean word stays Korean (STYLE.md 5): use it, add it to doc/cues.yaml allow if a banned list "
                             "blocks it, or give why:")

    # 15. a table that repeats the paragraph before it (filler)
    def _cw(t):
        return {w[:3] for w in re.findall(r"[가-힣]{2,}|[A-Za-z]{3,}|\d+", t)}
    for a, s in secs_:
        prev = None
        for it in s["items"]:
            if it["type"] != "para":
                continue
            ls = [l.strip() for l in it["lines"] if l.strip()]
            if ls and all(l.startswith("|") for l in ls):
                tw = _cw(" ".join(re.sub(r"^\|?[-:| ]+\|?$", "", l) for l in ls[1:]))
                if prev and len(tw) >= 8 and len(tw & prev) / len(tw) >= limit("table_repeat", 0.6):
                    warns.append(f"section {s['num']}: the table repeats the paragraph before it ({len(tw & prev)}/{len(tw)} words); "
                                 "keep one of them")
            elif ls:
                prev = _cw(" ".join(ls))

    # 16. an old recording: plans, missions, products and predictions may have changed since; notes.md lists them
    # under 'since:' and the page says what happened in a note
    rec = recording_date(run, man)
    if rec:
        import datetime
        age = (datetime.date.today() - rec).days
        if age > limit("since_days", 365):
            notes_t = (run / "work" / "notes.md").read_text(encoding="utf-8") if (run / "work" / "notes.md").exists() else ""
            if not re.search(r"(?im)^\W*since\b", notes_t):
                warns.append(f"the recording is from {rec.isoformat()} ({age // 30} months ago): list in work/notes.md under "
                             "'since:' what has happened to the plans, missions, products and predictions it mentions")
            since_blk = re.split(r"(?im)^\W*since\b[^\n]*\n", notes_t, maxsplit=1)
            if len(since_blk) == 2:
                for x in since_blk[1].split("\n"):
                    if re.match(r"\s*#", x) or (x.strip() and not re.match(r"\s*[-*]", x) and not x.startswith(" ")):
                        break
                    if re.match(r"\s*[-*]\s+\S", x) and not _src_keys(x) and not re.search(r"(?i)searched|찾아본 곳|검색", x):
                        warns.append(f"work/notes.md since: '{x.strip()[2:50]}' gives no source; cite where it is recorded, or, "
                                     "for 'nothing found', where you searched ('searched: …')")
            plan = CUES["page"]["plan"]
            for a, s in secs_:
                hits = [l for p in _paras(s) for l in p if plan.search(l) and not re.search(r"(?:았|었|였|했|됐)다[.]?$", l)]
                nt = " ".join(" ".join(it.get("lines") or []) for it in s["items"] if it["type"] == "note")
                if hits and not re.search(r"이후|뒤에|그 뒤|since|지금은|현재|20\d\d년", nt):
                    warns.append(f"section {s['num']}: a plan or prediction from a {rec.year} recording, with no note on what "
                                 f"happened since: {hits[0][:60]}")

    # 17. a controversy named on the page (or in the turns) needs both sides with a source each
    contro_ko, contro_en = CUES["page"]["controversy"], CUES["speech"]["en"]["controversy"]
    for a, s in secs_:
        body_ = " ".join(l for p in _paras(s) for l in p)
        turns_ = " ".join(by[n]["text"] for n in s.get("_src") or [] if n in by)
        if contro_ko.search(body_) or contro_en.search(turns_):
            nt = " ".join(" ".join(it.get("lines") or []) for it in s["items"] if it["type"] == "note")
            refs = re.findall(r"https?://|doi\.org|\b10\.\d{4,}/|[A-Z][A-Za-z-]+(?: et al\.| 외| and [A-Z][a-z]+)?,? (?:19|20)\d\d", nt)
            if len(refs) < 2:
                warns.append(f"section {s['num']}: the page or the talk names a controversy; give each side with its source in a note "
                             "(or say the section does not take it up)")

    # 18. false-colour images say what the colours mean; a chart crop keeps its axis titles
    from PIL import Image
    for it in (it for a, s in secs_ for it in s["items"] if it["type"] == "figure"):
        f_ = (figs or {}).get(it.get("arg")) or {}
        e = (imgs or {}).get(f_.get("image")) or {}
        meta = " ".join(str(e.get(k) or "") for k in ("what", "shows", "credit"))
        cap = " ".join(l for l in it.get("lines") or [] if not re.match(r"^\d+\s*\|", l.strip()))
        if CUES["page"]["false_colour"].search(meta) and not re.search(r"가색|색은|색이|색으로|false.?colou?r|색깔", cap):
            errs.append(f"figure {it.get('arg')}: the image is false colour (images/manifest.yaml); the caption says what the colours mean")
        png = run / "doc" / "fig" / f"{it.get('arg')}.png"
        if f_.get("kind") == "chart" and png.exists():
            with Image.open(png) as im:
                g = im.convert("L")
                W, H = g.size
                for side, box in (("left", (0, 0, 3, H)), ("right", (W - 3, 0, W, H)), ("top", (0, 0, W, 3)), ("bottom", (0, H - 3, W, H))):
                    hist = g.crop(box).histogram()
                    dark = sum(hist[:110]) / max(1, sum(hist))
                    if 0.01 < dark < 0.5:
                        warns.append(f"figure {it.get('arg')} (chart): the crop's {side} edge cuts through marks or text; widen the box "
                                     "so the axis titles and labels are whole")
                        break

    # 19. sections with more than two minutes of talk and no figure: say what was looked at (considered.yaml section:)
    consid = []
    cp_ = run / "images" / "considered.yaml"
    if cp_.exists():
        try:
            consid = hd.load_yaml_file(cp_) or []
        except Exception:
            consid = []
    looked = {str(c.get("section")) for c in consid if isinstance(c, dict) and c.get("section") is not None}
    bare = [s["num"] for a, s in secs_ if a["num"] != "00" and not any(it["type"] == "figure" for it in s["items"])
            and _minutes(s.get("_src") or [], man) > limit("figure_minutes", 2) and s["num"] not in looked
            and not a["attrs"].get("nofig")]
    if bare:
        warns.append(f"sections {', '.join(bare[:10])} run over two minutes with no figure: look for one (FORMAT.md 7) and list "
                     "what you looked at in images/considered.yaml with 'section:'")

    # 20. a Korean particle after a Latin name or number agrees with how the name is read
    warns += particle_warnings(doc, run)

    # 21. partners of the attribution rules and of the causes gate: the cleft template, a name in every line of a
    # post, a cause line added before a quote that already says it
    cleft = [ln for _, ln in hd._body_lines(doc) if CUES["page"]["cleft"].search(ln)]
    for a, s in secs_:
        qs = [" ".join(parse_quote(it)["ko"]) for it in s["items"] if it["type"] == "quote"]
        for p in _paras(s):
            for ln in p:
                if re.match(r"^(?:그래서|그러니|따라서|그 결과)", ln) and any(len(_cw(ln) & _cw(q)) >= max(3, len(_cw(ln)) // 2) for q in qs):
                    warns.append(f"section {s['num']}: the cause line repeats the section's quote; let the quote carry it: {ln[:50]}")
        # the quote repeats the post before it
        prev = None
        for it in s["items"]:
            if it["type"] == "para":
                prev = _cw(" ".join(it["lines"]))
            elif it["type"] == "quote" and prev:
                qk = _cw(" ".join(parse_quote(it)["ko"]))
                if len(qk) >= 6 and len(qk & prev) / len(qk) >= limit("quote_repeat", 0.6):
                    warns.append(f"section {s['num']}: the quote says what the post before it already says ({len(qk & prev)}/{len(qk)} "
                                 "words); cut the post's version or choose a quote that adds the speaker's view")

    # 22. figures bunched in one section while a neighbour has none
    for a in doc["acts"]:
        nf = {s["num"]: sum(1 for it in s["items"] if it["type"] == "figure") for s in a["sections"]}
        if nf and max(nf.values()) >= 3 and min(nf.values()) == 0:
            busy = max(nf, key=nf.get)
            warns.append(f"act {a['num']}: section {busy} holds {nf[busy]} figures and {', '.join(k for k, v in nf.items() if not v)} none; "
                         "move one where its turn is")

    # 23. neighbouring section leads asking the same question
    for a in doc["acts"]:
        qs_ = [(s["num"], (s.get("lead") or {}).get("q", "")) for s in a["sections"]]
        for (n1, q1), (n2, q2) in zip(qs_, qs_[1:]):
            if q1 and q2 and _sim(q1, q2) >= 0.55:
                warns.append(f"sections {n1} and {n2} ask nearly the same lead question; give each its own")

    # 24. the writing guide's words on the reader's page (cover, intro, leads)
    gl = CUES["page"]["guideline"]
    for a in doc["acts"]:
        for node in [a] + a["sections"]:
            ld = node.get("lead") or {}
            for t in [ld.get("q", "")] + list(ld.get("lines") or []) + [" ".join(it.get("lines") or []) for it in node["items"] if it["type"] == "intro"]:
                m = gl.search(t or "")
                if m:
                    warns.append(f"{node.get('num')}: '{m.group(0)}' is a word of the writing guide, not of the subject: {t[:50]}")

    # 25. figures from the speaker's papers: the paper's result is used where the talk touches it (manifest paper_result)
    for nm_, e in (imgs or {}).items():
        pr = str(e.get("paper_result") or "").strip()
        if not pr:
            continue
        anchors = {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9-]{3,}|\d+(?:\.\d+)?|[가-힣]{2,}", pr)}
        where_ = [s for a, s in secs_ if any(it["type"] == "figure" and ((figs or {}).get(it.get("arg")) or {}).get("image") == nm_
                                              for it in s["items"])]
        for s in where_:
            txt = " ".join(l for p in _paras(s) for l in p).lower()
            if anchors and not any(w in txt for w in anchors):
                warns.append(f"section {s['num']}: the figure from {nm_} comes from a paper whose result is '{pr[:50]}', but the "
                             "section does not use that result; explain with it rather than with a mechanism of your own")

    # 26. the speaker's publications were searched before the figures were chosen (considered.yaml 'searched:')
    if cp_.exists() and not any(isinstance(c, dict) and c.get("searched") for c in consid):
        warns.append("images/considered.yaml has no 'searched:' entry: search the speakers' publications (including after the "
                     "recording) before choosing figures and record where and what you found (WRITE.md 3)")

    # 27. arithmetic for illustration is a made-up example (calc.py)
    cpy = run / "doc" / "calc.py"
    if cpy.exists():
        for m in re.finditer(r"#\s*source:([^\n]*)", cpy.read_text(encoding="utf-8")):
            if re.search(r"(?i)illustrat|example|예시|가정", m.group(1)):
                warns.append(f"doc/calc.py: '{m.group(1).strip()[:50]}': numbers made up to illustrate are not the source's; use the "
                             "source's numbers or the paper's (STYLE.md 4)")

    # 28. speakers: what is said about them has evidence; a Korean name that is a guess is marked
    creds = {"박사": r"\bDr\b|Ph\.?D|doctor|박사", "교수": r"professor|교수", "대표": r"\bCEO\b|president|founder|대표",
             "창업": r"found|창업", "수석": r"\bchief\b|principal|lead|수석", "연구원": r"research|scientist|연구"}
    for pid, x in (sp.get("_people") or {}).items():
        ev = " ".join(str(v) for v in (x.get("evidence") or []))
        for word, pat in creds.items():
            if word in str(x.get("about") or "") and not re.search(pat, ev, re.I):
                warns.append(f"speakers.yaml {pid}: about says '{word}' but no evidence line supports it; cite it or drop it")

    # 29. facts in notes: a note's numbers and years come from a source whose words you saved (notes.md: URL "snippet")
    ntext = (run / "work" / "notes.md").read_text(encoding="utf-8") if (run / "work" / "notes.md").exists() else ""
    snippets, note_snip_, notes_lines = {}, {}, []
    for ln in ntext.splitlines():
        # quoted words; an apostrophe inside a word (Newton's) is not a quotation mark
        sn_ = re.findall(r"(?<![A-Za-z])[\"“'‘「]((?:[^\"”'’」]|(?<=[A-Za-z])['’](?=[A-Za-z])){8,}?)[\"”'’」](?![A-Za-z])", ln)
        # a bibliographic year on the source's line ('(저자 외, 학술지 권, 1965)', 'Journal 2018') counts too
        sn_ += [" ".join(re.findall(r"(?<!\d)(?:1[89]|20)\d\d(?:[–-](?:1[89]|20)?\d\d)?(?!\d)", re.sub(r"https?://\S+", " ", ln)))]
        notes_lines.append((ln, sn_))
        for k in _src_keys(ln):
            snippets.setdefault(k.rstrip("/").lower(), []).extend(sn_)
    for a, s in secs_ + [(a, a) for a in doc["acts"]]:
        for it in s["items"]:
            if it["type"] != "note":
                continue
            block_keys = [k.rstrip("/").lower() for k in _src_keys(" ".join(it.get("lines") or []))]
            # each line against its own source (a note may cite one source per line); a line without one uses the block's
            for nt in [x for x in it.get("lines") or [] if x.strip()]:
                plain = re.sub(r"https?://\S+|\b10\.\d{4,}/\S+|arXiv:?\s?\d+\.\d+|\d+(?:\.\d+)?절|\$[^$]*\$", " ", nt)
                nums = {x.replace(",", "") for x in re.findall(r"(?<![\w.])\d[\d,]*(?:\.\d+)?", plain) if len(x.replace(",", "")) >= 2}
                keys = [k.rstrip("/").lower() for k in _src_keys(nt)] or block_keys
                snip = " ".join(snippets_for(keys, notes_lines))
                if snip:
                    note_snip_[id(it)] = (note_snip_.get(id(it), "") + " " + snip).strip()
                if not nums:
                    continue
                if not keys:
                    warns.append(f"{s['num']}: a note gives numbers ({', '.join(sorted(nums)[:4])}) with no source (URL, site or paper): {nt[:50]}")
                    continue
                if not snip:
                    warns.append(f"{s['num']}: save the source's own words for {keys[0][:60]} in work/notes.md (the source and \"quoted words\" "
                                 "on one line) so the note's numbers and dates can be checked against them")
                    continue
                have = {x.replace(",", "") for x in re.findall(r"\d[\d,]*(?:\.\d+)?", snip)} | set(numbers_in(snip))
                # the talk's own numbers: a note that weighs or corrects what the speaker said restates the spoken value
                said_n = " ".join(correct(by[n_]["text"], asr) for n_ in s.get("_src") or [] if n_ in by)
                have |= {x.replace(",", "") for x in re.findall(r"\d[\d,]*(?:\.\d+)?", said_n)} | set(numbers_in(said_n))
                # a unit spelled out ('1,000년에' for /ky, '100만' for million) is a scale word, not a fact
                scale_ = {x.replace(",", "") for x in re.findall(r"(?<![\d,.])(1(?:,?000)+|10+)(?=\s?(?:년|명|개|km|m)?\s?(?:에|당|마다|분의))", plain)}
                # a Korean count ('6,000만') against the source's million or billion ('60 Mya', '60 million')
                snip_v = {float(y) for y in re.findall(r"\d+(?:\.\d+)?", snip.replace(",", ""))}
                for x, u in re.findall(r"(?<![\d,.])(\d[\d,]*)\s?(만|억)", plain):
                    v = int(x.replace(",", "")) * (10 ** 4 if u == "만" else 10 ** 8)
                    if any(abs(y * 10 ** k - v) < 1e-6 * v for y in snip_v for k in (3, 6, 9)):
                        scale_.add(x.replace(",", ""))
                miss_n = sorted(n for n in nums if n not in have and n not in scale_)
                if miss_n:
                    warns.append(f"{s['num']}: the note's {', '.join(miss_n[:4])} is not in the words you saved from its source; "
                                 f"check the number and the date against the source: {nt[:50]}")
            nt = " ".join(it.get("lines") or [])
            snip = note_snip_.get(id(it), "")
            if snip:
                for pair in CUES.get("note_strength") or []:
                    mn = re.search(pair["note"], nt)
                    if mn and not re.search(pair["snippet"], snip):
                        warns.append(f"{s['num']}: the note says '{mn.group(0)}' but the words you saved from its source do not "
                                     f"({pair.get('advice') or 'say no more than the source'}): {nt[:50]}")
                        break

    # 30. a note that corrects a line the body states as fact: the body line belongs to the speaker (record conflict)
    corr = CUES["page"]["correction"]
    for a, s in secs_:
        for it in s["items"]:
            if it["type"] != "note":
                continue
            nt = " ".join(it.get("lines") or [])
            if not corr.search(nt):
                continue
            na = _anchors(nt, {}) | _ko_stems(nt)
            best = max(((len(na & (_anchors(l, {}) | _ko_stems(l))), l) for p in _paras(s) for l in p), default=(0, ""))
            if best[0] >= 3 and not (stance.search(best[1]) or any(_has_name(best[1], nm) for nm in names)
                                     or CUES["page"]["speaker_ref"].search(best[1])):
                warns.append(f"section {s['num']}: the note corrects or qualifies a line the body states as fact; give that line to the "
                             f"speaker ('~라고 기억한다', '~로 본다') or state the record: {best[1][:50]}")

    # 31. joins and cleft-like routines: a device used in most sections has become a template

    # 32. the prologue's cards and the act and section leads do not repeat each other
    cards = [" ".join(it.get("lines") or []) for a in doc["acts"] if a["num"] == "00" for it in a["items"] if it["type"] == "versus"]
    for c in cards:
        for cl in [x for x in re.split(r"\n|(?<=[.?])\s", c) if len(x) >= 20]:
            for a, s in secs_:
                for x in [(s.get("lead") or {}).get("q", "")] + list((s.get("lead") or {}).get("lines") or []):
                    if x and _sim(cl, x) >= 0.6:
                        warns.append(f"the prologue card and section {s['num']}'s lead say the same: '{x[:40]}'; say it once")

    # 33. the prologue opens on a scene: its first post shares concrete words (names, places, numbers) with its turns
    for a in doc["acts"]:
        if a["num"] != "00":
            continue
        first = next(iter(_paras(a)), [])
        turns_ = " ".join(by[n]["text"] for n in a.get("_src") or [] if n in by)
        if first and turns_:
            fa = _anchors(" ".join(first), {}) | _ko_stems(" ".join(first))
            ta = _anchors(turns_, {}) | _ko_stems(turns_)
            if len(fa & ta) < 2:
                warns.append("prologue: the first post shares no concrete detail with its turns; open on a moment the talk describes "
                             "(who, what, where), not a general introduction")

    # 34. lines about the document itself (cover, notes, body)
    meta = CUES["page"]["meta_doc"]
    for a in doc["acts"]:
        for node in [a] + a["sections"]:
            for it in node["items"]:
                if it["type"] in ("intro", "note", "para"):
                    for l in it.get("lines") or []:
                        if meta.search(l):
                            warns.append(f"{node.get('num')}: a line about the document ('{meta.search(l).group(0)}'); say the content: {l[:50]}")

    # 35. proper names: the first mention gives the original (glossary proper: true)
    if gp_.exists():
        body_all = "\n".join(ln for _, ln in hd._body_lines(doc))
        for e in gl_ if isinstance(gl_, list) else []:
            if isinstance(e, dict) and e.get("proper") and e.get("use") and e.get("term") and str(e["use"]) != str(e["term"]):
                m = re.search(rf"(?<![A-Za-z가-힣]){re.escape(str(e['use']))}", body_all)
                if m and str(e["term"]).lower() not in body_all[m.end():m.end() + 80].lower():
                    warns.append(f"glossary '{e['term']}' (proper): give the original in parentheses where '{e['use']}' first appears")
            elif isinstance(e, dict) and e.get("proper") and re.fullmatch(r"[A-Z]{2,6}", str(e.get("use") or "")) and e.get("expand"):
                m = re.search(rf"\b{re.escape(str(e['use']))}\b", body_all)
                if m and str(e["expand"]).lower()[:12] not in body_all[max(0, m.start() - 80):m.end() + 80].lower():
                    warns.append(f"glossary '{e['use']}' (proper): spell it out ('{e['expand']}') where it first appears")

    # 36. figures: what each anno box holds, kept scale bars and legends, 'not visible' in matches_claim
    for f_ in (figs or {}).values():
        e = (imgs or {}).get(f_.get("image")) or {}
        for an in f_.get("anno") or []:
            if isinstance(an, dict) and not str(an.get("inside") or "").strip():
                warns.append(f"figure {f_.get('name')} box {an.get('n')}: say what the box holds (inside: …) so the pointer can be checked")
                break
        box = f_.get("box") or [0, 0, 100, 100]
        for k in f_.get("keep") or []:
            if not (box[0] <= k[0] and box[1] <= k[1] and k[2] <= box[2] and k[3] <= box[3]):
                warns.append(f"figure {f_.get('name')}: the crop cuts a kept part {k} (scale bar, legend); widen the box")
        if re.search(r"(?i)scale bar|축척|legend|범례|colou?r ?bar|색 막대", str(e.get("shows") or "")) and not f_.get("keep"):
            warns.append(f"figure {f_.get('name')}: 'shows' lists a scale bar or legend; mark it keep: [l, t, r, b] so the crop keeps it")
        mc = str(e.get("matches_claim") or "")
        if re.search(r"(?i)not visible|not shown|보이지 않|안 보|드러나지 않", mc):
            secn = (re.match(r"\s*([\d.]+)", mc) or [None, ""])[1]
            if secn not in looked:
                warns.append(f"figure {f_.get('name')}: matches_claim says the claim is not visible; look for an image that shows it "
                             f"and list what you looked at in images/considered.yaml with section: {secn or '<N>'}")

    # 37. generalisations in the headline and leads ('가장 많이', '대부분', 'most'): the answer needs a turn or a source
    gen = CUES["page"]["generalisation"]
    heads_ = [("headline", str(doc["meta"].get("headline") or "").replace("|", " ").replace("*", ""))]
    for a in doc["acts"]:
        for node in [a] + a["sections"]:
            ld = node.get("lead") or {}
            heads_ += [(str(node.get("num")), x) for x in [ld.get("q", "")] + list(ld.get("lines") or [])]
    outline_t = (run / "work" / "outline.md").read_text(encoding="utf-8") if (run / "work" / "outline.md").exists() else ""
    for where_, x in heads_:
        m_ = gen.search(x or "")
        if m_ and not any(x[:12] in ol and "§" in ol for ol in outline_t.splitlines()):
            warns.append(f"{where_}: '{m_.group(0)}' generalises; stand it on a turn (work/outline.md: the line with §N) or a sourced "
                         f"note, or say less: {x[:50]}")

    # 38. the same source sentence rendered in two sections; a body line next to a quote that says the same
    rendered = {}
    for s, p, i, cands in claim_pairs(doc, man, sp, asr, run):
        sc0, n0, sent0, _ = cands[0]
        if "." in s["num"]:   # an act's lead sums up its sections: it may render what a section renders
            rendered.setdefault((n0, sent0[:80]), set()).add(s["num"])
    for (n0, sent0), where_ in rendered.items():
        if len(where_) >= 2:
            warns.append(f"sections {', '.join(sorted(where_))} both render §{n0} '{sent0[:40]}': say it once and refer back")
    for a, s in secs_:
        its = s["items"]
        for k, it in enumerate(its):
            if it["type"] != "quote":
                continue
            qk = " ".join(parse_quote(it)["ko"])
            qs_ = _ko_stems(qk) | _anchors(qk, {})
            for nb in (its[k - 1] if k else None, its[k + 1] if k + 1 < len(its) else None):
                for ln in (nb or {}).get("lines") or [] if (nb or {}).get("type") == "para" else []:
                    ls_ = _ko_stems(ln) | _anchors(ln, {})
                    if len(qs_) >= 3 and len(qs_ & ls_) >= max(3, 0.6 * min(len(qs_), len(ls_))):
                        warns.append(f"section {s['num']}: the line next to quote '{parse_quote(it)['arg']}' says what the quote says: {ln[:50]}")

    # 39. a 'so far' note ('2026년 4월까지 … 없다') dated well before the build: check it again
    import datetime as _dt
    today_ = _dt.date.today()
    for a, s in secs_ + [(a, a) for a in doc["acts"]]:
        for it in s["items"]:
            if it["type"] != "note":
                continue
            nt = " ".join(it.get("lines") or [])
            for m_ in re.finditer(r"(20\d\d)년\s?(\d{1,2})월(?:\s?\d{1,2}일)?\s?(?:말\s?)?(?:까지|현재|기준)|"
                                  r"(?:as of|until|through)\s+(?:\w+\s)?(20\d\d)", nt):
                y = int(m_.group(1) or m_.group(3))
                mo = int(m_.group(2) or 12)
                age = (today_ - _dt.date(y, min(max(mo, 1), 12), 28)).days
                if age > limit("since_stale_days", 30):
                    warns.append(f"{s['num']}: the note says '{m_.group(0)}', {age} days before this build; check what has happened since")

    # 40. figures: most of them pointerless photos; an act whose central mechanism has no diagram, structure or data figure
    fig_names = [it.get("arg") for a in doc["acts"] for node in [a] + a["sections"] for it in node["items"] if it["type"] == "figure"]
    plain = [nm for nm in fig_names if nm in (figs or {}) and not (figs[nm].get("anno")) and figs[nm].get("kind") != "chart"]
    if len(fig_names) >= 4 and len(plain) * 2 > len(fig_names):
        warns.append(f"{len(plain)} of {len(fig_names)} figures are photos without pointers ({', '.join(plain[:5])}): the reader learns "
                     "how things look, not how they work. Look for diagrams, structures and data figures of each act's central mechanism "
                     "(STYLE.md 7) and record the search in images/considered.yaml with 'act:'")
    diag = CUES["page"]["diagram"]
    for a in doc["acts"]:
        if a["num"] == "00" or a["attrs"].get("nofig"):
            continue
        names_ = [it.get("arg") for node in [a] + a["sections"] for it in node["items"] if it["type"] == "figure"]
        if any((figs or {}).get(nm, {}).get("anno") or (figs or {}).get(nm, {}).get("kind") == "chart" for nm in names_):
            continue
        hits = [c for c in consid if isinstance(c, dict) and (str(c.get("act")) == a["num"] or str(c.get("section") or "").split(".")[0] == a["num"].lstrip("0"))
                and diag.search(" ".join(str(c.get(k) or "") for k in ("what", "why", "searched")))]
        if not hits:
            warns.append(f"act {a['num']}: no figure explains its mechanism (all photos or none); search for a diagram, structure or "
                         "data figure of it and list the candidates in images/considered.yaml with 'act:' (STYLE.md 7)")

    # 41. an ASR correction from one Korean spelling of a foreign name to another needs the spelling's source
    for e in asr:
        a_, f_ = str(e.get("asr") or ""), str(e.get("fix") or "")
        if re.fullmatch(r"[가-힣 ]{2,}", re.sub(r"[\\()?|]", "", a_)) and re.fullmatch(r"[가-힣 ]{2,}", f_) and \
                re.sub(r"[^가-힣]", "", a_) != re.sub(r"[^가-힣]", "", f_) and \
                difflib.SequenceMatcher(None, re.sub(r"\W", "", a_), f_).ratio() >= 0.5 and not str(e.get("ko_ref") or "").strip() \
                and lang_of(str(e.get("ref") or "")) != "ko":
            warns.append(f"asr.yaml '{a_}' -> '{f_}': a change between two Korean spellings needs ko_ref: a Korean page that writes "
                         "it so, or '표기 규칙: <rule>' (외래어 표기법)")

    # 42. an anno box edge that cuts a word of a PDF figure (the page's words saved by fetch)
    for f_ in (figs or {}).values():
        wp = run / "images" / (Path(str(f_.get("image") or "x")).stem + ".words.json")
        if not wp.exists():
            continue
        words_ = json.loads(wp.read_text(encoding="utf-8"))
        for an in f_.get("anno") or []:
            if not isinstance(an, dict) or len(an.get("box") or []) != 4:
                continue
            l, t, r, b = an["box"]
            cut = [w[4] for w in words_ if (
                (w[0] < l < w[2] or w[0] < r < w[2]) and w[1] < b and t < w[3]) or (
                (w[1] < t < w[3] or w[1] < b < w[3]) and w[0] < r and l < w[2])]
            if cut:
                warns.append(f"figure {f_.get('name')} box {an.get('n')}: its edge cuts '{' '.join(cut[:4])}'; move the edge into the "
                             "space between words")

    # 43. raster figures: an anno box edge laid across ink (text or lines) on a light figure. A glyph crossing the edge
    # is dark on the edge and on both sides of it; a box laid in a gap has light pixels just inside or outside.
    from PIL import Image as _Im
    for f_ in (figs or {}).values():
        ip = run / "images" / str(f_.get("image") or "x")
        if not ip.exists() or (run / "images" / (ip.stem + ".words.json")).exists() or not f_.get("anno"):
            continue
        with _Im.open(ip) as im0:
            g = im0.convert("L")
            W_, H_ = g.size
            hist = g.histogram()
            _rp = im0.convert("RGB").load()
        if sum(hist[200:]) < 0.6 * W_ * H_:   # a photo or a dark figure: lines over it are not text cuts
            continue

        def ink(x, y):   # dark, or strongly coloured (red or blue labels)
            if not (0 <= x < W_ and 0 <= y < H_):
                return False
            r_, g_, b_ = _rp[x, y]
            return (r_ * 299 + g_ * 587 + b_ * 114) // 1000 < 140 or max(r_, g_, b_) - min(r_, g_, b_) > 150
        glyph = max(8, round(0.025 * W_))   # a letter's height, about; a drawing's band or an axis runs longer
        for an in f_["anno"]:
            if not isinstance(an, dict) or len(an.get("box") or []) != 4:
                continue
            l, t, r, b = [v / 100 for v in an["box"]]
            x0, x1, y0, y1 = int(l * (W_ - 1)), int(r * (W_ - 1)), int(t * (H_ - 1)), int(b * (H_ - 1))
            bw = max(2, round(W_ / 300))   # the drawn edge (2 css px) in image pixels, about
            stroke = max(4, W_ // 150)     # a letter's stroke is thin

            def cut_at(x, y, dx, dy):
                """Ink in the drawn band at (x, y) that runs out on both sides within a letter's height (or off the image)."""
                c = next(((x + k * dx, y + k * dy) for k in range(-bw, bw + 1) if ink(x + k * dx, y + k * dy)), None)
                if not c:
                    return False
                ext = []
                for sgn in (-1, 1):
                    k = 1
                    while k <= glyph and ink(c[0] + sgn * k * dx, c[1] + sgn * k * dy):
                        k += 1
                    off = not (0 <= c[0] + sgn * k * dx < W_ and 0 <= c[1] + sgn * k * dy < H_)
                    ext.append(k if not off else 0)
                # the mark reaches past the band on at least one side, and stays short on both
                return max(ext) > bw and max(ext) <= glyph

            def short_runs(flags):
                runs, k = 0, 0
                for v in flags + [False]:
                    if v:
                        k += 1
                    else:
                        runs += 1 if 0 < k <= stroke else 0
                        k = 0
                return runs
            hit_edges = []
            for nm_e, y in (("top", y0), ("bottom", y1)):
                fl = [cut_at(x, y, 0, 1) for x in range(x0, x1 + 1)]
                if short_runs(fl) >= 3:
                    k0 = fl.index(True)
                    hit_edges.append(f"{nm_e} edge near x={100 * (x0 + k0) / W_:.0f}%")
            for nm_e, x in (("left", x0), ("right", x1)):
                fl = [cut_at(x, y, 1, 0) for y in range(y0, y1 + 1)]
                if short_runs(fl) >= 3:
                    k0 = fl.index(True)
                    hit_edges.append(f"{nm_e} edge near y={100 * (y0 + k0) / H_:.0f}%")
            if hit_edges:
                warns.append(f"figure {f_.get('name')} box {an.get('n')}: the {', '.join(hit_edges)} runs through letters or marks "
                             "of the image; move it into a gap so nothing is cut (look at work/grid/)")

    # 43c. a number badge laid on drawn content (letters, lines): the badge hides what it points at
    for f_ in (figs or {}).values():
        cp = run / "doc" / "fig" / f"{f_.get('name')}.png"
        if not cp.exists() or not f_.get("anno") or len(f_.get("box") or []) != 4:
            continue
        with _Im.open(cp) as im1:
            rgb = im1.convert("RGB")
            W1, H1 = rgb.size
            hist1 = rgb.convert("L").histogram()
            px = rgb.load()
        if sum(hist1[200:]) < 0.6 * W1 * H1:
            continue   # a photo: a badge on it covers texture, not a label
        fl, ft, fr, fb = f_["box"]
        half = max(3, round(11 / (680 * float(f_.get("width") or 100) / 100) * W1))
        for an in f_["anno"]:
            if not isinstance(an, dict) or len(an.get("tag") or []) != 2:
                continue
            cx = (an["tag"][0] - fl) / (fr - fl) * W1
            cy = (an["tag"][1] - ft) / (fb - ft) * H1
            ink_, tot_ = 0, 0
            for yy in range(int(cy - half), int(cy + half) + 1):
                for xx in range(int(cx - half), int(cx + half) + 1):
                    if 0 <= xx < W1 and 0 <= yy < H1:
                        tot_ += 1
                        r_, g_, b_ = px[xx, yy]
                        ink_ += (r_ * 299 + g_ * 587 + b_ * 114) // 1000 < 140 or max(r_, g_, b_) - min(r_, g_, b_) > 150
            if tot_ and ink_ / tot_ > limit("badge_ink", 0.06):
                warns.append(f"figure {f_.get('name')} badge {an.get('n')}: it sits on drawn content ({ink_ / tot_:.0%} of the badge "
                             "area is ink: letters or lines); move its tag point into empty space next to the box")

    # 43d. an anno box said to hold a named thing (anno contains:) holds it: the PDF page's words inside the box
    for f_ in (figs or {}).values():
        wp = run / "images" / (Path(str(f_.get("image") or "x")).stem + ".words.json")
        if not wp.exists():
            continue
        words_ = json.loads(wp.read_text(encoding="utf-8"))
        for an in f_.get("anno") or []:
            if not isinstance(an, dict) or not an.get("contains") or len(an.get("box") or []) != 4:
                continue
            l, t, r, b = an["box"]
            inside = " ".join(w[4] for w in words_ if w[0] >= l - 0.5 and w[2] <= r + 0.5 and w[1] >= t - 0.5 and w[3] <= b + 0.5)
            if str(an["contains"]).lower() not in inside.lower():
                warns.append(f"figure {f_.get('name')} box {an.get('n')}: contains: '{an['contains']}' is not inside the box "
                             f"(the words inside: '{inside[:40]}'); move the box onto it")

    # 43b. the plan and the reader review (check fails on these; the build lists them while the handout grows)
    rv = review_gates(run, doc) + factcheck_gates(run, doc, sp)
    if rv:
        warns.append(f"plan and review: {len(rv)} open item(s) ('check' fails until they are done): " + "; ".join(rv[:3])
                     + (" …" if len(rv) > 3 else ""))

    # 44. an act that retells the talk in turn order, with the speakers as subjects: rebuild it from the plan
    act_seq, act_lines = {}, {}
    for s, p, i, cands in claim_pairs(doc, man, sp, asr, run):
        an = f"{int(s['num'].split('.')[0]):02d}"
        act_seq.setdefault(an, []).append(cands[0][1])
    for a in doc["acts"]:
        if a["num"] == "00":
            continue
        seq = act_seq.get(a["num"], [])
        lines_ = [ln for s in a["sections"] for p in _paras(s) for ln in p]
        if len(seq) < limit("order_min_pairs", 10) or not lines_:
            continue
        inc = sum(1 for x, y in zip(seq, seq[1:]) if y >= x) / (len(seq) - 1)
        att = sum(1 for ln in lines_ if any(_has_name(ln, nm) for nm in names) or CUES["page"]["speaker_ref"].search(ln)) / len(lines_)
        # when the outline's chains for this act already run in the talk's order, following it is the plan, not a
        # retelling: warn then only when speaker narration dominates
        chain_inc = None
        if (run / "work" / "outline.md").exists():
            otx = (run / "work" / "outline.md").read_text(encoding="utf-8")
            steps = []
            olns = otx.splitlines()
            for s in a["sections"]:
                # the section's own line: a heading or list item that starts with its number, else any line naming it
                pat_ = rf"(?<![\d.]){re.escape(s['num'])}(?![\d])"
                heads = [i for i, x in enumerate(olns) if re.match(rf"\s*(?:#+|[-*])?\s*{pat_}", x)] or \
                        [i for i, x in enumerate(olns) if re.search(pat_, x)]
                for i0 in heads:
                    mm_ = None
                    for x in olns[i0:i0 + 12]:
                        if x is not olns[i0] and re.match(r"\s*(?:#+|[-*]\s*\d+\.\d+\b)", x):
                            break
                        mm_ = re.search(r"(?:chain|사슬):\s*(.+)", x)
                        if mm_:
                            break
                    if mm_:
                        steps += [x.strip() for x in re.split(r"→|->", mm_.group(1)) if x.strip()]
                        break
            act_sents = [(n_, x) for n_ in a.get("_src") or [] if n_ in by for x in _sentences(correct(by[n_]["text"], asr))]
            st_turns = []
            for x in steps:
                xs = _ko_stems(x) | _anchors(x, {})
                best = max(((len(xs & (_ko_stems(y) | _anchors(y, {}))), n_) for n_, y in act_sents), default=(0, None))
                if best[0] >= 2:
                    st_turns.append(best[1])
            if len(st_turns) >= 3:
                chain_inc = sum(1 for x, y in zip(st_turns, st_turns[1:]) if y >= x) / (len(st_turns) - 1)
        att_min = limit("order_attrib", 0.15) if (chain_inc is None or chain_inc < limit("order_chain_share", 0.75)) \
            else limit("order_attrib_chain", 0.3)
        if inc >= limit("order_share", 0.85) and att >= att_min:
            warns.append(f"act {a['num']}: the body follows the talk's order ({inc:.0%} of {len(seq)} rendered sentences in turn order) "
                         f"and {att:.0%} of its lines name a speaker"
                         + (f" (the outline's chain runs {chain_inc:.0%} in the talk's order)" if chain_inc is not None else "")
                         + ": it retells the conversation. Rebuild it from the outline's "
                         "question and mechanism chain (WRITE.md 2)")

    # 45. the same note sentence in many notes: a stock phrase
    nsents = []
    for a in doc["acts"]:
        for node in [a] + a["sections"]:
            for it in node["items"]:
                if it["type"] == "note":
                    nsents += [(node["num"], x.strip()) for x in sentence_parts(" ".join(it.get("lines") or [])) if len(x.strip()) >= 10]
    done_ = set()
    for i, (w1, x1) in enumerate(nsents):
        if i in done_:
            continue
        grp = [j for j, (w2, x2) in enumerate(nsents) if j != i and _sim(x1, x2) >= 0.7]
        if len(grp) + 1 >= 3:
            done_ |= set(grp)
            warns.append(f"{len(grp) + 1} notes carry the same sentence ('{x1[:40]}'): a stock line says nothing; say what this note adds")

    # 46. a guest's bare yes to the host's summary does not make the summary the guest's claim, in leads either
    hosts_ = {pid for pid, x in sp.get("_people", {}).items() if x.get("role") == "host"}
    host_nm = [nm for nm, pid in names.items() if pid in hosts_]
    for t in man["sections"]:
        nxt = by.get(t["n"] + 1)
        tw = {w for _, _, w in turn_segments(t["n"], toks(correct(t["text"], asr)), sp)}
        if not (tw and tw <= hosts_ and nxt and len(toks(nxt["text"])) <= limit("assent_words", 8)
                and speech_cue("assent", nxt["text"]).search(nxt["text"].strip())):
            continue
        hs = _ko_stems(t["text"]) | _anchors(t["text"], {})
        for a in doc["acts"]:
            for node in [a] + a["sections"]:
                for x in (node.get("lead") or {}).get("lines") or []:
                    if len(hs & (_ko_stems(x) | _anchors(x, {}))) >= 3 and not any(_has_name(x, nm) for nm in host_nm) \
                            and not re.search(r"진행자|host", x):
                        warns.append(f"{node['num']}: the lead line renders the host's summary (§{t['n']}), which the guest only "
                                     f"agreed to (§{t['n'] + 1}); give it to the host or ask it as the question: {x[:50]}")

    # 47. sections without figures holding most of an act's recording
    for a in doc["acts"]:
        if a["num"] == "00" or a["attrs"].get("nofig") or len(a["sections"]) < 2:
            continue
        tot = sum(_minutes(s.get("_src") or [], man) for s in a["sections"])
        bare_m = sum(_minutes(s.get("_src") or [], man) for s in a["sections"] if not any(it["type"] == "figure" for it in s["items"]))
        if tot and bare_m / tot > limit("bare_section_share", 0.5):
            warns.append(f"act {a['num']}: sections without a figure hold {bare_m / tot:.0%} of its recording; place figures where the "
                         "mechanisms are explained (a section, not only the act)")

    # 48. Korean text with English money words; researchers' names checked against the talk and the second recognizer
    for place, ln in hd._body_lines(doc):
        m_ = re.search(r"\d\s?(?:million|billion|trillion)\b|\b(?:million|billion|trillion)\s?(?:달러|원|유로|파운드)", ln)
        if m_ and re.search(r"[가-힣]", ln):
            warns.append(f"{place}: '{m_.group(0)}' in a Korean sentence; write the amount in Korean units (8억 달러) and one form "
                         "for one amount")
    talk = " ".join(correct(t["text"], asr) for t in man["sections"])
    caps_txt = " ".join(re.sub(r"<[^>]+>|\d\d:\d\d[:.\d]*\s*-->\s*\S+|WEBVTT.*", " ", p.read_text(encoding="utf-8", errors="ignore"))
                        for p in sorted((run / "source").glob("*.vtt")))
    seen_nm = set()
    for place, ln in hd._body_lines(doc):
        for m_ in re.finditer(r"(?<![가-힣])([김이박최정강조윤장임한오서신권황안송류유홍전고문양손배백허남심노하곽성차주우구민진나지엄채원천방공현함변염여추도소석선설마길연위표명기반왕금옥육인맹제모탁국어편용][가-힣]{1,2})\s?(?:교수|박사|연구원|소장|대표)", ln):
            nm_ = m_.group(1)
            if nm_[-1] in "의과와은는이가을를도만한된인난던":
                continue
            if nm_ in seen_nm or nm_ in names:
                continue
            seen_nm.add(nm_)
            if nm_ not in talk:
                warns.append(f"{place}: '{nm_}' is not in the talk as written; check the spelling on an affiliation page and keep its "
                             "URL in work/notes.md")
            elif caps_txt and nm_ not in caps_txt:
                alt = sorted({w for w in re.findall(r"[가-힣]{%d}" % len(nm_), caps_txt) if w[0] == nm_[0]
                              and sum(c1 == c2 for c1, c2 in zip(w, nm_)) == len(nm_) - 1})
                if alt:
                    warns.append(f"{place}: the recognizers disagree on the name '{nm_}' (captions: {', '.join(alt[:3])}); confirm it "
                                 "on an affiliation page or in the audio and record it in doc/asr.yaml")

    # 49. avoid: a word the speaker says is the source's own word
    if gp.exists():
        for e in hd.load_yaml_file(gp) or []:
            if not isinstance(e, dict) or str(e.get("why") or "").strip():
                continue
            for av in e.get("avoid") or []:
                try:
                    hits_ = re.findall(str(av), talk)
                except re.error:
                    continue
                if len(hits_) >= 2 and re.search(r"[가-힣]", str(av)):
                    warns.append(f"glossary '{e.get('term')}': the speaker says '{hits_[0]}' ({len(hits_)} times) and avoid bans it; use "
                                 "the speaker's word, or give why: and the field's standard name with its source")
                    break

    # 50. a figure candidate turned down for its license: images may be used inside (redistribute: no)
    seen_c = set()
    for c in consid:
        why_c = str((c or {}).get("why") or "") if isinstance(c, dict) else ""
        if re.search(r"(?i)해상도|\bpx\b|resolution|구독|subscription|paywall|403|접근|access|받지 못|못 받", why_c) \
                and not re.search(r"(?i)저작권|라이선스|라이센스|copyright|licen[cs]e|redistribut|all rights", why_c):
            continue   # turned down for access or resolution, not for its license
        if isinstance(c, dict) and c.get("page") and c["page"] not in seen_c and not seen_c.add(c["page"]) and re.search(r"(?i)저작권|라이선스|라이센스|copyright|licen[cs]e|"
                                                              r"redistribut|all rights reserved", str(c.get("why") or "")):
            warns.append(f"images/considered.yaml: '{str(c.get('what') or c['page'])[:40]}' was turned down for its license (manifest field license:); an image "
                         "with redistribute: no may still be used in the handout (FORMAT.md 7): fetch it unless something else rules it out")

    # 51. one measure, two values in a section: say what each value measures (scale, definition, period)
    for a, s in secs_:
        txt_ = [ln for p in _paras(s) for ln in p] + [x for it in s["items"] if it["type"] == "note" for x in it.get("lines") or []]
        for noun, vv in measure_conflicts(txt_):
                warns.append(f"section {s['num']}: '{noun}' has {len(vv)} values ({', '.join(list(vv)[:3])}); say what each one "
                             "measures (which scale or definition, which period) or keep one")

    # 52. a lead that asks 'how much / how many' is answered with a number on the page
    for a in doc["acts"]:
        for node in [a] + a["sections"]:
            q_ = " ".join(x for x in (node.get("lead") or {}).get("lines") or [] if x.strip().endswith("?"))
            q_ = q_ or str((node.get("lead") or {}).get("q") or "")
            if not re.search(r"얼마나|몇 |몇[가-힣]{0,2}(?:년|개|배|번|명|퍼센트)|how (?:much|many|big|large|long|fast)", q_):
                continue
            secs__ = a["sections"] if node is a else [node]
            body_ = " ".join(ln for s in secs__ for p in _paras(s) for ln in p)
            body_ += " ".join(x for s in secs__ for it in s["items"] if it["type"] in ("note", "table") for x in it.get("lines") or [])
            if not re.search(r"\d", body_):
                warns.append(f"{node['num']}: the lead asks how much ('{q_[:40]}') but the page gives no number; answer with the "
                             "talk's numbers (or say why none can be given)")

    # 53. a public institution cited in a note may have public-domain figures: look at them
    gov_ = re.compile(r"(?:^|\.)(?:[a-z0-9-]+\.)*(?:gov|go\.[a-z]{2}|gouv\.[a-z]{2}|gc\.ca|int|mil)$")
    seen_g = set()
    cons_txt = " ".join(str(c) for c in consid) + " " + " ".join(str(e) for e in imgs.values())
    for a, s in secs_ + [(a, a) for a in doc["acts"]]:
        for it in s["items"]:
            if it["type"] != "note":
                continue
            for k_ in _src_keys(" ".join(it.get("lines") or [])):
                host_ = re.sub(r"^(?:https?://)?(?:www\.)?", "", k_).split("/")[0].lower()
                # bibliographic indexes run by public bodies list papers, not figures
                if gov_.search(host_) and not re.search(r"pubmed|ncbi|kci\.|scienceon|riss\.|dbpia|osti\.|eric\.", host_) and host_ not in seen_g and host_ not in cons_txt:
                    seen_g.add(host_)
                    warns.append(f"{s['num']}: a note cites {host_}, a public institution; its pages often carry public-domain "
                                 "figures: look there and list what you saw in images/considered.yaml")

    # 54. a guest's answer to a question in the section's turns that no line renders: a core answer dropped silently
    rendered = {}
    for s, p, i, cands in claim_pairs(doc, man, sp, asr, run):
        rendered.setdefault(s["num"], set()).update(c[1] for c in cands)
    for a, s in secs_:
        src_ = s.get("_src") or []
        for n in src_:
            t, nx = by.get(n), by.get(n + 1)
            if not (t and nx and (n + 1) in src_):
                continue
            tw = {w for _, _, w in turn_segments(n, toks(correct(t["text"], asr)), sp)}
            nw = {w for _, _, w in turn_segments(n + 1, toks(correct(nx["text"], asr)), sp)}
            if tw <= hosts_ and nw and not (nw & hosts_) and re.search(r"\?|까요|나요|가요|죠\?|\?$", t["text"].strip()[-12:]) \
                    and len(toks(nx["text"])) >= limit("answer_words", 60) and (n + 1) not in rendered.get(s["num"], set()):
                warns.append(f"section {s['num']}: the answer to the question at §{n} (§{n + 1}, {len(toks(nx['text']))} words) is "
                             "not rendered on the page; give its point, or move the turns to cut with a why")
                break

    # 55. a value the speaker corrected at once ('원자의, 아니 원자핵의'): the page uses the corrected one
    for a, s in secs_:
        pg_ = _section_page_text(s)
        for n in s.get("_src") or []:
            if n not in by:
                continue
            txt_ = correct(by[n]["text"], asr) + (" " + correct(by[n + 1]["text"], asr) if n + 1 in by else "")
            for old, new in self_corrections(txt_):
                if re.search(rf"(?<![\w가-힣]){re.escape(old)}(?![\w])", pg_) and new not in pg_:
                    errs.append(f"section {s['num']}: the speaker corrected '{old}' to '{new}' (§{n}); the page uses the first word. "
                                "A slip the speaker fixed is written as fixed (STYLE.md 3)")

    # 56. a superlative read off a source's table holds against every row of it (notes.md 'table:' line)
    for a, s in secs_ + [(a, a) for a in doc["acts"]]:
        lines_ = [l for p in _paras(s) for l in p] + [x for it in s["items"] if it["type"] == "note" for x in it.get("lines") or []]
        note_keys = [k for it in s["items"] if it["type"] == "note" for k in _src_keys(" ".join(it.get("lines") or []))]
        for ln in lines_:
            # a ranking of measured values ('통과율이 가장 낮다'), not 'up to' (최대 200 m) or a definition (가장 작은 직사각형)
            if not re.search(r"(?:가장|제일)\s*(?:높|낮|많|적)|최고|최저|\b(?:highest|lowest)\b", ln) or \
                    not re.search(r"\d|율|률|비율|rate", ln):
                continue
            keys_ = _src_keys(ln) or note_keys
            if not keys_:
                continue
            tl_ = [x for x, _ in notes_lines if "table:" in x and any(k.rstrip("/").lower() in x.lower() for k in keys_)]
            if not tl_:
                if re.search(r"\d", ln) or note_keys:
                    warns.append(f"{s['num']}: a superlative from a source ('{ln[:40]}'); save every row of the source's table in "
                                 "work/notes.md ('<source> table: \"row value\" | …') and check it against each row")
                continue
            hit = superlative_conflict(ln, [r for x in tl_ for r in table_rows(x)])
            if hit:
                errs.append(f"{s['num']}: '{ln[:50]}' is not the extreme of the source's table (row {hit}); fix the superlative")

    # 57. a note's year from a saved snippet that holds several dates: one event per snippet
    for a, s in secs_:
        for it in s["items"]:
            if it["type"] != "note":
                continue
            for nt in it.get("lines") or []:
                yrs = set(re.findall(r"(?<!\d)(?:1[5-9]|20)\d\d(?!\d)", re.sub(r"https?://\S+", " ", nt)))
                if not yrs:
                    continue
                # each saved snippet on its own (the bibliographic years of a line are not a snippet)
                sy = set()
                for sn in snippets_for(_src_keys(nt), notes_lines):
                    # a period ('2011–2020') is one date
                    ys_ = set(re.findall(r"(?<!\d)(?:1[5-9]|20)\d\d(?!\d)", re.sub(r"((?:1[5-9]|20)\d\d)\s?[–-]\s?(?:1[5-9]|20)?\d\d(?!\d)", r"\1", sn)))
                    if yrs & ys_ and len(ys_) >= 2 and not re.fullmatch(r"[\d\s–-]+", sn.strip()):
                        sy = ys_
                        break
                if sy:
                    warns.append(f"{s['num']}: the note's year {', '.join(sorted(yrs & sy))} comes from saved words holding several "
                                 f"dates ({', '.join(sorted(sy)[:4])}); save one event per snippet and check the year is that event's: {nt[:40]}")

    # 58. one way to name each speaker; '이 교수' reads as 'this professor'
    body_txt = " ".join(ln for _, ln in hd._body_lines(doc))
    for nm, pid in names.items():
        x = (sp.get("_people") or {}).get(pid) or {}
        ko = str(x.get("ko") or "")
        if not re.fullmatch(r"[가-힣]{3}", ko) or nm != ko:
            continue
        sur = ko[0]
        titled = re.findall(rf"(?<![가-힣]){sur} (?:교수|박사|대표|소장|연구원|기자|작가|위원|원장|선생)", body_txt)
        full = len(re.findall(rf"(?<![가-힣]){ko}", body_txt))
        if sur in "이그저" and titled:
            warns.append(f"'{titled[0]}' reads as 'this/that {titled[0].split()[1]}'; name {ko} in full")
        elif titled and full >= 3 and len(titled) >= 2:
            warns.append(f"{ko} is named two ways after the first mention ({full} times in full, {len(titled)} as '{titled[0]}'); "
                         "keep one form")

    # 59. the prologue's intro says what the talk is about; the cast line already says who is speaking
    intro_ = " ".join(x for a in doc["acts"] if a["num"] == "00" for it in a["items"] if it["type"] == "intro" for x in it.get("lines") or [])
    for pid, x in (sp.get("_people") or {}).items():
        ko = str(x.get("ko") or "")
        aff = [w for w in re.findall(r"[가-힣A-Za-z]{2,}(?:대학교|대학|연구원|연구소|회사|병원)", str(x.get("about") or ""))]
        if ko and ko in intro_ and (any(w in intro_ for w in aff) or re.search(rf"{ko}\s?(?:교수|박사|대표)", intro_)):
            warns.append(f"intro: it introduces {ko} again (name and affiliation are on the cast line); say what the talk is about")
            break

    # 60. a paper's figure says which step of the section's chain it shows (figures.yaml shows_step:)
    for f_ in (figs or {}).values():
        e = (imgs or {}).get(f_.get("image")) or {}
        if re.search(r"doi\.org|/doi/|arxiv|pmc|ncbi|nature\.com|science\.org|sciencedirect|springer|wiley|acs\.org|rsc\.org|plos|biorxiv",
                     str(e.get("url") or "") + " " + str(e.get("page") or ""), re.I) and not str(f_.get("shows_step") or "").strip():
            warns.append(f"figure {f_.get('name')}: a paper's figure; say which step of the section's chain it shows "
                         "(figures.yaml shows_step:) and list the paper's other figures you looked at in considered.yaml")
        if str(e.get("axis_lang") or "").strip() and str(e["axis_lang"]).strip().lower() not in ("ko", "en", "none"):
            warns.append(f"figure {f_.get('name')}: its labels are in '{e['axis_lang']}'; the reader reads Korean and English: "
                         "find a version in either, or redraw the labels")

    # 61. a line that points at 'this graph' while the figure is a stand-in for the speaker's own
    for a, s in secs_:
        stand_in = [nm_ for it in s["items"] if it["type"] == "figure" for nm_ in [it.get("arg")]
                    if re.search(r"아니다|아닌|대신|대체|not the|instead|stand-in", str(((figs or {}).get(nm_) or {}).get("matches_claim") or ""))]
        if stand_in:
            for ln in [l for p in _paras(s) for l in p]:
                if re.search(r"이 (?:그래프|그림|도표|지도|사진)|this (?:graph|figure|chart|map)", ln) and any(_has_name(ln, nm) for nm in names):
                    warns.append(f"section {s['num']}: '{ln[:40]}' points at the figure as the speaker's, but figure {stand_in[0]} is a "
                                 "stand-in (its matches_claim says so); say whose figure it is")
                    break

    # 62. the same conclusion in many places (headline, act summaries, leads, body, notes): say it where it is used
    spots = [("title", str(doc["meta"].get("title") or ""))] + [(a["num"], str((a.get("attrs") or {}).get("summary") or "")) for a in doc["acts"]]
    for a in doc["acts"]:
        for node in [a] + a["sections"]:
            spots += [(node["num"], x) for x in (node.get("lead") or {}).get("lines") or [] if not x.strip().endswith("?")]
            spots += [(node["num"], x) for p in _paras(node) for x in p]
            spots += [(node["num"], x) for it in node["items"] if it["type"] == "note" for x in it.get("lines") or []]
    spots = [(pl, re.sub(r"\((?:https?://|[^()]*\.[a-z]{2,6}\b)[^()]*\)|https?://\S+", "", x).strip()) for pl, x in spots]
    spots = [(pl, x) for pl, x in spots if len(x) >= 15]
    seen_c = set()
    for i, (pl, x) in enumerate(spots):
        like = {pl2 for j, (pl2, y) in enumerate(spots) if j != i and _sim(x, y) >= 0.45}
        if len(like) + 1 > limit("conclusion_repeat", 3) and x[:15] not in seen_c:
            seen_c.add(x[:15])
            warns.append(f"one conclusion is stated in {len(like) + 1} places ({', '.join(sorted(like | {pl})[:6])}): '{x[:40]}'; "
                         "say it once where it is used and build on it")

    # 63. a section that ends on the talk instead of the point: an attribution tail or the host's analogy
    for a, s in secs_:
        ps = list(_paras(s))
        if not ps:
            continue
        last = ps[-1][-1]
        if any(_has_name(last, nm) for nm in names) and re.search(r"(?:생각|견해|설명|말)이다[.]?$|라고 (?:본다|말한다|덧붙인다)[.]?$", last):
            warns.append(f"section {s['num']}: it ends on whose view it is ('{last[:40]}'); end on the point the section explains")

    # 64. weak sources (cues.yaml weak_sources: aggregators, AI news sites): cite the primary source
    weak = CUES.get("weak_sources")
    if weak is not None:
        for a, s in secs_:
            for it in s["items"]:
                if it["type"] == "note":
                    for nt in it.get("lines") or []:
                        mw = weak.search(nt)
                        if mw:
                            warns.append(f"{s['num']}: the note cites '{mw.group(0)}', a secondary source (cues.yaml weak_sources); "
                                         f"cite the primary one (the paper, the company's or agency's own release): {nt[:40]}")

    # 65. a search is not a source: '(국내 뉴스 검색)' on the page; 'nothing found' stays in work/notes.md
    for a, s in secs_ + [(a, a) for a in doc["acts"]]:
        for it in s["items"]:
            if it["type"] != "note":
                continue
            for nt in it.get("lines") or []:
                ms = re.search(r"\((?:[^()]*?\s)?(?:검색|찾아봄|찾아본|searched|search)\)|검색(?:해|으로)? (?:찾지|확인하지) 못", nt)
                if ms and not _src_keys(nt):
                    errs.append(f"{s['num']}: the note gives a search as its source ('{ms.group(0)}'); cite what was found, or "
                                "keep 'nothing found' in work/notes.md only: {nt[:40]}".replace("{nt[:40]}", nt[:40]))

    # 66. a large cut is visible to the reader: more than cut_share of the used minutes cut needs a prologue note
    cut_n = set(doc.get("_cut") or [])
    if cut_n:
        dur = lambda t, i: max(0.0, (_secs(man["sections"][i + 1]["start"]) if i + 1 < len(man["sections"]) else _secs(t.get("end") or t["start"]) or 0)
                                - (_secs(t["start"]) or 0)) / 60
        cut_m = sum(dur(t, i) for i, t in enumerate(man["sections"]) if t["n"] in cut_n)
        used_m = sum(dur(t, i) for i, t in enumerate(man["sections"]) if any(t["n"] in (s.get("_src") or []) for _, s in secs_))
        if used_m and cut_m > limit("cut_share", 0.2) * used_m:
            pro = " ".join(x for a in doc["acts"] if a["num"] == "00" for it in a["items"] if it["type"] in ("note", "intro")
                           for x in it.get("lines") or [])
            if not (re.search(r"\d{1,2}:\d\d", pro) and re.search(r"뺐|빼고|다루지 않|싣지 않|옮기지 않|leaves out|not covered", pro)):
                errs.append(f"the cut ({cut_m:.0f} min) is more than {limit('cut_share', 0.2):.0%} of the minutes used ({used_m:.0f} min); "
                            "tell the reader in a prologue note what was left out and where (MM:SS–MM:SS)")

    # 12. a crop from a PDF page whose embedded picture is small: the render's pixels are not the picture's
    for f_ in (figs or {}).values():
        e = (imgs or {}).get(f_.get("image")) or {}
        try:
            rp_ = int(e.get("raster_px") or 0)
        except (TypeError, ValueError):
            rp_ = 0
        if rp_ and rp_ < 1000 and f_.get("kind") != "vector":
            warns.append(f"figure {f_.get('name')}: the picture embedded in its PDF page is {rp_} px wide; the 300-dpi render "
                         "enlarges it (find a larger original, or mark the figure kind: vector if the crop is drawn, not embedded)")

    # 11. the planning files: work/notes.md and work/outline.md exist; the outline names each section with the
    # turns its lead stands on (§N) and each act's figure plan (WRITE.md 1–2)
    dois_ = run_dois(run)
    if dois_:
        rp_ = run / "work" / "refs.md"
        rtxt = rp_.read_text(encoding="utf-8") if rp_.exists() else ""
        miss_d = [d for d in dois_ if f"- {d}" not in rtxt]
        if miss_d:
            warns.append(f"{len(miss_d)} DOI(s) not looked up ({', '.join(miss_d[:3])}): run 'md.sh refs <run>' (work/refs.md)")
        for blk in re.split(r"\n(?=- 10\.)", rtxt):
            if re.search(r"verdict: (?!ok)", blk) and "check:" not in blk:
                warns.append(f"work/refs.md: {blk.splitlines()[0][2:]} — {re.search(r'verdict: (.*)', blk).group(1)}: the DOI points at "
                             "another paper or none; fix it or add 'check: <why>'")
    if (run / "source" / "soniox.json").exists() and not (run / "work" / "transcribe-check.md").exists():
        warns.append("work/transcribe-check.md is missing: run 'md.sh transcribe-check <run>' and read it (WRITE.md 0)")
    for f_, what in (("notes.md", "the reading notes (WRITE.md 1)"), ("outline.md", "the outline (WRITE.md 2)")):
        if not (run / "work" / f_).exists():
            errs.append(f"work/{f_} is missing: write {what} before the manuscript")
    op = run / "work" / "outline.md"
    if op.exists():
        olines = op.read_text(encoding="utf-8").splitlines()
        miss_s = [s["num"] for a in doc["acts"] for s in a["sections"]
                  if not any(re.search(rf"(?<![\d.]){re.escape(s['num'])}(?![\d])", x) and "§" in x for x in olines)]
        if miss_s:
            warns.append(f"work/outline.md has no line with the section number and the turns (§N) its lead stands on for "
                         f"{', '.join(miss_s[:8])}{' …' if len(miss_s) > 8 else ''}")
        otext = "\n".join(olines)
        miss_a = []
        for a in doc["acts"]:
            if a["num"] == "00":
                continue
            seg = re.split(rf"(?m)^\W*{re.escape(a['num'])}\b", otext)
            part = seg[1][:1500] if len(seg) > 1 else ""
            if not re.search(r"(?i)\bfig|그림|사진|도표|nofig|figure|image", part):
                miss_a.append(a["num"])
        if miss_a:
            warns.append(f"work/outline.md has no figure plan for act(s) {', '.join(miss_a)} (WRITE.md 2: figures per act)")
    for pid, x in (sp.get("_people") or {}).items():
        if x.get("ko") and not str(x.get("ko_basis") or "").strip():
            warns.append(f"speakers.yaml {pid}: say where the Korean spelling '{x['ko']}' comes from (ko_basis: a page that writes it, "
                         "or '표기 규칙: <rule>' when it is a transcription)")

    # 9. a paper with more than three authors is cited as 'A, B 외'
    for place, ln in hd._body_lines(doc):
        if re.search(r"(?:[A-Z][A-Za-z'-]+(?: [A-Z][A-Za-z'-]+)*, ){3,}[A-Z]", ln) and re.search(r"논문|\b(?:19|20)\d\d\b|et al", ln):
            warns.append(f"{place}: a paper cited with four or more authors; write the first two and '외': {ln[:50]}")
    return errs, warns


def blank_pages(run: Path) -> list[str]:
    """Pages whose text ends early (more than 30% of the text area blank), except the last."""
    try:
        from PIL import Image
    except ImportError:
        return []
    pages = sorted((run / "out" / "pages").glob("p*.png"))
    out = []
    for k, pth in enumerate(pages[:-1], 1):
        im = Image.open(pth).convert("L")
        w, hgt = im.size
        top, bot = int(hgt * 0.04), int(hgt * 0.93)
        px = im.load()
        last = top
        for y in range(top, bot, 2):
            if any(px[x, y] < 200 for x in range(int(w * 0.06), int(w * 0.94), 3)):
                last = y
        blank = (bot - last) / (bot - top)
        if blank > limit("blank_page", 0.3):
            out.append((k, blank, f"PDF page {k}: the bottom {blank:.0%} is blank (a figure card or an act head pushed to the next "
                                  "page): move the figure after the next post, narrow it, or shorten or reorder the text above"))
    return out


def act_start_pages(run: Path) -> set:
    """PDF pages (1-based) whose top holds an act head: the page before may end short by design."""
    pdf = run / "out" / "handout.pdf"
    hm = run / "doc" / "handout.md"
    if not pdf.exists() or not hm.exists():
        return set()
    try:
        import pymupdf as fitz
    except ImportError:
        return set()
    nums = set(re.findall(r"^# (\d\d)\s", hm.read_text(encoding="utf-8"), re.M))
    out = set()
    with fitz.open(pdf) as d:
        for k, page in enumerate(d, 1):
            m = re.match(r"\s*(\d\d)\s*(?:·|\1\s)", page.get_text())  # an act head starts its page: '00 · …', '05 05 …'
            if m and m.group(1) in nums:
                out.add(k)
    return out


def cmd_render(a) -> None:
    hd.cmd_render(a)
    run = hd.run_dir(a.run)
    fails = []
    starts = act_start_pages(run)
    for k, blank, w in blank_pages(run):
        if k + 1 in starts:
            print("warning: " + w + " (the next page starts an act; shorten the act's end or move its figure up if it reads badly)")
        elif blank > limit("blank_page_fail", 0.4):
            fails.append(w)
            print("error: " + w)
        else:
            print("warning: " + w)
    more = []
    mp = run / "source" / "manifest.json"
    npages = len(list((run / "out" / "pages").glob("p*.png")))
    if mp.exists() and npages:
        secs_ = json.loads(mp.read_text(encoding="utf-8")).get("sections") or []
        mins = (_secs(secs_[-1]["end"]) - _secs(secs_[0]["start"])) / 60 if secs_ else 0
        pmax = math.ceil(mins / limit("page_minutes", 2)) if mins else 0
        if pmax and npages > pmax:
            more.append(f"{npages} pages for {mins:.0f} minutes (at most about {pmax}, STYLE.md 8): merge small sections, cut repetition")
            print("warning: " + more[-1])
    rj = run / "out" / "render.json"
    if rj.exists():  # a half-empty page fails the render gate that check reads
        r = json.loads(rj.read_text(encoding="utf-8"))
        r["warnings"] = [w for w in r.get("warnings", []) if "pages for" not in w] + more
        r["errors"] = [e for e in r.get("errors", []) if "is blank" not in e] + fails
        rj.write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")


def by_turn(man: dict, n: int) -> dict:
    return man["sections"][n - 1]


def caption_gates(doc: dict, figs: dict, imgs: dict) -> list[str]:
    """Warn when a caption names a thing (a name or a number; Korean words too when 'shows' is in Korean) that
    the manifest's 'shows' and 'what' do not list; a 'kind: chart' figure's pointer notes must read a number."""
    warns = []
    for a in doc["acts"]:
        for node in [a] + a["sections"]:
            for it in node["items"]:
                if it["type"] != "figure":
                    continue
                f = figs.get(it["arg"])
                e = imgs.get(f["image"]) if f else None
                if not e:
                    continue
                shows = (str(e.get("shows") or "") + " " + str(e.get("what") or "")).lower()
                cap = next((l.strip() for l in it["lines"] if l.strip() and not re.match(r"^\d+\s*\|", l.strip())), "")
                # names and numbers are compared in any language; Korean words only when 'shows' is written in Korean
                # names (a capital letter or a digit in the word) and numbers; plain lower-case words describe, they
                # do not claim, so they are not compared. A shared five-letter stem counts (cusp / cusps).
                pat = r"[A-Za-z]*[A-Z0-9][A-Za-z0-9.+-]*|\d+(?:\.\d+)?" + (r"|[가-힣]{2,}" if re.search(r"[가-힣]", shows) else "")
                stems = {x[:5] for x in re.findall(r"[a-z0-9가-힣]+", shows) if len(x) >= 5}
                for w in re.findall(pat, cap):
                    w = w.rstrip(".")
                    if not re.search(r"[A-Za-z0-9가-힣]", w) or (re.fullmatch(r"[A-Za-z]", w)):
                        continue
                    stem = re.sub(r"(?:은|는|이|가|을|를|의|에|에서|으로|로|와|과|도|만|이다|다|하고|한|된|이고)$", "", w.lower())
                    if len(stem) >= 5 and stem[:5] in stems:
                        continue
                    if re.match(r"[가-힣]", stem) and (KO_VERBAL.search(w) or any(stem[:3] in x for x in re.findall(r"[가-힣]{2,}", shows))):
                        continue   # Korean: a verb form, or the word with its particle or ending off
                    if len(stem) >= 2 and stem not in shows and w.lower() not in shows and not re.fullmatch(r"[가-힣]{2}", stem):
                        warns.append(f"figure {it['arg']}: the caption names '{w}', which images/manifest.yaml 'shows' does not list")
                if f.get("kind") == "chart":
                    for l in it["lines"]:
                        if re.match(r"^\d+\s*\|", l.strip()) and not re.search(r"\d", l.split("|", 1)[1]):
                            warns.append(f"figure {it['arg']} (chart): pointer '{l.strip()[:30]}' reads no number off the chart")
    return warns


def roadmap_times(html: str, doc: dict, man: dict) -> str:
    """Fill the cover roadmap's empty page slot with each act's recording time range."""
    by = {t["n"]: t for t in man["sections"]}
    texts = []
    for a in doc["acts"]:
        m = _minutes(a.get("_src") or [], man)
        texts.append(f"녹취 {m}분" if m else "")
    it = iter(texts)
    return re.sub(r'<span class="rm-p"></span>', lambda m: f'<span class="rm-p">{html_mod.escape(next(it, ""))}</span>', html)


def josa(word: str, with_final: str, without: str) -> str:
    ch = word.strip()[-1:] if word.strip() else ""
    if "가" <= ch <= "힣":
        return with_final if (ord(ch) - 0xAC00) % 28 else without
    return without


_lecture_build = hd.build


def allowed_words(run: Path) -> list[str]:
    out = [str(e.get("word") if isinstance(e, dict) else e) for e in CUES.get("allow", [])]
    gp = run / "doc" / "glossary.yaml"
    if gp.exists():
        out += [str(e["use"]) for e in (hd.load_yaml_file(gp) or []) if isinstance(e, dict) and e.get("use") and lang_of(str(e["use"])) == "ko"]
    return out


def media_check_slop(html: str) -> None:
    """hd.check_slop over everything the reader sees (cover, cast, captions included), except words the run
    allows: Korean forms its glossary decides ('use') and doc/cues.yaml 'allow' entries ({word, why}).
    A phrase list bans figurative uses; the same word can be the literal term of a topic."""
    i = html.find("<body")
    text = html[i if i >= 0 else 0:]
    text = re.sub(r"<style.*?</style>|<script.*?</script>", " ", text, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html_mod.unescape(text)
    allow = [w for w in _CTX.get("allow", []) if w]
    spans = [(m.start(), m.end()) for w in allow for m in re.finditer(re.escape(w), text)]
    hits = []
    for pat, fix in hd.SLOP_PHRASES:
        for m in re.finditer(pat, text, re.M):
            if any(a <= m.start() and m.end() <= b for a, b in spans):
                continue
            ctx = text[max(0, m.start() - 25):m.end() + 25].replace("\n", " ")
            hits.append(f"  '{m.group(0)}' -> {fix}: ...{ctx}... (a literal term of the topic: add it to doc/glossary.yaml "
                        "or to 'allow' in doc/cues.yaml with why)")
    if hits:
        raise SystemExit("Translationese / AI-slop phrasing:\n" + "\n".join(hits))


hd.check_slop = media_check_slop

# a guest is the subject of their own views in a talk handout (STYLE.md 3), named with surname + title ('박 교수는');
# a bare '교수는' (the lecturer as subject) stays banned
hd.FORBIDDEN = [(r"교수님|강의자는|(?<![가-힣] )교수는", "name the speaker (surname + title, '박 교수는'); a bare '교수는' hides who")
                if "교수는" in pat else (pat, why) for pat, why in hd.FORBIDDEN]
_hd_structure_gates = hd.structure_gates


def media_structure_gates(*a, **k):
    """lecture's structure gates, except that the prologue's versus card is optional in media: a talk that names no
    cost does not fill one (STYLE.md 2)."""
    return [e for e in _hd_structure_gates(*a, **k) if not e.startswith("prologue: needs a ':::versus'")]


hd.structure_gates = media_structure_gates


def build(run: Path):
    man = hd.manifest(run)
    if man.get("kind") != "media":
        raise SystemExit("this run was not ingested by the media tool (source/manifest.json)")
    cue_errs = load_cues(run)
    sp, sp_errs = load_speakers(run, man)
    sp["_turn_labels"] = {t["n"]: t["label"] for t in man["sections"]}
    asr, asr_errs = load_asr(run)
    imgs, img_errs, img_warns = load_images(run)
    figs_list, _ = load_figures(run)
    _CTX.clear()
    _CTX.update(speakers=sp, images=imgs, man=man, figs={f.get("name"): f for f in figs_list if isinstance(f, dict)},
                allow=allowed_words(run))
    off = load_official(run, sp) if sp.get("_people") else None
    if off:
        align_official(man, asr, off)
    html, errs, warns, doc = _lecture_build(run)
    errs = list(errs) + [f"[speakers] {e}" for e in sp_errs] + [f"[asr] {e}" for e in asr_errs] + [f"[images] {e}" for e in img_errs] + cue_errs
    warns = list(warns) + img_warns
    if sp.get("_people"):
        fx = []
        for t in man["sections"]:
            turn_segments(t["n"], toks(correct(t["text"], asr)), sp, fx)
        errs += [f"[speakers] {e}" for e in fx]
        if off:
            errs += [f"[speakers] {e}" for e in official_speaker_gates(man, sp, asr, off)]
    else:
        warns.append("no speakers.yaml people: the official transcript was not aligned")
    if not off:
        warns.append(f"no {OFFICIAL.as_posix()}: quotes and speakers are checked against the ASR only")
    if isinstance(doc, dict) and doc.get("acts") is not None:
        qe, qw, nq = quote_gates(doc, man, sp, asr, off)
        errs += [f"[quotes] {e}" for e in qe]
        warns += qw
        doc["quotes"] = nq
        ie, iw = image_gates(run, _CTX["figs"], imgs)
        errs += [f"[images] {e}" for e in ie]
        warns += iw + caption_gates(doc, _CTX["figs"], imgs)
        we, ww = writing_gates(doc, man, sp, asr, off, run)
        errs += [f"[text] {e}" for e in we]
        warns += ww
        pe, pw = polish_gates(doc, man, sp, asr, off, run, _CTX["figs"], imgs)
        errs += [f"[text] {e}" for e in pe]
        warns += pw
        pe, pw = pair_gates(doc, man, sp, asr, off, run, _CTX["figs"], imgs)
        errs += [f"[text] {e}" for e in pe]
        warns += pw
        if off:
            oe, ow = official_reports(run, man, asr, off, doc)
            errs += [f"[official] {e}" for e in oe]
            warns += ow
        if html is not None:
            # the quote times were resolved by quote_gates: render again so the page shows each turn's time
            try:
                html2 = hd.build_page(doc, _CTX["figs"], run, man)
                html2 = hd.bind_math_particles(hd.thread_lines(html2))
                html = roadmap_times(add_cast(html2, sp), doc, man)
            except hd.ParseError as e:
                errs.append(str(e))
            errs += [f"[text] {e}" for e in text_gates(doc, html, asr)]
            (run / "out" / "handout.src.html").write_text(html, encoding="utf-8")
    return html, errs, warns, doc


hd.build = build


def _voice_python() -> Path:
    """A venv for the voice check, made once: resemblyzer without its declared 'webrtcvad' (which needs a C
    compiler on some systems), with the prebuilt 'webrtcvad-wheels' that provides the same module.
    MEDIA_VOICE_VENV names the folder (default: a cache folder in the home directory)."""
    import os
    import subprocess
    d = Path(os.environ.get("MEDIA_VOICE_VENV") or Path.home() / ".cache" / "handout-pipeline" / "voice-venv")
    py = d / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not py.exists():
        print(f"setting up the voice check in {d} (once; downloads torch for the CPU)")
        subprocess.run(["uv", "venv", "--quiet", "--python", "3.12", str(d)], check=True)
        subprocess.run(["uv", "pip", "install", "--quiet", "--python", str(py), "--no-deps", "resemblyzer"], check=True)
        subprocess.run(["uv", "pip", "install", "--quiet", "--python", str(py), "torch", "librosa", "soundfile", "numpy",
                        "scipy", "typing_extensions", "webrtcvad-wheels"], check=True)
    return py


REVIEW_HEAD = """# 독자 검토: 쓴 사람의 응답

이 파일은 쓴 사람이 쓴다. 검토자의 기록(work/review-raw.md)은 검토자만 쓴다(media/REVIEW.md).
md.sh review가 검토자가 mechanism이 아니라고 본 물음마다 칸을 만든다(이미 쓴 칸은 남긴다).

  - Q: <검토자의 물음 그대로>
    response: <원고에 무엇을 더하거나 고쳤는가. 검토자가 다시 보고 review-raw.md에 recheck:를 적는다>

파일 끝 '## 제목' 블록: claim:(제목·헤드라인의 자료 주장), recount:(원자료로 다시 센 결과와 출처),
period:(센 기간. 녹음 시점까지. 녹음 시점을 무엇으로 좁혔는가).
"""

REVIEW_VERDICTS = ("mechanism", "restatement", "missing", "wrong")


def _review_blocks(text: str) -> dict:
    """'## N.M' blocks of review files -> [{q, and the 'key: value' lines under it}]."""
    out, cur = {}, None
    for ln in text.splitlines():
        m = re.match(r"^##\s+(\d+(?:\.\d+)?)\b", ln)
        if m:
            cur = m.group(1)
            out[cur] = []
            continue
        if ln.startswith("## "):
            cur = None
            continue
        if cur is None:
            continue
        mq = re.match(r"^\s*-\s*Q:\s*(.*)$", ln)
        if mq:
            out[cur].append({"q": mq.group(1).strip()})
        elif out[cur] and re.match(r"^\s+[a-z_]+:", ln):
            k, _, v = ln.strip().partition(":")
            out[cur][-1][k] = v.strip()
    return out


def _act_review_blocks(text: str) -> dict:
    """'## 막 NN' blocks of work/review-raw.md -> the block's text."""
    return {m.group(1).zfill(2): m.group(2) for m in re.finditer(r"(?ms)^##\s*(?:막|act)\s*(\d+)\b(.*?)(?=^##\s|\Z)", text)}


def _norm_q(x: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[“”\"'‘’]", "", x)).strip().rstrip("?").strip()


def review_final(q: dict) -> tuple[str, str]:
    """A reviewer's question -> (final verdict, final quote): the recheck: line when the writer changed the page."""
    v, quote = (q.get("verdict") or "").split()[0:1] or [""], q.get("quote") or ""
    v = v[0].lower() if v else ""
    rc = q.get("recheck") or ""
    if rc:
        m = re.match(r"(\w+)\s*(.*)$", rc)
        v, quote = m.group(1).lower(), (m.group(2) or quote)
    return v, quote


def restatement(question: str, quote: str) -> bool:
    """An answer that only says the question back ('단백질은 복사할 수 없어서…' to '왜 단백질은 복사할 수 없나?'):
    it adds fewer than two content words of its own and no step of a mechanism."""
    qs = _ko_stems(question) | _anchors(question, {})
    words = " ".join(review_quotes(quote))
    new = {w for w in (_ko_stems(words) | _anchors(words, {})) if not any(w == x or w.startswith(x) or x.startswith(w) for x in qs)}
    mech = CUES["page"].get("mechanism")
    return len(new) < 2 and not (mech and mech.search(words) and len(new) >= 1)


def _section_page_text(s: dict) -> str:
    parts = [l for p in _paras(s) for l in p]
    for it in s["items"]:
        if it["type"] in ("note", "figure", "table", "formula"):
            parts += list(it.get("lines") or [])
        elif it["type"] == "quote":
            parts += parse_quote(it)["ko"]
    parts += [(s.get("lead") or {}).get("q", "")] + list((s.get("lead") or {}).get("lines") or [])
    return re.sub(r"\s+", " ", " ".join(parts))


def _outline_block(olines: list[str], num: str) -> str:
    """The outline lines of one section: the line naming it and the lines under it, up to the next section."""
    idx = [i for i, x in enumerate(olines) if re.match(rf"\s*(?:#+|[-*])?\s*(?<![\d.]){re.escape(num)}(?![\d])", x)] or \
          [i for i, x in enumerate(olines) if re.search(rf"(?<![\d.]){re.escape(num)}(?![\d])", x)]
    blks = []
    for i0 in idx:
        j = i0 + 1
        while j < len(olines) and j < i0 + 14 and not re.match(r"\s*(?:#|-\s*\d+\.\d+\b|\d+\.\d+\b)", olines[j]):
            j += 1
        blks.append("\n".join(olines[i0:j]))
    return "\n".join(blks)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def review_gates(run: Path, doc: dict) -> list[str]:
    """The plan, the reader review (questions before the page, by someone who did not write it) and the writer's
    response (WRITE.md 2 and 7, REVIEW.md). The build shows these as warnings while the handout grows; 'check' fails."""
    probs = []
    secs = [s for a in doc["acts"] if a["num"] != "00" for s in a["sections"]]
    op = run / "work" / "outline.md"
    olines = op.read_text(encoding="utf-8").splitlines() if op.exists() else []
    for s in secs:
        if not re.search(r"(?:chain|사슬):[^\n]*(?:→|->)[^\n]*(?:→|->)", _outline_block(olines, s["num"])):
            probs.append(f"work/outline.md {s['num']}: write the section's question and its mechanism chain "
                         "('chain: A → B → C', the steps the answer explains) before the body (WRITE.md 2)")
    w = run / "work"
    qp, pp, rp, wp = w / "review-questions.md", w / "review-page.md", w / "review-raw.md", w / "review.md"
    if not qp.exists():
        return probs + ["work/review-questions.md is missing: the reviewer reads 'md.sh review <run> --ask' (the outline's "
                        "questions and the talk, not the page) and writes the student's questions first (REVIEW.md)"]
    qtext = qp.read_text(encoding="utf-8")
    asked = _review_blocks(qtext)
    for s in secs:
        n_q = len([q for q in asked.get(s["num"], []) if q["q"].strip("<>? ")])
        if n_q < limit("review_questions", 2):
            probs.append(f"work/review-questions.md {s['num']}: {n_q} question(s); the reviewer asks at least "
                         f"{int(limit('review_questions', 2))} 'why/how' questions before seeing the page")
    if not pp.exists():
        return probs + ["work/review-page.md is missing: after the questions are written, 'md.sh review <run> --page' gives the "
                        "reviewer the page"]
    mh = re.search(r"questions-sha256:\s*(\w+)", pp.read_text(encoding="utf-8"))
    if not mh or mh.group(1) != _sha(qtext):
        probs.append("work/review-questions.md changed after the page was shown to the reviewer (review-page.md records the "
                     "questions it was made for): questions are written before the page, not fitted to it")
    if not rp.exists():
        return probs + ["work/review-raw.md is missing: the reviewer marks each question's answer on the page "
                        "(mechanism / restatement / missing / wrong) there (REVIEW.md)"]
    rtext = rp.read_text(encoding="utf-8")
    if not re.search(r"(?m)^reviewer:\s*\S", rtext):
        probs.append("work/review-raw.md: name the reviewer on a 'reviewer:' line (who read it: a fresh subagent, a person); the "
                     "writer does not review their own page")
    raw = _review_blocks(rtext)
    norm = lambda x: re.sub(r"\s+", " ", re.sub(r"[“”\"'‘’]", "", x)).strip()
    beyond: dict = {}
    for s in secs:
        page = norm(_section_page_text(s))
        want = {_norm_q(q["q"]) for q in asked.get(s["num"], [])}
        got = raw.get(s["num"], [])
        if {_norm_q(q["q"]) for q in got} != want:
            probs.append(f"work/review-raw.md {s['num']}: the questions differ from review-questions.md; the reviewer marks the "
                         "questions asked before the page, as asked")
        for q in got:
            first = (q.get("verdict") or "").split()[:1]
            if not first or first[0].lower() not in REVIEW_VERDICTS:
                probs.append(f"work/review-raw.md {s['num']}: '{q['q'][:30]}' needs verdict: {' | '.join(REVIEW_VERDICTS)}")
                continue
            v, quote = review_final(q)
            if v == "beyond" and q.get("recheck"):
                # the reviewer agrees the talk does not answer it and the page does not pretend to (REVIEW.md 1)
                beyond[s["num"]] = beyond.get(s["num"], 0) + 1
                if beyond[s["num"]] > limit("review_beyond", 1):
                    probs.append(f"work/review-raw.md {s['num']}: {beyond[s['num']]} questions marked beyond the talk; at most "
                                 f"{int(limit('review_beyond', 1))} per section, the rest are answered on the page")
                continue
            if v != "mechanism":
                probs.append(f"work/review-raw.md {s['num']}: '{q['q'][:30]}' is {v} on the page; the writer answers it in the "
                             "manuscript and the reviewer marks recheck: mechanism \"<the new words>\"")
                continue
            gone = [x for x in review_quotes(quote) if norm(x) not in page]
            if not quote or gone:
                probs.append(f"work/review-raw.md {s['num']}: the answer to '{q['q'][:30]}' quotes words not in section {s['num']} "
                             f"(each quote is copied from the page): {(gone or [''])[0][:40]}")
            elif restatement(q["q"], quote):
                probs.append(f"work/review-raw.md {s['num']}: the answer to '{q['q'][:30]}' says the question back (no step of "
                             "how or why); a restatement counts as missing")
    acts_ = _act_review_blocks(rtext)
    for a in doc["acts"]:
        if a["num"] == "00":
            continue
        blk = acts_.get(a["num"])
        if blk is None:
            probs.append(f"work/review-raw.md: no '## 막 {a['num']}' block (A–G, one line each, and a line per quote)")
            continue
        miss = [k for k in "ABCDEFG" if not re.search(rf"(?m)^\s*-?\s*{k}\s*[:：]\s*\S", blk)]
        if miss:
            probs.append(f"work/review-raw.md 막 {a['num']}: items {', '.join(miss)} missing (REVIEW.md: one line each, 'none' if none)")
        for s in a["sections"]:
            for it in s["items"]:
                if it["type"] == "quote":
                    t_ = str(it.get("arg") or "").split()[0] if it.get("arg") else ""
                    if t_ and t_ not in blk:
                        probs.append(f"work/review-raw.md 막 {a['num']}: no line for quote {t_} (what is lost if it were paraphrased)")
    wtext = wp.read_text(encoding="utf-8") if wp.exists() else ""
    resp = {_norm_q(q["q"]): q for qs_ in _review_blocks(wtext).values() for q in qs_}
    for s in secs:
        for q in raw.get(s["num"], []):
            first = ((q.get("verdict") or "").split()[:1] or [""])[0].lower()
            if first in REVIEW_VERDICTS and first != "mechanism" and not (resp.get(_norm_q(q["q"])) or {}).get("response"):
                probs.append(f"work/review.md {s['num']}: '{q['q'][:30]}' was {first}; write response: (what the page now says)")
    tb = re.search(r"(?ms)^##\s*(?:제목|title)\b(.*?)(?=^##\s|\Z)", wtext)
    if not tb or not re.search(r"(?m)^\s*-?\s*claim:\s*\S", tb.group(1)) or not re.search(r"(?m)^\s*-?\s*recount:\s*\S", tb.group(1)):
        probs.append("work/review.md: add a '## 제목' block: 'claim:' (what the title and headline claim from data), 'recount:' "
                     "(the recount from primary data and its source, or 'no data claim') and 'period:'")
    elif not re.search(r"(?mi)^\s*-?\s*recount:\s*no data claim", tb.group(1)) and not re.search(r"(?m)^\s*-?\s*period:\s*\S", tb.group(1)):
        probs.append("work/review.md '## 제목': add 'period:' (the recount runs to the recording date, not the upload date, and "
                     "says what dates the recording)")
    return probs


def _section_turn_text(s: dict, by: dict, asr: list, sp: dict) -> list[str]:
    out = []
    for n in s.get("_src") or []:
        if n in by:
            who = ", ".join(sorted({w for _, _, w in turn_segments(n, toks(correct(by[n]["text"], asr)), sp)}))
            out.append(f"§{n} {short_time(by[n]['start'])} {who}: {correct(by[n]['text'], asr)}")
    return out


def cmd_review(a) -> None:
    """The reader review in three steps (REVIEW.md): --ask gives the reviewer the outline's questions and the talk;
    --page gives the page once the questions are written; without a flag, work/review.md gets a response slot for
    each question the reviewer did not find answered by a mechanism."""
    run = hd.run_dir(a.run)
    doc = hd.parse_manuscript((run / "doc" / "handout.md").read_text(encoding="utf-8"))
    secs = [(a_, s) for a_ in doc["acts"] if a_["num"] != "00" for s in a_["sections"]]
    w = run / "work"
    if getattr(a, "ask", False):
        man = hd.manifest(run)
        sp, _ = load_speakers(run, man)
        sp["_turn_labels"] = {t["n"]: t["label"] for t in man["sections"]}
        asr, _ = load_asr(run)
        by = {t["n"]: t for t in man["sections"]}
        olines = (w / "outline.md").read_text(encoding="utf-8").splitlines() if (w / "outline.md").exists() else []
        out = ["# 검토자에게: 물음 먼저", "",
               "페이지(핸드아웃)는 아직 보지 않는다. 절마다 outline의 물음과 그 절이 쓰는 녹취를 읽고, 이 분야를 처음 배우는",
               "학생이 물을 '왜 / 어떻게' 물음을 2–3개 work/review-questions.md에 적는다(꼴은 REVIEW.md).", ""]
        for a_, s in secs:
            blk = _outline_block(olines, s["num"])
            # the question the section answers: the outline's, else the section's lead question
            qline = next((x.strip() for x in blk.splitlines() if "?" in x), "") or str((s.get("lead") or {}).get("q") or "")
            out += [f"## {s['num']} {s['title']}", f"outline 물음: {qline}", ""] + _section_turn_text(s, by, asr, sp) + [""]
        (w / "review-ask.md").write_text("\n".join(out), encoding="utf-8")
        print(f"work/review-ask.md: {len(secs)} sections; the reviewer writes work/review-questions.md before seeing the page")
        return
    if getattr(a, "page", False):
        qp = w / "review-questions.md"
        if not qp.exists():
            raise SystemExit("work/review-questions.md is missing: the reviewer writes the questions first (--ask)")
        qtext = qp.read_text(encoding="utf-8")
        out = ["# 검토자에게: 페이지", "", f"questions-sha256: {_sha(qtext)}", "",
               "물음을 적은 뒤에 읽는다. out/handout.html을 열어 읽고(그림과 함께), 물음마다 답이 되는 페이지의 말을 따옴표로",
               "옮기고 mechanism / restatement / missing / wrong 가운데 하나로 적는다. 아래는 절마다 페이지의 글이다(대조용).", ""]
        last = None
        for a_, s in secs:
            if a_["num"] != last:
                last = a_["num"]
                qs_ = [f"인용 {str(it.get('arg') or '').split()[0]}: {' '.join(parse_quote(it)['ko'])[:160]}"
                       for s2 in a_["sections"] for it in s2["items"] if it["type"] == "quote" and it.get("arg")]
                out += [f"## 막 {a_['num']} {a_.get('title', '')}", "(이 막의 인용. 막 블록에 인용마다 한 줄을 쓴다)"] + qs_ + [""]
            out += [f"## {s['num']} {s['title']}", _section_page_text(s), ""]
        (w / "review-page.md").write_text("\n".join(out), encoding="utf-8")
        print("work/review-page.md: the reviewer now reads the page and writes work/review-raw.md (REVIEW.md)")
        return
    rp = w / "review-raw.md"
    raw = _review_blocks(rp.read_text(encoding="utf-8")) if rp.exists() else {}
    wp = w / "review.md"
    old = wp.read_text(encoding="utf-8") if wp.exists() else ""
    have = {_norm_q(q["q"]): q for qs_ in _review_blocks(old).values() for q in qs_}
    out = [REVIEW_HEAD]
    for a_, s in secs:
        open_ = [q for q in raw.get(s["num"], []) if ((q.get("verdict") or "").split()[:1] or [""])[0].lower() not in ("", "mechanism")]
        if not open_:
            continue
        out.append(f"## {s['num']} {s['title']}")
        for q in open_:
            out += [f"- Q: {q['q']}", f"  response: {(have.get(_norm_q(q['q'])) or {}).get('response', '')}"]
        out.append("")
    other = [p_.rstrip() + "\n" for p_ in re.split(r"(?m)^(?=##\s)", old) if re.match(r"##\s+(?!\d)", p_)]
    out += other if any(re.match(r"##\s*(?:제목|title)\b", p_) for p_ in other) else other + ["## 제목\n- claim: \n- recount: \n- period: \n"]
    wp.write_text("\n".join(out), encoding="utf-8")
    print(f"work/review.md: response slots for {sum(1 for x in out if x.startswith('- Q:'))} question(s) (media/REVIEW.md)")


# ================================================================ fact check (REVIEW.md: the second reviewer)

FACT_VERDICTS = ("ok", "speaker", "wrong", "unsupported")
RULE_WORDS = re.compile(r"보통|대개|일반적으로|흔히|늘 |항상|언제나|모든 |어느 [가-힣]+도|반드시|\b(?:always|usually|generally|every|all)\b")


def factcheck_statements(doc: dict, names: dict) -> list[tuple[str, str, str]]:
    """What the fact checker checks: (place, kind, sentence) for every sentence the page states (leads' answers, body,
    notes, the prologue's intro), one sentence per entry. kind: 'attribution' when it names a speaker or keeps a view,
    'rule' when the document states a general rule in its own voice, 'note', else 'own'."""
    stance = CUES["page"]["stance"]
    out = []

    def sentences(lines):
        buf = []
        for ln in lines:
            ln = ln.strip()
            if not ln or ln.startswith(("|", "?")) or re.fullmatch(r"\[[^\]]+\]", ln):
                continue
            buf.append(ln)
            if re.search(r"[.!?]$|[.!?][)\]”\"']$", ln):
                yield " ".join(buf)
                buf = []
        if buf:
            yield " ".join(buf)

    for a in doc["acts"]:
        for node in [a] + a["sections"]:
            place = node["num"]
            groups = [[x for x in (node.get("lead") or {}).get("lines") or [] if not x.strip().endswith("?")]]
            groups += [p for p in _paras(node)] if node is not a or a["num"] == "00" else []
            groups += [it.get("lines") or [] for it in node["items"] if it["type"] == "intro"]
            for gr in groups:
                for sx in sentences(gr):
                    named = any(_has_name(sx, nm) for nm in names) or bool(CUES["page"]["speaker_ref"].search(sx))
                    kind = "attribution" if named or (stance.search(sx) and named) else \
                        ("rule" if RULE_WORDS.search(sx) and not re.search(r"\d", sx) else "own")
                    out.append((place, kind, sx))
            for it in node["items"]:
                if it["type"] == "note":
                    for ln in it.get("lines") or []:
                        if ln.strip():
                            out.append((place, "note", ln.strip()))
    return out


def parse_factcheck(text: str) -> dict:
    """work/factcheck.md -> {normalized sentence: {kind, verdict, source, …}}."""
    out, cur = {}, None
    for ln in text.splitlines():
        m = re.match(r'^\s*-\s*"(.*)"\s*$', ln)
        if m:
            cur = {"s": m.group(1)}
            out[_fc_norm(m.group(1))] = cur
            continue
        if cur is not None and re.match(r"^\s+[a-z_]+:", ln):
            k, _, v = ln.strip().partition(":")
            cur[k] = v.strip()
        elif ln.startswith("#"):
            cur = None
    return out


def _fc_norm(x: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[“”\"'‘’]", "", x)).strip()


FC_SRC = re.compile(r"https?://|§\d|10\.\d{4,}/|arXiv|논문|교과서|paper|textbook|\bet al\b|\b(?:19|20)\d\d\b|calculation|계산|일반 지식|\bch\. ?\d|handout|이 문서|derived|follows from|inference|추론|geometry|기하|idiom|[A-Z][A-Za-z]+ (?:19|20)\d\d|\b[\w-]+\.(?:org|gov|com|edu|int|net|kr|jp|de|uk)\b")


def factcheck_gates(run: Path, doc: dict, sp: dict) -> list[str]:
    """Every sentence on the page has a fact-check verdict from a checker who read the talk and the sources
    (work/factcheck.md, REVIEW.md); wrong and unsupported ones are fixed before 'check' passes."""
    fp = run / "work" / "factcheck.md"
    if not fp.exists():
        return ["work/factcheck.md is missing: 'md.sh factcheck <run>' lists every sentence; a fact checker with the talk and "
                "the web gives each a verdict and a source (REVIEW.md)"]
    text = fp.read_text(encoding="utf-8")
    probs = []
    if not re.search(r"(?m)^checker:\s*\S", text):
        probs.append("work/factcheck.md: name the checker on a 'checker:' line (a subagent with the talk and the web, a person); "
                     "the writer does not check their own page")
    have = parse_factcheck(text)
    missing = []
    for place, kind, sx in factcheck_statements(doc, _names(sp)):
        e = have.get(_fc_norm(sx))
        if not e:
            missing.append(f"{place}: {sx[:50]}")
            continue
        v = (e.get("verdict") or "").split()[:1]
        v = v[0].lower() if v else ""
        if v not in FACT_VERDICTS:
            probs.append(f"work/factcheck.md {place}: '{sx[:40]}' needs verdict: {' | '.join(FACT_VERDICTS)}")
        elif v in ("wrong", "unsupported"):
            probs.append(f"work/factcheck.md {place}: '{sx[:40]}' is {v} ({(e.get('note') or e.get('source') or '')[:60]}); "
                         "fix or cut the sentence on the page, then have it checked again")
        elif v == "ok" and not (FC_SRC.search(e.get("source") or "") or
                                (len((e.get("source") or "").split()) >= 3 and re.search(r"[A-Z][a-z]", e.get("source") or ""))):
            probs.append(f"work/factcheck.md {place}: '{sx[:40]}' is ok but names no source it was checked against")
        elif v == "speaker" and not re.search(r"§\d", e.get("source") or ""):
            probs.append(f"work/factcheck.md {place}: '{sx[:40]}' is the speaker's: give the turn (§N) that says it")
        if (e.get("kind") or kind) == "rule" and not (e.get("exceptions") or "").strip():
            probs.append(f"work/factcheck.md {place}: '{sx[:40]}' states a general rule; list the document's own examples that "
                         "break it (exceptions: none, or the example and the fix)")
    if missing:
        probs.append(f"work/factcheck.md: {len(missing)} sentence(s) on the page have no verdict (new or changed since the check: "
                     f"run 'md.sh factcheck <run>' and have them checked): {missing[0]}")
    return probs


def cmd_factcheck(a) -> None:
    """Write work/factcheck.md: every sentence on the page, keeping the verdicts of sentences that did not change."""
    run = hd.run_dir(a.run)
    doc = hd.parse_manuscript((run / "doc" / "handout.md").read_text(encoding="utf-8"))
    man = hd.manifest(run)
    sp, _ = load_speakers(run, man)
    fp = run / "work" / "factcheck.md"
    old = fp.read_text(encoding="utf-8") if fp.exists() else ""
    have = parse_factcheck(old)
    checker = re.search(r"(?m)^checker:.*$", old)
    out = ["# 사실 검토", "",
           "md.sh factcheck가 페이지의 문장을 모두 적는다(고치지 않은 문장의 판정은 남긴다). 검토자는 녹취와 웹을 보고 문장마다",
           "verdict: ok(출처와 맞음) | speaker(그 사람의 말로 맞게 옮김, §N) | wrong | unsupported, source:(URL, 논문, 교과서, §N),",
           "필요하면 note:를 적는다. kind: rule인 문장(일반 규칙)은 exceptions:에 문서 자신이 든 예 가운데 예외를 적는다(media/REVIEW.md).",
           "", checker.group(0) if checker else "checker: ", ""]
    cur = None
    n_new = 0
    for place, kind, sx in factcheck_statements(doc, _names(sp)):
        if place != cur:
            out += ["", f"## {place}"]
            cur = place
        e = have.get(_fc_norm(sx)) or {}
        n_new += not (e.get("verdict") or "").strip()
        out += [f'- "{sx}"', f"  kind: {e.get('kind') or kind}", f"  verdict: {e.get('verdict', '')}", f"  source: {e.get('source', '')}"]
        for k in ("note", "exceptions"):
            if e.get(k) or (k == "exceptions" and (e.get("kind") or kind) == "rule"):
                out.append(f"  {k}: {e.get(k, '')}")
    fp.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"work/factcheck.md: {sum(1 for x in out if x.startswith('- \"'))} sentence(s), {n_new} without a verdict (media/REVIEW.md)")


def cmd_check(a) -> None:
    """The lecture check (build, numbers, render) plus the media gate 'review' (the plan and the reader review,
    WRITE.md 2 and 7); with --share also: every figure's image may travel with the handout (redistribute: yes)."""
    run = hd.run_dir(a.run)
    html, errs, warns, doc = hd.build(run)
    num_notes: list[str] = []
    gates = {"build": errs, "numbers": hd.run_numbers(run, num_notes)}
    rj = run / "out" / "render.json"
    if html is None:
        gates["render"] = ["no page built"]
    elif not rj.exists():
        gates["render"] = ["out/render.json missing: run render"]
    else:
        r = json.loads(rj.read_text(encoding="utf-8"))
        if r.get("src_sha256") != hd.sha256(run / "out" / "handout.src.html"):
            gates["render"] = ["the page changed since the last render: run render again"]
        else:
            gates["render"] = r.get("errors", [])
        for p in r.get("near_empty_pages", []):
            warns.append(f"PDF page {p['page']} is nearly empty ({p['chars']} characters, no figure): "
                         "an act tail that spilled onto a new page; tighten the act's last section")
    md_doc = hd.parse_manuscript((run / "doc" / "handout.md").read_text(encoding="utf-8"))
    gates["review"] = review_gates(run, md_doc)
    man_ = hd.manifest(run)
    sp_, _ = load_speakers(run, man_)
    gates["factcheck"] = factcheck_gates(run, md_doc, sp_)
    # the claims check: a flagged line stands only with a written reason (an empty check: let review-time lines through)
    cp_ = run / "work" / "claims.md"
    gates["claims"] = []
    if cp_.exists():
        cur_ = None
        for x in cp_.read_text(encoding="utf-8").splitlines():
            m_ = re.match(r"^- \[([^\]]+)\] (.+)$", x)
            if m_:
                cur_ = (m_.group(1), m_.group(2))
            elif cur_ and x.strip().startswith("check:"):
                if not x.strip()[6:].strip():
                    gates["claims"].append(f"work/claims.md [{cur_[0]}] '{cur_[1][:50]}': fix the line or write check: <why it stands>")
                cur_ = None
    warns = [w for w in warns if not w.startswith("plan and review:")]
    if getattr(a, "share", False):
        figs = {f.get("name"): f for f in (hd.load_yaml_file(run / "doc" / "figures.yaml") or []) if isinstance(f, dict)}
        imgs = {e.get("file"): e for e in (hd.load_yaml_file(run / "images" / "manifest.yaml") or []) if isinstance(e, dict)}
        names = re.findall(r"^:::\s*figure\s+(\S+)", (run / "doc" / "handout.md").read_text(encoding="utf-8"), re.M)
        gates["share"] = [f"figure {n} ({(figs.get(n) or {}).get('image')}): redistribute is not yes; replace it or cut it"
                          for n in names if str((imgs.get((figs.get(n) or {}).get("image")) or {}).get("redistribute")) != "yes"]
    ok = all(not v for v in gates.values())
    report = {"pass": ok, "gates": gates, "warnings": warns, "notes": num_notes,
              "metrics": hd.page_metrics(html) if html else {}}
    (run / "out").mkdir(exist_ok=True)
    (run / "out" / "check.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    for k, v in gates.items():
        print(f"[{'ok' if not v else 'FAIL'}] {k}" + "".join(f"\n   - {e}" for e in v))
        if k == "numbers":
            for x in num_notes:
                print(f"   note: {x}")
    for w in warns:
        print("warning:", w)
    print(json.dumps(report["metrics"], ensure_ascii=False))
    c = (doc or {}).get("causes") if isinstance(doc, dict) else None
    if c:
        print(f"causes: {c['count']} body sentences state a cause and {c['analogies']} are analogies; "
              f"{c['with_source']} mapped to a source § (work/causes.md)")
    print("ALL GATES PASS" if ok else "GATES FAILED")
    if not ok:
        raise SystemExit(1)


def cmd_voice(a) -> None:
    """Optional voice check of the speakers given to turns (media/voice.py, extra packages, no keys):
    writes work/voice.md, listing turns whose voice is nearer another speaker and turn starts where the
    voice does not change with the label. The build reads work/voice-out.json only for assign entries with
    speaker: voice."""
    import shutil
    import subprocess
    run = hd.run_dir(a.run)
    man = hd.manifest(run)
    sp, errs = load_speakers(run, man)
    sp["_turn_labels"] = {t["n"]: t["label"] for t in man["sections"]}
    asr, _ = load_asr(run)
    audio = Path(a.audio) if a.audio else next((p for p in sorted((run / "source").glob("*"))
                                                if p.suffix.lower() in (".wav", ".mp3", ".m4a", ".webm", ".opus", ".ogg", ".flac", ".mp4")), None)
    if not audio or not audio.exists():
        raise SystemExit("no audio: put the recording in source/ or pass --audio <file>")
    wav = run / "work" / "audio16k.wav"
    if not wav.exists() or wav.stat().st_mtime < audio.stat().st_mtime:
        if not shutil.which("ffmpeg"):
            raise SystemExit("ffmpeg is needed to decode the audio to 16 kHz mono")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(audio), "-ac", "1", "-ar", "16000", str(wav)], check=True)
    rows = []
    for i, t in enumerate(man["sections"]):
        segs = turn_segments(t["n"], toks(correct(t["text"], asr)), sp)
        whos = {w for _, _, w in segs}
        end = man["sections"][i + 1]["start"] if i + 1 < len(man["sections"]) else (t.get("end") or t["start"])
        rows.append({"n": t["n"], "start": _secs(t["start"]), "end": _secs(end) or _secs(t["start"]) + 5,
                     "who": segs[0][2] if len(whos) == 1 else "?"})
    tj, oj = run / "work" / "voice-in.json", run / "work" / "voice-out.json"
    tj.write_text(json.dumps(rows), encoding="utf-8")
    # seeds: a clean stretch of each person's own voice (people[].voice: 'MM:SS-MM:SS', picked by ear, e.g. the
    # self-introduction); without them a person's reference is the mean of the turns given to them, which is circular
    # when the recognizer merged two people under one label
    seeds = {}
    for pid, x in sp.get("_people", {}).items():
        try:
            anc_ = hd.parse_src_ranges(str(x.get("anchor") or "")) if x.get("anchor") else []
        except Exception:
            anc_ = []
        for r_ in rows:
            if r_["n"] in anc_:
                seeds.setdefault(pid, []).append([r_["start"], min(r_["end"], r_["start"] + 60)])
        for v in ([x.get("voice")] if isinstance(x.get("voice"), str) else x.get("voice") or []):
            m_ = re.fullmatch(r"\s*([\d:.]+)\s*[-–]\s*([\d:.]+)\s*", str(v))
            sec_f = lambda s_: sum(float(x) * 60 ** k for k, x in enumerate(reversed(s_.split(":"))))
            if m_ and sec_f(m_.group(2)) > sec_f(m_.group(1)):
                seeds.setdefault(pid, []).append([sec_f(m_.group(1)), sec_f(m_.group(2))])
        if pid not in seeds:
            # no seed given: the person's self-introduction ('…김철수입니다', "I'm Jane Kim") is their own voice
            nms = [re.escape(str(x.get(k))) for k in ("ko", "name") if x.get(k)]
            for r_, t_ in zip(rows, man["sections"]):
                if nms and re.search(rf"(?:{'|'.join(nms)})\s?(?:입니다|이에요|예요|이라고 합니다|라고 합니다)|\b(?:I'm|I am|my name is)\s+(?:{'|'.join(nms)})",
                                     correct(t_["text"], asr)):
                    seeds.setdefault(pid, []).append([r_["start"], min(r_["end"], r_["start"] + 60)])
                    print(f"voice: {x.get('ko') or pid} seeded from the self-introduction at §{r_['n']}")
                    break
    sj = run / "work" / "voice-seeds.json"
    sj.write_text(json.dumps(seeds), encoding="utf-8")
    subprocess.run([str(_voice_python()), "-I", str(HERE / "voice.py"), str(tj), str(wav), str(oj), str(sj)], check=True)
    res = json.loads(oj.read_text(encoding="utf-8"))
    people = sp.get("_people", {})
    nm = lambda w: people.get(w, {}).get("ko", w or "?")
    out = ["# 목소리로 본 화자", "",
           "media/voice.py가 쓴다. 차례마다 그 차례의 목소리가 어느 사람의 기준 목소리에 가까운지,",
           "차례가 바뀌는 자리의 앞뒤 2.5초가 누구 목소리인지를 본다. 겹친 말, 웃음, 짧은 맞장구는 틀리기 쉽다. 다른 곳은 녹음을 듣고 정한다.", ""]
    seeded = res.get("seeded") or []
    unseeded = [w for w in res.get("speakers") or [] if w not in seeded]
    out += [f"기준 목소리: speakers.yaml의 voice: 구간에서 {', '.join(nm(w) for w in seeded) or '아무도 없음'}"
            + (f", 그 사람에게 준 차례들의 평균에서 {', '.join(nm(w) for w in unseeded)}." if unseeded else ".")
            + (" 평균은 순환이다: 화자 분리가 두 사람을 한 표시로 합쳤으면 두 목소리의 섞임이 된다. 사람마다 깨끗한 구간을 "
               "귀로 골라 voice: 'MM:SS-MM:SS'로 주고 다시 돌린다." if unseeded else ""), ""]
    margins = sorted(r["margin"] for r in res["turns"] if r.get("margin") is not None)
    if margins and margins[len(margins) // 2] < 0.03:
        out += [f"**목소리로는 가르기 어렵다:** 차례의 절반이 가장 가까운 두 사람 사이 차이 {margins[len(margins) // 2]:.3f} 미만이다. "
                "이 보고로 화자를 정하지 말고 녹음을 듣고, 글의 근거(이름 부름, 자기소개, 답의 내용)로 정한다.", ""]
    bad = [r for r in res["turns"] if r.get("voice") and r["who"] != "?" and r["voice"] != r["who"]]
    # a turn right after someone is called by name ('김 교수님은 어떻게 보세요?') is likely theirs: a close call there is uncertain
    called = []
    byn = {t["n"]: t for t in man["sections"]}
    for r in res["turns"]:
        prev = byn.get(r["n"] - 1)
        if not prev or r.get("margin") is None or r["margin"] >= 0.05:
            continue
        for pid, x in people.items():
            nm_ = str(x.get("ko") or x.get("name") or "")
            if nm_ and re.search(rf"{re.escape(nm_)}\s?(?:님|씨|교수님|박사님|대표님)|{re.escape(nm_[:1])}\s?(?:교수|박사|대표)님", prev["text"]):
                called.append(f"- §{r['n']}: §{r['n'] - 1}이 {nm_}을(를) 부른 다음 차례인데 목소리 차이가 {r['margin']:.3f}뿐이다. 녹음을 듣고 정하거나 uncertain에 둔다")
                break
    out += ["## 목소리가 다른 사람에 가까운 차례", ""] + ([
        f"- §{r['n']}: {nm(r['who'])}에게 주었으나 목소리는 {nm(r['voice'])}에 가깝다 ("
        + ", ".join(f"{nm(w)} {s:.2f}" for w, s in r['sims'].items()) + ")" for r in bad] or ["- 없음"]) + [""]
    odd = [r for r in res["starts"] if r.get("before") and r.get("after")
           and ((r["prev"] != r["who"]) != (r["before"] != r["after"]))]
    if called:
        out += ["## 이름을 부른 다음 차례(목소리 차이가 작음)", ""] + called + [""]
    out += ["## 경계와 목소리가 어긋나는 차례 시작", ""] + ([
        f"- §{r['n']} {short_time(_sec_hms(r['start']))}: 표시는 {nm(r['prev'])} → {nm(r['who'])}, 목소리는 {nm(r['before'])} → {nm(r['after'])}"
        for r in odd] or ["- 없음"]) + [""]
    # where the voice changes: runs of one voice shorter than 2 s are folded into their neighbours
    tl = res.get("timeline") or []
    runs = []
    for t, w, _ in tl:
        if runs and runs[-1][1] == w:
            runs[-1][2] = t
        else:
            runs.append([t, w, t])
    changed = True
    while changed and len(runs) > 2:
        changed = False
        for k in range(1, len(runs) - 1):
            if runs[k][2] - runs[k][0] < 1.5 and runs[k - 1][1] == runs[k + 1][1]:
                runs[k - 1][2] = runs[k + 1][2]
                del runs[k:k + 2]
                changed = True
                break
    wp = run / "source" / "words.tsv"
    words_t = [(float(x.split("\t")[0]), x.split("\t")[1]) for x in wp.read_text(encoding="utf-8").splitlines() if "\t" in x] if wp.exists() else []
    cand = []
    for t0, w, _ in runs[1:]:
        at = t0 + 0.8  # the window's centre
        k = next((i for i, (tt, _) in enumerate(words_t) if tt >= at - 0.6), None)
        first = " ".join(x for _, x in words_t[k:k + 5]) if k is not None else ""
        cand.append(f"{short_time(_sec_hms(at))}\t{first}\t{w}")
    out += ["## 목소리가 바뀌는 자리", "",
            "목소리가 2초 넘게 다른 사람으로 바뀌는 자리다. 자막 시각과 목소리 창(1.6초)의 어긋남 때문에 몇 초 틀릴 수 있다.",
            "work/cuts-voice.tsv에 같은 줄이 있다. 녹음과 글로 확인한 줄만 cuts 파일에 옮기고 ingest --cuts로 다시 들인다(FORMAT.md 2).", ""]
    out += [f"- {c.replace(chr(9), ' · ')}" for c in cand] or ["- 없음"]
    (run / "work" / "cuts-voice.tsv").write_text("# MM:SS\tfirst words\tlabel (voice; check each line)\n" + "\n".join(cand) + "\n", encoding="utf-8")
    p = run / "work" / "voice.md"
    p.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"{len(bad)} turns nearer another voice, {len(odd)} turn starts where the voice and the labels disagree, "
          f"{len(cand)} voice changes -> {p}")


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
        unc = f" (uncertain: {sp['_uncertain'][t['n']] or 'speaker not settled'})" if t["n"] in sp.get("_uncertain", {}) else ""
        first = people.get(segs[0][2], {}).get("ko", segs[0][2]) if segs else "?"
        if unc:
            first = f"{first}?"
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


DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>)\]，,;]+)")
REF_FILES = ("work/notes.md", "work/mechanisms.md", "work/causes.md", "doc/handout.md", "images/manifest.yaml",
             "images/considered.yaml", "doc/calc.py")


def run_dois(run: Path) -> dict:
    """DOI -> the lines (file: text) that cite it, from the run's notes, manuscript and image records."""
    out = {}
    for f in REF_FILES:
        p = run / f
        if p.exists():
            lines_ = p.read_text(encoding="utf-8").splitlines()
            for li, ln in enumerate(lines_):
                for mm in DOI_RE.finditer(ln):
                    d = re.sub(r"(?:\.pdf|\.full|/full|/pdf|/abstract|v\d+)$", "", mm.group(1).rstrip("."), flags=re.I).lower()
                    # the words around this DOI (a line may cite several)
                    win = ln[max(0, mm.start() - 160):mm.end() + 60].strip()
                    if f.endswith(".yaml"):   # an entry's other fields (what:, credit:) say which paper it is
                        win += " | " + " ".join(x.strip() for x in lines_[li + 1:li + 4] if not x.startswith("- "))[:300]
                    out.setdefault(d, []).append(f"{f}: {win}")
    return out


def cmd_refs(a) -> None:
    """Look each DOI the run cites up at Crossref and set its title, year and first author beside the lines that cite
    it (work/refs.md). A DOI whose title shares no word with the citing lines and whose author is not named there is
    marked 'mismatch': the wrong paper, or a typo. The build reads work/refs.md."""
    import time
    import urllib.error
    import urllib.parse
    import urllib.request
    run = hd.run_dir(a.run)
    dois = run_dois(run)
    out = ["# DOI 확인", "", "md.sh refs가 다시 쓴다. Crossref가 돌려준 제목과 인용한 줄을 나란히 둔다. mismatch는 다른 논문이거나 오타다.",
           "맞는 것을 확인했으면 그 항목에 'check: <까닭>' 줄을 단다(다음 실행에도 남는다).", ""]
    old = {}
    rp = run / "work" / "refs.md"
    if rp.exists():
        cur = None
        for ln in rp.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^- (10\.\S+)", ln)
            if m:
                cur = m.group(1).lower()
            elif cur and ln.strip().startswith("check:"):
                old[cur] = ln.strip()
    bad = 0
    for d, cites in sorted(dois.items()):
        url = "https://api.crossref.org/works/" + urllib.parse.quote(d, safe="/")
        req = urllib.request.Request(url, headers={"User-Agent": "handout-pipeline-media-refs/0.3 (https://github.com/Gudals0320/handout-pipeline)"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                msg = json.loads(r.read().decode("utf-8"))["message"]
            title = re.sub(r"\s+", " ", " ".join(msg.get("title") or [""]))
            years = {((msg.get(k) or {}).get("date-parts") or [[None]])[0][0] for k in ("issued", "published-print", "published-online")}
            years.discard(None)
            year = min(years) if years else None
            fam = [str(x.get("family") or "") for x in msg.get("author") or []]
            ctx = " ".join(c.split(": ", 1)[-1] for c in cites).lower()
            tw = {w for w in re.findall(r"[a-z]{4,}", title.lower())} - ANCHOR_STOP - {"with", "from", "using", "study", "based"}
            hit_t = sorted(w for w in tw if w in ctx)
            hit_a = [f for f in fam if f and f.lower() in ctx]
            # 'Acc Chem Res 2023': the journal's words by their first letters and a year Crossref gives
            jw = [w[:3] for w in re.findall(r"[a-z]{3,}", " ".join(msg.get("container-title") or []).lower()) if w not in ("the", "and")]
            ctoks = {w[:3] for w in re.findall(r"[a-z]{3,}", ctx)}
            hit_j = bool(jw) and all(w in ctoks for w in jw) and any(str(y) in ctx for y in years)
            # an acronym in the citing words that spells the title's or the journal's words (ABPP, IJMS)
            def _ini(t):
                return "".join(w[0] for w in re.findall(r"[A-Za-z]+", t) if w.lower() not in ("of", "and", "the", "for", "in", "on"))
            acr = {x.lower() for x in re.findall(r"\b[A-Z]{3,6}\b", " ".join(c.split(": ", 1)[-1] for c in cites))}
            spelled = (_ini(title) + " " + _ini(" ".join(msg.get("container-title") or []))).lower()
            hit_j = hit_j or any(x in spelled for x in acr)
            verdict = "ok" if hit_t or hit_a or hit_j else "mismatch"
        except urllib.error.HTTPError as x:
            title, year, fam, verdict = "", None, [], "not found" if x.code == 404 else f"HTTP {x.code}"
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as x:
            title, year, fam, verdict = "", None, [], f"error: {x}"
        if verdict != "ok" and d not in old:
            bad += 1
        out += [f"- {d}", f"  crossref: {title[:160]} ({year}; {', '.join(fam[:3])}{' 외' if len(fam) > 3 else ''})",
                f"  verdict: {verdict}"] + [f"  cited: {c}" for c in cites[:4]] + ([f"  {old[d]}"] if d in old else []) + [""]
        time.sleep(1)
    rp.parent.mkdir(parents=True, exist_ok=True)
    rp.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"{len(dois)} DOI(s), {bad} to look at -> work/refs.md")


def _polite_get(url: str, req) -> tuple[bytes, str]:
    """GET with a polite retry: on HTTP 429 or 503 wait (Retry-After, else 5, 15, 45 s) and try again. Wikimedia's
    upload host rate-limits clients that do not name themselves: it gets a descriptive User-Agent, and after
    repeated 429s the same file through the Commons thumbnail service (thumb.php, at most 2000 px wide)."""
    import time
    import urllib.error
    import urllib.parse
    import urllib.request
    host = urllib.parse.urlparse(url).netloc
    if host.endswith("wikimedia.org") or host.endswith("wikipedia.org"):
        req.add_header("User-Agent", "handout-pipeline-media-fetch/0.3 (https://github.com/Gudals0320/handout-pipeline)")
    last = None
    for wait in (5, 15, 45, None):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read(), r.headers.get("Content-Type", "")
        except urllib.error.HTTPError as x:
            last = x
            if x.code not in (429, 503) or wait is None:
                break
            ra = x.headers.get("Retry-After") if x.headers else None
            pause = int(ra) if ra and ra.isdigit() and int(ra) <= 120 else wait
            print(f"HTTP {x.code}: waiting {pause} s before trying again")
            time.sleep(pause)
    m = re.search(r"upload\.wikimedia\.org/.+?/(?:thumb/)?[0-9a-f]/[0-9a-f]{2}/([^/?]+)", url)
    if last is not None and last.code == 429 and m:
        alt = f"https://commons.wikimedia.org/w/thumb.php?f={m.group(1)}&w=2000"
        print(f"HTTP 429 from the upload host; trying the thumbnail service: {alt}")
        req2 = urllib.request.Request(alt, headers=dict(req.header_items()))
        with urllib.request.urlopen(req2, timeout=60) as r:
            return r.read(), r.headers.get("Content-Type", "")
    raise last


def _svg_to_png(data: bytes, out: Path, width: int) -> None:
    """Render an SVG at the given width on white (headless Chromium through Playwright)."""
    import base64
    from playwright.sync_api import sync_playwright
    src = "data:image/svg+xml;base64," + base64.b64encode(data).decode()
    with sync_playwright() as p:
        b = hd.launch(p)   # the same browser the render step finds
        pg = b.new_page(viewport={"width": width, "height": 800})
        pg.set_content(f'<html><body style="margin:0;background:#fff"><img id="i" src="{src}" style="width:{width}px;display:block"></body></html>')
        pg.wait_for_function("document.getElementById('i').complete")
        pg.locator("#i").screenshot(path=str(out))
        b.close()


def cmd_fetch(a) -> None:
    """Download an image (or render one page of a PDF at 300 dpi) into images/ and append a manifest
    skeleton (url, page, retrieved, sha256, size). The writer fills owner, license, shows, matches_claim,
    why and credit; the build fails until they are filled."""
    import datetime
    import urllib.error
    import urllib.request
    from PIL import Image
    run = hd.run_dir(a.run)
    (run / "images").mkdir(parents=True, exist_ok=True)
    local = Path(a.url[7:].lstrip("/") if a.url.startswith("file://") else a.url)
    if local.exists():  # a file the writer downloaded in a browser; --url records where it came from
        data = local.read_bytes()
        ctype = {".svg": "image/svg+xml", ".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                 ".webp": "image/webp", ".gif": "image/gif"}.get(local.suffix.lower(), "")
        a.url = a.source_url or ""
        if not a.url:
            raise SystemExit("a local file needs --url <the address it was downloaded from> (the manifest records it)")
    else:
        req = urllib.request.Request(a.url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
            "Accept": "image/avif,image/webp,image/png,image/*,application/pdf,*/*;q=0.8"})
        try:
            data, ctype = _polite_get(a.url, req)
        except urllib.error.HTTPError as x:
            raise SystemExit(
                f"HTTP {x.code} for {a.url}: the site refuses automated downloads. Look for the same figure in an open copy "
                "(arXiv, the author's or institution's page, PubMed Central), or open the address in a browser, save the file "
                "outside the repository (for example in the run's source/reference/) and run: "
                "fetch <run> <saved file> --url <the address> [--page N] (media/FORMAT.md 7)")
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(a.url.split("?")[0]).stem)[:60] or "image"
    raster = 0
    if a.page or "pdf" in ctype or a.url.lower().split("?")[0].endswith(".pdf"):
        import fitz
        page = a.page or 1
        d = fitz.open(stream=data, filetype="pdf")
        name = (a.name if a.name.lower().endswith(".png") else Path(a.name).stem + ".png") if a.name else f"{stem}-p{page:02d}.png"
        d[page - 1].get_pixmap(dpi=300).save(str(run / "images" / name))
        where = f"{a.url} (page {page}, rendered at 300 dpi)"
        # the page's words with their boxes (percent of the page): the build checks that no anno box edge cuts a word
        W_, H_ = d[page - 1].rect.width, d[page - 1].rect.height
        words_ = [[round(w[0] / W_ * 100, 2), round(w[1] / H_ * 100, 2), round(w[2] / W_ * 100, 2), round(w[3] / H_ * 100, 2), w[4]]
                  for w in d[page - 1].get_text("words")]
        (run / "images" / (Path(name).stem + ".words.json")).write_text(json.dumps(words_, ensure_ascii=False), encoding="utf-8")
        widths = []
        for img in d[page - 1].get_images(full=True):
            try:
                widths.append(int(d.extract_image(img[0])["width"]))
            except Exception:
                pass
        raster = max(widths) if widths else 0
    elif "svg" in ctype or a.url.lower().split("?")[0].endswith(".svg") or (local.exists() and local.suffix.lower() == ".svg"):
        # a vector drawing: render it at print width instead of judging it by its nominal pixel size
        name = (Path(a.name).stem if a.name else stem) + ".png"
        _svg_to_png(data, run / "images" / name, int(getattr(a, "width", 0) or 2400))
        where = f"{a.url} (SVG rendered at {int(getattr(a, 'width', 0) or 2400)} px wide)"
    else:
        ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}.get(ctype.split(";")[0].strip())
        if not ext:
            raise SystemExit(f"not an image or PDF ({ctype or 'no content type'}): {a.url}"
                             + (": the address is a page that shows the image; open it and fetch the file's own address"
                                if "html" in ctype else ""))
        name = (a.name if Path(a.name).suffix else a.name + ext) if a.name else stem + ext
        q = run / "images" / name
        q.write_bytes(data)
        if ext in (".webp", ".gif"):  # the page and the crop tool read PNG reliably
            with Image.open(q) as im:
                im.convert("RGB").save(q.with_suffix(".png"))
            q.unlink()
            name = q.with_suffix(".png").name
        where = a.url
    q = run / "images" / name
    with Image.open(q) as im:
        size = f"{im.size[0]}x{im.size[1]}"
    p = run / "images" / "manifest.yaml"
    old = p.read_text(encoding="utf-8") if p.exists() else ""
    if re.search(rf"^- file: {re.escape(name)}\s*$", old, re.M):
        print(f"images/{name} replaced; its manifest entry stays (run 'images' to update sha256 and size)")
        return
    today = datetime.date.today().isoformat()
    entry = (f"- file: {name}\n  what: ''\n  shows: ''\n  matches_claim: ''\n  page: '{a.from_page or ''}'\n  url: '{where}'\n"
             f"  owner: ''\n  license: ''\n  redistribute: unknown\n  retrieved: '{today}'\n  why: ''\n  credit: ''\n"
             f"  sha256: {hd.sha256(q)}\n  size: {size}\n"
             + (f"  raster_px: {raster}   # widest picture embedded in the PDF page; the 300-dpi render enlarges it\n" if raster else ""))
    if raster and raster < 1000:
        print(f"  note: the largest picture embedded in that page is {raster} px wide; a crop of it prints soft")
    p.write_text(old.rstrip("\n") + ("\n" if old.strip() else "") + entry, encoding="utf-8")
    print(f"images/{name} ({size}) and a manifest skeleton: fill what, shows, matches_claim, page, owner, license, "
          "redistribute, why, credit (media/FORMAT.md 7)")


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] in ("help", "-h", "--help"):
        print(__doc__.strip())
        raise SystemExit(0)
    hd.cmd_crop = cmd_crop  # render calls crop through the lecture module
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("ingest"); p.add_argument("src"); p.add_argument("run"); p.add_argument("--title")
    p.add_argument("--again", action="store_true", help="replace the source (only before doc/handout.md exists)")
    p.add_argument("--cuts", help="captions: the writer's turn starts, 'MM:SS<TAB>first words[<TAB>label]' per line")
    p.add_argument("--turn-words", dest="turn_words", type=int, default=70, help="captions: cut a turn after this many words at a pause")
    p.add_argument("--turn-words-max", dest="turn_words_max", type=int, default=170, help="captions: cut a turn at this many words")
    p.set_defaults(func=cmd_ingest)
    for name, fn in (("turns", cmd_turns), ("images", cmd_images), ("crop", cmd_crop), ("sheet", hd.cmd_sheet),
                     ("build", hd.cmd_build), ("render", cmd_render)):
        p = sub.add_parser(name); p.add_argument("run"); p.set_defaults(func=fn)
    p = sub.add_parser("check"); p.add_argument("run")
    p.add_argument("--share", action="store_true", help="also require every figure to be redistributable (redistribute: yes)")
    p.set_defaults(func=cmd_check)
    p = sub.add_parser("metrics"); p.add_argument("html"); p.set_defaults(func=hd.cmd_metrics)
    p = sub.add_parser("transcribe"); p.add_argument("run"); p.add_argument("media", help="a video URL or an audio file")
    p.add_argument("--title"); p.add_argument("--lang", default="en,ko", help="language hints, comma-separated (default en,ko)")
    p.add_argument("--terms", help="names and terms the recording uses, comma-separated (added to the glossary terms)")
    p.add_argument("--model", default="stt-async-v6", help="Soniox async model")
    p.add_argument("--wait", type=int, default=60, help="minutes to wait for the transcription")
    p.add_argument("--keep-remote", dest="keep_remote", action="store_true", help="do not delete the file and transcription at Soniox")
    p.add_argument("--turn-words", dest="turn_words", type=int, default=70)
    p.add_argument("--turn-words-max", dest="turn_words_max", type=int, default=170)
    p.set_defaults(func=cmd_transcribe)
    p = sub.add_parser("refs"); p.add_argument("run"); p.set_defaults(func=cmd_refs)
    p = sub.add_parser("review"); p.add_argument("run")
    p.add_argument("--ask", action="store_true", help="the reviewer's first step: the outline's questions and the talk, not the page")
    p.add_argument("--page", action="store_true", help="after the questions: the page for the reviewer")
    p.set_defaults(func=cmd_review)
    p = sub.add_parser("factcheck"); p.add_argument("run"); p.set_defaults(func=cmd_factcheck)
    p = sub.add_parser("transcribe-check"); p.add_argument("run")
    p.add_argument("--turn-words", dest="turn_words", type=int, default=70)
    p.add_argument("--turn-words-max", dest="turn_words_max", type=int, default=170)
    p.set_defaults(func=cmd_transcribe_check)
    p = sub.add_parser("voice"); p.add_argument("run"); p.add_argument("--audio", help="the recording (default: the audio file in source/)")
    p.set_defaults(func=cmd_voice)
    p = sub.add_parser("recheck"); p.add_argument("run"); p.add_argument("at", help="MM:SS or HH:MM:SS of the word")
    p.add_argument("--len", type=float, default=8.0, help="seconds after the time (default 8)")
    p.add_argument("--pad", type=float, default=4.0, help="seconds of context on each side (default 4)")
    p.add_argument("--lang", default=None, help="language hints (default: the run's transcription language)")
    p.add_argument("--model", default="stt-async-v6")
    p.add_argument("--audio", help="the recording (default: the audio file in source/)")
    p.add_argument("--engine", choices=("soniox", "whisper"), default="soniox",
                   help="soniox (env SONIOX_API_KEY, no context terms) or whisper (faster-whisper, local, no key)")
    p.add_argument("--whisper-model", dest="whisper_model", default="small", help="faster-whisper model (default small)")
    p.set_defaults(func=cmd_recheck)
    p = sub.add_parser("fetch"); p.add_argument("run"); p.add_argument("url")
    p.add_argument("--page", type=int, help="PDF page to render at 300 dpi")
    p.add_argument("--name", help="file name in images/")
    p.add_argument("--width", type=int, default=0, help="render width in px for an SVG (default 2400)")
    p.add_argument("--from-page", dest="from_page", help="the web page the image was found on")
    p.add_argument("--url", dest="source_url", help="with a local file: the address it was downloaded from")
    p.set_defaults(func=cmd_fetch)
    a = ap.parse_args()
    a.func(a)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
