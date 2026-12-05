import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import { runAgent } from './agent';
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
  act(() => root.unmount());
  document.body.replaceChildren();
  stand.logout();
  global.fetch = originalFetch;
  delete HTMLElement.prototype.scrollIntoView;
  delete global.IS_REACT_ACT_ENVIRONMENT;
  jest.restoreAllMocks();
  runAgent.mockReset();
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
