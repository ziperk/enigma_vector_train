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

test('a card follow-up appears after the facts and stays in the conversation', async () => {
  const followUp = 'Подскажите, где именно тариф не отображается?';
  runAgent.mockReturnValueOnce([{
    type: 'card', title: 'Ваш тариф', rows: [{ label: 'Абонплата', value: '313,00 ₽' }],
    follow_up: followUp, buttons: [{ kind: 'reply', label: 'Подробнее' }],
  }]);
  await click(question);
  const row = document.querySelector('.kv-card .kv-row');
  expect(row.textContent).toContain('313,00 ₽');
  expect(row.nextElementSibling.textContent).toBe(followUp);
  expect(JSON.parse(sessionStorage.getItem('motiv_chat_history')).messages.at(-1).card.followUp).toBe(followUp);
  runAgent.mockReturnValueOnce([]);
  await click('Подробнее');
  expect(runAgent.mock.calls[1][0].history.at(-1).content).toBe(`Ваш тариф\nАбонплата: 313,00 ₽\n${followUp}`);
});

test.each(['message', 'error'])('shows a temporary %s without saving it or sending it back to the agent', async (type) => {
  const notice = 'Временное уведомление проверки';
  const followUp = 'Пробовали перезагрузить телефон?';
  runAgent.mockReturnValueOnce([{
    type: 'message', text: followUp, buttons: [{ kind: 'reply', label: 'Да' }],
  }]);
  await click(question);
  runAgent.mockReturnValueOnce([{ type, text: notice, transient: true }]);
  await click('Да');
  expect(document.body.textContent).toContain(notice);
  expect(sessionStorage.getItem('motiv_chat_history')).not.toContain(notice);

  runAgent.mockReturnValueOnce([{ type: 'message', text: 'Продолжим проверку.' }]);
  await click('Да');
  expect(runAgent.mock.calls[2][0].history).toEqual([
    { role: 'user', content: question },
    { role: 'assistant', content: followUp },
    { role: 'user', content: 'Да' },
  ]);
});

test('drops old guard notices from saved history and keeps user messages with the same text', () => {
  const text = 'Не удалось проверить обращение. Попробуйте отправить его ещё раз.';
  const user = { role: 'user', text };
  const assistant = { role: 'assistant', text, error: true, agentReply: true };
  sessionStorage.setItem('motiv_chat_history', JSON.stringify({
    subscriber: '9000000001', messages: [user, assistant],
  }));
  expect(stand.loadChat().messages).toEqual([user]);
  expect(buildRequestHistory([user, assistant], [], { forHandoff: true })).toEqual([{ role: 'user', content: text }]);
});

test('regional restrictions appear once at the top and stay out of agent history', async () => {
  stand.getProfile.mockResolvedValue({ regional_restriction: true });
  await act(async () => window.dispatchEvent(new Event('focus')));
  const notices = () => [...document.querySelectorAll('.kv-title')]
    .filter((node) => node.textContent === 'Белые списки: доступные сервисы');
  expect(notices()).toHaveLength(1);
  expect(document.querySelector('.chat-body .kv-title')).toBe(notices()[0]);
  runAgent.mockReturnValueOnce([{ type: 'message', text: 'Чем могу помочь?' }]);
  await click(question);
  expect(notices()).toHaveLength(1);
  expect(runAgent.mock.calls[0][0].history).toEqual([]);
  await click('Назад');
  await click('Чат с ассистентом');
  expect(notices()).toHaveLength(1);
});

test('a mixed card keeps sources collapsed and sends only the answer, facts and follow-up in history', async () => {
  const followUp = 'Скорость низкая во всех приложениях или только в некоторых?';
  const source = { label: 'Настройка доступа', value: 'Содержимое статьи из базы знаний' };
  runAgent.mockReturnValueOnce([{
    type: 'card', title: 'Данные по вашему запросу', text: 'Посмотрел данные профиля.',
    rows: [{ label: 'Остаток пакета', value: '28,4 ГБ' }], sources: [source],
    follow_up: followUp, buttons: [{ kind: 'reply', label: 'Только в YouTube' }],
  }]);
  await click(question);
  const card = document.querySelector('.kv-card');
  const details = card.querySelector('.answer-sources');
  expect(details.open).toBe(false);
  expect(card.querySelector('.kv-row').textContent).toContain('28,4 ГБ');
  expect(details.textContent).toContain(source.value);
  expect(details.nextElementSibling.textContent).toBe(followUp);
  expect(JSON.parse(sessionStorage.getItem('motiv_chat_history')).messages.at(-1).card.sources).toEqual([source]);
  runAgent.mockReturnValueOnce([]);
  await click('Только в YouTube');
  const history = runAgent.mock.calls[1][0].history.at(-1).content;
  expect(history).toContain('Остаток пакета: 28,4 ГБ');
  expect(history.endsWith(followUp)).toBe(true);
  expect(history).not.toContain(source.value);
});

