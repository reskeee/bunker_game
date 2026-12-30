"""Модульные тесты игровой логики «Бункер 3.0»."""
from __future__ import annotations

import asyncio
import json
import random
from collections import Counter
from pathlib import Path

import pytest

import app.game as game_mod
from app.game import (
    CHARACTER_CATEGORIES,
    ROUND_TABLE,
    GameError,
    GameManager,
)

BASE_DIR = Path(__file__).resolve().parent.parent


async def make_game(n: int = 4, mode: str = "basic", goal_setting: str = "auto", start: bool = True):
    gm = GameManager()
    players = []
    for i in range(n):
        res = await gm.join(f"Игрок{i + 1}")
        players.append(res)
    if start:
        await gm.update_settings(
            mode=mode,
            goal_setting=goal_setting,
            start_player_id=players[0]["player_id"],
        )
        await gm.start_game()
    return gm, players


def public_cards(gm: GameManager, viewer_id: str, target_id: str | None = None) -> list[dict]:
    snap = gm.snapshot_public(viewer_id=viewer_id)
    target = target_id or viewer_id
    player = next(p for p in snap["players"] if p["id"] == target)
    return player["cards"]


async def finish_opening(gm: GameManager, open_bunker: bool = True) -> None:
    """Открывает карту Бункера и завершает круг выступлений (автооткрытие ведущим)."""
    g = gm.game
    if g["phase"] == "explore":
        if open_bunker:
            closed = [b["uid"] for b in g["bunker"] if not b["opened"]]
            if closed:
                await gm.open_bunker(g["round_leader_id"], closed[0])
        if gm.game["phase"] == "explore":
            await gm.skip_explore()
    guard = 0
    while gm.game["phase"] == "opening":
        guard += 1
        assert guard < 100
        await gm.admin_finish_turn()


async def resolve_current_vote(gm: GameManager, pick: str | None = None) -> None:
    g = gm.game
    if g["phase"] == "discussion":
        await gm.admin_start_vote()
    v = g["voting"]
    candidates = list(v["candidates"])
    if pick == "first":
        target = candidates[0]
    elif pick == "last":
        target = candidates[-1]
    else:
        target = candidates[0]
    for voter in list(v["electorate"]):
        if voter not in g["voting"]["ballots"]:
            await gm.admin_cast_vote(voter, target)
    await gm.admin_reveal_all_votes()


async def play_round(gm: GameManager) -> None:
    g = gm.game
    r = g["round"]
    await finish_opening(gm)
    guard = 0
    while gm.game["round"] == r and gm.game["phase"] not in ("explore", "finale", "finished"):
        guard += 1
        assert guard < 30
        g = gm.game
        if g["phase"] == "discussion":
            await gm.admin_start_vote()
        elif g["phase"] == "voting":
            await resolve_current_vote(gm)
        elif g["phase"] == "tie_defense":
            await gm.admin_end_tie_defense()
        else:
            raise AssertionError(f"Неожиданная фаза {g['phase']}")


async def play_all_rounds(gm: GameManager) -> None:
    guard = 0
    while gm.game["phase"] not in ("finale", "finished"):
        guard += 1
        assert guard < 10
        await play_round(gm)


# ---------------------------------------------------------------------------
# Данные карт и таблица раундов
# ---------------------------------------------------------------------------
def test_cards_data_matches_rulebook_composition():
    cards = json.loads((BASE_DIR / "data" / "cards.json").read_text(encoding="utf-8"))
    counts = Counter(c["key"] for c in cards)
    assert counts == {
        "profession": 50,
        "fact": 50,
        "biology": 30,
        "health": 30,
        "hobby": 30,
        "baggage": 30,
        "special": 30,
        "catastrophe": 20,
        "threat": 11,
        "bunker": 30,
    }
    assert len(cards) == 311
    assert len({c["id"] for c in cards}) == 311
    # Все карты Профессий уникальны (дублирующая страница PDF не должна попасть в колоду).
    profs = [c["title"] for c in cards if c["key"] == "profession"]
    assert len(set(profs)) == 50
    # У всех карт, кроме простых названий, есть текст или название.
    for c in cards:
        assert c["title"] or c["text"], c
    # Ключевые тексты карт не потеряны.
    special = next(c for c in cards if c["title"] == "ГРОМКИЙ ГОЛОС")
    assert "ДВА" in special["text"]
    assert any(c["key"] == "threat" and c["title"] == "ВСЕ СПОКОЙНО" for c in cards)


def test_round_table_is_consistent():
    assert sorted(ROUND_TABLE) == list(range(4, 17))
    for n, row in ROUND_TABLE.items():
        assert len(row["votes"]) == 5
        assert row["expelled"] == sum(row["votes"]), n
        assert row["seats"] == n - row["expelled"], n
        assert row["votes"][0] == 0
    # Сверка с таблицей правил (стр. 5).
    assert ROUND_TABLE[4] == {"votes": [0, 0, 0, 1, 1], "expelled": 2, "seats": 2}
    assert ROUND_TABLE[7] == {"votes": [0, 1, 1, 1, 1], "expelled": 4, "seats": 3}
    assert ROUND_TABLE[9] == {"votes": [0, 1, 1, 1, 2], "expelled": 5, "seats": 4}
    assert ROUND_TABLE[10] == {"votes": [0, 1, 1, 1, 2], "expelled": 5, "seats": 5}
    assert ROUND_TABLE[11] == {"votes": [0, 1, 1, 2, 2], "expelled": 6, "seats": 5}
    assert ROUND_TABLE[13] == {"votes": [0, 1, 2, 2, 2], "expelled": 7, "seats": 6}
    assert ROUND_TABLE[14] == {"votes": [0, 1, 2, 2, 2], "expelled": 7, "seats": 7}
    assert ROUND_TABLE[16] == {"votes": [0, 2, 2, 2, 2], "expelled": 8, "seats": 8}


