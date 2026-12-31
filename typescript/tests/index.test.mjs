import assert from 'node:assert/strict';
import { createHmac } from 'node:crypto';
import test from 'node:test';
import { Cyzora, CyzoraError, WebhookEvents, toCents } from '../dist/index.js';

const clientWith = (body, capture) => new Cyzora({
  secretKey: 'sk_live_x',
  webhookSecrets: ['whsec_a'],
  fetchImpl: async (url, init) => {
    capture.url = String(url);
    capture.init = init;
    return { ok: true, status: 200, text: async () => body };
  },
});

test('amounts round up to whole shillings and test events are known', () => {
  assert.equal(toCents(2500.4), 250100);
  assert.equal(WebhookEvents.WebhookTest, 'webhook.test');
});

test('charge payload, phone normalization and idempotency key', async () => {
  const capture = {};
  const client = clientWith('{"id":"chg_1"}', capture);
  await client.createCharge({
    amountKes: 2500.4, phone: '0712345678', network: 'tkash', idempotencyKey: 'INV-1',
  });
  assert.equal(capture.url, 'https://api.cyzora.co.ke/api/v1/charges');
  assert.deepEqual(JSON.parse(capture.init.body), {
    amount: 250100, phone: '254712345678', network: 'tkash',
  });
  assert.equal(capture.init.headers['Idempotency-Key'], 'INV-1');
});

test('payouts reject fractional shillings and incomplete destinations', async () => {
  const client = clientWith('{}', {});
  await assert.rejects(() => client.createPayout({ amountKes: 1500.5, phone: '0712345678' }), CyzoraError);
  await assert.rejects(() => client.createPayout({
    amountKes: 1500, destinationType: 'paybill', shortCode: '100000',
  }), CyzoraError);
});

test('fee preview uses destination and wallet query parameters', async () => {
  const capture = {};
  const client = clientWith('{}', capture);
  await client.payoutFeePreview(2500, 'paybill', 'collections');
  assert.equal(
    capture.url,
    'https://api.cyzora.co.ke/api/v1/payouts/fee-preview?amount=250000&destination=paybill&wallet=collections',
  );
});

test('statement verification is public and exports return raw CSV', async () => {
  const capture = {};
  const client = clientWith('{"valid":true}', capture);
  await client.verifyStatement('K7PX3MZQ9H2D');
  assert.equal(capture.url, 'https://api.cyzora.co.ke/api/v1/public/statements/verify/K7PX3MZQ9H2D');
  assert.equal(capture.init.headers['X-API-Key'], undefined);

  const csvClient = clientWith('date,amount\n2026-10-01,2500.00\n', {});
  assert.equal(await csvClient.exportCharges({ status: 'succeeded' }), 'date,amount\n2026-10-01,2500.00\n');
});

test('signature checks the exact bytes and event headers must agree', () => {
  const client = clientWith('{}', {});
  const raw = Buffer.from([0xff, 0xfe, 0x00, 0x7b]);
  const sig = createHmac('sha256', 'whsec_a').update(raw).digest('hex');
  assert.equal(client.verifyWebhookSignature(raw, sig), true);
  assert.equal(client.verifyWebhookSignature(raw, sig.toUpperCase()), false);

  const body = Buffer.from('{"event":"charge.succeeded"}');
  const bodySig = createHmac('sha256', 'whsec_a').update(body).digest('hex');
  assert.equal(client.constructWebhookEvent(body, bodySig, 'charge.succeeded').event, 'charge.succeeded');
  assert.throws(() => client.constructWebhookEvent(body, bodySig, 'payout.paid'), CyzoraError);
});

test('charge metadata values become strings, description is not sent, 20-key cap', async () => {
  const capture = {};
  const client = clientWith('{"id":"chg_1"}', capture);
  await client.createCharge({
    amountKes: 100, phone: '0712345678', description: 'ignored',
    metadata: { orderId: 1001, paid: false, note: 'x', skip: null, cart: { a: 1 } },
  });
  const body = JSON.parse(capture.init.body);
  assert.equal(body.description, undefined);
  assert.deepEqual(body.metadata, { orderId: '1001', paid: 'false', note: 'x', cart: '{"a":1}' });

  const tooMany = Object.fromEntries(Array.from({ length: 21 }, (_, i) => [`k${i}`, i]));
  await assert.rejects(() => client.createCharge({ amountKes: 100, phone: '0712345678', metadata: tooMany }), CyzoraError);
});

test('listCharges sends the rail query names', async () => {
  const capture = {};
  const client = clientWith('[]', capture);
  const list = await client.listCharges({ status: 'succeeded', fromDate: '2026-10-01', toDate: '2026-10-31', mode: 'all' });
  assert.deepEqual(list, []);
  assert.equal(capture.url, 'https://api.cyzora.co.ke/api/v1/charges?status=succeeded&from_date=2026-10-01&to_date=2026-10-31&mode=all');
});

