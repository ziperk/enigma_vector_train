import React, { useState, useEffect } from 'react';

// Статус-бар телефона с тикающими часами (как в прототипе).
export default function StatusBar() {
  const [time, setTime] = useState(fmt());

  useEffect(() => {
    const id = setInterval(() => setTime(fmt()), 1000);
    return () => clearInterval(id);
  }, []);

  return (
    <div className="statusbar">
      <div className="sb-l">
        <span className="clk">{time}</span>
        <svg className="ic-t" viewBox="0 0 16 16" fill="#cfcfcf">
          <path d="M15 2 1.4 7.1l3.7 1.3L13 4.2l-6.4 6.8.2 3.1 2.1-2.4L15 14z" />
        </svg>
      </div>
      <div className="sb-r">
        <svg className="ic-s" viewBox="0 0 18 12" fill="#fff">
          <rect x="0" y="8" width="3" height="4" rx="1" />
          <rect x="5" y="5.5" width="3" height="6.5" rx="1" />
          <rect x="10" y="3" width="3" height="9" rx="1" />
          <rect x="15" y="0.5" width="3" height="11.5" rx="1" />
        </svg>
        <svg className="ic-w" viewBox="0 0 20 14" fill="none" stroke="#fff" strokeWidth="1.6" strokeLinecap="round">
          <path d="M2.5 6a10 10 0 0 1 15 0" />
          <path d="M5.6 8.7a5.6 5.6 0 0 1 8.8 0" />
          <circle cx="10" cy="11.5" r="1.1" fill="#fff" stroke="none" />
        </svg>
        <svg className="ic-b" viewBox="0 0 33 14">
          <rect x="0.8" y="1" width="27" height="12" rx="3.6" fill="none" stroke="#fff" strokeWidth="1.2" />
          <rect x="29.2" y="4.3" width="2.4" height="5.4" rx="1" fill="#fff" />
          <text x="14.3" y="10.4" fontSize="8.2" textAnchor="middle" fill="#fff" fontWeight="700">54</text>
        </svg>
      </div>
    </div>
  );
}

function fmt() {
  const d = new Date();
  return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
}
