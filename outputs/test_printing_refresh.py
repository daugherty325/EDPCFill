import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import mtg_art_picker as core


class PrintingRefreshTests(unittest.TestCase):
    def setUp(self):
        upscaler = patch.object(core, 'UpscaleCache')
        upscaler.start()
        self.addCleanup(upscaler.stop)

    def test_search_includes_same_name_identities_variants_and_all_pages(self):
        with tempfile.TemporaryDirectory() as directory:
            client = core.ScryfallClient(Path(directory))
            with patch.object(client, '_request_json', side_effect=[
                {'data': [{'id': 'star-angel'}], 'has_more': True, 'next_page': 'https://api.scryfall.com/next'},
                {'data': [{'id': 'four-four-angel'}], 'has_more': False},
            ]) as request:
                cards = client._search_prints('star-oracle', card_name='Angel')
            query = parse_qs(urlparse(request.call_args_list[0].args[0]).query)
            self.assertEqual(query['q'], ['(oracleid:star-oracle or !"Angel")'])
            self.assertEqual(query['include_variations'], ['true'])
            self.assertEqual(query['include_extras'], ['true'])
            self.assertEqual([c['id'] for c in cards], ['star-angel', 'four-four-angel'])

    def test_refresh_ignores_narrow_legacy_cache_and_reuses_complete_name_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            client = core.ScryfallClient(Path(directory))
            exact = {'name': 'Angel', 'oracle_id': 'star-oracle'}
            (client.metadata_dir / 'named_angel.json').write_text(json.dumps(exact))
            cards = [dict(exact, id='star-angel'), {'id': 'old-angel', 'name': 'Angel', 'oracle_id': 'four-oracle'}]
            (client.metadata_dir / 'star-oracle.json').write_text(json.dumps(cards[:1]))
            self.assertEqual(client._recent_refresh('Angel'), ([], ''))
            with patch.object(client, '_search_prints', return_value=cards) as search:
                found, _ = client._get_prints_from_bulk_or_api('Angel', lambda _: None, force_refresh=True)
            search.assert_called_once_with('star-oracle', unittest.mock.ANY, card_name='Angel')
            self.assertEqual(found, cards)
            metadata = client._printings_cache_path('Angel')
            metadata.write_text(json.dumps(cards))
            # Avoid sub-second skew between the Windows filesystem and system clocks.
            with patch.object(core.time, 'time', return_value=metadata.stat().st_mtime + 1):
                self.assertEqual(client._recent_refresh('Angel')[0], cards)
            self.assertEqual(client._get_cached_cards('Angel', lambda _: None)[0], cards)

    def test_refresh_writes_complete_name_cache_not_shared_oracle_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            client = core.ScryfallClient(Path(directory))
            cards = [{'name': 'Angel', 'oracle_id': 'star'}, {'name': 'Angel', 'oracle_id': 'four'}]
            with patch.object(client, '_get_prints_from_bulk_or_api', return_value=(cards, 'star')), \
                 patch.object(client, '_options_from_cards', return_value=[]):
                client.fetch_options('Angel', lambda _: None, force_refresh=True, defer_images=True)
            self.assertEqual(json.loads(client._printings_cache_path('Angel').read_text()), cards)
            self.assertFalse((client.metadata_dir / 'star.json').exists())
