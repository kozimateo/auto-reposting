# Cloud reposts · experimental

One private app per creator. Never share an admin token or a database between creators.
The cloud worker runs on your host and uses [Browserbase contexts](https://docs.browserbase.com/features/contexts)
for sign-in. These are sensitive sessions. The provider can access browser data.
Recording, session logs and automatic CAPTCHA solving are requested off. Check the provider
settings before connecting. Only run with platform authorization and the creator's permission.
Browser controls may change or be unavailable. A live test is still required.

## Operator setup

1. Deploy Dockerfile.cloud from this repo on a trusted always-on Linux container host.
   Use one replica, one process, a persistent volume at /app/data writable by UID 10001,
   an HTTPS reverse proxy and private admin access. Start with a new database.
   Do not run the local native worker alongside this one. Stop old workers first.
2. Set PUBLIC_BASE_URL to the HTTPS origin without a trailing slash and ALLOWED_HOSTS to
   the exact hostname. Set ADMIN_TOKEN to a random secret of at least 32 characters.
   Supply AUTOREPOST_SECRET_KEY as a stable Fernet key. Generate it in a trusted environment
   with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
   Use the host secret manager. Never commit secrets.
3. Set BROWSERBASE_API_KEY and BROWSERBASE_PROJECT_ID for a project supporting
   persistent contexts, Live View and keep-alive sessions. Set WEBHOOK_SECRET for signed
   campaign submissions. The image starts with CLOUD_REPOST=1 and runs python run.py.
   The host and browser provider may charge for use. No provider is provisioned by this repo.
4. Verify /healthz, log in, review campaign rules, caps, threshold and consent.
   Connect each platform under Automatic native reposts. Allow the popup. Sign in directly
   on the official platform inside the hosted browser. Return to the app and choose
   Fully automatic or Require approval within nine minutes. The separate OAuth connection is for analytics.
5. Submit a new approved test clip with consent, a direct original post URL and enough
   score to qualify. Check the scheduled time and verify the original on the selected
   account. This test can cause a real public repost. Only run it when explicitly authorized.

## Operations

Only clips submitted after enabling a platform can be processed. Reconnecting excludes the
old queue. Automatic selection is campaign-wide. Disable autopilot to pause both platforms.
Cloud mode suppresses reminder prompts. Avoid manual reposts while the worker is running.
The worker checks due picks every 30 seconds. Login expiry or an ambiguous action pauses
the affected account. Check the original before marking a review item as done or skipping it.
A disconnect waits for an in-flight action, then stops the session and requests context deletion.
If deletion fails, retry and check the provider dashboard. Revoke the session at the platform
if necessary. No fallback uploads are supported.

## Repost approval

Choose separately for TikTok and Instagram in Cloud reposts. Existing active sessions
keep automatic mode. Switching to approval clears previous decisions. Review the
original and select Approve repost. Revoke before dispatch to put it back on hold.
Switching to automatic releases eligible waiting picks. Both modes require campaign
approval, consent and eligibility. This switch applies to the hosted worker only.
