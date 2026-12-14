/* MeowMess · API-клиент для веб-интерфейса.
 * Работает с тем же сервером, что и консольный клиент: /api/login,
 * /api/register, /api/send, /api/inbox, /api/history, /api/dialogs.
 */
(function (global) {
  'use strict';

  const STORE_API = 'meowmess-api';
  const STORE_TOKEN = 'meowmess-token';
  const STORE_USER = 'meowmess-user';
  const STORE_ID = 'meowmess-id';
  const LEGACY_PASSWORD_KEY = 'meowmess-password';

  const DEFAULT_API = 'http://127.0.0.1:8080';
  const PUBLIC_API = 'https://meowmess-opak6-2026.loca.lt';

  function read(key, fallback) {
    try {
      const value = localStorage.getItem(key);
      return value === null ? fallback : value;
    } catch (e) { return fallback; }
  }

  function write(key, value) {
    try {
      if (value === null || value === undefined) localStorage.removeItem(key);
      else localStorage.setItem(key, value);
    } catch (e) { /* приватный режим — просто не сохраняем */ }
  }

  // Старые версии сохраняли пароль в localStorage. Удаляем его сразу,
  // чтобы после обновления секрет не оставался в профиле браузера.
  try { localStorage.removeItem(LEGACY_PASSWORD_KEY); } catch (e) {}

  function normalizeBase(url) {
    let base = String(url || '').trim();
    if (!base) base = DEFAULT_API;
    if (!/^https?:\/\//i.test(base)) base = 'http://' + base;
    return base.replace(/\/+$/, '');
  }

  const configuredBase = read(STORE_API, '');
  const state = {
    base: normalizeBase(configuredBase || DEFAULT_API),
    token: read(STORE_TOKEN, ''),
    user: read(STORE_USER, ''),
    id: read(STORE_ID, '')
  };

  function clearAuthState() {
    state.token = '';
    state.user = '';
    state.id = '';
    write(STORE_TOKEN, '');
    write(STORE_USER, '');
    write(STORE_ID, '');
  }

  // Настольное приложение открывает страницу как ?api=http://127.0.0.1:8080 —
  // адрес из ссылки важнее сохранённого.
  let fromUrl = false;
  (function pickApiFromUrl() {
    try {
      const fromParams = new URLSearchParams(window.location.search).get('api');
      if (fromParams) {
        const requested = normalizeBase(fromParams);
        if (requested !== state.base) {
          // Токен сохранён для другого сервера. Восстановить подходящий
          // токен можно из desktop-сессии, но старый localStorage-токен нельзя.
          clearAuthState();
        }
        state.base = requested;
        write(STORE_API, state.base);
        fromUrl = true;
      }
    } catch (e) { /* старый браузер — остаётся сохранённый адрес */ }
  })();

  // Самоопределение адреса: сначала локальный сервер, затем постоянный
  // публичный. Клиенту не нужно знать, в какой сети он находится.
  async function detect() {
    if (fromUrl) return state.base;
    // Пользовательский адрес из прошлой сессии важнее автоопределения.
    // Стандартный локальный адрес проверяем, чтобы переключиться на публичный,
    // если локального сервера нет.
    const saved = normalizeBase(configuredBase);
    if (saved && saved !== DEFAULT_API) {
      state.base = saved;
      write(STORE_API, state.base);
      return state.base;
    }
    try {
      const controller = new AbortController();
      const timer = setTimeout(function () { controller.abort(); }, 1200);
      let response;
      try {
        response = await fetch(DEFAULT_API + '/health', {
          signal: controller.signal, cache: 'no-store'
        });
      } finally {
        clearTimeout(timer);
      }
      if (response && response.ok) {
        state.base = DEFAULT_API;
        write(STORE_API, state.base);
        return state.base;
      }
    } catch (e) { /* локального сервера нет — уходим на публичный */ }
    state.base = PUBLIC_API;
    write(STORE_API, state.base);
    return state.base;
  }

  function sleep(ms) { return new Promise(function (resolve) { setTimeout(resolve, ms); }); }

  // Сессия сохраняется локальным сервером интерфейса (desktop.py) в файле
  // %LOCALAPPDATA%/MeowMess/browser-profile/web-session.json. Так вход
  // переживает перезапуск приложения и очистку профиля браузера.
  async function saveSession() {
    try {
      await fetch('/__session', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: state.token, user: state.user,
                               id: state.id, base: state.base })
      });
    } catch (e) { /* страница открыта не через desktop.py — не страшно */ }
  }

  async function restoreSession() {
    try {
      const response = await fetch('/__session', { cache: 'no-store' });
      const data = await response.json();
      if (data && data.token && data.user) {
        const sessionBase = data.base ? normalizeBase(data.base) : '';
        // Адрес из ?api=... или сохранённой сессии должен совпадать с адресом
        // сервера, выдавшего токен. Иначе токен утечёт на другой сервер.
        if (sessionBase && sessionBase !== state.base) return false;
        if (fromUrl && !sessionBase) return false;
        state.token = data.token;
        state.user = data.user;
        state.id = data.id || '';
        write(STORE_TOKEN, state.token);
        write(STORE_USER, state.user);
        write(STORE_ID, state.id);
        write(STORE_API, state.base);
        // Перезаписываем файл очищенной версией: старый web-session.json мог
        // содержать поле password.
        saveSession();
        return true;
      }
    } catch (e) { /* нет эндпоинта — остаётся localStorage */ }
    return false;
  }

  function handleUnauthorized(data) {
    if (state.token) {
      clearAuthState();
      saveSession();
      if (typeof global.onUnauthorized === 'function') global.onUnauthorized();
    }
    return { ok: false, error: (data && data.error) || 'unauthorized', status: 401 };
  }

  async function request(method, path, options) {
    const opts = options || {};
    const url = state.base + path + (opts.query ? '?' + opts.query : '');
    const headers = {
      'Accept': 'application/json',
      // Иначе localtunnel покажет браузеру свою заглушку вместо ответа сервера.
      'bypass-tunnel-reminder': 'true',
      'serveo-skip-browser-warning': 'true',
      'X-Pinggy-No-Screen': 'true'
    };
    let body;
    if (opts.body) {
      headers['Content-Type'] = 'application/json';
      body = JSON.stringify(opts.body);
    }
    if (opts.auth !== false && state.token) {
      headers.Authorization = 'Bearer ' + state.token;
    }

    const retries = opts.retries === undefined ? 3 : opts.retries;
    let lastError = null;
    for (let attempt = 0; attempt <= retries; attempt++) {
      let response;
      try {
        response = await fetch(url, {
          method: method,
          headers: headers,
          body: body,
          cache: 'no-store'
        });
      } catch (err) {
        lastError = { ok: false, error: 'network', detail: String(err && err.message || err) };
        if (attempt < retries) { await sleep(500 * (attempt + 1)); continue; }
        return lastError;
      }

      let data = {};
      const raw = await response.text();
      if (raw) {
        try { data = JSON.parse(raw); } catch (e) { data = { raw: raw.slice(0, 300) }; }
      }

      if (response.status === 401) {
        // Токен протух или отозван — очищаем его и локальную копию сессии.
        return handleUnauthorized(data);
      }
      if (response.status >= 500 && attempt < retries) {
        await sleep(500 * (attempt + 1));
        continue;
      }
      if (!data || typeof data.ok === 'undefined') data.ok = response.ok;
      data.status = response.status;
      return data;
    }
    return lastError || { ok: false, error: 'network' };
  }

  function query(params) {
    const parts = [];
    Object.keys(params || {}).forEach(function (key) {
      const value = params[key];
      if (value === undefined || value === null || value === '') return;
      parts.push(encodeURIComponent(key) + '=' + encodeURIComponent(value));
    });
    return parts.join('&');
  }

  const Api = {
    get base() { return state.base; },
    detect: detect,
    restoreSession: restoreSession,

    setBase: function (url) {
      const next = normalizeBase(url);
      if (next !== state.base) {
        state.base = next;
        clearAuthState();
        saveSession();
      } else {
        state.base = next;
      }
      write(STORE_API, state.base);
      return state.base;
    },

    get token() { return state.token; },
    get user() { return state.user; },
    get id() { return state.id; },
    get lastMid() { return state.lastMid; },

    isLogged: function () { return Boolean(state.token && state.user); },

    login: async function (user, password) {
      const data = await request('POST', '/api/login', {
        body: { user: user, password: password }, auth: false
      });
      if (data.ok && data.token) {
        state.token = data.token;
        state.user = data.user || user;
        state.id = data.id || '';
        write(STORE_TOKEN, state.token);
        write(STORE_USER, state.user);
        write(STORE_ID, state.id);
        saveSession();
      }
      return data;
    },

    register: async function (user, password) {
      const data = await request('POST', '/api/register', {
        body: { user: user, password: password }, auth: false
      });
      if (data.ok) {
        const logged = await Api.login(user, password);
        if (logged.ok) return { ok: true, registered: true, id: logged.id };
        return { ok: false, error: logged.error, detail: logged.detail };
      }
      return data;
    },

    logout: async function () {
      const token = state.token;
      try {
        if (token) await request('POST', '/api/logout', { retries: 0 });
      } finally {
        // Если пользователь успел войти снова, поздний logout не должен
        // стирать новую сессию.
        if (state.token === token) {
          clearAuthState();
          saveSession();
        }
      }
    },

    dialogs: function () { return request('GET', '/api/dialogs'); },
    users: function () { return request('GET', '/api/users'); },
    groups: function () { return request('GET', '/api/groups'); },

    history: function (target, limit) {
      return request('GET', '/api/history', {
        query: query({ user: state.user, with: target, limit: limit || 100 })
      });
    },

    inbox: function (after) {
      return request('GET', '/api/inbox', {
        query: query({ user: state.user, wait: 0, after: after })
      });
    },

    markRead: function (target) {
      return request('POST', '/api/message/read', {
        body: { user: state.user, message2: target }
      });
    },

    hideMessage: function (target, mid) {
      return request('POST', '/api/message/hide', {
        body: { user: state.user, message2: target, mid: mid }
      });
    },

    send: function (target, text, mid, fileInfo, voiceInfo) {
      const id = mid || ('web-' + Date.now() + '-' + Math.random().toString(16).slice(2));
      state.lastMid = id;
      const body = {
        user: state.user,
        id: state.id,
        message2: target,
        message: text,
        mid: id
      };
      if (fileInfo && fileInfo.id) body.file = fileInfo;
      if (voiceInfo) body.voice = voiceInfo;
      return request('POST', '/api/send', { body: body });
    },

    editMessage: function (target, mid, text) {
      return request('POST', '/api/message/edit', {
        body: { user: state.user, message2: target, mid: mid, message: text }
      });
    },

    deleteMessage: function (target, mid) {
      return request('POST', '/api/message/delete', {
        body: { user: state.user, message2: target, mid: mid }
      });
    },

    fileUrl: function (id) {
      return state.base + '/api/file?id=' + encodeURIComponent(id);
    },

    upload: async function (file, target) {
      const form = new FormData();
      form.append('file', file, file.name);
      const url = state.base + '/api/upload?' + query({
        user: state.user, message2: target
      });
      const headers = {
        'bypass-tunnel-reminder': 'true',
        'serveo-skip-browser-warning': 'true',
        'X-Pinggy-No-Screen': 'true'
      };
      if (state.token) headers.Authorization = 'Bearer ' + state.token;
      let response;
      try {
        response = await fetch(url, { method: 'POST', headers: headers, body: form });
      } catch (err) {
        return { ok: false, error: 'network', detail: String(err) };
      }
      const raw = await response.text();
      let data = {};
      try { data = raw ? JSON.parse(raw) : {}; } catch (e) { data = { raw: raw.slice(0, 200) }; }
      if (response.status === 401) return handleUnauthorized(data);
      data.status = response.status;
      if (typeof data.ok === 'undefined') data.ok = response.ok;
      if (data.ok && data.file) data.file.url = Api.fileUrl(data.file.id);
      return data;
    },

    uploadGroupAvatar: async function (file, groupName) {
      const form = new FormData();
      form.append('file', file, file.name);
      const url = state.base + '/api/group/avatar?' + query({
        user: state.user, group: groupName
      });
      const headers = {
        'bypass-tunnel-reminder': 'true',
        'serveo-skip-browser-warning': 'true',
        'X-Pinggy-No-Screen': 'true'
      };
      if (state.token) headers.Authorization = 'Bearer ' + state.token;
      let response;
      try {
        response = await fetch(url, { method: 'POST', headers: headers, body: form });
      } catch (err) {
        return { ok: false, error: 'network', detail: String(err) };
      }
      const raw = await response.text();
      let data = {};
      try { data = raw ? JSON.parse(raw) : {}; } catch (e) { data = { raw: raw.slice(0, 200) }; }
      if (response.status === 401) return handleUnauthorized(data);
      data.status = response.status;
      if (typeof data.ok === 'undefined') data.ok = response.ok;
      return data;
    },

    deleteFile: function (id) {
      return request('POST', '/api/file/delete', { body: { id: id } });
    },

    files: function (target, limit) {
      return request('GET', '/api/files', {
        query: query({ user: state.user, with: target, limit: limit || 100 })
      });
    },

    createGroup: function (name) {
      return request('POST', '/api/group/create', { body: { group: name } });
    },

    joinGroup: function (name) {
      return request('POST', '/api/group/join', { body: { group: name } });
    },

    leaveGroup: function (name) {
      return request('POST', '/api/group/leave', { body: { group: name } });
    },

    renameGroup: function (oldName, newName) {
      return request('POST', '/api/group/rename', { body: { group: oldName, name: newName } });
    },

    addGroupMember: function (groupName, peer) {
      return request('POST', '/api/group/member/add', { body: { group: groupName, peer: peer } });
    },

    removeGroupMember: function (groupName, peer) {
      return request('POST', '/api/group/member/remove', { body: { group: groupName, peer: peer } });
    },

    deleteGroup: function (name) {
      return request('POST', '/api/group/delete', { body: { group: name } });
    },

    clearGroupHistory: function (name) {
      return request('POST', '/api/group/clear_history', { body: { group: name } });
    },

    clearDirectHistory: function (peer) {
      return request('POST', '/api/group/direct_clear_history', { body: { peer: peer } });
    }
  };

  global.MeowApi = Api;
})(window);