import unittest

from app.recommendations import ordered, rank, words


class RuleTest(unittest.TestCase):
    def setUp(self):
        self.day = "2026-12-19"
        self.card = dict(id="A", starts_on="2026-12-20", ends_on=None, registration_until=None,
                         active=False, marked=False, tracks=["learning"], words=[])

    def test_only_exact_meaningful_tokens(self):
        self.assertEqual(words("Для 2026: ЁЛКА,ёлка — ДЕБАТОВ! and ＣＬＵＢ"), {"елка", "дебатов", "club"})
        self.assertFalse(words("и я в на что для THE 123 ..."))
        self.assertFalse(words("дебаты") & words("преддебаты дебатов"))

    def test_boundaries_inclusive_and_unknown(self):
        past = "2026-12-18"
        for fields, due in (
            ({"registration_until": past}, None),
            ({"registration_until": self.day}, self.day),
            ({"starts_on": past, "registration_until": self.day}, None),
            ({"starts_on": past, "ends_on": self.day}, self.day),
            ({"starts_on": None}, None),
            ({"starts_on": None, "registration_until": self.day}, self.day),
            ({"starts_on": self.day}, self.day),
            ({"active": True}, None), ({"marked": True}, None), ({"tracks": []}, None),
        ):
            with self.subTest(fields):
                key = rank(self.card | fields, self.day)
                self.assertEqual(key and key[1], due)

    def test_combined_then_track_then_word_then_date_and_id(self):
        rows = {"C": {}, "B": {}, "D": {"words": ["дебатов"]},
                "E": {"registration_until": self.day}, "A": {"tracks": [], "words": ["дебатов"]}}
        data = {key: self.card | fields | {"id": key} for key, fields in rows.items()}
        self.assertEqual(ordered({"candidates": data, "day": self.day}), list("DEBCA"))
