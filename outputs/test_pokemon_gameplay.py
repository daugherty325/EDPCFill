import copy
import unittest

from pokemon_gameplay import gameplay_description, gameplay_key, gameplay_summary


MIRAIDON = {
    "id": "sv01-081", "name": "Miraidon ex", "category": "Pokemon", "hp": 220,
    "types": ["Lightning"], "stage": "Basic", "suffix": "ex", "retreat": 1,
    "abilities": [{"type": "Ability", "name": "Tandem Unit", "effect":
        "Once during your turn, you may search your deck for up to 2 Basic {L} Pokémon "
        "and put them onto your Bench. Then, shuffle your deck."}],
    "attacks": [{"cost": ["Lightning", "Lightning", "Colorless"], "name": "Photon Blaster",
                 "effect": "During your next turn, this Pokémon can't attack.", "damage": 220}],
    "weaknesses": [{"type": "Fighting", "value": "×2"}],
}


class GameplayTests(unittest.TestCase):
    def test_alternate_art_and_reprints_ignore_print_metadata(self):
        alternate = copy.deepcopy(MIRAIDON)
        alternate.update(id="sv01-244", localId="244", image="https://example.com/art", illustrator="Other",
                         rarity="Special illustration rare", set={"id": "other"}, regulationMark="H",
                         legal={"standard": True}, description="Different flavor text.", dexId=[1008],
                         variants={"holo": True}, pricing={"low": 123})
        self.assertIsNotNone(gameplay_key(MIRAIDON))
        self.assertEqual(gameplay_key(MIRAIDON), gameplay_key(alternate))
        self.assertEqual(len(gameplay_key(MIRAIDON)), 64)

    def test_stats_rules_and_mechanics_separate_same_name(self):
        for field, changed in [("hp", 230), ("types", ["Dragon"]), ("stage", "VSTAR"),
                               ("retreat", 2), ("suffix", "EX"), ("evolveFrom", "Miraidon"),
                               ("rules", ["When knocked out, your opponent takes 3 Prize cards."]),
                               ("weaknesses", [{"type": "Fighting", "value": "+20"}]),
                               ("resistances", [{"type": "Metal", "value": "-30"}]),
                               ("item", {"name": "Berry", "effect": "Heal 10 damage."})]:
            with self.subTest(field=field):
                other = copy.deepcopy(MIRAIDON)
                other[field] = changed
                self.assertIsNotNone(gameplay_key(other))
                self.assertNotEqual(gameplay_key(MIRAIDON), gameplay_key(other))

    def test_attack_name_cost_damage_and_effect_separate_versions(self):
        for field, changed in [("name", "Photon Burst"), ("cost", ["Lightning", "Colorless"]),
                               ("damage", "220+"), ("effect", "Discard 2 Energy from this Pokémon.")]:
            with self.subTest(field=field):
                other = copy.deepcopy(MIRAIDON)
                other["attacks"][0][field] = changed
                self.assertNotEqual(gameplay_key(MIRAIDON), gameplay_key(other))
        other = copy.deepcopy(MIRAIDON)
        other["abilities"][0]["effect"] = other["abilities"][0]["effect"].replace("up to 2", "up to 1")
        self.assertNotEqual(gameplay_key(MIRAIDON), gameplay_key(other))

    def test_safe_text_and_representation_normalization(self):
        other = copy.deepcopy(MIRAIDON)
        other["name"] = "  Miraidon   ex  "
        other["hp"] = "220"
        other["attacks"][0]["damage"] = "220"
        other["attacks"][0]["cost"].reverse()
        other["attacks"][0]["effect"] = " During  your next turn,\nthis Poke\u0301mon can’t attack. "
        other["resistances"] = []
        other["rules"] = []
        self.assertEqual(gameplay_key(MIRAIDON), gameplay_key(other))

    def test_ex_name_and_suffix_case_is_semantic(self):
        other = copy.deepcopy(MIRAIDON)
        other["name"] = "Miraidon EX"
        self.assertNotEqual(gameplay_key(MIRAIDON), gameplay_key(other))
        other = copy.deepcopy(MIRAIDON)
        other["attacks"][0]["effect"] = "This does more damage to Pokémon EX."
        alternate = copy.deepcopy(other)
        alternate["attacks"][0]["effect"] = "This does more damage to Pokémon ex."
        self.assertNotEqual(gameplay_key(other), gameplay_key(alternate))

    def test_incomplete_records_cannot_be_matched(self):
        self.assertIsNone(gameplay_key({"id": "brief", "name": "Miraidon ex", "image": "art"}))
        for field in ["hp", "types", "stage", "retreat"]:
            other = copy.deepcopy(MIRAIDON)
            del other[field]
            self.assertIsNone(gameplay_key(other), field)
        other = copy.deepcopy(MIRAIDON)
        del other["attacks"]
        del other["abilities"]
        self.assertIsNone(gameplay_key(other))
        other = copy.deepcopy(MIRAIDON)
        del other["abilities"][0]["effect"]
        self.assertIsNone(gameplay_key(other))
        other = copy.deepcopy(MIRAIDON)
        other["weaknesses"] = [{"type": "Fighting"}]
        self.assertIsNone(gameplay_key(other))

    def test_absent_attack_text_and_free_attack_are_legitimate(self):
        simple = copy.deepcopy(MIRAIDON)
        simple.pop("abilities")
        simple["attacks"] = [{"name": "Gnaw", "damage": 10}]
        simple["retreat"] = 0
        self.assertIsNotNone(gameplay_key(simple))
        explicit = copy.deepcopy(simple)
        explicit["attacks"][0].update(cost=[], effect="")
        self.assertEqual(gameplay_key(simple), gameplay_key(explicit))
        del simple["attacks"][0]["damage"]
        self.assertIsNone(gameplay_key(simple))

    def test_evolution_information_and_level(self):
        evolved = copy.deepcopy(MIRAIDON)
        evolved["stage"] = "Stage1"
        self.assertIsNone(gameplay_key(evolved))
        evolved["evolveFrom"] = "Miraidon"
        self.assertIsNotNone(gameplay_key(evolved))
        numbered = dict(MIRAIDON, level=50)
        self.assertEqual(gameplay_key(MIRAIDON), gameplay_key(numbered))
        self.assertNotEqual(gameplay_key(MIRAIDON), gameplay_key(dict(MIRAIDON, level="X")))

    def test_trainers_compare_effect_type_and_known_name_variants(self):
        trainer = {"name": "Professor's Research", "category": "Trainer", "trainerType": "Supporter",
                   "effect": "Discard your hand and draw 7 cards."}
        alternate = dict(trainer, name="Professor’s Research (Professor Oak)")
        self.assertEqual(gameplay_key(trainer), gameplay_key(alternate))
        self.assertNotEqual(gameplay_key(trainer), gameplay_key(dict(trainer, effect="Draw 7 cards.")))
        self.assertNotEqual(gameplay_key(trainer), gameplay_key(dict(trainer, trainerType="Item")))
        del alternate["trainerType"]
        self.assertIsNone(gameplay_key(alternate))
        del trainer["effect"]
        self.assertIsNone(gameplay_key(trainer))

    def test_basic_and_special_energy(self):
        basic = {"name": "Lightning Energy", "category": "Energy", "energyType": "Normal"}
        alternate = dict(basic, name="Basic {L} Energy", energyType="Basic", stage="Basic")
        self.assertIsNotNone(gameplay_key(basic))
        self.assertEqual(gameplay_key(basic), gameplay_key(alternate))
        self.assertNotEqual(gameplay_key(basic), gameplay_key(dict(basic, name="Water Energy")))
        self.assertIsNone(gameplay_key(dict(basic, name="Unknown Energy")))
        special = {"name": "Double Turbo Energy", "category": "Energy", "energyType": "Special",
                   "effect": "This provides 2 {C} Energy. Attacks do 20 less damage."}
        self.assertIsNotNone(gameplay_key(special))
        self.assertNotEqual(gameplay_key(special), gameplay_key(dict(special, effect="This provides 2 {C} Energy.")))
        del special["effect"]
        self.assertIsNone(gameplay_key(special))

    def test_malformed_data_is_unverified(self):
        for card in [None, [], {}, dict(MIRAIDON, hp=True), dict(MIRAIDON, hp=-1),
                     dict(MIRAIDON, types="Lightning"), dict(MIRAIDON, attacks=[None]),
                     dict(MIRAIDON, rules=[{}]), dict(MIRAIDON, abilities=None)]:
            self.assertIsNone(gameplay_key(card))

    def test_readable_summaries(self):
        summary = gameplay_summary(MIRAIDON)
        for text in ["220 HP", "Lightning", "Tandem Unit", "Photon Blaster 220"]:
            self.assertIn(text, summary)
        self.assertEqual(gameplay_summary({}), "Gameplay details unavailable")
        self.assertEqual(gameplay_summary({"category": "Energy", "energyType": "Normal"}), "Basic Energy")
        self.assertEqual(gameplay_summary({"category": "Trainer", "trainerType": "Item", "effect": "Draw a card."}),
                         "Item · Draw a card.")

    def test_description_exposes_cost_and_effect_differences(self):
        description = gameplay_description(MIRAIDON)
        for text in ["220 HP", "Lightning", "Basic", "Ability: Tandem Unit", "Attack: Photon Blaster",
                     "Energy cost: 2 Lightning + 1 Colorless", "Damage: 220", "Weakness: Fighting ×2",
                     "Resistance: None listed", "Retreat cost: 1", "Card suffix: ex",
                     MIRAIDON["abilities"][0]["effect"], MIRAIDON["attacks"][0]["effect"]]:
            self.assertIn(text, description)
        changed = copy.deepcopy(MIRAIDON)
        changed["attacks"][0]["cost"] = ["Lightning"]
        changed["attacks"][0]["effect"] = "Discard 1 Energy from this Pokémon."
        # Same short chooser label; full details reveal precisely what changed.
        self.assertEqual(gameplay_summary(MIRAIDON), gameplay_summary(changed))
        changed_description = gameplay_description(changed)
        self.assertIn("Energy cost: 1 Lightning", changed_description)
        self.assertIn("Discard 1 Energy from this Pokémon.", changed_description)
        self.assertNotIn(MIRAIDON["attacks"][0]["effect"], changed_description)

    def test_description_includes_rules_evolution_and_non_pokemon_effects(self):
        evolved = dict(MIRAIDON, stage="Stage1", evolveFrom="Example", retreat=0,
                       rules=["Take 3 Prize cards."], resistances=[{"type": "Metal", "value": "-30"}],
                       item={"name": "Berry", "effect": "Heal 10 damage."})
        description = gameplay_description(evolved)
        for text in ["Stage 1", "Evolves from: Example", "Retreat cost: 0", "Rule: Take 3 Prize cards.",
                     "Resistance: Metal -30", "Held item: Berry", "Heal 10 damage."]:
            self.assertIn(text, description)
        trainer = {"category": "Trainer", "trainerType": "Item", "effect": "Draw 1 card. " * 40}
        self.assertIn(trainer["effect"].strip(), gameplay_description(trainer))
        self.assertIn("Trainer · Item", gameplay_description(trainer))
        energy = {"category": "Energy", "energyType": "Special", "name": "Example Energy", "effect": "Provides {C}."}
        for text in ["Special Energy", "Example Energy", "Provides {C}."]:
            self.assertIn(text, gameplay_description(energy))
        self.assertIn("Basic Energy", gameplay_description(dict(energy, energyType="Normal")))
        self.assertEqual(gameplay_description({}), "Gameplay details unavailable")
        self.assertEqual(gameplay_description(None), "Gameplay details unavailable")


if __name__ == "__main__":
    unittest.main()
