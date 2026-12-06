import React, { useState, useEffect, useRef, useCallback } from 'react';
import { runAgent } from '../agent';
import { actionKey, asHistoryText, buildRequestHistory } from '../chatHistory';
import { redactChatText } from '../chatPrivacy';
import { chatSecrets, confirmService, getSessionSignal, getToken, getProfile, handoff, loadChat, saveChat, withToken } from '../stand';
import { IconBack, IconBot, IconSend } from '../icons';
import ChatMessage from '../components/ChatMessage';
import ServiceSheet from '../components/ServiceSheet';
import TopUpSheet from '../components/TopUpSheet';

const SUGGESTED = ['Не работает интернет', 'Почему списались деньги?', 'Сколько у меня осталось ГБ?'];
const MAX_MESSAGE_LENGTH = 4000;
const HANDOFF_UNCONFIRMED = 'Подтверждение от оператора пока не получено. Обращение могло быть зарегистрировано.';
const WHITE_LIST_TITLE = 'Белые списки: доступные сервисы';
const WHITE_LIST_NOTICE = {
  role: 'assistant',
  system: true,
  card: { title: WHITE_LIST_TITLE, text: 'В вашем профиле действуют ограничения мобильного интернета.' },
  buttons: [
    ['Сайт МОТИВ', 'https://motivtelecom.ru/'],
    ['МОТИВ.PAY', 'https://motivpay.ru/'],
    ['Яндекс Go', 'https://taxi.yandex.ru/ru_ru/'],
    ['2ГИС', 'https://2gis.ru/'],
    ['Ozon', 'https://www.ozon.ru/'],
    ['Полный список МОТИВ', 'https://whitelist.motivtelecom.ru/'],
  ].map(([label, url]) => ({ kind: 'link', label, url })),
};
const now = () => new Date().toLocaleTimeString('ru', { hour: '2-digit', minute: '2-digit' });
let seq = 0;
const nid = () => `${Date.now()}-${seq++}`;

const emptyChat = () => ({ messages: [], persona: 'assistant', usedActions: [] });

function assistantReply(event) {
  const { type, text, buttons, classification, dialogue_state, diagnosis_ref } = event;
  const reply = { role: 'assistant', dialogue_state, diagnosis_ref };
  if (event.transient === true) reply.transient = true;
  switch (type) {
    case 'message':
      return { ...reply, text, buttons, classification };
    case 'card':
      return { ...reply, buttons, card: {
        text, title: event.title, rows: event.rows || [], sources: event.sources,
        followUp: event.follow_up, collapsibleSources: event.collapsible_sources,
      } };
    case 'error':
      return { ...reply, text, error: true, agentReply: true };
    default:
      return null;
  }
}

export default function ChatScreen({ active, seed, onConsumeSeed, onBack, onProfileChanged, regionalRestriction }) {
  const [chat, setChat] = useState(() => {
    const saved = loadChat() ?? emptyChat();
    return { ...saved, messages: saved.messages.filter((item) => item.card?.title !== WHITE_LIST_TITLE) };
  });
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
    if (!sessionSignal.aborted) saveChat(messages, persona, usedActions);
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
    saveChat(current.messages, current.persona, next);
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
      const history = buildRequestHistory(chatRef.current.messages, chatSecrets(), { forHandoff: true });
      if (fallbackQuestion && (history.at(-1)?.role !== 'user' || history.at(-1)?.content !== fallbackQuestion)) {
        history.push({ role: 'user', content: fallbackQuestion });
      }
      const r = await handoff({ summary: ev.summary, question, checked: ev.checked, intent: ev.intent,
        history: history.slice(-16) }, signal);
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
    if (!entered || entered.length > MAX_MESSAGE_LENGTH || busy || sessionSignal.aborted) return;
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
    const closeSteps = () => {
      if (stepsId) patch(stepsId, (m) => ({ ...m, done: true }));
      stepsId = null;
    };
    try {
      const history = buildRequestHistory(chatRef.current.messages, secrets);
      for await (const ev of runAgent({ message: text, history, token: getToken(), signal: sessionSignal })) {
        if (sessionSignal.aborted) return;
        setWaiting(false);
        if (!ev || !ev.type) continue;
        if (ev.type === 'status') {
          if (!stepsId) {
            stepsId = nid();
            push({ id: stepsId, role: 'assistant', steps: [ev.label] });
          } else {
            patch(stepsId, (m) => ({ ...m, steps: [...m.steps, ev.label] }));
          }
        } else if (ev.type === 'handoff') {
          closeSteps();
          await doHandoff(ev, sessionSignal, text);
          return;
        } else {
          const reply = assistantReply(ev);
          if (!reply) continue;
          closeSteps();
          push(reply);
          answered = true;
        }
      }
      if (!answered && !sessionSignal.aborted) throw new Error('Поток завершился без ответа.');
    } catch (e) {
      if (!sessionSignal.aborted && !answered) {
        push({ role: 'assistant', error: true, text: `Агент недоступен: ${e.message}` });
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
        await doHandoff(b, sessionSignal);
      } finally { setBusy(false); }
    }
  };

  const onServiceConfirm = async (queryId, code, action) => {
    const key = actionKey({ ...sheet, action });
    if (!key || sessionSignal.aborted || !reserveAction(key)) return null;
    try {
      const result = await confirmService(queryId, code);
      if (sessionSignal.aborted) return null;
      // Ошибка чтения после подтверждения не должна повторно отправлять SMS-код.
      const active = await getProfile().then((profile) =>
        profile.available_services?.find((item) => Number(item.id) === Number(sheet.service_id))?.is_active
      ).catch(() => undefined);
      const verified = active === (action === 'activate');
      if (!sessionSignal.aborted && (result.ok === true || verified)) {
        const opposite = action === 'activate' ? 'deactivate' : 'activate';
        const oppositeKey = actionKey({ ...sheet, action: opposite });
        if (actionsRef.current.delete(oppositeKey)) {
          const next = [...actionsRef.current];
          setChat((prev) => ({ ...prev, usedActions: next }));
        }
      }
      return sessionSignal.aborted ? null : { ...result, verified };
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
      text: r.verified
        ? `✅ ${r.message}${reason ? `\nПричина отключения — ${reason}.` : ''}`
        : 'Стенд принял подтверждение. Профиль пока не подтверждает новый статус услуги.' });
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
        {regionalRestriction && (
          <ChatMessage message={WHITE_LIST_NOTICE} busy={busy} usedActions={usedActions} onButton={onButton} />
        )}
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

        {messages.map((message) => (
          <ChatMessage key={message.id} message={message} busy={busy} usedActions={usedActions}
            copied={copiedId === message.id} onCopy={() => copy(message)} onButton={onButton} />
        ))}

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
        onDone={(payment) => {
          push({ role: 'assistant', system: true,
            text: `✅ Оплата подтверждена. Сумма пополнения — ${Number(payment.amount_rub).toLocaleString('ru-RU')} ₽.` });
          onProfileChanged?.();
        }} />}
      {sheet && <ServiceSheet button={sheet} onConfirm={onServiceConfirm} onDone={onServiceDone} onClose={() => setSheet(null)} />}
    </>
  );
}
