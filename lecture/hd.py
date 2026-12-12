#!/usr/bin/env python3
"""Handout pipeline (v10 form): one lecture source -> manuscript -> offline HTML + A4 PDF.

Run from the repository root through the wrapper, which brings the Python packages:
    bash pipeline/hd.sh <command> <run-dir> [...]

Commands
    ingest <source.md> <run>   copy the source and the images it references into <run>/source
    grid <run>                 5% grids over every source image -> <run>/work/grid/, and contact sheets of
                               all source images -> <run>/work/index-N.png (screen covers, contents, duplicates)
    crop <run>                 cut the figures in <run>/doc/figures.yaml -> <run>/doc/fig/
    sheet <run>                crops with their numbered boxes -> <run>/work/sheet-N.png (look at it)
    build <run>                <run>/doc/handout.md -> <run>/out/handout.src.html, with every text check
    render <run>               crop, sheet, build, then typeset, freeze -> <run>/out/handout.html, handout.pdf, pages/pNN.png
    check <run>                all gates (build, numbers, structure, coverage, render) -> <run>/out/check.json
    metrics <html | run>       reading metrics of a built page, or of <run>/out/handout.html (JSON)
    help                       this list
    publish <run> --slug S     copy a passing run's HTML and PDF to publish/ (served by tailscale) and rewrite its index
The manuscript format is in pipeline/FORMAT.md; the procedure in pipeline/WRITE.md.
Optional run files: doc/terms.yaml lists '- {term: yield, calque: "수율"}' (the calque value is a Python regular
expression) and '- {allow: 정규화, why: <reason>}' (switches off a default calque for this run). A default or
terms.yaml calque is allowed when the source uses it at least once and at least as often as the term.
doc/calc.py needs 5 asserts; one whose first lines say '# no worked numbers: <reason>' needs 1.
"""
from __future__ import annotations

import argparse
import base64
import glob
import hashlib
import html as html_mod
import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CSS_FILE = HERE / "handout.css"
BT = "\x60"  # backtick

# ================================================================ shared checks and thread packing
# (copied unchanged from the v10 build script)
# A Korean calque of any of them fails the build. For a new source, rebuild this table from
# how that source writes its own terms (see pipeline/STYLE.md 4.3).
# A single-syllable calque (폭, 단) matches only as a word of its own: no Hangul before it, and after it
# nothing or a particle (폭이, 단을, 3단짜리), so 선폭, 폭넓은, 폭발, 단계, 단위 never match.
JOSA_TAIL = (r"(?=(?:이|가|을|를|은|는|과|와|의|에|에서|에는|으로|로|도|만|보다|마다|까지|씩|짜리|"
             r"이다|이고|이며|이라|이나|이면|이지만)?(?![가-힣]))")
SOURCE_TERM_CALQUES = [
    (r"노력", "effort"),
    (r"지연", "delay"),
    (r"(?<!열)(?<!메모리 )(?<!저장 )용량|커패시턴스", "capacitance"),
    (r"부하", "load"),
    (r"경로", "path"),
    (r"분기", "branch"),
    (r"기생", "parasitic"),
    (r"정규화", "normalized"),
    (r"확산", "diffusion"),
    (r"(?<![가-힣])폭" + JOSA_TAIL, "width"),
    (r"버퍼", "buffer"),
    (r"디코더", "decoder"),
    (r"주소", "address"),
    (r"배선", "wire"),
    (r"민감도", "sensitivity"),
    (r"토폴로지", "topology"),
    (r"(?<![가-힣])(?:단수|단당|단마다|단별|다단(?!계))|끝단|\\text\{단\}", "stage"),
    (r"앞단|뒷단", "앞 stage / 뒤 stage"),
    (r"(?:[\d$)]|\b[NnK])\s?단" + JOSA_TAIL, "stage"),
    (r"(?:몇|한|두|세|네|각|첫|새|중간|다음|여러|모든|짝수|홀수|내) 단" + JOSA_TAIL, "stage"),
    (r"(?:^|[\s(>])단(?:을|이|은|과|으로|의)(?=[\s,.)])", "stage"),
]