# ---------------------------------------------------------------------------
# Лобби, вход, старт
# ---------------------------------------------------------------------------
def test_join_and_start_requirements():
    async def scenario():
        gm = GameManager()
        assert gm.snapshot_public()["joined_count"] == 0
        # Просто снимок состояния не создаёт игроков.
        gm.snapshot_public()
        gm.snapshot_admin()
        assert gm.snapshot_public()["joined_count"] == 0

        joined = [await gm.join(f"P{i}") for i in range(3)]
        with pytest.raises(GameError) as exc:
            await gm.start_game()
        assert "минимум 4" in exc.value.message
        with pytest.raises(GameError):
            await gm.join("p0")  # дубликат имени без учёта регистра
        with pytest.raises(GameError):
            await gm.join("   ")
        fourth = await gm.join("Четвёртый")
        joined.append(fourth)
        await gm.update_settings(mode="basic", goal_setting="auto", start_player_id=joined[0]["player_id"])
        await gm.start_game()
        snap = gm.snapshot_public()
        assert snap["phase"] == "explore"
        assert snap["round"] == 1
        assert snap["goal"] == "salvation"  # 4 игрока -> Спасение
        assert snap["joined_count"] == 4
        assert snap["votes_in_round"] == 0
        with pytest.raises(GameError):
            await gm.join("Поздний")  # после старта вход запрещён
        # Все 4 игрока получили по 7 карт: 6 персонажей + особое условие.
        for p in joined:
            pid = p["player_id"]
            me = gm.snapshot_player(pid)["me"]
            cards = me["cards"]
            assert len(cards) == 7
            assert [c["key"] for c in cards if not c["is_special"]] == CHARACTER_CATEGORIES
            assert sum(1 for c in cards if c["is_special"]) == 1
            assert all(not c["opened"] for c in cards)
        # Катастрофа открыта, 5 карт Бункера закрыты.
        admin = gm.snapshot_admin()
        assert admin["catastrophe"] and admin["catastrophe"]["key"] == "catastrophe"
        assert len(admin["bunker"]) == 5
        assert all(not b["opened"] for b in admin["bunker"])
        assert all(b["card"] for b in admin["bunker"])
        # Публичный снимок не раскрывает закрытые карты и закрытые карты Бункера.
        pub = gm.snapshot_public()
        assert all(b["card"] is None for b in pub["bunker"])
        for p in pub["players"]:
            assert len(p["cards"]) == 7
            assert all("closed" in c and "title" not in c for c in p["cards"])
        # Колоды не выдают повторов карт одному игроку.
        used_ids = []
        for pid in [x["player_id"] for x in joined]:
            me = gm.snapshot_player(pid)["me"]
            ids = [c["deck_id"] for c in me["cards"]]
            assert len(ids) == len(set(ids))
            used_ids.extend(c["deck_id"] for c in me["cards"] if c["key"] != "catastrophe")
        assert len(used_ids) == len(set(used_ids))

    asyncio.run(scenario())


