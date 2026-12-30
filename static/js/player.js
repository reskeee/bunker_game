/* Экран игрока «Бункер 3.0». */
(function () {
  'use strict';

  const {
    esc, cardHTML, cardBackHTML, fmtTime, clockTime, api, toast,
    phaseBadge, goalLabel, modeLabel, RealtimeClient, syncClock, setTimer, tickTimers,
  } = window.Bunker;

  const TOKEN_KEY = 'bunker3_token';
  const NAME_KEY = 'bunker3_name';

  let token = null;
  let state = null;
  let client = null;
  let joinPollTimer = null;
  let publicLobby = null;
  let joining = false;
  let connStatus = 'connecting';
  let selectedVote = null;
  let selectedVoteSeq = null;

  const $ = (id) => document.getElementById(id);

  function storageGet(key) {
    try { return localStorage.getItem(key); } catch (e) { return null; }
  }
  function storageSet(key, val) {
    try { localStorage.setItem(key, val); } catch (e) { /* ignore */ }
  }
  function storageRemove(key) {
    try { localStorage.removeItem(key); } catch (e) { /* ignore */ }
  }

  // -------------------------------------------------------------------------
  // Экраны и подключение
  // -------------------------------------------------------------------------
  function setScreen(name) {
    ['join', 'loading', 'lobby', 'game'].forEach((n) => {
      const el = $(`screen-${n}`);
      if (el) el.classList.toggle('hidden', n !== name);
    });
  }

  function brandHTML(small) {
    return `<div class="brand${small ? ' brand--sm' : ''}"><span class="brand__mark" aria-hidden="true">☢</span><span><span class="brand__text">Бункер <b>3.0</b></span><span class="brand__sub">Выживание в локальной сети</span></span></div>`;
  }

  function connChipHTML() {
    const dot = connStatus === 'online' ? 'dot--online' : connStatus === 'connecting' ? 'dot--online' : 'dot--offline';
    const label = connStatus === 'online' ? 'В сети' : connStatus === 'connecting' ? 'Подключение…' : 'Нет связи…';
    return `<span class="chip" data-conn-chip><span class="dot ${dot}" data-conn-dot></span><span data-conn-text>${label}</span></span>`;
  }

  function updateConnStatus(status) {
    connStatus = status;
    const online = status === 'online';
    const connecting = status === 'connecting';
    document.querySelectorAll('[data-conn-dot]').forEach((el) => {
      el.classList.toggle('dot--online', online || connecting);
      el.classList.toggle('dot--offline', !online && !connecting);
    });
    document.querySelectorAll('[data-conn-text]').forEach((el) => {
      el.textContent = online ? 'В сети' : connecting ? 'Подключение…' : 'Нет связи…';
    });
  }

  function stopJoinPoll() {
    clearInterval(joinPollTimer);
    joinPollTimer = null;
  }

  async function refreshPublicLobby() {
    if (token) return;
    try {
      const st = await api('/api/state');
      publicLobby = st;
      if (st && st.phase === 'lobby') updateJoinPreview(st);
    } catch (e) { /* сервер может быть временно недоступен */ }
  }

  function updateJoinPreview(st) {
    publicLobby = st;
    const preview = $('join-preview');
    const input = $('join-name');
    const btn = $('join-btn');
    if (!preview || !input || !btn) return;
    if (st.phase !== 'lobby') {
      preview.innerHTML = `Сейчас идёт игра: <b>${esc(st.phase_label || st.phase)}</b>. Новые игроки не могут присоединиться до следующей игры. Если вы уже входили, откройте игру в том же браузере.`;
      preview.dataset.canJoin = '0';
      input.disabled = true;
      btn.disabled = true;
      btn.textContent = 'Игра уже идёт';
      return;
    }
    const names = (st.players || []).map((p) => esc(p.name));
    const n = st.joined_count || 0;
    const canJoin = st.can_join !== false && n < (st.max_players || 16);
    preview.dataset.canJoin = canJoin ? '1' : '0';
    input.disabled = !canJoin;
    btn.disabled = !canJoin || joining;
    if (!joining) btn.textContent = canJoin ? 'Войти в игру →' : 'Мест нет';
    preview.innerHTML = `В лобби сейчас: <b>${n}</b> из ${st.max_players || 16} игроков · режим: <b>${esc(modeLabel(st.mode))}</b> · цель: <b>${esc(lobbyGoalText(st))}</b>` +
      (names.length ? `<div class="tiny muted" style="margin-top:4px">${names.join(', ')}</div>` : '<div class="tiny muted" style="margin-top:4px">Пока никто не вошёл — будьте первым.</div>');
  }

  function lobbyGoalText(st) {
    if (st.goal_setting === 'auto') {
      const eff = (st.joined_count || 0) <= 7 ? 'salvation' : 'rebirth';
      return `Авто — ${goalLabel(eff)} (${(st.joined_count || 0) <= 7 ? 'до 7 игроков' : '8+ игроков'})`;
    }
    return goalLabel(st.goal_setting);
  }

  function showJoin(errorMessage) {
    stopJoinPoll();
    if (client) { client.close(); client = null; }
    setScreen('join');
    const err = $('join-error');
    if (err) err.textContent = errorMessage || '';
    const nameInput = $('join-name');
    if (nameInput) {
      if (!nameInput.value) nameInput.value = storageGet(NAME_KEY) || '';
      nameInput.disabled = false;
    }
    const btn = $('join-btn');
    if (btn) { btn.disabled = false; btn.textContent = 'Войти в игру →'; }
    joining = false;
    refreshPublicLobby();
    stopJoinPoll();
    joinPollTimer = setInterval(refreshPublicLobby, 2500);
  }

  function clearSession() {
    stopJoinPoll();
    if (client) { client.close(); client = null; }
    token = null;
    state = null;
    publicLobby = null;
    storageRemove(TOKEN_KEY);
  }

  async function initSession() {
    if (!token) { showJoin(); return; }
    setScreen('loading');
    if (client) client.close();
    client = new RealtimeClient({
      role: 'player',
      token,
      onState: handleState,
      onRemoved: (reason) => {
        if (!token) return;
        clearSession();
        showJoin(reason || 'Вы удалены из игры.');
      },
      onAuthError: (detail) => {
        if (!token) return;
        clearSession();
        showJoin(detail || 'Сессия не найдена — войдите заново.');
      },
      onStatus: updateConnStatus,
    });
    try {
      const st = await api('/api/state', { token });
      handleState(st);
    } catch (err) {
      if (/Сессия|401/.test(err.message)) {
        clearSession();
        showJoin('Сессия не найдена — войдите заново.');
      } else {
        toast(err.message, 'error');
      }
    }
  }

  async function refreshState() {
    if (!token) return;
    try {
      const st = await api('/api/state', { token });
      handleState(st);
    } catch (err) {
      if (/Сессия/.test(err.message)) {
        clearSession();
        showJoin('Сессия не найдена — войдите заново.');
      }
    }
  }

  function handleState(st) {
    if (!st) return;
    if (!st.me) {
      // Снимок без личной руки мог прийти только до входа.
      return;
    }
    state = st;
    syncClock(st);
    setTimer(st.timer);
    render();
    tickTimers();
    updateConnStatus(connStatus);
  }

  // -------------------------------------------------------------------------
  // Отрисовка
  // -------------------------------------------------------------------------
  function render() {
    if (!state) return;
    if (state.phase === 'lobby') {
      setScreen('lobby');
      const root = $('screen-lobby');
      root.innerHTML = renderLobby(state);
    } else {
      setScreen('game');
      const root = $('screen-game');
      const y = window.scrollY;
      root.innerHTML = renderGame(state);
      window.scrollTo(0, y);
      document.querySelectorAll('[data-story-scroll]').forEach((el) => { el.scrollTop = el.scrollHeight; });
    }
  }

  function renderLobby(st) {
    const me = st.me;
    const n = st.joined_count;
    const need = Math.max(0, st.min_players - n);
    const roster = (st.players || []).map((p, idx) => `
      <div class="roster-row ${p.id === me.id ? 'roster-row--you' : ''}">
        <span class="roster-row__seat">${idx + 1}</span>
        <span class="dot ${p.connected ? 'dot--online' : 'dot--offline'}" title="${p.connected ? 'В сети' : 'Не в сети'}"></span>
        <div class="grow">
          <div class="roster-row__name">${esc(p.name)} ${p.id === me.id ? '<span class="badge badge--yellow">Вы</span>' : ''}</div>
          <div class="tiny muted">Присоединился в ${clockTime(p.joined_at)}</div>
        </div>
        ${p.connected ? '<span class="badge badge--green">В сети</span>' : '<span class="badge">Не в сети</span>'}
      </div>`).join('');

    return `<div class="simple-screen">
      <div class="topbar-simple">
        ${brandHTML(false)}
        <div class="row">
          ${connChipHTML()}
          <span class="chip">Вы: <b>${esc(me.name)}</b></span>
        </div>
      </div>
      <div class="lobby-wrap">
        <section class="panel lobby-hero">
          <div class="join-hero__kicker">Лобби · ожидание ведущего</div>
          <h1 class="lobby-hero__title">Вы в игре, <span>${esc(me.name)}</span>!</h1>
          <p class="hint" style="font-size:14px;max-width:75ch">
            Ваше место зарезервировано. Ведущий запустит игру со своего устройства. После старта
            вы получите 6 карт персонажа и 1 карту Особого условия — они появятся здесь.
          </p>
          <div class="row mt-12">
            <span class="chip chip--yellow">Игроков: <b>${n}</b> / ${st.max_players}</span>
            <span class="chip">Режим: <b>${esc(modeLabel(st.mode))}</b></span>
            <span class="chip">Цель: <b>${esc(lobbyGoalText(st))}</b></span>
            <span class="chip">${need > 0 ? `Нужно ещё <b>${need}</b> для старта` : '<b>Можно начинать!</b>'}</span>
          </div>
        </section>

        <div class="lobby-grid">
          <section class="panel">
            <div class="panel__head">
              <h2 class="panel__title">Игроки в лобби</h2>
              <span class="badge ${need === 0 ? 'badge--green' : 'badge--yellow'}">${n} / ${st.max_players}</span>
            </div>
            <div class="player-roster">${roster || '<div class="empty-state">Пока никого</div>'}</div>
            <p class="hint mt-12">
              Игроками считаются только те, кто ввёл имя и нажал «Войти». Ведущий и просто открытые
              страницы в число игроков не входят. Присоединиться можно, пока игра не началась.
            </p>
            <div class="mt-12">
              <button type="button" class="btn btn--ghost btn--sm" data-action="leave-lobby">Выйти из лобби</button>
            </div>
          </section>

          <div class="stack">
            <section class="panel">
              <div class="panel__head"><h2 class="panel__title">Стол на ${n} ${pluralPlayers(n)}</h2></div>
              ${renderTablePreview(st)}
            </section>
            <section class="panel">
              <div class="panel__head"><h2 class="panel__title">Как проходит игра</h2></div>
              <ul class="join-hero__steps" style="margin:0">
                <li><b>01</b><span>Ведущий раздаёт карты и открывает Катастрофу. Пять карт Бункера лежат закрытыми.</span></li>
                <li><b>02</b><span>Каждый раунд: активный игрок открывает карту Бункера, затем все неизгнанные по очереди открывают по одной своей карте и выступают (30 секунд). В 1-м раунде открывают Профессию.</span></li>
                <li><b>03</b><span>Если по таблице раундов положено голосование — общее обсуждение (1 минута), тайные бланки, поочерёдное вскрытие. Набравший больше всех голосов изгоняется.</span></li>
                <li><b>04</b><span>Одна карта персонажа остаётся закрытой до финала. После 5 раундов неизгнанные попадают в бункер.</span></li>
              </ul>
            </section>
          </div>
        </div>
      </div>
    </div>`;
  }

  function pluralPlayers(n) {
    const m10 = n % 10, m100 = n % 100;
    if (m10 === 1 && m100 !== 11) return 'игрока';
    if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return 'игроков';
    return 'игроков';
  }

  function renderTablePreview(st) {
    const t = st.table;
    if (!t) {
      return `<div class="empty-state">По таблице правил игра рассчитана на 4–16 игроков. Сейчас в лобби ${st.joined_count} — нужно ещё ${Math.max(0, 4 - st.joined_count)}.</div>`;
    }
    const rows = [0, 1, 2, 3, 4].map((i) => `
      <tr><td>Раунд ${i + 1}</td>${t.votes.map((v) => `<td>${v > 0 ? `<b>${v}</b>` : '—'}</td>`).join('')}</tr>`).join('');
    return `<div style="overflow-x:auto">
      <table class="rule-table">
        <thead><tr><th>Число игроков</th>${t.votes.map((_, i) => `<th>${i + 4}</th>`).join('')}</tr></thead>
        <tbody>
          ${rows}
          <tr><td>Изгнанных</td>${t.votes.map((_, i) => `<td>${i + 4 === t.player_count ? `<b>${t.expelled}</b>` : '—'}</td>`).join('')}</tr>
          <tr><td>Мест в бункере</td>${t.votes.map((_, i) => `<td>${i + 4 === t.player_count ? `<b>${t.seats}</b>` : '—'}</td>`).join('')}</tr>
        </tbody>
      </table>
    </div>
    <p class="hint mt-8">Число голосований по раундам для <b>${st.joined_count}</b> игроков: ${t.votes.map((v, i) => `р.${i + 1} — ${v}`).join(', ')}. Всего будет изгнано <b>${t.expelled}</b>, мест в бункере <b>${t.seats}</b>.</p>`;
  }

  function renderGame(st) {
    const me = st.me;
    const timerHtml = st.timer ? renderTimerPanel(st.timer) : '';
    const resultHtml = st.result ? renderResultBanner(st.result, st) : '';
    return `<header class="game-top">
        <div class="game-top__inner">
          ${brandHTML(true)}
          <span class="chip">Раунд <b>${st.round}</b> / ${st.max_rounds}</span>
          ${phaseBadge(st.phase)}
          <span class="chip">Цель: <b>${esc(goalLabel(st.goal))}</b></span>
          <span class="game-top__spacer"></span>
          ${connChipHTML()}
          <span class="game-top__me">
            <span class="dot dot--online"></span>${esc(me.name)}
            ${st.players.find((p) => p.id === me.id && p.expelled) ? '<span class="badge badge--red">Изгнаны</span>' : ''}
          </span>
        </div>
      </header>
      <main class="game-main">
        ${timerHtml}
        ${resultHtml}
        ${renderAction(st)}
        <div class="game-grid">
          <div class="col-primary">
            ${renderOwnHandPanel(st)}
            ${renderPlayersPanel(st)}
          </div>
          <aside class="col-side">
            ${renderTablePanel(st)}
            ${renderSpecialEventsPanel(st)}
            ${renderVoteHistoryPanel(st)}
            ${renderLogPanel(st)}
          </aside>
        </div>
      </main>`;
  }

  function renderTimerPanel(timer) {
    return `<div class="timer-panel" data-timer-box>
      <div>
        <span class="timer-panel__kicker">Таймер · ведущий может продлить</span>
        <div class="timer-panel__label">${esc(timer.label)}</div>
      </div>
      <div class="timer-panel__progress-wrap">
        <div class="timer-progress"><span class="timer-progress__fill" data-timer-bar></span></div>
      </div>
      <div class="timer-value" data-timer-value>${fmtTime(timer.remaining_ms)}</div>
    </div>`;
  }

  function renderResultBanner(result, st) {
    const win = result.outcome === 'win';
    const iWon = win && (result.winners || []).includes(st.me.id);
    const tone = iWon ? 'win' : 'lose';
    const mode = modeLabel(result.mode);
    const goal = goalLabel(result.goal);
    const winners = (result.winner_names || []).map(esc);
    const survivors = (result.survivor_names || []).map(esc);
    const bunker = (result.bunker_survivor_names || []).map(esc);
    const expelledSurv = (result.expelled_survivor_names || []).map(esc);
    let text = '';
    if (result.mode === 'basic') {
      if (win) {
        text = result.goal === 'rebirth'
          ? `В бункере есть разнополая пара, способная продолжить род. Победители: <b>${winners.join(', ')}</b>.`
          : `Все попавшие в бункер побеждают! Победители: <b>${winners.join(', ')}</b>.`;
      } else if (result.goal === 'rebirth') {
        text = `В бункере нет разнополой пары, способной продолжить род. Попавшие в бункер: ${bunker.join(', ') || 'никто'}.`;
      } else {
        text = 'В бункере не осталось выживших.';
      }
    } else {
      const bunkerLine = bunker.length ? `Выжили в бункере: <b>${bunker.join(', ')}</b>.` : 'В бункере никто не выжил.';
      const expLine = expelledSurv.length ? ` Из изгнанных выжили: <b>${expelledSurv.join(', ')}</b>.` : ' Из изгнанных не выжил никто.';
      if (win) {
        const reason = result.goal === 'rebirth' ? ' Среди выживших есть разнополая пара, способная продолжить род.' : '';
        text = `${bunkerLine}${expLine}${reason} Победители: <b>${winners.join(', ') || survivors.join(', ')}</b>.`;
      } else {
        const reason = (survivors.length && result.goal === 'rebirth' && result.pair_present === false)
          ? ' В выжившей группе нет разнополой пары, способной продолжить род.'
          : (survivors.length ? '' : ' Выживших нет.');
        text = `${bunkerLine}${expLine}${reason} Победителей нет.`;
      }
    }
    const title = iWon ? 'Ваша победа!' : (win ? 'Игра завершена' : 'Поражение');
    return `<div class="result-banner result-banner--${tone}">
      <div class="join-hero__kicker" style="margin:0">Итог игры · ${esc(mode)} · цель «${esc(goal)}» · ${win ? 'победа' : 'поражение'}</div>
      <div class="result-banner__title">${title}</div>
      <div class="result-banner__text">${text}${result.note ? `<br><span class="muted">Комментарий ведущего: ${esc(result.note)}</span>` : ''}</div>
    </div>`;
  }

  // ------------------------------ рука игрока ------------------------------
  function renderOwnHandPanel(st) {
    const me = st.me;
    const chars = me.cards.filter((c) => !c.is_special);
    const specs = me.cards.filter((c) => c.is_special);
    const openedCount = chars.filter((c) => c.opened).length;
    const openedThisRound = Boolean(st.round_opened[me.id]);
    const profCard = chars.find((c) => c.key === 'profession');
    const profOpened = Boolean(profCard && profCard.opened);
    const isMyTurn = st.phase === 'opening' && st.current_speaker_id === me.id && !me.expelled;
    const needProf = st.round === 1 && !profOpened;

    let hint = '';
    if (st.phase === 'opening') {
      if (isMyTurn) {
        if (openedThisRound) {
          hint = 'Вы открыли карту в этом раунде. Аргументируйте, почему вы нужны бункеру, и нажмите «Завершить выступление» в жёлтом блоке выше.';
        } else if (st.round === 1 && needProf) {
          hint = 'Раунд 1: откройте карту <b>Профессии</b>. После открытия карты выступите и завершите ход.';
        } else if (st.round === 1 && profOpened) {
          hint = 'Карта Профессии уже открыта. Можно открыть ещё одну карту по желанию или сразу завершить выступление.';
        } else {
          hint = 'Ваш ход: нажмите «Открыть карту» на одной из закрытых карт персонажа.';
        }
      } else if (me.expelled) {
        hint = 'Вы изгнаны и больше не открываете карты до финала.';
      } else {
        const cur = st.players.find((p) => p.id === st.current_speaker_id);
        hint = `Сейчас карту открывает и выступает <b>${esc(cur ? cur.name : 'другой игрок')}</b>. Вы откроете свою карту, когда придёт ваш ход.`;
      }
    } else if (st.phase === 'finale') {
      hint = 'Финал: оставшиеся карты персонажей раскрываются по очереди. Карты Особых условий открывать не нужно.';
    } else if (st.phase === 'finished') {
      hint = 'Игра завершена.';
    } else if (me.expelled) {
      hint = 'Вы изгнаны: карты не открываются до финала, но вы участвуете в обсуждении, а последний изгнанный — голосует.';
    } else if (st.phase === 'explore' && st.round_leader_id === me.id) {
      hint = 'Сначала откройте карту Бункера в жёлтом блоке выше — после этого вы откроете карту персонажа (в 1-м раунде — Профессию) и выступите.';
    } else {
      hint = 'Сейчас карты не открываются — идёт другой этап раунда.';
    }

    const cardsHtml = chars.map((card) => {
      let badge = 'Закрыта';
      if (card.discarded) badge = 'Сброшена';
      else if (card.opened) badge = 'Открыта';
      let actions = '';
      if (isMyTurn) {
        const already = openedThisRound;
        const allowed = !card.opened && !card.discarded && !already && !(needProf && card.key !== 'profession');
        if (allowed) {
          actions = `<button type="button" class="btn btn--primary btn--sm btn--block" data-action="open-card" data-card="${card.uid}">Открыть карту</button>`;
        } else if (!card.opened && !card.discarded && !already && needProf && card.key !== 'profession') {
          actions = '<span class="tiny muted">В 1-м раунде сначала откройте Профессию</span>';
        }
      }
      return cardHTML(card, {
        stateBadge: badge,
        actions,
        dim: Boolean(card.discarded),
      });
    }).join('');

    const specsHtml = specs.map((card) => {
      let badge = 'В руке';
      let actions = '';
      if (card.discarded) badge = 'Сброшено';
      else if (card.played) badge = 'Разыграно';
      else if (st.me.can_play_special) {
        actions = `<button type="button" class="btn btn--primary btn--sm btn--block" data-action="play-special" data-card="${card.uid}">Разыграть условие</button>`;
      }
      return cardHTML(card, {
        stateBadge: badge,
        actions,
        dim: Boolean(card.discarded),
      });
    }).join('');

    return `<section class="panel" id="own-hand">
      <div class="panel__head">
        <h2 class="panel__title">Ваша рука</h2>
        <div class="row">
          <span class="badge badge--outline">Карт персонажа открыто: ${openedCount} / 6</span>
          <span class="badge">Закрытые карты видны только вам</span>
        </div>
      </div>
      <div class="hand-group">
        <div class="section-title section-title--yellow">Карты персонажа</div>
        <div class="hint">${hint}</div>
        <div class="hand-grid">${cardsHtml}</div>
      </div>
      <hr class="hr">
      <div class="hand-group">
        <div class="section-title section-title--yellow">Особое условие</div>
        <div class="hint">Эту карту можно разыграть в любой момент согласно её тексту. Она откроется для всех, а ведущий поможет применить эффект. В финале её открывать не нужно, если вы не разыгрывали её.</div>
        <div class="hand-grid">${specsHtml}</div>
      </div>
    </section>`;
  }

  // ------------------------------ игроки за столом ------------------------------
  function playerBadges(p, st) {
    const out = [];
    const me = st.me;
    if (p.id === me.id) out.push('<span class="badge badge--you">Вы</span>');
    if (p.expelled) out.push(`<span class="badge badge--red">Изгнан${p.expulsion_order ? ` №${p.expulsion_order}` : ''}</span>`);
    else if ((st.phase === 'finale' || st.phase === 'finished') && p.is_bunker_survivor) out.push('<span class="badge badge--green">В бункере</span>');
    if (p.id === st.last_expelled_id && p.expelled) out.push('<span class="badge badge--orange">Последний изгнанный</span>');
    if (st.phase === 'explore' && p.id === st.round_leader_id) out.push('<span class="badge badge--yellow">Активный</span>');
    if (st.phase === 'opening') {
      if (p.id === st.current_speaker_id) out.push('<span class="badge badge--yellow">Выступает</span>');
      else if ((st.round_completed || []).includes(p.id) && !p.expelled) out.push('<span class="badge badge--green">Выступил(а)</span>');
    }
    if (st.phase === 'tie_defense' && st.tie && st.tie.candidate_id === p.id) out.push('<span class="badge badge--yellow">Защищается</span>');
    if (st.phase === 'voting' && st.voting) {
      if (st.voting.current_revealer_id === p.id) out.push('<span class="badge badge--yellow">Открывает бланк</span>');
      else if ((st.voting.submitted || []).includes(p.id)) out.push('<span class="badge badge--green">Бланк заполнен</span>');
      else if ((st.voting.electorate || []).includes(p.id)) out.push('<span class="badge badge--orange">Выбирает</span>');
    }
    if (st.phase === 'finale' && st.finale) {
      const f = st.finale;
      if (['reveal', 'expelled_reveal'].includes(f.stage) && f.current_revealer_id === p.id) out.push('<span class="badge badge--yellow">Раскрывает карты</span>');
      if (f.poll && f.poll.votes && f.poll.votes[p.id]) out.push(`<span class="badge ${f.poll.votes[p.id] === 'yes' ? 'badge--green' : 'badge--red'}">${f.poll.votes[p.id] === 'yes' ? 'Полезен' : 'Не полезен'}</span>`);
    }
    if (!p.connected) out.push('<span class="badge">Не в сети</span>');
    return out.join('');
  }

  function renderPublicPlayer(p, st) {
    const opened = p.cards.filter((c) => c.opened);
    const closedCount = p.cards.filter((c) => c.closed).length;
    let cardsHtml;
    if (opened.length) {
      cardsHtml = `<div class="player-cards">${opened.map((c) => cardHTML(c, { compact: true })).join('')}</div>`;
    } else {
      cardsHtml = '<div class="player-cards-empty">Открытых карт пока нет</div>';
    }
    const closedRow = closedCount > 0
      ? `<div class="player-card__closed-row"><span class="mini-back" aria-hidden="true"></span><span>Закрытых карт: <b>${closedCount}</b></span></div>`
      : '';
    const classes = ['player-card'];
    if (p.id === st.me.id) classes.push('player-card--me');
    if (p.expelled) classes.push('player-card--expelled');
    if (st.phase === 'opening' && p.id === st.current_speaker_id) classes.push('player-card--speaker');
    return `<article class="${classes.join(' ')}" data-player="${p.id}">
      <div class="player-card__head">
        <div>
          <div class="player-card__name">${esc(p.name)}</div>
          <div class="player-card__meta">${playerBadges(p, st)}</div>
        </div>
        <span class="badge badge--outline">#${p.seat}</span>
      </div>
      ${cardsHtml}
      ${closedRow}
    </article>`;
  }

  function renderPlayersPanel(st) {
    return `<section class="panel">
      <div class="panel__head">
        <h2 class="panel__title">Игроки за столом</h2>
        <span class="badge">${st.players.length} ${pluralPlayers(st.players.length)} · в сети ${st.online_count}</span>
      </div>
      <div class="players-grid">${st.players.map((p) => renderPublicPlayer(p, st)).join('')}</div>
    </section>`;
  }

  // ------------------------------ стол ------------------------------
  function canExploreNow(st) {
    return st.phase === 'explore' && st.me.id === st.round_leader_id && !st.me.expelled;
  }

  function renderBunkerSlots(st, interactive) {
    return st.bunker.map((b) => {
      if (b.opened && b.card) {
        return cardHTML(b.card, { compact: true, stateBadge: 'Открыта', extraClass: 'bunker-open-card' });
      }
      if (interactive) {
        return `<button type="button" class="card-back-wrap" data-action="open-bunker" data-uid="${b.uid}" aria-label="Открыть карту Бункера">${cardBackHTML('БУНКЕР', 'Открыть карту', false, 'card-back--pulse')}</button>`;
      }
      return cardBackHTML('БУНКЕР', 'Закрыта');
    }).join('');
  }

  function renderTablePanel(st) {
    const interactive = canExploreNow(st);
    return `<section class="panel table-panel">
      <div class="panel__head">
        <h2 class="panel__title">Стол</h2>
        <span class="badge">Раунд ${st.round} / ${st.max_rounds}</span>
      </div>
      <div class="stack">
        <div>
          <div class="section-title section-title--yellow">Катастрофа</div>
          <div class="catastrophe-wrap mt-8">${st.catastrophe ? cardHTML(st.catastrophe, { stateBadge: 'Открыта' }) : '<div class="empty-state">Катастрофа ещё не открыта</div>'}</div>
        </div>
        <div>
          <div class="section-title section-title--yellow">Бункер · 5 карт</div>
          <div class="bunker-row mt-8">${renderBunkerSlots(st, interactive)}</div>
          ${interactive ? '<div class="hint mt-8">Ваш ход: нажмите на закрытую карту Бункера, чтобы открыть её.</div>' : ''}
        </div>
      </div>
    </section>`;
  }

  function renderSpecialEventsPanel(st) {
    const events = st.special_events || [];
    if (!events.length) return '';
    return `<section class="panel">
      <div class="panel__head"><h2 class="panel__title">Разыгранные особые условия</h2><span class="badge badge--purple">${events.length}</span></div>
      <div class="special-event-list">
        ${events.slice().reverse().map((e) => `<div class="special-event"><b>${esc(e.player_name)} — «${esc(e.title)}»</b><br>${esc(e.text).replace(/\n/g, '<br>')}</div>`).join('')}
      </div>
    </section>`;
  }

  function renderTally(tally) {
    if (!tally || !tally.length) return '';
    const max = Math.max(...tally.map((t) => t.votes));
    return `<div class="tally-list">${tally.map((t) => {
      const multiple = tally.filter((x) => x.votes === max).length > 1;
      return `<div class="tally-row ${t.votes === max && (tally.length === 1 || multiple) ? 'tally-row--max' : ''}">
        <span class="tally-row__name">${esc(t.target_name)}</span>
        <span class="tally-row__prof">${esc(t.target_profession)}</span>
        <span class="tally-row__votes">${t.votes}</span>
      </div>`;
    }).join('')}</div>`;
  }

  function renderVoteResult(v, compact) {
    if (!v) return '';
    const ballots = (v.ballots || []).map((b) => `<div class="revealed-ballot">
      <b>${esc(b.voter_name)}</b><span class="revealed-ballot__arrow">→</span>
      <span class="revealed-ballot__target">${esc(b.target_name)}</span>
      <span class="revealed-ballot__prof">(${esc(b.target_profession)})</span>
    </div>`).join('');
    return `<div class="stack stack--sm">
      <div class="row row--between">
        <div class="small"><b>Голосование ${v.number}${v.total ? ` из ${v.total}` : ''}</b> · раунд ${v.round}${v.revote ? ' · повторное' : ''}</div>
        <span class="badge badge--red">Изгнан(а): ${esc(v.expelled_name || '—')}</span>
      </div>
      ${compact ? '' : `<div class="revealed-ballots">${ballots || '<span class="muted small">Бланков нет</span>'}</div>`}
      ${compact ? '' : renderTally(v.tally)}
      ${compact ? '' : `<div class="hint">${esc(v.note || '')}</div>`}
    </div>`;
  }

  function renderVoteHistoryPanel(st) {
    const hist = st.vote_history || [];
    if (!hist.length) {
      return `<section class="panel"><div class="panel__head"><h2 class="panel__title">Голосования</h2></div><div class="empty-state">Голосований ещё не было. В первом раунде их не бывает.</div></section>`;
    }
    const last = st.last_vote || hist[hist.length - 1];
    const older = hist.slice(0, -1).reverse();
    return `<section class="panel">
      <div class="panel__head"><h2 class="panel__title">Последнее голосование</h2><span class="badge badge--outline">Раунд ${last.round}</span></div>
      ${renderVoteResult(last, false)}
      ${older.length ? `<details class="mt-12"><summary class="section-title">Предыдущие голосования <span class="summary-arrow">▶</span></summary><div class="stack stack--sm mt-8">${older.map((v) => renderVoteResult(v, true)).join('')}</div></details>` : ''}
    </section>`;
  }

  function renderLogPanel(st) {
    const items = (st.log || []).slice(-80).reverse();
    return `<section class="panel">
      <details>
        <summary class="section-title">Журнал игры <span class="summary-arrow">▶</span></summary>
        <div class="log-list mt-8">
          ${items.map((l) => `<div class="log-item log-item--${esc(l.kind || 'info')}"><span class="log-item__time">${clockTime(l.ts)}</span><span class="log-item__text">${esc(l.text)}</span></div>`).join('') || '<span class="muted small">Пока пусто</span>'}
        </div>
      </details>
    </section>`;
  }

  // ------------------------------ активная зона ------------------------------
  function renderAction(st) {
    switch (st.phase) {
      case 'explore': return renderActionExplore(st);
      case 'opening': return renderActionOpening(st);
      case 'discussion': return renderActionDiscussion(st);
      case 'voting': return renderActionVoting(st);
      case 'tie_defense': return renderActionTie(st);
      case 'finale': return renderActionFinale(st);
      case 'finished': return '';
      default: return '';
    }
  }

  function renderActionExplore(st) {
    const me = st.me;
    const active = st.players.find((p) => p.id === st.round_leader_id);
    if (canExploreNow(st)) {
      return `<section class="action-zone" data-zone="explore">
        <div class="action-zone__kicker">Фаза 1 · Исследование бункера</div>
        <h2 class="action-zone__title">Ваш ход: откройте карту Бункера</h2>
        <p class="action-zone__text">Вы — активный игрок этого раунда. Выберите <b>любую закрытую</b> из пяти карт Бункера: она откроется для всех, и вы прочитаете её вслух. После этого начнётся круг открытия карт, и первым выступите снова вы.</p>
        <div class="action-zone__inline-cards">${renderBunkerSlots(st, true)}</div>
      </section>`;
    }
    return `<section class="action-zone action-zone--calm">
      <div class="action-zone__kicker">Фаза 1 · Исследование бункера</div>
      <h2 class="action-zone__title">Бункер исследует ${esc(active ? active.name : 'активный игрок')}</h2>
      <p class="action-zone__text">${me.expelled ? 'Вы изгнаны и не исследуете бункер. ' : ''}Активный игрок выбирает любую закрытую карту Бункера. Затем начнётся круг открытия карт: каждый неизгнанный откроет по одной своей карте и выступит (30 секунд). В 1-м раунде открывают <b>Профессию</b>.</p>
    </section>`;
  }

  function renderActionOpening(st) {
    const me = st.me;
    const cur = st.players.find((p) => p.id === st.current_speaker_id);
    const openedThisRound = Boolean(st.round_opened[me.id]);
    const profOpened = me.cards.some((c) => c.key === 'profession' && c.opened);
    const requirementMet = openedThisRound || (st.round === 1 && profOpened);
    const alive = st.players.filter((p) => !p.expelled);
    const done = (st.round_completed || []).filter((id) => alive.some((p) => p.id === id));
    const chips = alive.map((p) => {
      let cls = 'status-chip';
      let mark = 'ожидает';
      if (p.id === st.current_speaker_id) { cls += ' status-chip--current'; mark = 'выступает'; }
      else if (done.includes(p.id)) { cls += ' status-chip--done'; mark = 'выступил(а)'; }
      return `<span class="${cls}">${esc(p.name)} · ${mark}</span>`;
    }).join('');

    if (st.current_speaker_id === me.id && !me.expelled) {
      if (requirementMet) {
        return `<section class="action-zone" data-zone="opening">
          <div class="action-zone__kicker">Фаза 2 · Круг открытия карт · Раунд ${st.round}</div>
          <h2 class="action-zone__title">Карта открыта — ваше слово!</h2>
          <p class="action-zone__text">У вас есть время до конца таймера, чтобы объяснить, почему именно вы должны попасть в бункер. Другие игроки могут отвечать на аргументы, не мешая вам. Когда закончите — завершите выступление.</p>
          <div class="action-zone__actions">
            <button type="button" class="btn btn--primary btn--lg" data-action="end-turn">Завершить выступление →</button>
          </div>
          <div class="status-chips mt-12">${chips}</div>
        </section>`;
      }
      const roundOneHint = st.round === 1
        ? 'В 1-м раунде открывается только карта <b>Профессии</b>.'
        : 'Выберите одну закрытую карту персонажа из своей руки.';
      return `<section class="action-zone" data-zone="opening">
        <div class="action-zone__kicker">Фаза 2 · Круг открытия карт · Раунд ${st.round}</div>
        <h2 class="action-zone__title">Ваш ход: откройте карту и выступите</h2>
        <p class="action-zone__text">${roundOneHint} Нажмите <b>«Открыть карту»</b> на выбранной карте в блоке «Ваша рука», затем аргументируйте свою полезность. Лимит — 30 секунд. Если время выйдет, карта откроется автоматически.</p>
        <div class="status-chips mt-12">${chips}</div>
      </section>`;
    }
    if (me.expelled) {
      return `<section class="action-zone action-zone--calm">
        <div class="action-zone__kicker">Фаза 2 · Круг открытия карт · Раунд ${st.round}</div>
        <h2 class="action-zone__title">Выступает ${esc(cur ? cur.name : 'следующий игрок')}</h2>
        <p class="action-zone__text">Вы изгнаны и не открываете карты до финала. Слушайте выступления: аргументы соперников помогут вам на голосовании.</p>
        <div class="status-chips mt-12">${chips}</div>
      </section>`;
    }
    return `<section class="action-zone action-zone--calm">
      <div class="action-zone__kicker">Фаза 2 · Круг открытия карт · Раунд ${st.round}</div>
      <h2 class="action-zone__title">Сейчас выступает ${esc(cur ? cur.name : '…')}</h2>
      <p class="action-zone__text">${cur ? esc(cur.name) + ' открывает карту и рассказывает, чем полезен бункеру.' : ''} Лимит — 30 секунд. Когда очередь дойдёт до вас, выберите карту в своей руке.</p>
      <div class="status-chips mt-12">${chips}</div>
    </section>`;
  }

  function renderActionDiscussion(st) {
    const me = st.me;
    const vDone = st.votes_done_in_round;
    const vTotal = st.votes_in_round;
    const alive = st.players.filter((p) => !p.expelled);
    const lastExp = st.players.find((p) => p.id === st.last_expelled_id);
    let roleText;
    if (me.expelled) {
      if (st.last_expelled_id === me.id) {
        roleText = 'Вы — <b>последний изгнанный</b>: вы голосуете от лица всех изгнанных и принимаете окончательное решение самостоятельно.';
      } else {
        roleText = `Вы изгнаны и не голосуете. От лица всех изгнанных голосует последний изгнанный — <b>${esc(lastExp ? lastExp.name : '—')}</b>.`;
      }
    } else {
      roleText = 'Вы неизгнанный игрок и будете голосовать тайно.';
    }
    return `<section class="action-zone action-zone--calm" data-zone="discussion">
      <div class="action-zone__kicker">Фаза 3 · Общее обсуждение · Голосование ${vDone + 1} из ${vTotal}</div>
      <h2 class="action-zone__title">Обсуждение кандидатов на изгнание</h2>
      <p class="action-zone__text">Все игроки, включая изгнанных, обсуждают, кто должен покинуть бункер. Предлагайте кандидатов и аргументируйте. Лимит — <b>1 минута</b>; ведущий может продлить время. Когда время выйдет (или ведущий начнёт голосование), откроются тайные бланки.</p>
      <div class="callout callout--yellow mt-12">${roleText}</div>
      <div class="status-chips mt-12">
        ${alive.map((p) => `<span class="status-chip status-chip--done">${esc(p.name)} · голосует</span>`).join('')}
        ${lastExp ? `<span class="status-chip status-chip--wait">${esc(lastExp.name)} · голосует как последний изгнанный</span>` : ''}
      </div>
    </section>`;
  }

  function renderBallotCollect(st) {
    const me = st.me;
    const v = st.voting;
    const candidates = v.candidates || [];
    const valid = selectedVoteSeq === v.seq && candidates.some((c) => c.id === selectedVote);
    const chosen = valid ? selectedVote : (me.my_ballot || null);
    selectedVote = chosen;
    selectedVoteSeq = v.seq;

    const submittedChips = (v.electorate || []).map((id) => {
      const p = st.players.find((x) => x.id === id);
      const done = (v.submitted || []).includes(id);
      const isLastExp = id === st.last_expelled_id && p && p.expelled;
      return `<span class="status-chip ${done ? 'status-chip--done' : 'status-chip--wait'}">${esc(p ? p.name : id)}${isLastExp ? ' · последний изгнанный' : ''} ${done ? '✓' : '…'}</span>`;
    }).join('');

    let ballotArea;
    if (me.can_vote) {
      const options = candidates.map((c) => `
        <label class="ballot-option ${chosen === c.id ? 'is-selected' : ''}" data-ballot-option="${c.id}">
          <input type="radio" name="vote-target" value="${c.id}" data-vote-option ${chosen === c.id ? 'checked' : ''}>
          <span class="ballot-option__radio" aria-hidden="true"></span>
          <span class="ballot-option__text">
            <span class="ballot-option__name">${esc(c.name)}</span>
            <span class="ballot-option__prof">Профессия: ${esc(c.profession)}</span>
          </span>
        </label>`).join('');
      const myChoice = me.my_ballot ? candidates.find((c) => c.id === me.my_ballot) : null;
      ballotArea = `<div class="vote-box">
        <div class="hint">Выберите кандидата на изгнание. В бланке указываются имя и профессия. Ваш выбор увидят только после вскрытия бланков.</div>
        <div class="ballot-options">${options}</div>
        ${myChoice ? `<div class="callout callout--green">Ваш бланк заполнен: <b>${esc(myChoice.name)} — ${esc(myChoice.profession)}</b>. До вскрытия его можно изменить.</div>` : ''}
        <div class="action-zone__actions">
          <button type="button" class="btn btn--primary btn--lg" data-action="submit-vote" ${chosen ? '' : 'disabled'}>${me.my_ballot ? 'Изменить бланк' : 'Заполнить бланк'}</button>
        </div>
      </div>`;
    } else {
      let why;
      if (me.expelled) {
        const lastExp = st.players.find((p) => p.id === st.last_expelled_id);
        why = `Вы изгнаны и не голосуете. От лица всех изгнанных голосует последний изгнанный — <b>${esc(lastExp ? lastExp.name : '—')}</b>.`;
      } else {
        why = 'Вы не входите в число голосующих.';
      }
      ballotArea = `<div class="callout">${why}</div>`;
    }

    return `<div class="vote-head">
        <span class="badge badge--yellow">${v.revote ? 'Повторное голосование' : 'Тайное голосование'}</span>
        <span class="badge">Раунд ${v.round}</span>
        <span class="badge badge--outline">Бланки: ${(v.submitted || []).length} / ${(v.electorate || []).length}</span>
      </div>
      ${ballotArea}
      <div>
        <div class="section-title">Кто уже заполнил бланк</div>
        <div class="status-chips mt-8">${submittedChips}</div>
      </div>`;
  }

  function renderRevealedVotesList(v) {
    const revealed = v.revealed || [];
    if (!revealed.length) return '<div class="hint">Пока никто не открыл бланк.</div>';
    return `<div class="revealed-ballots">${revealed.map((b) => `<div class="revealed-ballot">
      <b>${esc(b.voter_name)}</b><span class="revealed-ballot__arrow">→</span>
      <span class="revealed-ballot__target">${esc(b.target_name)}</span>
      <span class="revealed-ballot__prof">(${esc(b.target_profession || 'Профессия не раскрыта')})</span>
    </div>`).join('')}</div>`;
  }

  function renderActionVoting(st) {
    const v = st.voting;
    const me = st.me;
    const cur = st.players.find((p) => p.id === v.current_revealer_id);
    if (v.phase === 'collect') {
      return `<section class="action-zone" data-zone="voting">
        <div class="action-zone__kicker">Фаза 3 · Голосование ${v.number} из ${v.total}${v.revote ? ' · повторное' : ''}</div>
        <h2 class="action-zone__title">${v.revote ? 'Повторное голосование' : 'Кто покинет бункер?'}</h2>
        <p class="action-zone__text">${v.revote
          ? 'Выбирайте только из кандидатов, набравших одинаковое наибольшее число голосов. Голосуют неизгнанные и последний изгнанный.'
          : 'Все неизгнанные игроки и один последний изгнанный одновременно тайно заполняют бланки. Когда все будут готовы, бланки начнут поочерёдно вскрывать.'}</p>
        <div class="mt-12">${renderBallotCollect(st)}</div>
      </section>`;
    }
    const currentBlock = v.current_revealer_id === me.id
      ? `<div class="callout callout--yellow"><b>Ваша очередь открывать бланк.</b> Покажите свой выбор и прокомментируйте решение. Нажмите кнопку, когда будете готовы.</div>
         <div class="action-zone__actions"><button type="button" class="btn btn--primary btn--lg" data-action="reveal-vote">Показать мой бланк →</button></div>`
      : `<div class="callout">Сейчас свой бланк открывает <b>${esc(cur ? cur.name : 'следующий игрок')}</b>. Все проголосовавшие должны озвучить решение, даже если итог уже ясен.</div>`;
    const chips = (v.reveal_order || []).map((id) => {
      const p = st.players.find((x) => x.id === id);
      const isCur = id === v.current_revealer_id;
      const done = (v.revealed || []).some((b) => b.voter_id === id);
      const cls = isCur ? 'status-chip status-chip--current' : done ? 'status-chip status-chip--done' : 'status-chip';
      return `<span class="${cls}">${esc(p ? p.name : id)}${isCur ? ' · открывает' : done ? ' ✓' : ''}</span>`;
    }).join('');
    return `<section class="action-zone" data-zone="voting">
      <div class="action-zone__kicker">Фаза 3 · Вскрытие бланков · ${Math.min(v.reveal_index + 1, (v.reveal_order || []).length)} из ${(v.reveal_order || []).length}</div>
      <h2 class="action-zone__title">Вскрытие бланков</h2>
      <p class="action-zone__text">Бланки вскрываются поочерёдно. После последнего бланка ведущий объявит итог; при ничьей кандидаты получат по 30 секунд на защиту и пройдёт повторное голосование.</p>
      <div class="stack mt-12">${currentBlock}</div>
      <div class="status-chips mt-12">${chips}</div>
      <hr class="hr">
      <div class="section-title">Уже вскрытые бланки</div>
      <div class="mt-8">${renderRevealedVotesList(v)}</div>
    </section>`;
  }

  function renderActionTie(st) {
    const tie = st.tie;
    const me = st.me;
    const cur = st.players.find((p) => p.id === tie.candidate_id);
    const isMe = tie.candidate_id === me.id;
    const chips = (tie.candidates || []).map((c, i) => {
      const cls = i === tie.index ? 'status-chip status-chip--current' : i < tie.index ? 'status-chip status-chip--done' : 'status-chip';
      return `<span class="${cls}">${esc(c.name)} · ${esc(c.profession)}${i === tie.index ? ' · защищается' : i < tie.index ? ' ✓' : ''}</span>`;
    }).join('');
    return `<section class="action-zone action-zone--red" data-zone="tie_defense">
      <div class="action-zone__kicker">Ничья · Защита кандидатов · ${tie.index + 1} из ${(tie.candidates || []).length}</div>
      <h2 class="action-zone__title">${isMe ? 'Ваша защита!' : `Защищается ${esc(cur ? cur.name : 'кандидат')}`}</h2>
      <p class="action-zone__text">${isMe
        ? 'У вас 30 секунд, чтобы объяснить, почему вы должны остаться, и ответить на аргументы. Затем защищается следующий кандидат, после чего пройдёт повторное голосование только среди кандидатов, набравших равное число голосов.'
        : 'Кандидаты, набравшие одинаковое наибольшее число голосов, поочерёдно получают по 30 секунд на защиту. После этого — повторное голосование только среди них.'}</p>
      ${isMe ? '<div class="action-zone__actions"><button type="button" class="btn btn--primary btn--lg" data-action="end-defense">Закончить защиту →</button></div>' : ''}
      <div class="status-chips mt-12">${chips}</div>
    </section>`;
  }

  // ------------------------------ финал ------------------------------
  function renderRevealOrderChips(st, f) {
    const cur = f.current_revealer_id;
    const order = f.reveal_order || [];
    return order.map((id, idx) => {
      const p = st.players.find((x) => x.id === id);
      const isCur = id === cur;
      const done = idx < (f.reveal_index || 0);
      const cls = isCur ? 'status-chip status-chip--current' : done ? 'status-chip status-chip--done' : 'status-chip';
      return `<span class="${cls}">${esc(p ? p.name : id)}${isCur ? ' · раскрывает' : done ? ' ✓' : ''}</span>`;
    }).join('');
  }

  function renderActionFinale(st) {
    const f = st.finale;
    const me = st.me;
    if (!f) return '';
    const stage = f.stage;

    if (stage === 'reveal' || stage === 'expelled_reveal') {
      const cur = st.players.find((p) => p.id === f.current_revealer_id);
      const isMe = f.current_revealer_id === me.id;
      const expelledStage = stage === 'expelled_reveal';
      const title = expelledStage ? 'Судьба изгнанных: раскройте карты' : (f.mode === 'story' ? 'Финал: раскройте оставшиеся карты в бункере' : 'Финал: раскройте оставшиеся карты');
      const description = expelledStage
        ? 'Изгнанные поочерёдно раскрывают все свои карты и рассказывают о себе. Карты Особых условий открывать не нужно. Затем ведущий откроет для них две Угрозы.'
        : (f.mode === 'story'
          ? 'Попавшие в бункер поочерёдно открывают и комментируют оставшиеся карты персонажей. Карты Особых условий открывать не нужно. Затем ведущий откроет одну случайную Угрозу.'
          : 'Попавшие в бункер поочерёдно открывают и комментируют оставшиеся карты персонажей. После них все свои карты раскрывают изгнанные. Карты Особых условий открывать не нужно.');
      return `<section class="action-zone" data-zone="finale">
        <div class="action-zone__kicker">Финал · ${expelledStage ? 'Изгнанные' : 'Попавшие в бункер'}</div>
        <h2 class="action-zone__title">${title}</h2>
        <p class="action-zone__text">${description}</p>
        ${isMe
          ? `<div class="callout callout--yellow mt-12"><b>Ваша очередь.</b> Нажмите кнопку — все ваши оставшиеся карты персонажей откроются для всех.</div>
             <div class="action-zone__actions"><button type="button" class="btn btn--primary btn--lg" data-action="finale-reveal">Раскрыть оставшиеся карты →</button></div>`
          : `<div class="callout mt-12">Сейчас карты раскрывает <b>${esc(cur ? cur.name : 'следующий игрок')}</b>.</div>`}
        <div class="status-chips mt-12">${renderRevealOrderChips(st, f)}</div>
      </section>`;
    }

    if (stage === 'bunker_threat') {
      return `<section class="action-zone action-zone--calm" data-zone="finale">
        <div class="action-zone__kicker">История выживания · Угроза для бункера</div>
        <h2 class="action-zone__title">Ведущий открывает карту Угрозы</h2>
        <p class="action-zone__text">Сейчас ведущий откроет одну случайную карту из колоды Угроз. Затем все игроки, включая изгнанных, решат, какие персонажи и карты Бункера полезны против Катастрофы и этой Угрозы.</p>
        ${(f.threats || []).length ? `<div class="stack mt-12">${f.threats.map((t) => `<div class="mini-card-label">Угроза: <b>${esc(t.title)}</b></div>`).join('')}</div>` : ''}
      </section>`;
    }

    if (stage === 'bunker_poll' || stage === 'expelled_poll') {
      const poll = f.poll;
      if (!poll) {
        return `<section class="action-zone action-zone--calm"><h2 class="action-zone__title">Подводим итоги голосования…</h2></section>`;
      }
      const votes = poll.votes || {};
      const total = st.players.length;
      const yes = Object.values(votes).filter((v) => v === 'yes').length;
      const no = Object.values(votes).filter((v) => v === 'no').length;
      const my = votes[me.id];
      const threshold = Math.ceil(total / 2);
      const pctYes = total ? (yes / total) * 100 : 0;
      const pctNo = total ? (no / total) * 100 : 0;
      const chips = st.players.map((p) => {
        const v = votes[p.id];
        const cls = v === 'yes' ? 'status-chip status-chip--done' : v === 'no' ? 'status-chip' : 'status-chip status-chip--wait';
        const mark = v === 'yes' ? '👍 полезен' : v === 'no' ? '👎 не полезен' : 'ещё не голосовал(а)';
        return `<span class="${cls}">${esc(p.name)}: ${mark}</span>`;
      }).join('');
      return `<section class="action-zone" data-zone="finale_poll">
        <div class="action-zone__kicker">История выживания · Голосование о полезности · ${poll.group === 'bunker' ? 'Бункер' : 'Изгнанные'} · вопрос ${f.poll_resolved_count + 1} из ${f.poll_total}</div>
        <h2 class="action-zone__title">Полезен ли этот персонаж или предмет?</h2>
        <div class="poll-box mt-12">
          <div class="poll-question">${esc(poll.question)}</div>
          <div class="poll-meta">
            <span class="badge badge--purple">${poll.group === 'bunker' ? 'Бункер' : 'Изгнанные'}</span>
            <span class="badge">${esc(poll.against_label)}</span>
          </div>
          <div class="poll-bar"><span class="poll-bar__yes" style="width:${pctYes}%"></span><span class="poll-bar__no" style="width:${pctNo}%"></span></div>
          <div class="poll-counts">
            <span>За: <b>${yes}</b></span><span>Против: <b>${no}</b></span>
            <span>Всего игроков: <b>${total}</b></span><span>Нужно «за»: <b>${threshold}</b></span>
          </div>
          <div class="hint">Голосуют все игроки, включая изгнанных. Полезность подтверждается, если «за» хотя бы половина игроков. Ведущий может завершить опрос досрочно.</div>
          ${my ? `<div class="callout callout--yellow">Ваш голос: <b>${my === 'yes' ? 'Полезен' : 'Не полезен'}</b>. Можно изменить, пока не проголосовали все.</div>` : '<div class="callout">Ваш голос ещё не отдан.</div>'}
          <div class="poll-actions">
            <button type="button" class="btn btn--lg ${my === 'yes' ? 'btn--success' : ''}" data-action="poll-vote" data-value="yes">👍 Полезен</button>
            <button type="button" class="btn btn--lg ${my === 'no' ? 'btn--danger' : ''}" data-action="poll-vote" data-value="no">👎 Не полезен</button>
          </div>
          <div class="status-chips">${chips}</div>
        </div>
      </section>`;
    }

    if (stage === 'bunker_story' || stage === 'expelled_story') {
      const which = stage === 'bunker_story' ? 'bunker' : 'expelled';
      return `<section class="action-zone" data-zone="finale_story">${renderStoryBox(st, which)}</section>`;
    }

    if (stage === 'decision') {
      const survivors = f.mode === 'story'
        ? (f.survivors_preview || [])
        : st.players.filter((p) => !p.expelled).map((p) => p.id);
      const names = survivors.map((id) => {
        const p = st.players.find((x) => x.id === id);
        return p ? p.name : id;
      });
      return `<section class="action-zone action-zone--calm" data-zone="finale_decision">
        <div class="action-zone__kicker">Финал · Ожидание решения ведущего</div>
        <h2 class="action-zone__title">Ведущий объявляет итог игры</h2>
        <p class="action-zone__text">${f.mode === 'story'
          ? 'История выживания завершена. Сейчас ведущий объявит, кто выжил и победил ли кто-нибудь.'
          : 'Все оставшиеся карты раскрыты. Ведущий объявляет итог финала.'}</p>
        <div class="callout callout--yellow mt-12">Выжившие: <b>${names.map(esc).join(', ') || 'никто'}</b>.
          ${st.goal === 'rebirth' ? ' Цель «Возрождение»: нужна разнополая пара, способная продолжить род.' : ' Цель «Спасение»: побеждают все выжившие.'}</div>
      </section>`;
    }
    return '';
  }

  function professionOf(st, pid) {
    const p = st.players.find((x) => x.id === pid);
    if (!p) return 'профессия не раскрыта';
    const prof = p.cards.find((c) => c.key === 'profession' && c.opened);
    return prof ? prof.title : 'профессия не раскрыта';
  }

  function storyEventHTML(ev, st) {
    let text = '';
    const name = ev.player_name || (st.players.find((p) => p.id === ev.player_id) || {}).name || 'Игрок';
    if (ev.kind === 'profession') {
      if (ev.outcome === 'survived') text = `<b>${esc(name)}</b> — карта персонажа: <b>выжил(а)!</b>`;
      else if (ev.outcome === 'sacrificed') text = `<b>${esc(name)}</b> — персонаж устраняет угрозу; карта возвращена в стопку истории.`;
      else text = `<b>${esc(name)}</b> — карта персонажа.`;
    } else if (ev.kind === 'bunker') {
      text = `Карта Бункера «<b>${esc(ev.card.title)}</b>» — может пригодиться.`;
    } else {
      const label = ev.kind === 'catastrophe' ? `Катастрофа «${ev.card.title}»` : `Угроза «${ev.card.title}»`;
      if (ev.outcome === 'pending') text = `<b>${esc(label)}</b> на пути!`;
      else if (ev.outcome === 'eliminated_bunker' || ev.outcome === 'eliminated_character') text = `<b>${esc(label)}</b> — устранена. ${esc(ev.note || '')}`;
      else if (ev.outcome === 'unresolved') text = `<b>${esc(label)}</b> — не устранена. ${esc(ev.note || '')}`;
      else text = esc(label);
    }
    return `<div class="story-event story-event--${esc(ev.outcome || '')}">
      <span class="story-event__num">${String(ev.seq || '').padStart(2, '0')}</span>
      <span class="story-event__main">${text}</span>
    </div>`;
  }

  function renderStoryBox(st, which) {
    const f = st.finale;
    const me = st.me;
    const story = which === 'bunker' ? f.bunker_story : f.expelled_story;
    const label = which === 'bunker' ? 'стопка истории бункера' : 'стопка истории изгнанных';
    if (!story) {
      return `<div class="action-zone__kicker">История выживания</div><h2 class="action-zone__title">Стопка истории ещё не собрана</h2>`;
    }
    const participants = which === 'bunker' ? f.survivor_ids : f.expelled_ids;
    const survivedNames = (story.survived || []).map((id) => (st.players.find((p) => p.id === id) || {}).name || id);
    const diedNames = (story.unrevealed_died || []).map((id) => (st.players.find((p) => p.id === id) || {}).name || id);
    const pending = story.pending;
    let body = '';

    if (pending) {
      const usefulIds = pending.useful_character_ids || [];
      const usefulBunker = pending.useful_bunker_uids || [];
      const declined = pending.declined_character_ids || [];
      const inPlay = story.bunker_in_play || [];
      let resolution = '';
      if (usefulBunker.length) {
        const names = usefulBunker.map((uid) => {
          const item = inPlay.find((b) => b.uid === uid);
          return item ? `«${item.card.title}»` : uid;
        });
        resolution = `<div class="callout callout--yellow"><b>Есть полезные карты Бункера:</b> ${esc(names.join(', '))}. По правилам ведущий выбирает одну из них, чтобы устранить угрозу; карта Бункера будет потрачена.</div>`;
      } else if (usefulIds.length) {
        const isOwner = usefulIds.includes(me.id) && !declined.includes(me.id);
        const chipHtml = usefulIds.map((id) => {
          const p = st.players.find((x) => x.id === id);
          const isDeclined = declined.includes(id);
          const cls = id === me.id ? 'status-chip status-chip--wait' : 'status-chip';
          return `<span class="${cls}">${esc(p ? p.name : id)} (${esc(professionOf(st, id))})${isDeclined ? ' · отказался(лась)' : (pending.useful_bunker_uids || []).length ? '' : ' · решает'}</span>`;
        }).join('');
        resolution = `<div class="hint">Полезные персонажи (уже открытые):</div>
          <div class="status-chips">${chipHtml}</div>`;
        if (isOwner) {
          resolution += `<div class="callout callout--yellow"><b>Ваш персонаж полезен против этой угрозы.</b> Рискнуть и устранить её? Карта профессии вашего персонажа вернётся в стопку истории, а угроза будет устранена. Если никто из владельцев не рискнёт — все ещё неоткрытые персонажи погибнут.</div>
            <div class="poll-actions">
              <button type="button" class="btn btn--success btn--lg" data-action="story-choice" data-sacrifice="1">Рискнуть персонажем и устранить</button>
              <button type="button" class="btn btn--danger btn--lg" data-action="story-choice" data-sacrifice="0">Не рисковать</button>
            </div>`;
        } else if (declined.includes(me.id)) {
          resolution += '<div class="callout">Вы отказались рисковать своим персонажем. Ждём решения остальных владельцев.</div>';
        } else {
          resolution += `<div class="callout">Решение принимают владельцы полезных персонажей. Если кто-то рискнёт персонажем — угроза будет устранена; если откажутся все — все неоткрытые персонажи погибнут.</div>`;
        }
      }
      body = `<div class="story-pending">
        <div class="poll-question">${esc(pending.label)} на пути!</div>
        <div>${cardHTML(pending.card, { compact: true, stateBadge: 'На пути' })}</div>
        ${resolution}
      </div>`;
    } else if (story.finished) {
      body = `<div class="callout ${survivedNames.length ? 'callout--green' : 'callout--red'}"><b>Стопка истории завершена.</b> Выжили: ${esc(survivedNames.join(', ') || 'никто')}. Погибли: ${esc(diedNames.join(', ') || 'никто')}.</div>`;
    } else {
      body = `<div class="callout"><b>Ведущий открывает следующую карту истории.</b> В стопке осталось карт: <b>${story.deck_count}</b>.${story.deck_count ? '' : ' Карт больше нет.'}</div>`;
    }

    const events = story.revealed || [];
    return `<div class="story-box">
      <div class="action-zone__kicker">История выживания · ${label}</div>
      <h2 class="action-zone__title">${pending ? 'Судьба решается' : story.finished ? 'История завершена' : 'Карты истории открываются по одной'}</h2>
      <div class="row">
        <span class="chip">В стопке: <b>${story.deck_count}</b></span>
        <span class="chip">Выжили: <b>${esc(survivedNames.join(', ') || '—')}</b></span>
        ${(story.finished && diedNames.length) ? `<span class="chip chip--red">Погибли: <b>${esc(diedNames.join(', '))}</b></span>` : ''}
        <span class="chip">Участников: <b>${participants.length}</b></span>
      </div>
      ${body}
      <div class="section-title">Хроника стопки истории</div>
      <div class="story-revealed" data-story-scroll>
        ${events.length ? events.map((ev) => storyEventHTML(ev, st)).join('') : '<div class="hint">Карты ещё не открывались.</div>'}
      </div>
    </div>`;
  }

  // ------------------------------ обработчики ------------------------------
  async function doAction(action, el) {
    if (!token) return;
    const body = {};
    let path = '';
    if (action === 'open-bunker') { path = '/api/player/open-bunker'; body.bunker_uid = el.dataset.uid; }
    else if (action === 'open-card') { path = '/api/player/open-card'; body.card_uid = el.dataset.card; }
    else if (action === 'end-turn') { path = '/api/player/end-turn'; }
    else if (action === 'play-special') { path = '/api/player/play-special'; body.card_uid = el.dataset.card; }
    else if (action === 'submit-vote') {
      if (!selectedVote) { toast('Сначала выберите кандидата.', 'error'); return; }
      path = '/api/player/vote'; body.target_id = selectedVote;
    }
    else if (action === 'reveal-vote') { path = '/api/player/reveal-vote'; }
    else if (action === 'end-defense') { path = '/api/player/end-defense'; }
    else if (action === 'finale-reveal') { path = '/api/player/finale/reveal'; }
    else if (action === 'poll-vote') { path = '/api/player/finale/poll-vote'; body.value = el.dataset.value; }
    else if (action === 'story-choice') { path = '/api/player/finale/story-choice'; body.sacrifice = el.dataset.sacrifice === '1'; }
    else if (action === 'leave-lobby') {
      if (!confirm('Выйти из лобби? Вы сможете войти снова, пока игра не началась.')) return;
      el.disabled = true;
      try {
        await api('/api/leave', { method: 'POST', body: { token } });
        clearSession();
        showJoin();
      } catch (err) { toast(err.message, 'error'); el.disabled = false; }
      return;
    } else return;

    const prevHtml = el.innerHTML;
    el.disabled = true;
    try {
      await api(path, { method: 'POST', body, token });
      if (!client || !client.ws || client.ws.readyState !== 1) await refreshState();
    } catch (err) {
      toast(err.message, 'error');
      if (document.body.contains(el)) { el.disabled = false; el.innerHTML = prevHtml; }
      if (/Сессия/.test(err.message)) { clearSession(); showJoin('Сессия не найдена — войдите заново.'); }
      else if (!client || !client.ws || client.ws.readyState !== 1) await refreshState();
    }
  }

  // -------------------------------------------------------------------------
  // Запуск
  // -------------------------------------------------------------------------
  function bindEvents() {
    document.addEventListener('click', (e) => {
      const el = e.target.closest('[data-action]');
      if (!el) return;
      doAction(el.dataset.action, el);
    });

    document.addEventListener('change', (e) => {
      const input = e.target.closest('[data-vote-option]');
      if (!input) return;
      selectedVote = input.value;
      if (state && state.voting) selectedVoteSeq = state.voting.seq;
      document.querySelectorAll('.ballot-option').forEach((label) => {
        const id = label.dataset.ballotOption;
        const selected = id === selectedVote;
        label.classList.toggle('is-selected', selected);
        const radio = label.querySelector('input[type="radio"]');
        if (radio) radio.checked = selected;
      });
      const btn = document.querySelector('[data-action="submit-vote"]');
      if (btn) btn.disabled = !selectedVote;
    });

    $('join-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      if (joining) return;
      const input = $('join-name');
      const errEl = $('join-error');
      const btn = $('join-btn');
      const name = input.value.trim();
      errEl.textContent = '';
      if (!name) {
        errEl.textContent = 'Введите имя — под ним вас увидят другие игроки.';
        input.focus();
        return;
      }
      if (publicLobby && publicLobby.phase !== 'lobby') {
        errEl.textContent = 'Игра уже началась — присоединиться можно только до её старта.';
        return;
      }
      joining = true;
      btn.disabled = true;
      btn.textContent = 'Входим…';
      input.disabled = true;
      try {
        const res = await api('/api/join', { method: 'POST', body: { name } });
        token = res.token;
        storageSet(TOKEN_KEY, token);
        storageSet(NAME_KEY, res.name || name);
        publicLobby = null;
        joining = false;
        stopJoinPoll();
        await initSession();
      } catch (err) {
        joining = false;
        input.disabled = false;
        btn.disabled = false;
        btn.textContent = 'Войти в игру →';
        errEl.textContent = err.message;
      }
    });
  }

  function boot() {
    token = storageGet(TOKEN_KEY);
    bindEvents();
    if (token) {
      initSession();
    } else {
      showJoin();
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
