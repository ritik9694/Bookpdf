# Bookpdf · txtExtractor Studio

## Start the combined app

Set the environment variables below, then run:

```bash
python run_services.py
```

The Studio opens at `/studio/`; the existing Pyrogram bot starts alongside it.

Required secrets (never commit them):
- `BOT_TOKEN`
- `API_ID`
- `API_HASH`
- `AUTH_USERS`
- `STUDIO_ADMIN_TOKEN` (long random value; required for Add/Remove Institute)

Optional persistence:
- `PROVIDER_STORE=/data/providers.json`

Mount a persistent volume at `/data` and set `PROVIDER_STORE=/data/providers.json` on Railway/Render. Without a persistent volume, newly added provider entries may be lost when the service is rebuilt or its filesystem is reset.

## Provider Adapters / Add Institute

The registry supports AppX, Classplus, ClassX, Custom REST and Manual configurations. The API validates and stores non-secret metadata only. It deliberately does not store passwords, bearer tokens, API keys or Telegram session files.

Saving an institute creates a registry entry with `configuration_only` status. To make extraction work, implement and register its provider-specific adapter for login, batch listing, subjects/topics and video/PDF URL extraction. Existing Pyrogram handlers remain unchanged and working; the Studio does not pretend that a registry entry is already an extractor.

Admin requests use `Authorization: Bearer <STUDIO_ADMIN_TOKEN>`. The browser asks for this token when adding/removing an institute and does not persist it.

## Routes

- `GET /api/health`
- `GET /api/providers`
- `POST /api/providers` (admin)
- `DELETE /api/providers/{slug}` (admin)
- `POST /api/decode/mgconcept`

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
