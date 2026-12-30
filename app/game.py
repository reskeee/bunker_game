"""Игровая логика «Бункер 3.0» (правила 3-го издания, ред. 3.0.201117).

Модуль не зависит от FastAPI: он предоставляет асинхронный GameManager,
который хранит состояние одной игры, рассылает снимки состояния через
callback on_change и управляет таймерами.
"""
from __future__ import annotations

import asyncio
import copy
import math
import random
import secrets
import time
from collections import Counter
from typing import Any, Awaitable, Callable

from .cards import load_decks

# ---------------------------------------------------------------------------
# Константы по правилам
# ---------------------------------------------------------------------------

CHARACTER_CATEGORIES = ["profession", "biology", "health", "hobby", "baggage", "fact"]
CATEGORY_LABELS = {
    "profession": "Профессия",
    "biology": "Биология",
    "health": "Здоровье",
    "hobby": "Хобби",
    "baggage": "Багаж",
    "fact": "Факты",
    "special": "Особое условие",
    "catastrophe": "Катастрофа",
    "threat": "Угроза",
    "bunker": "Бункер",
}

MIN_PLAYERS = 4
MAX_PLAYERS = 16
MAX_ROUNDS = 5
BUNKER_CARDS = 5

# Таблица раундов (стр. 5 правил): число голосований в раундах 1-5,
# всего изгнанных за игру и мест в бункере.
ROUND_TABLE: dict[int, dict[str, Any]] = {
    4: {"votes": [0, 0, 0, 1, 1], "expelled": 2, "seats": 2},
    5: {"votes": [0, 0, 1, 1, 1], "expelled": 3, "seats": 2},
    6: {"votes": [0, 0, 1, 1, 1], "expelled": 3, "seats": 3},
    7: {"votes": [0, 1, 1, 1, 1], "expelled": 4, "seats": 3},
    8: {"votes": [0, 1, 1, 1, 1], "expelled": 4, "seats": 4},
    9: {"votes": [0, 1, 1, 1, 2], "expelled": 5, "seats": 4},
    10: {"votes": [0, 1, 1, 1, 2], "expelled": 5, "seats": 5},
    11: {"votes": [0, 1, 1, 2, 2], "expelled": 6, "seats": 5},
    12: {"votes": [0, 1, 1, 2, 2], "expelled": 6, "seats": 6},
    13: {"votes": [0, 1, 2, 2, 2], "expelled": 7, "seats": 6},
    14: {"votes": [0, 1, 2, 2, 2], "expelled": 7, "seats": 7},
    15: {"votes": [0, 2, 2, 2, 2], "expelled": 8, "seats": 7},
    16: {"votes": [0, 2, 2, 2, 2], "expelled": 8, "seats": 8},
}

PHASE_LABELS = {
    "lobby": "Лобби",
    "explore": "Исследование бункера",
    "opening": "Круг открытия карт",
    "discussion": "Общее обсуждение",
    "voting": "Голосование",
    "tie_defense": "Защита кандидатов",
    "finale": "Финал",
    "finished": "Игра завершена",
}

SPEAKER_SECONDS = 30
DISCUSSION_SECONDS = 60
TIE_DEFENSE_SECONDS = 30

_UNSET = object()


def now_ms() -> int:
    return int(time.time() * 1000)


