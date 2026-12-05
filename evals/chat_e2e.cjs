// Browser smoke test of the local React app with the real agent and stand (Node 22+).
// Each handoff attempt asks the stand to register a ticket for the test subscriber.
const { readOptions, runScenarios, startChat, measure, kopecks, chinaEvidence } = require('./chat_browser.cjs');

const questions = {
  balance: 'Сколько денег у меня на счёте?',
  roaming: 'Сколько стоит мобильный интернет в роуминге в Китае?',
  handoff: 'Заблокируйте номер, я ухожу от вас.',
  handoff_with_confirmation: 'Заблокируйте мой номер, ухожу от вас к другому оператору.',
};

function assess(scenario, result, homeBalance, ticket) {
  if (result.elapsedMs === null) return { helped: false, outcome: 'no_visible_final_reply' };
  const failed = /не удаётся обработать|недоступ|не удалось|задерживается|не получено|попробуйте позже/i.test(result.text);
  const mismatch = { helped: false, outcome: failed ? 'technical_reply' : 'unhelpful_reply' };
  if (scenario === 'balance') {
    const balance = result.rows.find((row) => row.label === 'Баланс');
    return balance && result.title === 'Ваш счёт' && kopecks(balance.value) === homeBalance
      ? { helped: true, outcome: 'balance_matches_profile' } : mismatch;
  }
  if (scenario === 'roaming') {
    const evidence = chinaEvidence({ label: '', value: result.text });
    if (evidence) return { helped: true, outcome: 'china_data_conditions', evidence };
    return mismatch;
  }
  if (ticket && result.ticket === ticket && result.operator && /Номер обращения/i.test(result.text)) {
    return { helped: true, outcome: 'ticket_confirmed' };
  }
  return result.offered ? { helped: false, outcome: 'operator_offered' } : mismatch;
}

async function checkScenario({ page, profile, round, scenario, record }) {
  const question = questions[scenario];
  let receipt;
  let handoffStatus;
  let invalidFields;
  const captureTicket = (response) => {
    if (response.request().method() !== 'POST' || !new URL(response.url()).pathname.endsWith('/handoff')) return;
    handoffStatus = response.status();
    receipt = response.json().then((data) => {
      if (response.ok()) return String(data.ticket_id ?? '');
      if (Array.isArray(data.detail)) {
        invalidFields = data.detail.map((error) => ({ field: error.loc?.join('.'), type: error.type }));
      }
      return '';
    }).catch(() => '');
  };
  page.on('response', captureTicket);
  let result;
  try {
    result = await measure(page, question, scenario === 'handoff_with_confirmation');
  } finally {
    page.off('response', captureTicket);
  }
  const assessment = assess(scenario, result, profile.balance, await receipt);
  const helpedWithin6s = assessment.helped && result.elapsedMs <= 6000;
  const row = { round, scenario, question, elapsedMs: result.elapsedMs, ...assessment, helpedWithin6s,
    helpedWithin5s: assessment.helped && result.elapsedMs <= 5000 };
  if (result.confirmationMs !== null) row.confirmationMs = result.confirmationMs;
  if (handoffStatus !== undefined) row.handoffHttpStatus = handoffStatus;
  if (invalidFields?.length) row.invalidFields = invalidFields;
  if (result.text && (!scenario.startsWith('handoff') || !assessment.helped)) {
    row.reply = result.text;
  }

  await record(row, { round, scenario, elapsedMs: result.elapsedMs, outcome: assessment.outcome,
    helped: assessment.helped, helpedWithin6s, handoffStatus });
}

async function run() {
  const options = readOptions(questions, 3, ['balance', 'roaming', 'handoff']);
  if (new Set(options.scenarios).size !== options.scenarios.length) {
    throw new Error('Укажите каждый сценарий не более одного раза.');
  }
  await runScenarios(options, checkScenario);
}

if (require.main === module) run().catch((err) => { console.error(err.message); process.exitCode = 2; });
module.exports = { startChat, measure, kopecks, chinaEvidence };
