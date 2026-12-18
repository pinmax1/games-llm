"""Verify the published Beacon pilots offline, leaving the archives untouched."""
import csv
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from chronicle.evaluation import summarize


RESULTS = Path(__file__).resolve().parents[1] / "examples" / "beacon" / "results"
PILOTS = (RESULTS / "01_example", RESULTS / "02_clue")


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file, delimiter=";"))


class PilotTests(unittest.TestCase):
    def test_archived_inputs_match_raw(self):
        for pilot in PILOTS:
            with self.subTest(pilot=pilot.name):
                trials = rows(pilot / "metrics.csv")
                raw = {p.stem: json.loads(p.read_text(encoding="utf-8"))
                       for p in (pilot / "raw").glob("*.json")}
                self.assertEqual(len(raw), 10)
                self.assertCountEqual([row["id"] for row in trials], raw.keys())
                for row in trials:
                    record = raw[row["id"]]
                    attempts = record["attempts"]
                    expected = dict(seed=record["seed"], history=int(record["history"]),
                                    valid=int(bool(record["quest"])), calls=len(attempts),
                                    first_valid=int(not attempts[0]["error"]),
                                    error=attempts[-1]["error"] or "",
                                    seconds=round(sum(a["seconds"] for a in attempts), 3),
                                    input_tokens=sum(a["input_tokens"] for a in attempts),
                                    output_tokens=sum(a["output_tokens"] for a in attempts))
                    self.assertEqual(row, {"id": row["id"], **{k: str(v) for k, v in expected.items()}})

                reviews = rows(pilot / "blind.csv")
                self.assertCountEqual([r["id"] for r in reviews], [k for k, v in raw.items() if v["quest"]])
                for review in reviews:
                    quest = raw[review["id"]]["quest"]
                    event, = quest["events"]
                    self.assertEqual(review["title"], quest["title"])
                    self.assertEqual(review["goal"], quest["description"])
                    self.assertEqual(review["outcome"], event["description"])
                    self.assertEqual(json.loads(review["effects"]), event["relations"])
                    self.assertEqual(json.loads(review["new_entities"]), event["entities"])

    def test_reproduce_reports(self):
        for pilot in PILOTS:
            with self.subTest(pilot=pilot.name), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                for name in ("metrics.csv", "blind.csv"):
                    shutil.copyfile(pilot / name, work / name)
                summarize(work)
                for name in ("summary.json", "summary.md", "review_scores.csv"):
                    self.assertEqual((work / name).read_text(encoding="utf-8-sig"),
                                     (pilot / name).read_text(encoding="utf-8-sig"), name)
