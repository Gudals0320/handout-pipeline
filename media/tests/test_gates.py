"""Invariant tests for media/md.py gates (run: bash media/test.sh). No run folder, network or keys needed."""
import importlib.util
import re
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("md", HERE / "md.py")
md = importlib.util.module_from_spec(spec)
sys.modules["md"] = md
spec.loader.exec_module(md)


class NumbersKey(unittest.TestCase):
    def test_key_round_trips_when_cut_at_a_space(self):
        line = "a" * 59 + " and the rest of the sentence follows here"
        self.assertEqual(line.strip()[:60][-1], " ")
        key = md.number_key("1.2", "3,000", 41, "12:30", line)
        text = f"- [1.2] {key}\n  confirmed: recheck 12:30 hears three thousand\n"
        self.assertEqual(md.read_confirmed(text), {key: "recheck 12:30 hears three thousand"})

    def test_auto_findings_are_not_kept(self):
        key = md.number_key("2.1", "5", 9, "01:00", "five things")
        self.assertEqual(md.read_confirmed(f"- [2.1] {key}\n  confirmed: auto: captions\n"), {})


class ReviewAnswers(unittest.TestCase):
    def test_several_quotes_are_checked_one_by_one(self):
        self.assertEqual(md.review_quotes('"first part" / "second part"'), ["first part", "second part"])
        self.assertEqual(md.review_quotes("“one”"), ["one"])
        self.assertEqual(md.review_quotes("no quotes at all"), ["no quotes at all"])
        self.assertEqual(md.review_quotes('"first. / second."'), ["first.", "second."])


class MeasureConflicts(unittest.TestCase):
    def nouns(self, lines):
        return [n for n, _ in md.measure_conflicts(lines)]

    def test_one_event_two_values_warns(self):
        self.assertEqual(self.nouns(["그 지진은 규모 7.6이었다.", "다른 기록은 규모 7.5로 적는다."]), ["규모"])

    def test_named_scales_do_not_warn(self):
        self.assertEqual(self.nouns(["일본 기상청 규모 7.6, 모멘트 규모 7.5로 기록됐다."]), [])

    def test_different_events_do_not_warn(self):
        self.assertEqual(self.nouns(["1906년 지진은 규모 7.9로 기록된다.", "1960년 지진은 규모 9.5다."]), [])

    def test_a_value_repeated_without_its_year_keeps_it(self):
        self.assertEqual(self.nouns(["가장 큰 지진은 규모 9.5다.", "1906년 지진은 규모 7.9로 기록된다.", "1960년 지진은 규모 9.5다."]), [])

    def test_thresholds_do_not_warn(self):
        self.assertEqual(self.nouns(["규모 3.0 이상의 지진이 규모 4.0 이상보다 10배 많다.", "옛 지진은 규모 6.7이다."]), [])


class NoteSources(unittest.TestCase):
    def test_site_named_in_words(self):
        self.assertIn("wikipedia.org", md._src_keys("(영문 위키백과 Gutenberg–Richter law)"))
        self.assertIn("wikipedia.org", md._src_keys("(Wikipedia)"))

    def test_institution_release(self):
        self.assertIn("한빛연구원", md._src_keys("(한빛연구원 보도자료)"))

    def test_name_key_finds_its_notes_line(self):
        notes = [('- https://example.org/a "the value was 42" (Kim 외, Geology 46, 2018)', ["the value was 42"]),
                 ('- https://www.sciencedaily.com/x "shortened by 1.8 microseconds"', ["shortened by 1.8 microseconds"])]
        self.assertEqual(md.snippets_for(["Geology"], notes), ["the value was 42"])
        self.assertEqual(md.snippets_for(["ScienceDaily"], notes), ["shortened by 1.8 microseconds"])
        self.assertEqual(md.snippets_for(["Nature"], notes), [])


class TitleWords(unittest.TestCase):
    def test_surname_and_title_allowed_bare_title_banned(self):
        pat = next(p for p, _ in md.hd.FORBIDDEN if "교수는" in p)
        self.assertIsNone(re.search(pat, "박 교수는 이렇게 본다."))
        self.assertIsNotNone(re.search(pat, "교수는 이렇게 본다."))
        self.assertIsNotNone(re.search(pat, "교수님이 말했다."))


