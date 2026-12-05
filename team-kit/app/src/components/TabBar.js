import React from 'react';

// Нижняя навигация — как в оригинале: Главная / Тариф / Расходы / Поддержка.
// Навигация есть у «Главная» и «Поддержка»; «Тариф»/«Расходы» — визуальные.
export default function TabBar({ active, onNavigate }) {
  return (
    <nav className="tabbar">
      <button className={'tab' + (active === 'home' ? ' active' : '')} onClick={() => onNavigate('home')}>
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <path d="M3.5 11.5 12 4l8.5 7.5" />
          <path d="M5.5 10.2v9.3h13v-9.3" />
        </svg>
        <span>Главная</span>
      </button>

      <button className="tab" type="button">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round">
          <path d="M6 20v-6.5" />
          <path d="M12 20V5.5" />
          <path d="M18 20v-4" />
        </svg>
        <span>Тариф</span>
      </button>

      <button className="tab" type="button">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
          <rect x="3.5" y="6.5" width="17" height="12" rx="3" />
          <path d="M14.5 12.5h6" />
          <circle cx="15.2" cy="12.5" r="1.1" fill="currentColor" stroke="none" />
        </svg>
        <span>Расходы</span>
      </button>

      <button className={'tab' + (active === 'support' ? ' active' : '')} onClick={() => onNavigate('support')}>
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
          <path d="M4.5 6.5h15v9h-8.5l-3.5 3v-3h-3z" />
          <circle cx="9.2" cy="11" r="1" fill="currentColor" stroke="none" />
          <circle cx="12" cy="11" r="1" fill="currentColor" stroke="none" />
          <circle cx="14.8" cy="11" r="1" fill="currentColor" stroke="none" />
        </svg>
        <span>Поддержка</span>
      </button>
    </nav>
  );
}
