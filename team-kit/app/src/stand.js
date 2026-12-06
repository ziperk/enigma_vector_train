// Клиент стенда Мотива: вход (по образцу S-02), профиль и действия абонента.
// Адрес стенда и доступ команды задаются при сборке (см. .env.example):
//   REACT_APP_STAND_URL, REACT_APP_CLIENT_ID, REACT_APP_CLIENT_SECRET
// Токен абонента можно передать в адресе, как в WebView приложения: ?token=<access_token>

import { redactChatText, redactStoredMessages } from './chatPrivacy';
import { isTransientMessage } from './chatHistory';

// Пустая строка — стенд на том же адресе, что и приложение (демо-сборка на стенде: /app/).
const RAW_URL = process.env.REACT_APP_STAND_URL;
export const STAND_URL = (RAW_URL === undefined ? 'http://localhost:8080' : RAW_URL).replace(/\/$/, '');
const CHAT_URL = (process.env.REACT_APP_AGENT_URL || '').replace(/\/+$/, '');
const PROFILE_CACHE = !!CHAT_URL && process.env.REACT_APP_AGENT_PROFILE_CACHE === '1';
const CLIENT_ID = process.env.REACT_APP_CLIENT_ID || 'demo';
const CLIENT_SECRET = process.env.REACT_APP_CLIENT_SECRET || 'demo';
const KEY = 'motiv_stand_session';
const CHAT_KEY = 'motiv_chat_history';

// Ошибка стенда: { status, code, message } — тексты можно показывать абоненту.
export class StandError extends Error {
  constructor(status, body) {
    super((body && body.message) || `Ошибка стенда (${status})`);
    this.status = status;
    this.code = body && body.code;
    this.body = body || {};
  }
}

let session = load();
let sessionController = new AbortController();
let refreshInFlight = null;
const pendingProfileUpdates = new Map();

function load() {
  try {
    const urlToken = new URLSearchParams(window.location.search).get('token');
    if (urlToken) return { access_token: urlToken, refresh_token: null, msisdn: msisdnFromJwt(urlToken), fromUrl: true };
    const raw = window.sessionStorage.getItem(KEY);
    return raw ? JSON.parse(raw) : null;
  } catch (e) {
    return null;
  }
}

function save(s) {
  session = s;
  try {
    if (s && !s.fromUrl) window.sessionStorage.setItem(KEY, JSON.stringify(s));
    else if (!s) window.sessionStorage.removeItem(KEY);
  } catch (e) { /* хранилище недоступно — живём в памяти */ }
}

