import unittest
from unittest.mock import patch

import mtg_art_picker_web as web


class StandaloneListTests(unittest.TestCase):
    def test_batch_preserves_names_quantities_and_sections_without_fetching(self):
        with patch.object(web, 'start_fetch_job', side_effect=AssertionError('No fetching')):
            decks = web.parse_print_lists({'decks': [
                {'title': 'First', 'deck_text': '\ufeff2 Forest\n3 Forest\nSideboard\n1 Negate'},
                {'title': 'Second', 'deck_text': '4 Island\nMaybeboard\n2 Dispel'},
            ]})
        self.assertEqual([d['title'] for d in decks], ['First', 'Second'])
        self.assertEqual(decks[0]['sections']['mainboard'], [{'name': 'Forest', 'quantity': 5}])
        self.assertEqual(decks[0]['sections']['sideboard'], [{'name': 'Negate', 'quantity': 1}])
        self.assertEqual(decks[1]['sections']['maybeboard'], [{'name': 'Dispel', 'quantity': 2}])

    def test_empty_deck_rejects_batch_with_named_error(self):
        with self.assertRaisesRegex(ValueError, 'Empty: paste'):
            web.parse_print_lists({'decks': [{'title': 'Empty', 'deck_text': ''}]})

    def test_pokemon_parser(self):
        decks = web.parse_print_lists({'game': 'pokemon', 'decks': [
            {'title': 'Pokemon', 'deck_text': '4 Pikachu'}]})
        self.assertEqual(decks[0]['sections']['mainboard'], [{'name': 'Pikachu', 'quantity': 4}])

    def test_pdf_batch_without_job_or_image_processing(self):
        with patch.object(web, 'build_print_image', side_effect=AssertionError('No images')):
            pdf, filename, cards, pages = web.create_print_pdf({
                'filename': 'deck-lists',
                'print_items': [{'kind': 'list', 'title': f'Deck {i}',
                                 'entries': [{'name': 'Forest', 'quantity': 20}]} for i in range(10)],
            })
        self.assertTrue(pdf.startswith(b'%PDF'))
        self.assertEqual((filename, cards, pages), ('deck-lists.pdf', 10, 2))

    def test_images_still_require_job(self):
        with self.assertRaisesRegex(ValueError, 'Fetch arts'):
            web.create_print_pdf({'print_items': [{'kind': 'image', 'preference_id': 'missing'}]})


if __name__ == '__main__':
    unittest.main()
