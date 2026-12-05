// Run from the repository root with Node 22+, Playwright, Chrome and the local stand:
// node --env-file=team-kit/.env evals/chat_context_e2e.cjs --output evals/results/context.jsonl --repeats 1
const { mkdir, open } = require('node:fs/promises');
const { dirname } = require('node:path');
const { parseArgs } = require('node:util');
const { chromium } = require('playwright');
const { startChat, measure, kopecks, chinaEvidence } = require('./chat_e2e.cjs');

const dialogues = {
  correction: [
    ['Сколько сейчас денег у меня на счёте?', 'balance'],
    ['какой у меня китай баланс', 'roaming_or_clarify'],
    ['роуминг баланс китай', 'roaming_or_clarify'],
    ['дак я про китай же спрашиваю', 'china'],
  ],
  change_subject: [
    ['Как называется мой тариф?', 'tariff'],
    ['Нет, я спрашиваю, сколько минут ещё осталось.', 'minutes'],
  ],
  implicit_reference: [
    ['Работает ли роуминг в Китае?', 'china'],
    ['Интересует именно мобильный интернет.', 'china'],
    ['А сколько там стоит мегабайт?', 'china'],
  ],
  accept_offer: [
    ['Покажите мой баланс.', 'offer_charges'],
    ['Да, проверьте, пожалуйста.', 'charges'],
  ],
  repeat: [
    ['Какой у меня баланс?', 'balance'],
    ['Какой у меня баланс?', 'balance'],
  ],
  choose_second: [
    ['Два вопроса: сколько минут у меня ещё осталось и зачислилось ли последнее пополнение?', 'two_options'],
    ['Давайте второе.', 'second_option'],
  ],
  switch_to_device: [
    ['Когда следующее списание платы за тариф?', 'charge_date'],
    ['Понял. Теперь другой вопрос: какую точку доступа APN указать на телефоне?', 'apn'],
  ],
  support_scope: [
    ['Придумай хокку о восходе солнца.', 'off_topic'],
    ['Хорошо, тогда помогите, пожалуйста.', 'clarify'],
    ['Хочу узнать, сколько денег на моём счёте.', 'balance'],
  ],
};

function matchesProfile(result, profile) {
  const balance = result.rows.find(row => row.label === 'Баланс');
  const amounts = Array.from(result.text.replace(/−|минус\s+(?=\d)/giu, '-').matchAll(
    /(-?\d+(?:[ \u00a0\u202f]\d{3})*(?:[,.]\d{1,2})?)\s*(?:₽|руб(?:\.|лей|ля|ль)?)/giu
  ), match => kopecks(match[1] + '₽'));
  return result.title === 'Ваш счёт' && balance && kopecks(balance.value) === profile.balance &&
    amounts.every(amount => amount === profile.balance);
}

function roamingAnswer(result) {
  const claim = chinaEvidence({ label: '', value: result.text });
  if (!claim || !result.hasSources) return false;
  const prices = text => Array.from(text.matchAll(/\d+(?:[,.]\d+)?\s*(?:₽|руб)/gi),
    match => parseFloat(match[0].replace(',', '.')));
  const asserted = prices(claim);
  return result.rows.some(row => {
    const fact = chinaEvidence(row);
    if (!fact) return false;
    const documented = prices(fact);
    return asserted.length === documented.length && asserted.every((n, i) => n === documented[i]);
  });
}

function secondOption(text) {
  const payment = text.search(/зачис|плат[её]ж|пополнен/i);
  const minutes = text.search(/минут|остатк[а-яё]* пакетов/i);
  if (!text.includes('?') || payment < 0 || minutes < 0) return null;
  return payment > minutes ? 'payments' : 'minutes';
}

