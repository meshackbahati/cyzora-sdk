# Changelog

## 1.5.0 (unreleased)

- Direct payments for apps with many merchants: your system can save each merchant's Till or
  Paybill as a channel. `createDirectChannel`, `saveDirectChannel` (add or change),
  `getDirectChannel` and `deleteDirectChannel` in all four clients. The owner first turns on
  "Let my system manage channels" in the dashboard, otherwise changes answer 403
  `api_channels_off`.
- `createDirectChannelLink`: a page where a merchant enters their own number. It works once,
  for 24 hours.
- `getDirectChannelReport` and `exportDirectChannelReport` (CSV): what each channel received.
- `listDirectChannels` takes an optional search, limit and offset, and the answer has `total`.
- The README said channels are added only in the dashboard. That is corrected.
- Nothing existing changed: this release only adds.

## 1.4.0 (2026-12-30)

- Added direct payments in all four clients: an M-Pesa prompt that pays your own approved
  Till or Paybill, never the Cyzora wallet. `createDirectPayment`, `getDirectPayment`,
  `listDirectPayments`, `listDirectChannels`, `getDirectState` and `getDirectInsights`
  (snake_case in Python, PascalCase in Go). Live keys only; there is no sandbox.
- Added the `direct_payment.succeeded` and `direct_payment.failed` webhook event names.
- Nothing existing changed: this release only adds.

## 1.3.0 (2026-12-30)

- API payouts no longer need a saved channel or a setting: name the destination in the
  call. `channelId` keeps working.
- Errors now expose the API's stable error code: `code` in TypeScript and Python,
  `errorCode` in PHP, `Code()` in Go. Codes: https://docs.cyzora.co.ke/#errors
- Payouts and payout webhooks carry `total` (amount + fee). The fee preview also returns
  `collection_fee`, `withdrawal_fee` and `total`. Failed payouts carry `failure_code`, and
  the `payout.failed` webhook carries `code`.

## Unreleased (docs)

- Documented the first withdrawal check (a new account's payouts are held about 24 hours,
  `status: requested` with `hold_until`, sent automatically) and the withdrawal limits
  (personal KES 50,000/day and 300,000/month, business KES 250,000/day; 403 above them).
  No code change: payouts are returned as plain objects, so `hold_until` is already there.

## 1.2.0 (2026-11-27)

- Charge and checkout `metadata` values are now sent as strings. The API only accepts
  string values and refused the whole request (HTTP 400) for numbers, booleans or
  objects. Nulls are dropped, objects and arrays become JSON, and more than 20 keys is
  refused before the request is sent.
- The charge `description` option is deprecated and no longer sent, because the API
  does not store a description on STK charges. Existing code that passes it keeps
  working. Hosted checkout still sends `description`.
- **Go (breaking fix):** `ListPayouts` now returns `[]map[string]interface{}`. The API
  answers with a JSON array, so the previous map return type failed on every call.
- Added `listCharges` (`GET /charges`) with `status`, `from_date`, `to_date` and `mode`
  filters in all four clients.
- Added wallet moves: `previewWalletMove`, `moveToPayouts` and `listWalletTransfers`
  (Collections to Payouts), plus `listSubsidiaries`, `previewSubsidiaryTransfer`,
  `createSubsidiaryTransfer` and `listSubsidiaryTransfers` for parent businesses. They
  take exact cents and idempotency keys, and test keys are refused by the API.
- Added read-only `listPayoutBatches` and `getPayoutBatch`. Batches are still created
  in the dashboard.
- Added `RequestInto` in Go, an escape hatch that decodes into any value so endpoints
  returning arrays work.
- Fixed README examples that read `listPayouts().data[0]`; the response is a plain
  array. The docs now note that the API does not filter the payout list yet.
- PHP `request()` is now `protected` so tests can capture payloads; public behaviour is
  unchanged. Added tests for all of the above in every language.
- Direct (non-SDK) API integrations are unaffected: this release changes only what the
  SDKs send, matching what the API already expects.

## 1.1.0

- Aligned all four clients with the local API documentation: added payout listing,
  charge CSV export, public statement verification, hosted checkout in Go, and payout
  channels and fee preview in Go.
- Corrected the fee preview query to use `destination` and `wallet`, and added wallet
  and webhook secret fallbacks to `CYZORA_PAYOUT_WALLET`, `CYZORA_API_BASE` and
  `CYZORA_WEBHOOK_SECRET`.
- Changed charge and checkout amounts to round odd cents up to the next shilling, and
  added validation that rejects fractional payout amounts and incomplete destinations.
- Added the `webhook.test` event, optional `X-Cyzora-Event` consistency checking, and
  raw-byte signature verification in TypeScript. Retries now also cover a 409 returned
  for a request with an idempotency key.
- Updated the README and examples to reflect flat webhook payloads, test-mode phones and
  the complete API surface. The local API PDF remains untracked.
