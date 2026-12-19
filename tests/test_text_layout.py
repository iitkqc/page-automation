"""Offline checks for sentence hints and exact, renderable page slices."""

import unittest

from iitkqc.media.layout import graphemes, paginate, sentence_spans


class SentenceTests(unittest.TestCase):
    def test_preserves_quoted_endings_and_unpunctuated_paragraphs(self):
        parts = [
            "  “Sach mein?!”\t",
            "Haan...  ",
            "वह बोला, “कल।”\r\n",
            "बात खत्म।",
            "फिर नहीं॥\n\n",
            "One more thing\r\n",
            "Bas itna hi  ",
        ]
        self.assertEqual(sentence_spans("".join(parts)), parts)

    def test_keeps_abbreviations_decimals_and_links_in_context(self):
        parts = [
            "Dr. A. Kumar met Prof. Rao at 9.30 a.m. for chai. ",
            "B.Tech. ka CGPA 8.25 tha?! ",
            "See https://example.org/start?q=1. ",
            "Room No. 3 said no. ",
            "So did I. ",
            "Done.",
        ]
        self.assertEqual(sentence_spans("".join(parts)), parts)

    def test_trailing_reactions_stay_with_the_punchline(self):
        text = "Just one plate? The waiter ate it. 💀"
        self.assertEqual(sentence_spans(text), ["Just one plate? ", "The waiter ate it. 💀"])

    def test_blank_has_no_sentences_or_pages(self):
        for text in ("", "\t \r\n\u00a0"):
            self.assertEqual(sentence_spans(text), [])
            self.assertEqual(paginate(text, 1, self.fail), [])


class PaginationTests(unittest.TestCase):
    def test_prefers_sentences_then_words_then_token_fragments(self):
        pages = ["Kya?! ", "ab toh ", "abcdefgh", "ijk  "]
        self.assertEqual(paginate("".join(pages), 8, lambda _: True), pages)

    def test_renderer_only_sees_exact_nonblank_slices(self):
        text = "  bhai?! \n\n   गजब। " + ("W i\t" * 70) + "\r\n" + "W" * 61 + "   "
        measured = set()

        def fits(page):
            self.assertIn(page, text)
            self.assertTrue(page.strip())
            measured.add(page)
            return len(page.strip()) + 2 * page.count("W") <= 22

        pages = paginate(text, 18, fits)
        self.assertEqual("".join(pages), text)
        for page in pages:
            self.assertIn(page, measured)
            self.assertLessEqual(len(page.strip()), 18)
            self.assertTrue(fits(page))

    def test_large_margins_do_not_create_empty_pages(self):
        gap = "\r\n  " * 10_000
        pages = [gap + "a" + gap, "b" + gap]
        self.assertEqual(paginate("".join(pages), 1, lambda s: len(s.strip()) == 1), pages)

    def test_combining_marks_conjuncts_flags_and_joined_emoji(self):
        clusters = ["e\u0301", "क्षि", "👩🏽‍💻", "🇮🇳", "🇳🇵", "☕️"]
        text = "".join(clusters)
        self.assertEqual(list(graphemes(text)), clusters)
        self.assertEqual(paginate(text, 30, lambda s: len(list(graphemes(s))) <= 1), clusters)
        with self.assertRaises(ValueError):
            paginate("a👩🏽‍💻", 30, lambda s: len(s) <= 2)
        with self.assertRaises(ValueError):
            paginate("क्षि", 1, lambda _: True)
        with self.assertRaises(ValueError):
            paginate("hello", 0, lambda _: True)

    def test_long_unbroken_text_bounds_measurement_work(self):
        text = "!" * 40_000 + "tail"
        lengths = []

        def fits(page):
            lengths.append(len(page))
            return len(page) <= 101

        pages = paginate(text, len(text), fits)
        self.assertEqual("".join(pages), text)
        self.assertTrue(all(0 < len(page) <= 101 for page in pages))
        self.assertLess(len(lengths), 20 * len(pages))
        self.assertLess(sum(lengths), 30 * len(text))
