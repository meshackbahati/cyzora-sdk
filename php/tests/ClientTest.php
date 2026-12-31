<?php
declare(strict_types=1);

use Cyzora\Client;
use Cyzora\CyzoraException;

require __DIR__ . '/../src/Client.php';

function check(bool $condition, string $message): void
{
    if (!$condition) {
        throw new RuntimeException($message);
    }
}

check(Client::toCents(2500.4) === 250100, 'charges must round odd cents up');
check(Client::toPayoutCents(1500) === 150000, 'whole payout shillings');
check(Client::normalizePhone('0712345678') === '254712345678', 'phone normalization');
check(in_array('webhook.test', Client::WEBHOOK_EVENTS, true), 'webhook.test is a known event');

try {
    Client::toPayoutCents(1500.5);
    throw new RuntimeException('fractional payout should be refused');
} catch (CyzoraException $e) {
    check(strpos($e->getMessage(), 'whole shillings') !== false, 'payout error message');
}

putenv('CYZORA_API_BASE=https://example.test/api/v1/');
putenv('CYZORA_WEBHOOK_SECRET=whsec_a, whsec_b');
$client = new Client('sk_live_x');
$base = (new ReflectionProperty(Client::class, 'baseUrl'));
$base->setAccessible(true);
$secrets = (new ReflectionProperty(Client::class, 'webhookSecrets'));
$secrets->setAccessible(true);
check($base->getValue($client) === 'https://example.test/api/v1', 'base URL from environment');
check($secrets->getValue($client) === ['whsec_a', 'whsec_b'], 'webhook secrets from environment');

$raw = "\xff\xfe{\"event\":\"charge.succeeded\"}";
check($client->verifyWebhookSignature($raw, hash_hmac('sha256', $raw, 'whsec_b')), 'signature covers raw bytes');

$jsonRaw = '{"event":"charge.succeeded","note":"café"}';
$sig = hash_hmac('sha256', $jsonRaw, 'whsec_b');
check($client->constructWebhookEvent($jsonRaw, $sig, 'charge.succeeded')['event'] === 'charge.succeeded', 'event header matches');
try {
    $client->constructWebhookEvent($jsonRaw, $sig, 'payout.paid');
    throw new RuntimeException('mismatched event header should be refused');
} catch (CyzoraException $e) {
    check($e->status === 400, 'event mismatch status');
}

try {
    $client->createCharge(250, 'not-a-phone');
    throw new RuntimeException('invalid phone should be refused');
} catch (CyzoraException $e) {
    check(strpos($e->getMessage(), 'M-Pesa') !== false, 'phone error message');
}

try {
    $client->createPayout(29, ['phone' => '0712345678']);
    throw new RuntimeException('payout below minimum should be refused');
} catch (CyzoraException $e) {
    check(strpos($e->getMessage(), 'KES 30') !== false, 'minimum error message');
}

try {
    $client->createPayout(1500, ['destinationType' => 'paybill', 'shortCode' => '100000']);
    throw new RuntimeException('paybill without account reference should be refused');
} catch (CyzoraException $e) {
    check(strpos($e->getMessage(), 'accountRef') !== false, 'destination error message');
}

// Capture requests instead of sending them.
class CapturingClient extends Client
{
    /** @var array<int,array<string,mixed>> */
    public array $calls = [];

    protected function request(string $path, string $method = 'GET', ?array $body = null, ?string $idempotencyKey = null, ?array $query = null, bool $auth = true, bool $raw = false)
    {
        $this->calls[] = compact('path', 'method', 'body', 'idempotencyKey', 'query');
        return $raw ? '' : [];
    }
}

$cap = new CapturingClient('sk_live_x');
$cap->createCharge(100, '0712345678', [
    'description' => 'ignored',
    'metadata' => ['order_id' => 1001, 'paid' => false, 'skip' => null, 'cart' => ['a' => 1]],
]);
$last = end($cap->calls);
check(!isset($last['body']['description']), 'charge description is not sent');
check($last['body']['metadata'] === ['order_id' => '1001', 'paid' => 'false', 'cart' => '{"a":1}'], 'metadata values become strings');

