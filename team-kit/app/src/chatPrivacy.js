const HIDDEN = '[скрыто]';
const HIDDEN_PHONE = '[номер скрыт]';
const PHONE = /(?<!\d)(?:(?:\+?7|8)[ ().-]*\d|9)(?:[ ().-]*\d){9}(?!\d)/;
const PRIVATE_TEXT = new RegExp([
  /\bbearer\s+\S+|https?:\/\/[^\s<>)]+|[\p{L}\p{N}_.+-]+@[\p{L}\p{N}.-]+/.source,
  PHONE.source,
  /(?<!\p{Nd})(?:\p{Nd}{6}|\p{Nd}{9,})(?!\p{Nd})|[a-z0-9_.=~+/-]{24,}/u.source,
].join('|'), 'giu');

export function redactChatText(value, secrets = [], keepPublicLinks = false) {
  if (typeof value !== 'string') return value;
  value = value.normalize('NFKC').replace(/[\p{Cc}\p{Cf}]/gu, (char) => '\t\r\n'.includes(char) ? char : '');
  for (const secret of secrets) {
    if (secret) value = value.split(secret.normalize('NFKC')).join(HIDDEN);
  }
  return value.replace(PRIVATE_TEXT, (match) => {
    if (match.match(PHONE)?.[0] === match) return HIDDEN_PHONE;
    if (keepPublicLinks && /^https?:\/\//i.test(match)) {
      try {
        const url = new URL(match);
        const path = decodeURIComponent(url.pathname);
        if (!url.username && !url.password && !url.search && !url.hash && redactChatText(path, secrets) === path) return match;
      } catch { /* Скрываем некорректный адрес. */ }
    }
    return HIDDEN;
  });
}

export function redactStoredMessages(messages, secrets) {
  const redact = (value) => redactChatText(value, secrets);
  const redactMessage = (message) => {
    const result = { ...message };
    if (typeof result.text === 'string') {
      result.text = redactChatText(result.text, secrets, result.role === 'assistant');
    }
    if (result.card) {
      result.card = {
        title: redact(result.card.title),
        ...(result.card.text ? { text: redact(result.card.text) } : {}),
        ...(result.card.collapsibleSources ? { collapsibleSources: true } : {}),
        rows: (result.card.rows || []).map(({ label, value, requires_operator }) => ({
          label: redact(label),
          value: redact(value),
          ...(requires_operator === true ? { requires_operator: true } : {}),
        })),
        ...(result.card.sources?.length ? {
          sources: result.card.sources.map(({ label, value }) => ({ label: redact(label), value: redact(value) })),
        } : {}),
        ...(result.card.followUp ? { followUp: redact(result.card.followUp) } : {}),
      };
    }
    if (result.dialogue_state?.pending_question) {
      result.dialogue_state = { ...result.dialogue_state, pending_question: redact(result.dialogue_state.pending_question) };
    }
    if (result.buttons) {
      result.buttons = result.buttons.map((button) => {
        const clean = { ...button, label: redact(button.label) };
        for (const key of ['text', 'summary', 'question']) {
          if (typeof button[key] === 'string') clean[key] = redact(button[key]);
        }
        if (Array.isArray(button.checked)) clean.checked = button.checked.map(redact);
        if (button.kind === 'link' && redactChatText(button.url, secrets, true) !== button.url) return null;
        return clean;
      }).filter(Boolean);
    }
    return result;
  };
  return messages.map(redactMessage);
}