def test_goal_auto_switch_for_eight_players():
    async def scenario():
        gm, players = await make_game(8, mode="basic", goal_setting="auto")
        snap = gm.snapshot_admin()
        assert snap["goal"] == "rebirth"
        assert snap["table"]["votes"] == [0, 1, 1, 1, 1]
        assert snap["table"]["expelled"] == 4
        assert snap["table"]["seats"] == 4
        # Ручной выбор цели сохраняется.
        gm2, _ = await make_game(4, mode="story", goal_setting="rebirth")
        assert gm2.snapshot_admin()["goal"] == "rebirth"

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Открытие карт, видимость, админские переключатели
# ---------------------------------------------------------------------------
def test_opening_rules_and_visibility():
    async def scenario():
        gm, players = await make_game(4)
        p0, p1, p2, p3 = [p["player_id"] for p in players]
        b_uid = gm.game["bunker"][0]["uid"]

        # Не активный игрок не может открыть карту Бункера.
        with pytest.raises(GameError):
            await gm.open_bunker(p1, b_uid)
        await gm.open_bunker(p0, b_uid)
        assert gm.game["phase"] == "opening"
        assert gm.game["current_speaker_id"] == p0
        assert gm.game["timer"]["kind"] == "speaker"
        assert gm.game["timer"]["duration_ms"] == 30_000

        me0 = gm.snapshot_player(p0)["me"]
        by_key = {c["key"]: c for c in me0["cards"] if not c["is_special"]}
        # В 1-м раунде нельзя открыть не Профессию.
        with pytest.raises(GameError) as exc:
            await gm.open_card(p0, by_key["biology"]["uid"])
        assert "Профессии" in exc.value.message
        # Не свой ход — нельзя.
        with pytest.raises(GameError):
            await gm.open_card(p1, by_key["profession"]["uid"])
        # Чужая карта — нельзя.
        me1 = gm.snapshot_player(p1)["me"]
        prof1 = next(c for c in me1["cards"] if c["key"] == "profession")
        with pytest.raises(GameError):
            await gm.open_card(p0, prof1["uid"])
        # Нельзя открыть Особое условие в круге открытия.
        special0 = next(c for c in me0["cards"] if c["is_special"])
        with pytest.raises(GameError):
            await gm.open_card(p0, special0["uid"])

        await gm.open_card(p0, by_key["profession"]["uid"])
        # Вторую карту в том же раунде открывать нельзя.
        with pytest.raises(GameError):
            await gm.open_card(p0, by_key["biology"]["uid"])
        with pytest.raises(GameError):
            await gm.end_turn(p1)
        await gm.end_turn(p0)
        assert gm.game["current_speaker_id"] == p1

        # p1 ничего не открыл: завершение хода ведущим автооткрывает Профессию.
        await gm.admin_finish_turn()
        prof1_state = next(c for c in gm.game["players"][1]["cards"] if c["key"] == "profession")
        assert prof1_state["opened"] is True
        assert prof1_state["opened_by"] in ("admin", "timeout")
        assert gm.game["current_speaker_id"] == p2

        # Публично видно открытую карту p0 и скрыты остальные.
        pub_cards = {c["uid"]: c for c in public_cards(gm, p1, p0)}
        assert pub_cards[by_key["profession"]["uid"]]["opened"] is True
        assert pub_cards[by_key["profession"]["uid"]]["title"] == by_key["profession"]["title"]
        assert "closed" in pub_cards[by_key["biology"]["uid"]]
        assert "title" not in pub_cards[by_key["biology"]["uid"]]
        # Свои закрытые карты игрок видит в me.cards.
        me1_now = gm.snapshot_player(p1)["me"]
        assert all("title" in c for c in me1_now["cards"])

        # Админ открывает и закрывает карту p0: публичная видимость меняется,
        # а в публичном журнале нет утечки названия скрытой карты.
        bio_uid = by_key["biology"]["uid"]
        bio_title = by_key["biology"]["title"]
        await gm.admin_toggle_card(p0, bio_uid, True)
        assert any(c.get("uid") == bio_uid and c.get("opened") for c in public_cards(gm, p1, p0))
        await gm.admin_toggle_card(p0, bio_uid, False)
        assert all(not (c.get("uid") == bio_uid and c.get("opened")) for c in public_cards(gm, p1, p0))
        pub = gm.snapshot_public()
        assert bio_title not in [l["text"] for l in pub["log"]]
        assert any(bio_title in l["text"] for l in gm.snapshot_admin()["log"])
        assert all(not l.get("admin_only") for l in pub["log"])
        # Снимок для p0: карта снова закрыта, но её текст владельцу виден.
        me0_now = gm.snapshot_player(p0)["me"]
        assert next(c for c in me0_now["cards"] if c["uid"] == bio_uid)["opened"] is False

        # Особое условие: разыграно -> открыто и публично; повторно нельзя.
        await gm.play_special(p0, special0["uid"])
        pub_special = next(c for c in public_cards(gm, p1, p0) if c.get("uid") == special0["uid"])
        assert pub_special["opened"] is True and pub_special["played"] is True
        assert pub_special["title"] == special0["title"]
        assert len(gm.snapshot_public()["special_events"]) == 1
        with pytest.raises(GameError):
            await gm.play_special(p0, special0["uid"])

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Полный базовый сценарий на 4 игрока
# ---------------------------------------------------------------------------
def test_basic_mode_full_game_flow():
    async def scenario():
        random.seed(1234)
        gm, players = await make_game(4, mode="basic", goal_setting="salvation")
        pids = [p["player_id"] for p in players]
        assert gm.game["round_leader_id"] == pids[0]

        await play_round(gm)  # раунд 1: без голосований
        assert gm.game["phase"] == "explore" and gm.game["round"] == 2
        assert gm.game["round_leader_id"] == pids[1]  # следующий после начинавшего
        assert not any(p["expelled"] for p in gm.game["players"])

        await play_round(gm)  # раунд 2: для 4 игроков голосований нет
        assert gm.game["round"] == 3 and gm.game["round_leader_id"] == pids[2]

        await play_round(gm)  # раунд 3: голосований нет
        assert gm.game["round"] == 4 and gm.game["round_leader_id"] == pids[3]

        # Раунд 4: одно голосование. Проверим тайное голосование и вскрытие.
        await finish_opening(gm)
        assert gm.game["phase"] == "discussion"
        assert gm.game["votes_in_round"] == 1
        assert gm.game["timer"]["kind"] == "discussion"
        assert gm.game["timer"]["duration_ms"] == 60_000
        await gm.admin_start_vote()
        assert gm.game["phase"] == "voting"
        v = gm.game["voting"]
        assert v["round"] == 4 and v["number"] == 1 and not v["revote"]
        assert set(v["electorate"]) == set(pids)  # все 4 неизгнанных; изгнанных ещё нет
        assert v["electorate"][0] == gm.game["round_leader_id"]  # порядок вскрытия — с активного игрока раунда
        assert set(v["candidates"]) == set(pids)
        target = v["candidates"][0]
        # Первый голос: публичный снимок не раскрывает выбор.
        await gm.cast_vote(pids[0], target)
        pub = gm.snapshot_public()
        assert pids[0] in pub["voting"]["submitted"]
        assert "ballots" not in pub["voting"]
        assert "ballot_details" not in pub["voting"]
        assert pub["voting"]["revealed"] == []
        # Админ видит заполненные бланки.
        adm = gm.snapshot_admin()
        assert adm["voting"]["ballots"][pids[0]] == target
        assert adm["voting"]["ballot_details"][pids[0]]["target_id"] == target
        # Нельзя голосовать за не-кандидата.
        with pytest.raises(GameError):
            await gm.cast_vote(pids[1], "нет-такого")
        # Заполняем остальные три бланка — начинается вскрытие.
        for pid in pids[1:]:
            await gm.cast_vote(pid, target)
        assert gm.game["phase"] == "voting" and gm.game["voting"]["phase"] == "reveal"
        cur_revealer = gm.snapshot_admin()["voting"]["current_revealer_id"]
        assert cur_revealer == gm.game["round_leader_id"]  # первым вскрывает активный игрок раунда
        # Нельзя изменить голос после начала вскрытия.
        with pytest.raises(GameError):
            await gm.cast_vote(cur_revealer, v["candidates"][1])
        # Вскрывать может только текущий игрок.
        wrong_revealer = next(x for x in pids if x != cur_revealer)
        with pytest.raises(GameError):
            await gm.reveal_vote(wrong_revealer)
        # До вскрытия выборов нет в публичном снимке.
        assert gm.snapshot_public()["voting"]["revealed"] == []
        await gm.reveal_vote(cur_revealer)
        pub = gm.snapshot_public()
        assert len(pub["voting"]["revealed"]) == 1
        assert pub["voting"]["revealed"][0]["voter_id"] == cur_revealer
        assert pub["voting"]["revealed"][0]["target_id"] == target
        assert "ballots" not in pub["voting"]
        # Остальные вскрывает ведущий.
        await gm.admin_reveal_all_votes()
        assert gm.game["last_vote"]["expelled_id"] == target
        assert gm.game["last_vote"]["method"] == "majority"
        # Раунд 4 завершён, начинается раунд 5; изгнанный target.
        expelled = next(p for p in gm.game["players"] if p["id"] == target)
        assert expelled["expelled"] is True and expelled["expulsion_order"] == 1
        assert gm.game["last_expelled_id"] == target
        assert gm.game["round"] == 5 and gm.game["phase"] == "explore"
        # Новый активный — следующий за начинавшим раунд 4 (p3) из неизгнанных.
        round4_leader = gm.game["vote_history"][-1]["ballots"][0]["voter_id"]
        rot = pids[pids.index(round4_leader):] + pids[:pids.index(round4_leader)]
        expected_leader = next(x for x in rot[1:] if x != target)
        assert gm.game["round_leader_id"] == expected_leader
        assert len(gm.game["vote_history"]) == 1

        # Раунд 5: одно голосование. Голосуют неизгнанные + последний изгнанный.
        await finish_opening(gm)
        await gm.admin_start_vote()
        v = gm.game["voting"]
        alive = [x for x in pids if x != target]
        assert v["electorate"] == alive + [target] or set(v["electorate"]) == set(alive + [target])
        assert target in v["electorate"]
        assert target not in v["candidates"]
        assert set(v["candidates"]) == set(alive)
        # Изгнанный не может быть кандидатом.
        with pytest.raises(GameError):
            await gm.cast_vote(alive[0], target)
        target2 = alive[0]
        for voter in list(v["electorate"]):
            await gm.admin_cast_vote(voter, target2)
        await gm.admin_reveal_all_votes()
        assert len(gm.game["vote_history"]) == 2
        assert gm.game["phase"] == "finale"
        assert gm.game["finale"]["mode"] == "basic"
        assert gm.game["finale"]["stage"] == "reveal"
        assert len(gm.game["finale"]["survivor_ids"]) == 2
        assert len(gm.game["finale"]["expelled_ids"]) == 2

        # Финал: карты раскрываются по очереди; Особые условия не открываются.
        guard = 0
        while gm.game["phase"] == "finale" and gm.game["finale"]["stage"] == "reveal":
            guard += 1
            assert guard < 20
            cur = gm.snapshot_admin()["finale"]["current_revealer_id"]
            assert cur is not None
            await gm.finale_reveal_current(cur)
        assert gm.game["finale"]["stage"] == "decision"
        adm = gm.snapshot_admin()
        for p in adm["players"]:
            for c in p["cards"]:
                if c["is_special"]:
                    assert c["opened"] is False  # Особые условия не открываются
                else:
                    assert c["opened"] is True
        # Все 5 карт Бункера открыты.
        assert all(b["opened"] for b in gm.game["bunker"])
        # Объявляем итог: цель «Спасение» — побеждают все в бункере.
        await gm.admin_decide_finale(pair_present=False, note="Тест")
        assert gm.game["phase"] == "finished"
        result = gm.game["result"]
        assert result["outcome"] == "win"
        assert set(result["winners"]) == set(gm.game["finale"]["survivor_ids"])
        assert result["mode"] == "basic" and result["goal"] == "salvation"
        assert result["note"] == "Тест"
        # Завершённая игра не принимает игровые действия.
        alive_id = gm.game["finale"]["survivor_ids"][0]
        with pytest.raises(GameError):
            await gm.play_special(alive_id, "x")
        # Сброс с сохранением игроков возвращает лобби.
        old_names = [p["name"] for p in gm.game["players"]]
        await gm.reset(keep_players=True)
        snap = gm.snapshot_public()
        assert snap["phase"] == "lobby"
        assert [p["name"] for p in snap["players"]] == old_names
        assert all(not p["cards"] for p in snap["players"])
        # Токены сохранились: players[0] остаётся игроком.
        assert gm.snapshot_player(pids[0]) is not None

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Ничьи, защита, повторное голосование, жребий
# ---------------------------------------------------------------------------
async def reach_first_vote_round4(gm: GameManager):
    """Для 4 игроков доводит игру до голосования раунда 4 без изгнаний."""
    for _ in range(3):
        await play_round(gm)
    await finish_opening(gm)
    assert gm.game["phase"] == "discussion" and gm.game["round"] == 4
    await gm.admin_start_vote()
    return gm.game["voting"]


