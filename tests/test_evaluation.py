"""Synthetic cases for paired reports. No inference and no network."""
import csv
import json
import tempfile
import unittest
from pathlib import Path

from chronicle.evaluation import CORE, REVIEW_FIELDS, summarize
from chronicle.store import Invalid


def trial(token, seed, history, valid=1, **extra):
    row = dict(id=token, seed=seed, history=history, valid=valid, first_valid=valid,
               calls=1, seconds=3, input_tokens=20, output_tokens=10, error="")
    row.update(extra)
    return row


def review(token, **extra):
    row = {key: 1 for key in CORE}
    row.update(extra)
    return dict(id=token, **row)


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)

    def write(self, name, rows, fields=None):
        with (self.path / name).open("w", encoding="utf-8-sig", newline="") as out:
            data = csv.DictWriter(out, fieldnames=fields or list(rows[0]), delimiter=";")
            data.writeheader()
            data.writerows(rows)

    def report(self, trials, reviews=None):
        self.write("metrics.csv", trials)
        if reviews is not None:
            self.write("blind.csv", reviews, ["id", *REVIEW_FIELDS])
        text = summarize(self.path)
        self.assertEqual(text, (self.path / "summary.md").read_text(encoding="utf-8"))
        with (self.path / "review_scores.csv").open(encoding="utf-8-sig", newline="") as inp:
            self.scores = {r["id"]: r for r in csv.DictReader(inp, delimiter=";")}
        return json.loads((self.path / "summary.json").read_text(encoding="utf-8"))

    def test_absent_reviews_and_no_valid_quests(self):
        report = self.report([trial("A", 0, 0), trial("B", 0, 1, 0)])
        self.assertEqual(self.scores["A"]["usable"], "")
        self.assertIsNone(report["without_history"]["rates"]["usable"]["rate"])
        self.assertEqual(report["with_history"]["rates"]["usable"]["rate"], 0)
        self.assertIsNone(report["with_history"]["rates"]["consistent_0_1"]["rate"])
        self.assertIsNone(report["with_history"]["coverage"]["rate"])
        self.assertIsNone(report["paired"]["rates"]["usable"]["delta_pp"])
        self.assertEqual(report["paired"]["rates"]["valid"]["delta_pp"], -100)

    def test_partial_review_is_not_rejection(self):
        group = self.report([trial("A", 1, 1), trial("B", 2, 1)],
                            [review("A", consistent_0_1=0), review("B", actionable_0_1="")])["with_history"]
        self.assertEqual(group["coverage"]["rate"], 0.5)
        self.assertEqual(group["rates"]["actionable_0_1"]["n"], 1)
        self.assertEqual(group["rates"]["consistent_0_1"]["rate"], 0.5)
        self.assertEqual(group["rates"]["uses_past_0_1"]["n"], 0)
        self.assertIsNone(group["rates"]["usable"]["rate"])

    def test_seeds_match_even_out_of_order_and_denominators_differ(self):
        report = self.report([trial("C", 2, 0, 0), trial("B", 1, 1, seconds=1),
                              trial("A", 1, 0), trial("D", 2, 1, seconds=8, calls=2, first_valid=0),
                              trial("E", 3, 0, 0)],
                             [review("D"), review("A", uses_past_0_1=0), review("B", uses_past_0_1=1)])
        self.assertEqual(report["paired"]["unpaired"], 1)
        self.assertEqual(report["without_history"]["rates"]["usable"]["rate"], 1/3)
        self.assertEqual(report["with_history"]["rates"]["usable"]["rate"], 1)
        self.assertEqual(report["with_history"]["median_seconds"], 4.5)
        self.assertEqual(report["with_history"]["calls"], 3)
        self.assertEqual(report["with_history"]["input_tokens"], 40)
        pairs = report["paired"]["rates"]
        self.assertEqual(pairs["valid"]["delta_pp"], 50)
        self.assertEqual(pairs["first_valid"]["delta_pp"], 0)
        self.assertEqual(pairs["usable"]["delta_pp"], 50)
        self.assertEqual(pairs["uses_past_0_1"]["n"], 1)
        self.assertEqual(pairs["uses_past_0_1"]["delta_pp"], 100)

    def test_independent_indices_and_zero_denominators(self):
        report = self.report([trial(k, i, 0) for i, k in enumerate("ABCD")], [
            review("A", active_npcs=3, goals=4, t1=2, t2=0, t3=0, mysteries=3,
                   immediacy=10, gravity=8, linkage=2, divergence=4, invented=1, reused=3),
            review("B", active_npcs=0, goals=0, t1=0, t2=0, t3=0, mysteries=0, invented=0, reused=0),
            review("C", active_npcs=6, goals=6, t1=9, t2=0, t3=0, mysteries=5, invented=0, reused=3),
            review("D", active_npcs=0, goals=0, t1=0, t2=1, t3=2, mysteries="", invented=2)])
        self.assertAlmostEqual(float(self.scores["A"]["lpi"]), 0.928)
        self.assertEqual(int(self.scores["A"]["pcv"]), 78)
        self.assertEqual(float(self.scores["B"]["lpi"]), 0.0)
        self.assertEqual(self.scores["B"]["ea"], "")
        self.assertAlmostEqual(float(self.scores["C"]["lpi"]), 0.97)
        self.assertEqual(self.scores["D"]["lpi"], "")
        indices = report["without_history"]["indices"]
        self.assertEqual(indices["ea"], {"mean": 0.125, "n": 2})
        self.assertEqual(indices["pcv"]["n"], 1)
        self.assertEqual(indices["lpi"]["n"], 3)

    def test_diversity_by_mode_and_missing(self):
        data = self.report([trial("A", 1, 0), trial("B", 2, 0), trial("C", 3, 0), trial("D", 1, 1)],
                           [review("A", npc_tags="iva|arden", hook_tags="tide"),
                            review("B", npc_tags="iva", hook_tags="ship"),
                            review("C", npc_tags="iva"), review("D", npc_tags="-", hook_tags="-")])
        self.assertEqual(data["without_history"]["diversity"], dict(mean=.75, n=2, pairs=1))
        self.assertIsNone(data["with_history"]["diversity"]["mean"])

    def test_bad_values_and_duplicate_records(self):
        row = trial("A", 1, 0)
        for field, value in [("t1", -1), ("immediacy", 0), ("linkage", 11), ("goals", 1.5),
                             ("follows_plot_0_1", 2)]:
            with self.subTest(field=field), self.assertRaises(Invalid):
                self.report([row], [review("A", **{field: value})])
        for trials, reviews in [([row, row], []), ([row, trial("B", 1, 0)], []),
                                ([row], [review("A"), review("A")]), ([row], [review("B")])]:
            with self.assertRaises(Invalid):
                self.report(trials, reviews)