test('wallet move and subsidiary transfers use exact cents and idempotency keys', async () => {
  const capture = {};
  const client = clientWith('{}', capture);
  await client.previewWalletMove(1500.5);
  assert.equal(capture.url, 'https://api.cyzora.co.ke/api/v1/wallets/move/preview?amount=150050');

  await client.moveToPayouts(2000, { idempotencyKey: 'MV-1' });
  assert.equal(capture.url, 'https://api.cyzora.co.ke/api/v1/wallets/move');
  assert.deepEqual(JSON.parse(capture.init.body), { amount: 200000 });
  assert.equal(capture.init.headers['Idempotency-Key'], 'MV-1');
  await assert.rejects(() => client.moveToPayouts(0), CyzoraError);

  await client.createSubsidiaryTransfer({ subsidiaryId: 'sub_1', amountKes: 500, fromWallet: 'payouts', idempotencyKey: 'ST-1' });
  assert.equal(capture.url, 'https://api.cyzora.co.ke/api/v1/wallets/subsidiary-transfers');
  assert.deepEqual(JSON.parse(capture.init.body), { subsidiary_id: 'sub_1', amount: 50000, from_wallet: 'payouts' });
  await assert.rejects(() => client.createSubsidiaryTransfer({ amountKes: 500 }), CyzoraError);

  await client.previewSubsidiaryTransfer({ subsidiaryId: 'sub_1', amountKes: 500, fromWallet: 'collections' });
  assert.equal(capture.url, 'https://api.cyzora.co.ke/api/v1/wallets/subsidiary-transfers/preview?subsidiary_id=sub_1&from_wallet=collections&amount=50000');

  await client.getPayoutBatch('b 1');
  assert.equal(capture.url, 'https://api.cyzora.co.ke/api/v1/payouts/batches/b%201');
});

test('errors expose the stable API code', async () => {
  const client = new Cyzora({
    secretKey: 'sk_live_x',
    fetchImpl: async () => ({ ok: false, status: 400, text: async () => '{"error":"the smallest payout is KES 30","code":"amount_too_small"}' }),
  });
  await assert.rejects(() => client.listPayoutChannels(), (e) => e instanceof CyzoraError && e.code === 'amount_too_small' && e.status === 400);
});

test('direct payment payload, channel and idempotency key', async () => {
  const capture = {};
  const client = clientWith('{"id":"dp_1","status":"pending"}', capture);
  const payment = await client.createDirectPayment({
    amountKes: 1500, phone: '0712345678', channel: 'shop-2', accountRef: 'x'.repeat(70),
    description: 'y'.repeat(150), idempotencyKey: 'INV-1',
  });
  assert.equal(payment.status, 'pending');
  assert.equal(capture.url, 'https://api.cyzora.co.ke/api/v1/direct/payments');
  assert.equal(capture.init.method, 'POST');
  assert.equal(capture.init.headers['Idempotency-Key'], 'INV-1');
  assert.deepEqual(JSON.parse(capture.init.body), {
    amount: 150000, phone: '254712345678', channel: 'shop-2', account_ref: 'x'.repeat(64), description: 'y'.repeat(140),
  });

  await client.createDirectPayment({ amountCents: 20000, phone: '0712345678' });
  assert.deepEqual(JSON.parse(capture.init.body), { amount: 20000, phone: '254712345678' });
});

test('direct payments refuse bad amounts and phones before sending', async () => {
  const capture = {};
  const client = clientWith('{}', capture);
  for (const bad of [{ amountKes: 1500.5 }, { amountKes: 0 }, { amountKes: -5 }, { amountKes: NaN }, { amountKes: 1, amountCents: 150 }]) {
    await assert.rejects(() => client.createDirectPayment({ ...bad, phone: '0712345678' }), CyzoraError);
  }
  await assert.rejects(() => client.createDirectPayment({ amountKes: 100, phone: '12345' }), CyzoraError);
  assert.equal(capture.url, undefined);
});

test('direct payment reads and webhook names', async () => {
  const capture = {};
  const base = 'https://api.cyzora.co.ke/api/v1/direct';
  const client = clientWith('{"payments":[],"channels":[]}', capture);
  assert.deepEqual((await client.listDirectPayments({ status: 'failed', q: 'INV 1', channel: 'main', from: '2026-12-30T00:00:00Z', limit: 10 })).payments, []);
  assert.equal(capture.url, `${base}/payments?status=failed&q=INV+1&channel=main&from=2026-12-30T00%3A00%3A00Z&limit=10`);
  await client.getDirectPayment('tzp_a/b');
  assert.equal(capture.url, `${base}/payments/tzp_a%2Fb`);
  await client.listDirectChannels();
  assert.equal(capture.url, `${base}/channels`);
  await client.getDirectState();
  assert.equal(capture.url, base);
  await client.getDirectInsights(7);
  assert.equal(capture.url, `${base}/insights?days=7`);
  await client.getDirectInsights();
  assert.equal(capture.url, `${base}/insights`);
  assert.equal(WebhookEvents.DirectPaymentSucceeded, 'direct_payment.succeeded');
  assert.equal(WebhookEvents.DirectPaymentFailed, 'direct_payment.failed');
});

