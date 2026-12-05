import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import { runAgent } from './agent';
import { buildRequestHistory } from './chatHistory';
import * as stand from './stand';

jest.mock('./agent', () => ({ runAgent: jest.fn(), proactiveHint: async () => null }));

let root;
const originalFetch = global.fetch;
const question = 'Не работает интернет';

async function click(label) {
  const element = [...document.querySelectorAll('button, .row-tt')]
    .find((node) => node.textContent === label || node.getAttribute('aria-label') === label);
  expect(element).toBeDefined();
  await act(async () => element.click());
}

async function openChat() {
  await click('Поддержка');
  await click('Чат с ассистентом');
}

function delayedReply() {
  let finish;
  const finalEvent = new Promise((resolve) => { finish = resolve; });
  runAgent.mockImplementationOnce(async function* () {
    yield { type: 'status', label: 'Идёт проверка' };
    yield await finalEvent;
  });
  return finish;
}

beforeEach(async () => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  HTMLElement.prototype.scrollIntoView = jest.fn();
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({ access_token: 'test-token' }) }));
  jest.spyOn(stand, 'getProfile').mockResolvedValue({});
  await stand.login('9000000001', 'test');
  root = createRoot(document.body.appendChild(document.createElement('div')));
  await act(async () => root.render(<App />));
  await openChat();
});

afterEach(() => {
  jest.useRealTimers();
  act(() => root.unmount());
  document.body.replaceChildren();
  stand.logout();
  global.fetch = originalFetch;
  delete HTMLElement.prototype.scrollIntoView;
  delete global.IS_REACT_ACT_ENVIRONMENT;
  jest.restoreAllMocks();
  runAgent.mockReset();
});

test('a status does not extend the limit and a late reply cannot change the chat', async () => {
  jest.useFakeTimers();
  const finish = delayedReply();
  await click(question);
  const { signal } = runAgent.mock.calls[0][0];
  expect(document.body.textContent).toContain('Идёт проверка');
  await act(async () => jest.advanceTimersByTime(6000));
  expect(signal.aborted).toBe(true);
  expect(document.body.textContent).toContain('Ответ задерживается');
  expect(document.querySelector('.conv-clear').disabled).toBe(false);
  await act(async () => finish({ type: 'message', text: 'Устаревший ответ.' }));
  expect(document.body.textContent).not.toContain('Устаревший ответ.');
});

test('an automatic handoff uses only the time left after classification', async () => {
  jest.useFakeTimers();
  const finish = delayedReply();
  let confirm;
  const handoff = jest.spyOn(stand, 'handoff').mockImplementation(() =>
    new Promise((resolve) => { confirm = resolve; }));
  await click(question);
  await act(async () => jest.advanceTimersByTime(3500));
  await act(async () => finish({ type: 'handoff', question }));
  expect(handoff).toHaveBeenCalledTimes(1);
  const [, signal] = handoff.mock.calls[0];
  expect(signal.aborted).toBe(false);
  await act(async () => jest.advanceTimersByTime(2500));
  expect(signal.aborted).toBe(true);
  expect(document.body.textContent).toContain('Подтверждение от оператора пока не получено');
  await act(async () => confirm({ ticket_id: 'ticket-late', message: 'Готово' }));
  expect(handoff).toHaveBeenCalledTimes(1);
  expect(document.body.textContent).not.toContain('ticket-late');
  expect(document.querySelector('.conv-name').textContent).toBe('Виртуальный ассистент');
});

test('a reply arriving on another screen is restored and sent as dialogue history', async () => {
  const finish = delayedReply();
  await click(question);
  await click('Назад');
  await act(async () => finish({
    type: 'message', text: 'Проверили пакеты.', buttons: [{ kind: 'reply', label: 'Подробнее' }],
  }));
  await click('Чат с ассистентом');
  expect(document.body.textContent).toContain('Проверили пакеты.');

  await act(async () => root.render(null));
  await act(async () => root.render(<App />));
  await openChat();
  expect(document.body.textContent).not.toContain('Идёт проверка');
  runAgent.mockReturnValueOnce([]);
  await click('Подробнее');
  expect(runAgent).toHaveBeenLastCalledWith(expect.objectContaining({
    message: 'Подробнее',
    history: [
      { role: 'user', content: question },
      { role: 'assistant', content: 'Проверили пакеты.' },
    ],
  }));
});

