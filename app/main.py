"""FastAPI-сервер игры «Бункер 3.0»: API, WebSocket и раздача статики."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import socket
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .game import GameError, GameManager, MAX_PLAYERS, MIN_PLAYERS

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

DEFAULT_PORT = int(os.environ.get("BUNKER_PORT", "8000"))

manager = GameManager()


# ---------------------------------------------------------------------------
# Определение локального доступа и адресов в локальной сети
# ---------------------------------------------------------------------------
def is_local_host(host: str | None) -> bool:
    """Админ-панель доступна только с устройства, где запущен сервер."""
    if not host:
        return False
    if host in ("testclient", "testserver", "localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def require_local(request: Request) -> None:
    host = request.client.host if request.client else None
    if not is_local_host(host):
        raise HTTPException(
            status_code=403,
            detail=(
                "Админ-панель доступна только на том же устройстве, где запущен сервер. "
                "Откройте http://127.0.0.1:%d/admin на компьютере с сервером." % server_port(request)
            ),
        )


def get_lan_ips() -> list[str]:
    ips: set[str] = set()
    # Основной маршрут (UDP-connect не отправляет пакеты).
    for target in (("10.255.255.255", 1), ("8.8.8.8", 80)):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0.2)
            s.connect(target)
            ip = s.getsockname()[0]
            s.close()
            if ip and not ip.startswith("127.") and ip != "0.0.0.0":
                ips.add(ip)
        except OSError:
            pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip != "0.0.0.0":
                ips.add(ip)
    except OSError:
        pass
    # docker/loopback-подобные адреса не отфильтровываем: в локальной сети может быть
    # несколько интерфейсов, ведущий сам выберет нужный.
    return sorted(ips)


def server_port(request: Request | None = None) -> int:
    if request is not None and request.url.port:
        return int(request.url.port)
    return DEFAULT_PORT


def public_urls(port: int) -> list[str]:
    ips = get_lan_ips()
    if not ips:
        return []
    suffix = "" if port == 80 else f":{port}"
    return [f"http://{ip}{suffix}/" for ip in ips]


# ---------------------------------------------------------------------------
# WebSocket-хаб
# ---------------------------------------------------------------------------
class ConnectionHub:
    def __init__(self, game: GameManager):
        self.game = game
        self.connections: dict[WebSocket, dict[str, Any]] = {}
        self._broadcast_lock = asyncio.Lock()

    async def register(self, ws: WebSocket, role: str, player_id: str | None = None) -> None:
        self.connections[ws] = {"role": role, "player_id": player_id}

    def unregister(self, ws: WebSocket) -> dict[str, Any] | None:
        return self.connections.pop(ws, None)

    def _safe_remove(self, ws: WebSocket) -> None:
        self.connections.pop(ws, None)

    async def broadcast(self) -> None:
        """Рассылает персональные снимки состояния. Вызывается под блокировкой game.lock."""
        async with self._broadcast_lock:
            conns = list(self.connections.items())
            admin_payload: dict[str, Any] | None = None
            player_snapshots: dict[str, dict[str, Any] | None] = {}
            stale: list[WebSocket] = []
            for ws, info in conns:
                try:
                    if info["role"] == "admin":
                        if admin_payload is None:
                            admin_payload = self.game.snapshot_admin()
                        await ws.send_json({"type": "state", "state": admin_payload})
                    else:
                        pid = info["player_id"]
                        if pid not in player_snapshots:
                            player_snapshots[pid] = self.game.snapshot_player(pid)
                        payload = player_snapshots[pid]
                        if payload is None:
                            await ws.send_json(
                                {"type": "removed", "reason": "Игрок удалён из игры."}
                            )
                            stale.append(ws)
                            continue
                        await ws.send_json({"type": "state", "state": payload})
                except Exception:
                    stale.append(ws)
            for ws in stale:
                self._safe_remove(ws)

    async def send_admin_initial(self, ws: WebSocket) -> None:
        try:
            async with self.game.lock:
                payload = self.game.snapshot_admin()
            await ws.send_json({"type": "state", "state": payload})
        except Exception:
            self._safe_remove(ws)


hub = ConnectionHub(manager)
manager.on_change = hub.broadcast


# ---------------------------------------------------------------------------
# Приложение
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    port = DEFAULT_PORT
    urls = public_urls(port)
    print("\n" + "=" * 68)
    print("  БУНКЕР 3.0 — веб-сервер игры")
    print(f"  Админ-панель (только это устройство): http://127.0.0.1:{port}/admin")
    if urls:
        print("  Ссылка для игроков в локальной сети:")
        for u in urls:
            print(f"    {u}")
    else:
        print(f"  Не удалось определить адрес в локальной сети. Игроки: http://<IP-сервера>:{port}/")
    print("=" * 68 + "\n", flush=True)
    yield


app = FastAPI(title="Бункер 3.0", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.exception_handler(GameError)
async def game_error_handler(request: Request, exc: GameError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    first = exc.errors()[0] if exc.errors() else {}
    loc = ".".join(str(x) for x in first.get("loc", []) if x not in ("body", "query"))
    msg = first.get("msg", "Некорректные данные запроса.")
    detail = f"Некорректные данные запроса: {loc} — {msg}" if loc else f"Некорректные данные запроса: {msg}"
    return JSONResponse(status_code=422, content={"detail": detail})


# ---------------------------------------------------------------------------
# Pydantic-схемы запросов
# ---------------------------------------------------------------------------
class JoinIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)


class TokenIn(BaseModel):
    token: str | None = None


class LeaveIn(BaseModel):
    token: str


class OpenBunkerIn(TokenIn):
    bunker_uid: str


class OpenCardIn(TokenIn):
    card_uid: str


class VoteIn(TokenIn):
    target_id: str


class PlaySpecialIn(TokenIn):
    card_uid: str


class PollVoteIn(TokenIn):
    value: str


class StoryChoiceIn(TokenIn):
    sacrifice: bool


class SettingsIn(BaseModel):
    mode: str | None = None
    goal_setting: str | None = None
    start_player_id: str | None = None


class ResetIn(BaseModel):
    keep_players: bool = True


class ToggleCardIn(BaseModel):
    player_id: str
    card_uid: str
    opened: bool | None = None


class ReplaceCardIn(BaseModel):
    player_id: str
    card_uid: str
    opened: bool = True


class DiscardCardIn(BaseModel):
    player_id: str
    card_uid: str


class ToggleBunkerIn(BaseModel):
    bunker_uid: str
    opened: bool | None = None


class ReplaceBunkerIn(BaseModel):
    bunker_uid: str
    opened: bool = True


class ExtendTimerIn(BaseModel):
    seconds: int = 30


class AdminCastVoteIn(BaseModel):
    voter_id: str
    target_id: str


class ManualExpelIn(BaseModel):
    player_id: str
    note: str | None = None


class ResolvePollIn(BaseModel):
    useful: bool | None = None


class SpendBunkerIn(BaseModel):
    bunker_uid: str


class AdminCharacterChoiceIn(BaseModel):
    player_id: str
    sacrifice: bool


class DecideFinaleIn(BaseModel):
    pair_present: bool | None = None
    note: str | None = None


def _extract_token(request: Request, payload_token: str | None = None) -> str | None:
    if payload_token:
        return payload_token
    header = request.headers.get("x-player-token")
    if header:
        return header.strip()
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


async def _require_player(request: Request, payload_token: str | None = None) -> str:
    token = _extract_token(request, payload_token)
    pid = await manager.player_id_by_token(token)
    if pid is None:
        raise HTTPException(
            status_code=401,
            detail="Сессия игрока не найдена. Возможно, игра была сброшена — войдите заново.",
        )
    return pid


def _ok() -> dict[str, Any]:
    return {"ok": True, "version": manager.game["version"]}


# ---------------------------------------------------------------------------
# Страницы и статика
# ---------------------------------------------------------------------------
@app.get("/", include_in_schema=False)
async def index_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/admin", include_in_schema=False)
async def admin_page(request: Request) -> Any:
    host = request.client.host if request.client else None
    if not is_local_host(host):
        port = server_port(request)
        return HTMLResponse(
            status_code=403,
            content=(
                "<!doctype html><html lang='ru'><head><meta charset='utf-8'>"
                "<title>Доступ запрещён</title><style>body{font-family:system-ui;background:#111;"
                "color:#f1f1f1;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}"
                ".b{max-width:560px;padding:32px;border:2px solid #f2c230;border-radius:16px;background:#1b1b1b}"
                "h1{color:#f2c230;margin-top:0}a{color:#f2c230}</style></head><body><div class='b'>"
                "<h1>Админ-панель недоступна с этого устройства</h1>"
                "<p>Панель ведущего работает только на том же устройстве, где запущен сервер игры.</p>"
                f"<p>Откройте <b>http://127.0.0.1:{port}/admin</b> на компьютере с сервером.</p>"
                f"<p><a href='/'>Перейти к экрану игрока</a></p></div></body></html>"
            ),
        )
    return FileResponse(STATIC_DIR / "admin.html")


# ---------------------------------------------------------------------------
# Публичные/игровые REST-эндпоинты
# ---------------------------------------------------------------------------
@app.get("/health")
@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "service": "bunker", "version": "1.0.0"}


@app.get("/api/state")
async def get_state(request: Request, token: str | None = Query(default=None)) -> dict[str, Any]:
    tok = _extract_token(request, token)
    async with manager.lock:
        if tok:
            p = manager._find_by_token_locked(tok)
            if p is None:
                raise HTTPException(status_code=401, detail="Сессия игрока не найдена. Войдите заново.")
            return manager.snapshot_player(p["id"])
        return manager.snapshot_public()


@app.post("/api/join")
async def join(payload: JoinIn) -> dict[str, Any]:
    return await manager.join(payload.name)


@app.post("/api/leave")
async def leave(payload: LeaveIn) -> dict[str, Any]:
    await manager.leave_by_token(payload.token)
    return _ok()


@app.post("/api/player/open-bunker")
async def player_open_bunker(request: Request, payload: OpenBunkerIn) -> dict[str, Any]:
    pid = await _require_player(request, payload.token)
    await manager.open_bunker(pid, payload.bunker_uid)
    return _ok()


@app.post("/api/player/open-card")
async def player_open_card(request: Request, payload: OpenCardIn) -> dict[str, Any]:
    pid = await _require_player(request, payload.token)
    await manager.open_card(pid, payload.card_uid)
    return _ok()


@app.post("/api/player/end-turn")
async def player_end_turn(request: Request, payload: TokenIn | None = Body(default=None)) -> dict[str, Any]:
    pid = await _require_player(request, payload.token if payload else None)
    await manager.end_turn(pid)
    return _ok()


@app.post("/api/player/play-special")
async def player_play_special(request: Request, payload: PlaySpecialIn) -> dict[str, Any]:
    pid = await _require_player(request, payload.token)
    await manager.play_special(pid, payload.card_uid)
    return _ok()


@app.post("/api/player/vote")
async def player_vote(request: Request, payload: VoteIn) -> dict[str, Any]:
    pid = await _require_player(request, payload.token)
    await manager.cast_vote(pid, payload.target_id)
    return _ok()


@app.post("/api/player/reveal-vote")
async def player_reveal_vote(request: Request, payload: TokenIn | None = Body(default=None)) -> dict[str, Any]:
    pid = await _require_player(request, payload.token if payload else None)
    await manager.reveal_vote(pid)
    return _ok()


@app.post("/api/player/end-defense")
async def player_end_defense(request: Request, payload: TokenIn | None = Body(default=None)) -> dict[str, Any]:
    pid = await _require_player(request, payload.token if payload else None)
    await manager.end_tie_defense(pid)
    return _ok()


@app.post("/api/player/finale/reveal")
async def player_finale_reveal(request: Request, payload: TokenIn | None = Body(default=None)) -> dict[str, Any]:
    pid = await _require_player(request, payload.token if payload else None)
    await manager.finale_reveal_current(pid)
    return _ok()


@app.post("/api/player/finale/poll-vote")
async def player_poll_vote(request: Request, payload: PollVoteIn) -> dict[str, Any]:
    pid = await _require_player(request, payload.token)
    await manager.vote_poll(pid, payload.value)
    return _ok()


@app.post("/api/player/finale/story-choice")
async def player_story_choice(request: Request, payload: StoryChoiceIn) -> dict[str, Any]:
    pid = await _require_player(request, payload.token)
    await manager.finale_story_character_choice(pid, payload.sacrifice)
    return _ok()


# ---------------------------------------------------------------------------
# WebSocket
# ---------------------------------------------------------------------------
@app.websocket("/ws")
async def websocket_endpoint(
    ws: WebSocket,
    role: str | None = Query(default=None),
    token: str | None = Query(default=None),
) -> None:
    await ws.accept()
    client_host = ws.client.host if ws.client else None
    if role == "admin":
        if not is_local_host(client_host):
            await ws.send_json(
                {"type": "error", "detail": "Админ-панель доступна только на устройстве сервера."}
            )
            await ws.close(code=4403)
            return
        await hub.register(ws, "admin")
        await hub.send_admin_initial(ws)
        try:
            while True:
                text = await ws.receive_text()
                if text == "ping":
                    await ws.send_json({"type": "pong"})
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            hub.unregister(ws)
        return

    # Игровое подключение: только по токену, выданному при POST /api/join.
    pid = await manager.player_id_by_token(token)
    if pid is None:
        await ws.send_json(
            {"type": "error", "code": 4401, "detail": "Сессия игрока не найдена. Войдите заново."}
        )
        try:
            await ws.close(code=4401)
        except Exception:
            pass
        return
    await hub.register(ws, "player", pid)
    await manager.presence_add(pid)
    try:
        while True:
            text = await ws.receive_text()
            if text == "ping":
                await ws.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        # Даже если соединение уже было удалено из хаба при ошибке отправки,
        # presence нужно уменьшить, иначе игрок навсегда останется «в сети».
        hub.unregister(ws)
        await manager.presence_remove(pid)


# ---------------------------------------------------------------------------
# Админские REST-эндпоинты (только localhost)
# ---------------------------------------------------------------------------
@app.get("/api/admin/info")
async def admin_info(request: Request) -> dict[str, Any]:
    require_local(request)
    port = server_port(request)
    urls = public_urls(port)
    return {
        "port": port,
        "local_url": f"http://127.0.0.1:{port}/",
        "admin_url": f"http://127.0.0.1:{port}/admin",
        "player_urls": urls,
        "lan_ips": get_lan_ips(),
        "min_players": MIN_PLAYERS,
        "max_players": MAX_PLAYERS,
    }


@app.get("/api/admin/state")
async def admin_state(request: Request) -> dict[str, Any]:
    require_local(request)
    async with manager.lock:
        return manager.snapshot_admin()


@app.post("/api/admin/settings")
async def admin_settings(request: Request, payload: SettingsIn) -> dict[str, Any]:
    require_local(request)
    kwargs: dict[str, Any] = {}
    if "mode" in payload.model_fields_set:
        kwargs["mode"] = payload.mode
    if "goal_setting" in payload.model_fields_set:
        kwargs["goal_setting"] = payload.goal_setting
    if "start_player_id" in payload.model_fields_set:
        kwargs["start_player_id"] = payload.start_player_id
    await manager.update_settings(**kwargs)
    return _ok()


@app.post("/api/admin/start")
async def admin_start(request: Request) -> dict[str, Any]:
    require_local(request)
    await manager.start_game()
    return _ok()


@app.post("/api/admin/reset")
async def admin_reset(request: Request, payload: ResetIn | None = Body(default=None)) -> dict[str, Any]:
    require_local(request)
    keep = True if payload is None else payload.keep_players
    await manager.reset(keep_players=keep)
    return _ok()


@app.post("/api/admin/players/{player_id}/kick")
async def admin_kick(request: Request, player_id: str) -> dict[str, Any]:
    require_local(request)
    await manager.admin_kick(player_id)
    return _ok()


@app.post("/api/admin/cards/toggle")
async def admin_toggle_card(request: Request, payload: ToggleCardIn) -> dict[str, Any]:
    require_local(request)
    await manager.admin_toggle_card(payload.player_id, payload.card_uid, payload.opened)
    return _ok()


@app.post("/api/admin/cards/replace")
async def admin_replace_card(request: Request, payload: ReplaceCardIn) -> dict[str, Any]:
    require_local(request)
    await manager.admin_replace_card(payload.player_id, payload.card_uid, payload.opened)
    return _ok()


@app.post("/api/admin/cards/discard")
async def admin_discard_card(request: Request, payload: DiscardCardIn) -> dict[str, Any]:
    require_local(request)
    await manager.admin_discard_card(payload.player_id, payload.card_uid)
    return _ok()


@app.post("/api/admin/bunker/toggle")
async def admin_toggle_bunker(request: Request, payload: ToggleBunkerIn) -> dict[str, Any]:
    require_local(request)
    await manager.admin_toggle_bunker(payload.bunker_uid, payload.opened)
    return _ok()


@app.post("/api/admin/bunker/replace")
async def admin_replace_bunker(request: Request, payload: ReplaceBunkerIn) -> dict[str, Any]:
    require_local(request)
    await manager.admin_replace_bunker(payload.bunker_uid, payload.opened)
    return _ok()


@app.post("/api/admin/timer/extend")
async def admin_extend_timer(request: Request, payload: ExtendTimerIn) -> dict[str, Any]:
    require_local(request)
    await manager.extend_timer(payload.seconds)
    return _ok()


@app.post("/api/admin/timer/pause")
async def admin_pause_timer(request: Request) -> dict[str, Any]:
    require_local(request)
    await manager.pause_timer()
    return _ok()


@app.post("/api/admin/timer/resume")
async def admin_resume_timer(request: Request) -> dict[str, Any]:
    require_local(request)
    await manager.resume_timer()
    return _ok()


@app.post("/api/admin/explore/skip")
async def admin_skip_explore(request: Request) -> dict[str, Any]:
    require_local(request)
    await manager.skip_explore()
    return _ok()


@app.post("/api/admin/opening/finish")
async def admin_finish_turn(request: Request) -> dict[str, Any]:
    require_local(request)
    await manager.admin_finish_turn()
    return _ok()


@app.post("/api/admin/discussion/start-vote")
async def admin_start_vote(request: Request) -> dict[str, Any]:
    require_local(request)
    await manager.admin_start_vote()
    return _ok()


@app.post("/api/admin/vote/cast")
async def admin_cast_vote(request: Request, payload: AdminCastVoteIn) -> dict[str, Any]:
    require_local(request)
    await manager.admin_cast_vote(payload.voter_id, payload.target_id)
    return _ok()


@app.post("/api/admin/vote/reveal")
async def admin_reveal_vote(request: Request) -> dict[str, Any]:
    require_local(request)
    await manager.admin_reveal_vote()
    return _ok()


@app.post("/api/admin/vote/reveal-all")
async def admin_reveal_all_votes(request: Request) -> dict[str, Any]:
    require_local(request)
    await manager.admin_reveal_all_votes()
    return _ok()


@app.post("/api/admin/tie/end-defense")
async def admin_end_defense(request: Request) -> dict[str, Any]:
    require_local(request)
    await manager.admin_end_tie_defense()
    return _ok()


@app.post("/api/admin/players/expel")
async def admin_manual_expel(request: Request, payload: ManualExpelIn) -> dict[str, Any]:
    require_local(request)
    await manager.admin_manual_expel(payload.player_id, payload.note)
    return _ok()


@app.post("/api/admin/finale/reveal")
async def admin_finale_reveal(request: Request) -> dict[str, Any]:
    require_local(request)
    await manager.admin_finale_reveal_current()
    return _ok()


@app.post("/api/admin/finale/reveal-all")
async def admin_finale_reveal_all(request: Request) -> dict[str, Any]:
    require_local(request)
    await manager.admin_finale_reveal_all()
    return _ok()


@app.post("/api/admin/finale/draw-threat")
async def admin_finale_draw_threat(request: Request) -> dict[str, Any]:
    require_local(request)
    await manager.admin_finale_draw_threat()
    return _ok()


@app.post("/api/admin/finale/add-threat")
async def admin_finale_add_threat(request: Request) -> dict[str, Any]:
    require_local(request)
    await manager.admin_finale_add_threat()
    return _ok()


@app.post("/api/admin/finale/poll/resolve")
async def admin_finale_resolve_poll(
    request: Request, payload: ResolvePollIn | None = Body(default=None)
) -> dict[str, Any]:
    require_local(request)
    await manager.admin_finale_resolve_poll(payload.useful if payload else None)
    return _ok()


@app.post("/api/admin/finale/story/draw")
async def admin_finale_story_draw(request: Request) -> dict[str, Any]:
    require_local(request)
    await manager.admin_finale_story_draw()
    return _ok()


@app.post("/api/admin/finale/story/spend-bunker")
async def admin_finale_story_spend_bunker(request: Request, payload: SpendBunkerIn) -> dict[str, Any]:
    require_local(request)
    await manager.admin_finale_story_spend_bunker(payload.bunker_uid)
    return _ok()


@app.post("/api/admin/finale/story/character-choice")
async def admin_finale_story_character_choice(
    request: Request, payload: AdminCharacterChoiceIn
) -> dict[str, Any]:
    require_local(request)
    await manager.admin_finale_story_character_choice(payload.player_id, payload.sacrifice)
    return _ok()


@app.post("/api/admin/finale/decide")
async def admin_finale_decide(request: Request, payload: DecideFinaleIn) -> dict[str, Any]:
    require_local(request)
    await manager.admin_decide_finale(payload.pair_present, payload.note)
    return _ok()


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=DEFAULT_PORT,
        reload=False,
        log_level="info",
    )
