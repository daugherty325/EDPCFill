from __future__ import annotations

import gc
import base64
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import mtg_art_picker as core
import mtg_art_picker_web as web
import clean_nonpaper_scryfall_cache as cache_cleanup


class CustomArtLookupTests(unittest.TestCase):
    def test_annotated_dfc_export_loads_regular_and_custom_art_from_catalog(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            custom_dir = root / "custom_art" / "Birgi, God of Storytelling"
            custom_dir.mkdir(parents=True)
            (custom_dir / "Custom Birgi.png").touch()
            client = core.ScryfallClient(root / "cache")
            name = "Birgi, God of Storytelling // Harnfel, Horn of Bounty"
            card = {"id": "birgi", "oracle_id": "birgi-oracle", "name": name,
                    "set": "khm", "collector_number": "311", "layout": "modal_dfc",
                    "card_faces": [{"name": face, "image_uris": {"png": "https://example.com/" + key + ".png"}}
                                   for face, key in [("Birgi, God of Storytelling", "front"),
                                                     ("Harnfel, Horn of Bounty", "back")]]}
            (client.bulk_dir / core.BULK_DEFAULT_CARDS_NAME).write_text(json.dumps([card]), encoding="utf-8")
            for suffix in ("[Front]", "[Back]"):
                entry = core.parse_deck_line("1 " + name + " (KHM) 311 " + suffix)
                with patch.object(core, "DEFAULT_CUSTOM_ART_DIR", root / "custom_art"):
                    options = client.fetch_options(entry.name, lambda _: None, defer_images=True)
                slot = core.CardSlot(entry, options)
                serialized = web.slot_to_json(slot, "regression")
                self.assertEqual([option.set_code for option in options], ["khm", "khm", "CUSTOM"])
                self.assertEqual(len(serialized["options"]), 3)
                self.assertTrue(serialized["is_double_sided"])
                self.assertEqual(web.apply_default_selection(entry, options, {}), (0, False))

    def test_custom_art_keeps_regular_catalog_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            client = core.ScryfallClient(Path(directory))
            custom, regular = object(), object()
            with patch.object(client, "_custom_art_options", return_value=[custom]), \
                 patch.object(client, "_get_cached_cards", return_value=([{"id": "birgi"}], "oracle")) as cached, \
                 patch.object(client, "_options_from_cards", return_value=[regular]):
                options = client.fetch_options("Birgi, God of Storytelling", lambda _: None, defer_images=True)
            self.assertEqual(options, [regular, custom])
            self.assertTrue(cached.call_args.kwargs["use_bulk"])

    def test_custom_art_does_not_skip_uncached_regular_printings(self) -> None:
        for offline in (False, True):
            with self.subTest(offline=offline), tempfile.TemporaryDirectory() as directory:
                client = core.ScryfallClient(Path(directory))
                custom, regular = object(), object()
                with patch.object(client, "_custom_art_options", return_value=[custom]), \
                     patch.object(client, "_cached_options", return_value=[]), \
                     patch.object(client, "_get_prints_from_bulk_or_api", return_value=([{"id": "birgi"}], "oracle"),
                                  side_effect=RuntimeError("offline") if offline else None) as lookup, \
                     patch.object(client, "_options_from_cards", return_value=[regular]):
                    options = client.fetch_options("Birgi, God of Storytelling", lambda _: None, defer_images=True)
                lookup.assert_called_once()
                self.assertEqual(options, [custom] if offline else [regular, custom])


class DeckOrderTests(unittest.TestCase):
    def test_parsed_entries_preserve_the_exact_source_line(self) -> None:
        entry = core.parse_deck_line("  2x Missing Card (TST) 404  ")

        self.assertIsNotNone(entry)
        self.assertEqual(entry.source_line, "2x Missing Card (TST) 404")

    def test_moxfield_printing_suffixes_are_removed_before_card_lookup(self) -> None:
        cases = [
            ("1 Birds of Paradise (PM11) 165★", "Birds of Paradise", "pm11", "165"),
            ("1 City of Brass (8ED) 322★", "City of Brass", "8ed", "322"),
            ("1 Birgi, God of Storytelling // Harnfel, Horn of Bounty (KHM) 311 [Front]",
             "Birgi, God of Storytelling // Harnfel, Horn of Bounty", "khm", "311"),
            ("1 Birgi, God of Storytelling // Harnfel, Horn of Bounty (PRM) 88320 [Back]",
             "Birgi, God of Storytelling // Harnfel, Horn of Bounty", "prm", "88320"),
            ("1 Sink into Stupor // Soporific Springs (MH3) 241 [Back] *F*",
             "Sink into Stupor // Soporific Springs", "mh3", "241"),
            ("1 Sink into Stupor // Soporific Springs (MH3) 241 *F* [Front]",
             "Sink into Stupor // Soporific Springs", "mh3", "241"),
        ]
        for source, name, set_code, number in cases:
            with self.subTest(source=source):
                entry = core.parse_deck_line(source)
                self.assertEqual((entry.name, entry.requested_set_code, entry.requested_collector_number),
                                 (name, set_code, number))
                self.assertEqual(entry.source_line, source)

    def test_duplicate_lines_remain_separate_picker_slots(self) -> None:
        entries = core.parse_deck_list("1x Orim's Chant\n1x Orim's Chant")

        self.assertEqual([entry.name for entry in entries], ["Orim's Chant", "Orim's Chant"])
        self.assertEqual([entry.quantity for entry in entries], [1, 1])

    def test_deck_sections_are_preserved_without_treating_type_headings_as_boards(self) -> None:
        entries = core.parse_deck_list(
            "Creatures (2)\n2 Birds of Paradise\nSideboard:\nInstants\n3 Dispel\nMainboard\n1 Forest"
        )

        self.assertEqual(
            [(entry.name, entry.section) for entry in entries],
            [("Birds of Paradise", "mainboard"), ("Dispel", "sideboard"), ("Forest", "mainboard")],
        )

    def test_printable_sections_merge_duplicate_names_in_source_order(self) -> None:
        entries = core.parse_deck_list("2 Bolt\n1 Island\n3 Bolt\nSideboard\n2 Pyroblast")

        sections = web.deck_sections_to_json(entries)

        self.assertEqual(
            sections,
            {
                "mainboard": [{"name": "Bolt", "quantity": 5}, {"name": "Island", "quantity": 1}],
                "sideboard": [{"name": "Pyroblast", "quantity": 2}],
                "maybeboard": [],
            },
        )

    def test_interleaved_duplicates_keep_input_order(self) -> None:
        entries = core.parse_deck_list("1x Orim's Chant\n1x Mountain\n1x Orim's Chant")

        self.assertEqual([entry.name for entry in entries], ["Orim's Chant", "Mountain", "Orim's Chant"])

    def test_basic_land_names_cover_regular_snow_and_wastes(self) -> None:
        basics = ["Plains", "Island", "Swamp", "Mountain", "Forest", "Wastes", "Snow-Covered Island"]

        self.assertTrue(all(core.is_basic_land_name(name) for name in basics))
        self.assertFalse(core.is_basic_land_name("Dryad Arbor"))

    def test_excluding_basics_preserves_nonbasic_order_and_duplicates(self) -> None:
        entries = core.parse_deck_list("1x Orim's Chant\n4x Mountain\n1x Wastes\n1x Orim's Chant")

        filtered = core.exclude_basic_lands(entries)

        self.assertEqual([entry.name for entry in filtered], ["Orim's Chant", "Orim's Chant"])

    def test_print_images_follow_slot_order_and_quantity(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            paths = [Path(temp_dir, name) for name in ("chant-one.png", "mountain.png", "chant-two.png")]
            for path in paths:
                path.touch()
            job = {
                "image_paths": {"chant-one": str(paths[0]), "mountain": str(paths[1]), "chant-two": str(paths[2])},
                "print_image_paths": {"chant-one": str(paths[0]), "mountain": str(paths[1]), "chant-two": str(paths[2])},
            }
            payload = {
                "slots": [
                    {"quantity": 1, "current_index": 0, "options": [{"preference_id": "chant-one"}]},
                    {"quantity": 2, "current_index": 0, "options": [{"preference_id": "mountain"}]},
                    {"quantity": 1, "current_index": 0, "options": [{"preference_id": "chant-two"}]},
                ]
            }

            self.assertEqual(web.selected_image_paths(payload, job), [paths[0], paths[1], paths[1], paths[2]])


class DoubleSidedTests(unittest.TestCase):
    def test_highlight_setting_saves_and_is_returned_to_a_new_session(self):
        handler = object.__new__(web.Handler)
        handler.path = "/api/set-filters"
        saved = {}
        handler.read_json = lambda: {"highlight_double_sided": True, "excluded_set_codes": [], "hide_foil_only": False}
        handler.send_json = lambda data, *args: saved.update(data)
        with patch.object(core, "load_settings", return_value={}), patch.object(core, "save_settings") as write:
            handler.do_POST()
            settings = write.call_args.args[0]
        self.assertEqual(settings["highlight_double_sided"], "true")
        handler.path = "/api/settings"
        with patch.object(core, "load_settings", return_value=settings):
            handler.do_GET()
        self.assertTrue(saved["settings"]["highlight_double_sided"])
        self.assertNotIn("preference_profiles", saved["settings"])

    def test_physical_double_sided_cards_exclude_same_side_multiface_layouts(self):
        for layout in ("transform", "modal_dfc", "double_faced_token", "reversible_card", "meld"):
            with self.subTest(layout=layout):
                self.assertTrue(core.is_double_sided_card({"layout": layout}))
        for layout in ("normal", "split", "adventure", "flip"):
            with self.subTest(layout=layout):
                self.assertFalse(core.is_double_sided_card({"layout": layout, "card_faces": [{"name":"A"}, {"name":"B"}]}))

    def test_separate_face_images_are_recognized_and_round_trip_to_browser(self):
        card = {"id":"dfc", "oracle_id":"oracle", "name":"Front // Back", "set":"tst",
                "card_faces":[{"name":name, "image_uris":{"png":"https://images.example/"+name+".png"}} for name in ("Front", "Back")]}
        with tempfile.TemporaryDirectory() as directory:
            client = core.ScryfallClient(Path(directory))
            options = client._options_from_cards([card], "oracle", "Front", lambda _:None, download_missing=False, include_uncached=True)
            self.assertEqual(len(options), 2)
            self.assertTrue(all(option.is_double_sided for option in options))
            for option in options:
                restored = web.option_from_source(web.option_source_to_json(option))
                self.assertTrue(web.option_to_json(restored, "job")["is_double_sided"])
            slot = core.CardSlot(core.DeckEntry("Front", 1), [], is_double_sided=True)
            self.assertTrue(web.slot_to_json(slot, "job")["is_double_sided"])


class PreferenceProfileTests(unittest.TestCase):
    def test_legacy_preferences_migrate_to_default_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            preferences_path = Path(temp_dir) / "preferences.json"
            preferences_path.write_text(
                json.dumps({"lightning bolt": "legacy-print"}),
                encoding="utf-8",
            )
            with patch.object(core, "PREFERENCES_PATH", preferences_path):
                self.assertEqual(
                    core.load_preference_profiles(),
                    {"Default": {"lightning bolt": "legacy-print"}},
                )
                core.create_preference_profile("Premodern")
                core.save_preferences({"counterspell": "old-frame-print"}, "Premodern")

                self.assertEqual(
                    core.load_preferences("Default"),
                    {"lightning bolt": "legacy-print"},
                )
                self.assertEqual(
                    core.load_preferences("Premodern"),
                    {"counterspell": "old-frame-print"},
                )
                stored = json.loads(preferences_path.read_text(encoding="utf-8"))
                self.assertEqual(stored["version"], 2)

    def test_profiles_can_be_renamed_and_deleted_without_changing_other_profiles(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            preferences_path = Path(temp_dir) / "preferences.json"
            with patch.object(core, "PREFERENCES_PATH", preferences_path):
                core.save_preferences({"sol ring": "default-print"})
                core.create_preference_profile("Commander")
                core.save_preferences({"sol ring": "commander-print"}, "Commander")

                renamed = core.rename_preference_profile("Commander", "Borderless")
                fallback = core.delete_preference_profile("Default")

                self.assertEqual(renamed, "Borderless")
                self.assertEqual(fallback, "Borderless")
                self.assertEqual(core.preference_profile_names(), ["Borderless"])
                self.assertEqual(
                    core.load_preferences("Borderless"),
                    {"sol ring": "commander-print"},
                )

    def test_category_interface_uses_drag_and_drop_instead_of_arrow_buttons(self) -> None:
        self.assertIn('handle.addEventListener("dragstart"', web.JS)
        self.assertIn('row.addEventListener("drop"', web.JS)
        self.assertNotIn("move-up", web.JS)
        self.assertNotIn("move-down", web.JS)
        self.assertIn('<details class="preference-editor">', web.HTML)
        self.assertIn("<span>Priority order</span>", web.HTML)
        self.assertIn('<input id="useCategoryPriority" type="checkbox" />', web.HTML)
        self.assertIn("Filtering only — priority sorting off", web.JS)

    def test_set_filter_interface_includes_alpha_and_persists_codes(self) -> None:
        self.assertIn('<details class="preference-editor set-filter-editor">', web.HTML)
        self.assertIn("Limited Edition Alpha", web.JS)
        self.assertIn('api("/api/set-filters"', web.JS)
        self.assertIn("excluded_set_codes: state.excludedSetCodes", web.JS)
        self.assertIn('<input id="hideFoilOnly" type="checkbox" />', web.HTML)
        self.assertIn("hide_foil_only: els.hideFoilOnly.checked", web.JS)
        self.assertIn("No printings matched your filters, so all printings are shown", web.JS)

    def test_custom_art_buttons_follow_busy_state_after_card_grid_redraws(self) -> None:
        self.assertIn('addCustomArt.className = "custom-art-button"', web.JS)
        self.assertIn('els.grid.querySelectorAll(".custom-art-button, .add-card-entry")', web.JS)
        self.assertIn("control.disabled = busy", web.JS)


class SelectFirstTests(unittest.TestCase):
    def test_fetch_completion_log_lists_failed_source_lines_after_finished(self) -> None:
        failed_lines = ["2x Missing Card (TST) 404", "1x Another Missing Card"]

        log = web.fetch_completion_log(
            total_options=3,
            slots=[],
            total_entries=2,
            failed_lines=failed_lines,
        )

        self.assertEqual(
            log,
            [
                "Finished. Found 3 art option(s) across 0/2 card(s).",
                "Failed to find: 2x Missing Card (TST) 404; 1x Another Missing Card",
            ],
        )

    def test_completed_fetch_job_reports_empty_and_errored_deck_lines(self) -> None:
        class FakeUpscaler:
            @staticmethod
            def cached_path(path: Path) -> Path:
                return path

        class FakeClient:
            upscaler = FakeUpscaler()

            @staticmethod
            def fetch_options(card_name: str, _status_callback, **_kwargs) -> list[core.ArtOption]:
                if card_name == "Request Error":
                    raise RuntimeError("simulated failure")
                return []

        entries = core.parse_deck_list("2x No Results (TST) 404\n1x Request Error")
        job_id = "failed-lines-test"
        web.JOBS[job_id] = {"log": [], "state": "running"}
        try:
            with patch.object(web.core, "ScryfallClient", return_value=FakeClient()):
                web.run_fetch_job(job_id, entries, {"cache_dir": "."})
            job = web.JOBS[job_id]

            self.assertEqual(
                job["failed_lines"],
                ["2x No Results (TST) 404", "1x Request Error"],
            )
            self.assertEqual(
                job["log"][-2:],
                [
                    "Finished. Found 0 art option(s) across 0/2 card(s).",
                    "Failed to find: 2x No Results (TST) 404; 1x Request Error",
                ],
            )
        finally:
            web.JOBS.pop(job_id, None)

    def test_fetch_job_restores_all_printings_when_every_option_is_filtered(self) -> None:
        class FakeUpscaler:
            @staticmethod
            def cached_path(path: Path) -> Path:
                return path

        class FakeClient:
            upscaler = FakeUpscaler()

            @staticmethod
            def fetch_options(_card_name: str, _status_callback, **_kwargs) -> list[core.ArtOption]:
                common = dict(
                    oracle_id="oracle",
                    display_name="Example",
                    printed_name="Example",
                    set_name="Test",
                    collector_number="1",
                    released_at="1993-01-01",
                    artist="Artist",
                    png_url="https://cards.example/example.png",
                    cache_path=Path("example.png"),
                )
                return [
                    core.ArtOption(card_id="alpha", set_code="lea", **common),
                    core.ArtOption(card_id="beta", set_code="leb", **common),
                ]

        entries = core.parse_deck_list("Example")
        job_id = "filter-fallback-test"
        web.JOBS[job_id] = {"log": [], "state": "running"}
        try:
            with patch.object(web.core, "ScryfallClient", return_value=FakeClient()):
                web.run_fetch_job(
                    job_id,
                    entries,
                    {"cache_dir": "."},
                    ordering={"excluded_set_codes": ["lea", "leb"]},
                )
            job = web.JOBS[job_id]

            self.assertEqual(job["failed_lines"], [])
            self.assertEqual(len(job["slots"][0]["options"]), 2)
            self.assertTrue(job["slots"][0]["filters_bypassed"])
        finally:
            web.JOBS.pop(job_id, None)

    def test_cache_cleanup_keeps_non_paper_printings(self) -> None:
        self.assertTrue(
            cache_cleanup.is_allowed_scryfall_print(
                {"games": ["arena"], "lang": "en", "set": "ana", "set_name": "Arena"}
            )
        )

    def test_foreign_and_list_printings_have_independent_filters(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            client = core.ScryfallClient(Path(temp_dir))

            def card(card_id: str, *, lang: str = "en", set_code: str = "tst", set_name: str = "Test") -> dict:
                return {
                    "id": card_id,
                    "oracle_id": "oracle-id",
                    "name": "Example Card",
                    "set": set_code,
                    "set_name": set_name,
                    "collector_number": card_id,
                    "games": ["paper"],
                    "lang": lang,
                    "image_uris": {"png": f"https://cards.example/{card_id}.png"},
                }

            cards = [
                card("english"),
                card("japanese", lang="ja"),
                card("the-list", set_code="plst", set_name="The List"),
            ]
            visible = client._options_from_cards(
                cards,
                "oracle-id",
                "Example Card",
                lambda _message: None,
                download_missing=False,
                include_uncached=True,
            )
            foreign_filtered = client._options_from_cards(
                cards,
                "oracle-id",
                "Example Card",
                lambda _message: None,
                download_missing=False,
                hide_foreign=True,
                include_uncached=True,
            )
            list_filtered = client._options_from_cards(
                cards,
                "oracle-id",
                "Example Card",
                lambda _message: None,
                download_missing=False,
                hide_list=True,
                include_uncached=True,
            )
            both_filtered = client._options_from_cards(
                cards,
                "oracle-id",
                "Example Card",
                lambda _message: None,
                download_missing=False,
                hide_foreign=True,
                hide_list=True,
                include_uncached=True,
            )

            visible_ids = {option.card_id for option in visible}
            foreign_filtered_ids = {option.card_id for option in foreign_filtered}
            list_filtered_ids = {option.card_id for option in list_filtered}
            both_filtered_ids = {option.card_id for option in both_filtered}
            del client
            gc.collect()
            self.assertEqual(visible_ids, {"english", "japanese", "the-list"})
            self.assertEqual(foreign_filtered_ids, {"english", "the-list"})
            self.assertEqual(list_filtered_ids, {"english", "japanese"})
            self.assertEqual(both_filtered_ids, {"english"})

    def test_preference_categories_override_date_sort_and_disabled_categories_are_hidden(self) -> None:
        def option(card_id: str, released_at: str, *categories: str) -> core.ArtOption:
            return core.ArtOption(
                card_id=card_id,
                oracle_id="oracle",
                display_name=card_id,
                printed_name=card_id,
                set_code="tst",
                set_name="Test",
                collector_number=card_id,
                released_at=released_at,
                artist="Artist",
                png_url=f"https://cards.example/{card_id}.png",
                cache_path=Path(f"{card_id}.png"),
                preference_categories=categories,
            )

        options = [
            option("old-border-newer", "2000-01-01", "old_border"),
            option("borderless-newer", "2024-01-01", "borderless"),
            option("borderless-older", "2020-01-01", "borderless"),
            option("promo", "1999-01-01", "new_border", "promo"),
            option("new-border", "2005-01-01", "new_border"),
        ]
        preferences = [
            {"key": "borderless", "enabled": True},
            {"key": "old_border", "enabled": True},
            {"key": "new_border", "enabled": True},
            {"key": "promo", "enabled": False},
            {"key": "extended_art", "enabled": True},
            {"key": "foreign", "enabled": True},
            {"key": "the_list", "enabled": True},
        ]

        result = core.filter_and_sort_art_options(options, "oldest", preferences)

        self.assertEqual(
            [item.card_id for item in result],
            ["borderless-older", "borderless-newer", "old-border-newer", "new-border"],
        )

        without_priority = core.filter_and_sort_art_options(
            options,
            "oldest",
            preferences,
            use_category_priority=False,
        )
        self.assertEqual(
            [item.card_id for item in without_priority],
            ["old-border-newer", "new-border", "borderless-older", "borderless-newer"],
        )
        self.assertNotIn("promo", [item.card_id for item in without_priority])

    def test_requested_printing_bypasses_disabled_categories_only_for_exact_match(self) -> None:
        common = dict(oracle_id="oracle", display_name="Esper Sentinel",
                      printed_name="Esper Sentinel", set_name="Test", released_at="2021-06-18",
                      artist="Artist", png_url="", cache_path=Path("example.png"))
        options = [
            core.ArtOption(card_id="regular", set_code="mh2", collector_number="12", **common),
            core.ArtOption(card_id="requested", set_code="pmh2", collector_number="12s",
                           preference_categories=("promo", "new_border"), **common),
            core.ArtOption(card_id="other-promo", set_code="pmh2", collector_number="12p",
                           preference_categories=("promo",), **common),
        ]
        categories = [{"key": "promo", "enabled": False}, {"key": "new_border", "enabled": False}]
        for line, expected in [("Esper Sentinel", ["regular"]),
                               ("Esper Sentinel (PMH2) 12S", ["regular", "requested"]),
                               ("Esper Sentinel (PMH2) 99", ["regular"])]:
            with self.subTest(line=line):
                entry = core.parse_deck_line(line)
                visible, bypassed = core.filter_art_options_with_fallback(
                    options, preference_categories=categories, use_category_priority=False,
                    requested_set_code=entry.requested_set_code,
                    requested_collector_number=entry.requested_collector_number,
                )
                self.assertEqual([option.card_id for option in visible], expected)
                self.assertFalse(bypassed)
                selected, missing = web.apply_default_selection(entry, visible, {})
                if "requested" in expected:
                    self.assertEqual(visible[selected].card_id, "requested")
                    self.assertFalse(missing)

    def test_excluded_set_codes_are_normalized_and_filtered(self) -> None:
        def option(card_id: str, set_code: str) -> core.ArtOption:
            return core.ArtOption(
                card_id=card_id,
                oracle_id="oracle",
                display_name=card_id,
                printed_name=card_id,
                set_code=set_code,
                set_name=set_code.upper(),
                collector_number="1",
                released_at="1993-01-01",
                artist="Artist",
                png_url=f"https://cards.example/{card_id}.png",
                cache_path=Path(f"{card_id}.png"),
                preference_categories=("old_border",),
            )

        options = [option("alpha", "LEA"), option("beta", "leb")]

        self.assertEqual(core.normalize_excluded_set_codes('[" LEA ", "lea", "2XM"]'), ["lea", "2xm"])
        self.assertEqual(
            [item.card_id for item in core.filter_and_sort_art_options(options, excluded_set_codes=["lea"])],
            ["beta"],
        )

        partially_filtered, partial_fallback = core.filter_art_options_with_fallback(
            options,
            excluded_set_codes=["lea"],
            use_category_priority=False,
        )
        fully_filtered, full_fallback = core.filter_art_options_with_fallback(
            options,
            excluded_set_codes=["lea", "leb"],
            use_category_priority=False,
        )
        self.assertEqual([item.card_id for item in partially_filtered], ["beta"])
        self.assertFalse(partial_fallback)
        self.assertEqual([item.card_id for item in fully_filtered], ["alpha", "beta"])
        self.assertTrue(full_fallback)

    def test_foil_only_printings_are_detected_and_filterable(self) -> None:
        self.assertTrue(core.is_foil_only_print({"finishes": ["foil"]}))
        self.assertTrue(core.is_foil_only_print({"finishes": ["etched"]}))
        self.assertFalse(core.is_foil_only_print({"finishes": ["nonfoil", "foil"]}))
        self.assertFalse(core.is_foil_only_print({"nonfoil": True, "foil": True}))

        common = dict(
            oracle_id="oracle",
            display_name="Example",
            printed_name="Example",
            set_code="tst",
            set_name="Test",
            collector_number="1",
            released_at="2026-01-01",
            artist="Artist",
            png_url="https://cards.example/example.png",
            cache_path=Path("example.png"),
        )
        options = [
            core.ArtOption(card_id="foil", foil_only=True, **common),
            core.ArtOption(card_id="regular", foil_only=False, **common),
        ]

        self.assertEqual(
            [item.card_id for item in core.filter_and_sort_art_options(options, hide_foil_only=True)],
            ["regular"],
        )

    def test_scryfall_categories_distinguish_borders_and_cross_cutting_traits(self) -> None:
        for frame in ("1993", "1997", "2003", "2015"):
            self.assertEqual(
                core.art_preference_categories_for_card({"frame": frame, "border_color": "white", "lang": "en"}),
                ("white_border",),
            )
        saved = core.normalize_art_preference_categories([{"key": "white_border", "enabled": False}])
        self.assertEqual(saved[0], {"key": "white_border", "enabled": False})
        self.assertIn('white_border: "White border"', web.JS)
        self.assertEqual(
            core.art_preference_categories_for_card({"frame": "1997", "lang": "en"}),
            ("old_border",),
        )
        self.assertEqual(
            core.art_preference_categories_for_card(
                {
                    "frame": "2015",
                    "border_color": "borderless",
                    "lang": "ja",
                    "promo": True,
                    "set": "plst",
                    "set_name": "The List",
                }
            ),
            ("borderless", "foreign", "promo", "the_list"),
        )
        self.assertEqual(
            core.art_preference_categories_for_card(
                {"frame": "2015", "frame_effects": ["extendedart"], "lang": "en"}
            ),
            ("extended_art",),
        )
        self.assertEqual(
            core.art_preference_categories_for_card(
                {"frame": "2015", "games": ["arena"], "lang": "en"}
            ),
            ("non_paper", "new_border"),
        )
        self.assertEqual(
            core.art_preference_categories_for_card(
                {
                    "frame": "2015",
                    "games": ["paper"],
                    "lang": "en",
                    "set_type": "memorabilia",
                }
            ),
            ("memorabilia", "new_border"),
        )

    def test_memorabilia_printings_are_available_and_disableable_but_art_series_remains_hidden(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            client = core.ScryfallClient(Path(temp_dir))
            championship_card = {
                "id": "championship-card",
                "oracle_id": "oracle-id",
                "name": "Example Card",
                "set": "olgc",
                "set_name": "Legacy Championship",
                "set_type": "memorabilia",
                "collector_number": "2015",
                "released_at": "2015-08-22",
                "artist": "Test Artist",
                "games": ["paper"],
                "lang": "en",
                "layout": "normal",
                "type_line": "Land",
                "image_uris": {"png": "https://cards.example/championship-card.png"},
            }
            art_series_card = {
                **championship_card,
                "id": "art-series-card",
                "set": "aart",
                "set_name": "Example Art Series",
                "layout": "art_series",
                "type_line": "Card",
                "image_uris": {"png": "https://cards.example/art-series-card.png"},
            }

            options = client._options_from_cards(
                [championship_card, art_series_card],
                "oracle-id",
                "Example Card",
                lambda _message: None,
                download_missing=False,
                include_uncached=True,
            )

            self.assertEqual([option.card_id for option in options], ["championship-card"])
            self.assertIn("memorabilia", options[0].preference_categories)
            self.assertEqual(
                core.filter_and_sort_art_options(
                    options,
                    preference_categories=[{"key": "memorabilia", "enabled": False}],
                ),
                [],
            )
            del client
            gc.collect()

    def test_non_paper_printings_are_available_downloadable_and_disableable(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            client = core.ScryfallClient(Path(temp_dir))
            card = {
                "id": "arena-card",
                "oracle_id": "oracle-id",
                "name": "Example Card",
                "set": "ana",
                "set_name": "Arena",
                "collector_number": "1",
                "released_at": "2026-01-01",
                "artist": "Test Artist",
                "games": ["arena"],
                "lang": "en",
                "image_uris": {"png": "https://cards.example/arena-card.png"},
            }
            downloaded: list[str] = []

            with patch.object(
                client,
                "_download_png",
                side_effect=lambda option, _status: downloaded.append(option.card_id) or True,
            ), patch.object(client, "_upscale_sources"):
                options = client._options_from_cards(
                    [card],
                    "oracle-id",
                    "Example Card",
                    lambda _message: None,
                    download_missing=True,
                )

            self.assertEqual([option.card_id for option in options], ["arena-card"])
            self.assertEqual(downloaded, ["arena-card"])
            self.assertIn("non_paper", options[0].preference_categories)
            self.assertEqual(
                core.filter_and_sort_art_options(
                    options,
                    preference_categories=[{"key": "non_paper", "enabled": False}],
                ),
                [],
            )
            del client
            gc.collect()

    def test_custom_art_has_its_own_disableable_preference_category(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_dir = Path(temp_dir)
            (custom_dir / "Example Card.png").touch()

            options = core.custom_art_options("Example Card", custom_dir)
            filtered = core.filter_and_sort_art_options(
                options,
                preference_categories=[{"key": "custom_art", "enabled": False}],
            )

            self.assertEqual(len(options), 1)
            self.assertEqual(options[0].preference_categories, ("custom_art",))
            self.assertEqual(filtered, [])

    def test_custom_art_can_be_imported_for_a_fetched_card_in_the_app(self) -> None:
        from PIL import Image

        with tempfile.TemporaryDirectory() as temp_dir:
            custom_dir = Path(temp_dir) / "custom_art"
            image_bytes = io.BytesIO()
            Image.new("RGB", (900, 600), (25, 80, 140)).save(image_bytes, format="JPEG")
            job_id = "custom-art-import-test"
            web.JOBS[job_id] = {
                "state": "done",
                "slots": [{"name": "Example Card", "options": []}],
                "image_paths": {},
                "print_image_paths": {},
                "option_sources": {},
                "total_options": 0,
            }
            try:
                with patch.object(core, "DEFAULT_CUSTOM_ART_DIR", custom_dir):
                    result = web.import_custom_art({
                        "job_id": job_id,
                        "card_name": "Example Card",
                        "images": [{
                            "name": "alternate-art.jpg",
                            "data_url": "data:image/jpeg;base64," + base64.b64encode(image_bytes.getvalue()).decode("ascii"),
                        }],
                    })
                    persisted = core.custom_art_options("Example Card", custom_dir)

                self.assertEqual(len(result["options"]), 1)
                self.assertEqual(len(persisted), 1)
                self.assertEqual(persisted[0].cache_path.suffix.casefold(), ".png")
                preference_id = result["options"][0]["preference_id"]
                self.assertIn(preference_id, web.JOBS[job_id]["option_sources"])
                self.assertEqual(web.JOBS[job_id]["slots"][0]["options"][0]["preference_id"], preference_id)
                with Image.open(persisted[0].cache_path) as saved:
                    self.assertEqual(saved.format, "PNG")
            finally:
                web.JOBS.pop(job_id, None)

    def test_uncached_printing_is_available_without_downloading_it(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            client = core.ScryfallClient(Path(temp_dir))
            card = {
                "id": "card-id",
                "oracle_id": "oracle-id",
                "name": "Example Card",
                "set": "tst",
                "set_name": "Test Set",
                "collector_number": "42",
                "released_at": "2026-01-01",
                "artist": "Test Artist",
                "games": ["paper"],
                "lang": "en",
                "image_uris": {"png": "https://cards.example/example.png"},
            }

            options = client._options_from_cards(
                [card],
                "oracle-id",
                "Example Card",
                lambda _message: None,
                download_missing=False,
                include_uncached=True,
            )

            self.assertEqual(len(options), 1)
            self.assertEqual(options[0].png_url, "https://cards.example/example.png")
            self.assertFalse(options[0].cache_path.exists())
            serialized = web.option_to_json(options[0], "job-id")
            self.assertEqual(serialized["image_url"], "https://cards.example/example.png")
            del client
            gc.collect()

    def test_prepare_downloads_only_distinct_selected_arts(self) -> None:
        class FakeUpscaler:
            def __init__(self) -> None:
                self.received: list[Path] = []

            def ensure_batch(self, sources, status_callback=None, progress_callback=None):
                self.received = list(sources)
                if progress_callback:
                    progress_callback(len(sources), len(sources))
                return {source: source for source in sources}

            def cached_path(self, source):
                return source.with_suffix(".webp") if source in self.received else source

        class FakeClient:
            instance = None

            def __init__(self, _cache_dir) -> None:
                self.upscaler = FakeUpscaler()
                self.downloaded: list[str] = []
                FakeClient.instance = self

            def _download_png(self, option, _status_callback):
                self.downloaded.append(option.preference_id)
                option.cache_path.parent.mkdir(parents=True, exist_ok=True)
                option.cache_path.write_bytes(b"png")
                return True

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            selected_path = root / "png" / "selected.png"
            unselected_path = root / "png" / "unselected.png"
            job_id = "select-first-test"
            web.JOBS[job_id] = {
                "cache_dir": str(root),
                "image_paths": {},
                "print_image_paths": {},
                "option_sources": {
                    "selected": {
                        "card_id": "selected",
                        "display_name": "Selected",
                        "png_url": "https://cards.example/selected.png",
                        "cache_path": str(selected_path),
                    },
                    "unselected": {
                        "card_id": "unselected",
                        "display_name": "Unselected",
                        "png_url": "https://cards.example/unselected.png",
                        "cache_path": str(unselected_path),
                    },
                },
            }
            try:
                with patch.object(web.core, "ScryfallClient", FakeClient):
                    result = web.prepare_selected(
                        {
                            "job_id": job_id,
                            "print_items": [
                                {"preference_id": "selected"},
                                {"preference_id": "selected"},
                            ],
                        }
                    )
            finally:
                web.JOBS.pop(job_id, None)

            self.assertEqual(FakeClient.instance.downloaded, ["selected"])
            self.assertEqual(FakeClient.instance.upscaler.received, [selected_path])
            self.assertTrue(selected_path.exists())
            self.assertFalse(unselected_path.exists())
            self.assertEqual(result["prepared_count"], 1)

    def test_normal_cached_mode_still_hides_an_uncached_printing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            client = core.ScryfallClient(Path(temp_dir))
            card = {
                "id": "card-id",
                "oracle_id": "oracle-id",
                "name": "Example Card",
                "set": "tst",
                "set_name": "Test Set",
                "collector_number": "42",
                "games": ["paper"],
                "lang": "en",
                "image_uris": {"png": "https://cards.example/example.png"},
            }

            options = client._options_from_cards(
                [card],
                "oracle-id",
                "Example Card",
                lambda _message: None,
                download_missing=False,
            )

            self.assertEqual(options, [])
            del client
            gc.collect()

    def test_browsing_thumbnail_is_bounded_and_does_not_cache_full_size_preview(self) -> None:
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "large.png"
            Image.new("RGB", (1464, 2040), (35, 120, 200)).save(source)
            stamp = source.stat().st_mtime_ns
            with patch.object(web, "build_preview_image", side_effect=AssertionError("Full preview decoded")):
                data = web.build_thumbnail_image(str(source), stamp)
            with Image.open(io.BytesIO(data)) as thumbnail:
                self.assertEqual(thumbnail.size, (488, 680))
                self.assertEqual(thumbnail.getpixel((20, 20)), (35, 120, 200))
            with Image.open(source) as original:
                self.assertEqual(original.size, (1464, 2040))
            web.build_thumbnail_image.cache_clear()

    def test_preview_preserves_original_card_pixels(self) -> None:
        from io import BytesIO

        from PIL import Image

        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "card.png"
            card = Image.new("RGBA", (120, 1040), (80, 100, 120, 255))
            card.putpixel((0, 200), (24, 21, 16, 255))
            card.putpixel((60, 20), (29, 29, 29, 128))
            card.putpixel((60, 900), (24, 21, 16, 255))
            card.save(source)

            try:
                data = web.build_preview_image(str(source), source.stat().st_mtime_ns)
                preserved = Image.open(BytesIO(data)).convert("RGBA")
            finally:
                web.build_preview_image.cache_clear()

            self.assertEqual(data, source.read_bytes())
            self.assertEqual(preserved.getpixel((0, 200)), (24, 21, 16, 255))
            self.assertEqual(preserved.getpixel((60, 20)), (29, 29, 29, 128))
            self.assertEqual(preserved.getpixel((60, 900)), (24, 21, 16, 255))

    def test_preview_converts_non_png_images_without_changing_decoded_colors(self) -> None:
        from io import BytesIO

        from PIL import Image

        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "card.jpg"
            Image.new("RGB", (20, 30), (72, 108, 144)).save(
                source, format="JPEG", quality=100, subsampling=0
            )
            with Image.open(source) as opened:
                expected_pixel = opened.convert("RGB").getpixel((10, 15))

            try:
                data = web.build_preview_image(str(source), source.stat().st_mtime_ns)
                converted = Image.open(BytesIO(data)).convert("RGB")
            finally:
                web.build_preview_image.cache_clear()

            self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertEqual(converted.getpixel((10, 15)), expected_pixel)

    def test_local_preview_url_has_an_original_color_cache_buster(self) -> None:
        url = web.local_image_url("job id", "card/id")

        self.assertEqual(
            url,
            "/api/image?job=job%20id&id=card/id&v=validated-upscale-v5",
        )

    def test_print_preview_never_dims_card_images(self) -> None:
        self.assertNotIn(".print-card.refining { opacity:", web.CSS)

    def test_print_image_preserves_near_black_card_colors(self) -> None:
        from io import BytesIO

        from PIL import Image

        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "card.png"
            card = Image.new("RGBA", (630, 880), (80, 100, 120, 255))
            sample_points = ((315, 50), (10, 440), (315, 440), (315, 800))
            for point in sample_points:
                card.putpixel(point, (24, 21, 16, 255))
            card.save(source)

            try:
                data = web.build_print_image(
                    str(source), source.stat().st_mtime_ns, 63, 88, 1.5
                )
                printed = Image.open(BytesIO(data)).convert("RGB")
            finally:
                web.build_print_image.cache_clear()

            for x, y in sample_points:
                self.assertEqual(printed.getpixel((x + 15, y + 15)), (24, 21, 16))

    def test_custom_print_bleed_is_removed_for_preview_and_print(self) -> None:
        from PIL import Image

        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "custom.png"
            original = Image.new("RGB", (825, 1125), "black")
            # 750 x 1050 trim, including its own 15-pixel black card border.
            original.paste((150, 80, 60), (53, 53, 772, 1072))
            original.save(source)
            stamp = source.stat().st_mtime_ns
            preview = Image.open(io.BytesIO(web.build_preview_image(str(source), stamp, True)))
            self.assertEqual(preview.size, (749, 1049))
            self.assertEqual(preview.getpixel((0, 400)), (0, 0, 0))
            self.assertEqual(preview.getpixel((16, 400)), (150, 80, 60))
            printed = Image.open(io.BytesIO(web.build_print_image(
                str(source), stamp, 63.5, 88.9, 0, custom_art=True)))
            self.assertEqual(printed.getpixel((16, 400)), (150, 80, 60))
            unchanged = Image.open(io.BytesIO(web.build_preview_image(str(source), stamp)))
            self.assertEqual(unchanged.size, original.size)
            with Image.open(source) as saved:
                self.assertEqual(saved.size, original.size)

    def test_custom_bleed_detection_preserves_normal_borders_and_colored_edges(self) -> None:
        from PIL import Image

        for size, color in (((750, 1050), "black"), ((825, 1125), "red")):
            original = Image.new("RGB", size, color)
            self.assertIs(web.trim_custom_print_bleed(original), original)

    def test_pdf_applies_bleed_detection_only_to_custom_sources(self) -> None:
        from PIL import Image

        with tempfile.TemporaryDirectory() as temp_dir:
            sources = {}
            for image_id in ("custom__card", "local-upload", "scryfall-card"):
                source = Path(temp_dir) / f"{image_id}.png"
                Image.new("RGB", (275, 375), "black").save(source)
                sources[image_id] = str(source)
            job_id = "custom-bleed-pdf-test"
            web.JOBS[job_id] = {"image_paths": sources}
            try:
                with patch.object(web, "build_print_image", wraps=web.build_print_image) as prepare:
                    pdf, _, count, _ = web.create_print_pdf({
                        "job_id": job_id,
                        "print_items": [{"preference_id": key} for key in sources],
                    })
                self.assertTrue(pdf.startswith(b"%PDF"))
                self.assertEqual(count, 3)
                actual = {Path(call.args[0]).stem: call.kwargs["custom_art"]
                          for call in prepare.call_args_list}
                self.assertEqual(actual, {"custom__card": True, "local-upload": True,
                                          "scryfall-card": False})
            finally:
                web.JOBS.pop(job_id, None)
                web.build_print_image.cache_clear()

    def test_pdf_creation_reports_real_progress_through_finalization(self) -> None:
        from PIL import Image

        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "card.png"
            Image.new("RGB", (488, 680), (30, 60, 90)).save(source)
            job_id = "pdf-progress-test"
            web.JOBS[job_id] = {
                "image_paths": {"card": str(source)},
                "print_image_paths": {"card": str(source)},
            }
            updates = []
            try:
                pdf_data, filename, card_count, page_count = web.create_print_pdf(
                    {
                        "job_id": job_id,
                        "filename": "progress-test",
                        "print_items": [{"preference_id": "card"}],
                        "page_size": "letter",
                        "orientation": "portrait",
                        "card_width_mm": 63,
                        "card_height_mm": 88,
                        "bleed_mm": 0,
                        "cut_lines": False,
                    },
                    progress_callback=lambda percent, status: updates.append((percent, status)),
                )
            finally:
                web.JOBS.pop(job_id, None)
                web.build_print_image.cache_clear()

            self.assertTrue(pdf_data.startswith(b"%PDF"))
            self.assertEqual((filename, card_count, page_count), ("progress-test.pdf", 1, 1))
            self.assertTrue(any(percent >= 70 for percent, _status in updates))
            self.assertEqual(updates[-1][0], 99)

    def test_pdf_can_mix_image_and_generated_list_cards(self) -> None:
        from PIL import Image

        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "card.png"
            Image.new("RGB", (488, 680), (30, 60, 90)).save(source)
            job_id = "list-card-pdf-test"
            web.JOBS[job_id] = {
                "image_paths": {"card": str(source)},
                "print_image_paths": {"card": str(source)},
            }
            try:
                pdf_data, filename, card_count, page_count = web.create_print_pdf(
                    {
                        "job_id": job_id,
                        "filename": "deck-with-list",
                        "print_items": [
                            {"kind": "image", "preference_id": "card"},
                            {
                                "kind": "list",
                                "title": "Temur Deck",
                                "entries": [
                                    {"quantity": 4, "name": "Lightning Bolt"},
                                    {"quantity": 2, "name": "A Very Long Card Name That Must Wrap Cleanly"},
                                ],
                            },
                            *[
                                {"kind": "list", "title": title,
                                 "entries": [{"quantity": 20, "name": "Forest"}]}
                                for title in ("Deck B", "Deck C", "Deck D")
                            ],
                        ],
                        "card_width_mm": 63,
                        "card_height_mm": 88,
                        "bleed_mm": 1.5,
                        "cut_lines": True,
                    }
                )
            finally:
                web.JOBS.pop(job_id, None)
                web.build_print_image.cache_clear()

            self.assertTrue(pdf_data.startswith(b"%PDF"))
            self.assertEqual((filename, card_count, page_count), ("deck-with-list.pdf", 5, 1))

    def test_local_image_upload_is_fitted_into_a_print_card_box(self) -> None:
        from PIL import Image

        source_bytes = io.BytesIO()
        Image.new("RGB", (1200, 400), (90, 30, 120)).save(source_bytes, format="PNG")
        result = web.add_print_images({
            "images": [{
                "name": "wide artwork.png",
                "data_url": "data:image/png;base64," + base64.b64encode(source_bytes.getvalue()).decode("ascii"),
            }],
        })
        job_id = result["job_id"]
        image_id = result["images"][0]["preference_id"]
        source = Path(web.JOBS[job_id]["print_image_paths"][image_id])
        try:
            fitted = web.build_print_image(str(source), source.stat().st_mtime_ns, 63, 88, 0)
            with Image.open(io.BytesIO(fitted)) as image:
                self.assertAlmostEqual(image.width / image.height, 63 / 88, places=2)
            pdf_data, _filename, card_count, page_count = web.create_print_pdf({
                "job_id": job_id,
                "print_items": [{"kind": "image", "preference_id": image_id}],
                "card_width_mm": 63,
                "card_height_mm": 88,
                "bleed_mm": 0,
                "cut_lines": False,
            })
            self.assertTrue(pdf_data.startswith(b"%PDF"))
            self.assertEqual((card_count, page_count), (1, 1))
        finally:
            web.JOBS.pop(job_id, None)
            shutil.rmtree(source.parent, ignore_errors=True)
            web.build_print_image.cache_clear()

    def test_list_layout_maximizes_text_and_uses_two_columns_only_when_needed(self) -> None:
        from reportlab.lib.units import mm

        content_width = 55 * mm
        content_height = 71 * mm
        short = web.fit_pdf_list_layout(
            [{"quantity": 1, "name": "Arcane Signet"}, {"quantity": 1, "name": "Sol Ring"}],
            content_width,
            content_height,
        )
        dense = web.fit_pdf_list_layout(
            [{"quantity": 1, "name": f"Card {index}"} for index in range(30)],
            content_width,
            content_height,
        )

        self.assertEqual(short["columns"], 1)
        self.assertEqual(short["font_size"], 18.0)
        self.assertEqual(dense["columns"], 2)
        self.assertGreaterEqual(dense["font_size"], 6.0)

    def test_pdf_can_contain_only_a_generated_sideboard_card(self) -> None:
        job_id = "sideboard-only-pdf-test"
        web.JOBS[job_id] = {"image_paths": {}, "print_image_paths": {}}
        try:
            pdf_data, _filename, card_count, page_count = web.create_print_pdf(
                {
                    "job_id": job_id,
                    "print_items": [{
                        "kind": "list",
                        "title": "Sideboard",
                        "entries": [{"quantity": 3, "name": "Dispel"}],
                    }],
                    "bleed_mm": 0,
                    "cut_lines": False,
                }
            )
        finally:
            web.JOBS.pop(job_id, None)

        self.assertTrue(pdf_data.startswith(b"%PDF"))
        self.assertEqual((card_count, page_count), (1, 1))


if __name__ == "__main__":
    unittest.main()