def check_source_terms(html: str) -> None:
    text = re.sub(r"<style.*?</style>|<script.*?</script>", " ", html, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    hits = []
    for pat, en in SOURCE_TERM_CALQUES:
        for m in re.finditer(pat, text):
            ctx = text[max(0, m.start() - 25):m.end() + 25].replace("\n", " ")
            hits.append(f"  {en} <- '{m.group(0)}': ...{ctx}...")
    if hits:
        raise SystemExit("Korean calques of source terms (write the source spelling):\n" + "\n".join(hits))


# Translationese and AI-slop phrasing (STYLE.md 4.4): the build fails when the visible text uses them.
SLOP_PHRASES = [
    (r"[는인한]가[?.]", "~할까? / ~일까?"),
    (r"사양", "spec"),
    (r"역산", "끝에서부터 거꾸로 구한다(backward)"),
    (r"눈금|시간의 자", "기준 시간 tau"),
    (r"보존량", "변하지 않는 값"),
    # '새 판' is the metaphor 'set up a new board' (새 판을 짠다, 새 판이 열린다); '새 판(edition)' is fine
    (r"두더지|징검다리|통행료|착륙|닻을|새 판(?:을|이)?\s?(?:짜|짠|벌|깔|열|여)|뭉개|찢어|퉁치", "비유 없이 그대로 쓴다"),
    (r"폭발|치솟|폭락|터진|터지", "크게 늘어난다 / 크게 준다"),
    (r"역설|역전|본질|과감히", "그대로 쓴다"),
    # '몫' as 'share' (wire의 몫, delay 몫); the idioms 한몫 (plays a part) and 제 몫 are fine
    (r"덩어리|(?<![한제])(?<!제 )몫", "기여분, 또는 그 양을 직접 쓴다"),
    (r"견주", "비교한다"),
    # '곧' meaning 'namely' (sentence-initial, or 'X는 곧 Y'); '곧 나온다' (soon) is fine
    (r"(?:(?:(?<=[.?!\]:])|(?<=[가-힣][는은]))\s+|^\s*)곧 (?!나오|나온|나올|보게|볼 |본다|다룰|다룬|살펴|이어|알게|만나|돌아|끝나|바뀌|바뀐|시작)", "즉"),
]


def check_slop(html: str) -> None:
    text = html[html.index("<nav"):html.index("</main>")]
    text = re.sub(r"<style.*?</style>|<script.*?</script>", " ", text, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    hits = []
    for pat, fix in SLOP_PHRASES:
        for m in re.finditer(pat, text, re.M):
            ctx = text[max(0, m.start() - 25):m.end() + 25].replace("\n", " ")
            hits.append(f"  '{m.group(0)}' -> {fix}: ...{ctx}...")
    if hits:
        raise SystemExit("Translationese / AI-slop phrasing:\n" + "\n".join(hits))


# Thread lines: the manuscript writes one breath per source line (a sentence, or a clause ending in
# a comma). The build turns lines into <br>-lines, packing clauses of one sentence onto a line while
# they fit the width, and always breaking after a sentence. Widths are rough em estimates.
# (screen, print): screen text width 1120px (as the librarian original), print A4 text width.
THREAD_CAP = {"body": (61.0, 47.0), "lead": (53.0, 42.0), "chsub": (46.0, 31.0), "card": (61.0, 47.0), "vcard": (30.0, 23.0)}


def _em_width(h: str) -> float:
    w = 0.0
    for m in re.finditer(r"\$([^$]+)\$|<code>([^<]*)</code>|<[^>]+>|&[a-z#0-9]+;|([^<$&]+)", h):
        if m.group(1) is not None:
            t = re.sub(r"\\(?:text|mathrm|operatorname)\{([^}]*)\}", r"\1", m.group(1))
            ops = len(re.findall(r"=|\+|-|\\times|\\cdot|\\approx|\\implies|\\ne|\\le|\\ge|\\sim|\\to", t))
            t = re.sub(r"\\(?:frac|left|right|hat|overline|sqrt|mathbf|quad)|\\[,;!]", "", t)
            t = re.sub(r"\\[a-zA-Z]+", "x", t)
            t = re.sub(r"[{}_^\s]", "", t)
            w += 0.62 * len(t) + 0.45 * ops
        elif m.group(2) is not None:
            w += 0.62 * len(m.group(2)) + 0.6
        elif m.group(0).startswith("<"):
            continue
        elif m.group(0).startswith("&"):
            w += 0.6
        else:
            for ch in m.group(3):
                if "\uac00" <= ch <= "\ud7a3" or ch in "①②③④⑤":
                    w += 1.0
                elif ch == " ":
                    w += 0.28
                elif ch.isupper() or ch.isdigit():
                    w += 0.62
                elif ch.isascii() and ch.isalpha():
                    w += 0.52
                elif ch in ".,:;()'\"!?·":
                    w += 0.32
                else:
                    w += 0.8
    return w


def _protect_math(s: str):
    maths = []
    def keep(m):
        maths.append(m.group(0))
        return f"\x00{len(maths) - 1}\x00"
    return re.sub(r"\$[^$]+\$", keep, s), lambda t: re.sub(r"\x00(\d+)\x00", lambda m: maths[int(m.group(1))], t)


def _thread_segments(inner: str):
    segs = []
    for block in re.split(r"<br>\s*", inner):
        for line in (l.strip() for l in block.split("\n")):
            if not line:
                continue
            prot, restore = _protect_math(line)
            for part in re.split(r"(?<=[.?!])\s+(?=\S)", prot):
                part = restore(part)
                text = re.sub(r"<[^>]+>", "", part).rstrip()
                segs.append([part, bool(re.search(r"(?:[.?!:\]]|[.?!]\))$", text))])
        if segs:
            segs[-1][1] = True  # an authored <br> (before ①, ②, …) stays a hard break
    return segs


def _split_commas(s: str) -> list[str]:
    """Split a long breath after its commas, but never inside (), [], {} or an HTML tag."""
    parts, cur, depth, tag = [], "", 0, False
    for i, ch in enumerate(s):
        cur += ch
        if ch == "<":
            tag = True
        elif ch == ">":
            tag = False
        elif not tag and ch in "([{（":
            depth += 1
        elif not tag and ch in ")]}）":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0 and not tag and i + 1 < len(s) and s[i + 1] == " ":
            parts.append(cur)
            cur = ""
    parts.append(cur)
    return [p.strip() for p in parts if p.strip()]


def _greedy_breaks(widths, cap: float) -> set:
    """Indexes i where a line ends after piece i, packing pieces left to right within cap."""
    breaks, cur = set(), None
    for i, w in enumerate(widths):
        if cur is None:
            cur = w
        elif cur + 0.28 + w <= cap:
            cur += 0.28 + w
        else:
            breaks.add(i - 1)
            cur = w
    return breaks


def _pack_thread(segs, caps) -> str:
    """Join breath segments into thread lines. A sentence always ends its line (<br>). Inside a
    sentence the clause breaks depend on the medium: <br class="pb"> only in print (narrow A4),
    <br class="sb"> only on screen (wide). Hidden breaks leave a space between the clauses."""
    screen_cap, print_cap = caps
    pieces = []
    for html, final in segs:
        if _em_width(html) > print_cap:  # too long for a print line: split at its commas
            prot, restore = _protect_math(html)
            parts = [restore(p) for p in _split_commas(prot)]
            pieces += [[p, False] for p in parts[:-1]] + [[parts[-1], final]]
        else:
            pieces.append([html, final])
    sentences, cur = [], []
    for html, final in pieces:
        cur.append(html)
        if final:
            sentences.append(cur)
            cur = []
    if cur:
        sentences.append(cur)
    out = []
    for sent in sentences:
        widths = [_em_width(h) for h in sent]
        on_screen, on_print = _greedy_breaks(widths, screen_cap), _greedy_breaks(widths, print_cap)
        text = sent[0]
        for i in range(len(sent) - 1):
            if i in on_screen and i in on_print:
                text += "<br>\n"
            elif i in on_print:
                text += ' <br class="pb">\n'
            elif i in on_screen:
                text += ' <br class="sb">\n'
            else:
                text += " "
            text += sent[i + 1]
        out.append(text)
    return "<br>\n".join(out)


def thread_lines(html: str) -> str:
    start, end = html.index('<section class="prologue-sec'), html.index("</main>")
    body = html[start:end]
    vcards = [(m.start(), body.index("</div>", m.start())) for m in re.finditer(r'<div class="v-card', body)]
    fbodies = [(m.start(), body.index("</div>", m.start())) for m in re.finditer(r'<div class="formula-body', body)]

    def repl(m):
        cls, inner = m.group(1), m.group(2)
        if "\n" not in inner.strip():
            return m.group(0)
        pos = m.start()
        if "ch-sub" in cls:
            cap = THREAD_CAP["chsub"]
        elif "sec-lead" in cls:
            cap = THREAD_CAP["lead"]
        elif any(a <= pos < b for a, b in vcards):
            cap = THREAD_CAP["vcard"]
        elif any(a <= pos < b for a, b in fbodies):
            cap = THREAD_CAP["card"]
        else:
            cap = THREAD_CAP["body"]
        q = ""
        qm = re.match(r'\s*(<span class="q">[\s\S]*?</span>)', inner)
        if qm:
            q, inner = qm.group(1), inner[qm.end():]
        body_html = _pack_thread(_thread_segments(inner), cap)
        return f"<p{cls}>\n" + (q + "\n" if q else "") + body_html + "\n</p>"

    body = re.sub(r'<p((?: class="[^"]*")?)>([\s\S]*?)</p>', repl, body)
    return html[:start] + body + html[end:]


def bind_math_particles(html: str) -> str:
    """Keep an inline formula and the Korean particle after it on one line ($F$는, $22\\tau$다).
    Without this the browser may wrap between the formula and its particle and leave '다.' alone."""
    start, end = html.index("<main"), html.index("</main>")
    parts = re.split(r"(\$\$[\s\S]*?\$\$|<[^>]+>)", html[start:end])
    out = []
    for part in parts:
        if not part or part.startswith("<") or part.startswith("$$"):
            out.append(part)
            continue
        out.append(re.sub(r"\$([^$]+)\$([가-힣]{0,4})",
                          lambda m: f'<span class="nb">${m.group(1)}${m.group(2)}</span>' if m.group(2) else m.group(0),
                          part))
    return html[:start] + "".join(out) + html[end:]

GREEK = ("alpha|beta|gamma|delta|epsilon|varepsilon|zeta|eta|theta|vartheta|iota|kappa|lambda|mu|nu|xi|omicron|pi|varpi|"
         "rho|varrho|sigma|varsigma|tau|upsilon|phi|varphi|chi|psi|omega|Gamma|Delta|Theta|Lambda|Xi|Pi|Sigma|Upsilon|"
         "Phi|Psi|Omega|nabla|ell")
# Bold in math is allowed on one symbol only: a vector or matrix name (\mathbf{x}, \boldsymbol{\mu}).
BOLD_SYMBOL_RE = re.compile(r"[A-Za-z]|\\(?:" + GREEK + r")")


def _bold_arg(s: str, i: int) -> str | None:
    """The argument of a bold command starting at s[i]: '{…}' (balanced) or one token ('x', '\\mu')."""
    if i >= len(s):
        return None
    if s[i] == "{":
        depth = 0
        for j in range(i, len(s)):
            if s[j] == "{" and s[j - 1] != "\\":
                depth += 1
            elif s[j] == "}" and s[j - 1] != "\\":
                depth -= 1
                if depth == 0:
                    return s[i + 1:j]
        return None
    m = re.match(r"\\[A-Za-z]+|[A-Za-z0-9]", s[i:])
    return m.group(0) if m else None


def check_bold_labels(html: str) -> None:
    """Bold is a run-in label only: a <strong> must open its block (p, li, div, td, th, summary, figcaption).
    Mid-sentence emphasis and \\mathbf in the body (from the prologue on) fail the build."""
    body = html[html.index('<section class="prologue-sec'):html.index("</main>")]
    body = re.sub(r"<(style|script)[\s\S]*?</\1>", "", body)
    bad = []
    for m in re.finditer(r"<strong>([\s\S]*?)</strong>", body):
        before = body[:m.start()]
        cut = max(before.rfind(t) for t in ("<p>", "<p ", "<li>", "<li ", "<div", "<td", "<th", "<summary", "<figcaption", "<h4"))
        seg = re.sub(r"^<[^>]*>", "", before[cut:])
        seg = re.sub(r'<span class="n[^"]*">[^<]*</span>', "", seg)
        text = re.sub(r"<[^>]+>", "", seg)
        if re.sub(r"[\s•·]", "", text):
            bad.append(f"...{text[-30:]}<strong>{m.group(1)[:30]}</strong>")
        in_notes = before.rfind('<ul class="fig-notes">') > before.rfind("</ul>")
        if not in_notes and not re.fullmatch(r"\[[^\]]+\]", m.group(1).strip()):
            bad.append(f"label not in [brackets]: <strong>{m.group(1)[:30]}</strong>")
    for m in re.finditer(r"\\(mathbf|boldsymbol|bm)(?![A-Za-z])\s*", body):
        arg = _bold_arg(body, m.end())
        if arg is None or not BOLD_SYMBOL_RE.fullmatch(arg.strip()):
            bad.append(f"\\{m.group(1)} on more than one symbol (a vector \\mathbf{{x}} or \\boldsymbol{{\\mu}} is fine): ..."
                       + body[max(0, m.start() - 30):m.start() + 40])
    if bad:
        raise SystemExit("Bold outside run-in labels (visual-layout: bold is a label at the start of a block):\n  " + "\n  ".join(bad))



# Pipeline additions (found in pipeline test runs).
SOURCE_TERM_CALQUES += [
    (r"곁가지", "off-path"),
    (r"소자", "트랜지스터 / device"),
    (r"참과 보수|보수 신호|보수 입력", "true / complementary"),
    (r"신호 무결성", "signal integrity"),
    (r"전원 무결성", "power integrity"),
]
# Words the source writes in Korean: the handout must not switch them to English.
SOURCE_KOREAN_WORDS = [
    (r"(?i)(?<![A-Za-z])inverters?(?![A-Za-z])", "인버터"),
]


def check_korean_words(html: str, run: Path) -> list[str]:
    man = manifest(run)
    source = (run / "source" / man["file"]).read_text(encoding="utf-8")
    text = re.sub(r"<style.*?</style>|<script.*?</script>", " ", html, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    errs = []
    for en, ko in SOURCE_KOREAN_WORDS:
        s_en, s_ko = len(re.findall(en, source)), source.count(ko)
        h_en, h_ko = len(re.findall(en, text)), text.count(ko)
        if s_ko >= 5 and s_ko >= s_en and h_en > h_ko:
            errs.append(f"the source writes '{ko}' ({s_ko} times, English {s_en}); the handout writes it in English {h_en} times and '{ko}' {h_ko} times: write '{ko}'")
    return errs


# Pipeline additions to the v10 list (found in pipeline test runs).
SLOP_PHRASES += [
    (r"(?<![가-힣])(?:몰[아고면았던지]|몬다|모는|몰다|몰 )", "구동한다 (원천의 말)"),
    (r"떠안|떠맡", "load가 크다 / 그 양을 직접 쓴다"),
    (r"자로 재|같은 자로", "같은 기준으로"),
    (r"에 나누[어었면고는]|에 나눈", "~로 나눈다"),
    (r"숨은 타협|현실 병목|떠먹|\[(?:한 )?장면[^\]]*\]", "작성 지침(STYLE.md)의 용어를 본문에 쓰지 않는다"),
    (r"\[[^\]\n]{0,24}(?:까닭|이유)\]", "라벨은 화두를 쓴다. STYLE.md 3.1의 세 까닭은 라벨이 아니라 본문 문장으로 푼다"),
]


def check_source_subject(html: str) -> None:
    """STYLE.md 4.6: the body states the content. The source ('녹취는', '교안의 곡선') and the
    document's structure ('02막', '다음 막') are not subjects of body sentences; sources live in the
    annotation layer (page chips, captions, notes), places are named by section number."""
    body = html[html.index('<section class="prologue-sec'):html.index("</main>")]
    body = re.sub(r"<(style|script)[\s\S]*?</\1>", " ", body)
    body = re.sub(r'<figcaption[\s\S]*?</figcaption>|<p class="tbl-note">[\s\S]*?</p>|<span class="pg-chip">[\s\S]*?</span>'
                  r'|<div class="ch-meta">[\s\S]*?</div>|<span class="en-tag">[\s\S]*?</span>', " ", body)
    text = re.sub(r"<[^>]+>", " ", body)
    pats = [(r"녹취(?:는|에서는|에서|에는|도|가|를|의)(?![가-힣])", "녹취를 주어로 세우지 않는다: 내용을 쓴다"),
            (r"교안(?:은|에는|에서는|에서|도|이|의|을)(?![가-힣])|슬라이드(?:는|에는|에서는)(?![가-힣])", "교안을 주어로 세우지 않는다: 내용을 쓰고, 출처는 쪽 표시·캡션·note에"),
            (r"(?<![\d.])\d{1,2}\s?막(?![가-힣])|\d{1,2}\s?막(?=[에은의이을과])|(?:다음|앞|이번|뒤|이전) 막(?=[에은의이을과 ])", "다른 자리는 절 번호로 가리킨다(2.3절)")]
    hits = []
    for pat, fix in pats:
        for m in re.finditer(pat, text):
            hits.append(f"  '{m.group(0)}' -> {fix}: ...{text[max(0, m.start() - 25):m.end() + 25]}...".replace("\n", " "))
    if hits:
        raise SystemExit("Source or document structure as the subject of a body sentence (STYLE.md 4.6):\n" + "\n".join(hits))


def collect(fn, html: str) -> list[str]:
    """Run a v10 check that raises SystemExit and return its message instead."""
    try:
        fn(html)
    except SystemExit as e:
        return [str(e)]
    return []


def check_latex(html: str) -> list[str]:
    body = html.split("<body>")[1].split("</body>")[0]
    bad = []
    for m in re.finditer(r"\$\$(.*?)\$\$|\$([^$\n]+)\$", body, re.S):
        expr = m.group(0)
        clean = expr.replace(r"\{", "").replace(r"\}", "")
        if clean.count("{") != clean.count("}"):
            bad.append(f"unbalanced braces: {expr[:80]}")
        if "<" in expr or ">" in expr:
            bad.append(f"HTML inside math: {expr[:80]}")
    return bad


# ================================================================ small helpers

def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def run_dir(s: str) -> Path:
    p = Path(s).resolve()
    if not p.is_dir():
        raise SystemExit(f"no run directory: {p}")
    return p


def load_yaml(p: Path):
    return load_yaml_file(p)


def manifest(run: Path) -> dict:
    p = run / "source" / "manifest.json"
    if not p.exists():
        raise SystemExit(f"{p} missing: run ingest first")
    return json.loads(p.read_text(encoding="utf-8"))


# ================================================================ ingest

SEC_RE = re.compile(r"^## (.+?)\s*$", re.M)
# A section time marker: "[00:00:26–00:01:53]", escaped "\[00:00:26–00:01:53\]", or a single stamp "[00:56:30]".
TIME_RE = re.compile(r"\\?\[(\d\d:\d\d:\d\d)(?:\s*[–-]\s*(\d\d:\d\d:\d\d))?\\?\]")
IMG_RE = re.compile(r"!\[([^\]]*)\]\((images/[^)]+)\)")
LINK_RE = re.compile(r"(?<!!)\[([^\]]*)\]\((images/[^)]+)\)")
CHARS_PER_MIN, CHARS_PER_MIN_LO, CHARS_PER_MIN_HI = 460, 350, 560  # measured: VLSI 313-542, AI반도체 ~460, CV ~345
# Words of course operations and asides (exam, attendance, careers): a hint in sections.txt, never a gate.
# The lecture stops before the topic ends: said in the last sections ('남아 있지만', '다음 시간에').
UNFINISHED_RE = re.compile(r"남아\s?있(?:지만|는데|으니|으나)|다음\s?시간에|다음\s?주에|다음\s?주\s?[월화수목금]요일|"
                           r"[월화수목금]요일에|다음에\s?이어서|이어서\s?(?:하겠|할게|하죠|하도록|합시다|보겠|볼게)|"
                           r"다음\s?시간까지|못\s?다\s?(?:했|한|룬|뤘|봤|본)|마저\s?(?:하겠|할게|하죠|보겠|볼게)")
UNFINISHED_LAST = 2  # how many of the last sections to look at
OPS_WORDS = ("시험", "기말", "중간고사", "과제", "출석", "공지", "성적", "진로", "취업", "AI 시대", "학점", "휴강", "보강",
             "퀴즈", "제출", "채점", "강의 평가", "수강", "녹화", "온라인 강의", "커리어", "회사에", "면접")


def source_page(cap: str) -> int | None:
    """The page a source image description gives: '2번 교안 PDF 9페이지', 'Lecture 06 p14',
    'Lecture 03 PDF 14페이지', 'Lecture 08 PDF 78쪽', 'PDF 3페이지'. None when it gives none."""
    tail = cap.rsplit("—", 1)[-1]
    m = re.search(r"PDF\s*(\d+)\s*(?:페이지|쪽)|(?<![A-Za-z])p\.?\s?(\d+)(?!\d)", tail)
    return int(m.group(1) or m.group(2)) if m else None


def deck_token(s: str) -> str | None:
    """A deck name, normalized: '2번 교안', '교안2', '교안 2' -> '교안2'; 'Lecture 08', 'L8', 'L08' -> 'L08'."""
    s = str(s).strip()
    m = re.search(r"(\d+)\s*번\s*교안|교안\s*(\d+)", s)
    if m:
        return f"교안{int(m.group(1) or m.group(2))}"
    m = re.search(r"(?<![A-Za-z])(?:Lecture|Lec\.?|L)\s*0*(\d+)(?!\d)", s)
    if m:
        return f"L{int(m.group(1)):02d}"
    return None


def source_deck(cap: str) -> str | None:
    """The deck a source image description names ('2번 교안 PDF 9페이지' -> 교안2, 'Lecture 08 PDF 78쪽' -> L08)."""
    tail = cap.rsplit("—", 1)[-1]
    if source_page(cap) is None:
        return None
    return deck_token(tail)


def image_numbers(man: dict) -> dict:
    """Image file -> its order of first appearance in the source (1, 2, ...): the '그림 N' of a
    source that gives no page numbers."""
    seq = {}
    for s in man["sections"]:
        for im in s["images"]:
            seq.setdefault(im["file"], len(seq) + 1)
    return seq


def transcript_text(body: str) -> str:
    """The spoken text of a section: without image lines, links, comments, markers and sub-headings."""
    t = re.sub(r"<!--.*?-->", " ", body, flags=re.S)
    t = re.sub(r"!?\[[^\]]*\]\([^)]*\)", " ", t)
    t = TIME_RE.sub(" ", t)
    t = re.sub(r"^#{1,6} .*$", " ", t, flags=re.M)
    t = re.sub(r"\*\*([^*]+)\*\*", r"\1", t)
    return re.sub(r"\s+", " ", t).strip()


def ops_score(title: str, text: str) -> tuple[bool, str]:
    """A rough guess that a section is course operations or an aside (exam notice, attendance, careers):
    operation words, few technical (Latin-script) terms. A hint for the writer, never a gate."""
    hits = sum(len(re.findall(re.escape(w), title + " " + text)) for w in OPS_WORDS)
    in_title = any(w in title for w in OPS_WORDS)
    hangul = max(1, len(re.findall(r"[가-힣]", text)))
    latin = len(re.findall(r"[A-Za-z][A-Za-z0-9-]+", text))
    density = 100 * latin / hangul  # Latin-script terms per 100 Hangul characters
    per_k = 1000 * hits / hangul
    flag = (in_title and density < 6) or (per_k >= 6 and density < 4) or (hits >= 4 and density < 2.5) or density < 1.5
    return flag, f"운영어 {hits}, 용어 밀도 {density:.1f}"


def _link_caption(body: str, m: re.Match) -> str:
    """A plain link '[3](images/…)' in a slide index list ('**Lecture 08 PDF 쪽**' / '- 주제 · [3](…) · [4](…)')
    gets the caption 'topic — Lecture 08 PDF 3쪽'; any other link keeps its text."""
    text = m.group(1).strip()
    if not re.fullmatch(r"\d+", text):
        return text
    heads = list(re.finditer(r"\*\*([^*\n]+)\*\*", body[:m.start()]))
    head = heads[-1].group(1).strip() if heads else ""
    line = body[body.rfind("\n", 0, m.start()) + 1:m.start()]
    topic = re.sub(r"^\s*[-*]\s*", "", line.split("[", 1)[0]).strip(" ·")
    page = (head[:-1].rstrip() + f" {text}쪽") if head.endswith("쪽") else (f"{head} {text}".strip())
    return f"{topic} — {page}" if topic else page


def parse_source(text: str) -> list[dict]:
    heads = list(SEC_RE.finditer(text))
    embedded = {Path(p).name for _, p in IMG_RE.findall(text)}
    secs, bodies = [], []
    for i, m in enumerate(heads):
        body = text[m.end(): heads[i + 1].start() if i + 1 < len(heads) else len(text)]
        bodies.append((m, body))
        starts = [t[0] for t in TIME_RE.findall(body)]
        ends = [t[1] for t in TIME_RE.findall(body) if t[1]]
        imgs = []
        for cap, path in IMG_RE.findall(body):
            imgs.append({"file": Path(path).name, "caption": cap, "pdf_page": source_page(cap)})
        seen = {im["file"] for im in imgs}
        for lm in LINK_RE.finditer(body):
            f = Path(lm.group(2)).name
            if f in embedded or f in seen:
                continue
            seen.add(f)
            cap = _link_caption(body, lm)
            imgs.append({"file": f, "caption": cap, "pdf_page": source_page(cap), "link": True})
        spoken = transcript_text(body)
        ops, why = ops_score(m.group(1), spoken)
        secs.append({"n": i + 1, "title": m.group(1).strip(),
                     "start": min(starts) if starts else None, "end": max(ends) if ends else None,
                     "chars": len(spoken), "ops": ops, "ops_why": why, "images": imgs})
    for s, nxt in zip(secs, secs[1:] + [None]):  # a single stamp: the section ends where the next starts
        if s["start"] and not s["end"] and nxt and nxt["start"]:
            s["end"] = nxt["start"]
    # the last sections: does the lecturer say the topic goes on next time? (a hint, never a gate)
    for s, (_, body) in list(zip(secs, bodies))[-UNFINISHED_LAST:]:
        m = UNFINISHED_RE.search(transcript_text(body))
        if m:
            s["unfinished"] = m.group(0)
    return secs


def _secs(t: str) -> int:
    h, m, s = map(int, t.split(":"))
    return 3600 * h + 60 * m + s


BREAK_MIN = 4  # a gap longer than this between one section's end and the next one's start: a break?


def breaks(secs: list[dict]) -> list[tuple[dict, dict, int]]:
    """(section, next section, gap in seconds) where the recording pauses more than BREAK_MIN minutes."""
    out = []
    for s, nxt in zip(secs, secs[1:]):
        if s.get("end") and nxt.get("start"):
            gap = _secs(nxt["start"]) - _secs(s["end"])
            if gap > BREAK_MIN * 60:
                out.append((s, nxt, gap))
    return out


def length_summary(secs: list[dict]) -> list[str]:
    """Transcript size and lecture length: measured from the time markers (minus breaks longer than 4 minutes,
    plus the sections that have only a start, counted at the measured characters per minute), or estimated
    from the size when there are no markers."""
    total = sum(s["chars"] for s in secs)
    out = [f"녹취 합계 {total}자, 절 {len(secs)}개"]
    starts = [s["start"] for s in secs if s["start"]]
    ends = [s["end"] for s in secs if s["end"]]
    if starts and ends and _secs(max(ends)) > _secs(min(starts)):
        span = _secs(max(ends)) - _secs(min(starts))
        gaps = breaks(secs)
        speech = span - sum(g for _, _, g in gaps)
        timed = sum(s["chars"] for s in secs if s.get("end"))
        rate = timed / (speech / 60)
        rest = [s for s in secs if not s.get("end")]  # only a start (the last section), or no time at all
        rest_min = sum(s["chars"] for s in rest) / rate
        mins = speech / 60 + rest_min
        line = f"강의 길이 {min(starts)}–{max(ends)} = {span / 60:.0f}분"
        if gaps:
            line += f", 쉬는 시간? {sum(g for _, _, g in gaps) / 60:.0f}분을 빼면 {speech / 60:.0f}분"
        if rest:
            line += (f", 끝 시각이 없는 {', '.join('§' + str(s['n']) for s in rest)} "
                     f"{sum(s['chars'] for s in rest)}자 ≈ {rest_min:.0f}분을 더하면 {mins:.0f}분")
        out.append(line + f", 분당 {rate:.0f}자")
        for s, nxt, g in gaps:
            out.append(f"  쉬는 시간? §{s['n']} 끝 {s['end']} – §{nxt['n']} 시작 {nxt['start']} ({g / 60:.0f}분, 길이에서 뺐다)")
    else:
        out.append(f"강의 길이 어림(시간 표시 없음): {total}/{CHARS_PER_MIN} ≈ {total / CHARS_PER_MIN:.0f}분 "
                   f"(분당 {CHARS_PER_MIN_HI}–{CHARS_PER_MIN_LO}자면 {total / CHARS_PER_MIN_HI:.0f}–{total / CHARS_PER_MIN_LO:.0f}분)")
    return out


def time_mark(s: dict) -> str:
    if s.get("start") and s.get("end"):
        return f"[{s['start']}–{s['end']}]"
    if s.get("start"):
        return f"[{s['start']}–?]"
    return "[시간 없음]"


def cmd_ingest(a) -> None:
    import shutil
    src = Path(a.src).resolve()
    run = Path(a.run)
    dst = run / "source"
    if dst.exists():
        raise SystemExit(f"{dst} already exists; a run ingests once")
    (dst / "images").mkdir(parents=True)
    text = src.read_text(encoding="utf-8")
    shutil.copy2(src, dst / src.name)
    secs = parse_source(text)
    files = sorted({im["file"] for s in secs for im in s["images"]})
    missing = []
    for f in files:
        if (src.parent / "images" / f).exists():
            shutil.copy2(src.parent / "images" / f, dst / "images" / f)
        else:
            missing.append(f)
    if missing:
        for s in secs:
            s["images"] = [im for im in s["images"] if im["file"] not in missing]
        files = [f for f in files if f not in missing]
    man = {"origin": str(src).replace("\\", "/"), "file": src.name, "sha256": sha256(src),
           "sections": secs, "images": {f: sha256(dst / "images" / f) for f in files}}
    (dst / "manifest.json").write_text(json.dumps(man, ensure_ascii=False, indent=1), encoding="utf-8")
    out, seq = length_summary(secs) + [""], image_numbers(man)
    after_break = {nxt["n"]: g for _, nxt, g in breaks(secs)}
    for s in secs:
        ops = "  [운영?]" if s.get("ops") else ""
        if s["n"] in after_break:
            ops += f"  [쉬는 시간? 앞 절과 {after_break[s['n']] / 60:.0f}분]"
        if s.get("unfinished"):
            ops += f"  [미완? '{s['unfinished']}']"
        out.append(f"§{s['n']} {time_mark(s)} {s['title']}  ({s['chars']}자){ops}")
        for im in s["images"]:
            mark = "" if im["pdf_page"] else f"  [그림 {seq[im['file']]}]"
            link = "  (링크만: 본문에 그림으로 넣지 않고 링크로만 건 그림)" if im.get("link") else ""
            out.append(f"    {im['file']} — {im['caption'] or '(설명 없음)'}{mark}{link}")
    out += ["", "[운영?] 표시는 운영 안내나 곁이야기일 수 있는 절이다(낱말로 어림한 것이라 틀릴 수 있다). 직접 읽고 정한다."]
    if any(s.get("unfinished") for s in secs):
        out += ["[미완?] 표시는 강의가 그 주제를 다 마치지 못하고 다음 시간으로 넘긴 듯한 절이다(따옴표 안이 그 말이다). "
                "직접 읽고, 원문이 다루지 않은 뒷부분을 지어 쓰지 않는다."]
    (dst / "sections.txt").write_text("\n".join(out) + "\n", encoding="utf-8")
    for d in ("doc/fig", "work", "out"):
        (run / d).mkdir(parents=True, exist_ok=True)
    print(f"{src.name}: {len(secs)} sections, {len(files)} images -> {dst}")
    for line in length_summary(secs):
        print("  " + line)
    for s in secs:
        if s.get("unfinished"):
            print(f"  [미완?] §{s['n']} {s['title']}: '{s['unfinished']}' (the topic may continue next time; a hint)")
    linked = [im["file"] for s in secs for im in s["images"] if im.get("link")]
    if linked:
        print(f"warning: {len(linked)} images are only linked ([text](images/…)), not embedded (![](…)); copied and "
              f"marked (링크만) in sections.txt: {', '.join(linked[:6])}{' …' if len(linked) > 6 else ''}")
    if missing:
        print(f"warning: {len(missing)} referenced images do not exist and were skipped: {', '.join(missing[:6])}")
    if not files:
        print("no images: write figures.yaml as [] (or leave it out); the handout has no figure cards")
    print(f"outline: {dst / 'sections.txt'}")


# ================================================================ figures: grid, crop, sheet

RED, BLUE, GRID = (227, 38, 31), (31, 95, 214), (230, 0, 160)


def font(size: int):
    from PIL import ImageFont
    for f in ("C:/Windows/Fonts/malgun.ttf", "C:/Windows/Fonts/arial.ttf"):
        if os.path.exists(f):
            return ImageFont.truetype(f, size)
    return ImageFont.load_default()


def cmd_grid(a) -> None:
    from PIL import Image, ImageDraw
    run = run_dir(a.run)
    out = run / "work" / "grid"
    out.mkdir(parents=True, exist_ok=True)
    names = sorted(manifest(run)["images"])
    for n in names:
        with Image.open(run / "source" / "images" / n) as src:
            im = src.convert("RGB")
        im.thumbnail((1280, 1280))
        w, h = im.size
        d = ImageDraw.Draw(im)
        for k in range(1, 20):
            x, y = w * k / 20, h * k / 20
            major = k % 2 == 0
            d.line([(x, 0), (x, h)], fill=GRID if major else (240, 170, 220), width=1)
            d.line([(0, y), (w, y)], fill=GRID if major else (240, 170, 220), width=1)
            if major:
                d.text((x + 3, 2), str(k * 5), fill=GRID, font=font(14))
                d.text((3, y + 2), str(k * 5), fill=GRID, font=font(14))
        im.save(out / n)
    print(f"{len(names)} images -> {out} (lines every 5%, labels every 10%)")
    index_sheets(run)


def index_sheets(run: Path, per_row: int = 5, rows: int = 4) -> None:
    """Contact sheets of every source image (file, page or [그림 N], first words of the source caption):
    screen out covers, tables of contents and duplicates before reading the images one by one."""
    from PIL import Image, ImageDraw
    man = manifest(run)
    work = run / "work"
    for old in work.glob("index-*.png"):
        old.unlink()
    seq, info = image_numbers(man), {}
    for s in man["sections"]:
        for im in s["images"]:
            info.setdefault(im["file"], (s["n"], im))
    names = [f for f in sorted(seq, key=seq.get) if f in man["images"]]
    if not names:
        print("no source images: no index sheet")
        return
    TW, TH, LH = 300, 200, 18
    tiles = []
    for n in names:
        sec, im = info[n]
        with Image.open(run / "source" / "images" / n) as src:
            th = src.convert("RGB")
        th.thumbnail((TW, TH))
        tile = Image.new("RGB", (TW, TH + 3 * LH + 6), (255, 255, 255))
        tile.paste(th, ((TW - th.width) // 2, (TH - th.height) // 2))
        d = ImageDraw.Draw(tile)
        d.rectangle([0, 0, TW - 1, TH - 1], outline=(200, 200, 200))
        short = re.sub(r"^.*-(image-\d+)", r"\1", Path(n).stem)
        where = f"p.{im['pdf_page']}" if im["pdf_page"] else f"[그림 {seq[n]}]"
        if im.get("link"):
            where += " 링크만"
        d.text((4, TH + 2), f"{short}  {where}  §{sec}", fill=(180, 0, 0), font=font(14))
        cap = re.sub(r"\s*—.*$", "", im["caption"] or "(설명 없음)")
        d.text((4, TH + 2 + LH), cap[:24], fill=(0, 0, 0), font=font(13))
        d.text((4, TH + 2 + 2 * LH), cap[24:48], fill=(0, 0, 0), font=font(13))
        tiles.append(tile)
    k = 0
    for k, i in enumerate(range(0, len(tiles), per_row * rows), 1):
        group = tiles[i:i + per_row * rows]
        nrow = (len(group) + per_row - 1) // per_row
        sheet = Image.new("RGB", (per_row * (TW + 10) + 10, nrow * (group[0].height + 10) + 10), (210, 210, 210))
        for j, t in enumerate(group):
            sheet.paste(t, (10 + (j % per_row) * (TW + 10), 10 + (j // per_row) * (t.height + 10)))
        sheet.save(work / f"index-{k}.png")
    print(f"{len(tiles)} images -> {work}/index-1..{k}.png (contact sheets: screen out covers, contents pages, duplicates)")


def load_yaml_file(p: Path):
    """yaml.safe_load with a readable error: file, line, and the usual cause."""
    import yaml
    try:
        return yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f"{p}, line {mark.line + 1}" if mark else str(p)
        problem = getattr(e, "problem", None) or str(e).splitlines()[0]
        raise SystemExit(f"YAML error in {where}: {problem}\n  hint: quote alt/caption values that contain ':' "
                         "(alt: \"Vout: output\")")


def load_figures(run: Path) -> tuple[list[dict], list[str]]:
    p = run / "doc" / "figures.yaml"
    images = manifest(run)["images"]
    if not p.exists():
        # a source without images needs no figures.yaml
        return [], ([] if not images else [f"{p} missing (write [] if the handout uses no figure)"])
    figs = load_yaml_file(p) or []
    if not isinstance(figs, list):
        return [], [f"{p}: a list of figures ('- name: …') or []"]
    errs, seen = [], set()
    for f in figs:
        if not isinstance(f, dict):
            errs.append(f"figures.yaml: each figure is a mapping ('- name: …'), got {str(f)[:40]}")
            continue
        name = f.get("name", "?")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", str(name)):
            errs.append(f"{name}: name must be lowercase letters, digits and -")
        if name in seen:
            errs.append(f"{name}: duplicate name")
        seen.add(name)
        if f.get("image") not in images:
            errs.append(f"{name}: image {f.get('image')} is not a source image")
        box = f.get("box")
        if not (isinstance(box, list) and len(box) == 4 and 0 <= box[0] < box[2] <= 100 and 0 <= box[1] < box[3] <= 100):
            errs.append(f"{name}: box must be [left, top, right, bottom] in % with left<right, top<bottom")
            continue
        if not f.get("alt"):
            errs.append(f"{name}: alt text missing")
        if "width" in f and not (isinstance(f["width"], int) and 30 <= f["width"] <= 100):
            errs.append(f"{name}: width is a whole percent from 30 to 100")
        for mk in f.get("mask") or []:
            if not (isinstance(mk, list) and len(mk) == 4 and box[0] <= mk[0] < mk[2] <= box[2] and box[1] <= mk[1] < mk[3] <= box[3]):
                errs.append(f"{name}: each mask is [left, top, right, bottom] in % inside the crop box (got {mk})")
        annos = f.get("anno") or []
        if any(not isinstance(x, dict) for x in annos):
            errs.append(f"{name}: each anno is a mapping {{n: 1, color: r, box: […], tag: […]}}")
            continue
        ns = [x.get("n") for x in annos]
        if all(n is None for n in ns):  # no n: numbered 1, 2, … in order
            for k, x in enumerate(annos, 1):
                x["n"] = k
        elif ns != list(range(1, len(ns) + 1)):
            errs.append(f"{name}: anno numbers must be 1, 2, ... in order, or left out on every anno (got {ns})")
        for x in annos:
            ab, tag = x.get("box"), x.get("tag")
            if x.get("color") not in ("r", "b"):
                errs.append(f"{name}: anno {x.get('n')} color must be r or b")
            if not (isinstance(ab, list) and len(ab) == 4 and ab[0] < ab[2] and ab[1] < ab[3]):
                errs.append(f"{name}: anno {x.get('n')} box malformed")
                continue
            if ab[0] < box[0] or ab[1] < box[1] or ab[2] > box[2] or ab[3] > box[3]:
                errs.append(f"{name}: anno {x.get('n')} box lies outside the crop box")
            if not (isinstance(tag, list) and len(tag) == 2 and box[0] <= tag[0] <= box[2] and box[1] <= tag[1] <= box[3]):
                errs.append(f"{name}: anno {x.get('n')} tag [x, y] must lie inside the crop box")
        for i, p1 in enumerate(annos):
            for p2 in annos[i + 1:]:
                a1, a2 = p1.get("box") or [0, 0, 0, 0], p2.get("box") or [0, 0, 0, 0]
                if a1[0] < a2[2] and a2[0] < a1[2] and a1[1] < a2[3] and a2[1] < a1[3]:
                    errs.append(f"{name}: anno boxes {p1.get('n')} and {p2.get('n')} overlap")
    return figs, errs


def _dark_runs(vals, thr: int = 140):
    out, start = [], None
    for i, v in enumerate(vals):
        if v < thr:
            if start is None:
                start = i
        elif start is not None:
            out.append((start, i))
            start = None
    if start is not None:
        out.append((start, len(vals)))
    return out


def crop_edge_warnings(run: Path, figs: list[dict]) -> list[str]:
    """A crop edge that runs through a line of text leaves fragments ('ddress', half a line) in the figure.
    Horizontal edges: in a thin band around the edge, a cluster of >= 8 letter-sized dark runs within 7% of
    the width. Vertical edges: the edge has letters on both sides over >= 1.6% of the image height.
    Edges on the image border and rows dense with dark pixels (photos, layouts) are skipped.
    Tuned on the v4 runs; anno boxes are not tested (too noisy: diagrams look like text). A warning only."""
    from PIL import Image
    warns = []
    for f in figs:
        p = run / "source" / "images" / str(f.get("image"))
        box = f.get("box")
        if not p.exists() or not (isinstance(box, list) and len(box) == 4):
            continue
        with Image.open(p) as im:
            img = im.convert("L")
        W, H = img.size
        g = img.load()
        l, t, r, b = box[0] * W / 100, box[1] * H / 100, box[2] * W / 100, box[3] * H / 100
        band, glyph, win = max(2, round(0.004 * H)), max(4, round(0.03 * H)), 0.07 * W
        bad = []
        for name, y0 in (("top", t), ("bottom", b)):
            if y0 <= 1 or y0 >= H - 1:
                continue
            best = 0
            for y in range(int(y0) - band, int(y0) + band + 1):
                if not 0 <= y < H:
                    continue
                row = [g[x, y] for x in range(int(l), int(r))]
                allr = _dark_runs(row)
                if any(q[1] - q[0] > 0.3 * (r - l) for q in allr) or sum(q[1] - q[0] for q in allr) > 0.3 * len(row):
                    continue  # a drawn line along the edge, or a photo / layout
                rs = [q for q in allr if q[1] - q[0] <= glyph]
                j = 0
                for i in range(len(rs)):
                    while rs[i][0] - rs[j][0] > win:
                        j += 1
                    best = max(best, i - j + 1)
            if best >= 8:
                bad.append(name)
        for name, x0 in (("left", l), ("right", r)):
            if x0 <= 1 or x0 >= W - 1:
                continue
            w, run_len, best = round(0.025 * W), 0, 0
            for y in range(int(t), int(b)):
                seg = [g[x, y] if 0 <= x < W else 255 for x in range(int(x0) - w, int(x0) + w)]
                rs = [q for q in _dark_runs(seg) if q[1] - q[0] <= glyph]
                lft = any(q[1] <= w - band for q in rs)
                rgt = any(q[0] >= w + band for q in rs)
                mid = any(q[0] < w + band and q[1] > w - band for q in rs)
                run_len = run_len + 1 if (len(rs) >= 3 and lft and rgt and mid) else 0
                best = max(best, run_len)
            if best >= 0.016 * H:
                bad.append(name)
        if bad:
            warns.append(f"figure {f.get('name')}: the crop box's {'/'.join(bad)} edge runs through a line of text "
                         "(fragments of letters or half a line in the figure): move that edge into the blank space "
                         "between lines (work/grid)")
    return warns


def cmd_crop(a) -> None:
    from PIL import Image
    run = run_dir(a.run)
    figs, errs = load_figures(run)
    if errs:
        raise SystemExit("figures.yaml:\n  " + "\n  ".join(errs))
    out = run / "doc" / "fig"
    out.mkdir(parents=True, exist_ok=True)
    for f in figs:
        with Image.open(run / "source" / "images" / f["image"]) as im:
            w, h = im.size
            l, t, r, b = f["box"]
            if f.get("mask"):  # white out an answer that sits inside the crop
                from PIL import ImageDraw
                im = im.convert("RGB")
                d = ImageDraw.Draw(im)
                for ml, mt, mr, mb in f["mask"]:
                    d.rectangle([w * ml / 100, h * mt / 100, w * mr / 100, h * mb / 100], fill=(255, 255, 255))
            im.crop((round(w * l / 100), round(h * t / 100), round(w * r / 100), round(h * b / 100))).convert("RGB").save(out / f"{f['name']}.png", optimize=True)
    print(f"{len(figs)} figures -> {out}")


def cmd_sheet(a) -> None:
    from PIL import Image, ImageDraw
    run = run_dir(a.run)
    figs, errs = load_figures(run)
    if errs:
        raise SystemExit("figures.yaml:\n  " + "\n  ".join(errs))
    tiles = []
    for f in figs:
        p = run / "doc" / "fig" / f"{f['name']}.png"
        if not p.exists():
            raise SystemExit(f"{p} missing: run crop first")
        with Image.open(p) as src:
            im = src.convert("RGB")
        scale = 760 / im.width
        im = im.resize((760, max(1, round(im.height * scale))))
        d = ImageDraw.Draw(im)
        l, t, r, b = f["box"]
        for x in f.get("anno") or []:
            col = RED if x["color"] == "r" else BLUE
            al, at, ar, ab = x["box"]
            X = lambda v: (v - l) / (r - l) * im.width
            Y = lambda v: (v - t) / (b - t) * im.height
            d.rectangle([X(al), Y(at), X(ar), Y(ab)], outline=col, width=3)
            kx, ky = X(x["tag"][0]), Y(x["tag"][1])
            d.ellipse([kx - 13, ky - 13, kx + 13, ky + 13], fill=col)
            d.text((kx - 5, ky - 10), str(x["n"]), fill=(255, 255, 255), font=font(18))
        cap = Image.new("RGB", (760, 30), (255, 255, 255))
        ImageDraw.Draw(cap).text((4, 5), f"{f['name']}  ({f['image']})", fill=(0, 0, 0), font=font(16))
        tile = Image.new("RGB", (760, im.height + 30), (255, 255, 255))
        tile.paste(cap, (0, 0))
        tile.paste(im, (0, 30))
        tiles.append(tile)
    work = run / "work"
    for old in work.glob("sheet-*.png"):
        old.unlink()
    if not tiles:
        print("no figures in figures.yaml: no sheet")
        return
    pages = [tiles[i:i + 6] for i in range(0, len(tiles), 6)]
    for k, group in enumerate(pages, 1):
        rows = [group[i:i + 2] for i in range(0, len(group), 2)]
        H = sum(max(t.height for t in row) + 16 for row in rows)
        sheet = Image.new("RGB", (760 * 2 + 48, H + 16), (200, 200, 200))
        y = 16
        for row in rows:
            for j, t in enumerate(row):
                sheet.paste(t, (16 + j * 776, y))
            y += max(t.height for t in row) + 16
        sheet.save(work / f"sheet-{k}.png")
    print(f"{len(tiles)} figures -> {work}/sheet-1..{len(pages)}.png (the badge's centre is the tag point)")


# ================================================================ page template (v10)
HEAD_T = r'''<!DOCTYPE html>
<html lang="ko" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600;700&family=IBM+Plex+Sans+KR:wght@400;500;600;700&display=swap">
<script>
window.MathJax = {
  tex: {
    inlineMath: [['$', '$'], ['\\(', '\\)']],
    displayMath: [['$$', '$$'], ['\\[', '\\]']]
  },
  svg: { fontCache: 'global' }
};
</script>
<script defer src="https://cdn.jsdelivr.net/npm/mathjax@3.2.2/es5/tex-svg.js"></script>
<style>
__CSS__
</style>
</head>
<body>

'''
TAIL_T = r'''<dialog class="zoom" id="zoomDlg">
  <div class="z-stage" id="zoomStage">
    <img id="zoomImg" alt="">
    <div class="z-cap" id="zoomCap"></div>
  </div>
</dialog>

<script>
(function(){
  var html = document.documentElement;
  var btn = document.getElementById('themeBtn');
  if (btn) {
    btn.addEventListener('click', function(){
      var next = html.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
      html.setAttribute('data-theme', next);
    });
  }
  var dlg = document.getElementById('zoomDlg');
  var zImg = document.getElementById('zoomImg');
  var zCap = document.getElementById('zoomCap');
  if (dlg && dlg.showModal) {
    document.querySelectorAll('img.zoomable').forEach(function(img){
      img.addEventListener('click', function(){
        zImg.src = img.src;
        var fig = img.closest('figure');
        var cap = fig && fig.querySelector('figcaption');
        zCap.textContent = cap ? cap.textContent : (img.alt || '');
        dlg.showModal();
      });
    });
    dlg.addEventListener('click', function(){ dlg.close(); });
  }
})();
</script>
</body>
</html>
'''


# ================================================================ manuscript parser
# Format: pipeline/FORMAT.md. Front matter, then "# NN title {attrs}" acts ("00" is the prologue),
# "## X.Y title {attrs}" sections, paragraphs (one breath per line, blank line between posts) and
# ":::" blocks (intro, figure, versus, formula, note). A paragraph of "|" lines is a table and a
# paragraph that is one "$$...$$" is a centred equation.

# the attribute block may be empty ('{}'), e.g. a section of a source without slides that has no pg or en
ACT_RE = re.compile(r"^#\s+(\d\d)\s+(.+?)\s*(\{(?:(?:#|\w+=)[^}]*)?\})?\s*$")
SEC_HEAD_RE = re.compile(r"^##\s+(\d+\.\d+)\s+(.+?)\s*(\{(?:(?:#|\w+=)[^}]*)?\})?\s*$")
ATTR_RE = re.compile(r'#([\w-]+)|(\w+)="([^"]*)"')
BLOCKS = ("intro", "figure", "versus", "formula", "note")


def parse_attrs(s: str | None) -> dict:
    out = {}
    for m in ATTR_RE.finditer(s or ""):
        if m.group(1):
            out["id"] = m.group(1)
        else:
            out[m.group(2)] = m.group(3)
    return out


class ParseError(Exception):
    pass


def parse_manuscript(text: str) -> dict:
    text = text.replace("\r\n", "\n")
    meta = {}
    if text.startswith("---\n"):
        end = text.index("\n---", 4)
        import yaml
        meta = yaml.safe_load(text[4:end]) or {}
        text = text[end + 4:]
    doc = {"meta": meta, "intro": [], "acts": []}
    act = sec = None
    para: list[str] = []
    errors: list[str] = []

    def target():
        if sec is not None:
            return sec["items"]
        if act is not None:
            return act["items"]
        return None

    def flush():
        nonlocal para
        if para:
            t = target()
            if t is None:
                errors.append(f"text before the first act heading: {para[0][:40]}")
            else:
                t.append({"type": "para", "lines": para})
            para = []

    lines = text.split("\n")
    i = 0
    while i < len(lines):
        raw = lines[i]
        line = raw.rstrip()
        m_act, m_sec = ACT_RE.match(line), SEC_HEAD_RE.match(line)
        if line.startswith(":::"):
            flush()
            head = line[3:].strip().split(None, 1)
            kind = head[0] if head else ""
            arg = head[1].strip() if len(head) > 1 else ""
            if kind not in BLOCKS:
                errors.append(f"line {i + 1}: unknown block ':::{kind}' (allowed: {', '.join(BLOCKS)})")
            body = []
            i += 1
            while i < len(lines) and lines[i].strip() != ":::":
                body.append(lines[i].rstrip())
                i += 1
            if i >= len(lines):
                errors.append(f"block ':::{kind}' opened and never closed")
            if kind == "intro":
                doc["intro"] = [l for l in body if l.strip()]
            else:
                t = target()
                if t is None:
                    errors.append(f"line {i}: block ':::{kind}' before the first act")
                else:
                    t.append({"type": kind, "arg": arg, "lines": body, "line": i})
        elif m_act:
            flush()
            sec = None
            act = {"num": m_act.group(1), "title": m_act.group(2), "attrs": parse_attrs(m_act.group(3)),
                   "items": [], "sections": [], "line": i + 1}
            doc["acts"].append(act)
        elif m_sec:
            flush()
            if act is None:
                errors.append(f"line {i + 1}: section before the first act")
            else:
                sec = {"num": m_sec.group(1), "title": m_sec.group(2), "attrs": parse_attrs(m_sec.group(3)),
                       "items": [], "line": i + 1}
                act["sections"].append(sec)
        elif line.startswith("#"):
            errors.append(f"line {i + 1}: heading not in the form '# NN title {{...}}' or '## X.Y title {{...}}': {line[:60]}")
        elif not line.strip():
            flush()
        else:
            para.append(line.strip())
        i += 1
    flush()
    for node in [a for a in doc["acts"]] + [s for a in doc["acts"] for s in a["sections"]]:
        node["lead"] = None
        items = node["items"]
        if items and items[0]["type"] == "para" and items[0]["lines"][0].startswith("?"):
            p = items.pop(0)["lines"]
            node["lead"] = {"q": p[0].lstrip("?").strip(), "lines": p[1:]}
    doc["errors"] = errors
    return doc


# ================================================================ HTML rendering

def esc(t: str, em: bool = False) -> str:
    t = html_mod.escape(t, quote=False)
    if em:
        t = re.sub(r"\*([^*\s][^*]*)\*", r"<em>\1</em>", t)
    return t


INLINE_TOKEN = re.compile(r"\$\$.+?\$\$|\$[^$]+\$|" + BT + "[^" + BT + "]+" + BT)


def inline(s: str, em: bool = False) -> str:
    out, pos = [], 0
    for m in INLINE_TOKEN.finditer(s):
        out.append(esc(s[pos:m.start()], em))
        tok = m.group(0)
        if tok.startswith(BT):
            out.append("<code>" + html_mod.escape(tok[1:-1], quote=False) + "</code>")
        else:
            out.append(html_mod.escape(tok, quote=False))
        pos = m.end()
    out.append(esc(s[pos:], em))
    return "".join(out)


def sup_sub(v: str) -> str:
    v = html_mod.escape(v, quote=False)
    v = re.sub(r"\^\{([^}]*)\}", r"<sup>\1</sup>", v)
    return re.sub(r"_\{([^}]*)\}", r"<sub>\1</sub>", v)


CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩"


def render_para_inner(lines: list[str]) -> str:
    out = []
    rest = list(lines)
    if rest and re.fullmatch(r"\[[^\]]+\]", rest[0].strip()):
        out.append(f"<strong>{inline(rest[0].strip())}</strong>")
        rest = rest[1:]
    for ln in rest:
        if ln and ln[0] in CIRCLED and out:
            out.append("<br>")
        out.append(inline(ln))
    return "\n".join(out)


def render_para(lines: list[str], cls: str = "") -> str:
    c = f' class="{cls}"' if cls else ""
    return f"<p{c}>\n{render_para_inner(lines)}\n</p>"


def split_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    cells, cur, in_math = [], "", False
    for ch in s:
        if ch == "$":
            in_math = not in_math
        if ch == "|" and not in_math:
            cells.append(cur.strip())
            cur = ""
        else:
            cur += ch
    cells.append(cur.strip())
    return cells


def render_table(lines: list[str]) -> str:
    rows = [split_row(l) for l in lines]
    if len(rows) < 3 or not all(re.fullmatch(r":?-{3,}:?", c) for c in rows[1]):
        raise ParseError("table needs a header row, a --- separator row and at least one body row: " + lines[0][:60])
    head, sep, body = rows[0], rows[1], rows[2:]
    num = [c.endswith(":") and not c.startswith(":") for c in sep]
    def cell(tag, i, txt):
        c = ' class="num"' if i < len(num) and num[i] else ""
        return f"<{tag}{c}>{inline(txt, em=True)}</{tag}>"
    out = ['<div class="tbl-wrap">', '<table class="clean">', "<thead>",
           "<tr>" + "".join(cell("th", i, t) for i, t in enumerate(head)) + "</tr>", "</thead>", "<tbody>"]
    for r in body:
        cls = ""
        if r and r[-1] in ("{.best}", "{.mark}", "{.start-cand}"):
            cls = f' class="{r[-1][2:-1]}"'
            r = r[:-1]
        if len(r) != len(head):
            raise ParseError(f"table row has {len(r)} cells, header has {len(head)}: {' | '.join(r)[:60]}")
        out.append(f"<tr{cls}>" + "".join(cell("td", i, t) for i, t in enumerate(r)) + "</tr>")
    out += ["</tbody>", "</table>", "</div>"]
    return "\n".join(out)


def split_paras(lines: list[str]) -> list[list[str]]:
    paras, cur = [], []
    for l in lines:
        if l.strip():
            cur.append(l.strip())
        elif cur:
            paras.append(cur)
            cur = []
    if cur:
        paras.append(cur)
    return paras


def is_display(p: list[str]) -> bool:
    t = " ".join(p).strip()
    return t.startswith("$$") and t.endswith("$$") and t.count("$$") == 2


def render_display(p: list[str]) -> str:
    return '<div class="eq-center">\n' + html_mod.escape(" ".join(p).strip(), quote=False) + "\n</div>"


def render_figure(item: dict, figs: dict, run: Path) -> str:
    name = item["arg"]
    if name not in figs:
        raise ParseError(f"figure '{name}' is not in figures.yaml")
    f = figs[name]
    p = run / "doc" / "fig" / f"{name}.png"
    if not p.exists():
        raise ParseError(f"{p} missing: run crop")
    uri = "data:image/png;base64," + base64.b64encode(p.read_bytes()).decode("ascii")
    l, t, r, b = f["box"]
    marks = ""
    colors = {}
    for x in f.get("anno") or []:
        al, at, ar, ab = x["box"]
        colors[x["n"]] = x["color"]
        X = (al - l) / (r - l) * 100
        Y = (at - t) / (b - t) * 100
        W = (ar - al) / (r - l) * 100
        H = (ab - at) / (b - t) * 100
        kx = (x["tag"][0] - l) / (r - l) * 100
        ky = (x["tag"][1] - t) / (b - t) * 100
        bc = "abox b" if x["color"] == "b" else "abox"
        kc = "k kb" if x["color"] == "b" else "k"
        marks += (f'<span class="{bc}" style="left:{X:.1f}%;top:{Y:.1f}%;width:{W:.1f}%;height:{H:.1f}%"></span>'
                  f'<span class="{kc}" style="left:{kx:.1f}%;top:{ky:.1f}%">{x["n"]}</span>')
    w = f' style="max-width:{int(f["width"])}%"' if f.get("width") else ""
    img = f'<img src="{uri}" alt="{html_mod.escape(f["alt"])}" class="zoomable"{w if not marks else ""}>'
    inner = f'<div class="anno"{w}>{img}{marks}</div>' if marks else img
    caption, notes = None, []
    for ln in item["lines"]:
        if not ln.strip():
            continue
        prot, restore = _protect_math(ln.strip())  # a '|' inside $…$ ($|x|$) does not split the note
        m = re.match(r"^(\d+)\s*\|\s*(.+?)\s*\|\s*(.+)$", prot)
        if m:
            notes.append((int(m.group(1)), restore(m.group(2)), restore(m.group(3))))
        elif caption is None:
            caption = ln.strip()
        else:
            raise ParseError(f"figure '{name}': a second caption line (notes are 'n | title | text'): {ln[:50]}")
    if [n for n, _, _ in notes] != sorted(colors) or (notes and [n for n, _, _ in notes] != list(range(1, len(notes) + 1))):
        raise ParseError(f"figure '{name}': notes {[n for n, _, _ in notes]} must match the numbered boxes {sorted(colors)}")
    nh = ""
    if notes:
        lis = "".join(f'<li><span class="{"n kb" if colors[n] == "b" else "n"}">{n}</span>'
                      f"<div><strong>{inline(ti)}</strong><p>{inline(de)}</p></div></li>" for n, ti, de in notes)
        nh = f'<ul class="fig-notes">{lis}</ul>'
    cap = f"<figcaption>{inline(caption)}</figcaption>" if caption else ""
    return f'<figure class="fig">{inner}{cap}{nh}</figure>'


def render_versus(item: dict) -> str:
    cards, cur = [], None
    for ln in item["lines"]:
        s = ln.strip()
        if not s:
            continue
        m = re.match(r"^(blue|red)\s*\|\s*(.+?)\s*\|\s*(.+)$", s)
        if m:
            cur = {"color": m.group(1), "tag": m.group(2), "h": m.group(3), "body": []}
            cards.append(cur)
        elif cur is None:
            raise ParseError("versus: a card starts with 'blue | tag | heading' or 'red | tag | heading'")
        else:
            cur["body"].append(s)
    if len(cards) != 2:
        raise ParseError(f"versus needs exactly two cards, got {len(cards)}")
    out = ['<div class="versus">']
    for c in cards:
        out.append(f'<div class="v-card {c["color"]}">')
        out.append(f'<span class="v-tag">{inline(c["tag"])}</span>')
        out.append(f"<h4>{inline(c['h'])}</h4>")
        items = [l[2:] for l in c["body"] if l.startswith("- ")]
        text = [l for l in c["body"] if not l.startswith("- ")]
        if text:
            out.append(render_para(text))
        if items:
            out.append("<ul>" + "".join(f"<li>{inline(x)}</li>" for x in items) + "</ul>")
        out.append("</div>")
    out.append("</div>")
    return "\n".join(out)


TERM_RE = re.compile(r"\s*([^\[\]]+?)\s*\[([^\]]+)\]\s*([=×+−·≈≥≤<>/÷-])?")


def render_formula(item: dict) -> str:
    lines = list(item["lines"])
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines or not lines[0].startswith("sum:"):
        raise ParseError("formula: the first line is 'sum: v [label] = v [label] + ...'")
    row = lines[0][4:].strip()
    tail = ""
    tm = re.search(r"(?<=\])\s*(\([^()\[\]]+\))\s*$", row)  # a trailing note: 'sum: … [label] (mod 8)'
    if tm:
        tail, row = tm.group(1), row[:tm.start()].rstrip()
    terms = list(TERM_RE.finditer(row))
    if len(terms) < 2 or "".join(m.group(0) for m in terms).strip() != row:
        raise ParseError(f"formula sum line not understood: {row[:70]}")
    parts = []
    for m in terms:
        parts.append(f'<div class="term"><div class="v">{sup_sub(m.group(1))}</div><div class="l">{inline(m.group(2))}</div></div>')
        if m.group(3):
            parts.append(f'<div class="op">{html_mod.escape(m.group(3))}</div>')
    if tail:
        parts.append(f'<div class="op">{sup_sub(tail)}</div>')
    body = []
    for p in split_paras(lines[1:]):
        body.append(render_display(p) if is_display(p) else render_para(p))
    return ('<div class="formula-card">\n<div class="sumrow">\n' + "\n".join(parts) + "\n</div>\n"
            '<div class="formula-body">\n' + "\n".join(body) + "\n</div>\n</div>")


def render_items(items: list[dict], figs: dict, run: Path, prose_cls: str = "prose") -> str:
    out, prose = [], []

    def close():
        if prose:
            out.append(f'<div class="{prose_cls}">\n' + "\n".join(prose) + "\n</div>")
            prose.clear()

    for it in items:
        t = it["type"]
        if t == "para":
            p = it["lines"]
            if all(l.startswith("|") for l in p):
                close(); out.append(render_table(p))
            elif is_display(p):
                close(); out.append(render_display(p))
            else:
                prose.append(render_para(p))
        elif t == "figure":
            close(); out.append(render_figure(it, figs, run))
        elif t == "versus":
            close(); out.append(render_versus(it))
        elif t == "formula":
            close(); out.append(render_formula(it))
        elif t == "note":
            close(); out.append(render_para([l for l in it["lines"] if l.strip()], "tbl-note"))
    close()
    return "\n".join(out)


def parse_src_ranges(s: str | None) -> list[int]:
    out = []
    for part in re.split(r"\s*,\s*", (s or "").strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)(?:\s*[-–]\s*(\d+))?", part)
        if not m:
            raise ParseError(f"src must look like '1-8' or '1-8,13', got '{s}'")
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        out += list(range(a, b + 1))
    return out


def rec_text(secs: list[int], man: dict) -> str:
    if not secs:
        return ""
    by = {s["n"]: s for s in man["sections"]}
    groups, start, prev = [], secs[0], secs[0]
    for n in sorted(set(secs))[1:] + [None]:
        if n is not None and n == prev + 1:
            prev = n
            continue
        groups.append(f"§{start}" if start == prev else f"§{start}–§{prev}")
        if n is not None:
            start = prev = n
    # the earliest known start and the latest known end: a section without a time does not blank the range
    starts = [by[n]["start"] for n in secs if n in by and by[n].get("start")]
    ends = [by[n]["end"] for n in secs if n in by and by[n].get("end")]
    if starts and ends and max(ends) > min(starts):
        return f"녹취 {min(starts)}–{max(ends)} ({', '.join(groups)})"
    if starts:
        return f"녹취 {min(starts)}부터 ({', '.join(groups)})"
    return f"녹취 {', '.join(groups)}"


def lead_html(lead: dict | None, cls: str) -> str:
    if not lead:
        return ""
    q = f'<span class="q">{inline(lead["q"])}</span>'
    return f'<p class="{cls}">\n{q}\n' + "\n".join(inline(l) for l in lead["lines"]) + "\n</p>"


def act_id(a: dict) -> str:
    """The prologue is always #prologue (the wrap check looks for it); acts are #act1, #act2, … unless named."""
    return "prologue" if a["num"] == "00" else a["attrs"].get("id", f"act{int(a['num'])}")


def build_page(doc: dict, figs: dict, run: Path, man: dict) -> str:
    meta = doc["meta"]
    deck = str(meta.get("deck", "")).strip()
    acts = doc["acts"]
    nav = "".join(f'<a href="#{act_id(a)}"><span class="n">{a["num"]}</span>{inline(a["attrs"].get("nav", a["title"]))}</a>' for a in acts)
    rm = []
    for a in acts:
        ret = a["attrs"].get("ret")
        pill = f' <span class="ret-pill">↩ {html_mod.escape(ret)}</span>' if ret else ""
        rm.append(f'<li>\n<span class="rm-n">{a["num"]}</span>\n'
                  f'<span class="rm-t"><a href="#{act_id(a)}">{inline(a["title"])}</a></span>\n'
                  f'<span class="rm-p">{html_mod.escape(a["attrs"].get("pages", ""))}</span>\n'
                  f'<span class="rm-d">{inline(a["attrs"].get("summary", ""))}{pill}</span>\n</li>')
    headline = esc(str(meta.get("headline", "")), em=True).replace("|", "<br>")
    parts = [f'<div class="concept-super">{esc(str(meta.get("super", "")))}</div>',
             '<header class="hero">\n<div>',
             f"<h1>{headline}</h1>",
             '<p class="hero-intro">\n' + "\n".join(inline(l) for l in doc["intro"]) + "\n</p>",
             "</div>",
             '<ol class="roadmap-mini">\n' + "\n".join(rm) + "\n</ol>",
             "</header>"]
    for a in acts:
        aid = act_id(a)
        if a["num"] == "00":
            parts.append(f'<section class="prologue-sec" id="{aid}">\n<div class="prologue-banner">\n'
                         f'<div class="p-kicker">00 · PROLOGUE</div>\n<h2>{inline(a["title"])}</h2>\n'
                         + lead_html(a["lead"], "sec-lead") + "\n"
                         + render_items(a["items"], figs, run, "prologue-prose"))
            for s in a["sections"]:
                parts.append(render_section(s, figs, run, deck))
            parts.append("</div>\n</section>")
            continue
        secs = parse_src_ranges(a["attrs"].get("src"))
        meta_spans = []
        if str(a["attrs"].get("pages", "")).strip():
            meta_spans.append(f'<span>{html_mod.escape(act_pages_text(deck, a["attrs"]["pages"]))}</span>')
        if secs:
            meta_spans.append(f'<span class="rec">{html_mod.escape(rec_text(secs, man))}</span>')
        parts.append(f'<section class="act" id="{aid}">\n<div class="ch-head">\n<div class="ch-num">{a["num"]}</div>\n<div>\n'
                     f'<h2>{inline(a["title"])}</h2>\n' + lead_html(a["lead"], "ch-sub") + "\n</div>\n"
                     f'<div class="ch-meta">\n' + "\n".join(meta_spans) + "\n</div>\n</div>")
        if a["items"]:
            parts.append(render_items(a["items"], figs, run))
        for s in a["sections"]:
            parts.append(render_section(s, figs, run, deck))
        parts.append("</section>")
    title = esc(str(meta.get("title", "handout")))
    head = HEAD_T.replace("__TITLE__", title).replace("__CSS__", CSS_FILE.read_text(encoding="utf-8"))
    navbar = (f'<nav class="topbar">\n<div class="bar-in">\n<div class="nav-links">\n{nav}\n</div>\n'
              '<button class="theme-toggle" type="button" id="themeBtn">DARK / LIGHT</button>\n</div>\n</nav>\n')
    return head + navbar + '<main class="wrap">\n' + "\n\n".join(parts) + "\n</main>\n\n" + TAIL_T


def with_deck(deck: str, pg: str) -> str:
    """'p.3–4' gets the front-matter deck in front; a page mark that names its own deck
    ('L06 p.14', '2번 교안 p.68', '판서') is shown as written."""
    pg = str(pg).strip()
    return (deck + " " + pg).strip() if re.match(r"p\.?\s*\d|그림\s*\d", pg) else pg


def act_pages_text(deck: str, pages: str) -> str:
    """An act's page mark in its meta line. '교안 ' goes in front only of a slide page mark (p.N):
    'p.1–5' -> '교안 L07 p.1–5', 'L03 p.16' -> '교안 L03 p.16'. A mark that names its own deck ('교안2 p.53'),
    a 그림 form ('L06 그림 3–6') and anything else ('녹취 0–2분', '판서', '교안 없음') is shown as written."""
    pages = str(pages or "").strip()
    if not pages:
        return ""
    shown = with_deck(deck, pages)
    if shown.startswith("교안") or not re.search(r"(?<![A-Za-z])p\.?\s?\d", pages):
        return shown
    return "교안 " + shown


def render_section(s: dict, figs: dict, run: Path, deck: str) -> str:
    sid = s["attrs"].get("id", "s" + s["num"].replace(".", "-"))
    pg = s["attrs"].get("pg", "")
    en = s["attrs"].get("en", "")
    chip = f'<span class="pg-chip">{html_mod.escape(with_deck(deck, pg))}</span>\n' if pg else ""
    tag = f'\n<span class="en-tag">{esc(en)}</span>' if en else ""
    return (f'<div class="sec-block" id="{sid}">\n<div class="sec-head">\n{chip}'
            f'<h3><span class="sec-num">{s["num"]}</span>{inline(s["title"])}</h3>{tag}\n</div>\n'
            + lead_html(s["lead"], "sec-lead") + "\n" + render_items(s["items"], figs, run) + "\n</div>")



# ================================================================ build and gates

FORBIDDEN = [
    (r"생각해\s?보기", "no '생각해보기' boxes: questions live only in leads"),
    (r"내 언어로", "no '내 언어로 관통하기' boxes"),
    (r"빈칸\s?(?:채우|문제|넣)|필기\s?칸|_{4,}", "no fill-in blanks or note-taking slots"),
    (r"연습\s?문제|퀴즈|[Qq]uiz", "no made-up exercises; solve the source's own examples in the text"),
    (r"교수님|강의자는|교수는", "do not make the lecturer the subject; state the content"),
    (r"TODO|TBD|FIXME|XXX", "unfinished marker"),
    (r"\[(?:[^\]\n]{0,8}\s)?(?:정리|요약|결론|마무리|돌아보기|되짚기|복습)\]", "no summary posts: results are restated where they are used next"),
]


def manuscript_lint(text: str) -> tuple[list[str], list[str]]:
    errs, warns = [], []
    body = text.split("\n---", 1)[1] if text.startswith("---") else text
    block = None
    for no, line in enumerate(body.split("\n"), 1):
        s = line.strip()
        if s.startswith(":::"):
            block = None if block else (s[3:].split() or [""])[0]
            continue
        if s and block not in ("figure", "versus") and not s.startswith(("#", "|")):
            flat = re.sub(r"\$\$.+?\$\$|\$[^$]+\$|" + BT + "[^" + BT + "]+" + BT, "X", s)
            if re.search(r"[가-힣)][.?!]\s+\S", flat.lstrip("? ")):
                errs.append(f"line ~{no}: two sentences on one line; a sentence ends its line (one breath per line): {s[:50]}")
            if re.fullmatch(r"\$[^$]+\$[.,]?", s):
                errs.append(f"line ~{no}: a formula alone on a line is a display formula: write it as its own post '$$…$$': {s[:50]}")
        bare = re.sub(r"\$\$.+?\$\$|\$[^$]+\$|" + BT + "[^" + BT + "]+" + BT, "", line)
        if "**" in bare:
            errs.append(f"line ~{no}: '**' bold markup; bold exists only as a '[label]' line opening a post")
        if re.search(r"<[a-zA-Z/!]", bare):
            errs.append(f"line ~{no}: raw HTML; write the manuscript format only: {line.strip()[:50]}")
        if not line.startswith(("#", "|", ":::")) and _em_width(inline(line.strip())) > 95:
            warns.append(f"line ~{no}: a very long breath ({_em_width(inline(line.strip())):.0f} em); split the sentence: {line.strip()[:40]}")
    for pat, why in FORBIDDEN:
        for m in re.finditer(pat, body):
            ctx = body[max(0, m.start() - 20):m.end() + 20].replace("\n", " ")
            errs.append(f"forbidden '{m.group(0)}' ({why}): ...{ctx}...")
    return errs, warns


def _source_and_text(html: str, run: Path) -> tuple[str, str]:
    man = manifest(run)
    source = (run / "source" / man["file"]).read_text(encoding="utf-8")
    text = re.sub(r"<style.*?</style>|<script.*?</script>", " ", html, flags=re.S)
    return source, re.sub(r"<[^>]+>", " ", text)


def _spelling_count(words: str, source: str) -> int:
    """How often the source writes a term ('stage', '앞 stage / 뒤 stage'), as a whole word."""
    return sum(len(re.findall(r"(?i)(?<![A-Za-z])" + re.escape(w.strip()) + r"(?![A-Za-z])", source))
               for w in str(words).split("/") if w.strip())


def _calque_hits(found, en: str, text: str) -> list[str]:
    return [f"  {en} <- '{m.group(0)}': ...{text[max(0, m.start() - 25):m.end() + 25]}...".replace("\n", " ") for m in found]


def _default_matches(word: str, pat: str, en: str) -> bool:
    """Does an 'allow:' word name this default calque? By its English term ('stage') or by the Korean word
    the pattern matches, tried bare and in the contexts the stage patterns need ('3단 ', '한 단을 ')."""
    w = str(word).strip()
    if w.lower() in [x.strip().lower() for x in en.split("/")]:
        return True
    return any(re.search(pat, probe) for probe in (w, f" {w} ", f" {w}을 ", f"3{w} ", f"한 {w}을 "))


TERMS_HELP = ("doc/terms.yaml is a list of '- {term: <source spelling>, calque: <regex>}' (calque is a Python regular "
              "expression: '칩|칩렛', '다이(?![아어])'; escape . ( ) [ ] ? * + to match them literally) and "
              "'- {allow: <word or English term>, why: <reason>}' (switches off a default calque for this run)")


def load_terms(run: Path) -> tuple[list[dict], list[dict], list[str]]:
    """doc/terms.yaml: (calque entries, allow entries, errors)."""
    p = run / "doc" / "terms.yaml"
    if not p.exists():
        return [], [], []
    raw = load_yaml(p) or []
    if not isinstance(raw, list):
        return [], [], [f"terms.yaml: {TERMS_HELP}"]
    entries, allows, errs = [], [], []
    for e in raw:
        if not isinstance(e, dict):
            errs.append(f"terms.yaml: each entry is a mapping, got {str(e)[:40]}: {TERMS_HELP}")
        elif "allow" in e:
            if not str(e.get("allow") or "").strip() or not str(e.get("why") or "").strip():
                errs.append(f"terms.yaml: '{e}': an allow entry needs a word and a reason: - {{allow: 정규화, why: CV term}}")
                continue
            if not any(_default_matches(e["allow"], pat, en) for pat, en in SOURCE_TERM_CALQUES):
                errs.append(f"terms.yaml: allow '{e['allow']}' matches no default calque (give the Korean word the build "
                            "flags, or its English term)")
                continue
            allows.append(e)
        elif e.get("calque"):
            try:
                re.compile(str(e["calque"]))
            except re.error as x:
                errs.append(f"terms.yaml: calque '{e['calque']}' for '{e.get('term')}' is not a valid regular expression "
                            f"({x}); the calque value is a regex: {TERMS_HELP}")
                continue
            entries.append(e)
        elif not e.get("term"):
            errs.append(f"terms.yaml: '{e}': {TERMS_HELP}")
    return entries, allows, errs


def check_terms_run(html: str, run: Path) -> tuple[list[str], list[str]]:
    """SOURCE_TERM_CALQUES, except a Korean word the source itself uses at least once and at least as often as
    the English spelling (then the source spelling is that Korean word and the handout may use it too), and
    except the defaults that doc/terms.yaml switches off with 'allow:'."""
    source, text = _source_and_text(html, run)
    _, allows, _ = load_terms(run)
    hits, warns = [], []
    for pat, en in SOURCE_TERM_CALQUES:
        found = list(re.finditer(pat, text))
        if not found:
            continue
        off = next((x for x in allows if _default_matches(x["allow"], pat, en)), None)
        if off:
            warns.append(f"'{found[0].group(0)}' ({en}) is allowed by terms.yaml: {off['why']}")
            continue
        in_src, en_src = len(re.findall(pat, source)), _spelling_count(en, source)
        if in_src >= 1 and in_src >= en_src:
            warns.append(f"'{found[0].group(0)}' ({en}) is allowed: the source uses it {in_src} times ('{en}' {en_src})")
            continue
        hits += _calque_hits(found, en, text)
    errs = ["Korean calques of source terms (write the source spelling; a calque is allowed when the source uses it "
            "at least once and at least as often as the English term, or when doc/terms.yaml has "
            "'- {allow: <word>, why: <reason>}'):\n" + "\n".join(hits)] if hits else []
    return errs, warns


def check_terms_extra(html: str, run: Path) -> tuple[list[str], list[str]]:
    """doc/terms.yaml calques, with the same source-frequency rule as the defaults."""
    entries, _, errs = load_terms(run)
    if not entries and not errs:
        return [], []
    source, text = _source_and_text(html, run)
    hits, warns = [], []
    for e in entries:
        found = list(re.finditer(str(e["calque"]), text))
        if not found:
            continue
        term = str(e.get("term", "?"))
        in_src, en_src = len(re.findall(str(e["calque"]), source)), _spelling_count(term, source)
        if in_src >= 1 and in_src >= en_src:
            warns.append(f"'{found[0].group(0)}' ({term}, terms.yaml) is allowed: the source uses it {in_src} times ('{term}' {en_src})")
            continue
        hits += _calque_hits(found, term, text)
    if hits:
        errs.append("Korean calques from doc/terms.yaml (write the source spelling; the calque value is a regular "
                    "expression):\n" + "\n".join(hits))
    return errs, warns


def check_captions(doc: dict, figs: dict, man: dict, warns: list[str] | None = None) -> list[str]:
    """A figure caption's page ('L06 p.15 · …', '교안2 p.68 · …', '그림 7 · …') must be the page the
    source's own image description gives (sections.txt), not the number printed on the slide.
    With several decks, the front matter 'decks:' maps the caption's deck label to the deck the source
    names ('decks: {교안2: 2, 교안1: 1}' or '{교안2: [2, L08]}'), and the deck must match too."""
    pages, decks, seq = {}, {}, image_numbers(man)
    for s in man["sections"]:
        for im in s["images"]:
            p = source_page(im["caption"])
            if p is not None:
                pages.setdefault(im["file"], set()).add(p)
                d = source_deck(im["caption"])
                if d:
                    decks.setdefault(im["file"], set()).add(d)
    all_decks = sorted({d for v in decks.values() for d in v})
    mapping, errs = None, []
    raw = doc["meta"].get("decks")
    if raw is not None:
        if not isinstance(raw, dict) or not raw:
            errs.append("front matter decks: a mapping from the caption's deck label to the source's deck, "
                        "e.g. 'decks: {교안2: 2, 교안1: 1}' or 'decks: {L08: 8}'")
        else:
            mapping = {}
            for k, v in raw.items():
                key = deck_token(k) or str(k).strip()
                vals = v if isinstance(v, list) else [v]
                mapping[key] = set()
                for x in vals:
                    if isinstance(x, int):
                        mapping[key] |= {f"교안{x}", f"L{x:02d}"}
                    elif deck_token(x):
                        mapping[key].add(deck_token(x))
                    else:
                        errs.append(f"front matter decks: '{k}: {x}' is not a deck ('2', '2번 교안', 'L08', 'Lecture 08')")
    elif len(all_decks) > 1 and warns is not None:
        warns.append(f"the source names several decks ({', '.join(all_decks)}) and the front matter has no 'decks:' "
                     "mapping, so captions are checked by page number only (a 교안1/교안2 swap passes): add e.g. "
                     "'decks: {교안2: 2, 교안1: 1}' (caption label: source deck)")
    for a in doc["acts"]:
        for it in a["items"] + [x for s in a["sections"] for x in s["items"]]:
            f = figs.get(it.get("arg")) if it["type"] == "figure" else None
            if not f:
                continue
            cap = next((l.strip() for l in it["lines"] if l.strip() and not re.match(r"^\d+\s*\|", l.strip())), "")
            head = cap.split("·", 1)[0] if "·" in cap else ""
            n = re.search(r"그림\s*(\d+)", head)
            if n and int(n.group(1)) != seq.get(f["image"]):
                errs.append(f"figure {f['name']}: the caption says 그림 {n.group(1)}, sections.txt numbers {f['image']} as 그림 {seq.get(f['image'])}")
            if "판서" in head:
                continue  # a board photo: no slide page (its 그림 N is checked above)
            shown, first = set(), None
            for m in re.finditer(r"(?<![A-Za-z])p\.?\s?(\d+)(?:\s*[–-]\s*(\d+))?", head):
                first = first or m
                shown |= set(range(int(m.group(1)), int(m.group(2) or m.group(1)) + 1))
            src = pages.get(f["image"])
            if src and not shown and not n:
                errs.append(f"figure {f['name']}: the caption gives no page; the source gives {f['image']} as p.{min(src)} ('L06 p.{min(src)} · …')")
            elif src and shown and not (src & shown):
                errs.append(f"figure {f['name']}: the caption says p.{'/'.join(map(str, sorted(shown)))}, the source gives {f['image']} as p.{'/'.join(map(str, sorted(src)))} (use the source description's page, sections.txt)")
            if mapping is not None and first and decks.get(f["image"]):
                label = head[:first.start()].strip()
                key = deck_token(label) or label or None
                if key is None and len(all_decks) > 1:
                    errs.append(f"figure {f['name']}: the caption names no deck and the source has several ({', '.join(all_decks)}): write the deck label before the page ('교안2 p.13 · …')")
                elif key is not None and key not in mapping:
                    errs.append(f"figure {f['name']}: the caption's deck '{label}' is not in the front matter decks: ({', '.join(raw)})")
                elif key is not None and not (mapping[key] & decks[f["image"]]):
                    errs.append(f"figure {f['name']}: the caption says {label} (source deck {'/'.join(sorted(mapping[key]))} by decks:), "
                                f"the source gives {f['image']} as {'/'.join(sorted(decks[f['image']]))} p.{'/'.join(map(str, sorted(src or [])))}")
    return errs


# A guiding line that announces what comes next instead of where the answer points:
# '…를 본다', '…를 살펴본다', '…를 따라가 본다', '…를 세운다', '…로 넘어간다', '…는 따로 다룬다', '…를 정리한다'.
# '…면 SPICE로 넘어간다' (a condition, v10 4.3) states a step of the method, not the next section: not flagged.
TOC_LEAD_RE = re.compile(r"(?:(?:을|를|부터|차례로|하나씩|함께|먼저)\s?(?:살펴|알아|짚어|따라가\s?)?\s?본다"
                         r"|살펴\s?본다|따라가\s?본다|[을를]\s?세운다|(?:으로|로)\s?넘어간다|따로\s?다룬다"
                         r"|[을를]\s?(?:차례로\s?|하나씩\s?)?정리한다)\.?$")


def lead_warnings(doc: dict) -> list[str]:
    warns = []
    for a in doc["acts"]:
        pages = a["attrs"].get("pages", "")
        if len(pages) > 26:
            warns.append(f"act {a['num']}: pages=\"{pages}\" is long for the roadmap column; give the main range (it is a pointer, the sections carry exact pages)")
        for node in [a] + a["sections"]:
            for ln in (node["lead"] or {}).get("lines", []):
                if TOC_LEAD_RE.search(ln) and not (re.search(r"넘어간다\.?$", ln) and re.search(r"[가-힣]면[\s,]", ln)):
                    warns.append(f"{'act ' + node['num'] if node is a else 'section ' + node['num']}: a guiding line that announces a table of contents ('…를 본다', '…를 세운다', '…로 넘어간다'); say where the answer points instead: {ln[:50]}")
    return warns


def structure_gates(doc: dict, figs: dict, man: dict, text: str, warns: list[str] | None = None) -> list[str]:
    errs = []
    acts = doc["acts"]
    # A source without slides (no images) has no deck and no pages: deck, act pages, section pg and en are
    # optional there. A source with images keeps them required.
    slides = bool(man.get("images"))
    nums = [a["num"] for a in acts]
    if not nums or nums[0] != "00":
        errs.append("the first act must be '# 00 …' (the prologue)")
    if nums != [f"{k:02d}" for k in range(len(nums))]:
        errs.append(f"acts must be numbered 00, 01, 02, … in order (got {nums})")
    if len(acts) < 3:
        errs.append("a prologue and at least two acts")
    covered = set()
    for a in acts:
        where = f"act {a['num']}"
        if not a["lead"] or not a["lead"]["q"].endswith("?") or not a["lead"]["lines"]:
            errs.append(f"{where}: the lead is a '? question' line followed by at least one guiding line")
        if a["num"] == "00":
            if not any(it["type"] == "versus" for it in a["items"]):
                errs.append("prologue: needs a ':::versus' card pair (what the tool keeps vs what it drops)")
        else:
            for k in (("pages", "src", "summary") if slides else ("src", "summary")):
                if not a["attrs"].get(k):
                    errs.append(f"{where}: attribute {k}=\"…\" missing")
            if not a["sections"]:
                errs.append(f"{where}: no '## X.Y' sections")
        try:
            secs = parse_src_ranges(a["attrs"].get("src"))
        except ParseError as e:
            errs.append(f"{where}: {e}")
            secs = []
        bad = [n for n in secs if not 1 <= n <= len(man["sections"])]
        if bad:
            errs.append(f"{where}: src lists sections that do not exist: {bad}")
        covered |= set(secs)
        for k, s in enumerate(a["sections"], 1):
            sw = f"section {s['num']}"
            if a["num"] != "00" and s["num"] != f"{int(a['num'])}.{k}":
                errs.append(f"{sw}: expected number {int(a['num'])}.{k}")
            if not s["lead"] or not s["lead"]["q"].endswith("?") or not s["lead"]["lines"]:
                errs.append(f"{sw}: the lead is a '? question' line followed by at least one guiding line")
            for k2 in (("pg", "en") if slides else ()):
                if not s["attrs"].get(k2):
                    errs.append(f"{sw}: attribute {k2}=\"…\" missing")
            if not any(it["type"] in ("para", "formula") for it in s["items"]):
                errs.append(f"{sw}: no body posts")
    try:
        omitted = parse_src_ranges(doc["meta"].get("omit")) if doc["meta"].get("omit") else []
    except ParseError as e:
        errs.append(f"front matter omit: {e}")
        omitted = []
    both = sorted(set(omitted) & covered)
    if both:
        errs.append(f"front matter omit lists sections that an act's src also lists: {both}")
    covered |= set(omitted)
    missing = sorted(set(range(1, len(man["sections"]) + 1)) - covered)
    if missing:
        errs.append(f"source sections not covered by any act's src=\"…\": {missing} (every source section belongs to an act)")
    used = [it["arg"] for a in acts for it in a["items"] + [x for s in a["sections"] for x in s["items"]] if it["type"] == "figure"]
    for n in sorted(set(figs) - set(used)):
        errs.append(f"figure {n} is in figures.yaml but never placed")
    for n in sorted({u for u in used if used.count(u) > 1}):
        errs.append(f"figure {n} placed more than once")
    for it in [x for a in acts for x in a["items"] + [y for s in a["sections"] for y in s["items"]]]:
        if it["type"] in ("para", "note") and any(l.startswith("- ") for l in it["lines"]):
            first = next(l for l in it["lines"] if l.startswith("- "))
            errs.append(f"a '- ' list line in a post (lists exist only in versus cards): write each item as its own thread line or a table: {first[:50]}")
    for it in [x for a in acts for x in a["items"] + [y for s in a["sections"] for y in s["items"]]]:
        if it["type"] == "note" and not any(l.strip() for l in it["lines"]):
            errs.append(f"line ~{it.get('line', '?')}: an empty ':::note' block (write the note, or remove the block)")
    errs += check_captions(doc, figs, man, warns)
    if not doc["intro"]:
        errs.append("':::intro' (the cover paragraph) missing")
    for k in ("super", "headline", "title", "deck") if slides else ("super", "headline", "title"):
        if not doc["meta"].get(k):
            errs.append(f"front matter: {k} missing")
    return errs


def _body_lines(doc: dict):
    """(place, line) for every body text line of the manuscript: leads, act and section posts, formula and
    note text (not captions, figure notes, tables or display formulas). place is '1.2', '01' or '00'."""
    for a in doc["acts"]:
        for node, place in [(a, a["num"])] + [(s, s["num"]) for s in a["sections"]]:
            if node.get("lead"):
                for s in [node["lead"]["q"]] + node["lead"]["lines"]:
                    if s.strip():
                        yield place, s.strip()
            for it in node["items"]:
                if it["type"] in ("para", "formula", "note"):
                    for ln in it["lines"]:
                        s = ln.strip()
                        if not s or s.startswith(("|", "$$", "sum:")) or re.fullmatch(r"\[[^\]]+\]", s):
                            continue
                        yield place, s


CAUSE_RE = re.compile(r"그래서|때문|므로|라서|까닭|탓에|이유는|덕분에")
ANALOGY_RE = re.compile(r"비유|셈이다|처럼.*같[다은아]")


def write_causes(run: Path, doc: dict) -> dict:
    """work/causes.md: every body sentence that states a cause, then every analogy, each with an empty
    'source:' slot for the writer to fill with the source § it comes from (or to cut the sentence).
    Filled slots survive rebuilds."""
    p = run / "work" / "causes.md"
    keep = {}
    if p.exists():
        cur = None
        for ln in p.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^- \[[^\]]*\] (.+)$", ln)
            if m:
                cur = m.group(1).strip()
            elif cur and ln.strip().startswith("source:"):
                keep[cur] = ln.strip()[7:].strip()
                cur = None
    lines = list(_body_lines(doc))
    causes = [(place, s) for place, s in lines if CAUSE_RE.search(s)]
    analogies = [(place, s) for place, s in lines if ANALOGY_RE.search(s)]
    out = ["# 원인과 비유 문장", "",
           "빌드가 다시 쓴다. 문장마다 source: 뒤에 근거가 된 원문 절(예: §7)을 적는다. 원문에 근거가 없는 인과나 비유면 원고에서 그 문장을 지운다.",
           "비유는 원천과 뜻이 뒤집히지 않았는지(무엇이 무엇에 해당하는지) 다시 본다. 적어 둔 source:는 다음 빌드에도 남는다.", ""]
    filled = 0
    for title, rows in ((f"## 원인 ({len(causes)})", causes), (f"## 비유 ({len(analogies)})", analogies)):
        out += [title, ""]
        for place, s in rows:
            src = keep.get(s, "")
            filled += bool(src)
            out += [f"- [{place}] {s}", f"  source: {src}"]
        out.append("")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(out), encoding="utf-8")
    return {"count": len(causes), "analogies": len(analogies), "with_source": filled}


DEFINE_RE = re.compile(r"(?:이?라|이?라고)\s?(?:부른다|한다)(?=[.,]|$)")


def glossary_warnings(doc: dict) -> list[str]:
    hits = [place for place, s in _body_lines(doc) if DEFINE_RE.search(s)]
    if len(hits) > 8:
        where = ", ".join(f"{p} ×{hits.count(p)}" for p in dict.fromkeys(hits))
        return [f"{len(hits)} definitional sentences ('~라 부른다', '~라고 한다') read like a glossary (more than 8): "
                f"keep a name where it is used, not as a list of definitions ({where})"]
    return []


def opening_warnings(doc: dict) -> list[str]:
    warns = []
    for a in doc["acts"]:
        for s in a["sections"]:
            first = s["items"][0] if s["items"] else None
            if first and (first["type"] == "figure" or (first["type"] == "para" and all(l.startswith("|") for l in first["lines"]))):
                warns.append(f"section {s['num']}: opens with a {'figure' if first['type'] == 'figure' else 'table'}; "
                             "the first post restates the previous result and sets up the problem (STYLE.md), then the figure")
    return warns


# Near-duplicate sentences inside one act: the act lead, section leads, the first and last post of each
# section and figure notes often restate one another in the same words. A warning only.
NEAR_DUP_MIN_CHARS, NEAR_DUP_JACCARD = 15, 0.6
_JOSA = sorted(("은 는 이 가 을 를 의 에 에서 에게 에는 에서는 로 으로 로는 으로는 와 과 도 만 까지 부터 보다 처럼 마다 "
                "이다 이고 이며 이면 이라 이라는 라는 이나 나 란 이란 로서 로써 으로서 으로써 만큼 대로 밖에").split(),
               key=len, reverse=True)
_STOP = set("것 수 이 그 저 이때 그래서 즉 그러면 이제 또 다시 한다 있다 없다 된다 하는 있는 없는 되는 같은 같다 더 덜 "
            "다 때 곧 가장 이것 그것 여기서 따라서 하지만 그런데 그리고 다만 결국 바로 먼저 다음 두 한 세 각 모든 "
            "왜 무엇 어떻게 얼마나 하면 해야 할까 일까".split())


def _content_words(s: str) -> set:
    s = re.sub(r"\$\$[^$]*\$\$", " ", s)
    words = set()
    for m in re.finditer(r"\$([^$]+)\$|([가-힣]+)|([A-Za-z][A-Za-z0-9-]*)|(\d+(?:\.\d+)?)", s):
        if m.group(1):
            w = re.sub(r"\s+", "", m.group(1))
        elif m.group(2):
            w = m.group(2)
            for j in _JOSA:
                if w.endswith(j) and len(w) > len(j):
                    w = w[:-len(j)]
                    break
        else:
            w = (m.group(3) or m.group(4)).lower()
        if w and w not in _STOP:
            words.add(w)
    return words


def _act_sentences(a: dict):
    """(place, sentence) for the parts of an act that tend to repeat each other."""
    def sents(lines):
        prot, restore = _protect_math(" ".join(l.strip() for l in lines))
        for part in re.split(r"(?<=[.?!])\s+", prot):
            part = restore(part).strip()
            if len(re.sub(r"\$[^$]+\$", "X", part)) >= NEAR_DUP_MIN_CHARS:
                yield part
    def lead(node, place):
        if node.get("lead"):
            for s in sents([node["lead"]["q"]] + node["lead"]["lines"]):
                yield place, s
    def figure_notes(items, place):
        for it in items:
            if it["type"] == "figure":
                for ln in it["lines"]:
                    prot, restore = _protect_math(ln.strip())
                    m = re.match(r"^(\d+)\s*\|\s*(.+?)\s*\|\s*(.+)$", prot)
                    if m:
                        for s in sents([restore(m.group(3))]):
                            yield f"{place} figure {it['arg']} note {m.group(1)}", s
    def text_posts(items):
        return [it for it in items if it["type"] == "para" and not all(l.startswith("|") for l in it["lines"])
                and not is_display(it["lines"])]
    where = "00" if a["num"] == "00" else a["num"]
    yield from lead(a, f"act {where} lead")
    yield from figure_notes(a["items"], f"act {where}")
    for s in a["sections"]:
        yield from lead(s, f"{s['num']} lead")
        posts = text_posts(s["items"])
        if posts:
            body = [l for l in posts[0]["lines"] if not re.fullmatch(r"\[[^\]]+\]", l.strip())]
            for x in sents(body):
                yield f"{s['num']} first post", x
        if len(posts) > 1:
            body = [l for l in posts[-1]["lines"] if not re.fullmatch(r"\[[^\]]+\]", l.strip())]
            for x in sents(body):
                yield f"{s['num']} last post", x
        yield from figure_notes(s["items"], s["num"])


def near_duplicate_pairs(doc: dict) -> list[tuple]:
    pairs = []
    for a in doc["acts"]:
        rows = [(place, s, _content_words(s)) for place, s in _act_sentences(a)]
        for i, (p1, s1, w1) in enumerate(rows):
            for p2, s2, w2 in rows[i + 1:]:
                if p1 == p2 or len(w1) < 3 or len(w2) < 3 or (" note " in p1 and " note " in p2):
                    continue  # figure notes are parallel by design ('n+ … NMOS' / 'p+ … PMOS'): not compared with each other
                j = len(w1 & w2) / len(w1 | w2)
                if j >= NEAR_DUP_JACCARD:
                    pairs.append((round(j, 2), p1, s1, p2, s2))
    return pairs


def near_duplicate_warnings(doc: dict) -> list[str]:
    return [f"near-duplicate sentences ({j:.2f} of their content words shared) in {p1} and {p2}: "
            f"'{s1[:45]}' / '{s2[:45]}'; say it once, and let the other sentence carry the next step"
            for j, p1, s1, p2, s2 in near_duplicate_pairs(doc)]


def check_section_refs(doc: dict) -> list[str]:
    """'2.3절' must name an existing section; ranges are written '2.1–4.3절', not '2–4절'."""
    have = {s["num"] for a in doc["acts"] for s in a["sections"]}
    errs = []
    for place, s in _body_lines(doc):
        flat = re.sub(r"\$[^$]+\$", " ", s)
        for m in re.finditer(r"(?<![\d.])(\d+(?:\.\d+)?)\s*[–~-]\s*(\d+(?:\.\d+)?)\s?절", flat):
            a_, b_ = m.group(1), m.group(2)
            if "." not in a_ or "." not in b_:
                errs.append(f"{place}: '{m.group(0)}' names sections by bare numbers: write the range as section numbers ('2.1–4.3절')")
            else:
                for x in (a_, b_):
                    if x not in have:
                        errs.append(f"{place}: '{m.group(0)}' names section {x}, which does not exist")
        for m in re.finditer(r"(?<![\d.–~-])(\d+\.\d+)\s?절", flat):
            if m.group(1) not in have:
                errs.append(f"{place}: '{m.group(0)}' names section {m.group(1)}, which does not exist")
    return errs


LABELS_PER_SECTION_MAX = 4  # v10 1.1 carries 4 labels; golden must pass
LABEL_Q_RE = re.compile(r"^왜(?![가-힣])|\?$|(?:[가-힣]까|는가|[은인한던]가|(?<!하)(?<=[가-힣])나|[는을]지)$")


def label_gates(html: str) -> tuple[list[str], list[str]]:
    """Labels name a topic: at most 4 per section (3 or 4 warn), at most 1.5 per section on average over the
    document, and never a question ('[왜 …]', '[…할까]')."""
    body = html[html.index('<section class="prologue-sec'):html.index("</main>")]
    errs, warns = [], []
    labels = re.findall(r"<strong>\[([^\]]+)\]</strong>", body)
    for lab in labels:
        if LABEL_Q_RE.search(lab.strip()):
            errs.append(f"label '[{lab}]' is a question: labels name a topic, not a why-slot (the question lives in the lead)")
    blocks = re.split(r'(?=<div class="sec-block")', body)
    nsec = 0
    for blk in blocks[1:]:
        nsec += 1
        num = re.search(r'<span class="sec-num">([^<]+)</span>', blk)
        k = len(re.findall(r"<strong>\[", blk.split("<section", 1)[0]))
        name = num.group(1) if num else "?"
        if k > LABELS_PER_SECTION_MAX:
            errs.append(f"section {name}: {k} labels (at most {LABELS_PER_SECTION_MAX}; keep a label only where a new topic starts)")
        elif k >= 3:
            warns.append(f"section {name}: {k} labels; more than 2 in a section is rare (v10 has one section with 4)")
    if nsec and len(labels) > 1.5 * nsec:
        errs.append(f"{len(labels)} labels for {nsec} sections: at most 1.5 per section on average (v10: 13 for 13), and that is a ceiling, not a target; keep a label only where a new topic starts")
    return errs, warns


def build(run: Path) -> tuple[str | None, list[str], list[str], dict]:
    man = manifest(run)
    md = run / "doc" / "handout.md"
    if not md.exists():
        return None, [f"{md} missing"], [], {}
    text = md.read_text(encoding="utf-8")
    try:
        doc = parse_manuscript(text)
    except Exception as e:  # front matter, etc.
        return None, [f"manuscript: {e}"], [], {}
    errs = list(doc["errors"])
    lint_e, warns = manuscript_lint(text)
    errs += lint_e
    figs_list, ferrs = load_figures(run)
    errs += ferrs
    if not ferrs:
        warns += crop_edge_warnings(run, figs_list)
    figs = {f["name"]: f for f in figs_list}
    errs += structure_gates(doc, figs, man, text, warns)
    warns += lead_warnings(doc) + opening_warnings(doc) + glossary_warnings(doc) + near_duplicate_warnings(doc)
    errs += check_section_refs(doc)
    doc["causes"] = write_causes(run, doc)
    try:
        html = build_page(doc, figs, run, man)
    except ParseError as e:
        return None, errs + [str(e)], warns, doc
    if '<section class="prologue-sec' in html:
        html = bind_math_particles(thread_lines(html))
        for fn in (check_slop, check_bold_labels, check_source_subject):
            errs += collect(fn, html)
        le, lw = label_gates(html)
        errs += le
        warns += lw
        te, tw = check_terms_run(html, run)
        errs += te + check_korean_words(html, run)
        warns += tw
    te, tw = check_terms_extra(html, run)
    errs += te
    warns += tw
    errs += check_latex(html)
    out = run / "out"
    out.mkdir(parents=True, exist_ok=True)
    for attempt in range(6):  # Windows: a viewer or indexer can hold the file for a moment
        try:
            (out / "handout.src.html").write_text(html, encoding="utf-8")
            break
        except OSError:
            if attempt == 5:
                raise
            time.sleep(0.5)
    return html, errs, warns, doc


def cmd_build(a) -> None:
    run = run_dir(a.run)
    html, errs, warns, _ = build(run)
    for w in warns:
        print("warning:", w)
    if errs:
        print(f"BUILD: {len(errs)} problem(s)")
        for e in errs:
            print(" -", e)
        raise SystemExit(1)
    print(f"BUILD OK -> {run / 'out' / 'handout.src.html'} ({len(html) / 1024:.0f} KB)")


CALC_MIN_ASSERTS = 5
NO_NUMBERS_RE = re.compile(r"^\s*#\s*no worked numbers:(.*)$", re.M | re.I)


def run_numbers(run: Path, notes: list[str] | None = None) -> list[str]:
    """doc/calc.py asserts every number the handout computes. It runs isolated (python -I), so the
    standard library (fractions, math, …) is never shadowed by a file in doc/. At least 5 asserts; a lecture
    with no worked numbers says so in the first lines ('# no worked numbers: <reason>') and needs 1."""
    p = run / "doc" / "calc.py"
    if not p.exists():
        return ["doc/calc.py missing: assert every number the handout computes"]
    src = p.read_text(encoding="utf-8")
    n = len(re.findall(r"^\s*assert\b", src, re.M))
    need, errs = CALC_MIN_ASSERTS, []
    decl = NO_NUMBERS_RE.search("\n".join(src.splitlines()[:5]))
    if decl:
        reason = decl.group(1).strip()
        if not reason:
            errs.append("calc.py: '# no worked numbers:' needs its reason on the same line")
        else:
            need = 1
            if notes is not None:
                notes.append(f"calc.py declares no worked numbers ({n} asserts, 1 required): {reason}")
    r = subprocess.run([sys.executable, "-I", p.name], cwd=p.parent, capture_output=True, text=True, timeout=120)
    if r.returncode:
        errs.append("calc.py failed:\n" + (r.stdout + r.stderr)[-1500:])
    if n < need:
        errs.append(f"calc.py has {n} asserts (at least {need}); assert every number the handout computes"
                    + ("" if decl else " (a lecture with no worked numbers starts calc.py with "
                                       "'# no worked numbers: <reason>' and needs 1)"))
    return errs


# ================================================================ render

LEAK_TOKENS = ("$$", "\\frac", "\\text{", "\\implies", "\\qquad", "\\hat{", "\\cdot", "\\times", "\\ne ")
TYPESET_JS = """async () => {
    if (window.MathJax && MathJax.startup) { await MathJax.startup.promise; await MathJax.typesetPromise(); }
    if (document.fonts) { await document.fonts.ready; }
    await Promise.all([...document.images].map(img => img.complete ? null :
        new Promise(r => { img.onload = img.onerror = r; })));
}"""
FREEZE_JS = """() => {
    document.querySelectorAll('script').forEach(s => {
        const src = s.getAttribute('src') || '';
        if (/mathjax/i.test(src) || /window\\.MathJax\\s*=/.test(s.textContent)) s.remove();
    });
    return '<!DOCTYPE html>\\n' + document.documentElement.outerHTML;
}"""
WRAP_JS = r"""() => {
  const res = [];
  for (const p of document.querySelectorAll('#prologue p, section.act p')) {
    if (p.closest('ul.fig-notes') || p.closest('figure') || p.closest('.v-card')) continue;
    const groups = [[]];
    for (const n of p.childNodes) {
      if (n.nodeName === 'BR' && getComputedStyle(n).display === 'none') { groups[groups.length - 1].push(n); continue; }
      if (n.nodeName === 'BR' || (n.nodeType === 1 && n.classList.contains('q'))) { groups.push([]); continue; }
      groups[groups.length - 1].push(n);
    }
    for (const g of groups) {
      const nodes = g.filter(n => !(n.nodeType === 3 && !n.textContent.trim()));
      if (!nodes.length) continue;
      const r = document.createRange(); r.setStartBefore(nodes[0]); r.setEndAfter(nodes[nodes.length - 1]);
      const rects = [...r.getClientRects()].filter(x => x.width > 1 && x.height > 4).sort((a, b) => a.top - b.top);
      let lines = 0, bottom = -1e9;
      for (const x of rects) { if (x.top > bottom - 3) { lines++; bottom = x.bottom; } else bottom = Math.max(bottom, x.bottom); }
      if (lines > 1) res.push(r.toString().replace(/\s+/g, ' ').slice(0, 60));
    }
  }
  return res;
}"""


def near_empty_pages(pdf, max_chars: int = 200) -> list[dict]:
    """Pages (after the cover) with very little text and no image: usually the last 2–4 lines of an act
    pushed onto their own page, because the next act starts on a new page. A warning, not a gate."""
    out = []
    for i, pg in enumerate(pdf, 1):
        if i == 1:
            continue
        foot = pg.rect.height - 17 * 72 / 25.4  # the footer band (bottom margin)
        text = "".join(b[4] for b in pg.get_text("blocks") if b[1] < foot)
        chars = len(re.sub(r"\s", "", text))
        if chars < max_chars and not pg.get_image_info() and len(pg.get_drawings()) < 40:
            out.append({"page": i, "chars": chars})
    return out


def launch(p):
    try:
        return p.chromium.launch()
    except Exception:
        pass
    for root in (os.environ.get("LOCALAPPDATA", ""), os.path.expanduser("~/.cache")):
        for exe in sorted(glob.glob(os.path.join(root, "ms-playwright", "chromium-*", "chrome-*", "chrome*")), reverse=True):
            if os.path.basename(exe) in ("chrome", "chrome.exe"):
                return p.chromium.launch(executable_path=exe)
    return p.chromium.launch(channel="msedge")


def cmd_render(a) -> None:
    from playwright.sync_api import sync_playwright
    cmd_crop(a)  # render always renders the current figures.yaml
    cmd_sheet(a)  # ... keeps the crop sheets in step with it
    cmd_build(a)  # ... and the current manuscript
    run = run_dir(a.run)
    src = run / "out" / "handout.src.html"
    if not src.exists():
        raise SystemExit("out/handout.src.html missing: run build first")
    meta = parse_manuscript((run / "doc" / "handout.md").read_text(encoding="utf-8"))["meta"]
    footer = esc(str(meta.get("footer") or meta.get("title") or ""))
    out_html, out_pdf, pages = run / "out" / "handout.html", run / "out" / "handout.pdf", run / "out" / "pages"
    res = {"src_sha256": sha256(src), "errors": []}
    with sync_playwright() as p:
        browser = launch(p)
        page = browser.new_page(viewport={"width": 1280, "height": 1400})
        page.goto(src.as_uri(), wait_until="networkidle")
        page.evaluate(TYPESET_JS)
        res["formulas"] = page.locator("mjx-container").count()
        res["mjx_errors"] = page.locator("mjx-merror").count()
        text = page.evaluate("() => document.body.innerText")
        res["leaks"] = [t for t in LEAK_TOKENS if t in text]
        res["stray"] = re.findall(r"\$[^$\n]{1,80}\$", text)[:5]
        res["broken_images"] = page.evaluate("() => [...document.querySelectorAll('img[src]')].filter(i => !i.naturalWidth).length")
        ws = page.evaluate(WRAP_JS)
        out_html.write_text(page.evaluate(FREEZE_JS), encoding="utf-8")
        page.pdf(path=str(out_pdf), format="A4", print_background=True, display_header_footer=True,
                 header_template="<div></div>",
                 footer_template=('<div style="width:100%; text-align:center; font-family:monospace; font-size:8.5pt; '
                                  f'color:#7a818e; padding-bottom:4mm;">{footer} &nbsp;—&nbsp; '
                                  '<span class="pageNumber"></span> / <span class="totalPages"></span></div>'),
                 margin={"top": "14mm", "right": "15mm", "bottom": "17mm", "left": "15mm"})
        page.set_viewport_size({"width": 680, "height": 1400})
        page.emulate_media(media="print")
        wp = page.evaluate(WRAP_JS)
        browser.close()
    res["wraps_screen"], res["wraps_print"] = len(ws), len(wp)
    res["wrap_samples"] = (["screen: " + x for x in ws] + ["print: " + x for x in wp])[:12]
    import pymupdf
    pages.mkdir(parents=True, exist_ok=True)
    for old in pages.glob("p*.png"):
        old.unlink()
    pdf = pymupdf.open(out_pdf)
    for i, pg in enumerate(pdf, 1):
        pg.get_pixmap(dpi=110).save(pages / f"p{i:02d}.png")
    res["pages"] = pdf.page_count
    res["near_empty_pages"] = near_empty_pages(pdf)
    if res["mjx_errors"]:
        res["errors"].append(f"{res['mjx_errors']} MathJax errors")
    if res["leaks"] or res["stray"]:
        res["errors"].append(f"unrendered LaTeX in visible text: {res['leaks']} {res['stray']}")
    if res["broken_images"]:
        res["errors"].append(f"{res['broken_images']} images failed to load")
    if ws or wp:
        res["errors"].append(f"thread lines that the browser wraps again: screen {len(ws)}, print {len(wp)} "
                             "(split those sentences or break them at a comma): " + " | ".join(res["wrap_samples"][:6]))
    (run / "out" / "render.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"MathJax {res['formulas']} formulas, {res['mjx_errors']} errors; leaks {res['leaks']} {res['stray']}; "
          f"broken images {res['broken_images']}; wraps screen {len(ws)} print {len(wp)}; PDF {res['pages']} pages")
    for x in res["wrap_samples"]:
        print("  wrap:", x)
    for p in res["near_empty_pages"]:
        print(f"warning: PDF page {p['page']} is nearly empty ({p['chars']} characters, no figure): an act tail that spilled onto a new page")
    print(f"-> {out_html}, {out_pdf}, {pages}/pNN.png")
    if res["errors"]:
        raise SystemExit(1)


# ================================================================ metrics and check

CONNECTIVES = ("그래서", "그런데", "즉", "그러면", "이제", "반면", "따라서", "예를 들어", "이때", "여기서", "하지만",
               "다만", "이렇게", "이처럼", "먼저", "다음으로", "그러려면", "그렇다면", "결국", "또", "그리고", "왜냐하면", "그 결과")


def page_metrics(html: str) -> dict:
    main = html[html.index("<main"):html.index("</main>")]
    start = main.find('<section class="prologue-sec')
    body = main[start:] if start >= 0 else main

    def txt(h):
        h = re.sub(r"\$\$[\s\S]*?\$\$", " ", h)
        h = re.sub(r"\$[^$]+\$", "X", h)
        h = re.sub(r"<br[^>]*>", "\n", h)
        h = re.sub(r"<[^>]+>", "", h)
        return html_mod.unescape(h)

    prose = re.findall(r"<p>([\s\S]*?)</p>", body)
    sents = []
    for p in prose:
        t = re.sub(r"<strong>\[[^\]]*\]</strong>", "", p)
        t = re.sub(r"\s+", " ", txt(t)).strip()
        sents += [s.strip() for s in re.split(r"(?<=[.?!])\s+(?=\S)", t) if len(s.strip()) > 3]
    lens = [len(s) for s in sents] or [0]
    visible = txt(body)
    hangul = len(re.findall(r"[가-힣]", visible))
    latin = len(re.findall(r"[A-Za-z]", visible))
    return {
        "hangul_chars": hangul,
        "latin_share": round(latin / max(1, latin + hangul), 3),
        "acts": len(re.findall(r'<section class="act"', body)),
        "sections": len(re.findall(r'<div class="sec-block"', body)),
        "figures": len(re.findall(r'<figure class="fig"', body)),
        "anno_boxes": len(re.findall(r'class="abox', body)),
        "formula_cards": len(re.findall(r'class="formula-card"', body)),
        "tables": len(re.findall(r"<table", body)),
        "versus": len(re.findall(r'class="versus"', body)),
        "labels": len(re.findall(r"<strong>\[", body)),
        "lead_questions": len(re.findall(r'class="q"', body)),
        "posts": len(prose),
        "sentences": len(sents),
        "sentences_per_post": round(len(sents) / max(1, len(prose)), 2),
        "sentence_chars_mean": round(statistics.mean(lens), 1),
        "sentence_chars_p90": sorted(lens)[int(0.9 * (len(lens) - 1))],
        "connective_start_share": round(sum(s.startswith(CONNECTIVES) for s in sents) / max(1, len(sents)), 3),
        "negation_share": round(sum(bool(re.search(r"않는다|않다|아니다|없다", s)) for s in sents) / max(1, len(sents)), 3),
        "inline_math": (len(re.findall(r"<mjx-container(?![^>]*display=\"true\")", body)) if "<mjx-container" in body
                        else len(re.findall(r"(?<!\$)\$[^$]+\$(?!\$)", body))),
        "display_math": (len(re.findall(r"<mjx-container[^>]*display=\"true\"", body)) if "<mjx-container" in body
                         else len(re.findall(r"\$\$", body)) // 2),
    }


def cmd_metrics(a) -> None:
    p = Path(a.html)
    if p.is_dir():  # a run directory
        p = p / "out" / "handout.html"
    if not p.exists():
        raise SystemExit(f"{p} missing: give a built page or a run directory (render it first)")
    print(json.dumps(page_metrics(p.read_text(encoding="utf-8")), ensure_ascii=False, indent=1))


def cmd_check(a) -> None:
    run = run_dir(a.run)
    html, errs, warns, doc = build(run)
    num_notes: list[str] = []
    gates = {"build": errs, "numbers": run_numbers(run, num_notes)}
    rj = run / "out" / "render.json"
    if html is None:
        gates["render"] = ["no page built"]
    elif not rj.exists():
        gates["render"] = ["out/render.json missing: run render"]
    else:
        r = json.loads(rj.read_text(encoding="utf-8"))
        if r.get("src_sha256") != sha256(run / "out" / "handout.src.html"):
            gates["render"] = ["the page changed since the last render: run render again"]
        else:
            gates["render"] = r.get("errors", [])
    if html is not None and rj.exists():
        for p in json.loads(rj.read_text(encoding="utf-8")).get("near_empty_pages", []):
            warns.append(f"PDF page {p['page']} is nearly empty ({p['chars']} characters, no figure): "
                         "an act tail that spilled onto a new page; tighten the act's last section")
    ok = all(not v for v in gates.values())
    report = {"pass": ok, "gates": gates, "warnings": warns, "notes": num_notes,
              "metrics": page_metrics(html) if html else {}}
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


def cmd_publish(a) -> None:
    """Copy a passing run's HTML and PDF into the served folder and rewrite its index page."""
    import shutil
    run = run_dir(a.run)
    chk = run / "out" / "check.json"
    if not chk.exists() or not json.loads(chk.read_text(encoding="utf-8")).get("pass"):
        raise SystemExit("check has not passed for this run: run check first")
    rj = json.loads((run / "out" / "render.json").read_text(encoding="utf-8"))
    if rj.get("src_sha256") != sha256(run / "out" / "handout.src.html"):
        raise SystemExit("the page changed since the last render: render and check again")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", a.slug):
        raise SystemExit("slug: lowercase letters, digits and -")
    dest = Path(a.dest).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(run / "out" / "handout.html", dest / f"{a.slug}.html")
    shutil.copy2(run / "out" / "handout.pdf", dest / f"{a.slug}.pdf")
    rows = []
    for p in sorted(dest.glob("*.html")):
        if p.name == "index.html":
            continue
        m = re.search(r"<title>(.*?)</title>", p.read_text(encoding="utf-8", errors="ignore")[:4000], re.S)
        title = m.group(1).strip() if m else p.stem
        pdf = p.with_suffix(".pdf")
        rows.append(f'<li><a href="{p.name}">{title}</a>' + (f' · <a href="{pdf.name}">PDF</a>' if pdf.exists() else "") + "</li>")
    (dest / "index.html").write_text(
        '<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>핸드아웃</title><style>body{font-family:system-ui,sans-serif;max-width:720px;margin:48px auto;padding:0 20px;line-height:1.8}'
        'a{color:#444444}</style></head><body><h1>핸드아웃</h1><ul>' + "".join(rows) + "</ul></body></html>\n", encoding="utf-8")
    print(f"published {a.slug}.html, {a.slug}.pdf -> {dest} ({len(rows)} handouts in index.html)")


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] in ("help", "-h", "--help"):
        print(__doc__.strip())
        raise SystemExit(0)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("ingest"); p.add_argument("src"); p.add_argument("run"); p.set_defaults(func=cmd_ingest)
    for name, fn in (("grid", cmd_grid), ("crop", cmd_crop), ("sheet", cmd_sheet), ("build", cmd_build),
                     ("render", cmd_render), ("check", cmd_check)):
        p = sub.add_parser(name); p.add_argument("run"); p.set_defaults(func=fn)
    p = sub.add_parser("metrics"); p.add_argument("html"); p.set_defaults(func=cmd_metrics)
    p = sub.add_parser("publish"); p.add_argument("run"); p.add_argument("--slug", required=True)
    p.add_argument("--dest", default=str(HERE.parent / "publish")); p.set_defaults(func=cmd_publish)
    a = ap.parse_args()
    a.func(a)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
