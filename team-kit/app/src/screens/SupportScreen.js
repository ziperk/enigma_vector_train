import React from 'react';

// Экран «Поддержка» — точная копия оригинала (motiv_screens_2.html, экран 2).
export default function SupportScreen({ onOpenChat }) {
  return (
    <div className="screen-body">
      <div className="topbar"><div className="topbar-title">Поддержка</div></div>

      <div className="card qna">
        <div className="qna-text">
          <div className="qna-tt">Вопросы и Ответы</div>
          <div className="qna-sub">Главное, что интересует абонентов</div>
        </div>
        <img className="qna-sticker" src={`${process.env.PUBLIC_URL}/qna-sticker.png`} alt="" />
      </div>

      <div className="row" style={{ cursor: 'pointer' }} onClick={onOpenChat}>
        <div className="row-ic">
          <svg viewBox="0 0 24 24" fill="none" stroke="#f37021" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
            <path d="M4.5 6h15v9.5h-9.5l-3 2.8v-2.8h-2.5z" />
          </svg>
        </div>
        <div>
          <div className="row-tt">Чат с ассистентом</div>
          <div className="row-sub">Ответы на вопросы по сервисам и услугам Мотив</div>
        </div>
      </div>

      <div className="row">
        <div className="row-ic">
          <svg viewBox="0 0 24 24" fill="none" stroke="#f37021" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
            <rect x="3.5" y="6" width="17" height="12" rx="2.5" />
            <path d="M4 7.5l8 5.5 8-5.5" />
          </svg>
        </div>
        <div>
          <div className="row-tt">Мои обращения</div>
          <div className="row-sub">История Ваших обращений</div>
        </div>
      </div>

      <div className="row">
        <div className="row-ic">
          <svg viewBox="0 0 24 24" fill="none" stroke="#f37021" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
            <path d="M9 4.5 4 6.5v13l5-2 6 2 5-2v-13l-5 2-6-2z" />
            <path d="M9 4.5v13M15 6.5v13" />
          </svg>
        </div>
        <div>
          <div className="row-tt">Офисы на карте</div>
          <div className="row-sub">Для самых важных операций</div>
        </div>
      </div>

      <div className="row">
        <div className="row-ic">
          <svg viewBox="0 0 24 24" fill="none" stroke="#f37021" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
            <path d="M6 4.8c-.9 0-1.7.8-1.6 1.7C5 13.8 10.2 19 17.5 19.6c.9.1 1.7-.7 1.7-1.6v-2.3c0-.5-.3-.9-.8-1l-3-.7c-.4-.1-.9 0-1.2.4l-1 1.2c-2.3-1.2-4.2-3.1-5.4-5.4l1.2-1c.3-.3.5-.8.4-1.2l-.7-3c-.1-.5-.6-.9-1.1-.9z" />
          </svg>
        </div>
        <div>
          <div className="row-tt">Позвонить в поддержку</div>
          <div className="row-sub">Бесплатно при нахождении на территории РФ</div>
        </div>
      </div>

      <div className="row">
        <div className="row-ic">
          <svg viewBox="0 0 24 24" fill="none" stroke="#f37021" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
            <path d="M7 10.5l3.2-5.6c1 0 1.9.7 1.9 1.7l-.8 3.4h5.4c1 0 1.8 1 1.5 2l-1.6 5.4c-.2.7-.8 1.1-1.5 1.1H7" />
            <rect x="3.5" y="10.5" width="3.5" height="8.5" rx="1" />
          </svg>
        </div>
        <div>
          <div className="row-tt">Поделиться своим мнением</div>
          <div className="row-sub">Помогите нам стать лучше для Вас</div>
        </div>
      </div>

      <div className="version">Тестовый стенд ENIGMA HACK</div>
    </div>
  );
}
