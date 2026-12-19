import unittest

from iitkqc.editorial.topics import IITK_CONTENT_CATEGORIES, normalize_category


class TopicTests(unittest.TestCase):
    def test_canonical_labels_survive_a_round_trip(self):
        for topic in IITK_CONTENT_CATEGORIES:
            with self.subTest(topic=topic):
                self.assertEqual(normalize_category(topic), topic)

    def test_variant_labels_and_precedence(self):
        for label, expected in (
            ("HOSTEL_NOSTALGIA", "wing_nostalgia"),
            ("wing politics", "hall_politics"),
            ("Hall & mess", "hall_politics"),
            ("canteen", "mess_disaster"),
            ("placement stress", "placement_meltdown"),
            ("Midsem", "exam_endsem_panic"),
            ("Faculty", "prof_moment"),
            ("late submission", "lab_assignment_suffering"),
            ("unrequited love", "secret_crush"),
            ("Antaragni", "fest_energy"),
            ("intern offer", "cdc_intern_chaos"),
            ("Farewell", "convocation_feels"),
            ("campus legend", "campus_lore"),
            ("unclear", "campus_life"),
            (None, "campus_life"),
        ):
            with self.subTest(label=label):
                self.assertEqual(normalize_category(label), expected)
