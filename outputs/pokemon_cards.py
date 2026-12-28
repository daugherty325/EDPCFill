"""English Pokémon printings from TCGdex, using the shared print pipeline."""
import json
import re
import urllib.parse
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import mtg_art_picker as core
import pokemon_gameplay


def parse_deck_list(text: str) -> list[core.DeckEntry]:
    entries = []
    for source in text.splitlines():
        line = source.strip().lstrip("\ufeff")
        heading = line.strip("*# ")
        if re.fullmatch(
            r"(?:pok[eé]mon|trainers?|energy|total cards)\s*(?::|-)?\s*(?:\d+|\(\d+\))?",
            heading, re.IGNORECASE,
        ) or heading.casefold().startswith(("pokémon trading card game deck list", "deck list generated")):
            continue
        line = re.sub(r"^\*\s+(?=\d)", "", line)
        # Limitless / TCG Live: quantity, name, set abbreviation, collector number.
        printing = re.fullmatch(
            r"(\d+\s*x?\s+.+?)\s+([A-Za-z][A-Za-z0-9-]{1,11})\s+"
            r"((?:[A-Za-z]*\d+[A-Za-z]*)(?:/[A-Za-z0-9]+)?)(?:\s+PH)?", line,
            re.IGNORECASE,
        )
        entry = core.parse_deck_line(printing[1] if printing else line)
        if entry:
            if printing:
                entry.requested_set_code = printing[2].casefold()
                entry.requested_collector_number = core.normalize_collector_number(printing[3].split('/')[0])
            entry.source_line = source.strip()
            entries.append(entry)
    return entries


def card_name_key(name: str) -> str:
    """TCG Live uses symbols for basic energy; TCGdex uses type names."""
    types = {"G": "Grass", "R": "Fire", "W": "Water", "L": "Lightning",
             "P": "Psychic", "F": "Fighting", "D": "Darkness", "M": "Metal", "Y": "Fairy"}
    name = re.sub(r"\{([GRWLPFDMY])\}", lambda m: types[m[1].upper()], name, flags=re.I)
    name = re.sub(r"^Basic\s+(?=.+\s+Energy$)", "", name, flags=re.I)
    name = name.replace("’", "'").replace("‘", "'")
    name = re.sub(r"^((?:Boss's Orders|Professor's Research))\s+\([^)]+\)$", r"\1", name, flags=re.I)
    return core.normalize_name(name)


def collector_key(number: str) -> str:
    number = core.normalize_collector_number(number.split('/')[0])
    return re.sub(r"\d+", lambda m: str(int(m[0])), number)