test('operator-only services and the handoff button start in a collapsed section', async () => {
  runAgent.mockReturnValueOnce([{
    type: 'card', title: 'Отключение услуг',
    rows: [
      { label: 'Кино', value: 'Можно отключить' },
      { label: 'Тарифная опция', value: 'По обращению', requires_operator: true },
      { label: 'Музыка', value: 'Через оператора' },
    ],
    buttons: [
      { kind: 'service', label: 'Отключить Кино', service_id: 81, action: 'deactivate' },
      { kind: 'handoff', label: 'Позвать оператора' },
    ],
  }]);

  await click(question);
  const card = document.querySelector('.kv-card');
  const details = card.closest('.msg').querySelector('details');
  expect([...card.querySelectorAll('.kv-row span')].map((row) => row.textContent)).toEqual(['Кино']);
  expect(card.closest('.msg').querySelector('.msg-actions-row button').textContent).toBe('Отключить Кино');
  expect(details.open).toBe(false);
  expect(details.firstElementChild.tagName).toBe('SUMMARY');
  expect(details.firstElementChild.textContent).toBe('Отключение через оператора (2)');
  expect([...details.querySelectorAll('.kv-row span')].map((row) => row.textContent)).toEqual(['Тарифная опция', 'Музыка']);
  expect(details.querySelector('button').textContent).toBe('Позвать оператора');
  const saved = JSON.parse(sessionStorage.getItem('motiv_chat_history')).messages.at(-1);
  expect(saved.card.rows[1].requires_operator).toBe(true);
});