def test_tie_defense_revote_and_lot():
    async def scenario():
        random.seed(7)
        gm, players = await make_game(4)
        pids = [p["player_id"] for p in players]
        v = await reach_first_vote_round4(gm)
        a, b, c, d = v["candidates"]
        # 2 на 2: a и b делят максимум.
        await gm.cast_vote(pids[0], a)
        await gm.cast_vote(pids[1], a)
        await gm.cast_vote(pids[2], b)
        await gm.cast_vote(pids[3], b)
        assert gm.game["voting"]["phase"] == "reveal"
        # Вскрываем все бланки.
        await gm.admin_reveal_all_votes()
        assert gm.game["phase"] == "tie_defense"
        tie = gm.game["tie"]
        assert tie["candidates"] == [a, b]
        assert tie["candidate_id"] == a
        assert gm.game["timer"]["kind"] == "tie_defense"
        assert gm.game["timer"]["duration_ms"] == 30_000
        assert gm.game["last_vote"] is None  # итог ещё не объявлен
        adm = gm.snapshot_admin()
        assert adm["tie"]["base_result"]["tied"] == [a, b]
        # Защищаться может только текущий кандидат.
        with pytest.raises(GameError):
            await gm.end_tie_defense(b)
        await gm.end_tie_defense(a)
        assert gm.game["tie"]["candidate_id"] == b
        await gm.end_tie_defense(b)
        assert gm.game["phase"] == "voting"
        v2 = gm.game["voting"]
        assert v2["revote"] is True
        assert v2["candidates"] == [a, b]
        assert set(v2["electorate"]) == set(pids)
        # Повторная ничья 2 на 2 -> жребий по картам Профессий, без третьего голосования.
        await gm.cast_vote(pids[0], a)
        await gm.cast_vote(pids[1], a)
        await gm.cast_vote(pids[2], b)
        await gm.cast_vote(pids[3], b)
        await gm.admin_reveal_all_votes()
        expelled = [p["id"] for p in gm.game["players"] if p["expelled"]]
        assert len(expelled) == 1 and expelled[0] in (a, b)
        last = gm.game["last_vote"]
        assert last["method"] == "lot" and last["tie_break_lot"] is True
        assert last["revote"] is True
        assert last["expelled_id"] == expelled[0]
        assert "жребий" in last["note"].lower() or "ничья" in last["note"].lower()
        assert gm.game["round"] == 5 and gm.game["phase"] == "explore"
        assert gm.game["votes_done_in_round"] == 0

    asyncio.run(scenario())


