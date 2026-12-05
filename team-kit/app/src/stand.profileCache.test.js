function loadStand() {
  jest.resetModules();
  process.env.REACT_APP_AGENT_URL = 'http://localhost:8001/chat';
  process.env.REACT_APP_AGENT_PROFILE_CACHE = '1';
  window.sessionStorage.setItem('motiv_stand_session', JSON.stringify({ access_token: 'test-token' }));
  return require('./stand');
}

function response(data, status = 200) {
  return { ok: status < 300, status, json: async () => data };
}

afterEach(() => {
  delete process.env.REACT_APP_AGENT_URL;
  delete process.env.REACT_APP_AGENT_PROFILE_CACHE;
  window.sessionStorage.clear();
  delete global.fetch;
});

test('successful service confirmation refreshes the agent without forwarding the SMS code', async () => {
  const { confirmService } = loadStand();
  global.fetch = jest.fn().mockResolvedValueOnce(response({ ok: true })).mockResolvedValueOnce(response({ ok: true }));
  await confirmService('q1', '123456');
  expect(global.fetch.mock.calls[0][0]).toMatch(/\/services\/confirm$/);
  const [url, options] = global.fetch.mock.calls[1];
  expect(url).toBe('http://localhost:8001/chat/profile/refresh');
  expect(JSON.parse(options.body)).toEqual({ event: 'service_confirmed', action_id: 'q1' });
});

test('payment must be paid before refreshing the agent', async () => {
  const { getPaymentStatus } = loadStand();
  global.fetch = jest.fn().mockResolvedValueOnce(response({ status: 'pending' }))
    .mockResolvedValueOnce(response({ status: 'paid' })).mockResolvedValueOnce(response({ ok: true }));
  await getPaymentStatus('p1');
  expect(global.fetch).toHaveBeenCalledTimes(1);
  await getPaymentStatus('p1');
  expect(JSON.parse(global.fetch.mock.calls[2][1].body)).toEqual({ event: 'payment_paid', action_id: 'p1' });
});

test('notification is retried when the agent could not refresh the profile', async () => {
  const { confirmService, flushAgentProfileUpdates } = loadStand();
  global.fetch = jest.fn().mockResolvedValueOnce(response({ ok: true }))
    .mockResolvedValueOnce(response({}, 503)).mockResolvedValueOnce(response({ ok: true }));
  await expect(confirmService('q2', '123456')).resolves.toEqual({ ok: true });
  await flushAgentProfileUpdates();
  await flushAgentProfileUpdates();
  expect(global.fetch).toHaveBeenCalledTimes(3);
  expect(global.fetch.mock.calls[2][1].body).toBe(global.fetch.mock.calls[1][1].body);
});
