import React from 'react';
import { logout, resetSubscriber, phoneUrl } from '../stand';

// Меню абонента: телефон с SMS, сброс данных на стенде, смена абонента.
export default function AccountMenu({ onClose, onChanged, onLogout }) {
  const reset = async () => {
    try { await resetSubscriber(); } catch (e) { /* покажем старые данные */ }
    onChanged();
    onClose();
  };
  return (
    <div className="sheet-backdrop" onClick={onClose}>
      <div className="sheet" onClick={(e) => e.stopPropagation()}>
        <div className="sheet-tt">Абонент</div>
        <a className="sheet-row" href={phoneUrl()} target="_blank" rel="noopener noreferrer" onClick={onClose}>
          📱 Телефон абонента (входящие SMS)
        </a>
        <button className="sheet-row" onClick={reset}>↺ Вернуть данные абонента в исходное состояние</button>
        <button className="sheet-row" onClick={() => { logout(); onLogout(); }}>⇄ Сменить абонента</button>
        <button className="sheet-row muted" onClick={onClose}>Закрыть</button>
      </div>
    </div>
  );
}
