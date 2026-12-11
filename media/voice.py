"""Voice check of speaker turns (optional; run through 'md.sh voice', which installs the extra packages).

A pretrained speaker encoder (resemblyzer; its weights ship in the package, no key, runs on the CPU) embeds
each turn's audio. A speaker's reference voice is the mean of the turns the writer gave that speaker, leaving
the turn under test out. For each turn the nearest reference is reported, and for each turn start the voice
of the 2.5 s before and after it. A timeline gives every 0.5 s to the nearest reference voice, so the
caller can list where the voice changes.

  python voice.py <turns.json> <audio16k.wav> <out.json> [seeds.json]
seeds.json (optional): {"<who>": [[start, end], ...]}: hand-picked clean stretches of a person's own voice; that
person's reference is built from them instead of from the turns given to the person (which is circular when the
diarization merged two people).
turns.json: [{"n": 3, "start": 54.0, "end": 90.0, "who": "guest"}, ...]
"""
import json
import sys

import numpy as np
import soundfile as sf
from resemblyzer import VoiceEncoder

SR = 16000


def main() -> None:
    turns = json.load(open(sys.argv[1], encoding="utf-8"))
    wav, sr = sf.read(sys.argv[2], dtype="float32")
    if sr != SR:
        raise SystemExit(f"expected {SR} Hz mono audio, got {sr}")
    if wav.ndim > 1:
        wav = wav.mean(axis=1)
    enc = VoiceEncoder("cpu", verbose=False)

    def emb(a: float, b: float):
        seg = wav[int(max(0, a) * SR):int(b * SR)]
        if len(seg) < SR:  # under a second: no reliable voice
            return None
        e = enc.embed_utterance(seg)
        return e / np.linalg.norm(e)

    for t in turns:
        t["_e"] = emb(t["start"], min(t["end"], t["start"] + 60))
    who = sorted({t["who"] for t in turns if t["who"] not in ("?", "")})
    out = {"speakers": who, "turns": [], "starts": []}

    def ref(w, skip=None):
        es = [t["_e"] for t in turns if t["who"] == w and t["_e"] is not None and t["n"] != skip]
        if not es:
            return None
        m = np.mean(es, axis=0)
        return m / np.linalg.norm(m)

    seeds = json.load(open(sys.argv[4], encoding="utf-8")) if len(sys.argv) > 4 else {}
    seed_ref = {}
    for w, spans in seeds.items():
        es = [e for e in (emb(a, b) for a, b in spans) if e is not None]
        if es:
            m = np.mean(es, axis=0)
            seed_ref[w] = m / np.linalg.norm(m)
    who = sorted(set(who) | set(seed_ref))
    out["speakers"], out["seeded"] = who, sorted(seed_ref)
    refs = {w: seed_ref.get(w) if w in seed_ref else ref(w) for w in who}
    for t in turns:
        if t["_e"] is None:
            out["turns"].append({"n": t["n"], "who": t["who"], "voice": None})
            continue
        sims = {}
        for w in who:
            r = refs[w] if (w in seed_ref or w != t["who"]) else ref(w, skip=t["n"])
            if r is not None:
                sims[w] = float(t["_e"] @ r)
        if t["who"] in who and t["who"] not in sims:  # the speaker's only turn: nothing to compare it with
            sims = {}
        best = max(sims, key=sims.get) if sims else None
        top = sorted(sims.values(), reverse=True)
        out["turns"].append({"n": t["n"], "who": t["who"], "voice": best, "sims": sims,
                             "margin": (top[0] - top[1]) if len(top) > 1 else None})
    for k, t in enumerate(turns):
        if k == 0:
            continue
        before, after = emb(t["start"] - 2.5, t["start"]), emb(t["start"], t["start"] + 2.5)
        row = {"n": t["n"], "start": t["start"], "prev": turns[k - 1]["who"], "who": t["who"]}
        for side, e in (("before", before), ("after", after)):
            if e is not None:
                s = {w: float(e @ r) for w, r in refs.items() if r is not None}
                row[side] = max(s, key=s.get) if s else None
        out["starts"].append(row)
    # timeline: 1.6 s windows every 0.5 s, each given to the nearest reference voice
    _, parts, slices = enc.embed_utterance(wav, return_partials=True, rate=2)
    live = {w: r for w, r in refs.items() if r is not None}
    for p, sl in zip(parts, slices):
        s = {w: float(p @ r) for w, r in live.items()}
        if s:
            best = max(s, key=s.get)
            out.setdefault("timeline", []).append([round(sl.start / SR, 2), best, round(s[best] - min(s.values()), 3)])
    json.dump(out, open(sys.argv[3], "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
