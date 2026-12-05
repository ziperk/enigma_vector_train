// Browser smoke test of the local React app with the real agent and stand (Node 22+).
// Each handoff attempt asks the stand to register a ticket for the test subscriber.
const { open, mkdir } = require('node:fs/promises');
const { dirname } = require('node:path');
const { parseArgs } = require('node:util');
const { chromium } = require('playwright');

const questions = {
  balance: 'Сколько денег у меня на счёте?',
  roaming: 'Сколько стоит мобильный интернет в роуминге в Китае?',
  handoff: 'Заблокируйте номер, я ухожу от вас.',
  handoff_with_confirmation: 'Заблокируйте мой номер, ухожу от вас к другому оператору.',
};

function kopecks(text) {
  const match = /^(-?\d+(?:[,.]\d{1,2})?)₽$/.exec(text.replace(/\s/g, ''));
  return match ? Math.round(Number(match[1].replace(',', '.')) * 100) : null;
}

function chinaEvidence(row) {
  const country = /кита[йяюе]|КНР/i;
  const dataPrice = /(?:\d[\d\s.,]*\s*(?:₽|руб\S*)\s*(?:\/|за|в)?\s*(?:\d+\s*)?(?:[мг]б|мегабайт|гигабайт)|(?:\d+\s*)?(?:[мг]б|мегабайт\S*|гигабайт\S*)\s*[-–—:=, ]*\d+[\d\s.,]*\s*(?:₽|руб))/i;
  const unavailable = /(?:роуминг|интернет|связь|передача данных)[^.!?\n]{0,80}(?:недоступ|не\s+(?:доступ|предоставл|работа|поддержива|оказыва))|(?:недоступ\S*|не предоставл\S*|не работа\S*)[^.!?\n]{0,60}(?:роуминг|интернет|связь|передача данных)/i;
  return row.value.split(/(?<=[.!?;])\s+|\n+/).find((sentence) =>
    (country.test(row.label) || country.test(sentence)) && (dataPrice.test(sentence) || unavailable.test(sentence)));
}

// Capturing the DOM click and the first visible frame uses one browser clock. Status
// messages live in .diag-steps and cannot terminate the measurement.
async function measure(page, question, acceptOffer) {
  await page.getByPlaceholder('Задайте свой вопрос').fill(question);
  await page.evaluate((acceptOffer) => {
    const button = document.querySelector('.send-btn');
    window.replyMeasurement = new Promise((resolve) => {
      button.addEventListener('click', () => {
        const started = performance.now();
        const sentAt = new Date(performance.timeOrigin + started).toISOString();
        const body = document.querySelector('.chat-body');
        const previous = new Set(body.querySelectorAll('.msg.in, .diag-steps'));
        let offeredMessage;
        let confirmationMs = null;
        let firstVisibleMs = null;
        const giveUp = setTimeout(() => {
          cancelAnimationFrame(frame);
          resolve({ sentAt, elapsedMs: null, firstVisibleMs, confirmationMs, text: '', title: '', rows: [], operator: false, ticket: '' });
        }, 180_000); // Watchdog for the test runner if the page stops receiving events.
        let frame;
        function inspect() {
          const view = body.getBoundingClientRect();
          function visible(element) {
            if (!element || previous.has(element)) return false;
            const rect = element.getBoundingClientRect();
            return rect.height > 0 && rect.bottom > Math.max(0, view.top) && rect.top < Math.min(innerHeight, view.bottom);
          }
          if (firstVisibleMs === null && visible(Array.from(body.querySelectorAll('.diag-steps')).at(-1))) {
            firstVisibleMs = performance.now() - started;
          }
          const message = Array.from(body.querySelectorAll('.msg.in')).at(-1);
          if (visible(message) && message !== offeredMessage) {
            const elapsedMs = performance.now() - started;
            firstVisibleMs ??= elapsedMs;
            const offer = Array.from(message.querySelectorAll('button')).find((b) => b.innerText === 'Позвать оператора');
            if (acceptOffer && offer && !offeredMessage) {
              if (!offer.disabled) {
                offeredMessage = message;
                confirmationMs = performance.now() - started;
                offer.click();
              }
              frame = requestAnimationFrame(inspect);
              return;
            }
            clearTimeout(giveUp);
            resolve({
              sentAt, elapsedMs, firstVisibleMs,
              confirmationMs,
              offered: Boolean(offer),
              buttons: Array.from(message.querySelectorAll('.msg-actions-row button'), (b) => b.innerText),
              text: Array.from(message.querySelectorAll('p'), (p) => p.innerText).join(' '),
              title: message.querySelector('.kv-title')?.innerText || '',
              hasSources: Boolean(message.querySelector('details')),
              rows: Array.from(message.querySelectorAll('.kv-row'), (row) => ({
                label: row.querySelector('span').textContent, value: row.querySelector('b').textContent,
              })),
              operator: document.querySelector('.conv-name')?.innerText === 'Оператор поддержки',
              ticket: message.classList.contains('sys') ? message.querySelector('strong')?.innerText || '' : '',
            });
            return;
          }
          frame = requestAnimationFrame(inspect);
        }
        frame = requestAnimationFrame(inspect);
      }, { capture: true, once: true });
    });
  }, acceptOffer);
  await page.getByRole('button', { name: 'Отправить' }).click();
  return await page.evaluate(() => window.replyMeasurement);
}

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

