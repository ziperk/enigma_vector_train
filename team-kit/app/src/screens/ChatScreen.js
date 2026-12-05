import React, { useState, useEffect, useRef, useCallback } from 'react';
import { runAgent } from '../agent';
import { asHistoryText, buildRequestHistory } from '../chatHistory';
import { redactChatText } from '../chatPrivacy';
import { chatSecrets, confirmService, getSessionSignal, getToken, handoff, loadChat, saveChat, withToken } from '../stand';
import { IconBack, IconBot, IconSend, IconCopy, IconCheck } from '../icons';
import Hourglass from '../components/Hourglass';
import ServiceSheet from '../components/ServiceSheet';
import TopUpSheet from '../components/TopUpSheet';

const SUGGESTED = ['Не работает интернет', 'Почему списались деньги?', 'Сколько у меня осталось ГБ?'];
const MAX_MESSAGE_LENGTH = 4000;
const configuredSeconds = Number(process.env.REACT_APP_CHAT_TIMEOUT_SECONDS);
const timeoutSeconds = Number.isFinite(configuredSeconds) && configuredSeconds > 0
  ? Math.min(6, Math.max(1, configuredSeconds)) : 6;
// Из общего лимита оставляем 100 мс на отрисовку последнего события.
const CHAT_WAIT_MS = timeoutSeconds * 1000 - 100;
const HANDOFF_UNCONFIRMED = 'Подтверждение от оператора пока не получено. Обращение могло быть зарегистрировано.';
const now = () => new Date().toLocaleTimeString('ru', { hour: '2-digit', minute: '2-digit' });
let seq = 0;
const nid = () => `${Date.now()}-${seq++}`;