class PokemonClient(core.ScryfallClient):
    """Reuse image downloads/upscaling while keeping all Pokémon cache data separate."""

    def __init__(self, cache_dir: Path):
        super().__init__(cache_dir / "pokemon")
        self._catalog = None
        self._sets = {}
        self._details = {}
        self._reference_options = {}

    def _metadata(self, key, endpoint, refresh=False):
        path = self.metadata_dir / (core.safe_filename(key) + ".json")
        if path.exists() and not refresh:
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        data = self._request_json("https://api.tcgdex.net/v2/en/" + endpoint)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return data

    def fetch_options(self, card_name, status_callback, force_refresh=False,
                      defer_images=False, **_unused):
        if self._catalog is None:
            status_callback("Loading Pokémon card listings from TCGdex...")
            self._catalog = self._metadata("cards", "cards", force_refresh)
        matches = [card for card in self._catalog
                   if card_name_key(card.get("name", "")) == card_name_key(card_name)]
        options = []
        reference_options = []
        for card in matches:
            image = card.get("image")
            card_id = card["id"]
            set_code = card_id.rsplit("-", 1)[0]
            if set_code not in self._sets:
                status_callback(f"Loading Pokémon set {set_code}...")
                self._sets[set_code] = self._metadata(
                    "set-" + set_code, "sets/" + urllib.parse.quote(set_code, safe=""), force_refresh)
            expansion = self._sets[set_code]
            option = core.ArtOption(
                card_id="pokemon-" + card_id, oracle_id="pokemon:" + core.normalize_name(card_name),
                display_name=card["name"], printed_name=card["name"],
                set_code=set_code, set_name=expansion.get("name", set_code),
                collector_number=card.get("localId", ""), released_at=expansion.get("releaseDate", ""),
                artist="", png_url=image + "/high.png" if image else "",
                preview_url=image + "/low.webp" if image else "",
                cache_path=self.image_dir / ("pokemon-" + core.safe_filename(card_id) + ".png"),
            )
            reference_options.append(option)
            if not image:
                continue
            if not defer_images:
                self._download_png(option, status_callback)
            options.append(option)
        self._reference_options[card_name_key(card_name)] = reference_options
        return options

    def gameplay_view(self, entry, options, status_callback, force_refresh=False):
        references = self._reference_options.get(card_name_key(entry.name), options)
        resolved = self.selection_entry(entry, references)
        reference = next((option for option in references if resolved.requested_set_code
                          and option.set_code.casefold() == resolved.requested_set_code
                          and collector_key(option.collector_number) == collector_key(resolved.requested_collector_number)), None)
        needed = {option.card_id.removeprefix("pokemon-") for option in options}
        if reference:
            needed.add(reference.card_id.removeprefix("pokemon-"))
        pending = sorted(needed - self._details.keys())
        if pending:
            status_callback(f"Comparing gameplay for {entry.name}: 0/{len(pending)} printings...")
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = {pool.submit(self._metadata, "card-" + card_id,
                                       "cards/" + urllib.parse.quote(card_id, safe=""), force_refresh): card_id
                           for card_id in pending}
                for done, future in enumerate(as_completed(futures), 1):
                    card_id = futures[future]
                    try:
                        detail = future.result()
                        self._details[card_id] = detail if isinstance(detail, dict) and detail.get("id") == card_id else {}
                    except (OSError, ValueError, RuntimeError):
                        # An unavailable record stays an individual, unverified printing.
                        self._details[card_id] = {}
                    status_callback(f"Comparing gameplay for {entry.name}: {done}/{len(pending)} printings...")

        def group_info(option):
            detail = self._details.get(option.card_id.removeprefix("pokemon-"), {})
            key = pokemon_gameplay.gameplay_key(detail)
            return key or "unverified:" + option.preference_id, key is not None, detail

        groups = {}
        option_groups = {}
        for option in options:
            key, verified, detail = group_info(option)
            option_groups[option.preference_id] = key
            if key not in groups:
                summary = pokemon_gameplay.gameplay_summary(detail) if verified else "Gameplay not verified"
                groups[key] = {"id": key, "verified": verified, "count": 0,
                               "label": f"{summary} — {option.set_code.upper()} #{option.collector_number}",
                               "details": pokemon_gameplay.gameplay_description(detail) if verified
                               else "Full gameplay details are unavailable for this printing. Compare its card image before printing."}
            groups[key]["count"] += 1
        default = None
        warning = ""
        if reference:
            key, verified, _ = group_info(reference)
            if key in groups:
                default = key
            if not verified:
                warning = "Gameplay data for the requested printing is incomplete. It has not been grouped with other printings."
            elif key not in groups:
                warning = "No available image matches the requested gameplay. Choose a version or show all same-name cards."
        elif entry.requested_set_code:
            warning = "The requested printing could not be identified. Choose its gameplay version below."
        elif len(groups) == 1:
            default = next(iter(groups))
        return {"gameplay_groups": list(groups.values()), "gameplay_group": default,
                "gameplay_warning": warning, "option_gameplay": option_groups}

    def selection_entry(self, entry, options):
        """Resolve export abbreviations without changing the user's displayed request."""
        requested_set = entry.requested_set_code.casefold()
        requested_number = entry.requested_collector_number
        gallery = re.fullmatch(r"(.+)-(rc|tg|gg)", requested_set)
        if gallery:
            requested_set = gallery[1]
            requested_number = gallery[2] + requested_number
        promo = {"pr-sw": ("swshp", "swsh"), "sp": ("swshp", "swsh"),
                 "swsh": ("swshp", "swsh"), "pr-sv": ("svp", "")}
        if requested_set in promo:
            requested_set, prefix = promo[requested_set]
            if prefix and not requested_number.startswith(prefix):
                requested_number = prefix + requested_number
        for option in options:
            expansion = self._sets.get(option.set_code, {})
            aliases = {option.set_code.casefold(), str(expansion.get("tcgOnline") or "").casefold()}
            aliases.update(str(value).casefold() for value in (expansion.get("abbreviation") or {}).values())
            # Some subset metadata supplies only the official CODE:SUBSET abbreviation.
            aliases.update(alias.split(":")[0] for alias in list(aliases) if ":" in alias)
            number = requested_number
            offset = {"hif": 69, "shf": 73}.get(requested_set)
            if (offset and number.isdigit() and int(number) > offset
                    and option.collector_number.casefold().startswith("sv")):
                number = "sv" + str(int(number) - offset)
            if (requested_set in aliases
                    and collector_key(number) == collector_key(option.collector_number)):
                return replace(entry, requested_set_code=option.set_code.casefold(),
                               requested_collector_number=core.normalize_collector_number(option.collector_number))
        return entry
