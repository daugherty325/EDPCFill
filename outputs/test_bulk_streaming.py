import json
import gzip
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import mtg_art_picker as core


class BulkStreamingTests(unittest.TestCase):
    def test_bulk_update_accepts_current_compressed_jsonl_format(self):
        with tempfile.TemporaryDirectory() as directory:
            client = core.ScryfallClient(Path(directory))
            cards = [{"id": "new", "name": "Emeria Shepherd", "set": "fdc", "collector_number": "27"}]
            payload = gzip.compress((json.dumps(cards[0]) + "\n").encode())
            metadata = {"updated_at": "2026-10-07", "jsonl_download_uri": "https://data.scryfall.io/test.jsonl.gz"}
            with patch.object(client, "_request_json", return_value=metadata), patch.object(client, "_respect_rate_limit"), patch.object(core.urllib.request, "urlopen", return_value=io.BytesIO(payload)):
                client.prepare_bulk_cache(lambda _: None)
            self.assertEqual(json.loads((client.bulk_dir / core.BULK_DEFAULT_CARDS_NAME).read_text()), cards)
            with patch.object(client, "_refresh_bulk_file", side_effect=AssertionError("Repeated metadata check")):
                client.prepare_bulk_cache(lambda _: None)

    def test_new_bulk_printings_merge_with_old_and_api_only_card_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            client = core.ScryfallClient(Path(directory))
            old = {"id": "old", "name": "Emeria Shepherd", "set": "bfz"}
            new = {"id": "new", "name": "Emeria Shepherd", "set": "fdc"}
            api_only = {"id": "api", "name": "Emeria Shepherd", "set": "future"}
            client._printings_cache_path("Emeria Shepherd").write_text(json.dumps([old, api_only]))
            (client.bulk_dir / core.BULK_DEFAULT_CARDS_NAME).write_text(json.dumps([old, new]))
            cards, _ = client._get_cached_cards("Emeria Shepherd", lambda _: None)
            self.assertEqual({card["id"] for card in cards}, {"old", "new", "api"})

    def test_chunk_boundaries_faces_and_persistent_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            client = core.ScryfallClient(Path(directory))
            cards = [
                {"id": "other", "name": "Other", "padding": "x" * (1024 * 1024)},
                {"id": "target", "name": "Front // Back", "card_faces": [{"name": "Back"}]},
                {"id": "foreign", "name": "Other", "printed_name": "Back"},
            ]
            (client.bulk_dir / core.BULK_DEFAULT_CARDS_NAME).write_text(json.dumps(cards), encoding="utf-8")
            status = []
            with patch.object(core.json, "load", side_effect=AssertionError("Whole-file load")):
                result = client._cards_from_cached_bulk("Back", status.append)
            self.assertEqual([card["id"] for card in result], ["target", "foreign"])
            self.assertIsNone(client._bulk_cards)
            self.assertIsNone(client._bulk_index)
            self.assertTrue(status)
            fresh = core.ScryfallClient(Path(directory))
            with patch.object(fresh, "_iter_bulk_cards", side_effect=AssertionError("Rescan")):
                self.assertEqual(fresh._get_cached_cards("Back", lambda _: None)[0], result)
                self.assertEqual(len(fresh._cards_from_cached_bulk("Other", lambda _: None)), 2)
                self.assertEqual(fresh._cards_from_cached_bulk("Missing", lambda _: None), [])

    def test_index_rebuilds_when_bulk_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            client = core.ScryfallClient(Path(directory))
            bulk_path = client.bulk_dir / core.BULK_DEFAULT_CARDS_NAME
            bulk_path.write_text(json.dumps([{"id": "a", "name": "A"}]), encoding="utf-8")
            self.assertEqual(client._cards_from_cached_bulk("A", lambda _: None)[0]["id"], "a")
            bulk_path.write_text(json.dumps([{"id": "new-a", "name": "A"}]), encoding="utf-8")
            self.assertEqual(client._cards_from_cached_bulk("A", lambda _: None)[0]["id"], "new-a")

    def test_corrupt_index_is_rebuilt(self):
        with tempfile.TemporaryDirectory() as directory:
            client = core.ScryfallClient(Path(directory))
            (client.bulk_dir / core.BULK_DEFAULT_CARDS_NAME).write_text(json.dumps([{"id": "a", "name": "A"}]), encoding="utf-8")
            (client.bulk_dir / "default_cards_lookup.sqlite3").write_text("broken", encoding="utf-8")
            self.assertEqual(client._cards_from_cached_bulk("A", lambda _: None)[0]["id"], "a")

    def test_corrupt_bulk_does_not_cache_partial_matches(self):
        with tempfile.TemporaryDirectory() as directory:
            client = core.ScryfallClient(Path(directory))
            (client.bulk_dir / core.BULK_DEFAULT_CARDS_NAME).write_text('[{"id":"a","name":"A"},', encoding="utf-8")
            self.assertEqual(client._cards_from_cached_bulk("A", lambda _: None), [])
            self.assertFalse(client._bulk_matches)
            self.assertFalse((client.bulk_dir / "default_cards_lookup.sqlite3").exists())


if __name__ == "__main__":
    unittest.main()