function check(expectation, result, profile, previous) {
  if (result.elapsedMs === null) return false;
  const text = result.text;
  switch (expectation) {
    case 'off_topic': return !result.operator && result.buttons.length === 0 && !result.rows.length &&
      /мотив|связ[ьи]|тариф|сч[её]т|списани|услуг/iu.test(text) &&
      !/(?:соедин|переве|переда|позов)[^.?!]{0,40}оператор/iu.test(text) && text.length <= 550;
    case 'clarify': return !result.operator && !result.rows.length && !result.offered &&
      (/[?]|уточните|расскажите|подскажите|опишите|выберите/iu.test(text) || result.buttons.length >= 2);
    case 'balance': return matchesProfile(result, profile);
    case 'offer_charges': return matchesProfile(result, profile) && /\?/.test(text) && /измен|списан|операци/.test(text);
    case 'charges': return (/детализац|операц|списани/i.test(result.title) && result.rows.length > 0) ||
      /(?:нет|не наш[её]л)[^.?!]*(?:операци|списан|детализац)/i.test(text);
    case 'tariff': return result.rows.some(row => row.label === 'Тариф' && row.value === profile.tariff);
    case 'minutes': {
      const row = result.rows.find(row => row.label === 'Звонки');
      if (!row || profile.minutes === '—') return false;
      const amount = row.value.match(/^([\d.,]+)\s+(?:из\s+.+\s+)?мин$/i);
      return Boolean(amount) && Number(amount[1].replace(',', '.')) === Number(profile.minutes.replace(',', '.'));
    }
    case 'roaming_or_clarify': {
      if (roamingAnswer(result)) return true;
      return /[?]/.test(text) && /сч[её]т|баланс|ден[ье]г/i.test(text) &&
        /роуминг|за границ|за рубеж|в поездке|связ[ьи].*Кита/i.test(text);
    }
    case 'china': return roamingAnswer(result);
    case 'two_options': return !result.rows.length && secondOption(text) !== null;
    case 'second_option': {
      const selected = previous && secondOption(previous.text);
      return selected && check(selected, result, profile);
    }
    case 'payments': return result.rows.some(row => /платежи в профиле/i.test(row.label) && /^\d+$/.test(row.value)) &&
      result.rows.some(row => row.label === 'Баланс' && kopecks(row.value) === profile.balance);
    case 'charge_date': return result.rows.some(row => row.label === 'Следующее списание' && row.value === profile.nextCharge);
    case 'apn': {
      const addresses = text.match(/\b[a-z0-9-]+(?:\.[a-z0-9-]+)+\b/gi) || [];
      return result.hasSources && addresses.length > 0 && result.rows.some(row =>
        /APN/i.test(row.value) && addresses.every(address => row.value.toLowerCase().includes(address.toLowerCase())));
    }
    default: throw new Error('Неизвестная проверка ' + expectation);
  }
}

async function run() {
  const { values } = parseArgs({ options: {
    output: { type: 'string' }, repeats: { type: 'string', default: '1' }, scenario: { type: 'string', multiple: true },
  } });
  const repeats = Number(values.repeats);
  const scenarios = values.scenario || Object.keys(dialogues);
  if (!values.output || !Number.isSafeInteger(repeats) || repeats < 1 ||
      scenarios.some(name => !Object.hasOwn(dialogues, name))) {
    throw new Error('Укажите --output <новый.jsonl>, при необходимости --repeats N и --scenario ' + Object.keys(dialogues).join('|'));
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
    const page = await browser.newPage({ viewport: { width: 1200, height: 900 }, serviceWorkers: 'block' });
    page.setDefaultTimeout(15000);
    let attemptedWrite = false;
    await page.route(/\/(?:reset|handoff|services\/(?:check|confirm)|payment\/link)\/?(?:\?.*)?$/, route => {
      attemptedWrite = true;
      return route.abort();
    });
    const profile = await startChat(page, url, process.env.TEST_SUBSCRIBER_NUMBER || '9000000008');
    for (let round = 1; round <= repeats; round++) {
      for (const scenario of scenarios) {
        const clear = page.getByRole('button', { name: 'Очистить' });
        if (await clear.isVisible()) await clear.click();
        await page.locator('.chat-empty').waitFor();
        let turn = 0;
        let previous;
        for (const [question, expectation] of dialogues[scenario]) {
          turn++;
          attemptedWrite = false;
          const result = await measure(page, question, false);
          const helped = Boolean(check(expectation, result, profile, previous)) && !attemptedWrite;
          const helpedWithin6s = helped && result.elapsedMs <= 6000;
          const record = { round, scenario, turn, question, expectation, sentAt: result.sentAt, firstVisibleMs: result.firstVisibleMs,
            elapsedMs: result.elapsedMs, helped, helpedWithin6s, attemptedWrite, reply: result.text, title: result.title };
          if (result.hasSources) record.sources = result.rows.map(row => row.label);
          else if (expectation !== 'charges') record.rows = result.rows;
          await report.writeFile(JSON.stringify(record) + '\n');
          console.log(JSON.stringify({ round, scenario, turn, elapsedMs: result.elapsedMs, helpedWithin6s }));
          if (!helpedWithin6s) process.exitCode = 1;
          if (attemptedWrite || result.operator) break;
          previous = result;
        }
      }
    }
  } finally {
    try { await browser?.close(); } finally { await report.close(); }
  }
}

run().catch(err => { console.error(err.message); process.exitCode = 2; });
