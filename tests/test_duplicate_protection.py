import unittest

from iitkqc.editorial.duplicates import content_key, near_duplicate
from iitkqc.editorial.safety import safety_issue

STORY = (
    "My wingmate left a blue mug beside the kettle before leaving for the final exam. "
    "I filled it with chai and carried both cups down to the cycle stand. We stood there "
    "comparing everything we had forgotten to study until we realized neither of us "
    "had remembered to bring a cycle."
)


class DuplicateProtectionTests(unittest.TestCase):
    def test_case_spacing_unicode_and_punctuation_copies_share_one_key(self):
        original = "Chai, Maggi and one missing cycle!"
        copies = (
            "CHAI — MAGGI AND ONE MISSING CYCLE?",
            "  Chai\nMaggi\tand one missing cycle  ",
            "Ｃｈａｉ, Maggi and one missing cycle!",
            "Chai, Maggi and one missing\u200b cycle!",
        )
        for text in copies:
            with self.subTest(text=text):
                self.assertEqual(content_key(original), content_key(text))
        self.assertNotEqual(content_key(original), content_key("I found my missing cycle."))
        self.assertEqual(content_key(" \n"), "")

    def test_removing_an_intraword_apostrophe_preserves_the_key(self):
        original = "I can't find my cycle, but at least my wing has a new mystery to solve tonight."
        for apostrophe in ("", "'", "\u2018", "\u2019", "\u02bc"):
            with self.subTest(apostrophe=apostrophe):
                self.assertEqual(
                    content_key(original), content_key(original.replace("'", apostrophe))
                )
        self.assertNotEqual(content_key("students' cycles"), content_key("studentscycles"))

    def test_near_copy_is_a_hold_but_a_shared_topic_is_not_a_copy(self):
        self.assertTrue(near_duplicate(STORY, STORY.replace("blue", "green")))
        self.assertFalse(
            near_duplicate(
                STORY,
                "I visited the cycle stand after my exam and found my wingmate waiting with chai. "
                "We had not spoken since a silly argument last month. That quiet cup was the first "
                "time either of us admitted how much we had missed our daily conversations.",
            )
        )
        self.assertFalse(near_duplicate("I miss my friends.", "I miss my friends!"))

    def test_explicit_identifiers_and_sign_in_requests_are_blocked_locally(self):
        for text in (
            "A student named Example Student sits at the front of DEMO101.",
            "Come to room 404 tonight.",
            "My roll number is 123456.",
            "Email student@example.invalid or tag @synthetic_student.",
        ):
            with self.subTest(text=text):
                self.assertEqual(safety_issue(text), "identifying_details")
        self.assertEqual(
            safety_issue("https://example.invalid just sign in with your institute mail."),
            "external_sign_in",
        )

    def test_harmless_context_does_not_trigger_identifier_shortcuts(self):
        for text in (
            "My roommate called me a genius after I forgot both our umbrellas.",
            "A guy called last night to remind me about the group presentation.",
            "We agreed to roll 20 dice, then spent the entire evening looking for them.",
            "I like a friend and have finally decided to tell them privately.",
            "I could not log in to https://example.invalid before the deadline.",
            "Our study group met near the library after dinner.",
            "Can someone tell me the name of the book we used last semester?",
            "My friend asked my name when we first met at the library.",
        ):
            with self.subTest(text=text):
                self.assertEqual(safety_issue(text), "")

    def test_public_requests_for_a_persons_name_are_excluded(self):
        for text in (
            "I saw a student at the lab. Can someone tell me her name?",
            "There are only six people in that section, so somebody can tell me your name.",
            "Please share his full name so I can find him.",
            "Koi uska naam bata do, I saw him near the library.",
        ):
            with self.subTest(text=text):
                self.assertEqual(safety_issue(text), "identity_seeking")
