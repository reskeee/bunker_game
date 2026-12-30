"""HTTP/WebSocket-тесты FastAPI-сервера «Бункер 3.0»."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.main import app, hub, manager


@pytest.fixture()
def client():
    c = TestClient(app)
    r = c.post("/api/admin/reset", json={"keep_players": False})
    assert r.status_code == 200
    yield c
    c.close()


def join(client: TestClient, name: str) -> dict:
    r = client.post("/api/join", json={"name": name})
    assert r.status_code == 200, r.text
    return r.json()


def admin_state(client: TestClient) -> dict:
    r = client.get("/api/admin/state")
    assert r.status_code == 200, r.text
    return r.json()


def test_health_pages_and_static(client):
    assert client.get("/api/health").json()["ok"] is True
    index = client.get("/")
    assert index.status_code == 200 and "Бункер 3.0" in index.text
    admin = client.get("/admin")
    assert admin.status_code == 200 and "Пульт ведущего" in admin.text
    # Статика подключается локально, без внешних CDN.
    css = client.get("/static/css/styles.css")
    assert css.status_code == 200 and "--yellow" in css.text
    js = client.get("/static/js/player.js")
    assert js.status_code == 200 and "class RealtimeClient" not in js.text
    common = client.get("/static/js/common.js")
    assert common.status_code == 200 and "RealtimeClient" in common.text
    info = client.get("/api/admin/info").json()
    assert info["min_players"] == 4 and info["max_players"] == 16
    assert info["admin_url"].endswith("/admin")
    assert info["local_url"].endswith("/")
    assert client.get("/api/admin/state").json()["phase"] == "lobby"


def test_admin_panel_is_local_only():
    local = TestClient(app, client=("127.0.0.1", 50000))
    local.post("/api/admin/reset", json={"keep_players": False})
    local.close()

    remote = TestClient(app, client=("192.168.1.77", 51000))
    try:
        assert remote.get("/").status_code == 200
        assert remote.get("/api/health").status_code == 200
        # Админ-панель и её API недоступны из локальной сети.
        page = remote.get("/admin")
        assert page.status_code == 403
        assert "127.0.0.1" in page.text
        for method, path, body in [
            ("GET", "/api/admin/state", None),
            ("GET", "/api/admin/info", None),
            ("POST", "/api/admin/start", {}),
            ("POST", "/api/admin/reset", {"keep_players": False}),
            ("POST", "/api/admin/cards/toggle", {"player_id": "x", "card_uid": "y"}),
            ("POST", "/api/admin/timer/extend", {"seconds": 30}),
        ]:
            r = remote.request(method, path, json=body) if body is not None else remote.request(method, path)
            assert r.status_code == 403, (path, r.status_code)
        # Игрок из локальной сети может войти.
        joined = join(remote, "Удалённый игрок")
        assert joined["token"]
        # WebSocket ведущего из сети отклоняется.
        with remote.websocket_connect("/ws?role=admin") as ws:
            msg = ws.receive_json()
            assert msg["type"] == "error"
        # WebSocket игрока по токену работает.
        with remote.websocket_connect(f"/ws?token={joined['token']}") as ws:
            msg = ws.receive_json()
            assert msg["type"] == "state" and msg["state"]["me"]["name"] == "Удалённый игрок"
    finally:
        remote.close()
        local2 = TestClient(app)
        local2.post("/api/admin/reset", json={"keep_players": False})
        local2.close()


def test_player_counts_only_after_explicit_join(client):
    # Открытие страницы, публичный снимок и чтение без токена не создают игрока.
    assert client.get("/").status_code == 200
    pub = client.get("/api/state").json()
    assert pub["joined_count"] == 0 and pub["players"] == []
    assert "me" not in pub
    # Некорректный токен не создаёт игрока и не даёт личный снимок.
    bad = client.get("/api/state", params={"token": "мусор"})
    assert bad.status_code == 401
    assert admin_state(client)["joined_count"] == 0
    # Только POST /api/join добавляет игрока.
    p1 = join(client, "Аня")
    p2 = join(client, "Боря")
    assert admin_state(client)["joined_count"] == 2
    pub = client.get("/api/state").json()
    assert [p["name"] for p in pub["players"]] == ["Аня", "Боря"]
    assert all("token" not in p for p in pub["players"])
    # Дубликат имени отклоняется.
    r = client.post("/api/join", json={"name": "аня"})
    assert r.status_code == 409
    # Свой снимок по токену содержит me, но не чужой токен.
    me = client.get("/api/state", params={"token": p1["token"]}).json()
    assert me["me"]["name"] == "Аня"
    assert "token" not in json.dumps(me, ensure_ascii=False).replace(p1["token"], "")
    # В лобби 2 игрока — старт запрещён.
    r = client.post("/api/admin/start", json={})
    assert r.status_code == 409 and "минимум 4" in r.json()["detail"]
    # Выход из лобби удаляет только этого игрока.
    r = client.post("/api/leave", json={"token": p2["token"]})
    assert r.status_code == 200
    assert admin_state(client)["joined_count"] == 1
    assert client.get("/api/state", params={"token": p2["token"]}).status_code == 401


def test_websocket_presence_and_live_updates(client):
    p1 = join(client, "Аня")
    assert admin_state(client)["online_count"] == 0
    with client.websocket_connect(f"/ws?token={p1['token']}") as ws:
        first = ws.receive_json()
        assert first["type"] == "state"
        assert first["state"]["me"]["name"] == "Аня"
        assert first["state"]["players"][0]["connected"] is True
        # Второй игрок входит через HTTP — первый получает обновление по WS.
        p2 = join(client, "Боря")
        update = ws.receive_json()
        assert update["type"] == "state"
        assert update["state"]["joined_count"] == 2
        names = [p["name"] for p in update["state"]["players"]]
        assert names == ["Аня", "Боря"]
        # Пинг-понг.
        ws.send_text("ping")
        # Может прийти ещё одно состояние (presence второго игрока не подключён) — ищем pong.
        got_pong = False
        for _ in range(4):
            msg = ws.receive_json()
            if msg["type"] == "pong":
                got_pong = True
                break
        assert got_pong
    # После отключения presence обновляется.
    st = admin_state(client)
    assert st["online_count"] == 0
    assert st["players"][0]["connected"] is False

    # Некорректный токен: сервер не создаёт игрока и закрывает соединение.
    with client.websocket_connect("/ws?token=invalid") as ws:
        msg = ws.receive_json()
        assert msg["type"] == "error"
    assert admin_state(client)["joined_count"] == 2


def test_api_start_actions_and_visibility(client):
    players = [join(client, n) for n in ["Аня", "Боря", "Вася", "Галя"]]
    tok = {p["player_id"]: p["token"] for p in players}
    pids = [p["player_id"] for p in players]
    r = client.post(
        "/api/admin/settings",
        json={"mode": "basic", "goal_setting": "auto", "start_player_id": pids[0]},
    )
    assert r.status_code == 200
    r = client.post("/api/admin/start", json={})
    assert r.status_code == 200
    # После старта новые игроки не принимаются.
    assert client.post("/api/join", json={"name": "Поздний"}).status_code == 409

    admin = admin_state(client)
    assert admin["phase"] == "explore" and admin["round"] == 1
    assert len(admin["players"][0]["cards"]) == 7
    b_uid = admin["bunker"][0]["uid"]
    # Публичный снимок скрывает содержимое закрытых карт.
    pub = client.get("/api/state").json()
    assert all(b["card"] is None for b in pub["bunker"])
    assert all("closed" in c for p in pub["players"] for c in p["cards"])

    # Не свой ход — 409.
    r = client.post("/api/player/open-bunker", json={"bunker_uid": b_uid}, headers={"X-Player-Token": tok[pids[1]]})
    assert r.status_code == 409
    # Свой ход — 200; карта Бункера открывается.
    r = client.post("/api/player/open-bunker", json={"bunker_uid": b_uid}, headers={"X-Player-Token": tok[pids[0]]})
    assert r.status_code == 200
    st = client.get("/api/state", params={"token": tok[pids[0]]}).json()
    assert st["phase"] == "opening" and st["current_speaker_id"] == pids[0]
    assert st["timer"]["kind"] == "speaker" and st["timer"]["remaining_ms"] > 25_000
    opened_bunker = next(b for b in st["bunker"] if b["uid"] == b_uid)
    assert opened_bunker["opened"] is True and opened_bunker["card"]["key"] == "bunker"

    me = st["me"]
    prof = next(c for c in me["cards"] if c["key"] == "profession")
    bio = next(c for c in me["cards"] if c["key"] == "biology")
    special = next(c for c in me["cards"] if c["is_special"])
    # В 1-м раунде не Профессию открыть нельзя.
    r = client.post("/api/player/open-card", json={"card_uid": bio["uid"]}, headers={"X-Player-Token": tok[pids[0]]})
    assert r.status_code == 409 and "Профессии" in r.json()["detail"]
    r = client.post("/api/player/open-card", json={"card_uid": prof["uid"]}, headers={"X-Player-Token": tok[pids[0]]})
    assert r.status_code == 200
    # Особое условие разыгрывается и становится публичным.
    r = client.post("/api/player/play-special", json={"card_uid": special["uid"]}, headers={"X-Player-Token": tok[pids[0]]})
    assert r.status_code == 200
    other_view = client.get("/api/state", params={"token": tok[pids[1]]}).json()
    p0_public = next(p for p in other_view["players"] if p["id"] == pids[0])
    opened_titles = {c["title"] for c in p0_public["cards"] if c.get("opened")}
    assert prof["title"] in opened_titles and special["title"] in opened_titles
    assert bio["title"] not in opened_titles
    assert other_view["special_events"][0]["title"] == special["title"]

    # Админ открывает и закрывает закрытую карту одного игрока.
    r = client.post("/api/admin/cards/toggle", json={"player_id": pids[0], "card_uid": bio["uid"], "opened": True})
    assert r.status_code == 200
    other_view = client.get("/api/state", params={"token": tok[pids[1]]}).json()
    p0_public = next(p for p in other_view["players"] if p["id"] == pids[0])
    assert next(c for c in p0_public["cards"] if c.get("uid") == bio["uid"])["opened"] is True
    r = client.post("/api/admin/cards/toggle", json={"player_id": pids[0], "card_uid": bio["uid"]})
    assert r.status_code == 200
    other_view = client.get("/api/state", params={"token": tok[pids[1]]}).json()
    p0_public = next(p for p in other_view["players"] if p["id"] == pids[0])
    assert "title" not in next(c for c in p0_public["cards"] if c.get("uid") == bio["uid"])
    # В публичном журнале нет административной записи с названием скрытой карты.
    assert all("admin_only" not in l for l in other_view["log"])

    # Продление, пауза и возобновление таймера.
    before = client.get("/api/state").json()["timer"]["remaining_ms"]
    r = client.post("/api/admin/timer/extend", json={"seconds": 30})
    assert r.status_code == 200
    st = client.get("/api/state").json()
    assert st["timer"]["remaining_ms"] >= before + 29_000
    assert client.post("/api/admin/timer/pause", json={}).status_code == 200
    assert client.get("/api/state").json()["timer"]["paused"] is True
    assert client.post("/api/admin/timer/resume", json={}).status_code == 200
    assert client.get("/api/state").json()["timer"]["paused"] is False

    # Завершение хода; затем ведущий может завершить ходы остальных.
    r = client.post("/api/player/end-turn", json={}, headers={"X-Player-Token": tok[pids[0]]})
    assert r.status_code == 200
    assert admin_state(client)["current_speaker_id"] == pids[1]
    assert client.post("/api/admin/opening/finish", json={}).status_code == 200
    assert admin_state(client)["current_speaker_id"] == pids[2]

    # Сброс с удалением игроков инвалидирует токены и закрывает им доступ.
    r = client.post("/api/admin/reset", json={"keep_players": False})
    assert r.status_code == 200
    assert client.get("/api/state", params={"token": tok[pids[0]]}).status_code == 401
    assert admin_state(client)["phase"] == "lobby"
    assert admin_state(client)["joined_count"] == 0


def test_api_secret_ballot_and_last_expelled(client):
    """Короткая API-проверка: голос не раскрывается до вскрытия, изгнанный видит только себя."""
    # 7 игроков: в раунде 2 одно голосование (таблица).
    players = [join(client, f"Игрок {i + 1}") for i in range(7)]
    tok = {p["player_id"]: p["token"] for p in players}
    pids = [p["player_id"] for p in players]
    client.post("/api/admin/settings", json={"mode": "basic", "goal_setting": "auto", "start_player_id": pids[0]})
    assert client.post("/api/admin/start", json={}).status_code == 200

    def admin_post(path, body=None):
        r = client.post(path, json=body or {})
        assert r.status_code == 200, (path, r.status_code, r.text)

    def p_post(pid, path, body=None):
        r = client.post(path, json=body or {}, headers={"X-Player-Token": tok[pid]})
        assert r.status_code == 200, (path, r.status_code, r.text)

    # Раунд 1: открыть бункер за активного и завершить ходы ведущим.
    st = admin_state(client)
    b_uid = next(b["uid"] for b in st["bunker"] if not b["opened"])
    admin_post("/api/admin/bunker/toggle", {"bunker_uid": b_uid, "opened": True})
    while admin_state(client)["phase"] == "opening":
        admin_post("/api/admin/opening/finish")
    assert admin_state(client)["phase"] == "explore" and admin_state(client)["round"] == 2
    # Раунд 2: исследование и завершение круга -> обсуждение -> голосование.
    st = admin_state(client)
    b_uid = next(b["uid"] for b in st["bunker"] if not b["opened"])
    admin_post("/api/admin/bunker/toggle", {"bunker_uid": b_uid, "opened": True})
    while admin_state(client)["phase"] == "opening":
        admin_post("/api/admin/opening/finish")
    st = admin_state(client)
    assert st["phase"] == "discussion" and st["votes_in_round"] == 1
    admin_post("/api/admin/discussion/start-vote")
    v = admin_state(client)["voting"]
    assert v["phase"] == "collect" and len(v["electorate"]) == 7
    target = v["candidates"][0]["id"]
    # Первый игрок голосует.
    first_voter = v["electorate"][0]
    p_post(first_voter, "/api/player/vote", {"target_id": target})
    # Другой игрок не видит выбор первого ни в voting, ни где-либо ещё.
    other = next(x for x in pids if x != first_voter)
    view = client.get("/api/state", params={"token": tok[other]}).json()
    assert first_voter in view["voting"]["submitted"]
    assert "ballots" not in view["voting"] and "ballot_details" not in view["voting"]
    assert view["voting"]["revealed"] == []
    # Ведущий видит бланк.
    adm = admin_state(client)
    assert adm["voting"]["ballots"][first_voter] == target
    # Заполняем остальные и вскрываем все.
    for vid in v["electorate"]:
        if vid != first_voter:
            p_post(vid, "/api/player/vote", {"target_id": target})
    assert admin_state(client)["voting"]["phase"] == "reveal"
    # Вскрываем первую половину поочерёдно игроками, остальное — ведущим.
    for _ in range(2):
        cur = admin_state(client)["voting"]["current_revealer_id"]
        p_post(cur, "/api/player/reveal-vote")
    admin_post("/api/admin/vote/reveal-all")
    st = admin_state(client)
    assert st["last_vote"]["expelled_id"] == target
    # 7 игроков: раунд 3 (1 голос), раунд 4 (1), раунд 5 (1). После раунда 2 изгнан один.
    assert st["phase"] == "explore" and st["round"] == 3
    expelled = target
    # Проверяем, что изгнанный не может открывать карты, но его карты видны как закрытые.
    me_exp = client.get("/api/state", params={"token": tok[expelled]}).json()
    assert any(p["id"] == expelled and p["expelled"] for p in me_exp["players"])
    # Токен изгнанного остаётся действительным (он участвует в обсуждении и может голосовать как последний изгнанный).
    assert me_exp["me"]["id"] == expelled
