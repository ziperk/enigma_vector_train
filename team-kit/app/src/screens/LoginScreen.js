import React, { useState } from 'react';
import { login } from '../stand';
import { TEST_USERS, fmtPhone } from '../testUsers';

// Вход тестового абонента. В настоящем приложении токен приходит в WebView (?token=…).
export default function LoginScreen({ onLogin }) {
  const [msisdn, setMsisdn] = useState(TEST_USERS[0][0]);
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError('');
    try {
      await login(msisdn, password);
      onLogin();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="screen-body">
      <div className="topbar"><div className="topbar-title">Вход</div></div>
      <form className="card login" onSubmit={submit}>
        <label className="fld">
          <span>Тестовый абонент</span>
          <select value={msisdn} onChange={(e) => setMsisdn(e.target.value)}>
            {TEST_USERS.map(([m, label], i) => (
              <option key={m} value={m}>{`${i + 1}. ${fmtPhone(m)} — ${label}`}</option>
            ))}
          </select>
        </label>
        <label className="fld">
          <span>Номер (можно ввести вручную)</span>
          <input value={msisdn} onChange={(e) => setMsisdn(e.target.value.replace(/[^\d+]/g, ''))} inputMode="tel" />
        </label>
        <label className="fld">
          <span>Пароль</span>
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} />
        </label>
        {error && <div className="form-err">{error}</div>}
        <button className="btn-fill btn-block" disabled={busy}>{busy ? 'Входим…' : 'Войти'}</button>
      </form>
      <div className="version">Тестовый стенд. Все данные вымышленные.</div>
    </div>
  );
}
