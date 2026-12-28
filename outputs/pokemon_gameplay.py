"""Conservative gameplay fingerprints for full, English TCGdex card records.

Only compare non-None keys. Brief catalog entries and incomplete gameplay data
have no key; callers should keep those printings in separate, unverified groups.
The field model follows https://tcgdex.dev/reference/card and the official
tcgdex/cards-database interfaces.d.ts. Optional absent effects/costs on attacks,
abilities, resistances, and rules mean none, as in TCGdex's full card responses.
This is text/data equivalence, not an interpretation of errata or paraphrases.
"""

import hashlib
import json
import re
import unicodedata
from collections import Counter


_PUNCTUATION = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u02bc": "'", "\u201c": '"', "\u201d": '"',
    "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-",
    "\u2212": "-",
})
_ENERGY_SYMBOLS = {"G": "Grass", "R": "Fire", "W": "Water", "L": "Lightning",
                   "P": "Psychic", "F": "Fighting", "D": "Darkness", "M": "Metal",
                   "Y": "Fairy"}
_BASIC_ENERGY = {value.casefold() + " energy" for value in _ENERGY_SYMBOLS.values()}


def _text(value):
    if not isinstance(value, str):
        raise ValueError("Expected gameplay text")
    return " ".join(unicodedata.normalize("NFC", value).translate(_PUNCTUATION).split())


def _required_text(value):
    value = _text(value)
    if not value:
        raise ValueError("Missing gameplay text")
    return value


def _name(value):
    value = _required_text(value)
    value = re.sub(r"\{([GRWLPFDMY])\}", lambda m: _ENERGY_SYMBOLS[m[1].upper()], value, flags=re.I)
    value = re.sub(r"^Basic\s+(?=.+\s+Energy$)", "", value, flags=re.I)
    value = re.sub(r"^((?:Boss's Orders|Professor's Research))\s+\([^)]+\)$", r"\1", value, flags=re.I)
    # EX and ex are different game mechanics, even though other name casing is cosmetic.
    value = re.sub(r"(?<!\w)EX(?!\w)", "<uppercase-ex>", value)
    return value.casefold()