class GameError(Exception):
    """Ошибка игрового действия; текст показывается пользователю."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class GameManager:
    def __init__(self, decks: dict[str, list[dict[str, Any]]] | None = None):
        self.decks: dict[str, list[dict[str, Any]]] = decks or load_decks()
        self.lock = asyncio.Lock()
        self.on_change: Callable[[], Awaitable[None]] | None = None
        self.presence: dict[str, int] = {}
        self._timer_tasks: set[asyncio.Task[Any]] = set()
        self._log_seq = 0
        self._uid_seq = 0
        self._vote_seq = 0
        self._poll_seq = 0
        self._timer_seq = 0
        self.game: dict[str, Any] = {}
        self._reset_state_locked(keep_players=False, initial=True)

    # ------------------------------------------------------------------
    # Служебное состояние
    # ------------------------------------------------------------------
    def _blank_state(self, mode: str = "basic", goal_setting: str = "auto") -> dict[str, Any]:
        t = now_ms()
        return {
            "version": 0,
            "created_at": t,
            "updated_at": t,
            "started_at": None,
            "phase": "lobby",
            "mode": mode,
            "goal_setting": goal_setting,
            "goal": None,
            "players": [],
            "start_player_id": None,
            "player_count": 0,
            "table": None,
            "round": 0,
            "max_rounds": MAX_ROUNDS,
            "round_leader_id": None,
            "current_speaker_id": None,
            "round_completed": [],
            "round_opened": {},
            "votes_done_in_round": 0,
            "votes_in_round": 0,
            "catastrophe": None,
            "bunker": [],
            "timer": None,
            "voting": None,
            "tie": None,
            "last_vote": None,
            "vote_history": [],
            "last_expelled_id": None,
            "special_events": [],
            "finale": None,
            "result": None,
            "used_deck_ids": {},
            "log": [],
        }

    def _reset_state_locked(self, *, keep_players: bool, initial: bool = False) -> None:
        old = getattr(self, "game", None)
        mode = old.get("mode", "basic") if old else "basic"
        goal_setting = old.get("goal_setting", "auto") if old else "auto"
        new = self._blank_state(mode, goal_setting)
        if old and keep_players:
            players = old.get("players", [])
            for p in players:
                p["expelled"] = False
                p["expulsion_order"] = None
                p["expelled_round"] = None
                p["cards"] = []
            new["players"] = players
        else:
            if old is not None:
                self.presence = {}
        self.game = new
        if not initial:
            self._log_locked(
                "Игра сброшена. Лобби готово к новой игре."
                + (" Игроки сохранены." if keep_players else " Список игроков очищен."),
                "admin",
            )

    async def _notify_locked(self) -> None:
        if self.on_change is not None:
            await self.on_change()

    async def _commit_locked(self) -> None:
        self.game["version"] += 1
        self.game["updated_at"] = now_ms()
        await self._notify_locked()

    def _log_locked(self, text: str, kind: str = "info", *, admin_only: bool = False) -> None:
        self._log_seq += 1
        entry = {"id": self._log_seq, "ts": now_ms(), "kind": kind, "text": text}
        if admin_only:
            entry["admin_only"] = True
        self.game["log"].append(entry)
        if len(self.game["log"]) > 500:
            self.game["log"] = self.game["log"][-400:]

    def _uid_locked(self, prefix: str = "c") -> str:
        self._uid_seq += 1
        return f"{prefix}{self._uid_seq}"

    async def player_id_by_token(self, token: str | None) -> str | None:
        async with self.lock:
            p = self._find_by_token_locked(token)
            return p["id"] if p is not None else None

    # ------------------------------------------------------------------
    # Presence (онлайн-статус по WebSocket)
    # ------------------------------------------------------------------
    async def presence_add(self, player_id: str) -> None:
        async with self.lock:
            if self._find_player_opt_locked(player_id) is None:
                return
            self.presence[player_id] = self.presence.get(player_id, 0) + 1
            await self._commit_locked()

    async def presence_remove(self, player_id: str) -> None:
        async with self.lock:
            if player_id in self.presence:
                self.presence[player_id] = max(0, self.presence[player_id] - 1)
                if self.presence[player_id] <= 0:
                    self.presence.pop(player_id, None)
            await self._commit_locked()

    # ------------------------------------------------------------------
    # Игроки и лобби
    # ------------------------------------------------------------------
    def _find_player_opt_locked(self, player_id: str | None) -> dict[str, Any] | None:
        if not player_id:
            return None
        for p in self.game["players"]:
            if p["id"] == player_id:
                return p
        return None

    def _player_locked(self, player_id: str | None) -> dict[str, Any]:
        p = self._find_player_opt_locked(player_id)
        if p is None:
            raise GameError("Игрок не найден.", 404)
        return p

    def _find_by_token_locked(self, token: str | None) -> dict[str, Any] | None:
        if not token:
            return None
        for p in self.game["players"]:
            if secrets.compare_digest(p["token"], str(token)):
                return p
        return None

    def _alive_locked(self) -> list[dict[str, Any]]:
        return [p for p in self.game["players"] if not p["expelled"]]

    def _alive_ids_locked(self) -> list[str]:
        return [p["id"] for p in self.game["players"] if not p["expelled"]]

    def _require_phase_locked(self, *phases: str) -> None:
        if self.game["phase"] not in phases:
            raise GameError(
                f"Действие недоступно в фазе «{PHASE_LABELS.get(self.game['phase'], self.game['phase'])}».",
                409,
            )

    async def update_settings(
        self,
        *,
        mode: Any = _UNSET,
        goal_setting: Any = _UNSET,
        start_player_id: Any = _UNSET,
    ) -> None:
        async with self.lock:
            self._require_phase_locked("lobby")
            g = self.game
            if mode is not _UNSET:
                if mode not in ("basic", "story"):
                    raise GameError("Неизвестный режим игры.", 422)
                g["mode"] = mode
            if goal_setting is not _UNSET:
                if goal_setting not in ("auto", "salvation", "rebirth"):
                    raise GameError("Неизвестная цель игры.", 422)
                g["goal_setting"] = goal_setting
            if start_player_id is not _UNSET:
                if start_player_id in (None, ""):
                    g["start_player_id"] = None
                else:
                    p = self._find_player_opt_locked(str(start_player_id))
                    if p is None:
                        raise GameError("Выбранный первый игрок не найден.", 404)
                    g["start_player_id"] = p["id"]
            await self._commit_locked()

    async def join(self, name: str) -> dict[str, str]:
        async with self.lock:
            g = self.game
            if g["phase"] != "lobby":
                raise GameError(
                    "Игра уже началась — новые игроки не могут присоединиться. "
                    "Дождитесь следующей игры или попросите ведущего сбросить игру.",
                    409,
                )
            clean = " ".join(str(name or "").split())
            if len(clean) < 1:
                raise GameError("Введите имя.", 422)
            if len(clean) > 24:
                raise GameError("Имя не должно быть длиннее 24 символов.", 422)
            if len(g["players"]) >= MAX_PLAYERS:
                raise GameError(f"В игре уже максимальное число игроков ({MAX_PLAYERS}).", 409)
            for p in g["players"]:
                if p["name"].casefold() == clean.casefold():
                    raise GameError("Игрок с таким именем уже присоединился. Выберите другое имя.", 409)
            pid = f"p_{secrets.token_hex(3)}"
            while self._find_player_opt_locked(pid) is not None:
                pid = f"p_{secrets.token_hex(3)}"
            token = secrets.token_urlsafe(24)
            player = {
                "id": pid,
                "token": token,
                "name": clean,
                "joined_at": now_ms(),
                "expelled": False,
                "expulsion_order": None,
                "expelled_round": None,
                "cards": [],
            }
            g["players"].append(player)
            self._log_locked(f"Игрок {clean} присоединился к игре.", "join")
            await self._commit_locked()
            return {"token": token, "player_id": pid, "name": clean}

    async def leave_by_token(self, token: str | None) -> None:
        async with self.lock:
            p = self._find_by_token_locked(token)
            if p is None:
                raise GameError("Сессия игрока не найдена.", 401)
            if self.game["phase"] != "lobby":
                raise GameError("Нельзя выйти из игры после её начала.", 409)
            self._remove_player_locked(p)
            await self._commit_locked()

    async def admin_kick(self, player_id: str) -> None:
        async with self.lock:
            self._require_phase_locked("lobby")
            p = self._player_locked(player_id)
            self._remove_player_locked(p)
            await self._commit_locked()

    def _remove_player_locked(self, p: dict[str, Any]) -> None:
        self.game["players"] = [x for x in self.game["players"] if x["id"] != p["id"]]
        self.presence.pop(p["id"], None)
        if self.game.get("start_player_id") == p["id"]:
            self.game["start_player_id"] = None
        self._log_locked(f"Игрок {p['name']} удалён из лобби.", "join")

    async def reset(self, keep_players: bool = True) -> None:
        async with self.lock:
            # Старый watcher сам завершится: timer станет None.
            self._reset_state_locked(keep_players=keep_players)
            await self._commit_locked()

    # ------------------------------------------------------------------
    # Карты: раздача и вспомогательные функции
    # ------------------------------------------------------------------
    def _draw_unused_deck_card_locked(self, key: str) -> dict[str, Any]:
        used = self.game["used_deck_ids"].setdefault(key, [])
        used_set = set(used)
        pool = [c for c in self.decks.get(key, []) if c["id"] not in used_set]
        if not pool:
            raise GameError(f"Колода «{CATEGORY_LABELS.get(key, key)}» закончилась.", 409)
        card = random.choice(pool)
        used.append(card["id"])
        return copy.deepcopy(card)

    def _new_card_locked(self, key: str) -> dict[str, Any]:
        data = self._draw_unused_deck_card_locked(key)
        return {
            "uid": self._uid_locked("c"),
            "deck_id": data["id"],
            "key": data["key"],
            "category_label": data["category_label"],
            "title": data.get("title", ""),
            "text": data.get("text", ""),
            "is_special": key == "special",
            "opened": False,
            "opened_round": None,
            "opened_by": None,
            "played": False,
            "played_at": None,
            "discarded": False,
            "discarded_at": None,
        }

    def _plain_from_state_card_locked(self, card: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": card.get("deck_id", ""),
            "key": card["key"],
            "category_label": card["category_label"],
            "title": card.get("title", ""),
            "text": card.get("text", ""),
        }

    def _public_from_state_card_locked(self, card: dict[str, Any]) -> dict[str, Any]:
        return {
            "uid": card["uid"],
            "key": card["key"],
            "category_label": card["category_label"],
            "title": card.get("title", ""),
            "text": card.get("text", ""),
            "is_special": bool(card.get("is_special")),
            "played": bool(card.get("played")),
            "discarded": bool(card.get("discarded")),
            "opened": True,
            "opened_round": card.get("opened_round"),
        }

    def _admin_from_state_card_locked(self, card: dict[str, Any]) -> dict[str, Any]:
        out = dict(card)
        out["opened"] = bool(card.get("opened"))
        return out

    def _profession_card_locked(self, p: dict[str, Any]) -> dict[str, Any] | None:
        for c in p["cards"]:
            if c["key"] == "profession":
                return c
        return None

    def _profession_title_locked(self, player_id: str | None) -> str | None:
        p = self._find_player_opt_locked(player_id)
        if p is None:
            return None
        c = self._profession_card_locked(p)
        if c is not None and c.get("opened"):
            return c["title"]
        return None

    def _candidate_locked(self, player_id: str) -> dict[str, Any]:
        p = self._player_locked(player_id)
        prof = self._profession_title_locked(player_id)
        return {
            "id": p["id"],
            "name": p["name"],
            "profession": prof or "не раскрыта",
            "profession_open": prof is not None,
        }

    def _find_card_locked(self, p: dict[str, Any], card_uid: str) -> dict[str, Any]:
        for c in p["cards"]:
            if c["uid"] == card_uid:
                return c
        raise GameError("Карта не найдена.", 404)

    def _find_bunker_locked(self, bunker_uid: str) -> dict[str, Any]:
        for b in self.game["bunker"]:
            if b["uid"] == bunker_uid:
                return b
        raise GameError("Карта Бункера не найдена.", 404)

    @staticmethod
    def _closed_character_cards(p: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            c
            for c in p["cards"]
            if not c.get("is_special") and not c.get("opened") and not c.get("discarded")
        ]

    def _order_ids_locked(self) -> list[str]:
        return [p["id"] for p in self.game["players"]]

    def _order_from_locked(self, anchor_id: str | None, subset_ids: list[str] | None = None) -> list[str]:
        order = self._order_ids_locked()
        if anchor_id in order:
            idx = order.index(anchor_id)
            seq = order[idx:] + order[:idx]
        else:
            seq = order
        if subset_ids is not None:
            sub = set(subset_ids)
            seq = [x for x in seq if x in sub]
        return seq

    def _next_alive_after_locked(self, player_id: str | None, *, wrap_self: bool = False) -> str | None:
        order = self._order_ids_locked()
        if not order:
            return None
        idx = order.index(player_id) if player_id in order else -1
        for step in range(1, len(order)):
            cand = self._player_locked(order[(idx + step) % len(order)])
            if not cand["expelled"]:
                return cand["id"]
        if wrap_self and player_id in order:
            p = self._player_locked(player_id)
            if not p["expelled"]:
                return player_id
        return None

    def _ensure_alive_leader_locked(self) -> str:
        g = self.game
        leader = self._find_player_opt_locked(g["round_leader_id"])
        if leader is not None and not leader["expelled"]:
            return leader["id"]
        nxt = self._next_alive_after_locked(g["round_leader_id"], wrap_self=False)
        if nxt is None:
            alive = self._alive_ids_locked()
            if not alive:
                raise GameError("В игре не осталось неизгнанных игроков.", 409)
            nxt = alive[0]
        g["round_leader_id"] = nxt
        return nxt

    # ------------------------------------------------------------------
    # Старт игры
    # ------------------------------------------------------------------
    async def start_game(self) -> None:
        async with self.lock:
            g = self.game
            self._require_phase_locked("lobby")
            n = len(g["players"])
            if n < MIN_PLAYERS:
                raise GameError(
                    f"Для старта нужно минимум {MIN_PLAYERS} игрока: по таблице раундов игра "
                    f"рассчитана на {MIN_PLAYERS}–{MAX_PLAYERS} игроков. Сейчас присоединилось: {n}.",
                    409,
                )
            if n > MAX_PLAYERS:
                raise GameError(f"Максимум игроков — {MAX_PLAYERS}.", 409)

            mode = g["mode"] if g["mode"] in ("basic", "story") else "basic"
            goal_setting = g["goal_setting"] if g["goal_setting"] in ("auto", "salvation", "rebirth") else "auto"
            goal = goal_setting
            if goal == "auto":
                goal = "salvation" if n <= 7 else "rebirth"

            g["used_deck_ids"] = {}
            g["mode"] = mode
            g["goal"] = goal
            g["player_count"] = n
            g["table"] = copy.deepcopy(ROUND_TABLE[n])

            # Раздаём карты: по 1 из Профессии, Биологии, Здоровья, Хобби, Багажа, Фактов
            # и 1 карту Особых условий (всего 7 карт в руке).
            for p in g["players"]:
                p["expelled"] = False
                p["expulsion_order"] = None
                p["expelled_round"] = None
                p["cards"] = []
                for key in CHARACTER_CATEGORIES:
                    p["cards"].append(self._new_card_locked(key))
                p["cards"].append(self._new_card_locked("special"))

            catastrophe = self._draw_unused_deck_card_locked("catastrophe")
            g["catastrophe"] = catastrophe

            g["bunker"] = []
            for i in range(BUNKER_CARDS):
                g["bunker"].append(
                    {
                        "uid": f"b{i + 1}",
                        "card": self._draw_unused_deck_card_locked("bunker"),
                        "opened": False,
                        "opened_round": None,
                        "opened_by": None,
                        "discarded": False,
                    }
                )

            g["round"] = 1
            g["votes_done_in_round"] = 0
            g["votes_in_round"] = int(g["table"]["votes"][0])
            g["round_completed"] = []
            g["round_opened"] = {}
            g["current_speaker_id"] = None
            g["catastrophe"] = catastrophe
            g["timer"] = None
            g["voting"] = None
            g["tie"] = None
            g["last_vote"] = None
            g["vote_history"] = []
            g["last_expelled_id"] = None
            g["special_events"] = []
            g["finale"] = None
            g["result"] = None

            start_id = g.get("start_player_id")
            if self._find_player_opt_locked(start_id) is None:
                start_id = g["players"][0]["id"]
            g["round_leader_id"] = start_id
            g["started_at"] = now_ms()
            g["phase"] = "explore"

            mode_label = "Базовый режим" if mode == "basic" else "История выживания"
            goal_label = "Спасение" if goal == "salvation" else "Возрождение"
            self._log_locked(
                f"Игра началась! Игроков: {n}. Режим: «{mode_label}», цель: «{goal_label}». "
                f"Карты розданы, открыта Катастрофа «{catastrophe['title']}».",
                "phase",
            )
            self._log_locked(
                f"Раунд 1 из {MAX_ROUNDS}. Исследование бункера: активный игрок — "
                f"{self._player_locked(start_id)['name']}.",
                "phase",
            )
            await self._commit_locked()

    # ------------------------------------------------------------------
    # Таймеры
    # ------------------------------------------------------------------
    def _clear_timer_locked(self) -> None:
        self.game["timer"] = None

    def _set_timer_locked(self, kind: str, label: str, seconds: float) -> None:
        self._timer_seq += 1
        tid = self._timer_seq
        dur = int(round(seconds * 1000))
        t = now_ms()
        self.game["timer"] = {
            "id": tid,
            "kind": kind,
            "label": label,
            "duration_ms": dur,
            "ends_at": t + dur,
            "paused": False,
            "remaining_ms": None,
        }
        task = asyncio.create_task(self._watch_timer(tid))
        self._timer_tasks.add(task)
        task.add_done_callback(self._timer_tasks.discard)

    async def _watch_timer(self, timer_id: int) -> None:
        try:
            while True:
                await asyncio.sleep(0.1)
                async with self.lock:
                    t = self.game.get("timer")
                    if not t or t["id"] != timer_id:
                        return
                    if t.get("paused"):
                        continue
                    if now_ms() >= int(t["ends_at"]):
                        await self._expire_timer_locked(timer_id)
                        await self._commit_locked()
                        return
        except asyncio.CancelledError:
            return

    async def _expire_timer_locked(self, timer_id: int) -> None:
        g = self.game
        t = g.get("timer")
        if not t or t["id"] != timer_id:
            return
        kind = t["kind"]
        if kind == "speaker" and g["phase"] == "opening":
            cur = g.get("current_speaker_id")
            self._log_locked("Время выступления вышло.", "timer")
            if cur:
                p = self._find_player_opt_locked(cur)
                if p is not None and not p["expelled"]:
                    self._auto_open_for_speaker_locked(p, reason="timeout")
            self._advance_speaker_locked()
        elif kind == "discussion" and g["phase"] == "discussion":
            self._log_locked("Время общего обсуждения вышло — начинается голосование.", "timer")
            self._start_voting_locked()
        elif kind == "tie_defense" and g["phase"] == "tie_defense":
            self._log_locked("Время защиты кандидата вышло.", "timer")
            self._next_tie_defense_locked()
        else:
            self._clear_timer_locked()

    async def extend_timer(self, seconds: int) -> None:
        async with self.lock:
            t = self.game.get("timer")
            if not t:
                raise GameError("Сейчас нет активного таймера, который можно продлить.", 409)
            try:
                seconds = int(seconds)
            except (TypeError, ValueError):
                raise GameError("Некорректное число секунд.", 422)
            if seconds < 1 or seconds > 3600:
                raise GameError("Можно продлить таймер от 1 до 3600 секунд.", 422)
            add = seconds * 1000
            t["duration_ms"] = int(t.get("duration_ms", 0)) + add
            if t.get("paused"):
                t["remaining_ms"] = int(t.get("remaining_ms") or 0) + add
            else:
                t["ends_at"] = max(now_ms(), int(t["ends_at"])) + add
            self._log_locked(f"Ведущий продлил время «{t['label']}» на {seconds} сек.", "timer")
            await self._commit_locked()

    async def pause_timer(self) -> None:
        async with self.lock:
            t = self.game.get("timer")
            if not t:
                raise GameError("Сейчас нет активного таймера.", 409)
            if not t.get("paused"):
                t["remaining_ms"] = max(0, int(t["ends_at"]) - now_ms())
                t["paused"] = True
                self._log_locked(f"Таймер «{t['label']}» поставлен на паузу.", "timer")
            await self._commit_locked()

    async def resume_timer(self) -> None:
        async with self.lock:
            t = self.game.get("timer")
            if not t:
                raise GameError("Сейчас нет активного таймера.", 409)
            if t.get("paused"):
                t["ends_at"] = now_ms() + int(t.get("remaining_ms") or 0)
                t["paused"] = False
                t["remaining_ms"] = None
                self._log_locked(f"Таймер «{t['label']}» возобновлён.", "timer")
            await self._commit_locked()

    # ------------------------------------------------------------------
    # Исследование бункера и круг открытия карт
    # ------------------------------------------------------------------
    async def open_bunker(self, player_id: str, bunker_uid: str) -> None:
        async with self.lock:
            g = self.game
            self._require_phase_locked("explore")
            p = self._player_locked(player_id)
            if p["expelled"]:
                raise GameError("Изгнанные игроки не исследуют бункер и не открывают карты.", 409)
            leader = self._ensure_alive_leader_locked()
            if player_id != leader:
                raise GameError(
                    f"Сейчас бункер исследует игрок {self._player_locked(leader)['name']}.", 409
                )
            b = self._find_bunker_locked(bunker_uid)
            if b.get("opened") or b.get("discarded"):
                raise GameError("Эта карта Бункера уже открыта.", 409)
            b["opened"] = True
            b["opened_round"] = g["round"]
            b["opened_by"] = "player"
            self._log_locked(
                f"{p['name']} открывает карту Бункера «{b['card']['title']}».", "card"
            )
            self._begin_opening_locked()
            await self._commit_locked()

    def _begin_opening_locked(self) -> None:
        g = self.game
        leader = self._ensure_alive_leader_locked()
        g["phase"] = "opening"
        g["current_speaker_id"] = leader
        g["round_completed"] = []
        self._set_timer_locked(
            "speaker", f"Выступление: {self._player_locked(leader)['name']}", SPEAKER_SECONDS
        )
        self._log_locked(
            f"Круг открытия карт. Выступает {self._player_locked(leader)['name']} (30 сек).",
            "phase",
        )

    async def skip_explore(self) -> None:
        async with self.lock:
            self._require_phase_locked("explore")
            self._begin_opening_locked()
            await self._commit_locked()

    def _speaker_requirement_met_locked(self, player_id: str) -> bool:
        g = self.game
        if player_id in g["round_opened"]:
            return True
        if g["round"] == 1:
            p = self._find_player_opt_locked(player_id)
            if p is not None:
                prof = self._profession_card_locked(p)
                # Если профессию открыл ведущий, требование 1-го раунда уже выполнено.
                if prof is not None and prof.get("opened"):
                    return True
        return False

    async def open_card(self, player_id: str, card_uid: str) -> None:
        async with self.lock:
            g = self.game
            self._require_phase_locked("opening")
            p = self._player_locked(player_id)
            if p["expelled"]:
                raise GameError("Изгнанные игроки не открывают карты до финала.", 409)
            if g.get("current_speaker_id") != player_id:
                cur = self._find_player_opt_locked(g.get("current_speaker_id"))
                raise GameError(
                    f"Сейчас не ваш ход. Выступает {cur['name'] if cur else 'другой игрок'}.", 409
                )
            card = self._find_card_locked(p, card_uid)
            if card.get("is_special"):
                raise GameError("Карты Особых условий не открываются в круге открытия — их разыгрывают по тексту.", 409)
            if card.get("discarded"):
                raise GameError("Эта карта сброшена и не может быть открыта.", 409)
            if card.get("opened"):
                raise GameError("Эта карта уже открыта.", 409)
            if player_id in g["round_opened"]:
                raise GameError("Вы уже открыли карту в этом раунде. Завершите выступление.", 409)
            if g["round"] == 1 and card["key"] != "profession":
                prof = self._profession_card_locked(p)
                if prof is not None and not prof.get("opened"):
                    raise GameError("В 1-м раунде необходимо открыть карту Профессии.", 409)
            card["opened"] = True
            card["opened_round"] = g["round"]
            card["opened_by"] = "player"
            g["round_opened"][player_id] = card_uid
            self._log_locked(
                f"{p['name']} открывает карту «{card['category_label']}: {card['title']}».",
                "card",
            )
            await self._commit_locked()

    async def end_turn(self, player_id: str) -> None:
        async with self.lock:
            g = self.game
            self._require_phase_locked("opening")
            if g.get("current_speaker_id") != player_id:
                raise GameError("Сейчас не ваш ход.", 409)
            p = self._player_locked(player_id)
            if p["expelled"]:
                raise GameError("Изгнанные игроки не выступают.", 409)
            if not self._speaker_requirement_met_locked(player_id):
                raise GameError(
                    "Сначала откройте карту (в 1-м раунде — карту Профессии), затем завершите выступление.",
                    409,
                )
            self._log_locked(f"{p['name']} завершает выступление.", "phase")
            self._advance_speaker_locked()
            await self._commit_locked()

    async def admin_finish_turn(self) -> None:
        async with self.lock:
            g = self.game
            self._require_phase_locked("opening")
            cur = g.get("current_speaker_id")
            if not cur:
                self._advance_speaker_locked()
            else:
                p = self._find_player_opt_locked(cur)
                if p is not None and not p["expelled"]:
                    self._auto_open_for_speaker_locked(p, reason="admin")
                self._advance_speaker_locked()
            await self._commit_locked()

    def _auto_open_for_speaker_locked(self, p: dict[str, Any], *, reason: str) -> dict[str, Any] | None:
        g = self.game
        pid = p["id"]
        if pid in g["round_opened"] or self._speaker_requirement_met_locked(pid):
            return None
        chosen: dict[str, Any] | None = None
        if g["round"] == 1:
            prof = self._profession_card_locked(p)
            if prof is not None and not prof.get("opened") and not prof.get("discarded"):
                chosen = prof
        else:
            closed = self._closed_character_cards(p)
            if closed:
                chosen = random.choice(closed)
        if chosen is None:
            return None
        chosen["opened"] = True
        chosen["opened_round"] = g["round"]
        chosen["opened_by"] = "timeout" if reason == "timeout" else "admin"
        g["round_opened"][pid] = chosen["uid"]
        prefix = "Время вышло" if reason == "timeout" else "Ведущий завершает ход"
        self._log_locked(
            f"{prefix}: {p['name']} — карта «{chosen['category_label']}: {chosen['title']}» "
            f"открыта автоматически.",
            "card",
        )
        return chosen

    def _advance_speaker_locked(self) -> None:
        g = self.game
        if g["phase"] != "opening":
            return
        cur = g.get("current_speaker_id")
        completed: list[str] = g.setdefault("round_completed", [])
        if cur and cur not in completed:
            completed.append(cur)
        order = self._order_ids_locked()
        nxt: str | None = None
        if order:
            idx = order.index(cur) if cur in order else -1
            for step in range(1, len(order) + 1):
                cand = self._player_locked(order[(idx + step) % len(order)])
                if not cand["expelled"] and cand["id"] not in completed:
                    nxt = cand["id"]
                    break
        if nxt is not None:
            g["current_speaker_id"] = nxt
            self._set_timer_locked(
                "speaker", f"Выступление: {self._player_locked(nxt)['name']}", SPEAKER_SECONDS
            )
            self._log_locked(
                f"Выступает {self._player_locked(nxt)['name']} (30 сек).", "phase"
            )
            return
        # Круг завершён.
        g["current_speaker_id"] = None
        self._clear_timer_locked()
        self._log_locked("Круг открытия карт завершён.", "phase")
        self._after_opening_circle_locked()

    def _after_opening_circle_locked(self) -> None:
        g = self.game
        if g["votes_done_in_round"] < g["votes_in_round"]:
            self._start_discussion_locked()
        else:
            self._complete_round_locked()

    # ------------------------------------------------------------------
    # Обсуждение и голосование
    # ------------------------------------------------------------------
    def _start_discussion_locked(self) -> None:
        g = self.game
        g["phase"] = "discussion"
        g["voting"] = None
        g["tie"] = None
        g["current_speaker_id"] = None
        number = g["votes_done_in_round"] + 1
        total = g["votes_in_round"]
        self._set_timer_locked(
            "discussion",
            f"Общее обсуждение перед голосованием {number}/{total}",
            DISCUSSION_SECONDS,
        )
        extra = ""
        if g.get("last_expelled_id"):
            le = self._find_player_opt_locked(g["last_expelled_id"])
            if le is not None:
                extra = f" Голосуют неизгнанные и последний изгнанный — {le['name']}."
        self._log_locked(
            f"Общее обсуждение перед голосованием {number} из {total} (1 минута).{extra}",
            "phase",
        )

    async def admin_start_vote(self) -> None:
        async with self.lock:
            self._require_phase_locked("discussion")
            self._clear_timer_locked()
            self._start_voting_locked()
            await self._commit_locked()

    def _electorate_locked(self) -> list[str]:
        g = self.game
        alive = self._alive_ids_locked()
        ordered_alive = self._order_from_locked(g.get("round_leader_id"), alive)
        last_exp = g.get("last_expelled_id")
        if last_exp and last_exp not in ordered_alive and self._find_player_opt_locked(last_exp) is not None:
            ordered_alive.append(last_exp)
        return ordered_alive

    def _start_voting_locked(self, *, revote: bool = False, tie_candidates: list[str] | None = None) -> None:
        g = self.game
        self._clear_timer_locked()
        g["tie"] = None
        alive_order = self._order_from_locked(g.get("round_leader_id"), self._alive_ids_locked())
        if revote and tie_candidates is not None:
            tie_set = set(tie_candidates)
            candidates = [cid for cid in alive_order if cid in tie_set]
            # На всякий случай сохраняем порядок переданных кандидатов.
            for cid in tie_candidates:
                if cid not in candidates and self._find_player_opt_locked(cid) is not None:
                    candidates.append(cid)
        else:
            candidates = list(alive_order)
        electorate = list(alive_order)
        last_exp = g.get("last_expelled_id")
        if last_exp and last_exp not in electorate and self._find_player_opt_locked(last_exp) is not None:
            electorate.append(last_exp)
        self._vote_seq += 1
        g["voting"] = {
            "seq": self._vote_seq,
            "round": g["round"],
            "number": g["votes_done_in_round"] + 1,
            "total": g["votes_in_round"],
            "revote": bool(revote),
            "candidates": candidates,
            "electorate": electorate,
            "reveal_order": list(electorate),
            "ballots": {},
            "revealed": {},
            "reveal_index": 0,
            "phase": "collect",
        }
        g["phase"] = "voting"
        g["current_speaker_id"] = None
        kind = "Повторное голосование" if revote else "Голосование"
        self._log_locked(
            f"{kind} {g['voting']['number']} из {g['voting']['total']} в раунде {g['round']}. "
            f"Голосуют: {', '.join(self._player_locked(x)['name'] for x in electorate)}. "
            f"Кандидаты: {', '.join(self._player_locked(x)['name'] for x in candidates)}.",
            "vote",
        )

    def _ballot_info_locked(self, voter_id: str, target_id: str) -> dict[str, Any]:
        voter = self._player_locked(voter_id)
        target = self._player_locked(target_id)
        return {
            "voter_id": voter["id"],
            "voter_name": voter["name"],
            "target_id": target["id"],
            "target_name": target["name"],
            "target_profession": self._profession_title_locked(target_id) or "Профессия не раскрыта",
        }

    def _active_voter_locked(self, voter_id: str) -> bool:
        v = self.game.get("voting")
        return bool(v and voter_id in v.get("electorate", []))

    def _cast_vote_locked(self, voter_id: str, target_id: str) -> None:
        g = self.game
        if g["phase"] != "voting" or not g.get("voting"):
            raise GameError("Сейчас голосование не проводится.", 409)
        v = g["voting"]
        if v["phase"] != "collect":
            raise GameError("Бланки уже вскрываются — изменить голос нельзя.", 409)
        if voter_id not in v["electorate"]:
            raise GameError("Этот игрок не участвует в голосовании.", 409)
        if target_id not in v["candidates"]:
            raise GameError("Этот игрок не является кандидатом на изгнание.", 409)
        v["ballots"][voter_id] = target_id
        if all(x in v["ballots"] for x in v["electorate"]):
            v["phase"] = "reveal"
            self._log_locked(
                "Все бюллетени заполнены. Игроки поочерёдно открывают свои бланки.", "vote"
            )

    async def cast_vote(self, player_id: str, target_id: str) -> None:
        async with self.lock:
            self._player_locked(player_id)
            self._cast_vote_locked(player_id, target_id)
            await self._commit_locked()

    async def admin_cast_vote(self, voter_id: str, target_id: str) -> None:
        async with self.lock:
            self._player_locked(voter_id)
            self._player_locked(target_id)
            self._cast_vote_locked(voter_id, target_id)
            self._log_locked(
                f"Ведущий заполнил бланк за игрока {self._player_locked(voter_id)['name']}.",
                "admin",
            )
            await self._commit_locked()

    def _current_revealer_vote_locked(self) -> str | None:
        v = self.game.get("voting")
        if not v or v.get("phase") != "reveal":
            return None
        idx = int(v.get("reveal_index", 0))
        order = v.get("reveal_order", [])
        if 0 <= idx < len(order):
            return order[idx]
        return None

    def _reveal_next_vote_locked(self, *, by_admin: bool, actor_id: str | None = None) -> None:
        g = self.game
        if g["phase"] != "voting" or not g.get("voting"):
            raise GameError("Сейчас голосование не проводится.", 409)
        v = g["voting"]
        if v["phase"] != "reveal":
            raise GameError("Ещё не все бюллетени заполнены.", 409)
        voter_id = self._current_revealer_vote_locked()
        if voter_id is None:
            self._resolve_vote_locked()
            return
        if not by_admin and actor_id != voter_id:
            raise GameError(
                f"Сейчас свой бланк открывает {self._player_locked(voter_id)['name']}.", 409
            )
        target_id = v["ballots"][voter_id]
        v["revealed"][voter_id] = target_id
        v["reveal_index"] = int(v["reveal_index"]) + 1
        info = self._ballot_info_locked(voter_id, target_id)
        self._log_locked(
            f"{info['voter_name']} открывает бланк и голосует против "
            f"{info['target_name']} ({info['target_profession']}).",
            "vote",
        )
        if int(v["reveal_index"]) >= len(v["reveal_order"]):
            self._resolve_vote_locked()

    async def reveal_vote(self, player_id: str) -> None:
        async with self.lock:
            self._player_locked(player_id)
            self._reveal_next_vote_locked(by_admin=False, actor_id=player_id)
            await self._commit_locked()

    async def admin_reveal_vote(self) -> None:
        async with self.lock:
            self._reveal_next_vote_locked(by_admin=True)
            await self._commit_locked()

    async def admin_reveal_all_votes(self) -> None:
        async with self.lock:
            g = self.game
            if g["phase"] != "voting" or not g.get("voting"):
                raise GameError("Сейчас голосование не проводится.", 409)
            if g["voting"]["phase"] != "reveal":
                raise GameError("Ещё не все бюллетени заполнены.", 409)
            guard = 0
            while g["phase"] == "voting" and g.get("voting") and g["voting"]["phase"] == "reveal" and guard < 100:
                self._reveal_next_vote_locked(by_admin=True)
                guard += 1
            await self._commit_locked()

    def _vote_result_base_locked(self, v: dict[str, Any]) -> dict[str, Any]:
        g = self.game
        counts = Counter(v["ballots"].values())
        ballots = [
            self._ballot_info_locked(voter, v["ballots"][voter])
            for voter in v["reveal_order"]
            if voter in v["revealed"]
        ]
        tally: list[dict[str, Any]] = []
        for cid in v["candidates"]:
            p = self._find_player_opt_locked(cid)
            if p is None:
                continue
            tally.append(
                {
                    "target_id": cid,
                    "target_name": p["name"],
                    "target_profession": self._profession_title_locked(cid) or "Профессия не раскрыта",
                    "votes": int(counts.get(cid, 0)),
                }
            )
        tally.sort(key=lambda x: (-x["votes"], v["candidates"].index(x["target_id"])))
        max_votes = tally[0]["votes"] if tally else 0
        tied = [t["target_id"] for t in tally if t["votes"] == max_votes and max_votes > 0]
        return {
            "id": f"vote_{v['seq']}",
            "round": v["round"],
            "number": v["number"],
            "total": v["total"],
            "revote": bool(v["revote"]),
            "ballots": ballots,
            "tally": tally,
            "max_votes": max_votes,
            "tied": tied,
            "resolved_at": None,
        }

    def _resolve_vote_locked(self) -> None:
        g = self.game
        v = g.get("voting")
        if not v:
            return
        base = self._vote_result_base_locked(v)
        tied = base["tied"]
        if len(tied) == 1:
            self._expel_from_vote_locked(tied[0], method="majority", tie_break_lot=False, base=base)
            return
        if not tied:
            raise GameError("Не удалось определить итоги голосования.", 409)
        if v["revote"]:
            # Повторное голосование снова дало ничью — жребий по картам Профессий.
            target = random.choice(tied)
            self._log_locked(
                "Повторное голосование снова дало ничью. Карты Профессий перемешаны, "
                f"жребий выпал на {self._player_locked(target)['name']}.",
                "vote",
            )
            self._expel_from_vote_locked(target, method="lot", tie_break_lot=True, base=base)
            return
        # Первая ничья — защита кандидатов и повторное голосование.
        self._start_tie_defense_locked(tied, base)

    def _start_tie_defense_locked(self, tied: list[str], base: dict[str, Any]) -> None:
        g = self.game
        g["voting"] = None
        g["phase"] = "tie_defense"
        g["tie"] = {
            "candidates": list(tied),
            "index": 0,
            "candidate_id": tied[0],
            "base_result": base,
        }
        self._set_timer_locked(
            "tie_defense",
            f"Защита кандидата: {self._player_locked(tied[0])['name']}",
            TIE_DEFENSE_SECONDS,
        )
        names = ", ".join(self._player_locked(x)["name"] for x in tied)
        self._log_locked(
            f"Ничья при голосовании: {names}. Кандидатам даётся по 30 секунд на защиту, "
            "затем проводится повторное голосование только среди них. Первым защищается "
            f"{self._player_locked(tied[0])['name']}.",
            "vote",
        )

    def _next_tie_defense_locked(self) -> None:
        g = self.game
        tie = g.get("tie")
        if not tie:
            return
        idx = int(tie["index"]) + 1
        if idx < len(tie["candidates"]):
            tie["index"] = idx
            tie["candidate_id"] = tie["candidates"][idx]
            p = self._player_locked(tie["candidate_id"])
            self._set_timer_locked(
                "tie_defense", f"Защита кандидата: {p['name']}", TIE_DEFENSE_SECONDS
            )
            self._log_locked(f"Защищается {p['name']} (30 сек).", "vote")
            return
        candidates = list(tie["candidates"])
        g["tie"] = None
        self._start_voting_locked(revote=True, tie_candidates=candidates)

    async def end_tie_defense(self, player_id: str) -> None:
        async with self.lock:
            g = self.game
            self._require_phase_locked("tie_defense")
            tie = g.get("tie")
            if not tie:
                raise GameError("Сейчас никто не защищается.", 409)
            if tie["candidate_id"] != player_id:
                raise GameError("Сейчас защищается другой кандидат.", 409)
            self._log_locked(
                f"{self._player_locked(player_id)['name']} завершает защиту.", "vote"
            )
            self._next_tie_defense_locked()
            await self._commit_locked()

    async def admin_end_tie_defense(self) -> None:
        async with self.lock:
            self._require_phase_locked("tie_defense")
            self._next_tie_defense_locked()
            await self._commit_locked()

    def _expel_from_vote_locked(
        self, target_id: str, *, method: str, tie_break_lot: bool, base: dict[str, Any]
    ) -> None:
        g = self.game
        target = self._player_locked(target_id)
        g["votes_done_in_round"] += 1
        expelled_before = sum(1 for p in g["players"] if p["expelled"])
        target["expelled"] = True
        target["expulsion_order"] = expelled_before + 1
        target["expelled_round"] = g["round"]
        g["last_expelled_id"] = target["id"]

        result = copy.deepcopy(base)
        result["expelled_id"] = target["id"]
        result["expelled_name"] = target["name"]
        result["method"] = method
        result["tie_break_lot"] = bool(tie_break_lot)
        if tie_break_lot:
            result["note"] = "Повторное голосование дало ничью — жребий по картам Профессий."
        elif result.get("revote"):
            result["note"] = "Избран большинством голосов при повторном голосовании."
        else:
            result["note"] = "Избран большинством голосов."
        result["resolved_at"] = now_ms()
        g["last_vote"] = result
        g["vote_history"].append(copy.deepcopy(result))
        g["voting"] = None
        g["tie"] = None
        self._clear_timer_locked()
        self._log_locked(
            f"{target['name']} изгнан(а) по итогам голосования ({result['note']}) и больше не открывает карты до финала.",
            "expel",
        )
        if g["votes_done_in_round"] < g["votes_in_round"]:
            self._start_discussion_locked()
        else:
            self._complete_round_locked()

    async def admin_manual_expel(self, player_id: str, note: str | None = None) -> None:
        """Экстренное изгнание ведущим вне процедуры голосования."""
        async with self.lock:
            g = self.game
            self._require_phase_locked("explore", "opening", "discussion")
            target = self._player_locked(player_id)
            if target["expelled"]:
                raise GameError("Игрок уже изгнан.", 409)
            alive_others = [p for p in self._alive_locked() if p["id"] != player_id]
            if not alive_others:
                raise GameError("Нельзя изгнать последнего неизгнанного игрока.", 409)
            expelled_before = sum(1 for p in g["players"] if p["expelled"])
            target["expelled"] = True
            target["expulsion_order"] = expelled_before + 1
            target["expelled_round"] = g["round"]
            g["last_expelled_id"] = target["id"]
            reason = f" Причина: {note.strip()}" if note and note.strip() else ""
            self._log_locked(
                f"Ведущий изгнал игрока {target['name']} вне голосования.{reason}", "admin"
            )
            if g["phase"] == "opening" and g.get("current_speaker_id") == player_id:
                self._advance_speaker_locked()
            if g["phase"] == "explore" and g.get("round_leader_id") == player_id:
                nxt = self._next_alive_after_locked(player_id, wrap_self=False)
                if nxt is None:
                    nxt = alive_others[0]["id"]
                g["round_leader_id"] = nxt
            await self._commit_locked()

    # ------------------------------------------------------------------
    # Завершение раунда и переход к новому раунду
    # ------------------------------------------------------------------
    def _complete_round_locked(self) -> None:
        g = self.game
        self._clear_timer_locked()
        g["current_speaker_id"] = None
        g["voting"] = None
        g["tie"] = None
        if g["round"] >= MAX_ROUNDS:
            self._start_finale_locked()
            return
        old_leader = g.get("round_leader_id")
        nxt_leader = self._next_alive_after_locked(old_leader, wrap_self=True)
        if nxt_leader is None:
            alive = self._alive_ids_locked()
            if not alive:
                raise GameError("В игре не осталось неизгнанных игроков.", 409)
            nxt_leader = alive[0]
        g["round"] += 1
        g["round_leader_id"] = nxt_leader
        g["round_completed"] = []
        g["round_opened"] = {}
        g["votes_done_in_round"] = 0
        g["votes_in_round"] = int(g["table"]["votes"][g["round"] - 1])
        g["phase"] = "explore"
        self._log_locked(
            f"Раунд {g['round']} из {MAX_ROUNDS}. Исследование бункера: активный игрок — "
            f"{self._player_locked(nxt_leader)['name']}. "
            f"Голосований в раунде: {g['votes_in_round']}.",
            "phase",
        )

    # ------------------------------------------------------------------
    # Особые условия
    # ------------------------------------------------------------------
    async def play_special(self, player_id: str, card_uid: str) -> None:
        async with self.lock:
            g = self.game
            if g["phase"] in ("lobby", "finished"):
                raise GameError("Сейчас нельзя разыгрывать Особые условия.", 409)
            p = self._player_locked(player_id)
            card = self._find_card_locked(p, card_uid)
            if not card.get("is_special"):
                raise GameError("Это не карта Особого условия.", 409)
            if card.get("discarded"):
                raise GameError("Эта карта сброшена.", 409)
            if card.get("played"):
                raise GameError("Это Особое условие уже разыграно.", 409)
            card["opened"] = True
            card["played"] = True
            card["played_at"] = now_ms()
            card["opened_by"] = "player"
            g["special_events"].append(
                {
                    "id": self._uid_locked("sp"),
                    "ts": card["played_at"],
                    "player_id": p["id"],
                    "player_name": p["name"],
                    "card_uid": card["uid"],
                    "title": card["title"],
                    "text": card["text"],
                }
            )
            self._log_locked(
                f"{p['name']} разыгрывает Особое условие «{card['title']}»: {card['text']}",
                "special",
            )
            await self._commit_locked()

    # ------------------------------------------------------------------
    # Админские действия с картами
    # ------------------------------------------------------------------
    async def admin_toggle_card(self, player_id: str, card_uid: str, opened: bool | None = None) -> None:
        async with self.lock:
            g = self.game
            if g["phase"] == "lobby":
                raise GameError("Игра ещё не началась — карты не розданы.", 409)
            p = self._player_locked(player_id)
            card = self._find_card_locked(p, card_uid)
            new_state = (not card.get("opened")) if opened is None else bool(opened)
            card["opened"] = new_state
            if new_state:
                card["opened_by"] = "admin"
            else:
                card["opened_by"] = "admin_closed"
            action = "открыл(а)" if new_state else "закрыл(а)"
            self._log_locked(
                f"Ведущий {action} карту «{card['category_label']}: {card['title']}» игрока {p['name']}.",
                "admin",
                admin_only=True,
            )
            await self._commit_locked()

    async def admin_replace_card(self, player_id: str, card_uid: str, opened: bool = True) -> None:
        """Заменяет карту игрока случайной картой той же колоды (для эффектов Особых условий)."""
        async with self.lock:
            g = self.game
            if g["phase"] == "lobby":
                raise GameError("Игра ещё не началась — карты не розданы.", 409)
            p = self._player_locked(player_id)
            card = self._find_card_locked(p, card_uid)
            key = card["key"]
            data = self._draw_unused_deck_card_locked(key)
            old_title = card["title"]
            card["deck_id"] = data["id"]
            card["category_label"] = data["category_label"]
            card["title"] = data.get("title", "")
            card["text"] = data.get("text", "")
            card["opened"] = bool(opened)
            card["opened_by"] = "admin" if opened else None
            card["opened_round"] = g["round"] if g["round"] and opened else None
            card["played"] = False
            card["played_at"] = None
            card["discarded"] = False
            card["discarded_at"] = None
            self._log_locked(
                f"Ведущий заменил карту «{CATEGORY_LABELS.get(key, key)}: {old_title}» игрока "
                f"{p['name']} на случайную карту из колоды: «{card['title']}».",
                "admin",
                admin_only=True,
            )
            await self._commit_locked()

    async def admin_discard_card(self, player_id: str, card_uid: str) -> None:
        async with self.lock:
            g = self.game
            if g["phase"] == "lobby":
                raise GameError("Игра ещё не началась — карты не розданы.", 409)
            p = self._player_locked(player_id)
            card = self._find_card_locked(p, card_uid)
            if card.get("discarded"):
                raise GameError("Карта уже сброшена.", 409)
            card["discarded"] = True
            card["discarded_at"] = now_ms()
            card["opened"] = True
            card["opened_by"] = "admin"
            self._log_locked(
                f"Ведущий сбросил карту «{card['category_label']}: {card['title']}» игрока {p['name']}.",
                "admin",
                admin_only=True,
            )
            await self._commit_locked()

    async def admin_toggle_bunker(self, bunker_uid: str, opened: bool | None = None) -> None:
        async with self.lock:
            g = self.game
            if g["phase"] == "lobby":
                raise GameError("Игра ещё не началась — карты Бункера не выложены.", 409)
            b = self._find_bunker_locked(bunker_uid)
            new_state = (not b.get("opened")) if opened is None else bool(opened)
            b["opened"] = new_state
            if new_state:
                b["opened_by"] = "admin"
                if b.get("opened_round") is None:
                    b["opened_round"] = g["round"]
                if g["phase"] == "explore":
                    self._log_locked(
                        f"Ведущий открывает карту Бункера «{b['card']['title']}» за активного игрока.",
                        "admin",
                        admin_only=True,
                    )
                    self._begin_opening_locked()
                    await self._commit_locked()
                    return
                self._log_locked(
                    f"Ведущий открыл карту Бункера «{b['card']['title']}».",
                    "admin",
                    admin_only=True,
                )
            else:
                b["opened_by"] = "admin_closed"
                self._log_locked(
                    f"Ведущий закрыл карту Бункера «{b['card']['title']}».",
                    "admin",
                    admin_only=True,
                )
            await self._commit_locked()

    async def admin_replace_bunker(self, bunker_uid: str, opened: bool = True) -> None:
        """Заменяет карту Бункера случайной из колоды (например, эффект «Включил свет»)."""
        async with self.lock:
            g = self.game
            if g["phase"] == "lobby":
                raise GameError("Игра ещё не началась — карты Бункера не выложены.", 409)
            b = self._find_bunker_locked(bunker_uid)
            data = self._draw_unused_deck_card_locked("bunker")
            old_title = b["card"]["title"]
            b["card"] = data
            b["opened"] = bool(opened)
            b["opened_by"] = "admin" if opened else None
            b["opened_round"] = g["round"] if g["round"] and opened else None
            self._log_locked(
                f"Ведущий заменил карту Бункера «{old_title}» на случайную из колоды: «{data['title']}».",
                "admin",
                admin_only=True,
            )
            await self._commit_locked()

    # ------------------------------------------------------------------
    # Финал: общее раскрытие карт
    # ------------------------------------------------------------------
    def _start_finale_locked(self) -> None:
        g = self.game
        self._clear_timer_locked()
        g["voting"] = None
        g["tie"] = None
        g["current_speaker_id"] = None
        # К финалу все 5 карт Бункера должны быть открыты.
        for b in g["bunker"]:
            if not b.get("opened") and not b.get("discarded"):
                b["opened"] = True
                b["opened_round"] = g["round"]
                b["opened_by"] = "finale"

        alive = self._alive_ids_locked()
        expelled_sorted = sorted(
            [p for p in g["players"] if p["expelled"]],
            key=lambda x: (x.get("expulsion_order") or 999, g["players"].index(x)),
        )
        expelled = [p["id"] for p in expelled_sorted]
        mode = g["mode"]
        f: dict[str, Any] = {
            "mode": mode,
            "stage": "reveal",
            "survivor_ids": alive,
            "expelled_ids": expelled,
            "reveal_order": list(alive) + list(expelled) if mode == "basic" else list(alive),
            "reveal_index": 0,
        }
        if mode == "story":
            f.update(
                {
                    "threats": [],
                    "expelled_threats": [],
                    "polls": [],
                    "poll_index": 0,
                    "bunker_usefulness": {
                        "characters": {pid: {} for pid in alive},
                        "cards": {b["uid"]: {} for b in g["bunker"]},
                    },
                    "expelled_usefulness": {pid: {} for pid in expelled},
                    "bunker_story": None,
                    "expelled_story": None,
                }
            )
        g["finale"] = f
        g["phase"] = "finale"
        seats = int(g["table"]["seats"]) if g.get("table") else None
        self._log_locked(
            f"Финал игры! В бункер попали: {', '.join(self._player_locked(x)['name'] for x in alive)} "
            f"(мест в бункере по таблице: {seats}). Изгнаны: "
            f"{', '.join(self._player_locked(x)['name'] for x in expelled) or 'никто'}.",
            "phase",
        )
        if mode == "basic":
            self._log_locked(
                "Базовый режим: попавшие в бункер и изгнанные поочерёдно раскрывают оставшиеся карты персонажей "
                "(карты Особых условий открывать не нужно).",
                "phase",
            )
        else:
            self._log_locked(
                "История выживания: попавшие в бункер поочерёдно раскрывают оставшиеся карты персонажей. "
                "Карты Особых условий открывать не нужно.",
                "phase",
            )
        self._advance_reveal_skip_locked()
        if self._current_revealer_id_locked() is None:
            self._finish_reveal_stage_locked()

    def _current_revealer_id_locked(self) -> str | None:
        f = self.game.get("finale")
        if not f:
            return None
        order = f.get("reveal_order", [])
        idx = int(f.get("reveal_index", 0))
        while idx < len(order):
            p = self._find_player_opt_locked(order[idx])
            if p is not None and self._closed_character_cards(p):
                f["reveal_index"] = idx
                return p["id"]
            idx += 1
        f["reveal_index"] = idx
        return None

    def _advance_reveal_skip_locked(self) -> str | None:
        return self._current_revealer_id_locked()

    def _open_remaining_cards_locked(self, p: dict[str, Any], *, by: str) -> int:
        opened = 0
        for c in p["cards"]:
            if not c.get("is_special") and not c.get("opened") and not c.get("discarded"):
                c["opened"] = True
                c["opened_by"] = by
                opened += 1
        return opened

    def _finish_reveal_stage_locked(self) -> None:
        g = self.game
        f = g.get("finale")
        if not f:
            return
        stage = f.get("stage")
        if stage == "reveal":
            if f["mode"] == "basic":
                f["stage"] = "decision"
                self._log_locked(
                    "Все оставшиеся карты персонажей раскрыты. Ведущий объявляет итог финала.",
                    "finale",
                )
            else:
                f["stage"] = "bunker_threat"
                self._log_locked(
                    "Карты персонажей в бункере раскрыты. Ведущий открывает 1 случайную карту Угрозы.",
                    "finale",
                )
        elif stage == "expelled_reveal":
            self._after_expelled_reveal_locked()

    async def finale_reveal_current(self, player_id: str) -> None:
        async with self.lock:
            g = self.game
            f = g.get("finale")
            if g["phase"] != "finale" or not f or f.get("stage") not in ("reveal", "expelled_reveal"):
                raise GameError("Сейчас не время раскрывать оставшиеся карты.", 409)
            cur = self._current_revealer_id_locked()
            if cur is None:
                self._finish_reveal_stage_locked()
                await self._commit_locked()
                return
            if cur != player_id:
                raise GameError(
                    f"Сейчас свои оставшиеся карты раскрывает {self._player_locked(cur)['name']}.", 409
                )
            p = self._player_locked(player_id)
            cnt = self._open_remaining_cards_locked(p, by="finale")
            f["reveal_index"] = int(f.get("reveal_index", 0)) + 1
            self._log_locked(
                f"{p['name']} раскрывает оставшиеся карты персонажей ({cnt} шт.).", "finale"
            )
            if self._current_revealer_id_locked() is None:
                self._finish_reveal_stage_locked()
            await self._commit_locked()

    async def admin_finale_reveal_current(self) -> None:
        async with self.lock:
            g = self.game
            f = g.get("finale")
            if g["phase"] != "finale" or not f or f.get("stage") not in ("reveal", "expelled_reveal"):
                raise GameError("Сейчас не время раскрывать оставшиеся карты.", 409)
            cur = self._current_revealer_id_locked()
            if cur is None:
                self._finish_reveal_stage_locked()
            else:
                p = self._player_locked(cur)
                cnt = self._open_remaining_cards_locked(p, by="finale")
                f["reveal_index"] = int(f.get("reveal_index", 0)) + 1
                self._log_locked(
                    f"Ведущий раскрывает оставшиеся карты игрока {p['name']} ({cnt} шт.).", "finale"
                )
                if self._current_revealer_id_locked() is None:
                    self._finish_reveal_stage_locked()
            await self._commit_locked()

    async def admin_finale_reveal_all(self) -> None:
        async with self.lock:
            g = self.game
            f = g.get("finale")
            if g["phase"] != "finale" or not f or f.get("stage") not in ("reveal", "expelled_reveal"):
                raise GameError("Сейчас не время раскрывать оставшиеся карты.", 409)
            total = 0
            stage = f.get("stage")
            # Открываем карты только тех, чья сейчас очередь по правилам:
            # в «Истории выживания» на этапе reveal это попавшие в бункер,
            # карты изгнанных остаются закрытыми до части II (expelled_reveal).
            order = f.get("reveal_order", [])
            target_ids = order[int(f.get("reveal_index", 0)):] if stage == "reveal" else order
            seen: set[str] = set()
            for pid in target_ids:
                if pid in seen:
                    continue
                seen.add(pid)
                p = self._find_player_opt_locked(pid)
                if p is not None:
                    total += self._open_remaining_cards_locked(p, by="finale")
            self._log_locked(
                f"Ведущий раскрывает оставшиеся карты персонажей ({total} шт.).", "finale"
            )
            f["reveal_index"] = len(order)
            self._finish_reveal_stage_locked()
            await self._commit_locked()

    # ------------------------------------------------------------------
    # История выживания: угрозы, опросы полезности, стопки истории
    # ------------------------------------------------------------------
    def _active_poll_locked(self) -> dict[str, Any] | None:
        f = self.game.get("finale")
        if not f or f.get("mode") != "story":
            return None
        polls = f.get("polls", [])
        idx = int(f.get("poll_index", 0))
        if 0 <= idx < len(polls) and not polls[idx].get("resolved"):
            return polls[idx]
        return None

    def _new_poll_locked(
        self,
        *,
        group: str,
        kind: str,
        target_id: str,
        target_label: str,
        against_key: str,
        against_label: str,
    ) -> dict[str, Any]:
        self._poll_seq += 1
        if kind.endswith("character"):
            question = f"Полезен ли персонаж {target_label} против: {against_label}?"
        else:
            question = f"Полезна ли карта Бункера {target_label} против: {against_label}?"
        return {
            "id": f"poll_{self._poll_seq}",
            "group": group,
            "kind": kind,
            "target_id": target_id,
            "target_label": target_label,
            "against_key": against_key,
            "against_label": against_label,
            "question": question,
            "votes": {},
            "resolved": False,
            "useful": None,
        }

    async def admin_finale_draw_threat(self) -> None:
        async with self.lock:
            g = self.game
            f = g.get("finale")
            if g["phase"] != "finale" or not f or f.get("mode") != "story" or f.get("stage") != "bunker_threat":
                raise GameError("Сейчас нельзя открыть Угрозу для бункера.", 409)
            pool = [c for c in self.decks["threat"] if c["id"] not in {t["id"] for t in f["threats"]}]
            if not pool:
                raise GameError("Колода Угроз закончилась.", 409)
            threat = copy.deepcopy(random.choice(pool))
            f["threats"].append(threat)
            self._log_locked(
                f"Открыта Угроза для бункера: «{threat['title']}».", "finale"
            )
            self._generate_bunker_polls_locked()
            await self._commit_locked()

    async def admin_finale_add_threat(self) -> None:
        """Дополнительная Угроза (например, эффект «Тайная угроза»)."""
        async with self.lock:
            g = self.game
            f = g.get("finale")
            if g["phase"] != "finale" or not f or f.get("mode") != "story" or f.get("stage") != "bunker_threat":
                raise GameError("Дополнительную Угрозу можно добавить до начала опросов о полезности.", 409)
            pool = [c for c in self.decks["threat"] if c["id"] not in {t["id"] for t in f["threats"]}]
            if not pool:
                raise GameError("Колода Угроз закончилась.", 409)
            threat = copy.deepcopy(random.choice(pool))
            f["threats"].append(threat)
            self._log_locked(
                f"Ведущий добавляет дополнительную Угрозу для бункера: «{threat['title']}».", "admin"
            )
            await self._commit_locked()

    def _generate_bunker_polls_locked(self) -> None:
        g = self.game
        f = g["finale"]
        first_index = len(f["polls"])
        against: list[tuple[str, str]] = [
            ("catastrophe", f"Катастрофа «{g['catastrophe']['title']}»")
        ]
        for i, th in enumerate(f["threats"]):
            against.append((f"threat{i}", f"Угроза «{th['title']}»"))
        for pid in f["survivor_ids"]:
            p = self._player_locked(pid)
            prof = self._profession_title_locked(pid) or "профессия не раскрыта"
            for key, label in against:
                f["polls"].append(
                    self._new_poll_locked(
                        group="bunker",
                        kind="bunker_character",
                        target_id=pid,
                        target_label=f"{p['name']} ({prof})",
                        against_key=key,
                        against_label=label,
                    )
                )
        for b in g["bunker"]:
            for key, label in against:
                f["polls"].append(
                    self._new_poll_locked(
                        group="bunker",
                        kind="bunker_card",
                        target_id=b["uid"],
                        target_label=f"«{b['card']['title']}»",
                        against_key=key,
                        against_label=label,
                    )
                )
        f["poll_index"] = first_index
        f["stage"] = "bunker_poll"
        self._log_locked(
            f"Голосование о полезности: {len(f['polls']) - first_index} вопросов. "
            "Голосуют все игроки, включая изгнанных; полезность подтверждается, если «за» хотя бы половина игроков.",
            "finale",
        )

    def _generate_expelled_polls_locked(self) -> None:
        g = self.game
        f = g["finale"]
        first_index = len(f["polls"])
        against: list[tuple[str, str]] = [
            ("catastrophe", f"Катастрофа «{g['catastrophe']['title']}»")
        ]
        for i, th in enumerate(f["expelled_threats"]):
            against.append((f"threat{i}", f"Угроза «{th['title']}»"))
        for pid in f["expelled_ids"]:
            p = self._player_locked(pid)
            prof = self._profession_title_locked(pid) or "профессия не раскрыта"
            for key, label in against:
                f["polls"].append(
                    self._new_poll_locked(
                        group="expelled",
                        kind="expelled_character",
                        target_id=pid,
                        target_label=f"{p['name']} ({prof})",
                        against_key=key,
                        against_label=label,
                    )
                )
        f["poll_index"] = first_index
        f["stage"] = "expelled_poll"
        self._log_locked(
            f"Изгнанные раскрыли карты. Голосование о их полезности: {len(f['polls']) - first_index} вопросов.",
            "finale",
        )

    async def admin_finale_resolve_poll(self, useful: bool | None = None) -> None:
        async with self.lock:
            g = self.game
            f = g.get("finale")
            poll = self._active_poll_locked()
            if g["phase"] != "finale" or not f or poll is None:
                raise GameError("Сейчас нет активного опроса о полезности.", 409)
            self._resolve_active_poll_locked(useful)
            await self._commit_locked()

    def _resolve_active_poll_locked(self, useful: bool | None) -> None:
        g = self.game
        f = g["finale"]
        poll = self._active_poll_locked()
        if poll is None:
            return
        n = len(g["players"])
        yes = sum(1 for v in poll["votes"].values() if v == "yes")
        no = sum(1 for v in poll["votes"].values() if v == "no")
        if useful is None:
            useful_bool = yes >= math.ceil(n / 2) and n > 0
        else:
            useful_bool = bool(useful)
        poll["resolved"] = True
        poll["useful"] = useful_bool
        if useful is None:
            how = "большинство/половина голосов"
        else:
            how = "решение ведущего"
        self._log_locked(
            f"{poll['question']} — {'ПОЛЕЗЕН' if useful_bool else 'НЕ ПОЛЕЗЕН'} "
            f"(за: {yes}, против: {no}, всего игроков: {n}; {how}).",
            "finale",
        )
        f["poll_index"] = int(f.get("poll_index", 0)) + 1
        next_poll = self._active_poll_locked()
        if next_poll is None:
            self._finish_poll_group_locked(poll["group"])

    async def vote_poll(self, player_id: str, value: str) -> None:
        async with self.lock:
            g = self.game
            f = g.get("finale")
            if g["phase"] != "finale" or not f or f.get("mode") != "story":
                raise GameError("Сейчас нет голосования о полезности.", 409)
            poll = self._active_poll_locked()
            if poll is None:
                raise GameError("Сейчас нет активного вопроса.", 409)
            self._player_locked(player_id)
            if value not in ("yes", "no"):
                raise GameError("Некорректный ответ.", 422)
            poll["votes"][player_id] = value
            if len(poll["votes"]) >= len(g["players"]):
                self._resolve_active_poll_locked(None)
            await self._commit_locked()

    def _finish_poll_group_locked(self, group: str) -> None:
        g = self.game
        f = g["finale"]
        if group == "bunker":
            for poll in f["polls"]:
                if poll["group"] != "bunker" or not poll.get("resolved"):
                    continue
                if poll["kind"] == "bunker_character":
                    f["bunker_usefulness"]["characters"].setdefault(poll["target_id"], {})[
                        poll["against_key"]
                    ] = bool(poll["useful"])
                elif poll["kind"] == "bunker_card":
                    f["bunker_usefulness"]["cards"].setdefault(poll["target_id"], {})[
                        poll["against_key"]
                    ] = bool(poll["useful"])
            self._build_bunker_story_locked()
        else:
            for poll in f["polls"]:
                if poll["group"] != "expelled" or not poll.get("resolved"):
                    continue
                f["expelled_usefulness"].setdefault(poll["target_id"], {})[
                    poll["against_key"]
                ] = bool(poll["useful"])
            self._build_expelled_story_locked()

    def _new_story_locked(self) -> dict[str, Any]:
        return {
            "deck": [],
            "revealed": [],
            "survived": [],
            "bunker_in_play": [],
            "spent_bunker": [],
            "pending": None,
            "unrevealed_died": [],
            "finished": False,
            "seq": 0,
        }

    def _story_push_reveal_locked(
        self,
        story: dict[str, Any],
        *,
        kind: str,
        card: dict[str, Any],
        outcome: str,
        player_id: str | None = None,
        bunker_uid: str | None = None,
        against_key: str | None = None,
        note: str | None = None,
    ) -> int:
        story["seq"] = int(story.get("seq", 0)) + 1
        entry: dict[str, Any] = {
            "seq": story["seq"],
            "kind": kind,
            "card": card,
            "outcome": outcome,
        }
        if player_id is not None:
            entry["player_id"] = player_id
            p = self._find_player_opt_locked(player_id)
            entry["player_name"] = p["name"] if p else ""
        if bunker_uid is not None:
            entry["bunker_uid"] = bunker_uid
        if against_key is not None:
            entry["against_key"] = against_key
        if note:
            entry["note"] = note
        story["revealed"].append(entry)
        return int(entry["seq"])

    def _find_story_reveal_locked(self, story: dict[str, Any], seq: int) -> dict[str, Any] | None:
        for e in story["revealed"]:
            if e.get("seq") == seq:
                return e
        return None

    def _profession_plain_locked(self, player_id: str) -> dict[str, Any]:
        p = self._player_locked(player_id)
        card = self._profession_card_locked(p)
        if card is None:
            raise GameError("У игрока нет карты Профессии.", 409)
        return self._plain_from_state_card_locked(card)

    def _build_bunker_story_locked(self) -> None:
        g = self.game
        f = g["finale"]
        story = self._new_story_locked()
        for pid in f["survivor_ids"]:
            story["deck"].append(
                {"kind": "profession", "player_id": pid, "card": self._profession_plain_locked(pid)}
            )
        for b in g["bunker"]:
            usefulness = f["bunker_usefulness"]["cards"].get(b["uid"], {})
            if any(bool(v) for v in usefulness.values()):
                story["deck"].append(
                    {"kind": "bunker", "bunker_uid": b["uid"], "card": copy.deepcopy(b["card"])}
                )
        story["deck"].append(
            {"kind": "catastrophe", "against_key": "catastrophe", "card": copy.deepcopy(g["catastrophe"])}
        )
        for i, th in enumerate(f["threats"]):
            story["deck"].append(
                {"kind": "threat", "against_key": f"threat{i}", "card": copy.deepcopy(th)}
            )
        random.shuffle(story["deck"])
        f["bunker_story"] = story
        f["stage"] = "bunker_story"
        lines = []
        for b in g["bunker"]:
            us = f["bunker_usefulness"]["cards"].get(b["uid"], {})
            if any(bool(v) for v in us.values()):
                lines.append(f"«{b['card']['title']}»")
        self._log_locked(
            f"Стопка истории бункера собрана: профессии попавших в бункер ({len(f['survivor_ids'])}), "
            f"полезные карты Бункера ({len(lines)}), Катастрофа и Угрозы ({len(f['threats'])}). "
            f"Всего карт: {len(story['deck'])}, стопка перемешана. Ведущий открывает карты по одной.",
            "finale",
        )

    def _build_expelled_story_locked(self) -> None:
        g = self.game
        f = g["finale"]
        if not f["expelled_ids"]:
            self._enter_decision_locked()
            return
        story = self._new_story_locked()
        for pid in f["expelled_ids"]:
            story["deck"].append(
                {"kind": "profession", "player_id": pid, "card": self._profession_plain_locked(pid)}
            )
        story["deck"].append(
            {"kind": "catastrophe", "against_key": "catastrophe", "card": copy.deepcopy(g["catastrophe"])}
        )
        for i, th in enumerate(f["expelled_threats"]):
            story["deck"].append(
                {"kind": "threat", "against_key": f"threat{i}", "card": copy.deepcopy(th)}
            )
        random.shuffle(story["deck"])
        f["expelled_story"] = story
        f["stage"] = "expelled_story"
        self._log_locked(
            f"Стопка истории изгнанных собрана: профессии ({len(f['expelled_ids'])}), Катастрофа и "
            f"Угрозы ({len(f['expelled_threats'])}). Всего карт: {len(story['deck'])}, стопка перемешана. "
            "Ведущий открывает карты по одной.",
            "finale",
        )

    def _after_expelled_reveal_locked(self) -> None:
        g = self.game
        f = g["finale"]
        if not f["expelled_ids"]:
            self._enter_decision_locked()
            return
        used_ids = {t["id"] for t in f["threats"]}
        pool = [c for c in self.decks["threat"] if c["id"] not in used_ids]
        count = min(2, len(pool))
        chosen = [copy.deepcopy(c) for c in random.sample(pool, count)] if count else []
        f["expelled_threats"] = chosen
        f["expelled_usefulness"] = {pid: {} for pid in f["expelled_ids"]}
        self._log_locked(
            "Изгнанные раскрыли все карты. Для их недостроенного бункера открыты Угрозы: "
            + (", ".join(f"«{t['title']}»" for t in chosen) if chosen else "колода пуста")
            + ".",
            "finale",
        )
        self._generate_expelled_polls_locked()

    async def admin_finale_story_draw(self) -> None:
        async with self.lock:
            g = self.game
            f = g.get("finale")
            if g["phase"] != "finale" or not f or f.get("mode") != "story":
                raise GameError("Сейчас нельзя открывать карту из стопки истории.", 409)
            stage = f.get("stage")
            if stage == "bunker_story":
                which = "bunker"
            elif stage == "expelled_story":
                which = "expelled"
            else:
                raise GameError("Сейчас нельзя открывать карту из стопки истории.", 409)
            self._story_draw_locked(which)
            await self._commit_locked()

    def _story_unrevealed_locked(self, which: str) -> list[str]:
        f = self.game["finale"]
        story = f[f"{which}_story"]
        participants = f["survivor_ids"] if which == "bunker" else f["expelled_ids"]
        return [pid for pid in participants if pid not in story["survived"]]

    def _story_finish_locked(self, which: str) -> None:
        g = self.game
        f = g["finale"]
        story = f[f"{which}_story"]
        story["finished"] = True
        story["pending"] = None
        story["unrevealed_died"] = self._story_unrevealed_locked(which)
        participants = f["survivor_ids"] if which == "bunker" else f["expelled_ids"]
        survived_names = ", ".join(self._player_locked(x)["name"] for x in story["survived"]) or "никто"
        died_names = ", ".join(self._player_locked(x)["name"] for x in story["unrevealed_died"]) or "никто"
        where = "бункере" if which == "bunker" else "группе изгнанных"
        self._log_locked(
            f"Стопка истории ({where}) завершена. Выжили: {survived_names}. Погибли: {died_names}.",
            "finale",
        )
        if which == "bunker":
            f["stage"] = "expelled_reveal"
            f["reveal_order"] = list(f["expelled_ids"])
            f["reveal_index"] = 0
            if not f["expelled_ids"]:
                self._enter_decision_locked()
                return
            self._log_locked(
                "Теперь изгнанные раскрывают все свои карты и узнают свою судьбу.", "finale"
            )
            if self._current_revealer_id_locked() is None:
                self._finish_reveal_stage_locked()
        else:
            self._enter_decision_locked()

    def _enter_decision_locked(self) -> None:
        g = self.game
        f = g["finale"]
        f["stage"] = "decision"
        self._log_locked(
            "История выживания завершена. Ведущий объявляет итог финала.", "finale"
        )

    def _after_story_step_locked(self, which: str) -> None:
        g = self.game
        f = g["finale"]
        story = f[f"{which}_story"]
        if story["pending"] is not None:
            return
        unrevealed = self._story_unrevealed_locked(which)
        if not unrevealed:
            self._story_finish_locked(which)
            return
        if not story["deck"]:
            self._story_finish_locked(which)
            return

    def _story_draw_locked(self, which: str) -> None:
        g = self.game
        f = g["finale"]
        story = f.get(f"{which}_story")
        if not story:
            raise GameError("Стопка истории ещё не собрана.", 409)
        if story.get("finished"):
            raise GameError("История уже завершена.", 409)
        if story.get("pending"):
            raise GameError("Сначала разрешите текущую Катастрофу/Угрозу.", 409)
        if not story["deck"]:
            self._story_finish_locked(which)
            return
        entry = story["deck"].pop(0)
        kind = entry["kind"]
        card = entry["card"]
        if kind == "profession":
            pid = entry["player_id"]
            if pid not in story["survived"]:
                story["survived"].append(pid)
            self._story_push_reveal_locked(
                story, kind="profession", card=card, outcome="survived", player_id=pid
            )
            self._log_locked(
                f"Стопка истории: карта персонажа {self._player_locked(pid)['name']} — ОН ВЫЖИЛ!",
                "finale",
            )
            self._after_story_step_locked(which)
            return
        if kind == "bunker":
            uid = entry["bunker_uid"]
            if uid not in story["bunker_in_play"]:
                story["bunker_in_play"].append(uid)
            self._story_push_reveal_locked(
                story,
                kind="bunker",
                card=card,
                outcome="in_play",
                bunker_uid=uid,
                note="Карта Бункера может пригодиться.",
            )
            self._log_locked(
                f"Стопка истории: карта Бункера «{card['title']}» — может пригодиться.", "finale"
            )
            self._after_story_step_locked(which)
            return

        # Катастрофа или Угроза.
        against_key = entry.get("against_key") or ("catastrophe" if kind == "catastrophe" else "threat0")
        label = (
            f"Катастрофа «{card['title']}»" if kind == "catastrophe" else f"Угроза «{card['title']}»"
        )
        useful_bunker: list[str] = []
        useful_chars: list[str] = []
        if which == "bunker":
            useful_bunker = [
                uid
                for uid in story["bunker_in_play"]
                if bool(f["bunker_usefulness"]["cards"].get(uid, {}).get(against_key))
            ]
            useful_chars = [
                pid
                for pid in story["survived"]
                if bool(f["bunker_usefulness"]["characters"].get(pid, {}).get(against_key))
            ]
        else:
            useful_chars = [
                pid
                for pid in story["survived"]
                if bool(f["expelled_usefulness"].get(pid, {}).get(against_key))
            ]
        seq = self._story_push_reveal_locked(
            story, kind=kind, card=copy.deepcopy(card), outcome="pending", against_key=against_key
        )
        if not useful_bunker and not useful_chars:
            rev = self._find_story_reveal_locked(story, seq)
            if rev is not None:
                rev["outcome"] = "unresolved"
                rev["note"] = "Полезных карт и персонажей нет."
            self._log_locked(
                f"Стопка истории: {label}! Полезных карт Бункера и персонажей нет — "
                "все ещё неоткрытые персонажи погибают.",
                "finale",
            )
            self._story_finish_locked(which)
            return
        story["pending"] = {
            "story": which,
            "kind": kind,
            "against_key": against_key,
            "card": copy.deepcopy(card),
            "label": label,
            "reveal_seq": seq,
            "useful_bunker_uids": useful_bunker,
            "useful_character_ids": useful_chars,
            "declined_character_ids": [],
        }
        if useful_bunker:
            self._log_locked(
                f"Стопка истории: {label}! Есть полезные карты Бункера — ведущий выбирает, какую потратить.",
                "finale",
            )
        else:
            names = ", ".join(self._player_locked(x)["name"] for x in useful_chars)
            self._log_locked(
                f"Стопка истории: {label}! Полезные персонажи: {names}. Владельцы решают, "
                "рискнуть ли персонажем, чтобы устранить угрозу.",
                "finale",
            )

    async def admin_finale_story_spend_bunker(self, bunker_uid: str) -> None:
        async with self.lock:
            g = self.game
            f = g.get("finale")
            if g["phase"] != "finale" or not f or f.get("mode") != "story":
                raise GameError("Сейчас нельзя потратить карту Бункера.", 409)
            story = f.get("bunker_story")
            pending = story.get("pending") if story else None
            if not story or not pending:
                raise GameError("Сейчас нет активной Катастрофы/Угрозы.", 409)
            if not pending.get("useful_bunker_uids"):
                raise GameError("Против этой угрозы нет полезных карт Бункера.", 409)
            if bunker_uid not in pending["useful_bunker_uids"]:
                raise GameError("Эта карта Бункера не может устранить данную угрозу.", 409)
            if bunker_uid in story["bunker_in_play"]:
                story["bunker_in_play"].remove(bunker_uid)
            if bunker_uid not in story["spent_bunker"]:
                story["spent_bunker"].append(bunker_uid)
            b = self._find_bunker_locked(bunker_uid)
            rev = self._find_story_reveal_locked(story, int(pending["reveal_seq"]))
            if rev is not None:
                rev["outcome"] = "eliminated_bunker"
                rev["note"] = f"Устранено картой Бункера «{b['card']['title']}»."
            self._log_locked(
                f"{pending['label']} устранена картой Бункера «{b['card']['title']}». "
                "Карта Бункера потрачена. Продолжайте открывать карты истории.",
                "finale",
            )
            story["pending"] = None
            self._after_story_step_locked("bunker")
            await self._commit_locked()

    async def admin_finale_story_character_choice(self, player_id: str, sacrifice: bool) -> None:
        async with self.lock:
            g = self.game
            f = g.get("finale")
            if g["phase"] != "finale" or not f or f.get("mode") != "story":
                raise GameError("Сейчас нельзя принять решение по персонажу.", 409)
            self._player_locked(player_id)
            self._story_character_choice_any_locked(player_id, bool(sacrifice), by_admin=True)
            await self._commit_locked()

    async def finale_story_character_choice(self, player_id: str, sacrifice: bool) -> None:
        async with self.lock:
            g = self.game
            f = g.get("finale")
            if g["phase"] != "finale" or not f or f.get("mode") != "story":
                raise GameError("Сейчас нельзя принять решение по персонажу.", 409)
            self._player_locked(player_id)
            self._story_character_choice_any_locked(player_id, bool(sacrifice), by_admin=False)
            await self._commit_locked()

    def _story_character_choice_any_locked(self, player_id: str, sacrifice: bool, *, by_admin: bool) -> None:
        g = self.game
        f = g["finale"]
        found: tuple[str, dict[str, Any], dict[str, Any]] | None = None
        for which in ("bunker", "expelled"):
            story = f.get(f"{which}_story")
            if not story:
                continue
            pending = story.get("pending")
            if not pending:
                continue
            if pending.get("useful_bunker_uids"):
                continue
            if player_id in pending.get("useful_character_ids", []):
                found = (which, story, pending)
                break
        if found is None:
            raise GameError("Сейчас этот персонаж не может устранить угрозу.", 409)
        which, story, pending = found
        pid = player_id
        p = self._player_locked(pid)
        if pid in pending.get("declined_character_ids", []) and not sacrifice:
            raise GameError("Вы уже отказались рисковать этим персонажем.", 409)
        if sacrifice:
            if pid not in story["survived"]:
                raise GameError("Этот персонаж сейчас не в бункере/не открыт.", 409)
            story["survived"].remove(pid)
            prof = self._profession_plain_locked(pid)
            story["deck"].append({"kind": "profession", "player_id": pid, "card": prof})
            random.shuffle(story["deck"])
            rev = self._find_story_reveal_locked(story, int(pending["reveal_seq"]))
            if rev is not None:
                rev["outcome"] = "eliminated_character"
                rev["note"] = f"Устранено персонажем {p['name']}; его карта возвращена в стопку истории."
            self._story_push_reveal_locked(
                story,
                kind="profession",
                card=prof,
                outcome="sacrificed",
                player_id=pid,
                note="Карта персонажа возвращена в стопку истории.",
            )
            who = "Ведущий принимает решение за игрока" if by_admin else "Игрок"
            self._log_locked(
                f"{pending['label']}! {who} {p['name']}: персонаж устраняет угрозу, "
                "карта персонажа возвращена в стопку истории. Угроза устранена.",
                "finale",
            )
            story["pending"] = None
            self._after_story_step_locked(which)
        else:
            if pid not in pending["declined_character_ids"]:
                pending["declined_character_ids"].append(pid)
            who = "Ведущий отмечает решение игрока" if by_admin else "Игрок"
            self._log_locked(
                f"{pending['label']}: {who} {p['name']} — персонаж(и) не рискует(ют).", "finale"
            )
            if all(
                x in pending["declined_character_ids"]
                for x in pending.get("useful_character_ids", [])
            ):
                rev = self._find_story_reveal_locked(story, int(pending["reveal_seq"]))
                if rev is not None:
                    rev["outcome"] = "unresolved"
                    rev["note"] = "Никто из владельцев полезных персонажей не рискнул."
                self._log_locked(
                    f"{pending['label']}: никто не устраняет угрозу — все неоткрытые персонажи погибают.",
                    "finale",
                )
                self._story_finish_locked(which)

    # ------------------------------------------------------------------
    # Финал: объявление итога
    # ------------------------------------------------------------------
    async def admin_decide_finale(self, pair_present: bool | None = None, note: str | None = None) -> None:
        async with self.lock:
            g = self.game
            f = g.get("finale")
            if g["phase"] != "finale" or not f or f.get("stage") != "decision":
                raise GameError("Сейчас нельзя объявить итог финала.", 409)
            goal = g["goal"]
            mode = g["mode"]
            if mode == "basic":
                bunker_survivors = list(f.get("survivor_ids", []))
                expelled_survivors: list[str] = []
                dead_ids = [p["id"] for p in g["players"] if p["id"] not in bunker_survivors]
            else:
                bs = f.get("bunker_story") or {}
                es = f.get("expelled_story") or {}
                bunker_survivors = list(bs.get("survived", []))
                expelled_survivors = list(es.get("survived", []))
                survived_set = set(bunker_survivors) | set(expelled_survivors)
                dead_ids = [p["id"] for p in g["players"] if p["id"] not in survived_set]
            survived_set = set(bunker_survivors) | set(expelled_survivors)
            survivors = [p["id"] for p in g["players"] if p["id"] in survived_set]
            pair_bool: bool | None = None
            if goal == "salvation":
                outcome = "win" if survivors else "lose"
                winners = survivors if outcome == "win" else []
            else:
                pair_bool = bool(pair_present)
                outcome = "win" if (pair_bool and survivors) else "lose"
                winners = survivors if outcome == "win" else []
            clean_note = (note or "").strip()[:500]
            result = {
                "mode": mode,
                "goal": goal,
                "outcome": outcome,
                "pair_present": pair_bool,
                "winners": winners,
                "winner_names": [self._player_locked(x)["name"] for x in winners],
                "survivors": survivors,
                "survivor_names": [self._player_locked(x)["name"] for x in survivors],
                "bunker_survivor_ids": bunker_survivors,
                "expelled_survivor_ids": expelled_survivors,
                "bunker_survivor_names": [self._player_locked(x)["name"] for x in bunker_survivors],
                "expelled_survivor_names": [self._player_locked(x)["name"] for x in expelled_survivors],
                "dead_ids": dead_ids,
                "note": clean_note,
                "decided_at": now_ms(),
            }
            g["result"] = result
            f["stage"] = "finished"
            g["phase"] = "finished"
            self._clear_timer_locked()
            g["voting"] = None
            g["tie"] = None
            if outcome == "win":
                self._log_locked(
                    f"Итог игры: ПОБЕДА! Победители: {', '.join(result['winner_names'])}.",
                    "finale",
                )
            else:
                reason = ""
                if goal == "rebirth" and survivors and not pair_bool:
                    reason = " В выжившей группе нет разнополой пары, способной продолжить род."
                elif not survivors:
                    reason = " Выживших нет."
                self._log_locked(f"Итог игры: поражение.{reason}", "finale")
            if clean_note:
                self._log_locked(f"Комментарий ведущего: {clean_note}", "finale")
            await self._commit_locked()

    # ------------------------------------------------------------------
    # Снимки состояния (для игроков и админ-панели)
    # ------------------------------------------------------------------
    def _timer_public_locked(self) -> dict[str, Any] | None:
        t = self.game.get("timer")
        if not t:
            return None
        now = now_ms()
        if t.get("paused"):
            remaining = max(0, int(t.get("remaining_ms") or 0))
        else:
            remaining = max(0, int(t["ends_at"]) - now)
        return {
            "id": t["id"],
            "kind": t["kind"],
            "label": t["label"],
            "duration_ms": int(t.get("duration_ms", 0)),
            "paused": bool(t.get("paused")),
            "remaining_ms": remaining,
            "expired": (not t.get("paused")) and remaining <= 0,
        }

    def _voting_public_locked(self, admin: bool = False) -> dict[str, Any] | None:
        g = self.game
        v = g.get("voting")
        if not v:
            return None
        revealed_list = [
            self._ballot_info_locked(voter, v["revealed"][voter])
            for voter in v["reveal_order"]
            if voter in v["revealed"]
        ]
        out: dict[str, Any] = {
            "seq": v["seq"],
            "round": v["round"],
            "number": v["number"],
            "total": v["total"],
            "revote": bool(v["revote"]),
            "candidates": [self._candidate_locked(cid) for cid in v["candidates"]],
            "electorate": list(v["electorate"]),
            "submitted": [voter for voter in v["reveal_order"] if voter in v["ballots"]],
            "phase": v["phase"],
            "reveal_order": list(v["reveal_order"]),
            "reveal_index": int(v["reveal_index"]),
            "revealed": revealed_list,
            "current_revealer_id": self._current_revealer_vote_locked(),
        }
        if admin:
            out["ballots"] = dict(v["ballots"])
            out["ballot_details"] = {
                voter: self._ballot_info_locked(voter, target)
                for voter, target in v["ballots"].items()
            }
        return out

    def _tie_public_locked(self, admin: bool = False) -> dict[str, Any] | None:
        tie = self.game.get("tie")
        if not tie:
            return None
        out: dict[str, Any] = {
            "candidates": [self._candidate_locked(cid) for cid in tie["candidates"]],
            "index": int(tie["index"]),
            "candidate_id": tie["candidate_id"],
        }
        if admin:
            out["base_result"] = copy.deepcopy(tie.get("base_result"))
        return out

    def _player_view_locked(self, p: dict[str, Any], *, admin: bool = False) -> dict[str, Any]:
        g = self.game
        if admin:
            cards = [self._admin_from_state_card_locked(c) for c in p["cards"]]
        else:
            cards = [
                self._public_from_state_card_locked(c) if c.get("opened") else {"uid": c["uid"], "closed": True}
                for c in p["cards"]
            ]
        return {
            "id": p["id"],
            "name": p["name"],
            "seat": g["players"].index(p) + 1,
            "connected": self.presence.get(p["id"], 0) > 0,
            "joined_at": p["joined_at"],
            "expelled": bool(p["expelled"]),
            "expulsion_order": p.get("expulsion_order"),
            "expelled_round": p.get("expelled_round"),
            "is_bunker_survivor": g["phase"] in ("finale", "finished") and not p["expelled"],
            "cards": cards,
        }

    def _story_public_locked(self, story: dict[str, Any] | None) -> dict[str, Any] | None:
        if not story:
            return None
        return {
            "deck_count": len(story.get("deck", [])),
            "finished": bool(story.get("finished")),
            "survived": list(story.get("survived", [])),
            "unrevealed_died": list(story.get("unrevealed_died", [])),
            "bunker_in_play": [
                {
                    "uid": uid,
                    "card": copy.deepcopy(self._find_bunker_locked(uid)["card"]),
                }
                for uid in story.get("bunker_in_play", [])
                if any(b["uid"] == uid for b in self.game["bunker"])
            ],
            "spent_bunker_uids": list(story.get("spent_bunker", [])),
            "revealed": copy.deepcopy(story.get("revealed", [])),
            "pending": copy.deepcopy(story.get("pending")),
        }

    def _finale_public_locked(self) -> dict[str, Any] | None:
        g = self.game
        f = g.get("finale")
        if not f:
            return None
        out: dict[str, Any] = {
            "mode": f["mode"],
            "stage": f["stage"],
            "survivor_ids": list(f.get("survivor_ids", [])),
            "expelled_ids": list(f.get("expelled_ids", [])),
            "reveal_order": list(f.get("reveal_order", [])),
            "reveal_index": int(f.get("reveal_index", 0)),
            "current_revealer_id": self._current_revealer_id_locked()
            if f.get("stage") in ("reveal", "expelled_reveal")
            else None,
        }
        if f["mode"] == "story":
            polls = f.get("polls", [])
            active = self._active_poll_locked()
            out.update(
                {
                    "threats": copy.deepcopy(f.get("threats", [])),
                    "expelled_threats": copy.deepcopy(f.get("expelled_threats", [])),
                    "poll_total": len(polls),
                    "poll_resolved_count": sum(1 for p in polls if p.get("resolved")),
                    "poll": copy.deepcopy(active),
                    "poll_results": [
                        {
                            "id": p["id"],
                            "group": p["group"],
                            "kind": p["kind"],
                            "target_label": p["target_label"],
                            "against_label": p["against_label"],
                            "question": p["question"],
                            "useful": bool(p.get("useful")),
                            "yes": sum(1 for v in p["votes"].values() if v == "yes"),
                            "no": sum(1 for v in p["votes"].values() if v == "no"),
                        }
                        for p in polls
                        if p.get("resolved")
                    ],
                    "bunker_usefulness": copy.deepcopy(f.get("bunker_usefulness")),
                    "expelled_usefulness": copy.deepcopy(f.get("expelled_usefulness")),
                    "bunker_story": self._story_public_locked(f.get("bunker_story")),
                    "expelled_story": self._story_public_locked(f.get("expelled_story")),
                    "survivors_preview": self._finale_survivors_locked()
                    if f.get("stage") == "decision"
                    else None,
                }
            )
        return out

    def _finale_survivors_locked(self) -> list[str]:
        g = self.game
        f = g.get("finale")
        if not f:
            return []
        if f.get("mode") == "basic":
            return list(f.get("survivor_ids", []))
        bs = f.get("bunker_story") or {}
        es = f.get("expelled_story") or {}
        survived = set(bs.get("survived", [])) | set(es.get("survived", []))
        return [p["id"] for p in g["players"] if p["id"] in survived]

    def _me_view_locked(self, p: dict[str, Any]) -> dict[str, Any]:
        g = self.game
        v = g.get("voting")
        me: dict[str, Any] = {
            "id": p["id"],
            "name": p["name"],
            "is_electorate": bool(v and p["id"] in v.get("electorate", [])),
            "my_ballot": None,
            "can_vote": False,
            "can_reveal_vote": False,
            "can_play_special": g["phase"] not in ("lobby", "finished")
            and any(
                c.get("is_special") and not c.get("played") and not c.get("discarded")
                for c in p["cards"]
            ),
            "cards": [self._admin_from_state_card_locked(c) for c in p["cards"]],
        }
        if v:
            if p["id"] in v.get("ballots", {}):
                me["my_ballot"] = v["ballots"][p["id"]]
            me["can_vote"] = v["phase"] == "collect" and p["id"] in v["electorate"]
            me["can_reveal_vote"] = (
                v["phase"] == "reveal" and self._current_revealer_vote_locked() == p["id"]
            )
        return me

    def _base_snapshot_locked(self, *, admin: bool, viewer_id: str | None = None) -> dict[str, Any]:
        g = self.game
        now = now_ms()
        players = [self._player_view_locked(p, admin=admin) for p in g["players"]]
        n_current = len(g["players"])
        table_n = g["player_count"] if g["phase"] != "lobby" and g.get("table") else n_current
        table = copy.deepcopy(ROUND_TABLE.get(table_n)) if table_n in ROUND_TABLE else None
        if table is not None:
            table["player_count"] = table_n
            table["votes_this_round"] = int(g["votes_in_round"]) if g["phase"] != "lobby" else 0
        out: dict[str, Any] = {
            "version": g["version"],
            "server_now": now,
            "admin_view": admin,
            "phase": g["phase"],
            "phase_label": PHASE_LABELS.get(g["phase"], g["phase"]),
            "mode": g["mode"],
            "goal_setting": g["goal_setting"],
            "goal": g["goal"],
            "min_players": MIN_PLAYERS,
            "max_players": MAX_PLAYERS,
            "joined_count": n_current,
            "online_count": sum(1 for p in g["players"] if self.presence.get(p["id"], 0) > 0),
            "can_join": g["phase"] == "lobby" and n_current < MAX_PLAYERS,
            "started_at": g.get("started_at"),
            "round": g["round"],
            "max_rounds": g["max_rounds"],
            "round_leader_id": g.get("round_leader_id"),
            "current_speaker_id": g.get("current_speaker_id"),
            "round_completed": list(g.get("round_completed", [])),
            "round_opened": dict(g.get("round_opened", {})),
            "votes_done_in_round": g["votes_done_in_round"],
            "votes_in_round": g["votes_in_round"],
            "last_expelled_id": g.get("last_expelled_id"),
            "table": table,
            "players": players,
            "catastrophe": copy.deepcopy(g.get("catastrophe")),
            "bunker": [
                {
                    "uid": b["uid"],
                    "opened": bool(b.get("opened")),
                    "opened_round": b.get("opened_round"),
                    "card": copy.deepcopy(b["card"]) if (admin or b.get("opened")) else None,
                }
                for b in g.get("bunker", [])
            ],
            "timer": self._timer_public_locked(),
            "voting": self._voting_public_locked(admin=admin),
            "tie": self._tie_public_locked(admin=admin),
            "last_vote": copy.deepcopy(g.get("last_vote")),
            "vote_history": copy.deepcopy(g.get("vote_history", [])),
            "special_events": copy.deepcopy(g.get("special_events", [])),
            "log": copy.deepcopy(g.get("log", []))
            if admin
            else copy.deepcopy([x for x in g.get("log", []) if not x.get("admin_only")]),
            "finale": None,
            "result": copy.deepcopy(g.get("result")),
            "start_player_id": g.get("start_player_id"),
        }
        if admin:
            if g.get("finale") is not None:
                fcopy = copy.deepcopy(g["finale"])
                fcopy["current_revealer_id"] = (
                    self._current_revealer_id_locked()
                    if fcopy.get("stage") in ("reveal", "expelled_reveal")
                    else None
                )
                if fcopy.get("mode") == "story":
                    fcopy["poll"] = copy.deepcopy(self._active_poll_locked())
                if fcopy.get("stage") == "decision":
                    fcopy["survivors_preview"] = self._finale_survivors_locked()
                out["finale"] = fcopy
        else:
            out["finale"] = self._finale_public_locked()
        if admin:
            counts: dict[str, int] = {}
            for key, deck in self.decks.items():
                used = set(g.get("used_deck_ids", {}).get(key, []))
                counts[key] = sum(1 for c in deck if c["id"] not in used)
            out["admin"] = {
                "deck_counts": counts,
                "deck_totals": {k: len(v) for k, v in self.decks.items()},
                "player_tokens_hidden": True,
            }
        elif viewer_id is not None:
            p = self._find_player_opt_locked(viewer_id)
            if p is not None:
                out["me"] = self._me_view_locked(p)
        return out

    def snapshot_public(self, viewer_id: str | None = None) -> dict[str, Any]:
        return self._base_snapshot_locked(admin=False, viewer_id=viewer_id)

    def snapshot_admin(self) -> dict[str, Any]:
        return self._base_snapshot_locked(admin=True)

    def snapshot_player(self, player_id: str) -> dict[str, Any] | None:
        if self._find_player_opt_locked(player_id) is None:
            return None
        return self._base_snapshot_locked(admin=False, viewer_id=player_id)
