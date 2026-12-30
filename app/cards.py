"""Загрузка колод карт из data/cards.json."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
CARDS_PATH = BASE_DIR / "data" / "cards.json"


def load_decks(path: Path | str | None = None) -> dict[str, list[dict[str, Any]]]:
    """Возвращает колоды, сгруппированные по ключу категории.

    Каждая карта содержит поля: id, key, category_label, title, text.
    """
    source = Path(path) if path else CARDS_PATH
    with source.open("r", encoding="utf-8") as fh:
        cards = json.load(fh)
    decks: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for card in cards:
        decks[card["key"]].append(
            {
                "id": card["id"],
                "key": card["key"],
                "category_label": card["category_label"],
                "title": card.get("title", ""),
                "text": card.get("text", ""),
            }
        )
    return dict(decks)
