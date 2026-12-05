const { open, mkdir } = require('node:fs/promises');
const { dirname } = require('node:path');
const { parseArgs } = require('node:util');
const { chromium } = require('playwright');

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

function readOptions(cases, defaultRepeats, defaultScenarios = Object.keys(cases)) {
  const { values } = parseArgs({ options: {
    output: { type: 'string' },
    repeats: { type: 'string', default: String(defaultRepeats) },
    scenario: { type: 'string', multiple: true },
  } });
  const repeats = Number(values.repeats);
  const scenarios = values.scenario || defaultScenarios;
  if (!values.output || !Number.isSafeInteger(repeats) || repeats < 1 ||
      scenarios.some(name => !Object.hasOwn(cases, name))) {
    throw new Error('Укажите --output <новый.jsonl>, при необходимости --repeats N и --scenario ' + Object.keys(cases).join('|'));
  }
  return { output: values.output, repeats, scenarios };
}

async function runScenarios({ output, repeats, scenarios }, runScenario, beforeLogin) {
  const url = new URL(process.env.E2E_APP_URL || 'http://localhost:3000');
  if (!['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)) throw new Error('Нужен адрес локального приложения.');
  if (!process.env.TEST_SUBSCRIBER_PASSWORD && !process.env.TEST_SUBSCRIBER_TOKEN) {
    throw new Error('Нужен TEST_SUBSCRIBER_PASSWORD или TEST_SUBSCRIBER_TOKEN.');
  }

  await mkdir(dirname(output), { recursive: true });
  const report = await open(output, 'wx', 0o600);
  let browser;
  try {
    browser = await chromium.launch({ channel: 'chrome' });
    const page = await browser.newPage({ viewport: { width: 1200, height: 900 }, serviceWorkers: 'block' });
    page.setDefaultTimeout(15000);
    if (beforeLogin) await beforeLogin(page);
    const profile = await startChat(page, url, process.env.TEST_SUBSCRIBER_NUMBER || '9000000008');
    async function record(row, summary) {
      await report.writeFile(JSON.stringify(row) + '\n');
      console.log(JSON.stringify(summary));
      if (!row.helped) process.exitCode = 1;
    }

    for (let round = 1; round <= repeats; round++) {
      for (const scenario of scenarios) {
        const clear = page.getByRole('button', { name: 'Очистить' });
        if (await clear.isVisible()) await clear.click();
        await page.locator('.chat-empty').waitFor();
        await runScenario({ page, profile, round, scenario, record });
      }
    }
  } finally {
    try { await browser?.close(); } finally { await report.close(); }
  }
}

module.exports = { readOptions, runScenarios, startChat, measure, kopecks, chinaEvidence };
