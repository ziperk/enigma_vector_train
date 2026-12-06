import { redactChatText } from './chatPrivacy';

const MAX_USER_MESSAGES = 20;
const MAX_HISTORY_LENGTH = 200;
const MAX_TURN_LENGTH = 8000;
const LEGACY_GUARD_NOTICES = new Set([
  'Сформулируйте, пожалуйста, свой вопрос по услугам МОТИВ отдельным сообщением.',
  'Не удалось проверить обращение. Попробуйте отправить его ещё раз.',
]);

export const isTransientMessage = (message) => message.transient === true
  || (message.role === 'assistant' && typeof message.text === 'string' && LEGACY_GUARD_NOTICES.has(message.text.trim()));

export const actionKey = (button) => {
  if (button.kind === 'handoff') return 'handoff';
  if (button.kind === 'service' && ['activate', 'deactivate'].includes(button.action)) {
    return `service:${Number(button.service_id)}:${button.action}`;
  }
  return null;
};

export const asHistoryText = (message) => message.text
  || (message.card?.collapsibleSources && message.card.text)
  || (message.card ? [
    message.card.text,
    message.card.title,
    ...(message.card.rows || []).map((r) => `${r.label}: ${r.value}`),
    message.card.followUp,
  ].filter(Boolean).join('\n') : '');

export function buildRequestHistory(messages, secrets, { forHandoff = false } = {}) {
  const turns = [];
  let userMessages = 0;
  for (let i = messages.length - 1; i >= 0; i--) {
    const message = messages[i];
    if (message.steps || isTransientMessage(message) || (message.error && !message.agentReply) ||
        (message.role !== 'assistant' && message.role !== 'user')) continue;
    if (forHandoff && message.error) continue;
    const text = forHandoff && message.card?.collapsibleSources
      ? [message.card.text, message.card.followUp].filter(Boolean).join('\n')
      : asHistoryText(message);
    const content = redactChatText(String(text).trim(), secrets);
    if (!content) continue;

    const turn = {
      role: message.role,
      content: content.length <= MAX_TURN_LENGTH ? content : Array.from(content).slice(0, MAX_TURN_LENGTH).join(''),
    };
    if (forHandoff) {
      turns.push(turn);
      if (turns.length === 16) break;
      continue;
    }
    if (message.role === 'assistant' && message.diagnosis_ref) turn.diagnosis_ref = message.diagnosis_ref;
    if (message.role === 'assistant' && message.dialogue_state) {
      const { active_intent, pending_question, alternative_intent, offered_step, knowledge_turn } = message.dialogue_state;
      turn.dialogue_state = { active_intent };
      if (pending_question != null) turn.dialogue_state.pending_question = redactChatText(pending_question, secrets);
      if (alternative_intent != null) turn.dialogue_state.alternative_intent = alternative_intent;
      if (offered_step != null) turn.dialogue_state.offered_step = offered_step;
      if (knowledge_turn != null) turn.dialogue_state.knowledge_turn = knowledge_turn;
    }
    turns.push(turn);
    if (turn.role === 'user' && ++userMessages === MAX_USER_MESSAGES) break;
  }
  turns.reverse();
  if (turns.length <= MAX_HISTORY_LENGTH) return turns;

  // Keep whole exchanges within the API limit, including the user who prompted the first reply.
  const recent = turns.slice(-MAX_HISTORY_LENGTH);
  const firstUser = recent.findIndex((turn) => turn.role === 'user');
  if (firstUser >= 0) return recent.slice(firstUser);

  // A single user can receive more replies than the entire transport budget.
  const lastUser = turns.slice(0, -MAX_HISTORY_LENGTH).reverse().find((turn) => turn.role === 'user');
  return lastUser ? [lastUser, ...recent.slice(1)] : recent;
}