def test_tie_defense_revote_majority():
    async def scenario():
        gm, players = await make_game(4)
        pids = [p["player_id"] for p in players]
        v = await reach_first_vote_round4(gm)
        a, b, c, d = v["candidates"]
        await gm.cast_vote(pids[0], a)
        await gm.cast_vote(pids[1], a)
        await gm.cast_vote(pids[2], b)
        await gm.cast_vote(pids[3], b)
        await gm.admin_reveal_all_votes()
        assert gm.game["phase"] == "tie_defense"
        await gm.admin_end_tie_defense()
        await gm.admin_end_tie_defense()
        v2 = gm.game["voting"]
        assert v2["revote"] and set(v2["candidates"]) == {a, b}
        # Все голосуют за b -> b изгнан большинством.
        for voter in pids:
            await gm.cast_vote(voter, b)
        await gm.admin_reveal_all_votes()
        assert gm.game["last_vote"]["expelled_id"] == b
        assert gm.game["last_vote"]["method"] == "majority"
        assert gm.game["last_vote"]["revote"] is True
        assert gm.game["last_vote"]["tie_break_lot"] is False
        assert gm.game["phase"] == "explore" and gm.game["round"] == 5

    asyncio.run(scenario())


def test_second_vote_in_round_and_last_expelled_voter():
    async def scenario():
        gm, players = await make_game(15)
        pids = [p["player_id"] for p in players]
        # Раунд 1: без голосований.
        await play_round(gm)
        assert gm.game["round"] == 2 and gm.game["votes_in_round"] == 2
        await finish_opening(gm)
        assert gm.game["phase"] == "discussion"
        await gm.admin_start_vote()
        v = gm.game["voting"]
        assert len(v["electorate"]) == 15 and len(v["candidates"]) == 15
        target = pids[0]
        for voter in list(v["electorate"]):
            await gm.admin_cast_vote(voter, target)
        await gm.admin_reveal_all_votes()
        assert gm.game["players"][0]["expelled"] is True
        assert gm.game["last_expelled_id"] == pids[0]
        assert gm.game["votes_done_in_round"] == 1
        # Второе голосование того же раунда: снова обсуждение 1 минута.
        assert gm.game["phase"] == "discussion"
        assert gm.game["timer"]["kind"] == "discussion"
        await gm.admin_start_vote()
        v2 = gm.game["voting"]
        assert v2["number"] == 2 and v2["round"] == 2 and not v2["revote"]
        assert pids[0] in v2["electorate"]  # последний изгнанный голосует
        assert pids[0] not in v2["candidates"]  # но кандидатом быть не может
        assert len(v2["electorate"]) == 15 and len(v2["candidates"]) == 14
        # Живой игрок не может голосовать против изгнанного.
        with pytest.raises(GameError):
            await gm.cast_vote(pids[1], pids[0])
        target2 = pids[1]
        for voter in list(v2["electorate"]):
            await gm.admin_cast_vote(voter, target2)
        await gm.admin_reveal_all_votes()
        assert gm.game["phase"] == "explore" and gm.game["round"] == 3
        assert [p["id"] for p in gm.game["players"] if p["expelled"]] == [pids[0], pids[1]]
        assert gm.game["last_expelled_id"] == pids[1]
        # В новом раунде голосует уже новый последний изгнанный, а не оба изгнанных.
        await finish_opening(gm)
        await gm.admin_start_vote()
        v3 = gm.game["voting"]
        assert pids[1] in v3["electorate"] and pids[0] not in v3["electorate"]
        assert len(v3["electorate"]) == 14  # 13 неизгнанных + p1
        assert len(v3["candidates"]) == 13

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Таймеры: автоистечение, продление, пауза
# ---------------------------------------------------------------------------
def test_timers_expire_extend_pause(monkeypatch):
    async def scenario():
        monkeypatch.setattr(game_mod, "SPEAKER_SECONDS", 0.35)
        monkeypatch.setattr(game_mod, "DISCUSSION_SECONDS", 0.25)
        gm, players = await make_game(4)
        pids = [p["player_id"] for p in players]
        await gm.open_bunker(pids[0], gm.game["bunker"][0]["uid"])
        assert gm.game["phase"] == "opening" and gm.game["current_speaker_id"] == pids[0]
        # Пауза останавливает таймер выступления.
        await gm.pause_timer()
        assert gm.game["timer"]["paused"] is True
        await asyncio.sleep(0.5)
        assert gm.game["phase"] == "opening" and gm.game["current_speaker_id"] == pids[0]
        await gm.resume_timer()
        assert gm.game["timer"]["paused"] is False
        # После возобновления таймер истекает, карта открывается автоматически,
        # слово переходит следующему.
        await asyncio.sleep(0.55)
        assert gm.game["phase"] == "opening"
        assert gm.game["current_speaker_id"] == pids[1]
        prof0 = next(c for c in gm.game["players"][0]["cards"] if c["key"] == "profession")
        assert prof0["opened"] is True and prof0["opened_by"] == "timeout"
        assert gm.game["round_opened"].get(pids[0]) == prof0["uid"]
        # Продление идущего таймера.
        t = gm.game["timer"]
        old_rem = t["ends_at"] - game_mod.now_ms()
        await gm.extend_timer(10)
        new_rem = gm.game["timer"]["ends_at"] - game_mod.now_ms()
        assert new_rem >= old_rem + 9900
        # Пауза и продление на паузе.
        await gm.pause_timer()
        before = gm.game["timer"]["remaining_ms"]
        await gm.extend_timer(5)
        assert gm.game["timer"]["remaining_ms"] >= before + 4990
        await gm.resume_timer()

        # Доводим до обсуждения раунда 4 и проверяем автоистечение 1 минуты.
        # Сначала завершим текущий круг вручную (автооткрытие остальных).
        while gm.game["phase"] == "opening":
            await gm.admin_finish_turn()
        # Раунды 2 и 3 без голосований для 4 игроков.
        for _ in range(2):
            await finish_opening(gm)
        assert gm.game["round"] == 4 and gm.game["phase"] == "explore"
        await finish_opening(gm)
        assert gm.game["phase"] == "discussion"
        assert gm.game["timer"]["kind"] == "discussion"
        # Истечение обсуждения автоматически запускает голосование.
        await asyncio.sleep(0.5)
        assert gm.game["phase"] == "voting"
        assert gm.game["voting"]["number"] == 1 and gm.game["voting"]["phase"] == "collect"
        assert gm.game["timer"] is None

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Особые условия и админские инструменты
# ---------------------------------------------------------------------------
def test_admin_replace_discard_and_manual_expel():
    async def scenario():
        gm, players = await make_game(5)
        pids = [p["player_id"] for p in players]
        p0 = gm.game["players"][0]
        health = next(c for c in p0["cards"] if c["key"] == "health")
        old_title = health["title"]
        old_uid = health["uid"]
        await gm.admin_replace_card(p0["id"], old_uid, opened=True)
        new_health = next(c for c in gm.game["players"][0]["cards"] if c["uid"] == old_uid)
        assert new_health["key"] == "health"
        assert new_health["opened"] is True
        assert new_health["deck_id"] != health["deck_id"] or new_health["title"] != old_title
        # Замена карты Бункера.
        old_bunker_title = gm.game["bunker"][0]["card"]["title"]
        await gm.admin_replace_bunker("b1", opened=True)
        assert gm.game["bunker"][0]["card"]["key"] == "bunker"
        assert gm.game["bunker"][0]["opened"] is True
        # Сброс карты: помечается сброшенной и не открывается в круге.
        prof = next(c for c in gm.game["players"][0]["cards"] if c["key"] == "profession")
        await gm.admin_discard_card(p0["id"], prof["uid"])
        assert prof["discarded"] is True and prof["opened"] is True
        # Ручное изгнание в фазе исследования переносит активного игрока.
        assert gm.game["round_leader_id"] == pids[0]
        await gm.admin_manual_expel(pids[0], note="выбыл")
        assert gm.game["players"][0]["expelled"] is True
        assert gm.game["last_expelled_id"] == pids[0]
        assert gm.game["round_leader_id"] != pids[0]
        assert gm.game["round_leader_id"] in pids[1:]

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Цель «Возрождение» в базовом режиме
# ---------------------------------------------------------------------------
def test_basic_rebirth_goal_requires_pair():
    async def scenario():
        for pair, expected in ((True, "win"), (False, "lose")):
            gm, players = await make_game(4, mode="basic", goal_setting="rebirth")
            await play_all_rounds(gm)
            assert gm.game["result"] is None
            await gm.admin_finale_reveal_all()
            assert gm.game["finale"]["stage"] == "decision"
            await gm.admin_decide_finale(pair_present=pair, note="Проверка пары")
            res = gm.game["result"]
            assert res["goal"] == "rebirth"
            assert res["pair_present"] is pair
            assert res["outcome"] == expected
            if pair:
                assert set(res["winners"]) == set(res["bunker_survivor_ids"])
            else:
                assert res["winners"] == []
            # Для цели «Возрождение» без выбора пары итог не объявляется.
            gm2, _ = await make_game(4, mode="basic", goal_setting="rebirth")
            await play_all_rounds(gm2)
            await gm2.admin_finale_reveal_all()
            await gm2.admin_decide_finale(pair_present=None)
            assert gm2.game["result"]["outcome"] == "lose"

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# История выживания: полный сценарий
# ---------------------------------------------------------------------------
def test_story_finale_full_flow():
    async def scenario():
        random.seed(2025)
        gm, players = await make_game(4, mode="story", goal_setting="salvation")
        pids = [p["player_id"] for p in players]
        await play_all_rounds(gm)
        assert gm.game["phase"] == "finale"
        f = gm.game["finale"]
        assert f["mode"] == "story" and f["stage"] == "reveal"
        assert len(f["survivor_ids"]) == 2 and len(f["expelled_ids"]) == 2
        # В историческом финале сначала раскрываются только карты попавших в бункер.
        assert f["reveal_order"] == f["survivor_ids"]
        await gm.admin_finale_reveal_all()
        assert gm.game["finale"]["stage"] == "bunker_threat"
        assert f["threats"] == []
        # Дополнительная угроза (например, от особого условия) + основная.
        await gm.admin_finale_add_threat()
        assert len(f["threats"]) == 1
        await gm.admin_finale_draw_threat()
        assert len(f["threats"]) == 2
        assert f["stage"] == "bunker_poll"
        # 2 персонажа + 5 карт Бункера = 7 целей; против Катастрофы и 2 Угроз = 3 => 21 вопрос.
        assert len(f["polls"]) == 21
        # Первый вопрос: 2 "за" из 4 => полезен (хотя бы половина).
        poll = f["polls"][f["poll_index"]]
        await gm.vote_poll(pids[0], "yes")
        await gm.vote_poll(pids[1], "yes")
        await gm.vote_poll(pids[2], "no")
        # Админ завершает досрочно: 2 >= ceil(4/2) => полезен.
        await gm.admin_finale_resolve_poll(None)
        assert f["polls"][0]["resolved"] is True and f["polls"][0]["useful"] is True
        # Второй вопрос: только 1 "за" — не полезен; проверяем смену голоса до завершения.
        await gm.vote_poll(pids[0], "yes")
        await gm.vote_poll(pids[1], "no")
        await gm.vote_poll(pids[0], "no")
        await gm.vote_poll(pids[2], "no")
        await gm.vote_poll(pids[3], "no")  # все проголосовали -> авто-закрытие
        assert f["polls"][1]["resolved"] is True and f["polls"][1]["useful"] is False
        assert f["poll_index"] == 2
        # Остальные вопросы: все голосуют "за" (полезны все).
        guard = 0
        while gm.game["finale"]["stage"] == "bunker_poll":
            guard += 1
            assert guard < 50
            cur_poll = gm._active_poll_locked()
            assert cur_poll is not None
            for pid in pids:
                await gm.vote_poll(pid, "yes")
        assert gm.game["finale"]["stage"] == "bunker_story"
        story = gm.game["finale"]["bunker_story"]
        kinds = Counter(e["kind"] for e in story["deck"])
        assert kinds["profession"] == 2
        assert kinds["catastrophe"] == 1
        assert kinds["threat"] == 2
        assert kinds["bunker"] == 5  # все карты полезны хотя бы против чего-то
        assert len(story["deck"]) == 10

        # Открываем карты истории, разрешая угрозы по правилам.
        guard = 0
        while gm.game["finale"]["stage"] == "bunker_story":
            guard += 1
            assert guard < 80
            story = gm.game["finale"]["bunker_story"]
            pend = story["pending"]
            if pend is None:
                await gm.admin_finale_story_draw()
            elif pend["useful_bunker_uids"]:
                uid = pend["useful_bunker_uids"][0]
                await gm.admin_finale_story_spend_bunker(uid)
                assert uid in story["spent_bunker"]
            else:
                # Владелец первого полезного персонажа рискует; если он уже отказывался — второй.
                pid = next(x for x in pend["useful_character_ids"] if x not in pend["declined_character_ids"])
                await gm.admin_finale_story_character_choice(pid, True)

        assert gm.game["finale"]["stage"] == "expelled_reveal"
        exp_story_ready = gm.game["finale"]["bunker_story"]
        assert exp_story_ready["finished"] is True
        assert exp_story_ready["unrevealed_died"] == []
        assert set(exp_story_ready["survived"]) <= set(f["survivor_ids"])
        # Изгнанные раскрывают карты по очереди (или ведущий за них).
        guard = 0
        while gm.game["finale"]["stage"] == "expelled_reveal":
            guard += 1
            assert guard < 10
            await gm.admin_finale_reveal_current()
        assert gm.game["finale"]["stage"] == "expelled_poll"
        assert len(f["expelled_threats"]) == 2
        # 2 изгнанных * (Катастрофа + 2 Угрозы) = 6 вопросов.
        assert len(f["polls"]) == 21 + 6
        guard = 0
        while gm.game["finale"]["stage"] == "expelled_poll":
            guard += 1
            assert guard < 30
            for pid in pids:
                await gm.vote_poll(pid, "yes")
        assert gm.game["finale"]["stage"] == "expelled_story"
        estory = gm.game["finale"]["expelled_story"]
        assert Counter(e["kind"] for e in estory["deck"]) == Counter(
            {"profession": 2, "catastrophe": 1, "threat": 2}
        )
        # В стопке изгнанных нет карт Бункера.
        assert not any(e["kind"] == "bunker" for e in estory["deck"])
        # Владельцы решают сами: используем игровые методы для отказа/риска.
        guard = 0
        while gm.game["finale"]["stage"] == "expelled_story":
            guard += 1
            assert guard < 80
            estory = gm.game["finale"]["expelled_story"]
            pend = estory["pending"]
            if pend is None:
                await gm.admin_finale_story_draw()
            else:
                assert pend["useful_bunker_uids"] == []
                owner = next(x for x in pend["useful_character_ids"] if x not in pend["declined_character_ids"])
                # Если владелец один — пусть откажется (проверяем ветку гибели неоткрытых),
                # если есть ещё — первый отказывается, второй рискует.
                remaining_others = [x for x in pend["useful_character_ids"] if x != owner and x not in pend["declined_character_ids"]]
                if remaining_others:
                    await gm.finale_story_character_choice(owner, False)
                    if gm.game["finale"]["stage"] == "expelled_story":
                        pend2 = estory["pending"]
                        if pend2:
                            await gm.finale_story_character_choice(remaining_others[0], True)
                else:
                    await gm.finale_story_character_choice(owner, False)
        assert gm.game["finale"]["stage"] == "decision"
        # Все игроки получили итог; победители — все выжившие (в бункере и из изгнанных).
        await gm.admin_decide_finale(note="История завершена")
        res = gm.game["result"]
        assert gm.game["phase"] == "finished"
        assert res["mode"] == "story" and res["goal"] == "salvation"
        expected_survivors = set(f["bunker_story"]["survived"]) | set(f["expelled_story"]["survived"])
        assert set(res["winners"]) == expected_survivors
        assert res["outcome"] == ("win" if expected_survivors else "lose")
        # Особые условия не открывались автоматически.
        for p in gm.game["players"]:
            for c in p["cards"]:
                if c["is_special"]:
                    assert c["opened"] is False

    asyncio.run(scenario())


