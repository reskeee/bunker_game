/* Общие функции клиента «Бункер 3.0»: карты, запросы, WebSocket, таймер. */
(function () {
  'use strict';

  const CAT_META = {
    profession: { label: 'Профессия', icon: '🛠️' },
    biology: { label: 'Биология', icon: '🧬' },
    health: { label: 'Здоровье', icon: '🩺' },
    hobby: { label: 'Хобби', icon: '🎯' },
    baggage: { label: 'Багаж', icon: '🎒' },
    fact: { label: 'Факты', icon: '💡' },
    special: { label: 'Особое условие', icon: '✨' },
    catastrophe: { label: 'Катастрофа', icon: '☄️' },
    threat: { label: 'Угроза', icon: '⚠️' },
    bunker: { label: 'Бункер', icon: '🛡️' },
  };

  const PHASE_HINTS = {
    lobby: 'Лобби',
    explore: 'Исследование бункера',
    opening: 'Круг открытия карт',
    discussion: 'Общее обсуждение',
    voting: 'Голосование',
    tie_defense: 'Защита кандидатов',
    finale: 'Финал',
    finished: 'Игра завершена',
  };

  function esc(value) {
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#039;');
  }

  function catMeta(key) {
    return CAT_META[key] || { label: key || 'Карта', icon: '🃏' };
  }

  function splitText(text) {
    return esc(text || '').replace(/\r?\n/g, '<br>');
  }

  /**
   * HTML карты.
   * opts: { compact, stateBadge, actions, dim, extraClass, footer }
   */
  function cardHTML(card, opts = {}) {
    if (!card) return '';
    const meta = catMeta(card.key);
    const classes = ['card', `card--${card.key || 'unknown'}`];
    if (opts.compact) classes.push('card--compact');
    if (opts.dim) classes.push('card--dim');
    if (!card.text) classes.push('card--titleonly');
    if (opts.extraClass) classes.push(opts.extraClass);
    const badge = opts.stateBadge
      ? `<span class="card__badge">${esc(opts.stateBadge)}</span>`
      : '';
    const title = card.title ? `<div class="card__title">${esc(card.title)}</div>` : '';
    const text = card.text ? `<div class="card__text">${splitText(card.text)}</div>` : '';
    return `<article class="${classes.join(' ')}" data-key="${esc(card.key || '')}">
      <div class="card__top">
        <span class="card__cat"><span class="card__ico" aria-hidden="true">${meta.icon}</span>${esc(meta.label)}</span>
        ${badge}
      </div>
      <div class="card__content">${title}${text}</div>
      ${opts.footer ? `<div class="card__footer">${opts.footer}</div>` : ''}
      ${opts.actions ? `<div class="card__actions">${opts.actions}</div>` : ''}
    </article>`;
  }

  function cardBackHTML(label = 'ЗАКРЫТО', sub = '', small = false, extraClass = '') {
    return `<div class="card-back${small ? ' card-back--sm' : ''}${extraClass ? ' ' + extraClass : ''}">
      <span class="card-back__stripes" aria-hidden="true"></span>
      <span class="card-back__inner">
        <span class="card-back__icon" aria-hidden="true">☢</span>
        <span class="card-back__label">${esc(label)}</span>
        ${sub ? `<span class="card-back__sub">${esc(sub)}</span>` : ''}
      </span>
    </div>`;
  }

  function fmtTime(ms) {
    const total = Math.max(0, Math.ceil(Number(ms || 0) / 1000));
    const m = Math.floor(total / 60);
    const s = total % 60;
    return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }

  function clockTime(ts) {
    if (!ts) return '';
    const d = new Date(ts);
    return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
  }

  function fmtDateTime(ts) {
    if (!ts) return '';
    const d = new Date(ts);
    return d.toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
  }

  async function api(path, options = {}) {
    const { method = 'GET', body, token } = options;
    const headers = {};
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    if (token) headers['X-Player-Token'] = token;
    let res;
    try {
      res = await fetch(path, {
        method,
        headers,
        body: body !== undefined ? JSON.stringify(body) : undefined,
        cache: 'no-store',
      });
    } catch (e) {
      throw new Error('Нет связи с сервером. Проверьте подключение к локальной сети.');
    }
    let data = null;
    try {
      data = await res.json();
    } catch (e) {
      data = null;
    }
    if (!res.ok) {
      let detail = data && data.detail;
      if (Array.isArray(detail)) detail = detail.map((d) => d.msg || '').join('; ');
      throw new Error(detail || `Ошибка сервера (${res.status})`);
    }
    return data;
  }

  function toast(message, type = 'info', timeout = 4200) {
    let box = document.getElementById('toasts');
    if (!box) {
      box = document.createElement('div');
      box.id = 'toasts';
      document.body.appendChild(box);
    }
    const el = document.createElement('div');
    el.className = `toast toast--${type}`;
    el.textContent = message;
    box.appendChild(el);
    setTimeout(() => {
      el.classList.add('toast--out');
      setTimeout(() => el.remove(), 300);
    }, timeout);
  }

  let serverOffset = 0;

  function syncClock(state) {
    if (state && typeof state.server_now === 'number') {
      serverOffset = state.server_now - Date.now();
    }
  }

  function timerRemaining(timer) {
    if (!timer) return 0;
    if (timer.paused) return Math.max(0, Number(timer.remaining_ms || 0));
    // timer.ends_at — серверное время; пересчитываем через локальные часы с поправкой.
    const serverNow = Date.now() + serverOffset;
    const initialRemaining = Number(timer.remaining_ms || 0);
    // remaining_ms в снимке — остаток на момент снимка; принимаем его как базу,
    // а для идущего таймера используем duration, чтобы не зависеть от расхождения часов.
    void serverNow;
    return Math.max(0, initialRemaining);
  }

  // Храним снимок таймера с локальной меткой получения, чтобы плавно тикать между обновлениями.
  let localTimer = null;
  function setTimer(timer) {
    if (!timer) {
      localTimer = null;
      return;
    }
    localTimer = {
      timer,
      receivedAt: performance.now(),
      baseRemaining: Number(timer.remaining_ms || 0),
      paused: Boolean(timer.paused),
    };
  }
  function currentTimerRemaining() {
    if (!localTimer) return null;
    if (localTimer.paused) return localTimer.baseRemaining;
    const elapsed = performance.now() - localTimer.receivedAt;
    return Math.max(0, localTimer.baseRemaining - elapsed);
  }
  function tickTimers() {
    const data = localTimer;
    document.querySelectorAll('[data-timer-value]').forEach((el) => {
      if (!data) {
        el.textContent = '--:--';
        return;
      }
      const rem = currentTimerRemaining();
      el.textContent = fmtTime(rem);
      const box = el.closest('[data-timer-box]');
      if (box) {
        box.classList.toggle('is-urgent', rem <= 10000 && rem > 0 && !data.paused);
        box.classList.toggle('is-expired', rem <= 0 && !data.paused);
        box.classList.toggle('is-paused', data.paused);
      }
    });
    document.querySelectorAll('[data-timer-bar]').forEach((el) => {
      if (!data) {
        el.style.width = '0%';
        return;
      }
      const dur = Math.max(1, Number(data.timer.duration_ms || 1));
      const rem = currentTimerRemaining();
      el.style.width = `${Math.max(0, Math.min(100, (rem / dur) * 100))}%`;
    });
  }
  setInterval(tickTimers, 150);

  class RealtimeClient {
    constructor({ role = 'player', token = null, onState, onRemoved, onAuthError, onStatus }) {
      this.role = role;
      this.token = token;
      this.onState = onState || (() => {});
      this.onRemoved = onRemoved || (() => {});
      this.onAuthError = onAuthError || (() => {});
      this.onStatus = onStatus || (() => {});
      this.ws = null;
      this.closedByUser = false;
      this.retry = 0;
      this.pingTimer = null;
      this.retryTimer = null;
      this.connect();
    }

    connect() {
      if (this.closedByUser) return;
      const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
      const query = this.role === 'admin'
        ? 'role=admin'
        : `token=${encodeURIComponent(this.token || '')}`;
      const url = `${proto}//${location.host}/ws?${query}`;
      this.onStatus('connecting');
      let ws;
      try {
        ws = new WebSocket(url);
      } catch (e) {
        this.scheduleReconnect();
        return;
      }
      this.ws = ws;
      ws.onopen = () => {
        this.retry = 0;
        this.onStatus('online');
        clearInterval(this.pingTimer);
        this.pingTimer = setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) {
            try { ws.send('ping'); } catch (e) { /* ignore */ }
          }
        }, 20000);
      };
      ws.onmessage = (event) => {
        let msg;
        try { msg = JSON.parse(event.data); } catch (e) { return; }
        if (!msg) return;
        if (msg.type === 'state' && msg.state) {
          this.onState(msg.state);
        } else if (msg.type === 'removed') {
          this.closedByUser = true;
          this.onRemoved(msg.reason || 'Игрок удалён из игры.');
        } else if (msg.type === 'error') {
          this.closedByUser = true;
          this.onAuthError(msg.detail || 'Ошибка подключения.');
        }
      };
      ws.onclose = () => {
        clearInterval(this.pingTimer);
        if (this.ws === ws) this.ws = null;
        if (!this.closedByUser) {
          this.onStatus('offline');
          this.scheduleReconnect();
        }
      };
      ws.onerror = () => {
        // onclose обработает переподключение
      };
    }

    scheduleReconnect() {
      if (this.closedByUser) return;
      clearTimeout(this.retryTimer);
      const delay = Math.min(5000, 500 + this.retry * 500);
      this.retry += 1;
      this.retryTimer = setTimeout(() => {
        // Если сессия игрока больше не существует — сервер сообщит об этом в WS.
        this.connect();
      }, delay);
    }

    close() {
      this.closedByUser = true;
      clearInterval(this.pingTimer);
      clearTimeout(this.retryTimer);
      if (this.ws) {
        try { this.ws.close(); } catch (e) { /* ignore */ }
        this.ws = null;
      }
    }
  }

  function phaseBadge(phase) {
    return `<span class="badge badge--phase badge--phase-${esc(phase)}">${esc(PHASE_HINTS[phase] || phase)}</span>`;
  }

  function goalLabel(goal) {
    if (goal === 'salvation') return 'Спасение';
    if (goal === 'rebirth') return 'Возрождение';
    return 'не выбрана';
  }

  function modeLabel(mode) {
    if (mode === 'story') return 'История выживания';
    return 'Базовый режим';
  }

  window.Bunker = {
    CAT_META,
    PHASE_HINTS,
    esc,
    catMeta,
    cardHTML,
    cardBackHTML,
    fmtTime,
    clockTime,
    fmtDateTime,
    api,
    toast,
    syncClock,
    timerRemaining,
    setTimer,
    currentTimerRemaining,
    tickTimers,
    RealtimeClient,
    phaseBadge,
    goalLabel,
    modeLabel,
  };
})();