try {
    $cap->createCharge(100, '0712345678', ['metadata' => array_fill_keys(array_map(fn($i) => "k$i", range(0, 20)), 1)]);
    throw new RuntimeException('more than 20 metadata keys should be refused');
} catch (CyzoraException $e) {
    check(strpos($e->getMessage(), '20 keys') !== false, 'metadata cap message');
}

$cap->listCharges(['status' => 'succeeded', 'fromDate' => '2026-10-01', 'toDate' => '2026-10-31', 'mode' => 'all']);
$last = end($cap->calls);
check($last['path'] === '/charges' && $last['query'] === ['status' => 'succeeded', 'from_date' => '2026-10-01', 'to_date' => '2026-10-31', 'mode' => 'all'], 'listCharges query names');

$cap->previewWalletMove(1500.5);
check(end($cap->calls)['query'] === ['amount' => 150050], 'wallet move preview exact cents');

$cap->moveToPayouts(2000, ['idempotencyKey' => 'MV-1']);
$last = end($cap->calls);
check($last['path'] === '/wallets/move' && $last['body'] === ['amount' => 200000] && $last['idempotencyKey'] === 'MV-1', 'wallet move payload');

$cap->createSubsidiaryTransfer('sub_1', 500, ['fromWallet' => 'payouts', 'idempotencyKey' => 'ST-1']);
check(end($cap->calls)['body'] === ['subsidiary_id' => 'sub_1', 'amount' => 50000, 'from_wallet' => 'payouts'], 'subsidiary transfer payload');

$cap->getPayoutBatch('b 1');
check(end($cap->calls)['path'] === '/payouts/batches/b%201', 'batch id is encoded');

foreach ([fn() => $cap->moveToPayouts(0), fn() => $cap->createSubsidiaryTransfer('', 500)] as $bad) {
    try {
        $bad();
        throw new RuntimeException('invalid wallet move should be refused');
    } catch (CyzoraException $e) {
        // expected
    }
}

$cap->createDirectPayment(1500, '0712345678', [
    'channel' => 'shop-2', 'accountRef' => str_repeat('x', 70), 'description' => str_repeat('y', 150), 'idempotencyKey' => 'INV-1',
]);
$last = end($cap->calls);
check($last['path'] === '/direct/payments' && $last['method'] === 'POST' && $last['idempotencyKey'] === 'INV-1', 'direct payment request');
check($last['body'] === [
    'amount' => 150000, 'phone' => '254712345678', 'channel' => 'shop-2',
    'account_ref' => str_repeat('x', 64), 'description' => str_repeat('y', 140),
], 'direct payment payload');
$cap->createDirectPayment(null, '0712345678', ['amountCents' => 20000]);
check(end($cap->calls)['body'] === ['amount' => 20000, 'phone' => '254712345678'], 'direct payment exact cents');

$sent = count($cap->calls);
foreach ([[1500.5, []], [0, []], [-5, []], [NAN, []], [1, ['amountCents' => 150]]] as [$kes, $opts]) {
    try {
        $cap->createDirectPayment($kes, '0712345678', $opts);
    } catch (CyzoraException $e) {
        continue;
    }
    throw new RuntimeException('bad direct payment amount should be refused');
}
$refused = false;
try {
    $cap->createDirectPayment(100, '12345');
} catch (CyzoraException $e) {
    $refused = true;
}
check($refused && count($cap->calls) === $sent, 'bad direct payments are never sent');

