import React from 'react';
import { IconCheck, IconCopy } from '../icons';
import { withToken } from '../stand';
import { actionKey } from '../chatHistory';
import Hourglass from './Hourglass';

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
const renderRows = (rows) => rows.map((r, i) => (
  <div key={i} className="kv-row"><span>{r.label}</span><b>{r.value}</b></div>
));
// В сохранённых карточках старого формата признак хранится в тексте строки.
const needsOperator = (row) => row.requires_operator === true
  || (typeof row.value === 'string' && row.value.trim().toLowerCase().replace(/\s+/g, ' ') === 'через оператора');

export default function ChatMessage({ message: m, busy, usedActions, copied, onButton, onCopy }) {
  if (m.steps) {
    return (
      <div className="diag-steps">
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
  const rows = m.card?.rows || [];
  const operatorRows = m.card?.collapsibleSources ? [] : rows.filter(needsOperator);
  const hasOperatorServices = operatorRows.length > 0;
  const visibleRows = hasOperatorServices ? rows.filter((row) => !needsOperator(row)) : rows;
  const buttons = m.buttons || [];
  const visibleButtons = hasOperatorServices ? buttons.filter((button) => button.kind !== 'handoff') : buttons;
  const operatorOnly = hasOperatorServices && !visibleRows.length;
  const renderButtons = (items) => items.length > 0 && (
    <div className="msg-actions-row">
      {items.map((b, i) => {
        const used = usedActions.includes(actionKey(b));
        return (
          <button key={i} className={'msg-action-btn' + (i > 0 ? ' secondary' : '')}
            disabled={used || (busy && b.kind !== 'link')} onClick={() => onButton(b)}>
            {used ? (b.kind === 'handoff' ? 'Запрос оператору отправлен' : 'Запрос по услуге отправлен') : b.label}
          </button>
        );
      })}
    </div>
  );
  const isUser = m.role === 'user';
  return (
    <>
      <div className={'msg ' + (isUser ? 'out' : 'in') + (m.error ? ' err' : '') + (m.system ? ' sys' : '')}>
        {m.card ? (
          <div className="kv-card">
            {m.card.text && formatText(m.card.text)}
            {m.card.collapsibleSources ? (
              <details><summary>Источники ответа</summary>{renderRows(visibleRows)}</details>
            ) : (
              <>{m.card.title && <div className="kv-title">{m.card.title}</div>}{renderRows(visibleRows)}</>
            )}
            {m.card.sources?.length > 0 && (
              <details className="answer-sources">
                <summary>Источники ответа</summary>
                {m.card.sources.map((source, i) => (
                  <article key={i}>
                    <strong>{source.label}</strong>
                    {formatText(source.value)}
                  </article>
                ))}
              </details>
            )}
            {operatorOnly && <p>Все услуги из списка отключает оператор.</p>}
            {!m.card.collapsibleSources && !operatorOnly && m.card.followUp && <p className="kv-follow-up">{m.card.followUp}</p>}
          </div>
        ) : formatText(m.text)}
        {m.classification && (
          <div><small>
            topic={m.classification.topic} · intent_id={m.classification.intent_id} · decision={m.classification.decision}
          </small></div>
        )}
        {renderButtons(visibleButtons)}
        {hasOperatorServices && (
          <details className="service-disclosure">
            <summary>Отключение через оператора ({operatorRows.length})</summary>
            {renderRows(operatorRows)}
            {renderButtons(buttons.filter((button) => button.kind === 'handoff'))}
          </details>
        )}
        {m.time && <span className="t">{m.time}</span>}
      </div>
      {!isUser && !m.system && (
        <div className="msg-actions">
          <button className={'msg-action' + (copied ? ' done' : '')} onClick={onCopy}>
            {copied ? <IconCheck /> : <IconCopy />}
            {copied ? 'Скопировано' : 'Копировать'}
          </button>
        </div>
      )}
    </>
  );
}
