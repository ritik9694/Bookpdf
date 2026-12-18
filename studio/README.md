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
- Vidyagram (dedicated mobile/email + password or runtime token login; active catalog, course-folder traversal and e-books)

These adapters return video/PDF/link manifests; they do not download course media. AppX/ClassX encrypted links are decrypted server-side. Sessions are held in process memory for up to 30 minutes of inactivity and cleared on logout or process restart. Passwords and tokens are not written to the provider registry.

**Verification note:** CI validates Python compilation, JavaScript syntax, registry structure and API tests. Each provider still needs a real account smoke test because provider APIs, account permissions, and response formats can change. PW/Khan and Classplus require a current access token in the Studio form. Chandra requires `CHANDRA_APP_AUTH` on the server.

The hosted reference bundle also contains VideoCrypt, Study LAB, Graphy, TrainerCentral and Utkarsh profiles. These remain configuration-only and hidden from the web login selector until their provider-specific auth and nested content resolvers are implemented and tested. SelectionWay now has a dedicated adapter. KGS and Moodle now have dedicated adapters described below. Vidyagram is now separately registered using the endpoint map shown in the hosted Studio: `/api/users/login`, `/api/users/mobile-login`, `/api/courses/active`, `/api/course-folders/{id}` and `/api/ebooks/all`. The Vidyagram adapter is covered by a mocked API test, but a real account smoke test is still required to confirm the upstream request body and signed media response schema.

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


### Universal AppX / TeachX / ClassX
The AppX workbench supports either `ID*Password` in one field, separate ID + password, or a runtime access token. Opaque tokens may use the optional AppX User ID field. The multi-token checker accepts TXT lines or JSON token arrays, checks up to four tokens concurrently, and lets the user select a validated token for the normal login flow; token values remain in browser/server memory only and are not written to the registry.

The adapter tries both `/post/userLogin` and `/post/login`, merges batch catalogs from `/get/mycoursev2` and `/get/mycourse` across folder modes, then traverses subjects, topics and concepts. Older hosts without the concepts endpoint fall back to the legacy concept IDs (1; Mission uses 4; the generic host probes 1 and 4). Folder modes 0, 1 and default are probed and deduplicated. Resource fields support the common AppX video/PDF aliases, and URL decoding accepts fixed-IV and IV-prefixed AES-CBC payloads, including URL-safe Base64. Host-specific API differences still require a live smoke test; a successful mock test is not proof that every institute host is compatible.

Select **Universal AppX / TeachX / ClassX**, enter the institute HTTPS API origin, then sign in with ID/password or a bearer token. The adapter uses AppX headers, tries `/post/userLogin` and `/post/login`, lists batches from `/get/mycoursev2` or `/get/mycourse`, traverses subjects/topics, and applies the AppX AES-128-CBC URL decoder. Host-specific folder-wise payloads may still require a custom mapping. The upstream directory's claimed institute counts are not independently verified here; live compatibility must be smoke-tested per institute.


### KGS and Moodle dedicated adapters

- **KGS** uses the public CMS catalog endpoint and course/video detail resolvers. The catalog and manifest paths are covered by mocked API tests; a real catalog response and signed-media smoke test is still needed.
- **Moodle** accepts a Moodle HTTPS portal URL plus either username/password (exchanged at `/login/token.php` using the `moodle_mobile_app` service) or an existing Web Service token. It lists enrolled courses through `core_enrol_get_users_courses`, traverses sections/modules with `core_course_get_contents`, and appends the token to Moodle `pluginfile.php` URLs.
- The provider workbench selector only exposes profiles marked `web_api_ready`; configuration-only templates remain visible in the provider registry but cannot be mistaken for completed adapters.


### SelectionWay adapter

SelectionWay supports a phone/email + PIN login or a user-supplied JWT. It reads purchased `LiveCourse` entries from `/my-purchases`, then requests the selected `/livecourse/{slug}` profile and `/livecourse-content/{slug}` tree. Direct HLS/video and PDF URLs found in nested folder metadata are deduplicated into the manifest. The adapter uses the two public Opsolve API origins from the reference flow and does not copy any embedded browser credentials. Mocked tests cover PIN payload construction, JWT header setup, purchased-batch filtering and nested URL extraction. A real account smoke test is still required; batches whose media links are delivered only by deeper folder endpoints may need another resolver.


### VideoCrypt / Study LAB adapter

Both profiles use the VideoCrypt API family with app IDs selected internally (166 for the generic VideoCrypt profile, 655 for Study LAB). The account owner supplies their own JWT and User ID; credentials remain in the in-memory session. The adapter probes the documented course catalog, master-data and folder-list endpoints, recursively collects direct HLS/MP4/PDF URLs, and does not download media. Some provider responses may be AES-encrypted. No app-private cipher key is embedded; a live account smoke test and encrypted-response schema verification are still required.


### Graphy / Spayee, TrainerCentral and Utkarsh

- **Graphy / Spayee** accepts an HTTPS tenant portal plus learner email/password, an existing session cookie/JWT, or a tenant-supplied `MID|API key`. It probes the learner course catalog and nested course-items endpoints. Graphy tenant deployments vary; a live account smoke test may require endpoint/body adjustments.
- **Zoho TrainerCentral** accepts an HTTPS portal URL plus email/password or an existing session cookie/JWT. It derives the ZAID from the portal path, attempts the IAM lookup/password flow, lists viewer courses and traverses attend-course metadata. Tenant-specific CSRF and CDN URL generation fields may still need verification.
- **Utkarsh / E-Utkarsh** uses a CSRF/session login and encrypted course catalog parser. Configure `UTK_AES_KEY` and `UTK_AES_IV` as server environment variables using the provider-authorized values; the reference bundle's embedded cipher material is intentionally not copied. No decryption will occur until these are configured.

All three are implemented as dedicated adapters and appear in the live selector. CI/mock tests validate parsing and request flow only; do not treat that as proof of successful live login or playable links. Chandra remains on its existing dedicated adapter and still requires `CHANDRA_APP_AUTH`.
