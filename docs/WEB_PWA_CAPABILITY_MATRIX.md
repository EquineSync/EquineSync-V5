# Web and PWA capability matrix (FF-39-R011)

Source: `main` at `229570d1`, 25 October 2026. Replaces the open-ended PWA
scope hold with what the web build actually does. A capability is listed as
supported only when the source provides it. Nothing here is inferred from
the native shells or from mobile web support.

## Source map

| Piece | Path | What it is |
| --- | --- | --- |
| Web manifest | `frontend/public/manifest.json`, linked from `frontend/public/index.html` | Name, icons (192/512, maskable), `display: standalone`, theme and background colour, `start_url: "."` |
| Service worker | None. No registration anywhere in `frontend/src` (pinned by `backend/tests/test_web_pwa_capability_matrix.py`) | |
| Device write queue | `frontend/src/lib/writeQueue.js` (localStorage journal) | Queued field writes while a page is open |
| Connection state | `frontend/src/components/ConnectionBanner.jsx` | Offline notice on every page inside the main app shell (`AppShell`). Signed-in pages outside it (agreeing to the terms, the Google Calendar return, the admin portal) do not show it yet |
| Native shells | Capacitor projects; `backend/core/rf16_pwa_native_app_store_readiness.py` | Separate release evidence (FF-39-R010, FF-48) |

## Capabilities by target

| Capability | Desktop browsers | Android Chrome | iOS Safari | Basis |
| --- | --- | --- | --- | --- |
| Use in the browser | Supported | Supported | Supported | Web build |
| Add to home screen / install | Not verified | Not verified | Not verified | Manifest present (`display: standalone`); no install evidence on any device |
| Open or reload while offline | Not supported | Not supported | Not supported | No service worker, so no cached app shell |
| Enter queued field work while offline in an already-open page | Supported | Supported | Supported | `writeQueue.js`; sends on reconnect while the page stays open |
| Background sync after the page closes | Not supported | Not supported | Not supported | No service worker; queued work is sent the next time the app is open for the same person and barn |
| Web push | Not supported | Not supported | Not supported | Push is native only (FCM in the Capacitor shells) |
| Connection state shown | Supported in the app shell | Supported in the app shell | Supported in the app shell | `ConnectionBanner` reads `navigator.onLine` and the queue count, and names the work that waits (task completions, daily checks, incident reports). Anything else pressed offline is said to be not sent, or not confirmed when the connection dropped while it was out (`lib/saveOutcome.js`, FF-39-R004). The "reloading needs a connection" sentence is web only; native shells load the bundled app from the device |

Platform versions are not bound. No device run is recorded for any row.
"Supported" rests on the source, and "Not verified" means no device
evidence exists either way.

## First missing bounded capability

The next bounded web capability would be a service worker that caches the
app shell, so a signed-in page can reload while offline. It needs its own
cache-scope decision (no private API responses cached, account switch
clears the cache) before any implementation, and it does not add background
sync. Until then the banner tells a web user that reloading or opening a new
page needs a connection.
