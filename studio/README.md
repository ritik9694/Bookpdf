# txtExtractor Studio (Bookpdf)

Browser-side Studio interface added in a separate folder. Existing Pyrogram startup and Telegram command handlers remain untouched.

## Run locally
From repository root run: python -m http.server 8080
Open http://localhost:8080/studio/

## Working browser modules
- Batch manifest editor: parse URL/TXT lines, classify video/PDF/other, search/filter/remove.
- Import JSON and export structured JSON / TXT.
- MGConcept AES-CBC payload decoder.
- Provider inventory reflecting existing Bookpdf handlers.

## Integration status
This is a frontend layer, not yet a complete web replacement for Telegram. Existing provider handlers are interactive Pyrogram conversations and are not reusable HTTP services yet. Telegram Bot and Provider panels show this rather than reporting fake successful operations.

Next backend phase must introduce an authenticated API service and refactor provider workflows into reusable service functions while keeping current Telegram commands intact. Never expose BOT_TOKEN, API_HASH, provider passwords, or session files to the browser; keep secrets server-side as environment variables.