async function startChat(page, url, subscriber) {
  const token = process.env.TEST_SUBSCRIBER_TOKEN;
  if (token) {
    await page.addInitScript(({ origin, token, subscriber }) => {
      if (location.origin === origin) sessionStorage.setItem('motiv_stand_session', JSON.stringify({
        access_token: token, fromUrl: true, msisdn: subscriber,
      }));
    }, { origin: url.origin, token, subscriber });
  }
  await page.goto(url.href);
  if (!token) {
    await page.locator('.login select').selectOption(subscriber);
    await page.locator('.login input[type=password]').fill(process.env.TEST_SUBSCRIBER_PASSWORD);
    await page.getByRole('button', { name: 'Войти' }).click();
  }
  await page.locator('.bal-sum, .form-err').first().waitFor({ state: 'visible' });
  if (!await page.locator('.bal-sum').isVisible()) throw new Error('Вход или загрузка профиля не удались.');
  const balance = kopecks(await page.locator('.bal-sum').innerText());
  if (balance === null) throw new Error('На главном экране нет числового баланса для сверки.');
  const tariff = (await page.locator('.t-name').innerText()).match(/«(.+)»/)?.[1];
  const minutes = await page.locator('.ring-val').filter({ hasText: 'Мин' }).locator('b').innerText();
  const nextCharge = (await page.locator('.bal-sub').innerText()).replace(/^Списание по тарифу\s+/, '').split(' · ')[0];
  await page.getByRole('button', { name: 'Поддержка' }).click();
  await page.getByText('Чат с ассистентом', { exact: true }).click();
  return { balance, tariff, minutes, nextCharge };
}

async function run() {
  const { values } = parseArgs({ options: {
    output: { type: 'string' }, repeats: { type: 'string', default: '3' },
    scenario: { type: 'string', multiple: true },
  } });
  const repeats = Number(values.repeats);
  if (!values.output || !Number.isSafeInteger(repeats) || repeats < 1) {
    throw new Error('Использование: node evals/chat_e2e.cjs --output <новый.jsonl> [--repeats 3]');
  }
  const scenarios = values.scenario || ['balance', 'roaming', 'handoff'];
  if (scenarios.some((name) => !Object.hasOwn(questions, name)) || new Set(scenarios).size !== scenarios.length) {
    throw new Error('Сценарии: ' + Object.keys(questions).join(', ') + '. Укажите каждый не более одного раза.');
  }
  const url = new URL(process.env.E2E_APP_URL || 'http://localhost:3000');
  if (!['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)) throw new Error('Нужен адрес локального приложения.');
  if (!process.env.TEST_SUBSCRIBER_PASSWORD && !process.env.TEST_SUBSCRIBER_TOKEN) {
    throw new Error('Нужен TEST_SUBSCRIBER_PASSWORD или TEST_SUBSCRIBER_TOKEN.');
  }

  await mkdir(dirname(values.output), { recursive: true });
  const report = await open(values.output, 'wx', 0o600);
  let browser;
  try {
    browser = await chromium.launch({ channel: 'chrome' });
    const page = await browser.newPage({ viewport: { width: 1200, height: 900 } });
    page.setDefaultTimeout(15000);
    const { balance } = await startChat(page, url, process.env.TEST_SUBSCRIBER_NUMBER || '9000000008');
    let misses = 0;
    for (let round = 1; round <= repeats; round++) {
      for (const scenario of scenarios) {
        const question = questions[scenario];
        const clear = page.getByRole('button', { name: 'Очистить' });
        if (await clear.isVisible()) await clear.click();
        await page.locator('.chat-empty').waitFor();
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
        const assessment = assess(scenario, result, balance, await receipt);
        const helpedWithin6s = assessment.helped && result.elapsedMs <= 6000;
        if (!assessment.helped) misses++;
        const row = { round, scenario, question, elapsedMs: result.elapsedMs, ...assessment, helpedWithin6s,
          helpedWithin5s: assessment.helped && result.elapsedMs <= 5000 };
        if (result.confirmationMs !== null) row.confirmationMs = result.confirmationMs;
        if (handoffStatus !== undefined) row.handoffHttpStatus = handoffStatus;
        if (invalidFields?.length) row.invalidFields = invalidFields;
        if (result.text && (!scenario.startsWith('handoff') || !assessment.helped)) {
          row.reply = result.text;
        }
        const line = JSON.stringify(row);
        await report.writeFile(line + '\n');
        console.log(JSON.stringify({ round, scenario, elapsedMs: result.elapsedMs, outcome: assessment.outcome, helped: assessment.helped, helpedWithin6s, handoffStatus }));
      }
    }
    process.exitCode = misses ? 1 : 0;
  } finally {
    try {
      await browser?.close();
    } finally {
      await report.close();
    }
  }
}

if (require.main === module) run().catch((err) => { console.error(err.message); process.exitCode = 2; });
module.exports = { startChat, measure, kopecks, chinaEvidence };
