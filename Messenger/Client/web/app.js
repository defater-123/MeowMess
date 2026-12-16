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
    polling: false,
    inboxCursor: null,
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

  function applyAvatar(element, avatar, fallbackText) {
    if (!element) return;
    const id = avatar && avatar.id ? String(avatar.id) : '';
    const fallback = fallbackText === undefined ? '' : fallbackText;
    element.style.backgroundImage = '';
    element.textContent = fallback;
    if (!id) {
      delete element.dataset.avatarFileId;
      return;
    }

    element.dataset.avatarFileId = id;
    const mime = String(avatar && avatar.type || '');
    Api.fileObjectUrl(id, mime).then(function (result) {
      if (!element.isConnected || element.dataset.avatarFileId !== id) return;
      element.style.backgroundImage = 'url("' + result.url.replace(/"/g, '%22') + '")';
      element.style.backgroundSize = 'cover';
      element.style.backgroundPosition = 'center';
      element.textContent = '';
    }).catch(function () {
      if (element.dataset.avatarFileId !== id) return;
      element.style.backgroundImage = '';
      element.textContent = fallback;
    });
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

  function messageSignature(item) {
    const file = item && item.file ? item.file : {};
    const voice = item && item.voice ? item.voice : {};
    return [item && item.user, item && item.time, item && item.message,
      file.id || '', voice.duration || '', item && item.edited || ''].join('\u001f');
  }

  function messageIdentity(item) {
    const mid = String(item && item.mid || '');
    if (!mid) return '';
    // На сервере mid уникален в пределах автора: два участника группы
    // могут независимо использовать одинаковый mid.
    return String(item && item.user || '').toLowerCase() + '\u001f' + mid;
  }

  function messageKey(item, collection, index) {
    if (item && item.mid) return 'mid:' + messageIdentity(item);
    // У старых сообщений нет mid. Одинаковый текст сам по себе не является
    // ключом: номер появления различает две легитимные одинаковые реплики.
    const signature = messageSignature(item);
    let occurrence = 0;
    if (Array.isArray(collection)) {
      const end = index === undefined ? collection.length : index;
      for (let i = 0; i < end; i += 1) {
        if (messageSignature(collection[i]) === signature) occurrence += 1;
      }
    }
    return 'legacy:' + signature + ':' + occurrence;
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

  function cacheScopeFor(user, base) {
    const name = String(user || 'anon').toLowerCase();
    const server = encodeURIComponent(String(base || 'unknown'));
    return name + '@' + server;
  }

  function cacheScope() {
    const user = (state.dialogs.me && state.dialogs.me.user) || Api.user || 'anon';
    return cacheScopeFor(user, Api.base);
  }

  function cacheKey(suffix) {
    return 'meowmess_' + suffix + '_' + cacheScope();
  }

  function cursorKey() {
    return 'meowmess_cursor_' + cacheScope();
  }

  function clearLegacyUserCache(user) {
    const name = String(user || '').toLowerCase();
    if (!name) return;
    try {
      Object.keys(localStorage).forEach(function (key) {
        ['dialogs', 'known', 'threads'].forEach(function (suffix) {
          const prefix = 'meowmess_' + suffix + '_';
          const oldName = key.slice(prefix.length);
          if (key.startsWith(prefix) && !oldName.includes('@') &&
              oldName.toLowerCase() === name) {
            localStorage.removeItem(key);
          }
        });
      });
    } catch (e) {}
  }

  function clearUserCache(user) {
    const name = String(user || '').toLowerCase();
    if (!name) return;
    const scope = cacheScopeFor(name, Api.base);
    try {
      ['dialogs', 'known', 'threads'].forEach(function (suffix) {
        localStorage.removeItem('meowmess_' + suffix + '_' + scope);
      });
      localStorage.removeItem(cursorKey());
    } catch (e) {}
    clearLegacyUserCache(name);
  }

  function loadCache() {
    try {
      state.dialogs = { groups: [], direct: [], users: [], me: {} };
      state.threads = {};
      state.known = {};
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
          state.known[target] = new Set();
          const msgs = state.threads[target];
          // Очистка старых
          if (msgs.length > CACHE_MAX_MESSAGES) {
            state.threads[target] = msgs.slice(-CACHE_MAX_MESSAGES);
          }
          const cutoff = Date.now() - CACHE_MAX_AGE;
          state.threads[target] = state.threads[target].filter(function (m) {
            return Date.parse(m.time) > cutoff;
          });
          state.threads[target].forEach(function (m, index) {
            state.known[target].add(messageKey(m, state.threads[target], index));
          });
        });
      }
      const cursorRaw = localStorage.getItem(cursorKey());
      state.inboxCursor = cursorRaw === null ? null : Number(cursorRaw) || 0;
      clearLegacyUserCache((state.dialogs.me && state.dialogs.me.user) || Api.user);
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
      if (state.inboxCursor !== null && state.inboxCursor !== undefined) {
        localStorage.setItem(cursorKey(), String(state.inboxCursor));
      }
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
      let clean = msgs;
      if (clean.length > CACHE_MAX_MESSAGES) clean = clean.slice(-CACHE_MAX_MESSAGES);
      const cutoff = Date.now() - CACHE_MAX_AGE;
      clean = clean.filter(function (m) { return Date.parse(m.time) > cutoff; });
      // Убираем старые дубли по точному mid. Сообщения без mid не склеиваем:
      // два одинаковых текста от одного пользователя могут быть разными.
      const seenMids = new Set();
      clean = clean.filter(function (m) {
        if (!m.mid) return true;
        const key = messageIdentity(m);
        if (seenMids.has(key)) return false;
        seenMids.add(key);
        return true;
      });
      state.threads[target] = clean;
      state.known[target] = new Set();
      clean.forEach(function (m, index) {
        state.known[target].add(messageKey(m, clean, index));
      });
      console.log('[cache] loaded messages for', target, clean.length);
    } catch (e) {
      console.warn('[cache] load messages failed:', e);
    }
  }

  // Сохранение всего диалога (полная замена)
  function saveMessagesToCache(target) {
    try {
      if (!target) return;
      if (!state.threads[target]) state.threads[target] = [];
      debounceSave();
      console.log('[cache] saved', state.threads[target].length, 'messages for', target);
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
        avatar: group.avatar || null,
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
        '<span class="avatar" aria-hidden="true"' + (item.avatar && item.avatar.id ? ' data-avatar-id="' + esc(item.avatar.id) + '"' : '') + '>' + esc(item.initials) + '</span>' +
        '<span class="conv__main"><span class="conv__name">' + esc(item.name) + '</span>' +
        '<span class="conv__preview">' + esc(item.preview) + '</span></span>' +
        '<span class="conv__side"><time class="conv__time">' + esc(item.time) + '</time>' + badge + '</span>' +
        '</button></li>';
    }).join('');
    listEl.querySelectorAll('[data-avatar-id]').forEach(function (el) {
      applyAvatar(el, { id: el.dataset.avatarId }, '');
    });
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
      const mime = String(file.type || '');
      if (file.image === true || (file.image === undefined && isImageName(file.name))) {
        attachment = '<a class="msg__photo" href="' + esc(url) + '" target="_blank" rel="noopener" ' +
          'aria-label="Открыть ' + esc(file.name) + '">' +
          '<img class="msg__image" data-file-preview="' + esc(file.id) + '" ' +
          'data-file-mime="' + esc(mime) + '" alt="' + esc(file.name) + '" loading="lazy"></a>';
      } else if (file.audio || isAudioName(file.name)) {
        attachment = '<audio class="msg__audio" data-file-preview="' + esc(file.id) + '" ' +
          'data-file-mime="' + esc(mime) + '" controls preload="metadata" aria-label="Голосовое сообщение"></audio>';
      } else {
        attachment = '<div class="file">' +
          '<svg class="icon" aria-hidden="true"><use href="#i-file"></use></svg>' +
          '<span class="file__body"><span class="file__name">' + esc(file.name) + '</span>' +
          '<span class="file__size">' + formatSize(file.size) + '</span></span>' +
          '<a class="icon-btn" href="' + esc(url) + '" data-file-download="' + esc(file.id) + '" ' +
          'data-file-mime="' + esc(mime) + '" download="' + esc(file.name) + '" ' +
          'aria-label="Скачать ' + esc(file.name) + '">' +
          '<svg class="icon" aria-hidden="true"><use href="#i-download"></use></svg></a></div>';
      }
    }
    const text = String(message.message || '');
    let statusHtml = '';
    if (message._failed) {
      statusHtml = '<button type="button" class="msg__status msg__status--failed" ' +
        'data-resend-mid="' + esc(message.mid || '') + '" ' +
        'title="Не отправлено. Нажмите для повтора" aria-label="Повторить отправку">✕</button>';
    } else if (message.temp) {
      statusHtml = '<span class="msg__status msg__status--sending" aria-hidden="true">●</span>';
    }
    return '<article class="msg ' + (mine ? 'msg--out' : 'msg--in') + (message.temp && !message._failed ? ' msg--sending' : '') + (message._failed ? ' msg--failed' : '') + '" data-mid="' + esc(message.mid || '') + '" data-author="' + esc(message.user || '') + '" style="--i:' + index + '">' +
      '<p class="msg__who">' + esc(mine ? 'вы' : message.user) + '</p>' +
      (text ? '<p class="msg__text">' + esc(text) + '</p>' : '') +
      attachment +
      '<p class="msg__foot"><time class="msg__time">' + esc(time) + '</time>' +
      (message.edited ? '<span class="msg__edited">изменено</span>' : '') + statusHtml + '</p>' +
      '</article>';
  }

  function hydrateAttachments(root) {
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll('[data-file-preview]').forEach(function (element) {
      const id = element.dataset.filePreview;
      const mime = element.dataset.fileMime || '';
      if (!id) return;
      Api.fileObjectUrl(id, mime).then(function (result) {
        if (!element.isConnected || element.dataset.filePreview !== id) return;
        element.src = result.url;
        const link = element.closest('a');
        if (link) link.href = result.url;
      }).catch(function (err) {
        if (!element.isConnected || element.dataset.filePreview !== id) return;
        element.classList.add('msg__media--failed');
        element.title = 'Не удалось загрузить вложение: ' + (err && err.message || err);
      });
    });

    root.querySelectorAll('[data-file-download]').forEach(function (element) {
      const id = element.dataset.fileDownload;
      const mime = element.dataset.fileMime || '';
      if (!id) return;
      Api.fileObjectUrl(id, mime).then(function (result) {
        if (!element.isConnected || element.dataset.fileDownload !== id) return;
        element.href = result.url;
      }).catch(function (err) {
        if (!element.isConnected || element.dataset.fileDownload !== id) return;
        element.classList.add('is-failed');
        element.title = 'Не удалось загрузить вложение: ' + (err && err.message || err);
      });
    });
  }

  function isImageName(name) {
    return /\.(png|jpe?g|gif|webp|bmp)$/i.test(String(name || ''));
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
    hydrateAttachments(threadEl);
    threadEl.scrollTop = threadEl.scrollHeight;
  }

  function resetChatView() {
    state.target = null;
    titleEl.textContent = 'Диалог';
    avatarEl.textContent = '—';
    avatarEl.style.backgroundImage = '';
    metaEl.textContent = 'выберите диалог';
    threadEl.dataset.kind = 'group';
    membersPanel.hidden = true;
    membersBtn.hidden = true;
    membersBtn.setAttribute('aria-expanded', 'false');
    membersList.innerHTML = '';
    renderThread(null);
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
      const dayEls = inner.querySelectorAll('.day');
      const lastDayEl = dayEls.length ? dayEls[dayEls.length - 1] : null;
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
    hydrateAttachments(inner);
    threadEl.scrollTop = threadEl.scrollHeight;
  }

  function appendMessage(target, item) {
    if (!target || !item) return false;
    if (!state.known[target]) state.known[target] = new Set();
    if (!state.threads[target]) state.threads[target] = [];

    const messages = state.threads[target];
    const key = messageKey(item, messages);

    // mid — уникальный идентификатор сообщения. Именно он безопасно
    // связывает оптимистичное сообщение с подтверждением сервера.
    // Сравнивать текст нельзя: два одинаковых сообщения пользователя —
    // это два разных сообщения.
    const existingIdx = item.mid
      ? messages.findIndex(function (m) {
        if (String(m.mid || '') !== String(item.mid)) return false;
        const author = String(item.user || '').toLowerCase();
        const other = String(m.user || '').toLowerCase();
        return !author || !other || author === other;
      })
      : -1;

    if (existingIdx >= 0) {
      const old = messages[existingIdx];
      const updated = Object.assign({}, old, item);
      delete updated.temp;
      delete updated._failed;
      messages[existingIdx] = updated;
      state.known[target].delete(messageKey(old, messages, existingIdx));
      state.known[target].add(messageKey(updated, messages, existingIdx));
      debounceSave();
      if (state.target === target) renderThread(target);
      return false;
    }

    if (state.known[target].has(key)) return false;

    state.known[target].add(key);
    messages.push(item);
    debounceSave();
    return true;
  }

  function removeMessage(target, item) {
    const mid = String(item && item.mid || '');
    if (!target || !mid || !state.threads[target]) return false;
    const before = state.threads[target].length;
    const author = String(item && item.user || '').toLowerCase();
    state.threads[target] = state.threads[target].filter(function (m) {
      if (String(m.mid || '') !== mid) return true;
      const other = String(m.user || '').toLowerCase();
      return !author || !other || author !== other;
    });
    if (state.threads[target].length === before) return false;
    state.known[target] = new Set();
    state.threads[target].forEach(function (message, index) {
      state.known[target].add(messageKey(message, state.threads[target], index));
    });
    debounceSave();
    if (state.target === target) renderThread(target);
    return true;
  }

  async function openThread(target) {
    state.target = target;
    const name = targetName(target);
    const kind = targetKind(target);
    titleEl.textContent = name;
    const group = (state.dialogs.groups || []).find(function (item) { return item.name === name; });
    if (kind === 'group') {
      applyAvatar(avatarEl, group && group.avatar, String(name.length));
    } else {
      applyAvatar(avatarEl, null, initials(name));
    }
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
    const data = await Api.history(target, 1000);
    if (state.target !== target) return;
    if (!data.ok) {
      console.warn('[history] failed:', data.detail || data.error);
      return;
    }
    // История успешно открыта — сразу убираем badge, не дожидаясь
    // следующего фонового обновления списка диалогов.
    clearUnreadLocally(target);
    const serverMessages = data.messages || [];
    const serverIdentities = new Set(serverMessages.map(function (item) {
      return messageIdentity(item);
    }).filter(Boolean));
    let current = state.threads[target] || [];
    if (!serverMessages.length) {
      // Серверная история очищена — не показываем старые локальные копии.
      current = current.filter(function (item) { return item.temp || item._failed; });
    } else {
      // Удалённое на сервере сообщение должно исчезнуть и из локального кэша.
      current = current.filter(function (item) {
        if (item.temp || item._failed || !item.mid || !item.user) return true;
        return serverIdentities.has(messageIdentity(item));
      });
    }
    state.threads[target] = current;
    state.known[target] = new Set();
    current.forEach(function (item, index) {
      state.known[target].add(messageKey(item, current, index));
    });
    let added = 0;
    serverMessages.forEach(function (item) {
      if (appendMessage(target, item)) added += 1;
    });

    // Историю и кэш нужно объединить по времени: сервер может вернуть более
    // старые сообщения, которых ещё не было в локальном фрагменте.
    const merged = state.threads[target] || [];
    const regular = merged.filter(function (item) { return !item.temp && !item._failed; });
    const pending = merged.filter(function (item) { return item.temp || item._failed; });
    const limitedRegular = regular.length > CACHE_MAX_MESSAGES
      ? regular.slice(-CACHE_MAX_MESSAGES) : regular;
    const ordered = limitedRegular.concat(pending).sort(function (a, b) {
      const at = Date.parse(a.time || '') || 0;
      const bt = Date.parse(b.time || '') || 0;
      return at - bt;
    });
    state.threads[target] = ordered;
    state.known[target] = new Set();
    ordered.forEach(function (item, index) {
      state.known[target].add(messageKey(item, ordered, index));
    });
    if (added > 0 || !hadCache || current.length !== merged.length) {
      renderThread(target);
    }
    await saveMessagesToCache(target);
    debounceSave();

    // История на сервере снимает счётчик непрочитанных — подтягиваем список,
    // чтобы badge исчез сразу, а не после следующего фонового опроса.
    await loadDialogs();

    if (window.matchMedia('(max-width: 60rem)').matches) {
      app.dataset.view = 'chat';
      backBtn.focus();
    } else {
      const active = listEl.querySelector('[data-id="' + CSS.escape(target) + '"]');
      if (active) active.focus();
    }
  }

  // Сводка по диалогу из его содержимого — чтобы список обновлялся сразу при приходе
  // сообщения, без переоткрытия чата.
  function branchOf(target) {
    const idx = String(target || '').indexOf('/');
    if (idx < 0) return { kind: 'user', name: String(target) };
    return { kind: String(target).slice(0, idx), name: String(target).slice(idx + 1) };
  }

  function incomingTarget(item) {
    const raw = String(item && item.message2 || '');
    const branch = branchOf(raw);
    if (branch.kind === 'group') return raw;
    const me = String(state.dialogs.me && state.dialogs.me.user || Api.user || '').toLowerCase();
    const sender = String(item && item.user || '').toLowerCase();
    // Для личного чата message2 хранится относительно отправителя. Получателю
    // нужен другой peer: не отправитель, а собеседник.
    if (sender && sender !== me) return 'user/' + String(item.user);
    if (branch.kind === 'user' && branch.name) return 'user/' + branch.name;
    if (item && item.recipient) return 'user/' + String(item.recipient);
    return raw;
  }

  function clearUnreadLocally(target) {
    const branch = branchOf(target);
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
    if (!found || !found.unread) return;
    found.unread = 0;
    renderList();
    debounceSave();
  }

  function setPreview(target, item, isNew) {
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
      const isOwn = String(item.user || '').toLowerCase() === me;
      if (isNew !== false && !isOwn && state.target !== target) {
        found.unread = (found.unread || 0) + 1;
      }
      debounceSave();
    }
  }

  // ------------------------------------------------------------- опрос inbox
  async function pollInbox() {
    if (!Api.isLogged() || state.polling) return;
    state.polling = true;
    try {
      const data = await Api.inbox(state.inboxCursor);
      if (!data.ok) return;
      if (typeof data.cursor === 'number') {
        state.inboxCursor = data.cursor;
      }
      const items = data.messages || [];
      if (items.length) {
        items.forEach(function (item) {
          const target = incomingTarget(item);
          if (!target) return;
          if (item.deleted) {
            removeMessage(target, item);
            return;
          }
          if (item.event === 'history_cleared') {
            state.threads[target] = [];
            state.known[target] = new Set();
            if (state.target === target) renderThread(target);
            return;
          }
          if (item.event === 'group_renamed') {
            const oldTarget = 'group/' + String(item.old_name || '');
            const newTarget = 'group/' + String(item.new_name || '');
            if (state.threads[oldTarget]) {
              state.threads[newTarget] = state.threads[oldTarget];
              delete state.threads[oldTarget];
            }
            if (state.known[oldTarget]) {
              state.known[newTarget] = state.known[oldTarget];
              delete state.known[oldTarget];
            }
            if (state.target === oldTarget) {
              state.target = newTarget;
              titleEl.textContent = String(item.new_name || '');
            }
            loadDialogs();
            return;
          }
          if (item.event) return;
          // Сначала добавляем сообщение: только новое сообщение может
          // увеличить badge. Повтор inbox-события обновляет превью, но не
          // увеличивает непрочитанные второй раз.
          const added = appendMessage(target, item);
          setPreview(target, item, added && !item.edited);
          if (added && state.target === target) {
            renderThread(target);
          }
        });
        // Список обновляем сразу — preview и badge меняются без повторного
        // нажатия на чат.
        renderList();
        if (state.target) {
          Api.markRead(state.target);
        }
      }
      state.ticks += 1;
      // Периодическое обновление нужно даже без новых inbox-событий:
      // участники, аватары и счётчики могут измениться на другом клиенте.
      if (state.ticks % 5 === 0) await loadDialogs();
      debounceSave();
    } finally {
      state.polling = false;
    }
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
    const voiceInfo = file && file.voiceDuration
      ? { duration: Number(file.voiceDuration) || 0, mime: file.type || 'audio/webm' }
      : null;

    // Оптимистичная отправка: показываем сообщение сразу, сервер ответит в фоне
    const tempMid = 'temp-' + Date.now() + '-' + Math.random().toString(16).slice(2);
    const tempSent = {
      user: Api.user,
      message: text || (file ? '📎 ' + file.name : ''),
      time: new Date().toISOString(),
      message2: target,
      mid: tempMid,
      file: attachment,
      voice: voiceInfo,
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
    Api.send(target, text || (file ? '📎 ' + file.name : ''), tempMid, attachment, voiceInfo)
      .then(function (data) {
        if (!data.ok) {
          // Сервер вернул ошибку — помечаем сообщение как неотправленное.
          // Находим наше временное сообщение по mid.
          const threads = state.threads[target];
          if (threads) {
            const idx = threads.findIndex(function (m) { return m.mid === tempMid; });
            if (idx >= 0) {
              threads[idx]._failed = true;
              delete threads[idx].temp;
              debounceSave();
              if (state.target === target) renderThread(target);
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
            const oldKey = messageKey(threads[idx], threads, idx);
            threads[idx].mid = received.mid || tempMid;
            threads[idx].time = received.time || new Date().toISOString();
            threads[idx].message = received.message !== undefined ? received.message : threads[idx].message;
            threads[idx].file = received.file || threads[idx].file;
            threads[idx].voice = received.voice || threads[idx].voice;
            delete threads[idx].temp;
            delete threads[idx]._failed;
            state.known[target].delete(oldKey);
            state.known[target].add(messageKey(threads[idx], threads, idx));
            debounceSave();
            if (state.target === target) renderThread(target);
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
            delete threads[idx].temp;
            debounceSave();
            if (state.target === target) renderThread(target);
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
    const type = String(file.type || '').toLowerCase().split(';', 1)[0].trim();
    if (['image/png', 'image/jpeg', 'image/gif', 'image/webp', 'image/bmp'].includes(type)) {
      return true;
    }
    return !type && /\.(png|jpe?g|gif|webp|bmp)$/i.test(file.name);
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
  let voiceCanceled = false;
  let voiceDuration = 0;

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
        voiceCanceled = false;
        recordSeconds = 0;
        voiceDuration = 0;
        try {
          mediaRecorder = new MediaRecorder(stream, { mimeType: 'audio/webm;codecs=opus' });
        } catch (e) {
          try {
            mediaRecorder = new MediaRecorder(stream);
          } catch (fallbackError) {
            stream.getTracks().forEach(function (t) { t.stop(); });
            throw fallbackError;
          }
        }
        audioChunks = [];
        mediaRecorder.ondataavailable = function (e) { if (e.data.size) audioChunks.push(e.data); };
        mediaRecorder.onstop = function () {
          const canceled = voiceCanceled;
          const duration = voiceDuration;
          const mime = mediaRecorder && mediaRecorder.mimeType ? mediaRecorder.mimeType : 'audio/webm';
          stream.getTracks().forEach(function (t) { t.stop(); });
          if (canceled) {
            audioChunks = [];
            return;
          }
          const blob = new Blob(audioChunks, { type: mime });
          audioChunks = [];
          if (!blob.size) return;
          const file = new File([blob], 'voice-' + Date.now() + '.webm', { type: mime });
          file.voiceDuration = duration;
          showAttachment(file);
        };
        try {
          mediaRecorder.start(100);
        } catch (startError) {
          stream.getTracks().forEach(function (t) { t.stop(); });
          mediaRecorder = null;
          throw startError;
        }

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
    voiceCanceled = false;
    voiceDuration = recordSeconds;
    if (mediaRecorder && mediaRecorder.state !== 'inactive') {
      mediaRecorder.stop();
    }
    clearInterval(recordTimer);
    recordTimer = null;
    hideVoiceRecorder();
  }

  function cancelVoiceRecording() {
    voiceCanceled = true;
    voiceDuration = 0;
    if (mediaRecorder && mediaRecorder.state !== 'inactive') {
      mediaRecorder.stop();
    }
    audioChunks = [];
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
    const isSystem = group && String(group.owner || '').toLowerCase() === 'system';
    const items = [
      { label: 'Открыть', icon: 'i-chevron', action: function (ctx) { openThread('group/' + groupName); } },
      { label: 'Участники', icon: 'i-out', action: function (ctx) { openThread('group/' + groupName); membersBtn.click(); } },
    ];
    if (isOwner) {
      items.push('separator');
      items.push({ label: 'Переименовать', icon: 'i-file', action: function (ctx) { renameGroup(groupName); } });
      items.push({ label: 'Очистить историю', icon: 'i-file', action: function (ctx) { clearGroupHistory(groupName); } });
      items.push({ label: 'Удалить группу', icon: 'i-close', danger: true, action: function (ctx) { deleteGroup(groupName); } });
    } else if (isSystem) {
      items.push('separator');
      items.push({ label: 'Покинуть группу', icon: 'i-out', danger: true, action: function (ctx) { leaveGroup(groupName); } });
    } else {
      items.push('separator');
      items.push({ label: 'Покинуть группу', icon: 'i-out', danger: true, action: function (ctx) { leaveGroup(groupName); } });
    }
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

  // Действия контекстного меню группы
  async function renameGroup(name) {
    const newName = prompt('Новое название группы:', name);
    const trimmed = newName ? newName.trim() : '';
    if (!trimmed || trimmed === name) return;

    const data = await Api.renameGroup(name, trimmed);
    if (!data.ok) {
      alert('Не удалось переименовать: ' + (data.detail || data.error || 'ошибка'));
      return;
    }

    const oldTarget = 'group/' + name;
    const newTarget = 'group/' + trimmed;
    if (state.threads[oldTarget]) {
      state.threads[newTarget] = state.threads[oldTarget];
      delete state.threads[oldTarget];
    }
    if (state.known[oldTarget]) {
      state.known[newTarget] = state.known[oldTarget];
      delete state.known[oldTarget];
    }
    if (state.target === oldTarget) {
      state.target = newTarget;
      titleEl.textContent = trimmed;
      avatarEl.textContent = String(trimmed.length);
      threadEl.dataset.kind = 'group';
    }
    await loadDialogs();
    debounceSave();
  }

  function removeGroupLocally(name) {
    const target = 'group/' + name;
    state.dialogs.groups = (state.dialogs.groups || []).filter(function (g) {
      return g.name !== name;
    });
    state.threads[target] = [];
    state.known[target] = new Set();
    if (state.target === target) {
      resetChatView();
    }
    renderList();
    debounceSave();
  }

  async function deleteGroup(name) {
    if (!confirm('Удалить группу "' + name + '"? Это действие необратимо.')) return;
    const data = await Api.deleteGroup(name);
    if (!data.ok) {
      alert('Не удалось удалить группу: ' + (data.detail || data.error || 'ошибка'));
      return;
    }
    removeGroupLocally(name);
  }

  async function leaveGroup(name) {
    if (!confirm('Покинуть группу "' + name + '"?')) return;
    const data = await Api.leaveGroup(name);
    if (!data.ok) {
      alert('Не удалось покинуть группу: ' + (data.detail || data.error || 'ошибка'));
      return;
    }
    removeGroupLocally(name);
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

  async function deleteDirectChat(peer) {
    if (!confirm('Удалить чат с ' + peer + '? История исчезнет из списка.')) return;
    const data = await Api.clearDirectHistory(peer);
    if (!data.ok) {
      alert('Не удалось удалить чат: ' + (data.detail || data.error || 'ошибка'));
      return;
    }
    state.dialogs.direct = (state.dialogs.direct || []).filter(function (d) { return d.peer !== peer; });
    state.threads['user/' + peer] = [];
    state.known['user/' + peer] = new Set();
    renderList();
    if (state.target === 'user/' + peer) {
      resetChatView();
    }
    debounceSave();
  }

  function replyToMessage(message, target) {
    textEl.value = '> ' + message.user + ': ' + message.message + '\n';
    growComposer();
    textEl.focus();
    textEl.setSelectionRange(textEl.value.length, textEl.value.length);
  }

  async function forwardMessage(message) {
    const input = prompt('Кому переслать? Введите user/<ник> или group/<имя>:', '');
    if (!input) return;
    let target = input.trim();
    const groups = state.dialogs.groups || [];
    const group = groups.find(function (g) {
      return g.name.toLowerCase() === target.toLowerCase();
    });
    if (group) target = 'group/' + group.name;
    else if (!target.includes('/')) target = 'user/' + target;

    const known = (state.dialogs.direct || []).some(function (d) {
      return d.peer.toLowerCase() === target.slice(5).toLowerCase();
    }) || (state.dialogs.users || []).some(function (u) {
      return u.user.toLowerCase() === target.slice(5).toLowerCase();
    }) || groups.some(function (g) {
      return ('group/' + g.name).toLowerCase() === target.toLowerCase();
    });
    if (!known) {
      alert('Диалог с указанным получателем не найден.');
      return;
    }

    let attachment = null;
    if (message.file && message.file.id) {
      try {
        const fetched = await Api.fileBlob(message.file.id, message.file.type || '');
        const file = new File([fetched.blob], message.file.name || 'file', {
          type: fetched.type || message.file.type || 'application/octet-stream'
        });
        const uploaded = await Api.upload(file, target);
        if (!uploaded.ok) throw new Error(uploaded.detail || uploaded.error || 'ошибка загрузки');
        attachment = uploaded.file;
      } catch (err) {
        alert('Не удалось переслать вложение: ' + err.message);
        return;
      }
    }

    const tempMid = 'forward-' + Date.now() + '-' + Math.random().toString(16).slice(2);
    const forwarded = {
      user: Api.user,
      message: message.message,
      time: new Date().toISOString(),
      message2: target,
      mid: tempMid,
      file: attachment,
      voice: message.voice || null,
      temp: true
    };
    if (appendMessage(target, forwarded)) appendMessageToDOM(target, forwarded);
    const data = await Api.send(target, message.message, tempMid, attachment, forwarded.voice);
    const threads = state.threads[target] || [];
    const index = threads.findIndex(function (m) { return m.mid === tempMid; });
    if (!data.ok) {
      if (index >= 0) {
        threads[index]._failed = true;
        delete threads[index].temp;
      }
      alert('Не удалось переслать: ' + (data.detail || data.error || 'ошибка сервера'));
    } else if (index >= 0) {
      const received = data.message || {};
      const oldKey = messageKey(threads[index], threads, index);
      threads[index].mid = received.mid || tempMid;
      threads[index].time = received.time || threads[index].time;
      threads[index].file = received.file || attachment;
      threads[index].voice = received.voice || forwarded.voice;
      delete threads[index].temp;
      delete threads[index]._failed;
      if (!state.known[target]) state.known[target] = new Set();
      state.known[target].delete(oldKey);
      state.known[target].add(messageKey(threads[index], threads, index));
      setPreview(target, threads[index], false);
    }
    debounceSave();
    if (state.target === target) renderThread(target);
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

  async function editMessage(message, target) {
    if (!message.mid) {
      alert('Это сообщение слишком старое для редактирования.');
      return;
    }
    const edited = prompt('Новый текст сообщения:', message.message || '');
    if (edited === null) return;
    const text = edited.trim();
    if (!text || text === message.message) return;
    const previous = message.message;
    message.message = text;
    message.edited = new Date().toISOString();
    renderThread(target);
    const data = await Api.editMessage(target, message.mid, text);
    if (!data.ok) {
      message.message = previous;
      delete message.edited;
      renderThread(target);
      alert('Не удалось изменить сообщение: ' + (data.detail || data.error || 'ошибка'));
      return;
    }
    debounceSave();
  }

  async function deleteMessage(message, target, forAll) {
    const text = forAll ? 'Удалить сообщение у всех участников?' : 'Удалить сообщение только у себя?';
    if (!confirm(text)) return;
    if (!forAll) {
      if (!message.mid) {
        alert('Это сообщение слишком старое для удаления у себя.');
        return;
      }
      const data = await Api.hideMessage(target, message.mid,
                                         message.user || Api.user || '');
      if (!data.ok) {
        alert('Не удалось удалить сообщение: ' + (data.detail || data.error || 'ошибка'));
        return;
      }
      removeMessage(target, message);
      return;
    }
    if (!message.mid) {
      alert('Это сообщение слишком старое для удаления у всех.');
      return;
    }
    const data = await Api.deleteMessage(target, message.mid,
                                         message.user || '');
    if (!data.ok) {
      alert('Не удалось удалить сообщение: ' + (data.detail || data.error || 'ошибка'));
      return;
    }
    removeMessage(target, message);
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
      avatar: group.avatar || null,
      members: (group.members || []).map(m => ({
        user: m,
        isOwner: String(m).toLowerCase() === String(group.owner || '').toLowerCase()
      }))
    };
    const me = (state.dialogs.me && state.dialogs.me.user || '').toLowerCase();
    const isOwner = group.owner && group.owner.toLowerCase() === me;

    // Заполняем UI
    applyAvatar(groupSettingsAvatar, group.avatar,
      group.name.length > 0 ? group.name[0].toUpperCase() : '—');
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

    const oldName = currentGroupSettings.name;
    const data = await Api.renameGroup(oldName, trimmed);
    if (!data.ok) {
      groupSettingsNameInput.value = oldName;
      alert('Не удалось переименовать: ' + (data.detail || data.error || 'ошибка'));
      return;
    }
    currentGroupSettings.name = trimmed;
    applyAvatar(groupSettingsAvatar, currentGroupSettings.avatar,
      trimmed.length > 0 ? trimmed[0].toUpperCase() : '—');
    // Обновляем в списке диалогов.
    const groupInList = (state.dialogs.groups || []).find(g => g.name === oldName);
    if (groupInList) groupInList.name = trimmed;
    // Переносим локальную историю на новое имя группы.
    const oldTarget = 'group/' + oldName;
    const newTarget = 'group/' + trimmed;
    if (state.threads[oldTarget]) {
      state.threads[newTarget] = state.threads[oldTarget];
      delete state.threads[oldTarget];
    }
    if (state.known[oldTarget]) {
      state.known[newTarget] = state.known[oldTarget];
      delete state.known[oldTarget];
    }
    if (state.target === oldTarget) {
      state.target = newTarget;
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
      const members = currentGroupSettings.members.map(m => m.user);
      metaEl.textContent = members.length + ' участников';
      membersList.innerHTML = members.map((m, i) =>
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
      const members = currentGroupSettings.members.map(m => m.user);
      metaEl.textContent = members.length + ' участников';
      membersList.innerHTML = members.map((m, i) =>
        '<li class="member" style="--i:' + i + '">' +
          '<span class="avatar avatar--mini" aria-hidden="true">' + esc(initials(m)) + '</span>' +
          esc(m) + '</li>'
      ).join('');
    }
    renderList();
    debounceSave();
  }

  async function deleteCurrentGroup() {
    if (!currentGroupSettings) return;
    const groupName = currentGroupSettings.name;
    const target = 'group/' + groupName;
    const confirmText = 'Удалить группу "' + groupName + '"?\nЭто действие необратимо. Все сообщения будут удалены.';
    if (!confirm(confirmText)) return;
    if (!confirm('Вы уверены? Группа будет удалена навсегда.')) return;

    const data = await Api.deleteGroup(groupName);
    if (!data.ok) {
      alert('Не удалось удалить: ' + (data.detail || data.error || 'ошибка'));
      return;
    }
    // Удаляем из списка диалогов
    state.dialogs.groups = (state.dialogs.groups || []).filter(g => g.name !== groupName);
    state.threads[target] = [];
    state.known[target] = new Set();
    closeGroupSettingsModal();
    if (state.target === target) {
      resetChatView();
    }
    renderList();
    debounceSave();
    await saveMessagesToCache(target); // сохранить пустой массив
    await loadDialogs();
  }

  async function uploadGroupAvatar(file) {
    if (!currentGroupSettings) return;
    const validImage = file && (/^image\/(png|jpeg|gif|webp|bmp)$/i.test(file.type) ||
      /\.(png|jpe?g|gif|webp|bmp)$/i.test(file.name));
    if (!validImage) {
      alert('Выберите растровое изображение: PNG, JPEG, GIF, WebP или BMP.');
      return;
    }
    const groupName = currentGroupSettings.name;
    const data = await Api.uploadGroupAvatar(file, groupName);
    if (!data.ok || !data.avatar) {
      alert('Не удалось загрузить аватар: ' + (data.detail || data.error || 'ошибка сервера'));
      return;
    }
    currentGroupSettings.avatar = data.avatar;
    const groupInList = (state.dialogs.groups || []).find(function (g) {
      return g.name === groupName;
    });
    if (groupInList) groupInList.avatar = data.avatar;
    applyAvatar(groupSettingsAvatar, data.avatar, groupName.charAt(0).toUpperCase());
    if (state.target === 'group/' + groupName) {
      applyAvatar(avatarEl, data.avatar, groupName.length);
    }
    renderList();
    debounceSave();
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
    groupSettingsDeleteBtn.addEventListener('click', deleteCurrentGroup);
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

  async function logoutAccount() {
    const user = (state.dialogs.me && state.dialogs.me.user) || Api.user;
    stopPolling();
    if (mediaRecorder && mediaRecorder.state !== 'inactive') cancelVoiceRecording();
    try {
      await Api.logout();
    } catch (e) {}
    clearUserCache(user);
    state.threads = {};
    state.known = {};
    state.target = null;
    state.dialogs = { groups: [], direct: [], users: [], me: {} };
    showGate();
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
    const resend = target.closest('[data-resend-mid]');
    if (resend) {
      const messageEl = resend.closest('.msg');
      if (messageEl && window.MeowMess && window.MeowMess.resendMessage) {
        window.MeowMess.resendMessage(messageEl);
      }
      return;
    }
    if (target.closest('[data-refresh]')) {
      refreshBtn.setAttribute('aria-busy', 'true');
      loadDialogs().then(function () { refreshBtn.removeAttribute('aria-busy'); });
      return;
    }
    if (target.closest('[data-back]')) { app.dataset.view = 'list'; return; }
    if (target.closest('[data-members]')) {
      const open = membersBtn.getAttribute('aria-expanded') === 'true';
      membersBtn.setAttribute('aria-expanded', String(!open));
      membersPanel.hidden = open;
      return;
    }
    if (target.closest('[data-chat-head-id]') && threadEl.dataset.kind === 'group') {
      // Клик по заголовку группы — открыть настройки. Кнопка участников
      // обработана выше: она находится внутри заголовка.
      const groupName = targetName(state.target);
      openGroupSettingsModal(groupName);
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
        logoutAccount();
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
  window.addEventListener('pagehide', function () {
    if (mediaRecorder && mediaRecorder.state !== 'inactive') cancelVoiceRecording();
    if (state._saveTimer) clearTimeout(state._saveTimer);
    saveCache();
  });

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
  await Api.detect();
  await Api.restoreSession();
  await loadCache(); // кэш привязан к выбранному серверу, поэтому после detect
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
    const me = String(Api.user || '').toLowerCase();
    const idx = threads.findIndex(function (m) {
      if (m.mid !== mid) return false;
      const author = String(m.user || '').toLowerCase();
      return !me || !author || author === me;
    });
    if (idx < 0) return;
    const item = threads[idx];
    // Повторная отправка: помечаем как temp, отправляем на сервер
    item.temp = true;
    delete item._failed;
    renderThread(target);
    Api.send(target, item.message, item.mid, item.file, item.voice)
      .then(function (data) {
        if (!data.ok) {
          item._failed = true;
          delete item.temp;
          debounceSave();
          if (state.target === target) renderThread(target);
          textEl.title = 'Не отправлено: ' + (data.error || 'ошибка сервера');
          return;
        }
        const received = data.message || {};
        const oldKey = messageKey(item, threads, idx);
        item.mid = received.mid || item.mid;
        item.time = received.time || new Date().toISOString();
        item.message = received.message !== undefined ? received.message : item.message;
        item.file = received.file || item.file;
        item.voice = received.voice || item.voice;
        delete item.temp;
        delete item._failed;
        if (!state.known[target]) state.known[target] = new Set();
        state.known[target].delete(oldKey);
        state.known[target].add(messageKey(item, threads, idx));
        setPreview(target, item, false);
        debounceSave();
        if (state.target === target) renderThread(target);
      })
      .catch(function () {
        item._failed = true;
        delete item.temp;
        debounceSave();
        if (state.target === target) renderThread(target);
        textEl.title = 'Не отправлено: сеть';
      });
  };
})();
