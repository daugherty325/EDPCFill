import gc
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
import mtg_art_picker_web as web
import riftbound_cards as rift


def card(identifier, name="Ahri, Alluring", number="066"):
    return {"id": identifier, "name": name, "riftbound_id": f"OGN-{number}-298",
            "collector_number": 66, "set": {"set_id": "OGN", "label": "Origins"},
            "media": {"image_url": "https://example.com/card.webp", "artist": "Artist"}}


class RiftboundTests(unittest.TestCase):
    def tearDown(self):
        web.build_print_image.cache_clear()
        gc.collect()

    def test_deck_sections_and_printing_formats(self):
        entries = rift.parse_deck_list("\ufeffLegend (1)\n1 Ahri, Nine-Tailed Fox\n"
            "Main Deck: 3\n3 Ahri, Alluring (OGN) 066\nRunes (12)\n12 Mind Rune\n"
            "Battlefields: 1\n1 The Dreaming Tree OGN-267-298\nSideboard\n2 Defy OGN 067")
        self.assertEqual(len(entries), 5)
        self.assertEqual([e.quantity for e in entries], [1, 3, 12, 1, 2])
        self.assertEqual(entries[1].name, "Ahri, Alluring")
        self.assertEqual(entries[1].requested_collector_number, "066")
        self.assertEqual(entries[3].requested_collector_number, "267")
        self.assertEqual(entries[-1].section, "sideboard")
        self.assertEqual(entries[3].section, "mainboard")

    def test_pagination_cache_and_exact_names(self):
        with tempfile.TemporaryDirectory() as folder:
            client = rift.RiftboundClient(Path(folder))
            with patch.object(client, "_request_json", side_effect=[
                {"items": [card("one")], "total": 2},
                {"items": [card("two", number="066a")], "total": 2},
            ]) as request, patch.object(client, "_download_png") as download:
                options = client.fetch_options("Ahri Alluring", lambda _: None, defer_images=True)
                self.assertEqual(len(options), 2)
                self.assertEqual(request.call_args_list[1].args[1]["page"], "2")
                download.assert_not_called()
            self.assertEqual(options[0].cache_path.parent, Path(folder) / "riftbound" / "png")
            self.assertEqual(options[1].collector_number, "066a")
            entry = rift.parse_deck_list("1 Ahri, Alluring OGN 66a")[0]
            selected, missing = web.apply_default_selection(client.selection_entry(entry, options), options, {})
            self.assertEqual(selected, 1)
            self.assertFalse(missing)
            cached = rift.RiftboundClient(Path(folder))
            with patch.object(cached, "_request_json", side_effect=AssertionError("Network")):
                self.assertEqual(len(cached.fetch_options("Ahri, Alluring", lambda _: None, defer_images=True)), 2)
                with self.assertRaisesRegex(ValueError, "full card name"):
                    cached.fetch_options("Ahri", lambda _: None, defer_images=True)
                self.assertEqual(cached.fetch_options("Missing", lambda _: None, defer_images=True), [])
            del client, cached
            gc.collect()

    def test_refresh_failure_uses_complete_cached_catalog(self):
        with tempfile.TemporaryDirectory() as folder:
            client = rift.RiftboundClient(Path(folder))
            with patch.object(client, "_request_json", return_value={"items": [card("one")], "total": 1}):
                client.fetch_options("Ahri, Alluring", lambda _: None, defer_images=True)
            cached = rift.RiftboundClient(Path(folder))
            messages = []
            with patch.object(cached, "_request_json", side_effect=RuntimeError("offline")):
                self.assertEqual(len(cached.fetch_options("Ahri, Alluring", messages.append, force_refresh=True, defer_images=True)), 1)
            self.assertTrue(any("using cached" in m for m in messages))
            del client, cached
            gc.collect()

    def test_repeated_pages_are_not_cached(self):
        with tempfile.TemporaryDirectory() as folder:
            client = rift.RiftboundClient(Path(folder))
            with patch.object(client, "_request_json", return_value={"items": [card("one")], "total": 3}):
                with self.assertRaisesRegex(RuntimeError, "repeated"):
                    client.fetch_options("Ahri, Alluring", lambda _: None, defer_images=True)
            self.assertFalse((client.metadata_dir / "riftcodex-cards-v1.json").exists())
            del client
            gc.collect()

    def test_fetch_prepare_rotates_battlefield_and_generates_pdf(self):
        with tempfile.TemporaryDirectory() as folder:
            job_id = "riftbound-test"
            web.JOBS[job_id] = {"game": "riftbound", "cache_dir": folder, "log": []}
            try:
                with patch.object(rift.RiftboundClient, "_request_json", return_value={"items": [card("one")], "total": 1}), \
                     patch.object(web, "SELECT_FIRST_MODE", True), \
                     patch.object(web.core, "load_preferences", return_value={"riftbound:ahri alluring": "riftbound-one", "pokemon:ahri alluring": "wrong"}) as legacy_preferences:
                    web.run_fetch_job(job_id, rift.parse_deck_list("2 Ahri, Alluring"), {"cache_dir": folder},
                                      ordering={"game": "riftbound", "excluded_set_codes": ["ogn"], "hide_foil_only": True})
                legacy_preferences.assert_not_called()
                job = web.JOBS[job_id]
                self.assertEqual(job["state"], "done")
                self.assertEqual(len(job["slots"][0]["options"]), 1)
                self.assertFalse(job["slots"][0]["filters_bypassed"])
                self.assertFalse(job["slots"][0]["options"][0]["selected"])
                def download(_client, option, _callback):
                    Image.new("RGB", (880, 630), "blue").save(option.cache_path, "WEBP")
                    return True
                selected = {"job_id": job_id, "print_items": [{"preference_id": "riftbound-one"}] * 2}
                def upscale(cache, sources, **kwargs):
                    for source in sources:
                        output = cache.output_path(source)
                        output.parent.mkdir(parents=True, exist_ok=True)
                        with Image.open(source) as image:
                            image.resize((image.width * 2, image.height * 2)).save(output, lossless=True)
                        cache._record(source, output)

                with patch.object(web.core.ScryfallClient, "_download_png", download), patch.object(web.core.UpscaleCache, "ensure_batch", upscale):
                    result = web.prepare_selected(selected)
                self.assertEqual(result["prepared_count"], 1)
                with Image.open(job["image_paths"]["riftbound-one"]) as image:
                    self.assertEqual(image.size, (630, 880))
                    self.assertEqual(image.format, "PNG")
                pdf, _, cards, pages = web.create_print_pdf(dict(selected, bleed_mm=0, cut_lines=False))
                self.assertTrue(pdf.startswith(b"%PDF"))
                self.assertEqual((cards, pages), (2, 1))
            finally:
                web.JOBS.pop(job_id, None)
                web.build_print_image.cache_clear()
                gc.collect()

    def test_text_only_lists_accept_riftbound(self):
        decks = web.parse_print_lists({"game": "riftbound", "decks": [
            {"title": "Ahri", "deck_text": "Runes\n12 Mind Rune"}]})
        self.assertEqual(decks[0]["sections"]["mainboard"], [{"name": "Mind Rune", "quantity": 12}])


if __name__ == "__main__":
    unittest.main()
