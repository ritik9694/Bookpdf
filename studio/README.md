# Bookpdf · txtExtractor Studio

## Start

Set the environment variables and run `python run_services.py`. The Studio opens at `/studio/`; the existing Pyrogram bot starts alongside it.

Required server variables:
- `BOT_TOKEN`, `API_ID`, `API_HASH`, `AUTH_USERS`
- `STUDIO_ADMIN_TOKEN` — long random value for Studio admin actions

Optional:
- `PROVIDER_STORE=/data/providers.json` — persistent provider registry path
- `CHANDRA_APP_AUTH` — Chandra app integration value; required only for Chandra Institute

Mount a persistent volume at `/data` and set `PROVIDER_STORE=/data/providers.json` on Railway/Render if institute registry entries must survive instance replacement.

## Provider adapters

The Studio now has a unified web login → batch listing → extraction workbench. It ports the provider API flows present in the upstream `NtrRaz/txtExtractor` handlers:

- AppX/ClassX family: E1 Coaching, Vidya Bihar, Ocean Gurukul, Winners Institute, RG Vikramjeet
- TeachX/AppX RWA: Rojgar with Ankit, The Last Exam, The Mission Institute
- Samyak IAS
- Physics Wallah and Khan GS (PenPencil access-token flow)
- CareerWill
- Classplus
- Exampur
- MGConcept (separate adapter with its own cipher format)
- Chandra Institute (requires `CHANDRA_APP_AUTH`)

These adapters return video/PDF/link manifests; they do not download course media. AppX/ClassX encrypted links are decrypted server-side. Sessions are held in process memory for up to 30 minutes of inactivity and cleared on logout or process restart. Passwords and tokens are not written to the provider registry.

**Verification note:** CI validates Python compilation, JavaScript syntax, registry structure and API tests. Each provider still needs a real account smoke test because provider APIs, account permissions, and response formats can change. PW/Khan and Classplus require a current access token in the Studio form. Chandra requires `CHANDRA_APP_AUTH` on the server.

The original hosted Studio's additional platform templates (for example VideoCrypt, Study LAB, SelectionWay, Vidyagram, Graphy, TrainerCentral and Moodle) are not implemented by the public `NtrRaz/txtExtractor` provider handlers. They need their exact provider endpoints/auth flows or their adapter source before they can be ported reliably; they are not marked as working adapters here.

## Admin and security

Admin requests use `Authorization: Bearer <STUDIO_ADMIN_TOKEN>`. The browser asks for this token when adding/removing an institute and does not persist it. Never commit populated `.env` files or Telegram session files. Rotate any credentials previously committed to Git history. Run the Studio behind HTTPS.

## Routes

- `GET /api/health`
- `GET /api/providers`
- `POST /api/providers` (admin)
- `DELETE /api/providers/{slug}` (admin)
- `POST /api/adapters/{slug}/login`
- `POST /api/adapters/{slug}/batches`
- `POST /api/adapters/{slug}/extract`
- `POST /api/adapters/{slug}/logout`
- `POST /api/adapters/mgconcept/login|batches|extract|logout`
- `POST /api/decode/mgconcept`
- `POST /api/telegram/check|publish`
- `GET /api/telegram/jobs/{job_id}`

## Local development

```bash
pip install -r requirements.txt
export BOT_TOKEN=...
export API_ID=...
export API_HASH=...
export AUTH_USERS=...
export STUDIO_ADMIN_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
python run_services.py
```
