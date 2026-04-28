# GymOrPay

Local-first commitment enforcement with strict default-deny state transitions and mobile-native signed check-ins.

The public repository includes the backend, Android client, tests, and configuration examples. It does not include runtime SQLite state, evidence images, payment keys, pairing tokens, or production deployment secrets.

## Core behavior

- Every day starts as `PENDING`.
- Valid check-in before hard deadline flips day to `SUCCESS`.
- Missing/invalid proof at deadline flips day to `FAIL`.
- Each `FAIL` queues one Bunq penalty transfer, idempotent per day.

## Security posture (mobile)

- No web upload UI.
- Check-ins are accepted only through mobile payloads signed with a device key.
- Backend validates:
  - registered `device_id` + `key_id`
  - challenge nonce and single-use challenge consumption
  - `image_sha256` integrity
  - signature over canonical metadata
  - timestamp drift policy (`MOBILE_MAX_TIMESTAMP_DRIFT_SECONDS`)
  - rate limiting on challenge/submit
  - HTTPS-only transport when `REQUIRE_HTTPS=true`

## API surface

- `POST /api/v1/mobile/device/register`
- `POST /api/v1/mobile/checkin/challenge`
- `POST /api/v1/mobile/checkin/submit` (multipart: `metadata`, `signature`, `image`)
- `GET /api/state/today`
- `GET /api/state/history`
- `GET /healthz`

## Backend setup

1. Create and activate venv:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

2. Install deps:

```bash
python -m pip install -r requirements.txt
```

3. Configure environment:

```bash
cp .env.example .env
```

Set at minimum:
- `MOBILE_PAIRING_TOKEN`
- VLM settings (`VLM_API_KEY`, `VLM_MODEL`, `VLM_API_BASE_URL`)
- Bunq settings if penalties are enabled
- TLS/proxy setup if `REQUIRE_HTTPS=true`

4. Run backend:

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8080 --workers 1
```

Important:
- Keep `--workers 1` for SQLite MVP.
- `SINGLE_PROCESS_ENFORCE=true` prevents accidental multi-process startup.
- Put TLS in front of FastAPI (Caddy/Nginx/Traefik) and forward `X-Forwarded-Proto: https`.

## Android app (`android-app/`)

Native Android client with:
- biometric gate (`BiometricPrompt`) before camera capture
- live camera capture (`CameraX`)
- keystore key signing (`SHA256withECDSA`)
- signed multipart submission

### Configure app build values

Pass Gradle properties when building/running:

- `GYMORPAY_API_BASE_URL` (example: `https://gymorpay.local`)
  - Must be `https://...` (client enforces HTTPS)
- `GYMORPAY_PAIRING_TOKEN` (must match backend `MOBILE_PAIRING_TOKEN`)

Example:

```bash
cd android-app
gradle \
  -PGYMORPAY_API_BASE_URL=https://gymorpay.local \
  -PGYMORPAY_PAIRING_TOKEN=replace_mobile_pairing_token \
  assembleDebug
```

You can also open `android-app` directly in Android Studio and set the same Gradle properties there.

## Bunq notes

- Uses personal API key + RSA request signatures.
- Deterministic daily reference (`GYMORPAY-YYYY-MM-DD`) prevents duplicate penalties.
- Reconciles existing payment by reference before attempting a new one.

## Tests

```bash
source .venv/bin/activate
python -m pytest -q
```

Maintained by [Damyan Deshev](https://github.com/damyan-deshev) - local-first software, deterministic state machines, mobile verification, and practical product systems.
