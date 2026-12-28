"""Riftbound catalog and artwork through the public Riftcodex API.

Schema: https://riftcodex.com/docs/endpoints/cards/
"""
import json
import re
from dataclasses import replace
from pathlib import Path

import mtg_art_picker as core


def name_key(value):
    return re.sub(r"[^\w]+", " ", str(value).casefold()).strip()


def collector_key(value):
    return re.sub(r"\d+", lambda match: str(int(match[0])), str(value).casefold())


def parse_deck_list(text):
    entries = []
    section = "mainboard"
    categories = r"(?:legends?|champion legends?|champions?|champion units?|chosen champions?|battlefields?|runes?|rune deck|units?|spells?|gear|main deck|mainboard|deck|sideboard|maybeboard)"
    for source in text.splitlines():
        line = source.strip().lstrip("\ufeff")
        heading = re.sub(r"\s*(?:\(\d+\)|:\s*\d*|\d+)\s*$", "", line.strip("#* ")).strip()
        if re.fullmatch(categories, heading, re.I):
            section = heading.casefold() if heading.casefold() in {"sideboard", "maybeboard"} else "mainboard"
            continue
        line = re.sub(r"^\*\s+(?=\d)", "", line)
        # Common exported printing suffixes: Name OGN-066, Name (OGN) 066,
        # or Name OGN 066. Full public codes may include the set's card count.
        printing = re.fullmatch(r"(.+?)\s+\(?([A-Za-z]{2,6})\)?[- ]([A-Za-z]*\d+[A-Za-z*]*)(?:-\d+)?", line)
        entry = core.parse_deck_line(printing[1] if printing else line)
        if entry:
            if printing:
                entry.requested_set_code = printing[2].casefold()
                entry.requested_collector_number = printing[3].casefold()
            entry.section = section
            entry.source_line = source.strip()
            entries.append(entry)
    return entries


class RiftboundClient(core.ScryfallClient):
    def __init__(self, cache_dir: Path):
        super().__init__(cache_dir / "riftbound")
        self._catalog = None

    def _load_catalog(self, status_callback, refresh):
        if self._catalog is not None:
            return self._catalog
        path = self.metadata_dir / "riftcodex-cards-v1.json"
        cached = None
        if path.exists():
            try:
                cached = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(cached, list) or not all(isinstance(card, dict) for card in cached):
                    cached = None
            except (OSError, ValueError):
                pass
        if cached is not None and not refresh:
            self._catalog = cached
            return cached
        cards, seen = [], set()
        try:
            for page in range(1, 101):
                status_callback(f"Loading Riftbound card listings from Riftcodex (page {page})...")
                data = self._request_json("https://api.riftcodex.com/cards", {"size": "100", "page": str(page)})
                if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                    raise ValueError("Riftcodex returned an invalid card catalog.")
                items = data["items"]
                if not items:
                    if len(cards) < int(data.get("total", len(cards))):
                        raise ValueError("Riftcodex returned an incomplete card catalog.")
                    break
                for card in items:
                    if not isinstance(card, dict) or not card.get("id") or card["id"] in seen:
                        raise ValueError("Riftcodex returned invalid or repeated card records.")
                    seen.add(card["id"])
                    cards.append(card)
                if len(cards) >= int(data.get("total", len(cards) + 1)):
                    break
            else:
                raise ValueError("Riftcodex card catalog exceeded the page limit.")
            if not cards:
                raise ValueError("Riftcodex returned an empty card catalog.")
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(cards, ensure_ascii=False), encoding="utf-8")
            temporary.replace(path)
        except (OSError, ValueError, RuntimeError) as exc:
            if cached is None:
                raise RuntimeError(f"Could not load Riftbound cards from Riftcodex: {exc}") from exc
            status_callback(f"Riftcodex unavailable; using cached Riftbound listings. {exc}")
            cards = cached
        self._catalog = cards
        return cards

    def fetch_options(self, card_name, status_callback, force_refresh=False, defer_images=False, **_unused):
        catalog = self._load_catalog(status_callback, force_refresh)
        matches = [card for card in catalog if name_key(card.get("name", "")) == name_key(card_name)]
        # A short champion name must not silently choose a different gameplay card.
        if not matches:
            suggestions = sorted({card.get("name", "") for card in catalog
                                  if name_key(card_name) and name_key(card.get("name", "")).startswith(name_key(card_name) + " ")})
            if suggestions:
                raise ValueError("Use the full card name: " + "; ".join(suggestions[:8]))
        options = []
        for card in matches:
            media = card.get("media") or {}
            image = str(media.get("image_url") or "")
            if not image.startswith("https://"):
                continue
            expansion = card.get("set") or {}
            card_id = "riftbound-" + str(card["id"])
            # The public code preserves alternate-art and token suffixes.
            code = re.fullmatch(r"[A-Za-z]+-([A-Za-z]*\d+[A-Za-z*]*)(?:-\d+)?", str(card.get("riftbound_id", "")))
            number = code[1] if code else str(card.get("collector_number", ""))
            option = core.ArtOption(
                card_id=card_id, oracle_id="riftbound:" + name_key(card_name),
                display_name=card["name"], printed_name=card["name"],
                set_code=str(expansion.get("set_id", "")).casefold(),
                set_name=str(expansion.get("label", "")), collector_number=number,
                released_at="", artist=str(media.get("artist") or ""),
                png_url=image, preview_url=image,
                cache_path=self.image_dir / (core.safe_filename(card_id) + ".png"),
            )
            if not defer_images:
                self._download_png(option, status_callback)
            options.append(option)
        return options

    def selection_entry(self, entry, options):
        for option in options:
            if (entry.requested_set_code == option.set_code
                    and collector_key(entry.requested_collector_number) == collector_key(option.collector_number)):
                return replace(entry, requested_collector_number=core.normalize_collector_number(option.collector_number))
        return entry

    def _download_png(self, option, status_callback):
        from PIL import Image

        downloaded = super()._download_png(option, status_callback)
        if downloaded:
            temporary = option.cache_path.with_suffix(".normalized.png")
            try:
                with Image.open(option.cache_path) as source:
                    image = source.convert("RGBA")
                    # Battlefields use landscape artwork; rotate to fit the shared
                    # portrait card grid without stretching or cropping the face.
                    if image.width > image.height:
                        image = image.transpose(Image.Transpose.ROTATE_90)
                    image.save(temporary, "PNG")
                temporary.replace(option.cache_path)
            except Exception:
                option.cache_path.unlink(missing_ok=True)
                raise
            finally:
                temporary.unlink(missing_ok=True)
        return downloaded