class Assign(unittest.TestCase):
    def run_dir(self, yaml_text, voice=None):
        d = Path(tempfile.mkdtemp())
        (d / "doc").mkdir()
        (d / "work").mkdir()
        (d / "doc" / "speakers.yaml").write_text(yaml_text, encoding="utf-8")
        if voice is not None:
            import json
            (d / "work" / "voice-out.json").write_text(json.dumps(voice), encoding="utf-8")
        return d

    man = {"sections": [{"n": i, "label": "S1" if i % 2 else "S2"} for i in range(1, 9)], "labels": {"S1": 1, "S2": 1}}
    people = """people:
  - {id: h, name: H, ko: 에이치, role: host, about: host, evidence: [x]}
  - {id: a, name: A, ko: 에이, role: guest, about: guest, evidence: [x]}
  - {id: b, name: B, ko: 비, role: guest, about: guest, evidence: [x]}
labels: {S1: h, S2: a}
"""

    def test_label_inside_a_range(self):
        sp, errs = md.load_speakers(self.run_dir(self.people + "assign:\n  - {label: S2, turns: '1-6', speaker: b, why: w}\n"), self.man)
        self.assertEqual(errs, [])
        self.assertEqual(sp["_assign"], {2: "b", 4: "b", 6: "b"})

    def test_named_turns_win_over_label_entries(self):
        y = self.people + "assign:\n  - {label: S2, speaker: b, why: w}\n  - {turns: '4', speaker: h, why: w}\n"
        sp, errs = md.load_speakers(self.run_dir(y), self.man)
        self.assertEqual(errs, [])
        self.assertEqual(sp["_assign"], {2: "b", 4: "h", 6: "b", 8: "b"})

    def test_voice_needs_seeds_and_a_clear_margin(self):
        y = self.people + "assign:\n  - {label: S2, speaker: voice, why: w}\n"
        sp, errs = md.load_speakers(self.run_dir(y, {"seeded": []}), self.man)
        self.assertTrue(errs)
        v = {"seeded": ["h", "a", "b"], "turns": [{"n": 2, "voice": "b", "margin": 0.2}, {"n": 4, "voice": "b", "margin": 0.01}]}
        sp, errs = md.load_speakers(self.run_dir(y, v), self.man)
        self.assertEqual(errs, [])
        self.assertEqual(sp["_assign"], {2: "b"})

    def test_two_named_entries_for_one_turn_fail(self):
        y = self.people + "assign:\n  - {turns: '3', speaker: b, why: w}\n  - {turns: '3', speaker: a, why: w}\n"
        sp, errs = md.load_speakers(self.run_dir(y), self.man)
        self.assertTrue(any("turn 3" in e for e in errs))


class KoreanMarkers(unittest.TestCase):
    """Korean ends a clause on its marker: the words it governs come before it (the claims check found 0 lines on
    three Korean runs while views became facts)."""

    def scoped(self, key, sent, common):
        m = md.speech_cue(key, sent, "ko").search(sent)
        return bool(m and md._scoped(sent, m, set(common)))

    def test_view_marker_governs_the_words_before_it(self):
        self.assertTrue(self.scoped("claim", "그 사이 생존율이 크게 올라간 것 같습니다.", ["생존율"]))

    def test_hearsay_markers(self):
        for s in ["보통 27%에서 30% 정도라고 얘기하시는 것 같고요.", "그런 이야기도 있습니다.", "다들 그렇다고들 하더라고요."]:
            self.assertTrue(md.speech_cue("hearsay", s, "ko").search(s), s)

    def test_view_and_example_markers(self):
        for key, s in [("claim", "의미가 있지 않나 생각을 하고요."), ("claim", "이게 원인이 아닌가."),
                       ("example", "예를 들면 옆 동네에서 공사를 해도 잡힙니다."), ("condition", "만약에 물을 300도까지 데운다 치면")]:
            self.assertTrue(md.speech_cue(key, s, "ko").search(s), (key, s))


class SelfCorrections(unittest.TestCase):
    def test_korean_and_english(self):
        self.assertIn(("원자", "원자핵"), md.self_corrections("원자의, 아니 원자핵의 1만분의 1이에요"))
        self.assertIn(("three", "four"), md.self_corrections("it took three, sorry, four years"))

    def test_plain_negation_is_not_a_correction(self):
        self.assertEqual(md.self_corrections("그게 아니라 다른 얘기예요"), [])


class Superlatives(unittest.TestCase):
    rows = md.table_rows('- https://example.org table: "Phase 1 70%" | "Phase 2 33%" | "Phase 3 25-30%"')

    def test_rows(self):
        self.assertEqual([r[0] for r in self.rows], ["Phase 1", "Phase 2", "Phase 3"])
        self.assertAlmostEqual(self.rows[2][1], 27.5)

    def test_superlative_against_every_row(self):
        self.assertEqual(md.superlative_conflict("2상의 통과율이 가장 낮다.", self.rows), "Phase 3 27.5")
        self.assertIsNone(md.superlative_conflict("1상의 통과율이 가장 높다.", self.rows))


class Review(unittest.TestCase):
    def test_restatement(self):
        self.assertTrue(md.restatement("왜 단백질은 복사할 수 없을까?", '"단백질은 복사할 수 없어서"'))
        self.assertFalse(md.restatement("왜 단백질은 복사할 수 없을까?",
                                        '"DNA는 짝 염기가 주형이 되어 중합효소가 베끼지만, 단백질의 아미노산 서열에는 그런 짝이 없다"'))

    def test_final_verdict_is_the_recheck(self):
        q = {"q": "왜?", "verdict": "missing", "quote": "", "recheck": 'mechanism "새 줄"'}
        self.assertEqual(md.review_final(q), ("mechanism", '"새 줄"'))


class FactCheck(unittest.TestCase):
    def test_parse(self):
        t = 'checker: subagent\n## 1.1\n- "물은 100도에서 끓는다."\n  kind: own\n  verdict: ok\n  source: 교과서\n'
        e = md.parse_factcheck(t)[md._fc_norm("물은 100도에서 끓는다.")]
        self.assertEqual((e["verdict"], e["source"]), ("ok", "교과서"))


if __name__ == "__main__":
    unittest.main()