test('a refused direct prompt is retried with its key and comes back failed', async () => {
  const replies = [
    [502, '{"error":"Safaricom did not accept the prompt.","code":"provider_refused"}'],
    [200, '{"id":"dp_1","status":"failed"}'],
  ];
  const seen = [];
  const make = () => new Cyzora({
    secretKey: 'sk_live_x',
    fetchImpl: async (_url, init) => {
      const [status, body] = replies[seen.push(init.headers['Idempotency-Key']) - 1];
      return { ok: status < 400, status, text: async () => body };
    },
  });
  const p = await make().createDirectPayment({ amountKes: 100, phone: '0712345678', idempotencyKey: 'INV-1' });
  assert.equal(p.status, 'failed');
  assert.deepEqual(seen, ['INV-1', 'INV-1']);

  seen.length = 0; // without a key nothing is sent twice
  await assert.rejects(() => make().createDirectPayment({ amountKes: 100, phone: '0712345678' }), (e) => e.code === 'provider_refused');
  assert.equal(seen.length, 1);
});

test('direct channels: add, change, read, remove and link', async () => {
  const capture = {};
  const base = 'https://api.cyzora.co.ke/api/v1/direct';
  const client = clientWith('{"name":"shop-9","status":"pending"}', capture);
  const sent = () => [capture.init.method, capture.url.replace(base, ''), capture.init.body && JSON.parse(capture.init.body)];

  const c = await client.createDirectChannel({ name: 'shop-9', label: 'Example Shop', destType: 'paybill', destNumber: '654321', destAccount: 'SHOP9' });
  assert.equal(c.status, 'pending');
  assert.deepEqual(sent(), ['POST', '/channels', { name: 'shop-9', dest_type: 'paybill', dest_number: '654321', dest_account: 'SHOP9', label: 'Example Shop' }]);
  await client.saveDirectChannel({ name: 'shop/9', destType: 'till', destNumber: '123456' });
  assert.deepEqual(sent(), ['PUT', '/channels/shop%2F9', { dest_type: 'till', dest_number: '123456' }]);
  await client.getDirectChannel('shop-9');
  assert.deepEqual(sent(), ['GET', '/channels/shop-9', undefined]);
  await client.listDirectChannels({ q: 'shop', limit: 20, offset: 40 });
  assert.equal(capture.url, `${base}/channels?q=shop&limit=20&offset=40`);
  await client.createDirectChannelLink({ channel: 'shop-9', label: 'Example Shop', returnUrl: 'https://app.example.com/done' });
  assert.deepEqual(sent(), ['POST', '/channel-links', { channel: 'shop-9', label: 'Example Shop', return_url: 'https://app.example.com/done' }]);

  const gone = clientWith('', capture); // the API answers 204 with no body
  assert.equal(await gone.deleteDirectChannel('shop-9'), undefined);
  assert.deepEqual(sent(), ['DELETE', '/channels/shop-9', undefined]);
});

test('direct channels refuse missing details before sending', async () => {
  const capture = {};
  const client = clientWith('{}', capture);
  const bad = [
    () => client.getDirectChannel(''),
    () => client.deleteDirectChannel(''),
    () => client.createDirectChannelLink({}),
    () => client.createDirectChannel({ destType: 'till', destNumber: '123456' }),
    () => client.saveDirectChannel({ destType: 'till', destNumber: '123456' }),
    () => client.saveDirectChannel({ name: 'a', destType: 'bank', destNumber: '123456' }),
    () => client.saveDirectChannel({ name: 'a', destType: 'till' }),
    () => client.saveDirectChannel({ name: 'a', destType: 'paybill', destNumber: '654321' }),
  ];
  for (const f of bad) await assert.rejects(f, CyzoraError);
  assert.equal(capture.url, undefined);
});

test('direct channel report as JSON and CSV', async () => {
  const capture = {};
  const base = 'https://api.cyzora.co.ke/api/v1/direct/reports/channels';
  await clientWith('{"rows":[]}', capture).getDirectChannelReport({ from: '2026-12-01', to: '2026-12-31', q: 'shop', limit: 10, offset: 10 });
  assert.equal(capture.url, `${base}?from=2026-12-01&to=2026-12-31&q=shop&limit=10&offset=10`);
  const csv = await clientWith('Channel,Name\n', capture).exportDirectChannelReport({ from: '2026-12-01' });
  assert.equal(csv, 'Channel,Name\n');
  assert.equal(capture.url, `${base}?from=2026-12-01&format=csv`);
});