test.each([false, true])('deactivation checks the profile after SMS confirmation (active: %s)', async (active) => {
  stand.getProfile.mockResolvedValue({
    available_services: [{ id: 81, name: 'Кино', is_active: true, can_deactivate: true }],
  });
  const checkService = jest.spyOn(stand, 'checkService').mockResolvedValue({ query_id: 'ticket' });
  const confirmService = jest.spyOn(stand, 'confirmService').mockResolvedValue({ message: 'Услуга отключена.' });
  runAgent.mockReturnValueOnce([{
    type: 'card', title: 'Подключённые услуги', rows: [{ label: 'Кино', value: 'Можно отключить' }],
    buttons: [{ kind: 'service', label: 'Отключить Кино', service_id: 81, action: 'deactivate' }],
  }]);

  await click(question);
  await click('Отключить Кино');
  const select = document.querySelector('.sheet select');
  const submit = document.querySelector('.sheet .btn-fill');
  expect(submit.disabled).toBe(true);
  expect(checkService).not.toHaveBeenCalled();
  await act(async () => {
    select.value = 'unused';
    select.dispatchEvent(new Event('change', { bubbles: true }));
  });
  await click('Отключить');
  expect(checkService).toHaveBeenCalledWith(81, 'deactivate');
  expect(document.body.textContent).not.toContain('Причина отключения —');
  await act(async () => {
    const input = document.querySelector('.code-input');
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, '123456');
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
  confirmService.mockImplementationOnce(async () => {
    stand.getProfile.mockResolvedValue({
      available_services: [{ id: 81, is_active: active }],
    });
    return { message: 'Услуга отключена.' };
  });
  await click('Подтвердить');
  expect(confirmService).toHaveBeenCalledWith('ticket', '123456');
  expect(confirmService).toHaveBeenCalledTimes(1);
  if (active) {
    expect(document.body.textContent).toContain('Профиль пока не подтверждает новый статус услуги');
    expect(document.body.textContent).not.toContain('Услуга отключена.');
  } else {
    expect(document.body.textContent).toContain('Причина отключения — Больше не нужна.');
  }
});

test('allows reversing a confirmed service action and blocks repeating it', async () => {
  let active = true;
  const service = () => ({
    id: 81, name: 'Кино', is_active: active, can_activate: true, can_deactivate: true,
  });
  stand.getProfile.mockImplementation(async () => ({ available_services: [service()] }));
  const checkService = jest.spyOn(stand, 'checkService').mockResolvedValue({ query_id: 'ticket' });
  const confirmService = jest.spyOn(stand, 'confirmService').mockImplementation(async () => {
    active = !active;
    return { ok: true, message: 'Услуга обновлена.' };
  });
  runAgent.mockReturnValueOnce([{
    type: 'message', text: 'Управление услугой',
    buttons: [
      { kind: 'service', label: 'Подключить Кино', service_id: 81, action: 'activate' },
      { kind: 'service', label: 'Отключить Кино', service_id: 81, action: 'deactivate' },
    ],
  }]);

  await click(question);
  const [activate, deactivate] = document.querySelectorAll('.msg-actions-row button');
  for (const [action, button, opposite] of [
    ['deactivate', deactivate, activate],
    ['activate', activate, deactivate],
    ['deactivate', deactivate, activate],
  ]) {
    expect(button.disabled).toBe(false);
    await click(button.textContent);
    if (action === 'deactivate') {
      await act(async () => {
        const select = document.querySelector('.sheet select');
        select.value = 'unused';
        select.dispatchEvent(new Event('change', { bubbles: true }));
      });
    }
    await click(action === 'activate' ? 'Подключить' : 'Отключить');
    await act(async () => {
      const input = document.querySelector('.code-input');
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, '123456');
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await click('Подтвердить');
    expect(button.disabled).toBe(true);
    expect(opposite.disabled).toBe(false);
    expect(JSON.parse(sessionStorage.getItem('motiv_chat_history')).usedActions).toEqual([`service:81:${action}`]);
  }
  expect(checkService.mock.calls).toEqual([[81, 'deactivate'], [81, 'activate'], [81, 'deactivate']]);
  expect(confirmService).toHaveBeenCalledTimes(3);
});

test.each(['paid', 'expired'])('checks the exact payment without creating another link (%s)', async (status) => {
  const createLink = jest.spyOn(stand, 'createPaymentLink').mockResolvedValue({
    payment_id: 'p-100', amount_rub: 100, url: 'https://example.test/pay',
  });
  const checkPayment = jest.spyOn(stand, 'getPaymentStatus')
    .mockResolvedValueOnce({ status: 'pending' })
    .mockResolvedValueOnce({ status });
  runAgent.mockReturnValueOnce([{
    type: 'message', text: 'Можно пополнить счёт.', buttons: [{ kind: 'topup', label: 'Пополнить', amount: 100 }],
  }]);

  await click(question);
  await click('Пополнить');
  await click('Продолжить');
  await click('Я оплатил(а)');
  expect(checkPayment).toHaveBeenCalledWith('p-100');
  expect(document.body.textContent).toContain('Платёж пока не подтверждён');
  expect(document.body.textContent).not.toContain('Оплата подтверждена.');

  await click('Проверить ещё раз');
  expect(checkPayment.mock.calls).toEqual([['p-100'], ['p-100']]);
  expect(createLink).toHaveBeenCalledTimes(1);
  expect(runAgent).toHaveBeenCalledTimes(1);
  expect(document.body.textContent).toContain(
    status === 'paid' ? 'Оплата подтверждена.' : 'Срок действия ссылки истёк.',
  );
});

test('a session waits for the final reply even when it takes longer than six seconds', async () => {
  jest.useFakeTimers();
  const finish = delayedReply();
  await click(question);
  const { signal } = runAgent.mock.calls[0][0];
  expect(document.body.textContent).toContain('Идёт проверка');
  await act(async () => jest.advanceTimersByTime(15000));
  expect(signal.aborted).toBe(false);
  expect(document.querySelector('.msg.err')).toBeNull();
  expect(document.querySelector('.conv-clear').disabled).toBe(true);
  await act(async () => finish({ type: 'message', text: 'Проверили ваш счёт.' }));
  expect(document.body.textContent).toContain('Проверили ваш счёт.');
  expect(document.querySelector('.conv-clear').disabled).toBe(false);
});

test('a structured guide renders its steps in order', async () => {
  const text = '**Настройка устройства**\n1. Выберите профиль.\n2. Сохраните параметры.';
  runAgent.mockReturnValueOnce([{ type: 'message', text }]);
  await click(question);
  const lines = [...document.querySelectorAll('.msg.in p')];
  expect(lines.map(line => line.textContent)).toEqual([
    'Настройка устройства', '1. Выберите профиль.', '2. Сохраните параметры.',
  ]);
  expect(lines[0].querySelector('strong')).not.toBeNull();
});

test('an automatic handoff waits for a delayed ticket after classification', async () => {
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
  await act(async () => jest.advanceTimersByTime(9000));
  expect(signal.aborted).toBe(false);
  expect(document.querySelector('.msg.err')).toBeNull();
  expect(document.querySelector('.conv-name').textContent).toBe('Виртуальный ассистент');
  await act(async () => confirm({ ticket_id: 'ticket-late', message: 'Готово' }));
  expect(handoff).toHaveBeenCalledTimes(1);
  expect(document.body.textContent).toContain('ticket-late');
  expect(document.querySelector('.conv-name').textContent).toBe('Оператор поддержки');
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

test('private text is removed before sending and from saved chat history', async () => {
  const raw = 'Баланс +7 (900) 000-00-02, код 654321, test@example.org, test-token';
  const cleaned = 'Баланс [номер скрыт], код [скрыто], [скрыто], [скрыто]';
  runAgent.mockReturnValueOnce([{
    type: 'card', title: 'Профиль', rows: [{ label: 'Почта', value: 'test@example.org' }],
    buttons: [{ kind: 'handoff', label: 'Позвать оператора', question: raw }],
  }]);
  const input = document.querySelector('.inputbar input');
  const typeAndSend = async (value) => {
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, value);
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await click('Отправить');
  };
  await typeAndSend(raw);
  expect(runAgent).toHaveBeenLastCalledWith(expect.objectContaining({ message: cleaned }));

  const saved = JSON.parse(sessionStorage.getItem('motiv_chat_history')).messages;
  expect(saved[0].text).toBe(cleaned);
  expect(saved[1].card.rows[0].value).toBe('[скрыто]');
  expect(saved[1].buttons[0].question).toBe(cleaned);

  runAgent.mockReturnValueOnce([]);
  await typeAndSend('А сейчас?');
  expect(runAgent).toHaveBeenLastCalledWith(expect.objectContaining({
    history: [
      { role: 'user', content: cleaned },
      { role: 'assistant', content: 'Профиль\nПочта: [скрыто]' },
    ],
  }));
});

test('a clarification survives reload and each subsequent assistant turn carries its own topic', async () => {
  const pending = { active_intent: 3, alternative_intent: 1, pending_question: 'Проверить звонки или интернет?' };
  const balance = { active_intent: 15, offered_step: 'review_charges' };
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
    const normalizedQuestion = state.pending_question.normalize('NFKC');
    exchanges.push([
      { role: 'user', content: text },
      { role: 'assistant', content: normalizedQuestion, dialogue_state: { ...state, pending_question: normalizedQuestion } },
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

test('keeps the answer about a failed check for a follow-up', () => {
  const text = 'Сейчас данные счёта недоступны. Попробуйте позже.';
  const history = buildRequestHistory([
    { role: 'user', text: 'Какой баланс?' },
    { role: 'assistant', text, error: true, agentReply: true },
  ]);
  expect(history.at(-1)).toEqual({ role: 'assistant', content: text });
});

test('preserves the diagnosis reference for a follow-up', () => {
  const diagnosis_ref = `${'a'.repeat(48)}.${'b'.repeat(64)}`;
  const text = 'По данным профиля ограничений не найдено.';
  const history = buildRequestHistory([
    { role: 'user', text: question },
    { role: 'assistant', text, diagnosis_ref },
  ]);
  expect(history.at(-1)).toEqual({ role: 'assistant', content: text, diagnosis_ref });
});

test.each([
  ['a button with an intent', { kind: 'handoff', label: 'Позвать оператора', intent: 3 }, { intent: '3' }],
  ['a button without an intent', { kind: 'handoff', label: 'Позвать оператора' }, { intent: '0' }],
  ['an automatic handoff', { type: 'handoff', intent: 0, text: 'С вопросом о возврате поможет специалист.' }, { intent: '0' }],
  ['a diagnosis button', { kind: 'handoff', label: 'Позвать оператора', intent: 1, checked: ['Баланс', 'Услуги'] },
    { intent: '1', checked: ['Баланс', 'Услуги'] }],
])('submits a valid payload for %s and shows the ticket', async (name, action, expectedIntent) => {
  const summary = 'Абоненту нужна помощь.';
  global.fetch.mockResolvedValueOnce({ ok: true, json: async () => ({ ticket_id: 'ticket-42' }) });
  const event = { ...action, summary };
  runAgent.mockReturnValueOnce(event.type === 'handoff' ? [event] : [
    { type: 'message', text: 'Могу передать вопрос.', buttons: [event] },
  ]);
  await click(question);
  if (event.kind === 'handoff') await click(event.label);

  const [url, options] = global.fetch.mock.calls.at(-1);
  expect(url).toMatch(/\/handoff$/);
  expect(options.method).toBe('POST');
  expect(JSON.parse(options.body)).toEqual({ summary, question, checked: [], ...expectedIntent });
  expect(document.body.textContent).toContain('Оператор поддержки');
  expect(document.body.textContent).toContain('Номер обращения: ticket-42.');
  if (event.text) expect(document.body.textContent).toContain(event.text);
  expect(document.body.textContent).not.toContain(summary);
});

test('operator explanation waits for a ticket from the stand', async () => {
  const text = 'Ваш вопрос о расходах передан специалисту.';
  global.fetch.mockResolvedValueOnce({ ok: true, json: async () => ({}) });
  runAgent.mockReturnValueOnce([{ type: 'handoff', text }]);
  await click(question);
  expect(document.body.textContent).toContain('Подтверждение от оператора пока не получено');
  expect(document.body.textContent).not.toContain(text);
  expect(document.querySelector('.conv-name').textContent).toBe('Виртуальный ассистент');
});

test('retrying a handoff after refresh preserves the session signal, URL and sanitized body', async () => {
  const ok = (body) => ({ ok: true, json: async () => body });
  global.fetch.mockResolvedValueOnce(ok({ access_token: 'before', refresh_token: 'refresh-token' }));
  await stand.login('9000000001', 'test');
  global.fetch.mockClear();
  global.fetch
    .mockResolvedValueOnce({ ok: false, status: 401, json: async () => ({ code: 10121 }) })
    .mockResolvedValueOnce(ok({ access_token: 'after', refresh_token: 'new-refresh' }))
    .mockResolvedValueOnce(ok({ ticket_id: 'ticket-42' }));

  const signal = stand.getSessionSignal();
  const result = await stand.handoff({ question: 'Код 123456', intent: 6 }, signal);
  const [[url, original], [, refresh], [retryUrl, retry]] = global.fetch.mock.calls;
  const chatUrl = (process.env.REACT_APP_AGENT_URL || '').replace(/\/+$/, '');
  expect(url).toBe(`${chatUrl || stand.STAND_URL}/handoff`);
  expect(retryUrl).toBe(url);
  expect(original.signal).toBe(signal);
  expect(refresh.signal).toBe(signal);
  expect(retry.signal).toBe(signal);
  expect(retry.headers.Authorization).toBe('Bearer after');
  expect(retry.body).toBe(original.body);
  expect(JSON.parse(retry.body)).toEqual({ question: 'Код [скрыто]', summary: 'Код [скрыто]', checked: [], intent: '6' });
  expect(result.ticket_id).toBe('ticket-42');
});

test('parallel requests with an expired token share a refresh, including a late 401', async () => {
  stand.getProfile.mockRestore();
  const ok = (body) => ({ ok: true, json: async () => body });
  const expired = { ok: false, status: 401, json: async () => ({ code: 10121 }) };
  global.fetch.mockResolvedValueOnce(ok({ access_token: 'before', refresh_token: 'refresh' }));
  await stand.login('9000000001', 'test');
  global.fetch.mockClear();

  let resolveLate;
  const late = new Promise((resolve) => { resolveLate = resolve; });
  global.fetch
    .mockResolvedValueOnce(expired)
    .mockResolvedValueOnce(expired)
    .mockReturnValueOnce(late)
    .mockImplementation(async (url, options) => {
      if (url.endsWith('/oauth/token')) return ok({ access_token: 'after', refresh_token: 'next' });
      expect(options.headers.Authorization).toBe('Bearer after');
      return ok({ balance: 42 });
    });
  const first = stand.getProfile();
  const second = stand.getProfile();
  const last = stand.getProfile();
  expect(await Promise.all([first, second])).toEqual([{ balance: 42 }, { balance: 42 }]);
  resolveLate(expired);
  expect(await last).toEqual({ balance: 42 });
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/oauth/token'))).toHaveLength(1);
});

test('shows which field the stand rejected when transferring a chat', async () => {
  const response = { detail: [{ loc: ['body', 'intent'], msg: 'Invalid intent', input: 'test-token' }] };
  global.fetch.mockResolvedValueOnce({ ok: false, status: 422, json: async () => response });
  runAgent.mockReturnValueOnce([{ type: 'handoff', intent: 0 }]);
  await click(question);

  expect(document.body.textContent).toContain('body.intent: Invalid intent');
  expect(document.body.textContent).not.toContain('test-token');
  expect(document.body.textContent).not.toContain('Оператор поддержки');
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