def test_story_expelled_owner_decline_paths():
    """Отказ всех владельцев полезных персонажей убивает неоткрытых (белый ящик)."""
    async def scenario():
        gm, players = await make_game(4, mode="story")
        pids = [p["player_id"] for p in players]
        # Быстро доводим до стадии истории, где можно проверить решение владельца.
        await play_all_rounds(gm)
        await gm.admin_finale_reveal_all()
        await gm.admin_finale_draw_threat()
        f = gm.game["finale"]
        while f["stage"] == "bunker_poll":
            for pid in pids:
                await gm.vote_poll(pid, "no")
        story = f["bunker_story"]
        # Все "не полезны": в стопке только профессии, Катастрофа и Угроза.
        assert Counter(e["kind"] for e in story["deck"]) == Counter(
            {"profession": 2, "catastrophe": 1, "threat": 1}
        )
        # Принудительно проверяем решение владельца: открываем профессию, затем угрозу
        # с полезным персонажем (настраиваем полезность вручную).
        survivor = f["survivor_ids"][0]
        f["bunker_usefulness"]["characters"][survivor]["catastrophe"] = True
        # Собираем стопку заново в детерминированном порядке: персонаж, Катастрофа.
        story["deck"] = [
            {"kind": "profession", "player_id": survivor, "card": gm._profession_plain_locked(survivor)},
            {"kind": "catastrophe", "against_key": "catastrophe", "card": gm._plain_from_state_card_locked(gm.game["catastrophe"])},
        ]
        await gm.admin_finale_story_draw()  # профессия -> выжил
        assert story["survived"] == [survivor]
        await gm.admin_finale_story_draw()  # Катастрофа -> ждём решения владельца
        pend = story["pending"]
        assert pend and pend["useful_character_ids"] == [survivor]
        assert pend["useful_bunker_uids"] == []
        # Чужой игрок не может решать за владельца.
        other = next(x for x in f["survivor_ids"] if x != survivor)
        with pytest.raises(GameError):
            await gm.finale_story_character_choice(other, False)
        # Владелец отказывается -> неоткрытые персонажи погибают, история завершается.
        await gm.finale_story_character_choice(survivor, False)
        assert story["finished"] is True
        assert survivor in story["survived"]
        assert set(story["unrevealed_died"]) == set(f["survivor_ids"]) - {survivor}
        assert gm.game["finale"]["stage"] == "expelled_reveal"

    asyncio.run(scenario())
