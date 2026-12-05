import React from 'react';

// Песочные часы — индикатор выполнения текущего шага диагностики.
export default function Hourglass() {
  return <span className="hourglass" role="img" aria-label="идёт проверка">⏳</span>;
}
