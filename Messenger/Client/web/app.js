/* MeowMess · веб-интерфейс: реальные данные с сервера. */
(async function () {
  'use strict';

  const Api = window.MeowApi;

  const gate = document.querySelector('[data-gate]');
  const app = document.getElementById('app');
  const listEl = document.querySelector('[data-conv-list]');
  const threadEl = document.querySelector('[data-thread]');
  const searchInput = document.getElementById('q');
  const clearBtn = document.querySelector('.search__clear');
  const titleEl = document.querySelector('[data-chat-title]');
  const avatarEl = document.querySelector('[data-chat-avatar]');
  const metaEl = document.querySelector('[data-chat-meta]');
  const membersBtn = document.querySelector('[data-members]');
  const membersPanel = document.getElementById('members');
  const membersList = document.querySelector('[data-members-list]');
  const backBtn = document.querySelector('[data-back]');
  const textEl = document.getElementById('message');
  const fileInput = document.getElementById('attach-file');
  const attachPreview = document.querySelector('[data-attach-preview]');
  const attachImage = document.querySelector('[data-attach-image]');
  const attachName = document.querySelector('[data-attach-name]');
  const recordBar = document.querySelector('[data-record-bar]');
  const recordTime = document.querySelector('[data-record-time]');
  const tabs = Array.prototype.slice.call(document.querySelectorAll('.tab[data-view]'));
  const authForm = document.querySelector('[data-auth-form]');
  const authError = document.querySelector('[data-auth-error]');
  const authNote = document.querySelector('[data-auth-note]');
  const authSubmit = document.querySelector('[data-auth-submit]');
  const authTabs = Array.prototype.slice.call(document.querySelectorAll('[data-auth-tab]'));
  const apiInput = document.querySelector('[data-api-input]');
  const accountName = document.querySelector('[data-account-name]');
  const accountAvatar = document.querySelector('[data-account-avatar]');
  const listError = document.querySelector('[data-list-error]');
  const refreshBtn = document.querySelector('[data-refresh]');
  const themeToggle = document.querySelector('[data-theme-toggle]');
  const root = document.documentElement;
  const groupModal = document.querySelector('[data-group-modal]');
  const groupForm = document.querySelector('[data-group-form]');
  const groupInput = document.querySelector('[data-group-input]');
  const groupError = document.querySelector('[data-group-error]');

  const state = {
    view: 'chats',
    target: null,          // 'group/general' | 'user/sigma'
    query: '',
    authMode: 'login',
    dialogs: { groups: [], direct: [], users: [], me: {} },
    threads: {},           // target -> [messages]
    known: {},             // target -> Set ключей сообщений
    pollTimer: null,
    ticks: 0,
    loading: false,
    pendingFile: null
  };

  // ------------------------------------------------------------- утилиты
  function esc(value) {
    const amp = String.fromCharCode(38);
    const map = {
      '&': amp + 'amp;',
      '<': amp + 'lt;',
      '>': amp + 'gt;',
      '"': amp + 'quot;',
      "'": amp + '#39;'
    };
    return String(value === undefined || value === null ? '' : value)
      .replace(/[&<>"']/g, function (c) { return map[c]; });
  }

  function initials(name) {
    const text = String(name || '').trim();
    if (!text) return '—';
    const parts = text.split(/[\s._-]+/).filter(Boolean);
    if (parts.length > 1) return (parts[0][0] + parts[1][0]).toUpperCase();
    return text.slice(0, 2).toUpperCase();
  }

  function clockOf(iso) {
    if (!iso) return '';
    const date = new Date(iso);
    if (isNaN(date.getTime())) return '';
    return date.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
  }

  function dayOf(iso) {
    if (!iso) return '';
    const date = new Date(iso);
    if (isNaN(date.getTime())) return '';
    const today = new Date();
    const sameDay = date.toDateString() === today.toDateString();
    if (sameDay) return 'Сегодня';
    const yesterday = new Date(today.getTime() - 86400000);
    if (date.toDateString() === yesterday.toDateString()) return 'Вчера';
    return date.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' });
  }

  function timeOf(iso) {
    if (!iso) return '';
    const date = new Date(iso);
    if (isNaN(date.getTime())) return '';
    const today = new Date();
    if (date.toDateString() === today.toDateString()) {
      return date.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
    }
    if (date.getFullYear() === today.getFullYear()) {
      return date.toLocaleDateString('ru-RU', { day: 'numeric', month: 'short' });
    }
    return date.toLocaleDateString('ru-RU', { day: 'numeric', month: 'short', year: '2-digit' });
  }

  function messageKey(item) {
    if (item.mid) return 'mid:' + item.mid;
    return [item.user, item.time, item.message].join('|');
  }

  function targetName(target) {
    return String(target || '').split('/').slice(1).join('/');
  }

  function targetKind(target) {
    return String(target || '').split('/')[0];
  }

  // ------------------------------------------------------------- локальный кэш (localStorage)
  // Кэш хранится в localStorage пользователя:
  // meowmess_threads_<user> — { target: [messages] }
  // meowmess_dialogs_<user> — { groups, direct, users, me }
  // meowmess_known_<user>   — { target: [keys] }
  const CACHE_MAX_MESSAGES = 500; // на диалог (как на сервере)
  const CACHE_MAX_AGE = 7 * 24 * 60 * 60 * 1000; // 7 дней

  function cacheKey(suffix) {
    const user = (state.dialogs.me && state.dialogs.me.user) || Api.user || 'anon';
    return 'meowmess_' + suffix + '_' + user;
  }

  function loadCache() {
    try {
      const dialogsRaw = localStorage.getItem(cacheKey('dialogs'));
      const knownRaw = localStorage.getItem(cacheKey('known'));
      const threadsRaw = localStorage.getItem(cacheKey('threads'));

      if (dialogsRaw) {
        state.dialogs = JSON.parse(dialogsRaw);
      }
      if (knownRaw) {
        const obj = JSON.parse(knownRaw);
        Object.keys(obj).forEach(function (k) {
          state.known[k] = new Set(obj[k]);
        });
      }
      if (threadsRaw) {
        state.threads = JSON.parse(threadsRaw);
        // Восстанавливаем Set'ы known для каждого диалога
        Object.keys(state.threads).forEach(function (target) {
          if (!state.known[target]) state.known[target] = new Set();
          const msgs = state.threads[target];
          // Очистка старых
          if (msgs.length > CACHE_MAX_MESSAGES) {
            state.threads[target] = msgs.slice(-CACHE_MAX_MESSAGES);
          }
          const cutoff = Date.now() - CACHE_MAX_AGE;
          state.threads[target] = state.threads[target].filter(function (m) {
            return Date.parse(m.time) > cutoff;
          });
          state.threads[target].forEach(function (m) {
            state.known[target].add(messageKey(m));
          });
        });
      }
      console.log('[cache] loaded from localStorage');
    } catch (e) {
      console.warn('[cache] load failed:', e);
    }
  }

  function saveCache() {
    try {
      const knownObj = {};
      Object.keys(state.known).forEach(function (k) {
        knownObj[k] = Array.from(state.known[k]);
      });
      localStorage.setItem(cacheKey('dialogs'), JSON.stringify(state.dialogs));
      localStorage.setItem(cacheKey('known'), JSON.stringify(knownObj));
      localStorage.setItem(cacheKey('threads'), JSON.stringify(state.threads));
      console.log('[cache] saved to localStorage');
    } catch (e) {
      console.warn('[cache] save failed:', e);
    }
  }

  function debounceSave() {
    if (state._saveTimer) clearTimeout(state._saveTimer);
    state._saveTimer = setTimeout(saveCache, 300);
  }

  // Загрузка сообщений конкретного диалога из localStorage кэша
  function loadMessagesFromCache(target) {
    try {
      const threadsRaw = localStorage.getItem(cacheKey('threads'));
      if (!threadsRaw) return;
      const threads = JSON.parse(threadsRaw);
      const msgs = threads[target] || [];
      if (!msgs.length) return;
      let clean = msgs;
      if (clean.length > CACHE_MAX_MESSAGES) clean = clean.slice(-CACHE_MAX_MESSAGES);
      const cutoff = Date.now() - CACHE_MAX_AGE;
      clean = clean.filter(function (m) { return Date.parse(m.time) > cutoff; });
      state.threads[target] = clean;
      if (!state.known[target]) state.known[target] = new Set();
      clean.forEach(function (m) { state.known[target].add(messageKey(m)); });
      console.log('[cache] loaded messages for', target, clean.length);
    } catch (e) {
      console.warn('[cache] load messages failed:', e);
    }
  }

  // Сохранение ОДНОГО сообщения (append) — эффективно
  function appendMessageToCache(target, msg) {
    try {
      if (!state.threads[target]) state.threads[target] = [];
      state.threads[target].push(msg);
      if (!state.known[target]) state.known[target] = new Set();
      state.known[target].add(messageKey(msg));
      debounceSave();
      console.log('[cache] appended message to', target);
    } catch (e) {
      console.warn('[cache] append message failed:', e);
    }
  }

  // Сохранение всего диалога (полная замена)
  function saveMessagesToCache(target) {
    try {
      const msgs = state.threads[target];
      if (!msgs || !msgs.length) return;
      debounceSave();
      console.log('[cache] saved', msgs.length, 'messages for', target);
    } catch (e) {
      console.warn('[cache] save messages failed:', e);
    }
  }

  // ------------------------------------------------------- список диалогов
  function allDialogs() {
    const groups = (state.dialogs.groups || []).map(function (group) {
      return {
        id: 'group/' + group.name,
        name: group.name,
        initials: String(group.members ? group.members.length : group.name.length),
        preview: group.last ? (group.last.user + ': ' + group.last.text) : 'Нет сообщений',
        time: group.last ? timeOf(group.last.time) : '',
        unread: group.unread || 0,
        members: group.members || [],
        sortTime: group.last ? (Date.parse(group.last.time) || 0) : 0
      };
    });
    const direct = (state.dialogs.direct || []).map(function (item) {
      return {
        id: 'user/' + item.peer,
        name: item.peer,
        initials: initials(item.peer),
        preview: item.last ? item.last.text : 'Нет сообщений',
        time: item.last ? timeOf(item.last.time) : '',
        unread: item.unread || 0,
        sortTime: item.last ? (Date.parse(item.last.time) || 0) : 0
      };
    });
    return groups.concat(direct).sort(function (a, b) {
      return (b.sortTime || 0) - (a.sortTime || 0);
    });
  }

  function contacts() {
    const me = (state.dialogs.me && state.dialogs.me.user || '').toLowerCase();
    return (state.dialogs.users || [])
      .filter(function (person) { return String(person.user).toLowerCase() !== me; })
      .map(function (person) {
        return {
          id: 'user/' + person.user,
          name: person.user,
          initials: initials(person.user),
          preview: 'личная переписка',
          time: '',
          unread: 0
        };
      });
  }

  function visibleItems() {
    let items;
    if (state.view === 'groups') {
      items = allDialogs().filter(function (item) { return item.id.indexOf('group/') === 0; });
    } else if (state.view === 'contacts') {
      items = contacts();
    } else {
      items = allDialogs();
    }
    const query = state.query.trim().toLowerCase();
    if (!query) return items;
    return items.filter(function (item) {
      return (item.name + ' ' + item.preview).toLowerCase().indexOf(query) !== -1;
    });
  }

  function setListState(name) {
    document.querySelectorAll('[data-list-state]').forEach(function (el) {
      el.hidden = el.dataset.listState !== name;
    });
  }

  function renderList() {
    const items = visibleItems();
    if (!items.length) {
      listEl.innerHTML = '';
      setListState(state.query ? 'empty' : 'empty');
      return;
    }
    listEl.innerHTML = items.map(function (item) {
      const badge = item.unread
        ? '<span class="badge" aria-label="' + item.unread + ' непрочитанных">' + item.unread + '</span>'
        : '';
      return '<li><button class="conv" type="button" data-id="' + esc(item.id) + '" aria-current="' +
        (item.id === state.target) + '">' +
        '<span class="avatar" aria-hidden="true">' + esc(item.initials) + '</span>' +
        '<span class="conv__main"><span class="conv__name">' + esc(item.name) + '</span>' +
        '<span class="conv__preview">' + esc(item.preview) + '</span></span>' +
        '<span class="conv__side"><time class="conv__time">' + esc(item.time) + '</time>' + badge + '</span>' +
        '</button></li>';
    }).join('');
    setListState('full');
  }

  // ------------------------------------------------------------- переписка
  function isAudioName(name) {
    return /\.(webm|ogg|mp3|wav|m4a)$/i.test(String(name || ''));
  }

  function messageHtml(message, index, mine) {
    const time = clockOf(message.time);
    const file = message.file || null;
    let attachment = '';
    if (file && file.id) {
      const url = Api.fileUrl(file.id);
      if (file.image || isImageName(file.name)) {
        attachment = '<a class="msg__photo" href="' + esc(url) + '" target="_blank" rel="noopener" ' +
          'aria-label="Открыть ' + esc(file.name) + '">' +
          '<img class="msg__image" src="' + esc(url) + '" alt="' + esc(file.name) + '" loading="lazy"></a>';
      } else if (file.audio || isAudioName(file.name)) {
        attachment = '<audio class="msg__audio" src="' + esc(url) + '" controls preload="metadata" aria-label="Голосовое сообщение"></audio>';
      } else {
        attachment = '<div class="file">' +
          '<svg class="icon" aria-hidden="true"><use href="#i-file"></use></svg>' +
          '<span class="file__body"><span class="file__name">' + esc(file.name) + '</span>' +
          '<span class="file__size">' + formatSize(file.size) + '</span></span>' +
          '<a class="icon-btn" href="' + esc(url) + '" download="' + esc(file.name) + '" ' +
          'aria-label="Скачать ' + esc(file.name) + '">' +
          '<svg class="icon" aria-hidden="true"><use href="#i-download"></use></svg></a></div>';
      }
    }
    const text = String(message.message || '');
    let statusHtml = '';
    if (message.temp) {
      statusHtml = '<span class="msg__status msg__status--sending" aria-hidden="true">●</span>';
    } else if (message._failed) {
      statusHtml = '<span class="msg__status msg__status--failed" title="Не отправлено. Нажмите для повтора" aria-hidden="true">✕</span>';
    }
    return '<article class="msg ' + (mine ? 'msg--out' : 'msg--in') + (message.temp ? ' msg--sending' : '') + (message._failed ? ' msg--failed' : '') + '" data-mid="' + esc(message.mid || '') + '" style="--i:' + index + '">' +
      '<p class="msg__who">' + esc(mine ? 'вы' : message.user) + '</p>' +
      (text ? '<p class="msg__text">' + esc(text) + '</p>' : '') +
      attachment +
      '<p class="msg__foot"><time class="msg__time">' + esc(time) + '</time>' + statusHtml + '</p>' +
      '</article>';
  }

  function isImageName(name) {
    return /\.(png|jpe?g|gif|webp|bmp|svg)$/i.test(String(name || ''));
  }

  function formatSize(bytes) {
    const n = Number(bytes || 0);
    if (!n) return '';
    if (n < 1024) return n + ' Б';
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' КБ';
    return (n / 1024 / 1024).toFixed(1) + ' МБ';
  }

  function threadState(stateName, content) {
    if (stateName === 'full') {
      threadEl.innerHTML = '<div class="thread__inner">' + content + '</div>';
    } else if (stateName === 'loading') {
      threadEl.innerHTML = '<div class="thread__inner"><div class="skeleton-list" aria-hidden="true">' +
        '<span class="skel-line"></span><span class="skel-line skel-line--short"></span>' +
        '<span class="skel-line"></span></div></div>';
    } else {
      threadEl.innerHTML = '<div class="thread__inner"><div class="state">' + content + '</div></div>';
    }
    threadEl.dataset.threadState = stateName;
  }

  function renderThread(target) {
    const messages = state.threads[target] || [];
    if (!messages.length) {
      threadState('empty', '<p class="state-title">Сообщений пока нет</p>' +
        '<p class="state-line">Напишите первое, когда будете готовы.</p>' +
        '<button class="btn btn--quiet" type="button" data-compose-focus>Написать первое</button>');
      return;
    }
    const me = (state.dialogs.me && state.dialogs.me.user || '').toLowerCase();
    let lastDay = '';
    let html = '';
    messages.forEach(function (item, index) {
      const day = dayOf(item.time);
      if (day && day !== lastDay) {
        html += '<p class="day">' + esc(day) + '</p>';
        lastDay = day;
      }
      html += messageHtml(item, index, String(item.user || '').toLowerCase() === me);
    });
    threadState('full', html);
    threadEl.scrollTop = threadEl.scrollHeight;
  }

  // Добавляет одно сообщение в DOM без полного перерисовки
  function appendMessageToDOM(target, item) {
    if (state.target !== target) return;
    const inner = threadEl.querySelector('.thread__inner');
    if (!inner) return;
    const messages = state.threads[target] || [];
    const index = messages.length - 1;
    const me = (state.dialogs.me && state.dialogs.me.user || '').toLowerCase();
    const mine = String(item.user || '').toLowerCase() === me;
    const day = dayOf(item.time);
    // Проверяем, нужен ли разделитель дня
    let needDay = false;
    if (day) {
      const lastDayEl = inner.querySelector('.day:last-child');
      if (!lastDayEl || lastDayEl.textContent !== day) {
        needDay = true;
      }
    }
    const div = document.createElement('div');
    div.innerHTML = (needDay ? '<p class="day">' + esc(day) + '</p>' : '') +
      messageHtml(item, index, mine);
    // Берём первый элемент (article.msg) и вставляем
    const nodes = Array.from(div.childNodes);
    nodes.forEach(function (node) {
      if (node.nodeType === 1) inner.appendChild(node);
    });
    threadEl.scrollTop = threadEl.scrollHeight;
  }

  function signature(item) {
    return [String(item.user || '').toLowerCase(),
            item.time,
            String(item.message || '')].join('|');
  }

  function appendMessage(target, item) {
    if (!state.known[target]) state.known[target] = new Set();
    const key = messageKey(item);
    if (state.known[target].has(key)) return false;
    const sig = signature(item);
    // Эхо сервера и оптимистичная отправка могут прийти с разными mid —
    // сверяем ещё и сигнатуру (кто/когда/что), чтобы не показать дубль.
    const existing = state.threads[target] || [];
    if (existing.some(function (m) { return signature(m) === sig; })) {
      state.known[target].add(key);
      return false;
    }
    // Поиск существующего оптимистичного сообщения по user+message+message2
    // (без учёта времени, т.к. сервер генерирует своё время).
    const existingIdx = existing.findIndex(function (m) {
      return String(m.user || '').toLowerCase() === String(item.user || '').toLowerCase()
          && String(m.message || '') === String(item.message || '')
          && String(m.message2 || '') === String(item.message2 || '');
    });
    if (existingIdx >= 0) {
      // Обновляем оптимистичное сообщение данными с сервера
      const old = existing[idx];
      const updated = Object.assign({}, old, item);
      delete item.temp;
      delete item._failed;
      state.threads[target][idx] = updated;
      state.known[target].add(key);
      state.known[target].add(messageKey(updated));
      debounceSave();
      appendMessageToCache(target, updated);
      renderThread(target);
      return false;
    }
    state.known[target].add(key);
    if (!state.threads[target]) state.threads[target] = [];
    state.threads[target].push(item);
    debounceSave();
    appendMessageToCache(target, item); // мгновенный append одного сообщения
    return true;
  }

  async function openThread(target) {
    state.target = target;
    const name = targetName(target);
    const kind = targetKind(target);
    titleEl.textContent = name;
    avatarEl.textContent = kind === 'group' ? String(name.length) : initials(name);
    const group = (state.dialogs.groups || []).find(function (item) { return item.name === name; });
    if (kind === 'group' && group) {
      threadEl.dataset.kind = 'group';
      metaEl.textContent = (group.members || []).length + ' участников';
      membersBtn.hidden = false;
      membersList.innerHTML = (group.members || []).map(function (member, index) {
        return '<li class="member" style="--i:' + index + '">' +
          '<span class="avatar avatar--mini" aria-hidden="true">' + esc(initials(member)) + '</span>' +
          esc(member) + '</li>';
      }).join('');
    } else {
      threadEl.dataset.kind = 'private';
      metaEl.textContent = 'личная переписка';
      membersBtn.hidden = true;
      membersList.innerHTML = '';
    }
    membersPanel.hidden = true;
    membersBtn.setAttribute('aria-expanded', 'false');

    renderList();

    // 1. Загрузка сообщений из кэша localStorage (мгновенно)
    const hadCache = !!state.threads[target] && state.threads[target].length > 0;
    await loadMessagesFromCache(target);
    renderThread(target);

    // 2. Фоновая загрузка с сервера — не стираем кэш, не показываем спиннер,
    // если уже есть что показать. Новые сообщения добавляются через appendMessage
    // с автоматической дедупликацией.
    const data = await Api.history(target, 100);
    if (state.target !== target) return;
    if (!data.ok) {
      console.warn('[history] failed:', data.detail || data.error);
      return;
    }
    const serverMessages = data.messages || [];
    let added = 0;
    serverMessages.forEach(function (item) {
      if (appendMessage(target, item)) added += 1;
    });
    if (added > 0 || !hadCache) {
      renderThread(target);
    }
    await saveMessagesToCache(target);
    debounceSave();

    if (window.matchMedia('(max-width: 60rem)').matches) {
      app.dataset.view = 'chat';
      backBtn.focus();
    } else {
      const active = listEl.querySelector('[data-id="' + CSS.escape(target) + '"]');
      if (active) active.focus();
    }
  }

  // Сводка по диалогу из其内容 — чтобы список обновлялся сразу при приходе
  // сообщения, без переоткрытия чата.
  function branchOf(target) {
    const idx = String(target || '').indexOf('/');
    if (idx < 0) return { kind: 'user', name: String(target) };
    return { kind: String(target).slice(0, idx), name: String(target).slice(idx + 1) };
  }

  function setPreview(target, item) {
    const branch = branchOf(target);
    const text = String(item.message || '');
    const preview = branch.kind === 'group'
      ? String(item.user || '') + ': ' + text
      : text;
    let found = null;
    if (branch.kind === 'group') {
      found = (state.dialogs.groups || []).find(function (g) {
        return String(g.name).toLowerCase() === branch.name.toLowerCase();
      });
    } else {
      found = (state.dialogs.direct || []).find(function (d) {
        return String(d.peer).toLowerCase() === branch.name.toLowerCase();
      });
    }
    if (!found) {
      // Новый собеседник — добавляем в список, чтобы диалог появился сразу.
      if (branch.kind === 'user') {
        found = { peer: branch.name, unread: 0, last: null };
        (state.dialogs.direct = state.dialogs.direct || []).push(found);
      }
    }
    if (found) {
      found.last = { user: item.user, text: text.slice(0, 160), time: item.time };
      const me = (state.dialogs.me && state.dialogs.me.user || '').toLowerCase();
      if (String(item.user || '').toLowerCase() !== me) {
        found.unread = (found.unread || 0) + 1;
      }
      debounceSave();
    }
  }

  // ------------------------------------------------------------- опрос inbox
  async function pollInbox() {
    if (!Api.isLogged()) return;
    const data = await Api.inbox();
    if (!data.ok) return;
    const items = data.messages || [];
    if (!items.length) return;

    items.forEach(function (item) {
      const target = String(item.message2 || '');
      if (!target) return;
      setPreview(target, item);
      const added = appendMessage(target, item);
      if (added && state.target === target) {
        appendMessageToDOM(target, item);
      }
    });
    // Список обновляем сразу — preview и badge меняются без повторного
    // нажатия на чат.
    renderList();
    debounceSave();
    state.ticks += 1;
    if (state.ticks % 5 === 0) await loadDialogs();
  }

  async function loadDialogs() {
    const data = await Api.dialogs();
    if (!data.ok) {
      if (data.error === 'unauthorized') return;
      setListState('error');
      if (listError) listError.textContent = data.detail || 'Сервер не отвечает. Проверьте адрес и подключение.';
      return;
    }
    state.dialogs = data;
    const me = data.me || {};
    if (accountName) accountName.textContent = me.user || Api.user;
    if (accountAvatar) accountAvatar.textContent = initials(me.user || Api.user);
    setListState('full');
    renderList();
    debounceSave();
  }

  function startPolling() {
    stopPolling();
    state.pollTimer = window.setInterval(function () { pollInbox(); }, 1000);
  }

  function stopPolling() {
    if (state.pollTimer) window.clearInterval(state.pollTimer);
    state.pollTimer = null;
  }

  // ------------------------------------------------------------------ вход
  function showGate(message) {
    gate.hidden = false;
    app.hidden = true;
    stopPolling();
    if (message) {
      authError.hidden = false;
      authError.textContent = message;
    }
  }

  async function showApp() {
    gate.hidden = true;
    app.hidden = false;
    await loadCache(); // загружаем кэш перед рендером
    renderList(); // мгновенный рендер из кэша
    loadDialogs();
    startPolling();
  }

  function setAuthMode(mode) {
    state.authMode = mode;
    authTabs.forEach(function (tab) {
      const active = tab.dataset.authTab === mode;
      tab.setAttribute('aria-selected', String(active));
      tab.tabIndex = active ? 0 : -1;
    });
    authSubmit.textContent = mode === 'register' ? 'Зарегистрироваться' : 'Войти';
    const password = authForm.querySelector('[name="password"]');
    if (password) password.setAttribute('autocomplete', mode === 'register' ? 'new-password' : 'current-password');
    authError.hidden = true;
  }

  async function submitAuth(event) {
    event.preventDefault();
    const user = authForm.querySelector('[name="user"]').value.trim();
    const password = authForm.querySelector('[name="password"]').value;
    const api = apiInput.value.trim();
    authError.hidden = true;

    if (!user || !password) {
      authError.hidden = false;
      authError.textContent = 'Ник и пароль обязательны.';
      return;
    }
    Api.setBase(api);
    authSubmit.disabled = true;
    authSubmit.textContent = 'Проверяем…';
    const data = state.authMode === 'register'
      ? await Api.register(user, password)
      : await Api.login(user, password);
    authSubmit.disabled = false;
    setAuthMode(state.authMode);

    if (!data.ok) {
      authError.hidden = false;
      const detail = data.detail ? ' — ' + data.detail : '';
      authError.textContent = (data.error || 'Не удалось войти') + detail;
      return;
    }
    showApp();
  }

  // ------------------------------------------------------------- отправка
  async function sendMessage(event) {
    event.preventDefault();
    const text = textEl.value.trim();
    const file = state.pendingFile;
    if (!text && !file) {
      textEl.setAttribute('aria-invalid', 'true');
      textEl.focus();
      return;
    }
    textEl.removeAttribute('aria-invalid');
    if (!state.target) return;

    const target = state.target;
    let attachment = null;
    if (file) {
      const uploaded = await Api.upload(file, target);
      if (!uploaded.ok) {
        textEl.setAttribute('aria-invalid', 'true');
        textEl.title = 'Файл не загружен: ' + (uploaded.detail || uploaded.error || 'ошибка');
        textEl.focus();
        return;
      }
      attachment = uploaded.file;
    }

    // Оптимистичная отправка: показываем сообщение сразу, сервер ответит в фоне
    const tempMid = 'temp-' + Date.now() + '-' + Math.random().toString(16).slice(2);
    const tempSent = {
      user: Api.user,
      message: text || (file ? '📎 ' + file.name : ''),
      time: new Date().toISOString(),
      message2: target,
      mid: tempMid,
      file: attachment,
      temp: true
    };
    if (appendMessage(target, tempSent)) appendMessageToDOM(target, tempSent);
    setPreview(target, tempSent);
    clearAttachment();
    textEl.value = '';
    textEl.title = '';
    growComposer();
    textEl.focus();

    // Отправляем на сервер в фоне (не блокируем интерфейс)
    Api.send(target, text || (file ? '📎 ' + file.name : ''), tempMid, attachment)
      .then(function (data) {
        if (!data.ok) {
          // Сервер вернул ошибку — помечаем сообщение как неотправленное
          const msgEl = document.querySelector('.msg[style*="--i"]'); // не ищем, просто помечаем
          // Находим наше временное сообщение по mid
          const threads = state.threads[target];
          if (threads) {
            const idx = threads.findIndex(function (m) { return m.mid === tempMid; });
            if (idx >= 0) {
              threads[idx]._failed = true;
              renderThread(target);
            }
          }
          textEl.title = 'Не отправлено: ' + (data.error || 'ошибка сервера');
          return;
        }
        // Сервер принял — обновляем сообщение (меняем mid, time, убираем temp)
        const received = data.message || {};
        const threads = state.threads[target];
        if (threads) {
          const idx = threads.findIndex(function (m) { return m.mid === tempMid; });
          if (idx >= 0) {
            threads[idx].mid = received.mid || Api.lastMid;
            threads[idx].time = received.time || new Date().toISOString();
            threads[idx].message = received.message !== undefined ? received.message : threads[idx].message;
            threads[idx].file = received.file || threads[idx].file;
            delete threads[idx].temp;
            state.known[target].add(messageKey(threads[idx]));
            renderThread(target);
          }
        }
      })
      .catch(function (err) {
        console.error('[send] network error:', err);
        const threads = state.threads[target];
        if (threads) {
          const idx = threads.findIndex(function (m) { return m.mid === tempMid; });
          if (idx >= 0) {
            threads[idx]._failed = true;
            renderThread(target);
          }
        }
        textEl.title = 'Не отправлено: сеть';
      });
  }

  // ------------------------------------------------------- вложения
  function clearAttachment() {
    state.pendingFile = null;
    fileInput.value = '';
    attachPreview.hidden = true;
    attachImage.hidden = true;
    try {
      if (attachImage.src) URL.revokeObjectURL(attachImage.src);
    } catch (e) {}
    attachImage.removeAttribute('src');
    attachName.textContent = '';
  }

  function isImageFile(file) {
    if (file.type && file.type.startsWith('image/')) return true;
    return /\.(png|jpe?g|gif|webp|bmp|svg)$/i.test(file.name);
  }

  function showAttachment(file) {
    state.pendingFile = file;
    attachPreview.hidden = false;
    attachName.textContent = file.name + ' · ' + formatSize(file.size);
    const isImage = isImageFile(file);
    if (isImage) {
      try {
        if (attachImage.src) URL.revokeObjectURL(attachImage.src);
      } catch (e) {}
      attachImage.src = URL.createObjectURL(file);
      attachImage.hidden = false;
    } else {
      attachImage.hidden = true;
    }
    textEl.focus();
  }

  // ------------------------------------------------------- голосовые сообщения
  let mediaRecorder = null;
  let audioChunks = [];
  let recordTimer = null;
  let recordSeconds = 0;

  const voiceRecorderEl = document.querySelector('[data-voice-recorder]');
  const composerBoxEl = document.querySelector('[data-composer-box]');
  const recordTimeEl = document.querySelector('[data-record-time]');
  const voiceCancelBtn = document.querySelector('[data-voice-cancel]');
  const voiceStopBtn = document.querySelector('[data-voice-stop]');
  const voiceMicBtn = document.querySelector('[data-action="voice"]');

  function startVoiceRecording() {
    if (!state.target) return;
    navigator.mediaDevices.getUserMedia({ audio: true })
      .then(function (stream) {
        mediaRecorder = new MediaRecorder(stream, { mimeType: 'audio/webm;codecs=opus' });
        audioChunks = [];
        mediaRecorder.ondataavailable = function (e) { if (e.data.size) audioChunks.push(e.data); };
        mediaRecorder.onstop = function () {
          const blob = new Blob(audioChunks, { type: 'audio/webm;codecs=opus' });
          const file = new File([blob], 'voice-' + Date.now() + '.webm', { type: 'audio/webm' });
          showAttachment(file);
          stream.getTracks().forEach(function (t) { t.stop(); });
        };
        mediaRecorder.start(100);

        // UI: показываем визуализатор, скрываем поле ввода
        voiceRecorderEl.hidden = false;
        composerBoxEl.classList.add('hidden');
        voiceMicBtn.setAttribute('aria-pressed', 'true');
        // Small delay to ensure element is visible before animation starts
        setTimeout(function () {
          voiceRecorderEl.classList.add('recording');
        }, 0);

        recordSeconds = 0;
        updateRecordTime();
        recordTimer = setInterval(updateRecordTime, 1000);
      })
      .catch(function (err) {
        console.error('Voice recording failed:', err);
        alert('Не удалось получить доступ к микрофону: ' + err.message);
      });
  }

  function stopVoiceRecording() {
    if (mediaRecorder && mediaRecorder.state !== 'inactive') {
      mediaRecorder.stop();
    }
    clearInterval(recordTimer);
    recordTimer = null;
    hideVoiceRecorder();
  }

  function cancelVoiceRecording() {
    if (mediaRecorder && mediaRecorder.state !== 'inactive') {
      mediaRecorder.stop();
      audioChunks = [];
    }
    clearInterval(recordTimer);
    recordTimer = null;
    hideVoiceRecorder();
  }

  function hideVoiceRecorder() {
    voiceRecorderEl.hidden = true;
    voiceRecorderEl.classList.remove('recording');
    composerBoxEl.classList.remove('hidden');
    voiceMicBtn.setAttribute('aria-pressed', 'false');
    recordSeconds = 0;
    if (recordTimeEl) recordTimeEl.textContent = '0:00';
  }

  function updateRecordTime() {
    recordSeconds += 1;
    const m = Math.floor(recordSeconds / 60);
    const s = recordSeconds % 60;
    if (recordTimeEl) recordTimeEl.textContent = m + ':' + (s < 10 ? '0' : '') + s;
  }

  // Обработчики кнопок голосового рекордера
  if (voiceCancelBtn) {
    voiceCancelBtn.addEventListener('click', function (e) {
      e.preventDefault();
      cancelVoiceRecording();
    });
  }
  if (voiceStopBtn) {
    voiceStopBtn.addEventListener('click', function (e) {
      e.preventDefault();
      stopVoiceRecording();
    });
  }

  // ===========================================================================
  // Context Menu — контекстные меню
  // ===========================================================================
  let contextMenuEl = null;
  let contextTarget = null; // { type: 'group'|'message'|'direct', data: ... }

  function createContextMenu() {
    if (contextMenuEl) return contextMenuEl;
    contextMenuEl = document.createElement('div');
    contextMenuEl.className = 'context-menu';
    contextMenuEl.setAttribute('role', 'menu');
    contextMenuEl.hidden = true;
    document.body.appendChild(contextMenuEl);
    // Закрытие по клику вне
    document.addEventListener('click', function (e) {
      if (contextMenuEl && !contextMenuEl.hidden && !contextMenuEl.contains(e.target)) {
        closeContextMenu();
      }
    });
    // Закрытие по Escape
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && contextMenuEl && !contextMenuEl.hidden) {
        closeContextMenu();
      }
    });
    return contextMenuEl;
  }

  function closeContextMenu() {
    if (contextMenuEl) {
      contextMenuEl.hidden = true;
      contextMenuEl.innerHTML = '';
      contextTarget = null;
    }
  }

  function showContextMenu(x, y, items) {
    const menu = createContextMenu();
    menu.innerHTML = '';
    items.forEach(function (item) {
      if (item === 'separator') {
        const sep = document.createElement('div');
        sep.className = 'context-menu__separator';
        sep.setAttribute('role', 'separator');
        menu.appendChild(sep);
        return;
      }
      const btn = document.createElement('button');
      btn.className = 'context-menu__item' + (item.danger ? ' context-menu__item--danger' : '');
      btn.setAttribute('role', 'menuitem');
      btn.tabIndex = -1;
      if (item.icon) {
        const icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
        icon.classList.add('context-menu__icon');
        icon.setAttribute('aria-hidden', 'true');
        icon.innerHTML = '<use href="#' + item.icon + '"></use>';
        btn.appendChild(icon);
      }
      const span = document.createElement('span');
      span.textContent = item.label;
      btn.appendChild(span);
      btn.addEventListener('click', function () {
        if (item.action) item.action(contextTarget);
        closeContextMenu();
      });
      menu.appendChild(btn);
    });
    menu.hidden = false;
    // Позиционирование с учётом границ экрана
    const rect = menu.getBoundingClientRect();
    let left = x;
    let top = y;
    if (left + rect.width > window.innerWidth - 8) left = window.innerWidth - rect.width - 8;
    if (top + rect.height > window.innerHeight - 8) top = window.innerHeight - rect.height - 8;
    menu.style.left = left + 'px';
    menu.style.top = top + 'px';
    // Фокус на первый элемент
    const firstItem = menu.querySelector('.context-menu__item');
    if (firstItem) firstItem.focus();
  }

  // Контекстное меню для групп в списке
  function getGroupContextItems(groupName) {
    const me = (state.dialogs.me && state.dialogs.me.user || '').toLowerCase();
    const group = (state.dialogs.groups || []).find(g => g.name === groupName);
    const isOwner = group && group.owner && group.owner.toLowerCase() === me;
    const items = [
      { label: 'Открыть', icon: 'i-chevron', action: function (ctx) { openThread('group/' + groupName); } },
      { label: 'Участники', icon: 'i-out', action: function (ctx) { openThread('group/' + groupName); membersBtn.click(); } },
    ];
    if (isOwner) {
      items.push('separator');
      items.push({ label: 'Переименовать', icon: 'i-file', action: function (ctx) { renameGroup(groupName); } });
      items.push({ label: 'Удалить группу', icon: 'i-close', danger: true, action: function (ctx) { deleteGroup(groupName); } });
    }
    items.push('separator');
    items.push({ label: 'Очистить историю', icon: 'i-file', action: function (ctx) { clearGroupHistory(groupName); } });
    items.push({ label: 'Покинуть группу', icon: 'i-out', danger: true, action: function (ctx) { leaveGroup(groupName); } });
    return items;
  }

  // Контекстное меню для личных чатов в списке
  function getDirectContextItems(peer) {
    return [
      { label: 'Открыть', icon: 'i-chevron', action: function (ctx) { openThread('user/' + peer); } },
      'separator',
      { label: 'Очистить историю', icon: 'i-file', action: function (ctx) { clearDirectHistory(peer); } },
      { label: 'Удалить чат', icon: 'i-close', danger: true, action: function (ctx) { deleteDirectChat(peer); } },
    ];
  }

  // Контекстное меню для сообщений в чате
  function getMessageContextItems(message, target) {
    const mine = String(message.user || '').toLowerCase() === ((state.dialogs.me && state.dialogs.me.user || '').toLowerCase());
    const items = [
      { label: 'Ответить', icon: 'i-back', action: function (ctx) { replyToMessage(message, target); } },
      { label: 'Переслать', icon: 'i-send', action: function (ctx) { forwardMessage(message); } },
    ];
    if (message.file) {
      items.push('separator');
      items.push({ label: 'Сохранить файл', icon: 'i-download', action: function (ctx) { saveMessageFile(message); } });
    }
    items.push('separator');
    if (mine) {
      items.push({ label: 'Редактировать', icon: 'i-file', action: function (ctx) { editMessage(message, target); } });
      items.push({ label: 'Удалить у всех', icon: 'i-close', danger: true, action: function (ctx) { deleteMessage(message, target, true); } });
    } else {
      items.push({ label: 'Удалить у себя', icon: 'i-close', danger: true, action: function (ctx) { deleteMessage(message, target, false); } });
    }
    return items;
  }

  // Действия контекстного меню (заглушки — реализуются по мере необходимости)
  function renameGroup(name) {
    const newName = prompt('Новое название группы:', name);
    if (newName && newName.trim() !== name) {
      // TODO: API для переименования
      alert('Переименование групп будет в следующем обновлении');
    }
  }

  function deleteGroup(name) {
    if (confirm('Удалить группу "' + name + '"? Это действие необратимо.')) {
      // TODO: API для удаления группы
      alert('Удаление групп будет в следующем обновлении');
    }
  }

  function leaveGroup(name) {
    if (confirm('Покинуть группу "' + name + '"?')) {
      // TODO: API для выхода из группы
      alert('Выход из групп будет в следующем обновлении');
    }
  }

  async function clearGroupHistory(name) {
    if (!confirm('Очистить историю группы "' + name + '"?')) return;
    const target = 'group/' + name;
    // Сначала очищаем на сервере
    try {
      const data = await Api.clearGroupHistory(name);
      if (!data.ok) {
        alert('Не удалось очистить историю: ' + (data.detail || data.error || 'ошибка'));
        return;
      }
    } catch (e) {
      alert('Не удалось очистить историю: ' + e.message);
      return;
    }
    // Только после успеха сервера — очищаем локальный кэш
    state.threads[target] = [];
    state.known[target] = new Set();
    renderThread(target);
    await saveMessagesToCache(target);
    debounceSave();
    // Обновляем preview в списке диалогов
    const group = (state.dialogs.groups || []).find(function (g) { return g.name === name; });
    if (group) {
      group.last = null;
      renderList();
    }
  }

  async function clearDirectHistory(peer) {
    if (!confirm('Очистить историю с ' + peer + '?')) return;
    const target = 'user/' + peer;
    // Сначала очищаем на сервере
    try {
      const data = await Api.clearDirectHistory(peer);
      if (!data.ok) {
        alert('Не удалось очистить историю: ' + (data.detail || data.error || 'ошибка'));
        return;
      }
    } catch (e) {
      alert('Не удалось очистить историю: ' + e.message);
      return;
    }
    // Только после успеха сервера — очищаем локальный кэш
    state.threads[target] = [];
    state.known[target] = new Set();
    renderThread(target);
    await saveMessagesToCache(target);
    debounceSave();
    // Обновляем preview в списке диалогов
    const direct = (state.dialogs.direct || []).find(function (d) { return d.peer === peer; });
    if (direct) {
      direct.last = null;
      renderList();
    }
  }

  function deleteDirectChat(peer) {
    if (confirm('Удалить чат с ' + peer + '? История исчезнет из списка.')) {
      // Удаляем из списка диалогов
      state.dialogs.direct = (state.dialogs.direct || []).filter(d => d.peer !== peer);
      state.threads['user/' + peer] = [];
      state.known['user/' + peer] = new Set();
      renderList();
      if (state.target === 'user/' + peer) {
        state.target = null;
        renderThread(null);
      }
      debounceSave();
      // TODO: API для удаления на сервере
    }
  }

  function replyToMessage(message, target) {
    // TODO: реализовать ответ на сообщение
    textEl.value = '> ' + message.user + ': ' + message.message + '\n';
    growComposer();
    textEl.focus();
  }

  function forwardMessage(message) {
    // TODO: реализовать пересылку
    alert('Пересылка сообщений будет в следующем обновлении');
  }

  function saveMessageFile(message) {
    if (message.file && message.file.id) {
      const url = Api.fileUrl(message.file.id);
      const a = document.createElement('a');
      a.href = url;
      a.download = message.file.name;
      a.click();
    }
  }

  function editMessage(message, target) {
    // TODO: реализовать редактирование
    alert('Редактирование сообщений будет в следующем обновлении');
  }

  function deleteMessage(message, target, forAll) {
    const text = forAll ? 'Удалить сообщение у всех участников?' : 'Удалить сообщение только у себя?';
    if (confirm(text)) {
      // TODO: API для удаления
      alert('Удаление сообщений будет в следующем обновлении');
    }
  }

  // ------------------------------------------------------- создание группы
  function openGroupModal() {
    groupModal.hidden = false;
    groupError.hidden = true;
    groupInput.value = '';
    groupInput.focus();
  }

  function closeGroupModal() {
    groupModal.hidden = true;
  }

  async function submitGroup(event) {
    event.preventDefault();
    const name = groupInput.value.trim();
    if (!name) return;
    groupError.hidden = true;
    const data = await Api.createGroup(name);
    if (!data.ok) {
      groupError.hidden = false;
      groupError.textContent = (data.error || 'не удалось') + (data.detail ? ' — ' + data.detail : '');
      return;
    }
    closeGroupModal();
    await loadDialogs();
    openThread('group/' + name);
  }

  // ------------------------------------------------------- настройки группы
  const groupSettingsModal = document.querySelector('[data-group-settings-modal]');
  const groupSettingsAvatar = document.querySelector('[data-group-settings-avatar]');
  const groupSettingsAvatarInput = document.querySelector('[data-group-settings-avatar-input]');
  const groupSettingsNameInput = document.querySelector('[data-group-settings-name]');
  const groupSettingsSubtitle = document.querySelector('[data-group-settings-subtitle]');
  const groupSettingsMembers = document.querySelector('[data-group-settings-members]');
  const groupSettingsAddMemberBtn = document.querySelector('[data-group-settings-add-member]');
  const groupSettingsDeleteBtn = document.querySelector('[data-group-settings-delete]');
  const groupSettingsCloseBtn = document.querySelector('[data-group-settings-close]');

  let currentGroupSettings = null; // { name, owner, members: [{user, isOwner}] }

  function openGroupSettingsModal(groupName) {
    const group = (state.dialogs.groups || []).find(g => g.name === groupName);
    if (!group) return;
    currentGroupSettings = {
      name: group.name,
      owner: group.owner,
      members: (group.members || []).map(m => ({ user: m, isOwner: m === group.owner }))
    };
    const me = (state.dialogs.me && state.dialogs.me.user || '').toLowerCase();
    const isOwner = group.owner && group.owner.toLowerCase() === me;

    // Заполняем UI
    groupSettingsAvatar.textContent = group.name.length > 0 ? group.name[0].toUpperCase() : '—';
    groupSettingsNameInput.value = group.name;
    groupSettingsSubtitle.textContent = isOwner ? 'Вы — создатель группы' : `Создатель: ${group.owner}`;
    renderGroupSettingsMembers();

    // Показываем/скрываем кнопки управления в зависимости от прав
    groupSettingsNameInput.readOnly = !isOwner;
    groupSettingsAvatarInput.style.display = isOwner ? 'block' : 'none';
    groupSettingsAddMemberBtn.style.display = isOwner ? 'inline-flex' : 'none';
    groupSettingsDeleteBtn.style.display = isOwner ? 'inline-flex' : 'none';

    groupSettingsModal.hidden = false;
    groupSettingsNameInput.focus();
  }

  function closeGroupSettingsModal() {
    groupSettingsModal.hidden = true;
    currentGroupSettings = null;
  }

  function renderGroupSettingsMembers() {
    if (!currentGroupSettings) return;
    const me = (state.dialogs.me && state.dialogs.me.user || '').toLowerCase();
    const isOwner = currentGroupSettings.owner && currentGroupSettings.owner.toLowerCase() === me;

    groupSettingsMembers.innerHTML = currentGroupSettings.members.map((member, index) => {
      const isMe = member.user.toLowerCase() === me;
      const isMemberOwner = member.isOwner;
      return '<li class="group-settings__member" data-member="' + esc(member.user) + '">' +
        '<span class="avatar avatar--mini group-settings__member-avatar" aria-hidden="true">' + esc(initials(member.user)) + '</span>' +
        '<span class="group-settings__member-name">' + esc(member.user) + (isMe ? ' (вы)' : '') + '</span>' +
        (isMemberOwner ? '<span class="group-settings__member-role">Создатель</span>' : '') +
        (isOwner && !isMemberOwner && !isMe ?
          '<button class="group-settings__member-remove" type="button" data-member-remove aria-label="Удалить ' + esc(member.user) + '">' +
            '<svg class="icon icon--tiny" aria-hidden="true"><use href="#i-close"></use></svg>' +
          '</button>' : '') +
        '</li>';
    }).join('');
  }

  async function updateGroupName(newName) {
    if (!currentGroupSettings) return;
    const trimmed = newName.trim();
    if (!trimmed || trimmed === currentGroupSettings.name) return;

    const data = await Api.renameGroup(currentGroupSettings.name, trimmed);
    if (!data.ok) {
      groupSettingsNameInput.value = currentGroupSettings.name;
      alert('Не удалось переименовать: ' + (data.detail || data.error || 'ошибка'));
      return;
    }
    currentGroupSettings.name = trimmed;
    groupSettingsAvatar.textContent = trimmed.length > 0 ? trimmed[0].toUpperCase() : '—';
    // Обновляем в списке диалогов
    const groupInList = (state.dialogs.groups || []).find(g => g.name === currentGroupSettings.name);
    if (groupInList) groupInList.name = trimmed;
    // Обновляем заголовок чата, если это текущий чат
    if (state.target === 'group/' + currentGroupSettings.name) {
      titleEl.textContent = trimmed;
      avatarEl.textContent = trimmed.length;
    }
    renderList();
    debounceSave();
  }

  async function removeGroupMember(memberName) {
    if (!currentGroupSettings || !confirm('Удалить ' + memberName + ' из группы?')) return;

    const data = await Api.removeGroupMember(currentGroupSettings.name, memberName);
    if (!data.ok) {
      alert('Не удалось удалить: ' + (data.detail || data.error || 'ошибка'));
      return;
    }
    currentGroupSettings.members = currentGroupSettings.members.filter(m => m.user !== memberName);
    renderGroupSettingsMembers();
    // Обновляем участников в текущем чате
    const groupInList = (state.dialogs.groups || []).find(g => g.name === currentGroupSettings.name);
    if (groupInList) groupInList.members = currentGroupSettings.members.map(m => m.user);
    if (state.target === 'group/' + currentGroupSettings.name) {
      metaEl.textContent = groupInList.members.length + ' участников';
      membersList.innerHTML = groupInList.members.map((m, i) =>
        '<li class="member" style="--i:' + i + '">' +
          '<span class="avatar avatar--mini" aria-hidden="true">' + esc(initials(m)) + '</span>' +
          esc(m) + '</li>'
      ).join('');
    }
    renderList();
    debounceSave();
  }

  async function addGroupMember() {
    if (!currentGroupSettings) return;
    const peer = prompt('Ник пользователя для добавления:');
    if (!peer) return;

    const data = await Api.addGroupMember(currentGroupSettings.name, peer);
    if (!data.ok) {
      alert('Не удалось добавить: ' + (data.detail || data.error || 'ошибка'));
      return;
    }
    currentGroupSettings.members.push({ user: peer, isOwner: false });
    renderGroupSettingsMembers();
    // Обновляем в списке
    const groupInList = (state.dialogs.groups || []).find(g => g.name === currentGroupSettings.name);
    if (groupInList) groupInList.members = currentGroupSettings.members.map(m => m.user);
    if (state.target === 'group/' + currentGroupSettings.name) {
      metaEl.textContent = groupInList.members.length + ' участников';
      membersList.innerHTML = groupInList.members.map((m, i) =>
        '<li class="member" style="--i:' + i + '">' +
          '<span class="avatar avatar--mini" aria-hidden="true">' + esc(initials(m)) + '</span>' +
          esc(m) + '</li>'
      ).join('');
    }
    renderList();
    debounceSave();
  }

  async function deleteGroup() {
    if (!currentGroupSettings) return;
    const confirmText = 'Удалить группу "' + currentGroupSettings.name + '"?\nЭто действие необратимо. Все сообщения будут удалены.';
    if (!confirm(confirmText)) return;
    if (!confirm('Вы уверены? Группа будет удалена навсегда.')) return;

    const data = await Api.deleteGroup(currentGroupSettings.name);
    if (!data.ok) {
      alert('Не удалось удалить: ' + (data.detail || data.error || 'ошибка'));
      return;
    }
    // Удаляем из списка диалогов
    state.dialogs.groups = (state.dialogs.groups || []).filter(g => g.name !== currentGroupSettings.name);
    state.threads['group/' + currentGroupSettings.name] = [];
    state.known['group/' + currentGroupSettings.name] = new Set();
    closeGroupSettingsModal();
    if (state.target === 'group/' + currentGroupSettings.name) {
      state.target = null;
      renderThread(null);
    }
    renderList();
    debounceSave();
    saveMessagesToCache('group/' + currentGroupSettings.name); // сохранить пустой массив
    await loadDialogs();
  }

  async function uploadGroupAvatar(file) {
    if (!currentGroupSettings) return;
    // TODO: API для загрузки аватара группы
    // Пока просто обновляем локально
    const reader = new FileReader();
    reader.onload = function (e) {
      groupSettingsAvatar.style.backgroundImage = 'url(' + e.target.result + ')';
      groupSettingsAvatar.style.backgroundSize = 'cover';
      groupSettingsAvatar.style.backgroundPosition = 'center';
      groupSettingsAvatar.textContent = '';
    };
    reader.readAsDataURL(file);
  }

  // Обработчики событий модалки настроек
  if (groupSettingsCloseBtn) {
    groupSettingsCloseBtn.addEventListener('click', closeGroupSettingsModal);
  }
  if (groupSettingsModal) {
    groupSettingsModal.addEventListener('click', function (e) {
      if (e.target === groupSettingsModal) closeGroupSettingsModal();
    });
  }
  if (groupSettingsNameInput) {
    groupSettingsNameInput.addEventListener('blur', function () {
      updateGroupName(groupSettingsNameInput.value);
    });
    groupSettingsNameInput.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') {
        e.preventDefault();
        groupSettingsNameInput.blur();
      }
    });
  }
  if (groupSettingsAvatarInput) {
    groupSettingsAvatarInput.addEventListener('change', function () {
      if (this.files[0]) uploadGroupAvatar(this.files[0]);
      this.value = '';
    });
  }
  if (groupSettingsAddMemberBtn) {
    groupSettingsAddMemberBtn.addEventListener('click', addGroupMember);
  }
  if (groupSettingsDeleteBtn) {
    groupSettingsDeleteBtn.addEventListener('click', deleteGroup);
  }
  // Делегирование для кнопок удаления участников
  if (groupSettingsMembers) {
    groupSettingsMembers.addEventListener('click', function (e) {
      const btn = e.target.closest('[data-member-remove]');
      if (!btn) return;
      const li = btn.closest('[data-member]');
      if (!li) return;
      const memberName = li.dataset.member;
      removeGroupMember(memberName);
    });
  }

  // ------------------------------------------------------------- события
  function growComposer() {
    textEl.style.height = 'auto';
    textEl.style.height = textEl.scrollHeight + 'px';
  }
  textEl.addEventListener('input', growComposer);
  textEl.addEventListener('keydown', function (event) {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      document.querySelector('[data-compose]').requestSubmit();
    }
  });

  listEl.addEventListener('click', function (event) {
    const button = event.target.closest('[data-id]');
    if (button) openThread(button.dataset.id);
  });

  // Контекстное меню для списка чатов (правый клик)
  listEl.addEventListener('contextmenu', function (event) {
    const button = event.target.closest('[data-id]');
    if (!button) return;
    event.preventDefault();
    event.stopPropagation();
    const targetId = button.dataset.id;
    const kind = targetKind(targetId);
    const name = targetName(targetId);
    contextTarget = { type: kind, id: targetId, name: name };
    if (kind === 'group') {
      showContextMenu(event.clientX, event.clientY, getGroupContextItems(name));
    } else {
      showContextMenu(event.clientX, event.clientY, getDirectContextItems(name));
    }
  }, true);

  searchInput.addEventListener('input', function () {
    state.query = searchInput.value;
    clearBtn.hidden = !searchInput.value;
    renderList();
  });

  document.addEventListener('click', function (event) {
    const target = event.target;
    if (target.closest('[data-clear-search]')) {
      searchInput.value = '';
      state.query = '';
      clearBtn.hidden = true;
      renderList();
      searchInput.focus();
      return;
    }
    if (target.closest('[data-retry]')) { loadDialogs(); return; }
    if (target.closest('[data-refresh]')) {
      refreshBtn.setAttribute('aria-busy', 'true');
      loadDialogs().then(function () { refreshBtn.removeAttribute('aria-busy'); });
      return;
    }
    if (target.closest('[data-chat-head-id]') && threadEl.dataset.kind === 'group') {
      // Клик по заголовку группы — открыть настройки
      const groupName = targetName(state.target);
      openGroupSettingsModal(groupName);
      return;
    }
    if (target.closest('[data-back]')) { app.dataset.view = 'list'; return; }
    if (target.closest('[data-members]')) {
      const open = membersBtn.getAttribute('aria-expanded') === 'true';
      membersBtn.setAttribute('aria-expanded', String(!open));
      membersPanel.hidden = open;
      return;
    }
    if (target.closest('[data-compose-focus]')) { textEl.focus(); return; }
    if (target.closest('[data-action="attach"]')) { fileInput.click(); return; }
    if (target.closest('[data-attach-remove]')) { clearAttachment(); return; }
    if (target.closest('[data-action="smile"]')) {
      textEl.value += '🙂';
      growComposer();
      textEl.focus();
      return;
    }
    if (target.closest('[data-action="voice"]')) { startVoiceRecording(); return; }
    if (target.closest('[data-voice-stop]')) { stopVoiceRecording(); return; }
    if (target.closest('[data-new-group]')) { openGroupModal(); return; }
    if (target.closest('[data-group-cancel]')) { closeGroupModal(); return; }
    if (target.closest('[data-account]')) {
      if (window.confirm('Выйти из аккаунта?')) {
        Api.logout();
        state.threads = {};
        state.known = {};
        state.target = null;
        // Очищаем localStorage кэш пользователя
        const user = (state.dialogs.me && state.dialogs.me.user) || Api.user;
        if (user) {
          const prefix = 'meowmess_' + user + '_';
          Object.keys(localStorage).forEach(function (k) {
            if (k.startsWith(prefix)) {
              localStorage.removeItem(k);
            }
          });
        }
        showGate();
      }
      return;
    }
  });

  // Контекстное меню для сообщений в чате (правый клик)
  // Use capture phase to ensure we catch the event before any other handlers
  threadEl.addEventListener('contextmenu', function (event) {
    const msgEl = event.target.closest('.msg');
    if (!msgEl) return;
    event.preventDefault();
    event.stopPropagation();
    // Находим индекс сообщения в state.threads[state.target]
    const messages = state.threads[state.target] || [];
    const index = parseInt(msgEl.style.getPropertyValue('--i'), 10);
    const message = messages[index];
    if (!message) return;
    contextTarget = { type: 'message', target: state.target, index: index, message: message };
    showContextMenu(event.clientX, event.clientY, getMessageContextItems(message, state.target));
  }, true);

  tabs.forEach(function (tab, index) {
    tab.addEventListener('click', function () {
      tabs.forEach(function (other) {
        const selected = other === tab;
        other.setAttribute('aria-selected', String(selected));
        other.tabIndex = selected ? 0 : -1;
      });
      document.getElementById('panel-list').setAttribute('aria-labelledby', tab.id);
      state.view = tab.dataset.view;
      renderList();
    });
    tab.addEventListener('keydown', function (event) {
      const step = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
      if (!step) return;
      event.preventDefault();
      const next = tabs[(index + step + tabs.length) % tabs.length];
      next.focus();
      next.click();
    });
  });

  authTabs.forEach(function (tab) {
    tab.addEventListener('click', function () { setAuthMode(tab.dataset.authTab); });
  });

  authForm.addEventListener('submit', submitAuth);
  groupForm.addEventListener('submit', submitGroup);
  document.querySelector('[data-compose]').addEventListener('submit', sendMessage);

  fileInput.addEventListener('change', function () {
    if (!fileInput.files.length) return;
    showAttachment(fileInput.files[0]);
  });

  window.addEventListener('offline', function () { setListState('error'); });
  window.addEventListener('online', function () { loadDialogs(); });

  window.onUnauthorized = function () {
    showGate('Сессия истекла — войдите снова.');
  };

  // --------------------------------------------------------------- тема
  function storedTheme() { try { return localStorage.getItem('meowmess-theme'); } catch (e) { return null; } }
  function saveTheme(value) { try { localStorage.setItem('meowmess-theme', value); } catch (e) {} }
  function applyTheme(dark) {
    root.dataset.theme = dark ? 'dark' : 'light';
    themeToggle.setAttribute('aria-pressed', String(dark));
    themeToggle.setAttribute('aria-label', dark ? 'Включить светлую тему' : 'Включить тёмную тему');
    themeToggle.querySelector('use').setAttribute('href', dark ? '#i-sun' : '#i-moon');
  }
  const savedTheme = storedTheme();
  applyTheme(savedTheme ? savedTheme === 'dark' : window.matchMedia('(prefers-color-scheme: dark)').matches);
  themeToggle.addEventListener('click', function () {
    const next = root.dataset.theme !== 'dark';
    root.classList.add('theme-switching');
    applyTheme(next);
    saveTheme(next ? 'dark' : 'light');
    themeToggle.classList.remove('is-switched');
    void themeToggle.offsetWidth;
    themeToggle.classList.add('is-switched');
    window.setTimeout(function () { root.classList.remove('theme-switching'); }, 240);
  });
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', function (event) {
    if (storedTheme()) return;
    applyTheme(event.matches);
  });

  // --------------------------------------------------------------- старт
  await loadCache(); // загружаем кэш до всего остального
  await Api.detect();
  await Api.restoreSession();
  apiInput.value = Api.base;
  setAuthMode('login');
  authNote.textContent = 'Адрес определяется сам: локальный сервер или ' +
    'постоянный https://meowmess-opak6-2026.loca.lt. Ник — латиница, цифры, точка, дефис.';

  if (Api.isLogged()) {
    const data = await Api.dialogs();
    if (data.ok) {
      state.dialogs = data;
      await showApp();
    } else {
      showGate();
    }
  } else {
    showGate();
  }

  // Публичный API для переотправки сообщений (из onclick в HTML)
  window.MeowMess = window.MeowMess || {};
  window.MeowMess.resendMessage = function (el) {
    const msgEl = el.closest('.msg');
    if (!msgEl) return;
    const mid = msgEl.getAttribute('data-mid');
    if (!mid) return;
    const target = state.target;
    if (!target) return;
    const threads = state.threads[target];
    if (!threads) return;
    const idx = threads.findIndex(function (m) { return m.mid === mid; });
    if (idx < 0) return;
    const item = threads[idx];
    // Повторная отправка: помечаем как temp, отправляем на сервер
    item.temp = true;
    delete item._failed;
    renderThread(target);
    Api.send(target, item.message, item.mid, item.file)
      .then(function (data) {
        if (!data.ok) {
          item._failed = true;
          item.temp = false;
          renderThread(target);
          textEl.title = 'Не отправлено: ' + (data.error || 'ошибка сервера');
          return;
        }
        const received = data.message || {};
        item.mid = received.mid || Api.lastMid;
        item.time = received.time || new Date().toISOString();
        item.message = received.message !== undefined ? received.message : item.message;
        item.file = received.file || item.file;
        delete item.temp;
        delete item._failed;
        state.known[target].add(messageKey(item));
        renderThread(target);
      })
      .catch(function () {
        item._failed = true;
        item.temp = false;
        renderThread(target);
        textEl.title = 'Не отправлено: сеть';
      });
  };
})();
