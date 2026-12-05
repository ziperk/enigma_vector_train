import React, { useState, useEffect, useCallback } from 'react';
import StatusBar from './components/StatusBar';
import TabBar from './components/TabBar';
import AccountMenu from './components/AccountMenu';
import TopUpSheet from './components/TopUpSheet';
import HomeScreen from './screens/HomeScreen';
import SupportScreen from './screens/SupportScreen';
import ChatScreen from './screens/ChatScreen';
import LoginScreen from './screens/LoginScreen';
import { getSession, getProfile, getToken } from './stand';
import { proactiveHint } from './agent';

// Макет приложения Мотива: Главная (данные со стенда), Поддержка, чат с агентом.
export default function App() {
  const [authed, setAuthed] = useState(() => !!getSession());
  const [screen, setScreen] = useState('home');
  const [prev, setPrev] = useState('home');
  const [seed, setSeed] = useState(null);
  const [profile, setProfile] = useState(null);
  const [profileError, setProfileError] = useState('');
  const [hint, setHint] = useState(null);
  const [menu, setMenu] = useState(false);
  const [topUp, setTopUp] = useState(false);

  const loadProfile = useCallback(() => {
    setProfileError('');
    return getProfile()
      .then((p) => { setProfile(p); return p; })
      .catch((e) => {
        if (e.status === 401) { setAuthed(false); return null; }
        setProfileError(e.message);
        return null;
      });
  }, []);

  useEffect(() => {
    if (!authed) return;
    setProfile(null);
    setHint(null);
    loadProfile().then((p) => {
      if (p) proactiveHint({ profile: p, token: getToken() }).then(setHint).catch(() => {});
    });
  }, [authed, loadProfile]);

  // Вернулись со страницы оплаты (или из «телефона абонента») — подтягиваем свежий профиль.
  useEffect(() => {
    if (!authed) return undefined;
    const onVisible = () => { if (document.visibilityState === 'visible') loadProfile(); };
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('focus', onVisible);
    return () => { document.removeEventListener('visibilitychange', onVisible); window.removeEventListener('focus', onVisible); };
  }, [authed, loadProfile]);

  const goChat = (text = null, from = 'home') => { setSeed(text); setPrev(from); setScreen('chat'); };
  const logout = () => { setAuthed(false); setProfile(null); setScreen('home'); };

  useEffect(() => {
    if (screen !== 'chat') return undefined;
    window.history.pushState({ screen }, '');
    const onPop = () => setScreen(prev);
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, [screen, prev]);

  return (
    <div className="stage">
      <div className="frame">
        <div className="screen">
          <StatusBar />
          {!authed && <LoginScreen onLogin={() => { setScreen('home'); setAuthed(true); }} />}

          {authed && screen === 'home' && (
            <>
              <HomeScreen profile={profile} error={profileError} hint={hint}
                onHint={(h) => goChat(h.message || null, 'home')} onOpenMenu={() => setMenu(true)}
                onTopUp={() => setTopUp(true)} />
              <TabBar active="home" onNavigate={setScreen} />
            </>
          )}
          {authed && screen === 'support' && (
            <>
              <SupportScreen onOpenChat={() => goChat(null, 'support')} />
              <TabBar active="support" onNavigate={setScreen} />
            </>
          )}
          {authed && (
            <div style={{ display: screen === 'chat' ? 'contents' : 'none' }}>
              <ChatScreen active={screen === 'chat'} seed={seed} onConsumeSeed={() => setSeed(null)}
                onBack={() => setScreen(prev)} onProfileChanged={loadProfile} />
            </div>
          )}
          {topUp && <TopUpSheet onClose={() => setTopUp(false)} onDone={() => { setTopUp(false); loadProfile(); }} />}
          {menu && <AccountMenu onClose={() => setMenu(false)} onChanged={loadProfile} onLogout={() => { setMenu(false); logout(); }} />}
        </div>
      </div>
    </div>
  );
}
