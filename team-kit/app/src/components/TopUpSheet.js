import React, { useEffect, useRef, useState } from 'react';
import { getProfile, createPaymentLink, getPaymentStatus, withToken } from '../stand';

const PRESETS = [100, 300, 500, 1000];
const money = (x) => Number(x).toLocaleString('ru-RU', { minimumFractionDigits: 0, maximumFractionDigits: 2 });

// Пополнение баланса: сумма → ссылка на оплату → оплачивает человек на странице оплаты → баланс обновляется.
// Приложение само запрашивает ссылку (POST /payment/link); агент может прислать такую же кнопку { kind: 'topup', amount }.
// Суммарный лимит пополнения на аккаунт задаёт стенд (payment_limit в профиле).
export default function TopUpSheet({ amount: initial, onDone, onClose }) {
  const [amount, setAmount] = useState(initial ? String(initial).replace('.', ',') : '');
  const [limit, setLimit] = useState(null);
  const [link, setLink] = useState(null);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState(null);
  const checking = useRef(false);
  const [error, setError] = useState('');

  useEffect(() => { getProfile().then((p) => setLimit(p.payment_limit)).catch(() => {}); }, []);

  const value = Number(String(amount).replace(',', '.'));
  const valid = Number.isFinite(value) && value >= 1 && Math.abs(value * 100 - Math.round(value * 100)) < 1e-6;

  const create = async () => {
    setError('');
    setBusy(true);
    try {
      setLink(await createPaymentLink(Math.round(value * 100) / 100));
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };

  const verify = async () => {
    if (checking.current || status === 'paid' || status === 'expired') return;
    if (!link.payment_id) {
      setError('Стенд не вернул номер платежа. Проверьте пополнение в истории счёта.');
      return;
    }
    checking.current = true;
    setError('');
    setBusy(true);
    try {
      const payment = await getPaymentStatus(link.payment_id);
      if (!['pending', 'paid', 'expired'].includes(payment.status)) {
        setError('Стенд вернул неизвестный статус платежа. Попробуйте проверить ещё раз.');
        return;
      }
      setStatus(payment.status);
      if (payment.status === 'paid') onDone(link);
    } catch (e) {
      if (e.name !== 'AbortError') setError('Не удалось проверить платёж. Попробуйте ещё раз.');
    } finally {
      checking.current = false;
      setBusy(false);
    }
  };

  return (
    <div className="sheet-backdrop" onClick={busy ? undefined : onClose}>
      <div className="sheet" onClick={(e) => e.stopPropagation()}>
        {!link ? (
          <>
            <div className="sheet-tt">Пополнить баланс</div>
            <div className="presets">
              {PRESETS.map((p) => (
                <button key={p} type="button" className="btn-ghost" onClick={() => setAmount(String(p))}>{p} ₽</button>
              ))}
            </div>
            <input className="code-input" style={{ letterSpacing: 0 }} value={amount} autoFocus inputMode="decimal"
              placeholder="Сумма, ₽" onChange={(e) => setAmount(e.target.value.replace(/[^\d.,]/g, ''))}
              onKeyDown={(e) => e.key === 'Enter' && valid && !busy && create()} />
            {limit && (
              <div className="sheet-note">
                Лимит пополнения на аккаунт — {money(limit.limit_rub)} ₽, осталось {money(limit.left_rub)} ₽.
              </div>
            )}
            {error && <div className="form-err">{error}</div>}
            <div className="sheet-btns">
              <button className="btn-fill" disabled={!valid || busy} onClick={create}>
                {busy ? 'Готовим ссылку…' : 'Продолжить'}
              </button>
              <button className="btn-ghost" onClick={onClose}>Отмена</button>
            </div>
          </>
        ) : (
          <>
            <div className="sheet-tt">Оплата {money(link.amount_rub)} ₽</div>
            {status === 'paid' && <div className="sheet-note" role="status">Оплата подтверждена.</div>}
            {status === 'pending' && <div className="sheet-note" role="status">Платёж пока не подтверждён. Проверьте статус ещё раз после оплаты.</div>}
            {status === 'expired' && <div className="sheet-note" role="status">Срок действия ссылки истёк.</div>}
            {error && <div className="form-err" role="alert">{error}</div>}
            {status !== 'paid' && status !== 'expired' && (
              <a className="btn-fill btn-block" style={{ textAlign: 'center', textDecoration: 'none' }}
                href={withToken(link.url)} target="_blank" rel="noopener noreferrer">Перейти к оплате</a>
            )}
            <div className="sheet-btns">
              {status !== 'paid' && status !== 'expired' && (
                <button className="btn-ghost" style={{ flex: 1 }} disabled={busy} onClick={verify}>
                  {busy ? 'Проверяем платёж…' : status === 'pending' ? 'Проверить ещё раз' : 'Я оплатил(а)'}
                </button>
              )}
              {status === 'expired' && (
                <button className="btn-ghost" onClick={() => { setLink(null); setStatus(null); setError(''); }}>
                  Создать новую ссылку
                </button>
              )}
              <button className="btn-ghost" disabled={busy} onClick={onClose}>Закрыть</button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
