// ============================================================================
//  ТОЧКА ПОДКЛЮЧЕНИЯ ВАШЕГО АГЕНТА
// ============================================================================
// Приложение ничего не знает о сценариях кейса: оно показывает то, что пришлёт агент.
// Подключить агента можно двумя способами:
//
//  1) Свой бэкенд (рекомендуем). Задайте REACT_APP_AGENT_URL — приложение будет слать
//       POST <AGENT_URL>
//       Authorization: Bearer <токен абонента со стенда>
//       { "message": "текст абонента", "history": [{role, content}, ...] }
//     Если агент прислал dialogue_state в ответе, приложение вернёт это поле у той же реплики ассистента в history.
//     Ответ — поток SSE (Content-Type: text/event-stream, строки `data: {событие}`)
//     или обычный JSON { "events": [ {событие}, ... ] }.
//     Токен абонента ваш бэкенд передаёт стенду как есть: так агент видит только этого абонента.
//
//  2) Прямо здесь: перепишите runAgent() ниже.
//
// События агента (поля, которых нет, можно не присылать):
//   { "type": "status",  "label": "Проверяю баланс…" }            — шаг, пока стенд отвечает
//   { "type": "message", "text": "…", "buttons": [кнопки] }          — ответ (**жирный**, [ссылка](https://…))
//   { "type": "card", "title": "Ваш тариф", "rows": [{"label": "Баланс", "value": "133,54 ₽"}],
//     "buttons": [кнопки] }                                          — карточка с цифрами
//   { "type": "handoff", "text": "…", "summary": "…", "question": "…", "checked": ["…"] }
//                                                                    — передать оператору (приложение вызовет /handoff)
//   { "type": "error", "text": "…" }
//   Для временного сообщения или ошибки передайте transient: true, чтобы показать их без сохранения в истории.
//
// Кнопки:
//   { "kind": "reply",   "label": "Не работает интернет", "text": "Не работает интернет" }  — отправит текст
//   { "kind": "link",    "label": "Пройти проверку", "url": "https://…" }                    — откроет ссылку
//   { "kind": "service", "label": "Подключить 3 ГБ", "service_id": 1740, "action": "activate" }
//        — приложение САМО проведёт подтверждение: покажет цену и условия из профиля,
//          по нажатию абонента вызовет /services/check, попросит код из SMS и вызовет
//          /services/confirm. Агенту вызывать эти методы не нужно и нельзя.
//   { "kind": "handoff", "label": "Позвать оператора", "summary": "…" }
// ============================================================================

import { flushAgentProfileUpdates } from './stand';

const AGENT_URL = process.env.REACT_APP_AGENT_URL || '';

/**
 * Обработать сообщение абонента. Асинхронный генератор событий (см. выше).
 * @param {{message: string, history: Array<{role: string, content: string, dialogue_state?: {active_intent: number, pending_question?: string|null}}>, token: string}} ctx
 */
export async function* runAgent(ctx) {
  if (AGENT_URL) {
    yield* remoteAgent(ctx);
    return;
  }
  yield* demoAgent(ctx);
}

/**
 * Бонус «агент сам замечает проблему»: вызывается при открытии главного экрана.
 * Верните null или { title, text, message } — на главной появится плашка,
 * кнопка которой откроет чат и отправит message от имени абонента.
 */
export async function proactiveHint({ token, signal }) {
  if (AGENT_URL) {
    try {
      const r = await fetch(AGENT_URL.replace(/\/$/, '') + '/proactive', {
        method: 'POST', signal,
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
        body: '{}',
      });
      if (r.ok) return (await r.json()) || null;
    } catch (e) { /* необязательный метод */ }
  }
  return null;
}

// --- удалённый агент: SSE или JSON ---
async function* remoteAgent({ message, history, token, signal }) {
  await flushAgentProfileUpdates(signal);
  const r = await fetch(AGENT_URL, {
    method: 'POST', signal,
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream, application/json', Authorization: `Bearer ${token}` },
    body: JSON.stringify({ message, history }),
  });
  if (!r.ok) throw new Error(`Агент ответил ${r.status}`);
  const ctype = r.headers.get('content-type') || '';
  if (!ctype.includes('text/event-stream') || !r.body) {
    const data = await r.json();
    for (const ev of data.events || []) yield ev;
    return;
  }
  const reader = r.body.getReader();
  const decoder = new TextDecoder();
  let buf = '';
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) return;
      buf += decoder.decode(value, { stream: true });
      const parts = buf.split('\n\n');
      buf = parts.pop();
      for (const chunk of parts) {
        const data = chunk.split('\n').filter((l) => l.startsWith('data:')).map((l) => l.slice(5).trim()).join('\n');
        if (!data || data === '[DONE]') continue;
        try { yield JSON.parse(data); } catch (e) { /* пропускаем битую строку */ }
      }
    }
  } finally {
    // После handoff потребитель завершает чтение до конца потока.
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

// --- заглушка: агент не подключён, показываем возможности интерфейса ---
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function* demoAgent({ message }) {
  if ((message || '').trim().toLowerCase() !== '/demo') {
    yield {
      type: 'message',
      text: 'Агент пока не подключён. Задайте **REACT_APP_AGENT_URL** или перепишите `runAgent()` в src/agent.js.',
      buttons: [
        { kind: 'reply', label: 'Показать возможности интерфейса', text: '/demo' },
        { kind: 'handoff', label: 'Проверить передачу оператору', summary: 'Демо: проверка передачи диалога оператору.' },
      ],
    };
    return;
  }
  yield { type: 'status', label: 'Шаг 1: так выглядит прогресс, пока стенд отвечает…' };
  await sleep(700);
  yield { type: 'status', label: 'Шаг 2: предыдущий шаг отмечается галочкой…' };
  await sleep(700);
  yield {
    type: 'card',
    title: 'Карточка с цифрами',
    rows: [{ label: 'Поле', value: 'Значение' }, { label: 'Ещё поле', value: '123,45 ₽' }],
  };
  yield {
    type: 'message',
    text: 'Текст с **жирным** и [ссылкой](https://example.com). Ниже — кнопки всех видов. '
      + 'Кнопка услуги запускает настоящее подтверждение на стенде (роуминг бесплатный, его можно включать и выключать). Кнопка пополнения выдаёт ссылку на оплату, платит человек.',
    buttons: [
      { kind: 'reply', label: 'Ответ-кнопка', text: 'Нажата ответ-кнопка' },
      { kind: 'link', label: 'Ссылка', url: 'https://example.com' },
      { kind: 'service', label: 'Переключить «Роуминг»', service_id: 5, action: 'auto' },
      { kind: 'topup', label: 'Пополнить на 100 ₽', amount: 100 },
    ],
  };
}