// **жирный** и [текст](https://…) без HTML-инъекций
function renderInline(text, keyBase) {
  const nodes = [];
  const re = /\*\*(.+?)\*\*|`([^`]+)`|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g;
  let last = 0; let m; let i = 0;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) nodes.push(text.slice(last, m.index));
    if (m[1] !== undefined) nodes.push(<strong key={`${keyBase}-${i}`}>{m[1]}</strong>);
    else if (m[2] !== undefined) nodes.push(<code key={`${keyBase}-${i}`}>{m[2]}</code>);
    else nodes.push(<a key={`${keyBase}-${i}`} href={withToken(m[4])} target="_blank" rel="noopener noreferrer">{m[3]}</a>);
    last = re.lastIndex; i++;
  }
  if (last < text.length) nodes.push(text.slice(last));
  return nodes;
}
const formatText = (t) => String(t || '').split('\n').map((line, i) => <p key={i}>{renderInline(line, i)}</p>);

const emptyChat = () => ({ messages: [], persona: 'assistant', usedActions: [] });
const actionKey = (button) => {
  if (button.kind === 'handoff') return 'handoff';
  if (button.kind === 'service') return `service:${Number(button.service_id)}`;
  return null;
};

async function withReplyDeadline(sessionSignal, operation) {
  if (sessionSignal.aborted) return;
  const controller = new AbortController();
  const abort = () => controller.abort();
  sessionSignal.addEventListener('abort', abort, { once: true });
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => {
      reject(new DOMException('Ответ задерживается. Попробуйте ещё раз.', 'TimeoutError'));
      abort();
    }, CHAT_WAIT_MS);
  });
  try {
    await Promise.race([operation(controller.signal), timeout]);
  } finally {
    clearTimeout(timer);
    sessionSignal.removeEventListener('abort', abort);
    abort();
  }
}

export default function ChatScreen({ active, seed, onConsumeSeed, onBack, onProfileChanged }) {
  const [chat, setChat] = useState(() => loadChat() ?? emptyChat());
  const { messages, persona, usedActions } = chat;
  const actionsRef = useRef(new Set(usedActions));
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  const [waiting, setWaiting] = useState(false);    // ждём первое событие от агента
  const [topUp, setTopUp] = useState(null);         // кнопка пополнения { kind: 'topup', amount }
  const [sheet, setSheet] = useState(null);         // кнопка услуги, для которой открыт диалог подтверждения
  const [copiedId, setCopiedId] = useState(null);
  const chatRef = useRef(chat);
  chatRef.current = chat;
  const endRef = useRef(null);
  const sessionSignal = getSessionSignal();

  useEffect(() => {
    if (!sessionSignal.aborted) saveChat(messages.filter((m) => !m.steps), persona, usedActions);
  }, [messages, persona, usedActions, sessionSignal]);
  useEffect(() => {
    if (active) endRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [active, messages, waiting]);

  const push = (m) => {
    const entry = { id: m.id ?? nid(), time: now(), ...m };
    setChat((prev) => ({ ...prev, messages: [...prev.messages, entry] }));
  };
  const patch = (id, fn) => setChat((prev) => ({
    ...prev, messages: prev.messages.map((m) => (m.id === id ? fn(m) : m)),
  }));

  const reserveAction = useCallback((key) => {
    // Проверяем синхронно: React мог ещё не отключить кнопку после первого нажатия.
    if (actionsRef.current.has(key)) return false;
    actionsRef.current.add(key);
    const next = [...actionsRef.current];
    const current = chatRef.current;
    saveChat(current.messages.filter((m) => !m.steps), current.persona, next);
    setChat((prev) => ({ ...prev, usedActions: next }));
    return true;
  }, []);

  const doHandoff = useCallback(async (ev, signal, fallbackQuestion) => {
    if (signal.aborted) return;
    if (!reserveAction('handoff')) {
      push({ role: 'assistant', system: true, text: 'Запрос оператору в этом чате уже отправлен.' });
      return;
    }
    const question = ev.question || fallbackQuestion || [...chatRef.current.messages].reverse().find((m) => m.role === 'user')?.text || '';
    try {
      const r = await handoff({ summary: ev.summary, question, checked: ev.checked, intent: ev.intent }, signal);
      if (signal.aborted) return;
      if (!r?.ticket_id) {
        push({ role: 'assistant', error: true, text: HANDOFF_UNCONFIRMED });
        return;
      }
      const receipt = r.message || 'Обращение передано оператору.';
      const explanation = typeof ev.text === 'string' ? ev.text.trim() : '';
      const text = [explanation && explanation !== receipt ? explanation : null,
        `${receipt} Номер обращения: **${r.ticket_id}**.`].filter(Boolean).join('\n');
      setChat((prev) => ({ ...prev, persona: 'operator' }));
      push({ role: 'assistant', system: true, text, dialogue_state: ev.dialogue_state });
    } catch (e) {
      if (!signal.aborted) push({ role: 'assistant', error: true, text: `Не удалось передать оператору: ${e.message}` });
    }
  }, [reserveAction]);

  const send = useCallback(async (raw) => {
    const entered = (raw !== undefined ? raw : input).trim();
    if (!entered || entered.length > MAX_MESSAGE_LENGTH || busy) return;
    const secrets = chatSecrets();
    const text = Array.from(redactChatText(entered, secrets)).slice(0, MAX_MESSAGE_LENGTH).join('');
    setInput('');
    push({ role: 'user', text });

    if (persona === 'operator') {
      push({ role: 'assistant', system: true, text: 'Чат в тестовом режиме: здесь вам ответил бы оператор.' });
      return;
    }

    setBusy(true);
    setWaiting(true);
    let stepsId = null;
    let answered = false;
    let awaitingHandoff = false;
    const closeSteps = () => { if (stepsId) patch(stepsId, (m) => ({ ...m, done: true })); };
    const receive = async (signal) => {
      const history = buildRequestHistory(chatRef.current.messages, secrets);
      for await (const ev of runAgent({ message: text, history, token: getToken(), signal })) {
        if (signal.aborted) return;
        setWaiting(false);
        if (!ev || !ev.type) continue;
        if (ev.type === 'status') {
          if (!stepsId) {
            stepsId = nid();
            push({ id: stepsId, role: 'assistant', steps: [ev.label] });
          } else {
            patch(stepsId, (m) => ({ ...m, steps: [...m.steps, ev.label] }));
          }
        } else if (ev.type === 'message') {
          closeSteps();
          answered = true;
          push({ role: 'assistant', text: ev.text, buttons: ev.buttons, classification: ev.classification, dialogue_state: ev.dialogue_state });
        } else if (ev.type === 'card') {
          closeSteps();
          answered = true;
          push({ role: 'assistant', card: { followUp: ev.follow_up, text: ev.text, collapsibleSources: ev.collapsible_sources, title: ev.title, rows: ev.rows || [] }, buttons: ev.buttons, dialogue_state: ev.dialogue_state });
        } else if (ev.type === 'handoff') {
          closeSteps();
          awaitingHandoff = true;
          await doHandoff(ev, signal, text);
          if (!signal.aborted) {
            awaitingHandoff = false;
            answered = true;
          }
          return;
        } else if (ev.type === 'error') {
          closeSteps();
          answered = true;
          push({ role: 'assistant', error: true, agentReply: true, text: ev.text, dialogue_state: ev.dialogue_state });
        }
      }
      if (!answered && !signal.aborted) throw new Error('Поток завершился без ответа.');
    };
    try {
      await withReplyDeadline(sessionSignal, receive);
    } catch (e) {
      if (!sessionSignal.aborted && (e.name !== 'TimeoutError' || awaitingHandoff || !answered)) {
        let detail = e.name === 'TimeoutError' ? e.message : `Агент недоступен: ${e.message}`;
        if (awaitingHandoff) detail = HANDOFF_UNCONFIRMED;
        push({ role: 'assistant', error: true, text: detail });
      }
    } finally {
      closeSteps();
      setWaiting(false);
      setBusy(false);
    }
  }, [input, busy, persona, sessionSignal, doHandoff]);

  useEffect(() => {
    if (active && seed && !busy) {
      send(seed);
      onConsumeSeed?.();
    }
  }, [active, busy, seed, send, onConsumeSeed]);

  const onButton = async (b) => {
    if (actionsRef.current.has(actionKey(b))) return;
    if (b.kind === 'reply') send(b.text || b.label);
    else if (b.kind === 'link' && b.url) window.open(withToken(b.url), '_blank', 'noopener');
    else if (b.kind === 'topup') setTopUp(b);
    else if (b.kind === 'service') setSheet(b);
    else if (b.kind === 'handoff') {
      setBusy(true);
      try {
        await withReplyDeadline(sessionSignal, (signal) => doHandoff(b, signal));
      } catch (e) {
        if (!sessionSignal.aborted) push({ role: 'assistant', error: true, text: HANDOFF_UNCONFIRMED });
      } finally { setBusy(false); }
    }
  };

  const onServiceConfirm = async (queryId, code) => {
    const key = actionKey(sheet);
    if (sessionSignal.aborted || !reserveAction(key)) return null;
    try {
      const result = await confirmService(queryId, code);
      return sessionSignal.aborted ? null : result;
    } catch (error) {
      if (sessionSignal.aborted) return null;
      if ([10200, 10201, 10202, 10203, 10210, 10211, 10212, 10213].includes(error.code)) {
        actionsRef.current.delete(key);
        const next = [...actionsRef.current];
        setChat((prev) => ({ ...prev, usedActions: next }));
        throw error;
      }
      setSheet(null);
      push({ role: 'assistant', error: true, text: 'Стенд не подтвердил результат. Проверьте состояние услуги в профиле.' });
      onProfileChanged?.();
      return null;
    }
  };

  const onServiceDone = (r, reason) => {
    setSheet(null);
    push({ role: 'assistant', system: true,
      text: `✅ ${r.message}${reason ? `\nПричина отключения — ${reason}.` : ''}` });
    onProfileChanged?.();
  };

  const copy = (m) => {
    navigator.clipboard?.writeText(asHistoryText(m)).catch(() => {});
    setCopiedId(m.id);
    setTimeout(() => setCopiedId(null), 1500);
  };

  const clear = () => {
    actionsRef.current.clear();
    setChat(emptyChat());
    setInput('');
  };

  return (
    <>
      <div className="conv">
        <button className="conv-back" onClick={onBack} aria-label="Назад"><IconBack /></button>
        <div className="conv-av">
          <img src={`${process.env.PUBLIC_URL}/${persona === 'operator' ? 'operator.jpg' : 'assistent.jpg'}`} alt="" />
        </div>
        <div className="conv-meta">
          <div className="conv-name">{persona === 'operator' ? 'Оператор поддержки' : 'Виртуальный ассистент'}</div>
          <div className="conv-status online">● {persona === 'operator' ? 'Оператор в курсе вашего вопроса' : 'Онлайн'}</div>
        </div>
        {messages.length > 0 && <button className="conv-clear" disabled={busy || Boolean(sheet)} onClick={clear}>Очистить</button>}
      </div>

      <div className="screen-body chat-body">
        {messages.length === 0 && !waiting && (
          <div className="chat-empty">
            <div className="chat-empty-ic"><IconBot /></div>
            <div>
              <div className="chat-empty-tt">Чем помочь?</div>
              <div className="chat-empty-sub">Опишите проблему со связью, интернетом или списанием — разберёмся вместе</div>
            </div>
            <div className="chips">
              {SUGGESTED.map((s) => <button key={s} className="chip" onClick={() => send(s)}>{s}</button>)}
            </div>
          </div>
        )}

        {messages.map((m) => {
          if (m.steps) {
            return (
              <div key={m.id} className="diag-steps">
                {m.steps.map((label, i) => {
                  const active = !m.done && i === m.steps.length - 1;
                  return (
                    <div key={i} className={'diag-step' + (active ? '' : ' done')}>
                      {active ? <Hourglass /> : <span className="tick">✓</span>}<span>{label}</span>
                    </div>
                  );
                })}
              </div>
            );
          }
          const cardRows = m.card?.rows.map((r, i) => (
            <div key={i} className="kv-row"><span>{r.label}</span><b>{r.value}</b></div>
          ));
          const isUser = m.role === 'user';
          return (
            <React.Fragment key={m.id}>
              <div className={'msg ' + (isUser ? 'out' : 'in') + (m.error ? ' err' : '') + (m.system ? ' sys' : '')}>
                {m.card ? (
                  <div className="kv-card">
                    {m.card.text && formatText(m.card.text)}
                    {m.card.collapsibleSources ? (
                      <details><summary>Источники ответа</summary>{cardRows}</details>
                    ) : (
                      <>{m.card.title && <div className="kv-title">{m.card.title}</div>}{cardRows}</>
                    )}
                    {!m.card.collapsibleSources && m.card.followUp && <p className="kv-follow-up">{m.card.followUp}</p>}
                  </div>
                ) : formatText(m.text)}
                {m.classification && (
                  <div><small>
                    topic={m.classification.topic} · intent_id={m.classification.intent_id} · decision={m.classification.decision}
                  </small></div>
                )}
                {m.buttons && m.buttons.length > 0 && (
                  <div className="msg-actions-row">
                    {m.buttons.map((b, i) => {
                      const used = usedActions.includes(actionKey(b));
                      return (
                        <button key={i} className={'msg-action-btn' + (i > 0 ? ' secondary' : '')}
                          disabled={used || (busy && b.kind !== 'link')} onClick={() => onButton(b)}>
                          {used ? (b.kind === 'handoff' ? 'Запрос оператору отправлен' : 'Запрос по услуге отправлен') : b.label}
                        </button>
                      );
                    })}
                  </div>
                )}
                <span className="t">{m.time}</span>
              </div>
              {!isUser && !m.system && (
                <div className="msg-actions">
                  <button className={'msg-action' + (copiedId === m.id ? ' done' : '')} onClick={() => copy(m)}>
                    {copiedId === m.id ? <IconCheck /> : <IconCopy />}
                    {copiedId === m.id ? 'Скопировано' : 'Копировать'}
                  </button>
                </div>
              )}
            </React.Fragment>
          );
        })}

        {waiting && <div className="typing"><span /><span /><span /></div>}
        <div ref={endRef} />
      </div>

      <div className="inputbar">
        <input type="text" value={input} maxLength={MAX_MESSAGE_LENGTH} onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => e.key === 'Enter' && send()} placeholder="Задайте свой вопрос" />
        <button className="send-btn" disabled={!input.trim() || busy} onClick={() => send()} aria-label="Отправить">
          <IconSend />
        </button>
      </div>

      {topUp && <TopUpSheet amount={topUp.amount} onClose={() => setTopUp(null)}
        onDone={() => {
          setTopUp(null);
          onProfileChanged?.();
          if (persona === 'assistant') send('Проверьте последнее пополнение счёта');
        }} />}
      {sheet && <ServiceSheet button={sheet} onConfirm={onServiceConfirm} onDone={onServiceDone} onClose={() => setSheet(null)} />}
    </>
  );
}