test('a clarification survives reload and each subsequent assistant turn carries its own topic', async () => {
  const pending = { active_intent: 3, pending_question: 'Интернет не работает везде или в одном месте?' };
  const balance = { active_intent: 15 };
  const switchTopic = 'Сколько денег на счёте?';
  runAgent.mockReturnValueOnce([{
    type: 'message', text: pending.pending_question, dialogue_state: pending,
    buttons: [{ kind: 'reply', label: switchTopic }],
  }]);
  await click(question);
  await act(async () => root.render(null));
  await act(async () => root.render(<App />));
  await openChat();

  runAgent.mockReturnValueOnce([{
    type: 'card', title: 'Баланс', rows: [{ label: 'Доступно', value: '100 ₽' }],
    dialogue_state: balance, buttons: [{ kind: 'reply', label: 'Подробнее' }],
  }]);
  await click(switchTopic);
  const previous = [
    { role: 'user', content: question },
    { role: 'assistant', content: pending.pending_question, dialogue_state: pending },
  ];
  expect(runAgent).toHaveBeenLastCalledWith(expect.objectContaining({ history: previous }));

  runAgent.mockReturnValueOnce([]);
  await click('Подробнее');
  expect(runAgent).toHaveBeenLastCalledWith(expect.objectContaining({ history: [
    ...previous, { role: 'user', content: switchTopic },
    { role: 'assistant', content: 'Баланс\nДоступно: 100 ₽', dialogue_state: balance },
  ] }));
  await click('Очистить');
  runAgent.mockReturnValueOnce([]);
  await click(question);
  expect(runAgent).toHaveBeenLastCalledWith(expect.objectContaining({ history: [] }));
});

test('after reload the agent sees the last 20 customer messages and all their replies', async () => {
  const exchanges = [];
  for (let i = 1; i <= 21; i++) {
    const text = i === 1 ? question : `Обращение ${i}`;
    const state = { active_intent: 3, pending_question: `Где вы были при проверке №${i}?` };
    runAgent.mockReturnValueOnce([
      { type: 'status', label: 'Идёт проверка' },
      { type: 'message', text: state.pending_question, dialogue_state: state },
      {
        type: 'card', title: 'Проверка', rows: [{ label: 'Номер', value: String(i) }],
        buttons: [{ kind: 'reply', label: `Обращение ${i + 1}` }],
      },
    ]);
    await click(text);
    exchanges.push([
      { role: 'user', content: text },
      { role: 'assistant', content: state.pending_question, dialogue_state: state },
      { role: 'assistant', content: `Проверка\nНомер: ${i}` },
    ]);
  }
  // The 21st request can still use the very first exchange.
  expect(runAgent).toHaveBeenLastCalledWith(expect.objectContaining({ history: exchanges.slice(0, 20).flat() }));

  await act(async () => root.render(null));
  await act(async () => root.render(<App />));
  await openChat();
  expect(document.body.textContent).toContain(question);
  expect(document.body.textContent).not.toContain('Идёт проверка');
  runAgent.mockReturnValueOnce([]);
  await click('Обращение 22');
  expect(runAgent).toHaveBeenLastCalledWith(expect.objectContaining({
    message: 'Обращение 22', history: exchanges.slice(1).flat(),
  }));
});

test('transport limit keeps complete recent exchanges, even with many replies per user', () => {
  const manyReplies = Array.from({ length: 205 }, (_, i) => ({ role: 'assistant', text: `Ответ ${i}` }));
  const messages = [{ role: 'user', text: question }, ...manyReplies];
  const history = buildRequestHistory(messages);
  expect(history).toHaveLength(200);
  expect(history[0]).toEqual({ role: 'user', content: question });
  expect(history[1].content).toBe('Ответ 6');
  expect(history[199].content).toBe('Ответ 204');

  const latest = { role: 'user', text: 'Есть новости?' };
  expect(buildRequestHistory([...messages, latest, { role: 'assistant', error: true, text: 'Ошибка соединения' }]))
    .toEqual([{ role: 'user', content: latest.text }]);
});

test('a delayed handoff from the previous subscriber cannot affect a new session', async () => {
  const finish = delayedReply();
  const handoff = jest.spyOn(stand, 'handoff');
  await click(question);
  const { signal } = runAgent.mock.calls[0][0];
  await click('Назад');
  await click('Главная');
  await click('Меню абонента');
  await click('⇄ Сменить абонента');
  expect(signal.aborted).toBe(true);

  await act(async () => root.render(null));
  await stand.login('9000000002', 'test');
  await act(async () => root.render(<App />));
  await openChat();
  await act(async () => finish({ type: 'handoff', question }));
  expect(handoff).not.toHaveBeenCalled();
  expect(stand.loadChat()).toBeNull();
  expect(document.querySelector('.chat-empty')).not.toBeNull();
});

test('knowledge answer is visible and article excerpts are collapsed', async () => {
  const text = 'В Китае роуминг не предоставляется.';
  runAgent.mockReturnValueOnce([{ type: 'card', title: 'Из базы знаний МОТИВ',
    text, collapsible_sources: true, rows: [{ label: 'Роуминг', value: 'Содержимое статьи' }] }]);
  await click(question);
  expect(document.querySelector('.kv-card p').textContent).toBe(text);
  expect(document.querySelector('.kv-card details').open).toBe(false);
  expect(document.querySelector('details .kv-row').textContent).toContain('Содержимое статьи');
});
