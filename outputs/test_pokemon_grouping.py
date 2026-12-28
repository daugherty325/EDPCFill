import gc
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import mtg_art_picker as core
import mtg_art_picker_web as web
from pokemon_cards import PokemonClient, parse_deck_list


def detail(number, damage=20, image=True):
    card = {"id": f"set1-{number}", "localId": str(number), "name": "Pikachu",
            "category": "Pokemon", "hp": 60, "types": ["Lightning"], "stage": "Basic", "retreat": 1,
            "attacks": [{"name": "Spark", "cost": ["Lightning"], "damage": damage}],
            "weaknesses": [{"type": "Fighting", "value": "×2"}]}
    if image:
        card["image"] = f"https://example.com/{number}"
    return card


class GameplayIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.client = PokemonClient(Path(self.temp.name))
        self.cards = [detail(1), detail(2), detail(3, 40), detail(4, image=False)]
        self.client._catalog = self.cards
        self.client._sets["set1"] = {"name": "Test", "abbreviation": {"official": "TST"}}

    def tearDown(self):
        gc.collect()
        self.temp.cleanup()

    def view(self, line):
        entry = parse_deck_list(line)[0]
        options = self.client.fetch_options(entry.name, lambda _: None, defer_images=True)
        with patch.object(self.client, "_metadata", side_effect=lambda key, endpoint, refresh=False:
                          next(c for c in self.cards if c["id"] == endpoint.split("/")[-1])):
            view = self.client.gameplay_view(entry, options, lambda _: None)
        selected, missing = web.apply_default_selection(self.client.selection_entry(entry, options), options, {})
        slot = core.CardSlot(entry, options, selected, missing)
        return web.slot_to_json(slot, "test", gameplay=view)

    def test_reference_filters_alternate_art_and_keeps_exact_selection(self):
        slot = self.view("2 Pikachu TST 2")
        self.assertEqual(sorted(group["count"] for group in slot["gameplay_groups"]), [1, 2])
        self.assertEqual(slot["options"][slot["current_index"]]["collector_number"], "2")
        self.assertEqual([o["collector_number"] for o in slot["options"]
                          if o["gameplay_id"] == slot["gameplay_group"]], ["1", "2"])

    def test_name_only_requires_version_before_selecting_art(self):
        slot = self.view("Pikachu")
        self.assertIsNone(slot["gameplay_group"])
        self.assertEqual(slot["current_index"], -1)

    def test_missing_reference_image_can_use_verified_reprints(self):
        slot = self.view("Pikachu (TST) 4")
        self.assertTrue(slot["requested_printing_missing"])
        self.assertTrue(slot["gameplay_group"])
        self.assertEqual(slot["options"][slot["current_index"]]["collector_number"], "1")

    def test_unknown_reference_does_not_fall_back_to_arbitrary_gameplay(self):
        slot = self.view("Pikachu (TST) 99")
        self.assertIsNone(slot["gameplay_group"])
        self.assertEqual(slot["current_index"], -1)
        self.assertIn("could not be identified", slot["gameplay_warning"])

    def test_failed_detail_stays_separate_and_can_still_be_chosen(self):
        self.client._details["set1-1"] = {}
        slot = self.view("Pikachu (TST) 1")
        self.assertEqual(slot["gameplay_group"], "unverified:pokemon-set1-1")
        self.assertEqual(len(slot["gameplay_groups"]), 3)
        self.assertEqual(slot["current_index"], 0)
        self.assertIn("incomplete", slot["gameplay_warning"])

    def test_repeat_card_lines_reuse_details(self):
        self.view("Pikachu (TST) 1")
        with patch.object(self.client, "_metadata", side_effect=AssertionError("should be cached")):
            entry = parse_deck_list("Pikachu (TST) 2")[0]
            options = self.client.fetch_options(entry.name, lambda _: None, defer_images=True)
            view = self.client.gameplay_view(entry, options, lambda _: None)
        self.assertEqual(len(view["gameplay_groups"]), 2)