def _number(value, *, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError("Missing gameplay number")
    value = str(value).strip()
    if not re.fullmatch(r"\d+", value) or (positive and int(value) == 0):
        raise ValueError("Invalid gameplay number")
    return int(value)


def _list(card, field):
    value = card.get(field, [])
    if not isinstance(value, list):
        raise ValueError("Invalid gameplay list")
    return value


def _text_list(card, field):
    return sorted(_required_text(value) for value in _list(card, field))


def _effect(record):
    # TCGdex calls this 'effect'; also preserve 'text' if an enriched record uses it.
    return {field: _text(record.get(field, "")) for field in ("effect", "text")}


def _moves(card, field):
    result = []
    for move in _list(card, field):
        if not isinstance(move, dict):
            raise ValueError("Invalid gameplay move")
        data = {"name": _required_text(move.get("name")), **_effect(move)}
        if field == "abilities":
            data["type"] = _required_text(move.get("type"))
            if not (data["effect"] or data["text"]):
                raise ValueError("Missing ability effect")
        else:
            data["cost"] = _text_list(move, "cost")
            damage = move.get("damage", "")
            if isinstance(damage, bool) or not isinstance(damage, (int, str)):
                raise ValueError("Invalid attack damage")
            data["damage"] = _text(str(damage))
            if not (data["damage"] or data["effect"] or data["text"]):
                raise ValueError("Missing attack effect and damage")
        result.append(data)
    return result


def _type_modifiers(card, field):
    result = []
    for modifier in _list(card, field):
        if not isinstance(modifier, dict):
            raise ValueError("Invalid weakness or resistance")
        result.append({"type": _required_text(modifier.get("type")),
                       "value": _required_text(modifier.get("value"))})
    return sorted(result, key=lambda item: (item["type"], item["value"]))


def _rules(card):
    rules = card.get("rules", [])
    if isinstance(rules, str):
        rules = [rules]
    if not isinstance(rules, list):
        raise ValueError("Invalid rules")
    return [_required_text(rule) for rule in rules]


def _gameplay(card):
    if not isinstance(card, dict):
        raise ValueError("Expected a full card record")
    category = _required_text(card.get("category")).casefold()
    result = {"name": _name(card.get("name")), "category": category,
              "rules": _rules(card), "rule": _text(card.get("rule", "")),
              "suffix": _text(card.get("suffix", ""))}
    if category == "pokemon":
        result.update(hp=_number(card.get("hp"), positive=True),
                      types=_text_list(card, "types"),
                      stage=_required_text(card.get("stage")),
                      evolveFrom=_name(card["evolveFrom"]) if card.get("evolveFrom") else "",
                      retreat=_number(card.get("retreat")),
                      attacks=_moves(card, "attacks"), abilities=_moves(card, "abilities"),
                      weaknesses=_type_modifiers(card, "weaknesses"),
                      resistances=_type_modifiers(card, "resistances"), **_effect(card))
        if not result["types"] or not (result["attacks"] or result["abilities"]):
            raise ValueError("Incomplete Pokémon gameplay")
        if result["stage"].casefold() in {"stage1", "stage2"} and not result["evolveFrom"]:
            raise ValueError("Missing pre-evolution")
        # Printed numeric levels are flavor; LV.X changes the card's gameplay.
        result["levelUp"] = str(card.get("level", "")).strip().upper() == "X"
        item = card.get("item")
        if item is not None:
            if not isinstance(item, dict):
                raise ValueError("Invalid held item")
            result["item"] = {"name": _required_text(item.get("name")),
                              "effect": _required_text(item.get("effect"))}
    elif category == "trainer":
        result.update(trainerType=_required_text(card.get("trainerType")), **_effect(card))
        if not (result["effect"] or result["text"]):
            raise ValueError("Missing Trainer effect")
    elif category == "energy":
        energy_type = _required_text(card.get("energyType")).casefold()
        if energy_type in {"normal", "basic"}:
            energy_type = "basic"
        result.update(energyType=energy_type, types=_text_list(card, "types"), **_effect(card))
        # Basic Energy has no rules text in real TCGdex responses. Its type is
        # specified by its name. Every Special Energy must supply an effect.
        if not (result["effect"] or result["text"]) and not (
                energy_type == "basic" and result["name"] in _BASIC_ENERGY):
            raise ValueError("Missing Energy effect")
    else:
        raise ValueError("Unknown gameplay category")
    return result


def gameplay_key(card: dict) -> str | None:
    """Stable SHA-256 key for sufficiently complete gameplay, otherwise None.

    Artwork, set, rarity, illustration, print number, regulation and legality
    never affect this key. No paraphrase/errata matching is attempted. Absent
    required fields or malformed optional fields leave a printing unverified.
    """
    try:
        data = _gameplay(card)
    except (TypeError, ValueError):
        return None
    serialized = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def gameplay_summary(card: dict) -> str:
    """Compact plain text for a gameplay-version chooser; safe for partial data."""
    if not isinstance(card, dict):
        return "Gameplay details unavailable"
    parts = []
    category = str(card.get("category", "")).casefold()
    if category == "pokemon":
        if card.get("hp") is not None:
            parts.append(f"{card['hp']} HP")
        types = card.get("types")
        if isinstance(types, list):
            parts.append("/".join(str(value) for value in types))
        if card.get("stage"):
            parts.append(str(card["stage"]))
        for field in ("abilities", "attacks"):
            for move in card.get(field) or []:
                if not isinstance(move, dict) or not move.get("name"):
                    continue
                label = str(move["name"])
                if field == "abilities":
                    label = "Ability: " + label
                elif move.get("damage") not in (None, ""):
                    label += " " + str(move["damage"])
                parts.append(label)
    else:
        subtype = card.get("trainerType") or card.get("energyType")
        if subtype:
            parts.append("Basic Energy" if category == "energy" and str(subtype).casefold() in {"normal", "basic"}
                         else str(subtype))
        effect = card.get("effect") or card.get("text")
        if isinstance(effect, str) and effect.strip():
            effect = " ".join(effect.split())
            parts.append(effect if len(effect) <= 160 else effect[:157].rstrip() + "...")
    summary = " · ".join(part for part in parts if part)
    return summary or "Gameplay details unavailable"


def gameplay_description(card: dict) -> str:
    """Complete plain-text gameplay details, separated by readable line breaks.

    Effects are never truncated so a chooser can explain versions that share
    attack names but differ in costs or text. Missing data is not filled in with
    guessed rules. The caller must escape this text when displaying it in HTML.
    """
    if not isinstance(card, dict):
        return "Gameplay details unavailable"

    def display(value):
        return " ".join(str(value).split()) if isinstance(value, (str, int)) and not isinstance(value, bool) else ""

    def effects(record):
        values = [display(record.get(field)) for field in ("effect", "text")]
        return "\n".join(dict.fromkeys(value for value in values if value))

    def modifiers(field):
        values = card.get(field, [])
        if not isinstance(values, list):
            return "Unavailable"
        formatted = [" ".join(filter(None, (display(value.get("type")), display(value.get("value")))))
                     for value in values if isinstance(value, dict)]
        return ", ".join(value for value in formatted if value) or "None listed"

    category = display(card.get("category")).casefold()
    blocks = []
    if category == "pokemon":
        stats = []
        hp = display(card.get("hp"))
        if hp:
            stats.append(hp + " HP")
        types = card.get("types")
        if isinstance(types, list):
            stats.append("/".join(filter(None, map(display, types))))
        stage = display(card.get("stage"))
        if stage:
            stats.append({"Stage1": "Stage 1", "Stage2": "Stage 2"}.get(stage, stage))
        if stats:
            blocks.append(" · ".join(part for part in stats if part))
        if card.get("evolveFrom"):
            blocks.append("Evolves from: " + display(card["evolveFrom"]))
        if str(card.get("level", "")).strip().upper() == "X":
            blocks.append("Level: LV.X")
        for field in ("abilities", "attacks"):
            moves = card.get(field)
            if not isinstance(moves, list):
                continue
            for move in moves:
                if not isinstance(move, dict):
                    continue
                name = display(move.get("name")) or "Name unavailable"
                if field == "abilities":
                    lines = [(display(move.get("type")) or "Ability") + ": " + name]
                else:
                    lines = ["Attack: " + name]
                    cost = move.get("cost", [])
                    if isinstance(cost, list) and all(isinstance(value, str) and value.strip() for value in cost):
                        cost = " + ".join(f"{count} {energy}" for energy, count in Counter(map(display, cost)).items()) or "Free"
                    else:
                        cost = "Unavailable"
                    attack_stats = ["Energy cost: " + cost]
                    damage = display(move.get("damage"))
                    if damage:
                        attack_stats.append("Damage: " + damage)
                    lines.append(" · ".join(attack_stats))
                if effects(move):
                    lines.append(effects(move))
                blocks.append("\n".join(lines))
        item = card.get("item")
        if isinstance(item, dict):
            blocks.append("Held item: " + (display(item.get("name")) or "Name unavailable")
                          + ("\n" + effects(item) if effects(item) else ""))
        blocks.append("Weakness: " + modifiers("weaknesses") + "\nResistance: " + modifiers("resistances")
                      + "\nRetreat cost: " + (display(card.get("retreat")) or "Unavailable"))
    elif category == "trainer":
        blocks.append("Trainer" + (" · " + display(card["trainerType"]) if card.get("trainerType") else ""))
    elif category == "energy":
        subtype = display(card.get("energyType"))
        if subtype.casefold() in {"normal", "basic"}:
            subtype = "Basic"
        blocks.append((subtype + " Energy").strip())
        if card.get("name"):
            blocks.append(display(card["name"]))
    if effects(card):
        blocks.append(effects(card))
    suffix = display(card.get("suffix"))
    if suffix:
        blocks.append("Card suffix: " + suffix)
    rules = card.get("rules", [])
    if isinstance(rules, str):
        rules = [rules]
    if isinstance(rules, list):
        blocks.extend("Rule: " + display(rule) for rule in rules if display(rule))
    if display(card.get("rule")):
        blocks.append("Rule: " + display(card["rule"]))
    return "\n\n".join(block for block in blocks if block) or "Gameplay details unavailable"
