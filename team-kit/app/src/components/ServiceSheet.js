import React, { useEffect, useRef, useState } from 'react';
import { getProfile, checkService, phoneUrl } from '../stand';

const DEACTIVATION_REASONS = {
  unused: 'Больше не нужна',
  price: 'Не устраивает стоимость',
  unexpected: 'Подключена по ошибке',
  other: 'Другая причина',
  skip: 'Не хочу указывать',
};

// Подтверждение действия с услугой: цена и условия → нажатие абонента → SMS-код → готово.
// Это единственное место, где приложение меняет услуги на стенде. Агент сюда не ходит:
// он только присылает кнопку { kind: 'service', service_id, action }.
export default function ServiceSheet({ button, onConfirm, onDone, onClose }) {
  const [step, setStep] = useState('loading'); // loading | confirm | sending | code | confirming
  const [item, setItem] = useState(null);
  const [action, setAction] = useState(button.action);
  const [query, setQuery] = useState(null);
  const [code, setCode] = useState('');
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const pending = useRef(false);

  useEffect(() => {
    getProfile()
      .then((p) => {
        const it = (p.available_services || []).find((s) => s.id === Number(button.service_id));
        if (!it) {
          setError('Эта услуга не подключается и не отключается самостоятельно.');
        } else {
          setItem(it);
          if (button.action === 'auto') setAction(it.is_active ? 'deactivate' : 'activate');
        }
        setStep('confirm');
      })
      .catch((e) => { setError(e.message); setStep('confirm'); });
  }, [button]);

  const verb = action === 'deactivate' ? 'Отключить' : 'Подключить';
  const deactivating = action === 'deactivate';
  const canDeactivate = item?.is_active === true && item?.can_deactivate === true;
  const canActivate = item?.is_active === false && item?.can_activate === true;
  const requiresReason = deactivating && canDeactivate;
  const allowed = deactivating ? canDeactivate : action === 'activate' && canActivate;
  const canSend = allowed && (!requiresReason || Boolean(reason));

  const send = async () => {
    if (pending.current || !canSend || step !== 'confirm') return;
    pending.current = true;
    setError('');
    setStep('sending');
    try {
      const r = await checkService(item.id, action);
      setQuery(r);
      setCode('');
      setStep('code');
    } catch (e) {
      const extra = e.body && e.body.required_rub ? ` Нужно ${e.body.required_rub} ₽, на балансе ${e.body.balance_rub} ₽.` : '';
      setError(e.message + extra);
      setStep('confirm');
    } finally {
      pending.current = false;
    }
  };

  const confirm = async () => {
    if (pending.current) return;
    pending.current = true;
    setError('');
    setStep('confirming');
    try {
      const r = await onConfirm(query.query_id, code.trim(), action);
      if (r) onDone(r, deactivating && reason !== 'skip' ? DEACTIVATION_REASONS[reason] : undefined);
    } catch (e) {
      setError(e.message);
      // Код истёк, попытки кончились, запрос не найден — нужен новый код.
      setStep([10210, 10211, 10212].includes(e.code) ? 'confirm' : 'code');
    } finally {
      pending.current = false;
    }
  };

  const price = item && (item.price_rub ? `${item.price_rub} ₽, ${item.period}` : 'бесплатно');
  const close = () => { if (!pending.current) onClose(); };

  return (
    <div className="sheet-backdrop" onClick={close}>
      <div className="sheet" onClick={(e) => e.stopPropagation()}>
        {step === 'loading' && <div className="typing"><span /><span /><span /></div>}

        {(step === 'confirm' || step === 'sending') && (
          <>
            <div className="sheet-tt">{item ? `${verb} «${item.name}»?` : 'Действие с услугой'}</div>
            {item && (
              <>
                <div className="sheet-kv"><span>Стоимость</span><b>{action === 'deactivate' ? 'бесплатно' : price}</b></div>
                <div className="sheet-note">{item.conditions}</div>
                {requiresReason && (
                  <label className="fld">
                    <span>Почему хотите отключить услугу?</span>
                    <select value={reason} onChange={(e) => setReason(e.target.value)} disabled={step === 'sending'}>
                      <option value="" disabled>Выберите причину</option>
                      {Object.entries(DEACTIVATION_REASONS).map(([value, label]) => (
                        <option key={value} value={value}>{label}</option>
                      ))}
                    </select>
                  </label>
                )}
                {!allowed
                  ? <div className="sheet-note">Эту услугу сейчас нельзя {verb.toLowerCase()} самостоятельно.</div>
                  : <div className="sheet-note">Мы отправим SMS с кодом подтверждения на ваш номер.</div>}
              </>
            )}
            {error && <div className="form-err">{error}</div>}
            <div className="sheet-btns">
              {item && (
                <button className="btn-fill" disabled={step === 'sending' || !canSend} onClick={send}>
                  {step === 'sending' ? 'Отправляем код…' : verb}
                </button>
              )}
              <button className="btn-ghost" disabled={step === 'sending'} onClick={close}>Отмена</button>
            </div>
          </>
        )}

        {(step === 'code' || step === 'confirming') && (
          <>
            <div className="sheet-tt">Введите код из SMS</div>
            <div className="sheet-note">
              Код отправлен на ваш номер. На стенде SMS приходят в{' '}
              <a href={phoneUrl()} target="_blank" rel="noopener noreferrer">телефон абонента</a>.
            </div>
            <input className="code-input" value={code} autoFocus inputMode="numeric" maxLength={6}
              placeholder="••••••" onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))}
              onKeyDown={(e) => e.key === 'Enter' && code.length === 6 && confirm()} />
            {error && <div className="form-err">{error}</div>}
            <div className="sheet-btns">
              <button className="btn-fill" disabled={code.length !== 6 || step === 'confirming'} onClick={confirm}>
                {step === 'confirming' ? 'Проверяем…' : 'Подтвердить'}
              </button>
              <button className="btn-ghost" disabled={step === 'confirming'} onClick={close}>Отмена</button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
