/* Пульт ведущего «Бункер 3.0». Доступен только на устройстве сервера. */
(function () {
  'use strict';

  const {
    esc, cardHTML, fmtTime, clockTime, api, toast, phaseBadge, goalLabel, modeLabel,
    RealtimeClient, syncClock, setTimer, tickTimers, PHASE_HINTS,
  } = window.Bunker;

  const ROUND_TABLE = {
    4: { votes: [0, 0, 0, 1, 1], expelled: 2, seats: 2 },
    5: { votes: [0, 0, 1, 1, 1], expelled: 3, seats: 2 },
    6: { votes: [0, 0, 1, 1, 1], expelled: 3, seats: 3 },
    7: { votes: [0, 1, 1, 1, 1], expelled: 4, seats: 3 },
    8: { votes: [0, 1, 1, 1, 1], expelled: 4, seats: 4 },
    9: { votes: [0, 1, 1, 1, 2], expelled: 5, seats: 4 },
    10: { votes: [0, 1, 1, 1, 2], expelled: 5, seats: 5 },
    11: { votes: [0, 1, 1, 2, 2], expelled: 6, seats: 5 },
    12: { votes: [0, 1, 1, 2, 2], expelled: 6, seats: 6 },
    13: { votes: [0, 1, 2, 2, 2], expelled: 7, seats: 6 },
    14: { votes: [0, 1, 2, 2, 2], expelled: 7, seats: 7 },
    15: { votes: [0, 2, 2, 2, 2], expelled: 8, seats: 7 },
    16: { votes: [0, 2, 2, 2, 2], expelled: 8, seats: 8 },
  };

  let state = null;
  let info = null;
  let client = null;
  let connStatus = 'connecting';
  const ui = {
    castSeq: null,
    cast: {},
    pairPresent: null,
    finaleNote: '',
    lanUrl: '',
  };

  const $ = (id) => document.getElementById(id);

  function wsOpen() {
    return Boolean(client && client.ws && client.ws.readyState === 1);
  }

  function setConn(status) {
    connStatus = status;
    const dot = $('admin-conn-dot');
    const txt = $('admin-conn-text');
    if (dot) {
      dot.classList.toggle('dot--online', status === 'online' || status === 'connecting');
      dot.classList.toggle('dot--offline', status === 'offline');
    }
    if (txt) txt.textContent = status === 'online' ? 'В сети' : status === 'connecting' ? 'Подключение…' : 'Нет связи — переподключение…';
  }

  async function refreshState() {
    try {
      const st = await api('/api/admin/state');
      handleState(st);
    } catch (err) {
      // Тихо: при отсутствии связи WS сам переподключится.
    }
  }

  function handleState(st) {
    if (!st) return;
    state = st;
    if (st.voting && st.voting.seq !== ui.castSeq) {
      ui.castSeq = st.voting.seq;
      ui.cast = {};
    }
    syncClock(st);
    setTimer(st.timer);
    render();
    tickTimers();
    setConn(connStatus);
  }

  function updateLanBox() {
    if (!info) return;
    const urls = info.player_urls || [];
    ui.lanUrl = urls[0] || '';
    const el = $('lan-url');
    if (el) el.textContent = urls[0] || `http://<IP-сервера>:${info.port}/`;
    const btn = $('copy-lan-btn');
    if (btn) btn.disabled = !urls[0];
  }

  function render() {
    if (!state) return;
    const top = $('top-status');
    if (top) {
      top.innerHTML = `<span class="chip">Раунд <b>${state.phase === 'lobby' ? 0 : state.round}</b> / ${state.max_rounds}</span>
        ${phaseBadge(state.phase)}
        <span class="chip">Игроков: <b>${state.joined_count}</b> · в сети <b>${state.online_count}</b></span>`;
    }
    const root = $('admin-root');
    const y = window.scrollY;
    root.innerHTML = state.phase === 'lobby' ? renderLobby(state) : renderGameAdmin(state);
    window.scrollTo(0, y);
    document.querySelectorAll('[data-story-scroll]').forEach((el) => { el.scrollTop = el.scrollHeight; });
  }

  // =========================================================================
  // Лобби
  // =========================================================================
  function renderLobby(st) {
    const n = st.joined_count;
    const canStart = n >= st.min_players && n <= st.max_players;
    const effGoal = st.goal_setting === 'auto'
      ? (n <= 7 ? 'salvation' : 'rebirth')
      : st.goal_setting;
    const roster = (st.players || []).map((p, idx) => `
      <div class="roster-row ${st.start_player_id === p.id ? 'roster-row--you' : ''}">
        <span class="roster-row__seat">${idx + 1}</span>
        <span class="dot ${p.connected ? 'dot--online' : 'dot--offline'}" title="${p.connected ? 'В сети' : 'Не в сети'}"></span>
        <div class="grow">
          <div class="roster-row__name">${esc(p.name)} ${st.start_player_id === p.id ? '<span class="badge badge--yellow">Первый активный</span>' : ''}</div>
          <div class="tiny muted">Присоединился в ${clockTime(p.joined_at)} · ${p.connected ? 'на связи' : 'не в сети'}</div>
        </div>
        <button type="button" class="btn btn--xs btn--danger" data-action="kick" data-player="${p.id}">Исключить</button>
      </div>`).join('');

    const urls = (info && info.player_urls) || [];
    return `<div class="admin-lobby-grid">
      <div class="stack">
        <section class="panel panel--yellow">
          <div class="panel__head">
            <h2 class="panel__title">Запуск игры</h2>
            <span class="badge ${canStart ? 'badge--green' : 'badge--yellow'}">${n} / ${st.max_players} игроков</span>
          </div>
          <div class="stack">
            <div class="callout">
              <b>Игроками считаются только те, кто сделал запрос на вход</b> (ввёл имя и нажал «Войти»).
              Открытая страница, ведущий и просмотр не считаются участием. Присоединиться можно только до старта.
            </div>
            <div class="admin-form-grid">
              <div>
                <label class="field-label" for="set-mode">Режим игры</label>
                <select class="select" id="set-mode" data-setting="mode">
                  <option value="basic" ${st.mode === 'basic' ? 'selected' : ''}>Базовый режим (краткий финал)</option>
                  <option value="story" ${st.mode === 'story' ? 'selected' : ''}>История выживания (развёрнутый финал)</option>
                </select>
                <div class="hint mt-8">${st.mode === 'basic'
                  ? 'Игроки открывают оставшиеся карты, ведущий объявляет победителей. Угрозы не используются.'
                  : 'После 5 раундов: Угроза, голосование о полезности, стопки истории для бункера и изгнанных.'}</div>
              </div>
              <div>
                <label class="field-label" for="set-goal">Цель игры</label>
                <select class="select" id="set-goal" data-setting="goal_setting">
                  <option value="auto" ${st.goal_setting === 'auto' ? 'selected' : ''}>Авто: Спасение (до 7) / Возрождение (8+)</option>
                  <option value="salvation" ${st.goal_setting === 'salvation' ? 'selected' : ''}>Спасение — победить должен каждый попавший в бункер</option>
                  <option value="rebirth" ${st.goal_setting === 'rebirth' ? 'selected' : ''}>Возрождение — нужна разнополая пара, способная продолжить род</option>
                </select>
                <div class="hint mt-8">Сейчас будет выбрана цель: <b>${esc(goalLabel(effGoal))}</b>.${(n > 7 && effGoal === 'salvation') || (n <= 7 && effGoal === 'rebirth') ? ' Правила рекомендуют для вашего числа игроков другую цель.' : ''}</div>
              </div>
              <div>
                <label class="field-label" for="set-start">Первый активный игрок (начинает 1-й раунд)</label>
                <select class="select" id="set-start" data-setting="start_player">
                  <option value="" ${!st.start_player_id ? 'selected' : ''}>Первый присоединившийся</option>
                  ${(st.players || []).map((p, i) => `<option value="${p.id}" ${st.start_player_id === p.id ? 'selected' : ''}>${i + 1}. ${esc(p.name)}</option>`).join('')}
                </select>
                <div class="hint mt-8">По правилам первый активный — тот, кто раздавал карты; в онлайн-игре карты раздаёт сервер, поэтому первого активного выбирает ведущий (по умолчанию — первый вошедший).</div>
              </div>
            </div>
            <div class="row">
              <button type="button" class="btn btn--primary btn--lg" data-action="start" ${canStart ? '' : 'disabled'}>▶ Начать игру${canStart ? '' : ` (нужно ещё ${Math.max(0, st.min_players - n)})`}</button>
              <button type="button" class="btn btn--ghost" data-action="reset-keep">Сбросить лобби</button>
              <button type="button" class="btn btn--ghost" data-action="reset-remove">Удалить всех игроков</button>
            </div>
            ${!canStart ? `<div class="callout callout--red">Для старта нужно минимум <b>${st.min_players}</b> игрока: таблица раундов рассчитана на 4–16 человек. Сейчас в лобби <b>${n}</b>.</div>` : ''}
            <div class="hint">При старте сервер раздаст каждому по 1 карте из колод Профессия, Биология, Здоровье, Хобби, Багаж, Факты и 1 карту Особого условия, откроет случайную Катастрофу и выложит 5 закрытых карт Бункера.</div>
          </div>
        </section>

        <section class="panel">
          <div class="panel__head"><h2 class="panel__title">Подключение игроков по локальной сети</h2></div>
          <div class="stack">
            <p class="hint">Сервер слушает все интерфейсы (<code>0.0.0.0</code>). Игроки в той же Wi-Fi/локальной сети открывают ссылку на телефоне или компьютере:</p>
            ${urls.length
              ? urls.map((u) => `<div class="lan-row"><code>${esc(u)}</code><button type="button" class="btn btn--sm" data-action="copy-text" data-text="${esc(u)}">Копировать</button></div>`).join('')
              : `<div class="callout callout--red">Не удалось автоматически определить IP в локальной сети. Узнайте IP компьютера с сервером и откройте у игроков <code>http://&lt;IP&gt;:${info ? info.port : 8000}/</code>.</div>`}
            <div class="hint">Панель ведущего работает только на этом устройстве: <code>${esc(info ? info.admin_url : 'http://127.0.0.1:8000/admin')}</code>. Если у компьютера несколько сетевых интерфейсов, выберите адрес вашей локальной сети.</div>
          </div>
        </section>

        <section class="panel">
          <div class="panel__head"><h2 class="panel__title">Колоды карт</h2><span class="badge badge--outline">Бункер 3.0 · 311 карт</span></div>
          <div class="deck-counts">
            ${Object.entries(st.admin.deck_counts).map(([key, count]) => `<span class="deck-count">${esc(categoryLabelByKey(key))} <b>${count}</b></span>`).join('')}
          </div>
          <div class="hint mt-8">Колода «Профессии» содержит 50 уникальных карт (дублирующая страница PDF учтена один раз), остальные колоды — по составу правил.</div>
        </section>
      </div>

      <div class="stack">
        <section class="panel">
          <div class="panel__head">
            <h2 class="panel__title">Присоединившиеся игроки</h2>
            <span class="badge ${n >= st.min_players ? 'badge--green' : 'badge--yellow'}">${n} / ${st.max_players}</span>
          </div>
          <div class="player-roster">${roster || '<div class="empty-state">Пока никто не присоединился. Передайте игрокам ссылку из блока «Подключение».</div>'}</div>
          ${n < st.min_players ? `<div class="callout mt-12">До старта не хватает игроков: нужно минимум <b>${st.min_players}</b>, сейчас <b>${n}</b>. Напоминание: для 2–3 игроков правила предлагают вариант с двумя персонажами на игрока — в этой веб-версии используется стандартная таблица 4–16 игроков.</div>` : ''}
        </section>

        <section class="panel">
          <div class="panel__head"><h2 class="panel__title">Таблица раундов</h2><span class="badge badge--outline">Число голосований в раунде</span></div>
          ${renderRuleTable(n)}
        </section>

        <section class="panel">
          <div class="panel__head"><h2 class="panel__title">Порядок партии</h2></div>
          <ol class="join-hero__steps" style="margin:0">
            <li><b>01</b><span>Раздача: 6 карт персонажа + 1 Особое условие, случайная Катастрофа, 5 закрытых карт Бункера.</span></li>
            <li><b>02</b><span>5 раундов: Исследование бункера → Круг открытия карт (30 сек на игрока; в 1-м раунде — Профессия) → голосования по таблице.</span></li>
            <li><b>03</b><span>Перед голосованием — общее обсуждение (1 минута), затем тайные бланки. Голосуют неизгнанные и последний изгнанный.</span></li>
            <li><b>04</b><span>При ничьей — защита кандидатов по 30 секунд и повторное голосование; при повторной ничьей — жребий по картам Профессий.</span></li>
            <li><b>05</b><span>Одна карта персонажа остаётся закрытой до финала. После 5 раундов неизгнанные попадают в бункер.</span></li>
          </ol>
        </section>
      </div>
    </div>`;
  }

  function pluralPlayers(n) {
    const m10 = n % 10, m100 = n % 100;
    if (m10 === 1 && m100 !== 11) return 'игрока';
    if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return 'игрока';
    return 'игроков';
  }

  function categoryLabelByKey(key) {
    return (window.Bunker.CAT_META[key] && window.Bunker.CAT_META[key].label) || key;
  }

  function renderRuleTable(highlightN) {
    const cols = [4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16];
    const cls = (n) => (n === highlightN ? ' class="is-current"' : '');
    return `<div style="overflow-x:auto">
      <table class="rule-table rule-table--full">
        <thead><tr><th>Игроков</th>${cols.map((n) => `<th${cls(n)}>${n}</th>`).join('')}</tr></thead>
        <tbody>
          ${[0, 1, 2, 3, 4].map((i) => `<tr><td>Раунд ${i + 1}</td>${cols.map((n) => `<td${cls(n)}>${ROUND_TABLE[n].votes[i] ? `<b>${ROUND_TABLE[n].votes[i]}</b>` : '—'}</td>`).join('')}</tr>`).join('')}
          <tr><td>Изгнанных</td>${cols.map((n) => `<td${cls(n)}><b>${ROUND_TABLE[n].expelled}</b></td>`).join('')}</tr>
          <tr><td>Мест в бункере</td>${cols.map((n) => `<td${cls(n)}><b>${ROUND_TABLE[n].seats}</b></td>`).join('')}</tr>
        </tbody>
      </table>
    </div>`;
  }

  // =========================================================================
  // Активная игра
  // =========================================================================
  function pName(st, id) {
    const p = st.players.find((x) => x.id === id);
    return p ? p.name : '—';
  }

  function profTitle(st, id) {
    const p = st.players.find((x) => x.id === id);
    if (!p) return 'профессия не раскрыта';
    const c = p.cards.find((x) => x.key === 'profession' && x.opened);
    return c ? c.title : 'не раскрыта';
  }

  function renderGameAdmin(st) {
    return `<div class="admin-grid">
      <div class="admin-col">
        ${renderFlowPanel(st)}
        ${renderVotingAdmin(st)}
        ${renderFinaleAdmin(st)}
        ${renderPlayersAdmin(st)}
      </div>
      <div class="admin-col">
        ${renderSpecialEventsAdmin(st)}
        ${renderTableAdmin(st)}
        ${renderVoteHistoryAdmin(st)}
        ${renderLogAdmin(st)}
      </div>
    </div>`;
  }

  function adminBadges(p, st) {
    const out = [];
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

  function renderFlowPanel(st) {
    const leader = st.players.find((p) => p.id === st.round_leader_id);
    const cur = st.players.find((p) => p.id === st.current_speaker_id);
    const expelledCount = st.players.filter((p) => p.expelled).length;
    const aliveCount = st.players.length - expelledCount;
    const table = st.table;
    const counts = st.admin.deck_counts;
    let phaseAction = '';
    if (st.phase === 'explore') {
      phaseAction = `<div class="row">
          <button type="button" class="btn btn--primary" data-action="skip-explore">Начать круг открытия карт (пропустить исследование)</button>
        </div>
        <div class="hint">Сейчас активный игрок <b>${esc(leader ? leader.name : '—')}</b> открывает любую закрытую карту Бункера. Это можно сделать его кнопкой в интерфейсе игрока или открыть карту за него в блоке «Стол» справа — тогда сразу начнётся круг открытия.</div>`;
    } else if (st.phase === 'opening') {
      phaseAction = `<div class="row">
          <button type="button" class="btn btn--primary" data-action="finish-turn">Завершить ход${cur ? ` (${esc(cur.name)})` : ''} и передать слово</button>
        </div>
        <div class="hint">${st.round === 1
          ? 'Идёт 1-й раунд: все открывают карту Профессии.'
          : 'Игроки по очереди открывают по одной карте персонажа и выступают.'} Если игрок ещё не открыл карту, при завершении хода нужная карта откроется автоматически: в 1-м раунде — Профессия, в остальных — случайная закрытая карта персонажа.</div>`;
    } else if (st.phase === 'discussion') {
      phaseAction = `<div class="row">
          <button type="button" class="btn btn--primary" data-action="start-vote">Начать голосование досрочно</button>
        </div>
        <div class="hint">Идёт общее обсуждение (1 минута). Когда таймер истечёт, голосование начнётся автоматически. Голосуют все неизгнанные и последний изгнанный${st.last_expelled_id ? ` (<b>${esc(pName(st, st.last_expelled_id))}</b>)` : ''}.</div>`;
    } else if (st.phase === 'voting' || st.phase === 'tie_defense') {
      phaseAction = '<div class="hint">Панель голосования и защиты кандидатов находится ниже.</div>';
    } else if (st.phase === 'finale') {
      phaseAction = '<div class="hint">Управление финалом находится в блоке «Финал» ниже.</div>';
    } else if (st.phase === 'finished') {
      phaseAction = `<div class="callout ${st.result && st.result.outcome === 'win' ? 'callout--green' : 'callout--red'}">
          <b>Игра завершена.</b> ${st.result ? (st.result.outcome === 'win' ? `Победители: ${esc((st.result.winner_names || []).join(', '))}` : 'Победителей нет.') : ''}
        </div>`;
    }

    const timerHtml = st.timer
      ? `<div class="admin-timer-row">
          <div class="admin-timer-box" data-timer-box>
            <div>
              <span class="timer-panel__kicker">Таймер · ${esc(st.timer.label)}</span>
              <div class="timer-progress" style="width:220px;margin-top:5px"><span class="timer-progress__fill" data-timer-bar></span></div>
            </div>
            <div class="timer-value" data-timer-value>${fmtTime(st.timer.remaining_ms)}</div>
          </div>
          <div class="row">
            <button type="button" class="btn btn--sm" data-action="timer-extend" data-seconds="15">+15 сек</button>
            <button type="button" class="btn btn--sm btn--primary" data-action="timer-extend" data-seconds="30">+30 сек</button>
            <button type="button" class="btn btn--sm" data-action="timer-extend" data-seconds="60">+60 сек</button>
            <button type="button" class="btn btn--sm" data-action="timer-extend" data-seconds="300">+5 мин</button>
            ${st.timer.paused
              ? '<button type="button" class="btn btn--sm btn--success" data-action="timer-resume">▶ Продолжить</button>'
              : '<button type="button" class="btn btn--sm" data-action="timer-pause">⏸ Пауза</button>'}
          </div>
        </div>`
      : '<div class="hint">Активного таймера сейчас нет. Таймеры запускаются автоматически: выступление — 30 сек, общее обсуждение — 1 мин, защита кандидата — 30 сек. Ведущий может продлить время или поставить таймер на паузу.</div>';

    return `<section class="panel flow-panel">
      <div class="panel__head">
        <h2 class="panel__title">Ход игры</h2>
        <div class="row">
          <span class="badge badge--outline">${esc(modeLabel(st.mode))}</span>
          ${st.goal ? `<span class="badge badge--yellow">Цель: ${esc(goalLabel(st.goal))}</span>` : ''}
        </div>
      </div>
      <div class="flow-status-grid">
        <div class="stat-tile stat-tile--yellow"><span class="stat-tile__label">Раунд</span><span class="stat-tile__value">${st.round} / ${st.max_rounds}</span></div>
        <div class="stat-tile"><span class="stat-tile__label">Фаза</span><span class="stat-tile__value">${esc(PHASE_HINTS[st.phase] || st.phase)}</span></div>
        <div class="stat-tile"><span class="stat-tile__label">Активный игрок раунда</span><span class="stat-tile__value">${esc(leader ? leader.name : '—')}</span></div>
        <div class="stat-tile"><span class="stat-tile__label">${st.phase === 'opening' ? 'Выступает' : st.phase === 'voting' ? 'Голосование' : st.phase === 'tie_defense' ? 'Защищается' : st.phase === 'finale' ? 'Финал' : 'Фокус'}</span><span class="stat-tile__value">${st.phase === 'opening' ? esc(cur ? cur.name : '—') : st.phase === 'voting' && st.voting ? `${st.voting.number} из ${st.voting.total}${st.voting.phase === 'reveal' ? ' · вскрытие' : ''}` : st.phase === 'tie_defense' && st.tie ? esc(pName(st, st.tie.candidate_id)) : st.phase === 'finale' && st.finale ? (st.finale.stage === 'bunker_story' || st.finale.stage === 'expelled_story' ? 'Стопка истории' : st.finale.stage === 'bunker_poll' || st.finale.stage === 'expelled_poll' ? 'Опрос о полезности' : st.finale.stage === 'decision' ? 'Объявление итога' : st.finale.stage === 'reveal' || st.finale.stage === 'expelled_reveal' ? 'Раскрытие карт' : st.finale.stage === 'bunker_threat' ? 'Угроза' : st.finale.stage) : '—'}</span></div>
        <div class="stat-tile"><span class="stat-tile__label">Голосований в раунде</span><span class="stat-tile__value">${st.votes_done_in_round} / ${st.votes_in_round}${table ? ` <span class="muted tiny">(по таблице: ${table.votes.map((v, i) => v).join('·') || '0'})</span>` : ''}</span></div>
        <div class="stat-tile ${table && expelledCount > table.expelled ? 'stat-tile--red' : ''}"><span class="stat-tile__label">Изгнано / мест в бункере</span><span class="stat-tile__value">${expelledCount}${table ? ` / ${table.expelled}` : ''} · ${aliveCount} неизгнанных · мест: ${table ? table.seats : '—'}</span></div>
        <div class="stat-tile"><span class="stat-tile__label">Игроки</span><span class="stat-tile__value">${st.joined_count} всего · ${st.online_count} в сети</span></div>
        <div class="stat-tile"><span class="stat-tile__label">Колоды (осталось)</span><span class="stat-tile__value tiny">Проф. ${counts.profession} · Факты ${counts.fact} · Особ. ${counts.special}</span></div>
      </div>
      <div class="stack mt-12">
        ${timerHtml}
        ${phaseAction}
        <div class="row row--between" style="border-top:1px solid var(--line);padding-top:10px">
          <span class="hint">Сброс игры вернёт лобби. «С сохранением игроков» — те же участники смогут войти в новую партию; «полный сброс» — все должны войти заново.</span>
          <div class="row">
            <button type="button" class="btn btn--sm btn--ghost" data-action="reset-keep">Сбросить игру (сохранить игроков)</button>
            <button type="button" class="btn btn--sm btn--danger" data-action="reset-remove">Полный сброс (удалить игроков)</button>
          </div>
        </div>
      </div>
    </section>`;
  }

  // ------------------------------ голосование ------------------------------
  function revealedListHTML(list) {
    if (!list || !list.length) return '<div class="hint">Пока никто не открыл бланк.</div>';
    return `<div class="revealed-ballots">${list.map((b) => `<div class="revealed-ballot">
      <b>${esc(b.voter_name)}</b><span class="revealed-ballot__arrow">→</span>
      <span class="revealed-ballot__target">${esc(b.target_name)}</span>
      <span class="revealed-ballot__prof">(${esc(b.target_profession || '—')})</span>
    </div>`).join('')}</div>`;
  }

  function tallyHTML(tally) {
    if (!tally || !tally.length) return '';
    const max = Math.max(...tally.map((t) => t.votes));
    const maxCount = tally.filter((t) => t.votes === max).length;
    return `<div class="tally-list">${tally.map((t) => `<div class="tally-row ${t.votes === max ? 'tally-row--max' : ''}">
      <span class="tally-row__name">${esc(t.target_name)}</span>
      <span class="tally-row__prof">${esc(t.target_profession || '')}</span>
      <span class="tally-row__votes">${t.votes}</span>
    </div>`).join('')}</div>${maxCount > 1 ? '<div class="hint">Равное максимальное число голосов.</div>' : ''}`;
  }

  function renderVotingAdmin(st) {
    if (st.phase === 'tie_defense' && st.tie) {
      const tie = st.tie;
      const chips = tie.candidates.map((c, i) => {
        const cls = i === tie.index ? 'status-chip status-chip--current' : i < tie.index ? 'status-chip status-chip--done' : 'status-chip';
        return `<span class="${cls}">${esc(c.name)} · ${esc(c.profession)}${i === tie.index ? ' · защищается' : i < tie.index ? ' ✓' : ''}</span>`;
      }).join('');
      return `<section class="panel panel--danger">
        <div class="panel__head"><h2 class="panel__title">Ничья · Защита кандидатов</h2><span class="badge badge--red">${tie.index + 1} / ${tie.candidates.length}</span></div>
        <div class="stack">
          <div class="callout callout--yellow">Сейчас защищается <b>${esc(pName(st, tie.candidate_id))}</b> — 30 секунд. Кандидаты защищаются по очереди, затем проводится повторное голосование только среди них.</div>
          <div class="status-chips">${chips}</div>
          ${tie.base_result ? `<div><div class="section-title">Итоги первого голосования</div><div class="mt-8">${tallyHTML(tie.base_result.tally)}</div></div>` : ''}
          <div class="row">
            <button type="button" class="btn btn--primary" data-action="end-defense">Завершить защиту и ${tie.index + 1 >= tie.candidates.length ? 'начать повторное голосование' : 'передать слово следующему'}</button>
          </div>
          <div class="hint">Если повторное голосование снова даст ничью, карты Профессий кандидатов перемешиваются и случайная карта определяет изгнанного — это произойдёт автоматически.</div>
        </div>
      </section>`;
    }
    if (st.phase !== 'voting' || !st.voting) return '';
    const v = st.voting;
    const cands = v.candidates || [];
    const rows = (v.electorate || []).map((vid) => {
      const p = st.players.find((x) => x.id === vid);
      const details = v.ballot_details || {};
      const info = details[vid];
      const isLastExp = vid === st.last_expelled_id && p && p.expelled;
      const submitted = (v.submitted || []).includes(vid);
      let control = '';
      if (!submitted && v.phase === 'collect') {
        const selected = ui.cast[vid] || (cands[0] && cands[0].id) || '';
        control = `<div class="vote-admin-row__control">
          <select class="select select--sm" data-cast-select="${vid}" aria-label="Кандидат для бланка ${esc(p ? p.name : vid)}">
            ${cands.map((c) => `<option value="${c.id}" ${selected === c.id ? 'selected' : ''}>${esc(c.name)} — ${esc(c.profession)}</option>`).join('')}
          </select>
          <button type="button" class="btn btn--xs btn--primary" data-action="admin-cast-vote" data-voter="${vid}">Записать бланк</button>
        </div>`;
      }
      return `<div class="vote-admin-row ${submitted ? 'vote-admin-row--done' : ''}">
        <span class="dot ${submitted ? 'dot--online' : 'dot--offline'}"></span>
        <span class="vote-admin-row__who">${esc(p ? p.name : vid)} ${isLastExp ? '<span class="badge badge--orange">последний изгнанный</span>' : ''}</span>
        ${submitted ? `<span class="vote-admin-row__choice">→ ${esc(info ? info.target_name : '?')} <span class="muted">(${esc(info ? info.target_profession : '—')})</span></span>` : '<span class="muted">бланк не заполнен</span>'}
        ${control}
      </div>`;
    }).join('');

    let revealControls = '';
    if (v.phase === 'collect') {
      revealControls = '<div class="callout">Бланки тайные: игроки не видят выбор других. Когда все заполнят бланки, начнётся поочерёдное вскрытие. При необходимости заполните бланк за отсутствующего игрока.</div>';
    } else {
      const cur = v.current_revealer_id;
      revealControls = `<div class="callout callout--yellow">Все бланки заполнены. Сейчас открывает бланк: <b>${esc(cur ? pName(st, cur) : '—')}</b>.</div>
        <div class="row">
          <button type="button" class="btn btn--primary" data-action="reveal-vote" ${cur ? '' : 'disabled'}>Открыть бланк: ${esc(cur ? pName(st, cur) : '—')}</button>
          <button type="button" class="btn" data-action="reveal-all-votes">Открыть все оставшиеся бланки</button>
        </div>
        <div class="hint">По правилам бланки вскрываются поочерёдно, и каждый голосующий комментирует решение. Кнопка «Открыть все» ускоряет процесс, если комментарии уже не нужны.</div>`;
    }

    return `<section class="panel panel--yellow">
      <div class="panel__head">
        <h2 class="panel__title">${v.revote ? 'Повторное голосование' : 'Голосование'} ${v.number} из ${v.total} · Раунд ${v.round}</h2>
        <div class="row">
          <span class="badge ${v.phase === 'collect' ? 'badge--yellow' : 'badge--green'}">${v.phase === 'collect' ? 'Заполнение бланков' : 'Вскрытие бланков'}</span>
          <span class="badge badge--outline">Бланки: ${(v.submitted || []).length} / ${(v.electorate || []).length}</span>
        </div>
      </div>
      <div class="stack">
        <div>
          <div class="section-title">Кандидаты на изгнание${v.revote ? ' (только набравшие равное число голосов)' : ''}</div>
          <div class="status-chips mt-8">${cands.map((c) => `<span class="status-chip">${esc(c.name)} · ${esc(c.profession)}</span>`).join('')}</div>
        </div>
        <div>
          <div class="section-title">Электорат: неизгнанные + последний изгнанный</div>
          <div class="vote-admin-table mt-8">${rows}</div>
        </div>
        ${revealControls}
        <div>
          <div class="section-title">Уже вскрытые бланки</div>
          <div class="mt-8">${revealedListHTML(v.revealed)}</div>
        </div>
        <div class="hint">Админ видит все заполненные бланки (колонка «→ имя»), игроки — только статус заполнения и уже вскрытые бланки.</div>
      </div>
    </section>`;
  }

  // ------------------------------ финал ------------------------------
  function renderFinaleAdmin(st) {
    const f = st.finale;
    if (!f || st.phase !== 'finale') return '';
    const stage = f.stage;

    if (stage === 'reveal' || stage === 'expelled_reveal') {
      const order = f.reveal_order || [];
      const cur = f.current_revealer_id;
      const chips = order.map((id, idx) => {
        const p = st.players.find((x) => x.id === id);
        const hasClosed = p && p.cards.some((c) => !c.is_special && !c.opened && !c.discarded);
        const cls = id === cur ? 'status-chip status-chip--current' : idx < (f.reveal_index || 0) ? 'status-chip status-chip--done' : 'status-chip';
        return `<span class="${cls}">${esc(p ? p.name : id)}${id === cur ? ' · раскрывает' : (!hasClosed ? ' · нечего раскрывать' : idx < (f.reveal_index || 0) ? ' ✓' : '')}</span>`;
      }).join('');
      return `<section class="panel panel--yellow">
        <div class="panel__head">
          <h2 class="panel__title">Финал · ${stage === 'expelled_reveal' ? 'Раскрытие карт изгнанными' : 'Раскрытие оставшихся карт'}</h2>
          <span class="badge badge--outline">${esc(modeLabel(f.mode))}</span>
        </div>
        <div class="stack">
          <div class="hint">${stage === 'expelled_reveal'
            ? 'Изгнанные поочерёдно раскрывают все свои карты (Особые условия не открываются). После этого автоматически откроются 2 Угрозы и начнётся голосование об их полезности.'
            : (f.mode === 'basic'
              ? 'Попавшие в бункер, затем изгнанные поочерёдно раскрывают оставшиеся карты персонажей. Карты Особых условий не открываются.'
              : 'Попавшие в бункер раскрывают оставшиеся карты персонажей. Затем ведущий откроет Угрозу и запустит опросы о полезности.')}</div>
          <div class="status-chips">${chips}</div>
          <div class="row">
            <button type="button" class="btn btn--primary" data-action="finale-reveal" ${cur ? '' : 'disabled'}>Раскрыть карты за ${esc(cur ? pName(st, cur) : '—')}</button>
            <button type="button" class="btn" data-action="finale-reveal-all">${stage === 'expelled_reveal' ? 'Раскрыть карты всех изгнанных сразу' : (f.mode === 'story' ? 'Раскрыть все оставшиеся карты в бункере' : 'Раскрыть все оставшиеся карты сразу')}</button>
          </div>
          ${cur ? `<div class="hint">Сейчас очередь: <b>${esc(pName(st, cur))}</b>. Игрок может нажать кнопку раскрытия у себя сам, либо вы раскроете его карты этой кнопкой.</div>` : ''}
        </div>
      </section>`;
    }

    if (stage === 'bunker_threat') {
      return `<section class="panel panel--yellow">
        <div class="panel__head"><h2 class="panel__title">История выживания · Угроза для бункера</h2></div>
        <div class="stack">
          <div class="hint">Попавшие в бункер раскрыли карты. Откройте 1 случайную карту Угрозы из колоды. Некоторые Особые условия могут добавлять дополнительные Угрозы (кнопка ниже).</div>
          <div class="row">
            <button type="button" class="btn btn--primary" data-action="finale-draw-threat">☠ Открыть случайную Угрозу</button>
            <button type="button" class="btn" data-action="finale-add-threat">+ Дополнительная Угроза (для особого условия)</button>
          </div>
          ${(f.threats || []).length ? `<div class="bunker-manage-grid">${f.threats.map((t) => `<div class="bunker-manage-item">${cardHTML(t, { compact: true, stateBadge: 'Угроза', extraClass: 'card--admin' })}</div>`).join('')}</div>` : ''}
          <div class="hint">После открытия Угрозы автоматически начнутся опросы: для каждого персонажа в бункере и каждой карты Бункера — полезны ли они против Катастрофы и против каждой открытой Угрозы.</div>
        </div>
      </section>`;
    }

    if (stage === 'bunker_poll' || stage === 'expelled_poll') {
      const poll = f.poll;
      if (!poll) {
        return `<section class="panel panel--yellow"><div class="panel__head"><h2 class="panel__title">Финал · Опросы о полезности</h2></div><div class="empty-state">Определяем следующий вопрос…</div></section>`;
      }
      const votes = poll.votes || {};
      const total = st.players.length;
      const yes = Object.values(votes).filter((v) => v === 'yes').length;
      const no = Object.values(votes).filter((v) => v === 'no').length;
      const threshold = Math.ceil(total / 2);
      const pctYes = total ? (yes / total) * 100 : 0;
      const pctNo = total ? (no / total) * 100 : 0;
      const chips = st.players.map((p) => {
        const v = votes[p.id];
        const cls = v === 'yes' ? 'status-chip status-chip--done' : v === 'no' ? 'status-chip' : 'status-chip status-chip--wait';
        const mark = v === 'yes' ? '👍 полезен' : v === 'no' ? '👎 не полезен' : '— не голосовал(а)';
        return `<span class="${cls}">${esc(p.name)}: ${mark}</span>`;
      }).join('');
      const threats = poll.group === 'bunker' ? (f.threats || []) : (f.expelled_threats || []);
      const results = (f.polls || []).filter((p) => p.resolved);
      return `<section class="panel panel--yellow">
        <div class="panel__head">
          <h2 class="panel__title">${poll.group === 'bunker' ? 'Бункер' : 'Изгнанные'} · Опрос о полезности</h2>
          <span class="badge badge--yellow">Вопрос ${(f.poll_resolved_count || 0) + 1} из ${f.polls.length}</span>
        </div>
        <div class="stack">
          <div class="poll-question">${esc(poll.question)}</div>
          <div class="poll-meta">
            <span class="badge badge--purple">${poll.group === 'bunker' ? 'Попавшие в бункер' : 'Изгнанные'}</span>
            <span class="badge">${esc(poll.against_label)}</span>
            ${threats.map((t) => `<span class="chip chip--red">Угроза: <b>${esc(t.title)}</b></span>`).join('')}
          </div>
          <div class="poll-bar"><span class="poll-bar__yes" style="width:${pctYes}%"></span><span class="poll-bar__no" style="width:${pctNo}%"></span></div>
          <div class="poll-counts">
            <span>За: <b>${yes}</b></span><span>Против: <b>${no}</b></span>
            <span>Всего игроков: <b>${total}</b> (включая изгнанных)</span>
            <span>Нужно «за»: <b>${threshold}</b></span>
            <span>Не голосовали: <b>${total - yes - no}</b></span>
          </div>
          <div class="status-chips">${chips}</div>
          <div class="callout">Когда проголосуют все игроки, вопрос закроется автоматически: «полезен», если «за» хотя бы половина игроков (не менее ${threshold}). Вы можете завершить опрос досрочно по голосам (непроголосовавшие считаются как «против») или вынести решение сами.</div>
          <div class="row">
            <button type="button" class="btn" data-action="finale-resolve-poll" data-useful="">Завершить по голосам</button>
            <button type="button" class="btn btn--success" data-action="finale-resolve-poll" data-useful="yes">👍 Решение ведущего: полезен</button>
            <button type="button" class="btn btn--danger" data-action="finale-resolve-poll" data-useful="no">👎 Решение ведущего: не полезен</button>
          </div>
          ${results.length ? `<details><summary class="section-title">Уже решённые вопросы (${results.length}) <span class="summary-arrow">▶</span></summary>
            <div class="stack stack--sm mt-8">${results.map((p) => `<div class="vote-admin-row"><span class="badge ${p.useful ? 'badge--green' : 'badge--red'}">${p.useful ? 'Полезен' : 'Не полезен'}</span><span class="small">${esc(p.question)}</span></div>`).join('')}</div>
          </details>` : ''}
        </div>
      </section>`;
    }

    if (stage === 'bunker_story' || stage === 'expelled_story') {
      const which = stage === 'bunker_story' ? 'bunker' : 'expelled';
      const story = f[which === 'bunker' ? 'bunker_story' : 'expelled_story'];
      if (!story) return '';
      const pending = story.pending;
      const participants = which === 'bunker' ? f.survivor_ids : f.expelled_ids;
      let actionHtml = '';
      if (pending) {
        const usefulBunker = pending.useful_bunker_uids || [];
        const usefulChars = pending.useful_character_ids || [];
        const declined = pending.declined_character_ids || [];
        const inPlay = story.bunker_in_play || [];
        let resolution = '';
        if (usefulBunker.length) {
          resolution = `<div class="callout callout--yellow"><b>Есть полезные карты Бункера.</b> По правилам одна из них обязана быть потрачена. Выберите, какую потратить:</div>
            <div class="row">${usefulBunker.map((uid) => {
              const item = inPlay.find((b) => b.uid === uid);
              return `<button type="button" class="btn btn--primary" data-action="story-spend-bunker" data-uid="${uid}">Потратить «${esc(item ? item.card.title : uid)}»</button>`;
            }).join('')}</div>`;
        } else if (usefulChars.length) {
          resolution = `<div class="callout callout--yellow"><b>Полезных карт Бункера нет, но есть полезные персонажи.</b> Каждый владелец решает сам. Если кто-то рискнёт персонажем — угроза устранена, а карта профессии вернётся в стопку истории. Если откажутся все — все неоткрытые персонажи погибнут. Кнопки позволяют зафиксировать решение владельца (или принять его за отсутствующего).</div>
            <div class="stack stack--sm">${usefulChars.map((pid) => {
              const p = st.players.find((x) => x.id === pid);
              const isDeclined = declined.includes(pid);
              return `<div class="vote-admin-row ${isDeclined ? '' : 'vote-admin-row--done'}">
                <span class="vote-admin-row__who">${esc(p ? p.name : pid)}</span>
                <span class="muted small">${esc(profTitle(st, pid))}</span>
                ${isDeclined ? '<span class="badge badge--red">отказался(лась)</span>' : '<span class="badge badge--yellow">решает</span>'}
                <div class="vote-admin-row__control">
                  <button type="button" class="btn btn--xs btn--success" data-action="story-char-choice" data-player="${pid}" data-sacrifice="1">Рискнуть и устранить</button>
                  <button type="button" class="btn btn--xs btn--danger" data-action="story-char-choice" data-player="${pid}" data-sacrifice="0" ${isDeclined ? 'disabled' : ''}>Отказ</button>
                </div>
              </div>`;
            }).join('')}</div>`;
        }
        actionHtml = `<div class="story-pending">
          <div class="poll-question">${esc(pending.label)} на пути!</div>
          <div>${cardHTML(pending.card, { compact: true, stateBadge: 'На пути', extraClass: 'card--admin' })}</div>
          ${resolution}
        </div>`;
      } else {
        actionHtml = `<div class="row">
            <button type="button" class="btn btn--primary" data-action="story-draw" ${story.deck_count === 0 ? 'disabled' : ''}>Открыть следующую карту истории${story.deck_count === 0 ? '' : ` (в стопке ${story.deck_count})`}</button>
          </div>
          <div class="hint">Стопка перемешана. Ведущий открывает карты по одной. Если открыт персонаж — он выжил; карта Бункера — может пригодиться; Катастрофа/Угроза — требуется проверка полезных карт. Когда все персонажи открыты (или погибли), история этой группы завершается.</div>`;
      }
      const survivedNames = (story.survived || []).map((id) => pName(st, id));
      const diedNames = (story.unrevealed_died || []).map((id) => pName(st, id));
      const events = story.revealed || [];
      return `<section class="panel panel--yellow">
        <div class="panel__head">
          <h2 class="panel__title">Стопка истории · ${which === 'bunker' ? 'Бункер' : 'Изгнанные'}</h2>
          <span class="badge badge--outline">В стопке: ${story.deck_count} · участников: ${participants.length}</span>
        </div>
        <div class="stack">
          <div class="row">
            <span class="chip chip--green">Выжили: <b>${esc(survivedNames.join(', ') || '—')}</b></span>
            ${diedNames.length ? `<span class="chip chip--red">Погибли: <b>${esc(diedNames.join(', '))}</b></span>` : ''}
            ${(story.spent_bunker || []).length ? `<span class="chip">Потрачено карт Бункера: <b>${story.spent_bunker.length}</b></span>` : ''}
          </div>
          ${actionHtml}
          <div class="section-title">Хроника открытых карт</div>
          <div class="story-revealed" data-story-scroll>
            ${events.length ? events.map((ev) => storyEventAdminHTML(ev, st)).join('') : '<div class="hint">Карты ещё не открывались.</div>'}
          </div>
        </div>
      </section>`;
    }

    if (stage === 'decision') {
      const survivors = f.mode === 'story' ? (f.survivors_preview || []) : st.players.filter((p) => !p.expelled).map((p) => p.id);
      const names = survivors.map((id) => pName(st, id));
      const isRebirth = st.goal === 'rebirth';
      const canDecide = !isRebirth || ui.pairPresent !== null;
      let preview;
      if (st.goal === 'salvation') {
        preview = survivors.length
          ? `<div class="callout callout--green"><b>Цель «Спасение».</b> Все выжившие побеждают: <b>${esc(names.join(', '))}</b>.</div>`
          : '<div class="callout callout--red">Выживших нет — победителей не будет.</div>';
      } else {
        const pair = ui.pairPresent === true ? 'есть' : ui.pairPresent === false ? 'нет' : 'не выбрано';
        const willWin = ui.pairPresent === true && survivors.length > 0;
        preview = `<div class="callout ${willWin ? 'callout--green' : 'callout--red'}">
          <b>Цель «Возрождение».</b> Выжившие: <b>${esc(names.join(', ') || 'никто')}</b>. Разнополая пара, способная продолжить род: <b>${pair}</b>.
          ${ui.pairPresent === null ? ' Выберите вариант ниже.' : (willWin ? ' Все выжившие побеждают.' : (ui.pairPresent === false ? ' Победа не присуждается.' : ' Выживших нет — победа не присуждается.'))}
        </div>
        <div class="row">
          <button type="button" class="btn ${ui.pairPresent === true ? 'btn--success' : ''}" data-action="pair-present" data-value="1">Есть разнополая пара, способная продолжить род</button>
          <button type="button" class="btn ${ui.pairPresent === false ? 'btn--danger' : ''}" data-action="pair-present" data-value="0">Пары нет</button>
        </div>`;
      }
      return `<section class="panel panel--yellow">
        <div class="panel__head">
          <h2 class="panel__title">Финал · Объявить итог</h2>
          <span class="badge badge--outline">${esc(modeLabel(f.mode))} · ${esc(goalLabel(st.goal))}</span>
        </div>
        <div class="stack">
          ${preview}
          <div>
            <label class="field-label" for="finale-note">Комментарий ведущего (необязательно)</label>
            <textarea class="textarea" id="finale-note" maxlength="500" placeholder="Например: в бункере есть совместимая пара; или кто именно спасся...">${esc(ui.finaleNote)}</textarea>
          </div>
          <div class="row">
            <button type="button" class="btn btn--primary btn--lg" data-action="finale-decide" ${canDecide ? '' : 'disabled'}>Объявить итог игры</button>
          </div>
          ${isRebirth && !canDecide ? '<div class="hint">Для цели «Возрождение» сначала выберите, есть ли среди выживших разнополая пара, способная продолжить род (учитывайте карты Биологии, Здоровья и особые условия).</div>' : ''}
          <div class="hint">После объявления итога игра перейдёт в статус «Игра завершена». Игроки увидят победителей и комментарий. Сбросить игру для новой партии можно в блоке «Ход игры».</div>
        </div>
      </section>`;
    }
    return '';
  }

  function storyEventAdminHTML(ev, st) {
    const name = ev.player_name || pName(st, ev.player_id || '');
    let text = '';
    if (ev.kind === 'profession') {
      if (ev.outcome === 'survived') text = `<b>${esc(name)}</b> — карта персонажа: <b>выжил(а)!</b>`;
      else if (ev.outcome === 'sacrificed') text = `<b>${esc(name)}</b> — персонаж устраняет угрозу; карта возвращена в стопку истории.`;
      else text = esc(name);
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

  // ------------------------------ игроки и карты ------------------------------
  function renderPlayersAdmin(st) {
    const canManualExpel = ['explore', 'opening', 'discussion'].includes(st.phase);
    const cardsHtml = st.players.map((p) => {
      const isLeader = st.round_leader_id === p.id && st.phase === 'explore';
      const isSpeaker = st.current_speaker_id === p.id && st.phase === 'opening';
      const cls = ['admin-player'];
      if (p.expelled) cls.push('admin-player--expelled');
      if (isSpeaker) cls.push('admin-player--speaker');
      const expelBtn = canManualExpel && !p.expelled
        ? `<button type="button" class="btn btn--xs btn--danger" data-action="manual-expel" data-player="${p.id}" title="Экстренное изгнание ведущим вне голосования">Изгнать вручную</button>`
        : '';
      const cards = p.cards.map((c) => {
        let badge = c.discarded ? 'Сброшена' : (c.is_special ? (c.played ? 'Разыграно' : (c.opened ? 'Открыта' : 'В руке')) : (c.opened ? 'Открыта' : 'Закрыта'));
        const actions = `<button type="button" class="btn btn--xs ${c.opened ? '' : 'btn--primary'}" data-action="toggle-card" data-player="${p.id}" data-card="${c.uid}">${c.opened ? '👁 Закрыть' : '👁 Открыть'}</button>
          <button type="button" class="btn btn--xs" data-action="replace-card" data-player="${p.id}" data-card="${c.uid}" title="Заменить случайной картой той же колоды (эффекты особых условий)">🎲 Заменить</button>
          ${c.discarded ? '' : `<button type="button" class="btn btn--xs" data-action="discard-card" data-player="${p.id}" data-card="${c.uid}" title="Сбросить карту (эффекты особых условий)">✕ Сбросить</button>`}`;
        return cardHTML(c, {
          stateBadge: badge,
          actions,
          dim: Boolean(c.discarded),
          extraClass: 'card--admin',
          compact: false,
        });
      }).join('');
      return `<article class="${cls.join(' ')}" data-admin-player="${p.id}">
        <div class="admin-player__head">
          <div>
            <div class="admin-player__title">
              <span class="roster-row__seat">${p.seat}</span>
              <span class="dot ${p.connected ? 'dot--online' : 'dot--offline'}" title="${p.connected ? 'В сети' : 'Не в сети'}"></span>
              <span class="admin-player__name">${esc(p.name)}</span>
            </div>
            <div class="player-card__meta">${adminBadges(p, st)}${isLeader ? '' : ''}</div>
          </div>
          <div class="row">${expelBtn}</div>
        </div>
        <div class="admin-cards-grid">${cards}</div>
      </article>`;
    }).join('');

    return `<section class="panel">
      <div class="panel__head">
        <h2 class="panel__title">Игроки и карты</h2>
        <div class="row">
          <span class="badge badge--outline">${st.players.length} игроков · ${st.players.length * 7} карт</span>
          <span class="badge">Все карты видны ведущему</span>
        </div>
      </div>
      <div class="hint mb-12">Кнопка «Открыть/Закрыть» мгновенно меняет видимость карты для всех игроков (включая карты Особых условий). «Заменить» берёт случайную карту из той же колоды — для эффектов вроде «Фейковый диплом», «Просроченные таблетки». «Сбросить» — для эффектов вроде «Хорошие таблетки» и «Диверсия».${
        canManualExpel ? ' «Изгнать вручную» — экстренное действие ведущего вне голосования (если игрок выбыл).' : ''}</div>
      <div class="stack">${cardsHtml || '<div class="empty-state">В игре нет игроков</div>'}</div>
    </section>`;
  }

  // ------------------------------ разыгранные особые условия ------------------------------
  function renderSpecialEventsAdmin(st) {
    const events = st.special_events || [];
    if (!events.length) return '';
    return `<section class="panel panel--tight">
      <div class="panel__head" style="margin-bottom:8px"><h2 class="panel__title">Разыгранные особые условия</h2><span class="badge badge--purple">${events.length}</span></div>
      <div class="special-event-list">
        ${events.slice().reverse().map((e) => `<div class="special-event"><b>${esc(e.player_name)} — «${esc(e.title)}»</b><br>${esc(e.text).replace(/\n/g, '<br>')}</div>`).join('')}
      </div>
      <div class="hint mt-8">Карта уже раскрыта для всех. Механические эффекты ведущий применяет инструментами ниже: «Заменить»/«Сбросить» карту, «+ Дополнительная Угроза» в финале, ручное изгнание, открытие/закрытие карт. Эффекты, требующие выбора игроков или ограничений голосования (обмен картами, «Молчание», «Компромисс» и т.п.), применяются по договорённости за столом.</div>
    </section>`;
  }

  // ------------------------------ стол ------------------------------
  function renderTableAdmin(st) {
    const bunker = st.bunker || [];
    return `<section class="panel table-panel">
      <div class="panel__head"><h2 class="panel__title">Стол · Катастрофа и Бункер</h2><span class="badge badge--outline">Раунд ${st.round} / ${st.max_rounds}</span></div>
      <div class="stack">
        <div>
          <div class="section-title section-title--yellow">Катастрофа</div>
          <div class="mt-8">${st.catastrophe ? cardHTML(st.catastrophe, { stateBadge: 'Открыта', extraClass: 'card--admin' }) : '<div class="empty-state">Катастрофа ещё не открыта</div>'}</div>
        </div>
        <div>
          <div class="section-title section-title--yellow">Карты Бункера · 5 шт.</div>
          ${bunker.length ? `<div class="bunker-manage-grid mt-8">${bunker.map((b) => `<div class="bunker-manage-item">
            ${cardHTML(b.card, { compact: true, stateBadge: b.opened ? 'Открыта' : 'Закрыта', dim: !b.opened, extraClass: 'card--admin' })}
            <div class="bunker-manage-item__actions">
              <button type="button" class="btn btn--xs ${b.opened ? '' : 'btn--primary'}" data-action="toggle-bunker" data-uid="${b.uid}">${b.opened ? '👁 Закрыть' : '👁 Открыть'}</button>
              <button type="button" class="btn btn--xs" data-action="replace-bunker" data-uid="${b.uid}" title="Заменить случайной картой из колоды Бункера (например, «Включил свет»)">🎲 Заменить</button>
            </div>
          </div>`).join('')}</div>` : '<div class="empty-state">Карты Бункера ещё не выложены</div>'}
          <div class="hint mt-8">Открытие карты Бункера в фазе исследования за активного игрока сразу переводит игру к кругу открытия карт. Карта, открытая ведущим, остаётся открытой для всех.</div>
        </div>
      </div>
    </section>`;
  }

  function renderVoteResultAdmin(v, compact) {
    if (!v) return '';
    return `<div class="stack stack--sm">
      <div class="row row--between">
        <div class="small"><b>Голосование ${v.number}${v.total ? ` из ${v.total}` : ''}</b> · раунд ${v.round}${v.revote ? ' · повторное' : ''}</div>
        <span class="badge badge--red">Изгнан(а): ${esc(v.expelled_name || '—')}</span>
      </div>
      ${compact ? '' : `<div class="revealed-ballots">${(v.ballots || []).map((b) => `<div class="revealed-ballot"><b>${esc(b.voter_name)}</b><span class="revealed-ballot__arrow">→</span><span class="revealed-ballot__target">${esc(b.target_name)}</span><span class="revealed-ballot__prof">(${esc(b.target_profession || '—')})</span></div>`).join('') || '<span class="muted small">Бланков нет</span>'}</div>`}
      ${compact ? '' : tallyHTML(v.tally)}
      ${compact ? '' : `<div class="hint">${esc(v.note || '')}${v.tie_break_lot ? ' Карты Профессий перемешаны, выпала случайная.' : ''}</div>`}
    </div>`;
  }

  function renderVoteHistoryAdmin(st) {
    const hist = st.vote_history || [];
    if (!hist.length) {
      return `<section class="panel"><div class="panel__head"><h2 class="panel__title">Голосования</h2></div><div class="empty-state">Голосований ещё не было.</div></section>`;
    }
    const last = st.last_vote || hist[hist.length - 1];
    const older = hist.slice(0, -1).reverse();
    return `<section class="panel">
      <div class="panel__head"><h2 class="panel__title">Последнее голосование</h2><span class="badge badge--outline">Раунд ${last.round}</span></div>
      ${renderVoteResultAdmin(last, false)}
      ${older.length ? `<details class="mt-12"><summary class="section-title">Предыдущие голосования (${older.length}) <span class="summary-arrow">▶</span></summary><div class="stack stack--sm mt-8">${older.map((v) => renderVoteResultAdmin(v, true)).join('')}</div></details>` : ''}
    </section>`;
  }

  function renderLogAdmin(st) {
    const items = (st.log || []).slice(-140).reverse();
    return `<section class="panel">
      <div class="panel__head"><h2 class="panel__title">Журнал игры</h2><span class="badge badge--outline">${(st.log || []).length} записей</span></div>
      <div class="log-list admin-panel-scroll">
        ${items.map((l) => `<div class="log-item log-item--${esc(l.kind || 'info')}"><span class="log-item__time">${clockTime(l.ts)}</span><span class="log-item__text">${esc(l.text)}</span></div>`).join('') || '<span class="muted small">Пока пусто</span>'}
      </div>
    </section>`;
  }

  // =========================================================================
  // Действия
  // =========================================================================
  async function copyText(text) {
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      toast('Ссылка скопирована в буфер обмена.', 'success');
    } catch (err) {
      try {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        ta.remove();
        toast('Ссылка скопирована.', 'success');
      } catch (e) {
        toast('Не удалось скопировать. Скопируйте вручную: ' + text, 'error', 7000);
      }
    }
  }

  async function adminPost(path, body) {
    try {
      await api(path, { method: 'POST', body: body === undefined ? {} : body });
      if (!wsOpen()) await refreshState();
      return true;
    } catch (err) {
      toast(err.message, 'error');
      if (!wsOpen()) await refreshState();
      return false;
    }
  }

  async function handleAction(action, el) {
    const d = el.dataset;
    switch (action) {
      case 'copy-text':
        await copyText(d.text);
        break;
      case 'start': {
        el.disabled = true;
        try {
          await api('/api/admin/start', { method: 'POST', body: {} });
          if (!wsOpen()) await refreshState();
        } catch (err) { toast(err.message, 'error'); el.disabled = false; if (!wsOpen()) await refreshState(); }
        break;
      }
      case 'reset-keep':
        if (!confirm('Сбросить игру и вернуться в лобби? Игроки останутся в лобби, их карты будут сброшены.')) return;
        await adminPost('/api/admin/reset', { keep_players: true });
        break;
      case 'reset-remove':
        if (!confirm('Полный сброс: удалить всех игроков и вернуться в лобби? Всем игрокам придётся войти заново.')) return;
        await adminPost('/api/admin/reset', { keep_players: false });
        break;
      case 'kick': {
        const p = state.players.find((x) => x.id === d.player);
        if (!confirm(`Исключить игрока ${p ? p.name : ''} из лобби?`)) return;
        await adminPost(`/api/admin/players/${encodeURIComponent(d.player)}/kick`);
        break;
      }
      case 'timer-extend':
        await adminPost('/api/admin/timer/extend', { seconds: Number(d.seconds || 30) });
        break;
      case 'timer-pause': await adminPost('/api/admin/timer/pause'); break;
      case 'timer-resume': await adminPost('/api/admin/timer/resume'); break;
      case 'skip-explore': await adminPost('/api/admin/explore/skip'); break;
      case 'finish-turn': await adminPost('/api/admin/opening/finish'); break;
      case 'start-vote': await adminPost('/api/admin/discussion/start-vote'); break;
      case 'reveal-vote': await adminPost('/api/admin/vote/reveal'); break;
      case 'reveal-all-votes': await adminPost('/api/admin/vote/reveal-all'); break;
      case 'end-defense': await adminPost('/api/admin/tie/end-defense'); break;
      case 'admin-cast-vote': {
        const voter = d.voter;
        const select = document.querySelector(`[data-cast-select="${voter}"]`);
        const target = select ? select.value : ui.cast[voter];
        if (!target) { toast('Выберите кандидата для бланка.', 'error'); return; }
        await adminPost('/api/admin/vote/cast', { voter_id: voter, target_id: target });
        break;
      }
      case 'toggle-card':
        await adminPost('/api/admin/cards/toggle', { player_id: d.player, card_uid: d.card });
        break;
      case 'replace-card':
        if (!confirm('Заменить эту карту случайной картой из той же колоды?')) return;
        await adminPost('/api/admin/cards/replace', { player_id: d.player, card_uid: d.card, opened: true });
        break;
      case 'discard-card':
        if (!confirm('Сбросить эту карту? Она останется видна как сброшенная.')) return;
        await adminPost('/api/admin/cards/discard', { player_id: d.player, card_uid: d.card });
        break;
      case 'manual-expel': {
        const p = state.players.find((x) => x.id === d.player);
        if (!confirm(`Экстренно изгнать игрока ${p ? p.name : ''} вне голосования? Он больше не будет открывать карты до финала, а голос последнего изгнанного перейдёт к нему.`)) return;
        await adminPost('/api/admin/players/expel', { player_id: d.player, note: 'экстренное решение ведущего' });
        break;
      }
      case 'toggle-bunker':
        await adminPost('/api/admin/bunker/toggle', { bunker_uid: d.uid });
        break;
      case 'replace-bunker':
        if (!confirm('Заменить карту Бункера случайной из колоды? Новая карта откроется для всех.')) return;
        await adminPost('/api/admin/bunker/replace', { bunker_uid: d.uid, opened: true });
        break;
      case 'finale-reveal': await adminPost('/api/admin/finale/reveal'); break;
      case 'finale-reveal-all': await adminPost('/api/admin/finale/reveal-all'); break;
      case 'finale-draw-threat': await adminPost('/api/admin/finale/draw-threat'); break;
      case 'finale-add-threat': await adminPost('/api/admin/finale/add-threat'); break;
      case 'finale-resolve-poll': {
        const val = d.useful;
        await adminPost('/api/admin/finale/poll/resolve', { useful: val === '' ? null : val === 'yes' });
        break;
      }
      case 'story-draw': await adminPost('/api/admin/finale/story/draw'); break;
      case 'story-spend-bunker':
        await adminPost('/api/admin/finale/story/spend-bunker', { bunker_uid: d.uid });
        break;
      case 'story-char-choice':
        await adminPost('/api/admin/finale/story/character-choice', { player_id: d.player, sacrifice: d.sacrifice === '1' });
        break;
      case 'pair-present':
        ui.pairPresent = d.value === '1';
        render();
        break;
      case 'finale-decide': {
        if (state.goal === 'rebirth' && ui.pairPresent === null) {
          toast('Выберите, есть ли разнополая пара, способная продолжить род.', 'error');
          return;
        }
        const f = state.finale || {};
        const body = {
          pair_present: state.goal === 'rebirth' ? Boolean(ui.pairPresent) : null,
          note: (ui.finaleNote || '').trim(),
        };
        const ok = await adminPost('/api/admin/finale/decide', body);
        if (ok) {
          ui.finaleNote = '';
          ui.pairPresent = null;
        }
        break;
      }
      default:
        break;
    }
  }

  async function handleSetting(el) {
    const setting = el.dataset.setting;
    const value = el.value;
    const body = {};
    if (setting === 'start_player') body.start_player_id = value || null;
    else body[setting] = value;
    el.disabled = true;
    try {
      await api('/api/admin/settings', { method: 'POST', body });
      if (!wsOpen()) await refreshState();
    } catch (err) {
      toast(err.message, 'error');
      el.disabled = false;
      if (!wsOpen()) await refreshState();
      else render();
    }
  }

  function bindEvents() {
    document.addEventListener('click', (e) => {
      const el = e.target.closest('[data-action]');
      if (!el) return;
      e.preventDefault();
      handleAction(el.dataset.action, el);
    });
    document.addEventListener('change', (e) => {
      const castSel = e.target.closest('[data-cast-select]');
      if (castSel) {
        ui.cast[castSel.dataset.castSelect] = castSel.value;
        return;
      }
      const settingEl = e.target.closest('[data-setting]');
      if (settingEl) handleSetting(settingEl);
    });
    document.addEventListener('input', (e) => {
      if (e.target && e.target.id === 'finale-note') ui.finaleNote = e.target.value;
    });
    const copyBtn = $('copy-lan-btn');
    if (copyBtn) copyBtn.addEventListener('click', () => copyText(ui.lanUrl));
  }

  async function boot() {
    bindEvents();
    setConn('connecting');
    try {
      info = await api('/api/admin/info');
      updateLanBox();
    } catch (err) {
      $('admin-root').innerHTML = `<div class="panel panel--danger"><div class="empty-state">${esc(err.message)}</div></div>`;
      setConn('offline');
      return;
    }
    try {
      const st = await api('/api/admin/state');
      handleState(st);
    } catch (err) {
      toast(err.message, 'error');
    }
    client = new RealtimeClient({
      role: 'admin',
      onState: handleState,
      onStatus: (status) => setConn(status),
      onAuthError: (detail) => {
        toast(detail, 'error');
        setConn('offline');
      },
    });
    // Резервное обновление, если WebSocket временно недоступен.
    setInterval(() => { if (!wsOpen()) refreshState(); }, 3000);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
