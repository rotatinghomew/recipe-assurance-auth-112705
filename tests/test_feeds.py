import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = {'identity': ('id', 'issuer', 'subject', 'person', 'organization', 'audience', 'starts', 'ends'), 'methods': ('id', 'issuer', 'raw_method', 'recognized_factor', 'expires_after', 'current_trust'), 'assertions': ('id', 'issuer', 'subject', 'audience', 'organization', 'auth_event', 'session', 'request', 'factors', 'issued_at'), 'recipes': ('id', 'verification_ref', 'organization', 'employee', 'created', 'purpose', 'deadline', 'collected_at'), 'corrections': ('id', 'method_ref', 'not_trusted_since', 'received', 'note'), 'assurance_policy': ('id', 'purpose', 'actual_factors', 'max_age', 'actor_match'), 'step_up': ('id', 'recipe', 'person', 'organization', 'audience', 'issuer', 'opened')}
RELATIONS = [('assertions', ('issuer', 'subject', 'organization'), 'identity', ('issuer', 'subject', 'organization')), ('step_up', ('recipe', 'person', 'organization'), 'recipes', ('id', 'employee', 'organization')), ('corrections', ('method_ref',), 'methods', ('id',))]


class FixtureContract(unittest.TestCase):
    """检查联调资料的字段和公开引用。"""

    def test_feed_shapes(self):
        for name, fields in SCHEMA.items():
            with self.subTest(feed=name):
                rows = json.loads((ROOT / "feeds" / (name + ".json")).read_text())
                self.assertTrue(rows)
                self.assertTrue(all(set(row) == set(fields) for row in rows))
                for row in rows:
                    for field in set(row) & {"occurred", "received", "trusted_time"}:
                        self.assertIs(type(row[field]), int)
                    if "occurred" in row and "received" in row:
                        self.assertLessEqual(row["occurred"], row["received"])

    def test_cross_source_references(self):
        feeds = {
            name: json.loads((ROOT / "feeds" / (name + ".json")).read_text())
            for name in SCHEMA
        }
        for source, fields, target, target_fields in RELATIONS:
            with self.subTest(source=source, target=target, link=fields):
                keys = {tuple(row[key] for key in target_fields) for row in feeds[target]}
                for row in feeds[source]:
                    ref = tuple(row[key] for key in fields)
                    if None not in ref:
                        self.assertIn(ref, keys)

    def test_reference_from_service_directory(self):
        catalog = json.loads((ROOT / "feeds" / "index.json").read_text())
        feed, ref = catalog["sample_ref"].split("/")
        self.assertEqual(set(SCHEMA), set(catalog["sources"]))
        rows = json.loads((ROOT / "feeds" / (feed + ".json")).read_text())
        self.assertEqual(sum(row.get("id", row.get("ref")) == ref for row in rows), 1)