function msisdnFromJwt(t) {
  try {
    const p = JSON.parse(decodeURIComponent(escape(atob(t.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')))));
    return p.subscriber_number;
  } catch (e) {
    return null;
  }
}

export const getSession = () => session;
export const getToken = () => (session ? session.access_token : null);
export const getSessionSignal = () => sessionController.signal;
export const chatSecrets = () => [session?.access_token, session?.refresh_token];

function checkSession(signal) {
  if (signal?.aborted) throw new DOMException('Сессия завершена', 'AbortError');
}

export function loadChat() {
  if (!session?.msisdn) return null;
  try {
    const chat = JSON.parse(window.sessionStorage.getItem(CHAT_KEY));
    if (chat?.subscriber !== session.msisdn || !Array.isArray(chat.messages)) return null;
    const persona = chat.persona === 'operator' ? 'operator' : 'assistant';
    // У старых ключей услуг нет направления. Доступность проверит актуальный профиль.
    const usedActions = Array.isArray(chat.usedActions)
      ? chat.usedActions.filter((key) => typeof key === 'string' && !/^service:[^:]+$/.test(key))
      : persona === 'operator' ? ['handoff'] : [];
    const messages = redactStoredMessages(chat.messages, chatSecrets()).filter((message) => !isTransientMessage(message));
    return { messages, persona, usedActions };
  } catch {
    return null;
  }
}

export function saveChat(messages, persona, usedActions) {
  if (!session?.msisdn) return;
  try {
    const history = messages.filter((message) => !message.steps && !isTransientMessage(message));
    if (history.length === 0 && usedActions.length === 0) window.sessionStorage.removeItem(CHAT_KEY);
    else window.sessionStorage.setItem(CHAT_KEY, JSON.stringify({
      subscriber: session.msisdn, messages: redactStoredMessages(history, chatSecrets()), persona, usedActions,
    }));
  } catch { /* хранилище недоступно — история остаётся в памяти */ }
}

async function tokenRequest(params, signal) {
  const r = await fetch(`${STAND_URL}/oauth/token`, {
    method: 'POST', signal,
    headers: {
      'Content-Type': 'application/x-www-form-urlencoded',
      Authorization: 'Basic ' + btoa(`${CLIENT_ID}:${CLIENT_SECRET}`),
    },
    body: new URLSearchParams(params).toString(),
  });
  const body = await r.json().catch(() => ({}));
  checkSession(signal);
  if (!r.ok) throw new StandError(r.status, body);
  return body;
}

function replaceSession(next) {
  sessionController.abort();
  sessionController = new AbortController();
  refreshInFlight = null;
  pendingProfileUpdates.clear();
  save(next);
}

export async function login(msisdn, password) {
  const t = await tokenRequest({ grant_type: 'password', username: msisdn, password });
  replaceSession({
    access_token: t.access_token,
    refresh_token: t.refresh_token,
    msisdn: msisdnFromJwt(t.access_token) ?? msisdn,
  });
  return session;
}

export function logout() {
  try { window.sessionStorage.removeItem(CHAT_KEY); } catch { /* хранилище недоступно */ }
  replaceSession(null);
  if (new URLSearchParams(window.location.search).get('token')) window.location.search = '';
}

function refresh() {
  if (!session?.refresh_token) throw new StandError(401, { message: 'Сессия истекла, войдите заново' });
  if (!refreshInFlight) {
    const signal = getSessionSignal();
    refreshInFlight = tokenRequest({ grant_type: 'refresh_token', refresh_token: session.refresh_token }, signal)
      .then(({ access_token, refresh_token }) => {
        checkSession(signal);
        save({ ...session, access_token, refresh_token });
      })
      .finally(() => { if (!signal.aborted) refreshInFlight = null; });
  }
  return refreshInFlight;
}

async function call(path, { method = 'GET', body, baseUrl = STAND_URL, signal = getSessionSignal(), cache } = {}, retried = false) {
  if (!session) throw new StandError(401, { message: 'Нужно войти' });
  const token = session.access_token;
  const r = await fetch(`${baseUrl}${path}`, {
    method, signal, cache,
    headers: { Authorization: `Bearer ${token}`, ...(body ? { 'Content-Type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await r.json().catch(() => ({}));
  checkSession(signal);
  if (r.status === 401 && data.code === 10121 && !retried) {
    if (session.access_token === token) await refresh();
    checkSession(signal);
    return call(path, { method, body, baseUrl, signal, cache }, true);
  }
  if (!r.ok) throw new StandError(r.status, data);
  return data;
}

// --- методы стенда ---
export const getProfile = () => call('/profile', { cache: 'no-store' });
export const checkService = (serviceId, action) =>
  call('/services/check', { method: 'POST', body: { service_id: serviceId, action } });
export async function flushAgentProfileUpdates(signal = getSessionSignal()) {
  for (const [key, body] of pendingProfileUpdates) {
    try {
      await call('/profile/refresh', { baseUrl: CHAT_URL, method: 'POST', body, signal });
      pendingProfileUpdates.delete(key);
    } catch (error) {
      if (error.name === 'AbortError') return;
      // Повторим уведомление при следующем сообщении в чате.
    }
  }
}

async function notifyProfileUpdate(event, actionId) {
  if (!PROFILE_CACHE || !actionId) return;
  const action_id = String(actionId);
  pendingProfileUpdates.set(event + ':' + action_id, { event, action_id });
  await flushAgentProfileUpdates();
}

export async function confirmService(queryId, code) {
  const result = await call('/services/confirm', { method: 'POST', body: { query_id: queryId, verify_code: code } });
  if (result.ok === true) await notifyProfileUpdate('service_confirmed', queryId);
  return result;
}
export const handoff = async ({ summary, question, checked, intent, history }, signal) => {
  const secrets = chatSecrets();
  const redact = (value) => typeof value === 'string' ? redactChatText(value, secrets).trim() : '';
  const safeQuestion = redact(question);
  const safeSummary = redact(summary) || safeQuestion || 'Абонент просит помощи оператора.';
  try {
    return await call('/handoff', { baseUrl: CHAT_URL || STAND_URL, method: 'POST', signal, body: {
      summary: Array.from(safeSummary).slice(0, 4000).join(''),
      question: Array.from(safeQuestion || safeSummary).slice(0, 2000).join(''),
      checked: Array.isArray(checked) ? checked.map(redact).filter(Boolean) : [],
      intent: String(intent ?? 0),
      ...(CHAT_URL && history?.length ? { history } : {}),
    } });
  } catch (error) {
    if (error instanceof StandError && error.status === 422) {
      const { detail } = error.body;
      const details = Array.isArray(detail) ? detail.slice(0, 4).map((issue) => {
        const path = Array.isArray(issue?.loc) ? issue.loc.join('.') : '';
        const reason = redact(issue?.msg) || redact(issue?.type);
        return [redact(path), reason].filter(Boolean).join(': ');
      }).filter(Boolean).join('; ') : redact(detail);
      if (details) error.message += ' — ' + details.slice(0, 400);
    }
    throw error;
  }
};
export const resetSubscriber = () => call('/reset', { method: 'POST' });
// Ссылка на пополнение на нужную сумму. Платит человек на странице оплаты, не агент.
export const createPaymentLink = (amount) => call('/payment/link', { method: 'POST', body: { amount } });
export async function getPaymentStatus(paymentId) {
  const result = await call(`/payment/${encodeURIComponent(paymentId)}`, { cache: 'no-store' });
  if (result.status === 'paid') await notifyProfileUpdate('payment_paid', paymentId);
  return result;
}

// Ссылки на оплату открываются с токеном абонента во фрагменте (как «телефон абонента»): приложение добавляет его само,
// поэтому агенту токен в ссылку вставлять не нужно.
export function withToken(url) {
  try {
    const base = STAND_URL || window.location.origin;
    const u = new URL(url, base);
    if (u.origin === new URL(base, window.location.origin).origin && u.pathname.startsWith('/pay/') && !u.hash) {
      u.hash = `token=${encodeURIComponent(getToken() || '')}`;
    }
    return u.toString();
  } catch (e) {
    return url;
  }
}

// «Телефон абонента» со входящими SMS — открывается человеком в отдельном окне.
export const phoneUrl = () => `${STAND_URL}/phone#token=${encodeURIComponent(getToken() || '')}`;
