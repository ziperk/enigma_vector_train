import React from 'react';
import { IconChevronDown, IconUser } from '../icons';
import { fmtPhone } from '../testUsers';

const AlertIcon = () => (
  <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#D92D07" strokeWidth="2" strokeLinecap="round">
    <circle cx="12" cy="12" r="9.5" />
    <path d="M12 7v6" />
    <circle cx="12" cy="16.5" r="1" fill="#D92D07" stroke="none" />
  </svg>
);

const money = (x) => Number(x).toLocaleString('ru-RU', { minimumFractionDigits: 0, maximumFractionDigits: 2 });

// Главный экран: данные — из GET /profile стенда. hint — проактивная подсказка агента (бонус).
export default function HomeScreen({ profile, error, hint, onHint, onOpenMenu, onTopUp }) {
  if (error) return <div className="screen-body"><div className="card form-err">{error}</div></div>;
  if (!profile) return <div className="screen-body"><div className="typing" style={{ margin: 24 }}><span /><span /><span /></div></div>;

  const b = profile.billing || {};
  const plan = (b.tariff && b.tariff.tariffPlan) || {};
  const balance = (b.balance || []).reduce((s, x) => s + (Number(x.sum) || 0), 0);
  const abon = profile.roaming?.tariff?.constructor?.abon;
  const packs = b.resourcePack || [];
  const pick = (u) => packs.find((p) => p.unit_name === u);
  const services = (b.services?.service || []).filter((s) => !s.is_blocked);

  return (
    <div className="screen-body">
      <div className="acct">
        <div className="acct-num" onClick={onOpenMenu} style={{ cursor: 'pointer' }}>
          {fmtPhone(profile.owner?.msisdn)}
          <IconChevronDown className="chev" />
        </div>
        <button className="acct-user" onClick={onOpenMenu} aria-label="Меню абонента"><IconUser /></button>
      </div>

      {hint && (
        <div className="alert">
          <div className="alert-row">
            <div className="alert-ic"><AlertIcon /></div>
            <div style={{ flex: 1 }}>
              <div className="alert-tt">{hint.title}</div>
              {hint.text && <div className="alert-sub">{hint.text}</div>}
              <button type="button" className="btn-fill btn-block" onClick={() => onHint(hint)}>
                {hint.button || 'Решить в чате'}
              </button>
            </div>
          </div>
        </div>
      )}

      <div className="card">
        <div className="bal-row">
          <div className={'bal-sum' + (balance < 0 ? ' neg' : '')}>{money(balance)} <span className="rub">₽</span></div>
          <button className="btn-fill" type="button" onClick={onTopUp}>Пополнить</button>
        </div>
        <div className="bal-sub">
          Списание по тарифу {plan.nextChargeDate || '—'}{abon ? ` · ${money(abon)} ₽` : ''}
        </div>
      </div>

      <div className="card">
        <div className="t-name">Тариф «{plan.name || '—'}»</div>
        <div className="usages">
          {[['Гб', 'Гб'], ['Мин', 'Мин'], ['SMS', 'Смс']].map(([u, label]) => {
            const p = pick(u);
            return <Usage key={u} value={p ? p.volume : '—'} unit={label} nominal={p ? p.nominal : null} />;
          })}
        </div>
        <div className="t-services">Подключенные услуги · {services.length}
          <svg viewBox="0 0 24 24" fill="none" stroke="#9a9a9a" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <path d="M9 6l6 6-6 6" />
          </svg>
        </div>
      </div>
      <div style={{ height: 16 }} />
    </div>
  );
}

function Usage({ value, unit, nominal }) {
  const ratio = nominal ? Math.max(0, Math.min(1, Number(value) / Number(nominal))) : 1;
  return (
    <div className="usage">
      <div className="ring">
        <svg viewBox="0 0 100 100">
          <circle cx="50" cy="50" r="42" fill="none" stroke="#3a3a3a" strokeWidth="7" />
          <circle cx="50" cy="50" r="42" fill="none" stroke="#f37021" strokeWidth="7"
            strokeLinecap="round" strokeDasharray="263.9" strokeDashoffset={263.9 * (1 - ratio)}
            transform="rotate(-90 50 50)" />
        </svg>
        <div className="ring-val"><b>{value}</b><span>{unit}</span></div>
      </div>
      <div className="usage-cap">{nominal ? `из ${nominal} ${unit}` : 'безлимит'}</div>
    </div>
  );
}