$cap->listDirectPayments(['status' => 'failed', 'q' => 'INV 1', 'channel' => 'main', 'from' => '2026-12-30T00:00:00Z', 'limit' => 10]);
$last = end($cap->calls);
check($last['path'] === '/direct/payments' && $last['query'] === [
    'status' => 'failed', 'q' => 'INV 1', 'channel' => 'main', 'from' => '2026-12-30T00:00:00Z', 'before' => null, 'limit' => 10,
], 'direct payment filters');
$cap->getDirectPayment('tzp_a/b');
check(end($cap->calls)['path'] === '/direct/payments/tzp_a%2Fb', 'direct payment id is encoded');
$cap->listDirectChannels();
check(end($cap->calls)['path'] === '/direct/channels', 'direct channels path');
$cap->getDirectState();
check(end($cap->calls)['path'] === '/direct', 'direct state path');
$cap->getDirectInsights(7);
$last = end($cap->calls);
check($last['path'] === '/direct/insights' && $last['query'] === ['days' => 7], 'direct insights query');
$cap->createDirectChannel('shop-9', 'paybill', '654321', ['destAccount' => 'SHOP9', 'label' => 'Example Shop']);
$last = end($cap->calls);
check($last['method'] === 'POST' && $last['path'] === '/direct/channels' && $last['body'] === [
    'name' => 'shop-9', 'dest_type' => 'paybill', 'dest_number' => '654321', 'dest_account' => 'SHOP9', 'label' => 'Example Shop',
], 'create direct channel');
$cap->saveDirectChannel('shop/9', 'till', '123456');
$last = end($cap->calls);
check($last['method'] === 'PUT' && $last['path'] === '/direct/channels/shop%2F9' && $last['body'] === ['dest_type' => 'till', 'dest_number' => '123456'], 'save direct channel');
$cap->getDirectChannel('shop-9');
check(end($cap->calls)['path'] === '/direct/channels/shop-9', 'get direct channel');
$cap->deleteDirectChannel('shop-9');
$last = end($cap->calls);
check($last['method'] === 'DELETE' && $last['path'] === '/direct/channels/shop-9' && $last['body'] === null, 'delete direct channel');
$cap->listDirectChannels(['q' => 'shop', 'limit' => 20, 'offset' => 40]);
check(end($cap->calls)['query'] === ['q' => 'shop', 'limit' => 20, 'offset' => 40], 'direct channel filters');
$cap->createDirectChannelLink('shop-9', ['label' => 'Example Shop', 'returnUrl' => 'https://app.example.com/done']);
$last = end($cap->calls);
check($last['path'] === '/direct/channel-links' && $last['body'] === ['channel' => 'shop-9', 'label' => 'Example Shop', 'return_url' => 'https://app.example.com/done'], 'direct channel link');
$cap->getDirectChannelReport(['from' => '2026-12-01', 'to' => '2026-12-31', 'q' => 'shop', 'limit' => 10, 'offset' => 10]);
$last = end($cap->calls);
check($last['path'] === '/direct/reports/channels' && $last['query'] === ['from' => '2026-12-01', 'to' => '2026-12-31', 'q' => 'shop', 'limit' => 10, 'offset' => 10], 'direct channel report');
check($cap->exportDirectChannelReport(['from' => '2026-12-01']) === '' && end($cap->calls)['query']['format'] === 'csv', 'direct channel CSV');

$sent = count($cap->calls);
foreach ([
    fn() => $cap->getDirectChannel(''),
    fn() => $cap->deleteDirectChannel(''),
    fn() => $cap->createDirectChannelLink(''),
    fn() => $cap->createDirectChannel('', 'till', '123456'),
    fn() => $cap->saveDirectChannel('', 'till', '123456'),
    fn() => $cap->saveDirectChannel('a', 'bank', '123456'),
    fn() => $cap->saveDirectChannel('a', 'till', ''),
    fn() => $cap->saveDirectChannel('a', 'paybill', '654321'),
] as $i => $bad) {
    try {
        $bad();
    } catch (CyzoraException $e) {
        continue;
    }
    throw new RuntimeException("bad direct channel call $i should be refused");
}
check(count($cap->calls) === $sent, 'bad direct channel calls are never sent');

check(!array_diff(['direct_payment.succeeded', 'direct_payment.failed'], Client::WEBHOOK_EVENTS), 'direct payment events are known');

check((new CyzoraException('x', 400, ['code' => 'amount_too_small']))->errorCode === 'amount_too_small', 'error code');
check((new CyzoraException('x'))->errorCode === null, 'no error code');

echo "PHP SDK tests passed\n";
