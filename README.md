# Universal Download Link Resolver

A lightweight Windows 11 desktop app for share links and direct file links from eleven file hosts. Paste a link and the app detects the host, uses that host's official API or documented method where one exists, follows redirects, and checks what the server really returns: an actual file, an HTML web page, or another response. It shows the filename, file size, host, download status and final URL. It can copy the URL, open it in your default browser, or hand a verified file to Free Download Manager (FDM) or another supported download manager.

New users: read the [User guide](docs/USER_GUIDE.md) for installation, first-time setup, download-manager setup, adding and managing links, troubleshooting, known limitations, and privacy and security.

## Download

The current GitHub pre-release is [Universal Download Link Resolver v2.2.0-pre.3](https://github.com/Dabinthemansion/universal-download-link-resolver/releases/tag/v2.2.0-pre.3), published as a pre-release on December 26, 2026 (release id `498869669`, `2026-12-26T21:18:32Z`).

- **Tag and commit:** annotated tag `v2.2.0-pre.3` (tag object `128fa3ccca89f40cdce1e4aad93c5ba88eb37061`) points to commit `bc9a58ed68188ccba5704aa0d5dd956966a2e240` (`bc9a58e`) on branch `pre-release/v2.2.0`. Only the tag was pushed to GitHub; the remote branches stay at `cde793c2`, and the `v2.2.0-pre.1` and `v2.2.0-pre.2` tags and releases are unchanged.
- **Release assets:**

| Asset | Size | SHA-256 |
| --- | --- | --- |
| `Universal.Download.Link.Resolver.exe` (label `Universal Download Link Resolver.exe`) | 20,708,895 bytes (19.7 MiB) | `fade91706142ff53a9998903141dad4333593136b38c9a79ea60bf0921da323d` |
| `universal-download-link-resolver-2.2.0-pre.3-source.zip` | 10,575,284 bytes (10.1 MiB) | `00ee6edbd7eec519ee20212e10c21102177e6f3733b5a3f510aa5d9854134743` |
| `SHA256SUMS.txt` | 225 bytes | `cc7747b2dffdc6307311de7bc06dff361365927df42b02eea5bf535b87639af4` |

GitHub replaces spaces in asset names with dots, so the executable downloads as `Universal.Download.Link.Resolver.exe`. `SHA256SUMS.txt` lists the spaced name `Universal Download Link Resolver.exe`. Rename the downloaded executable before you run `sha256sum -c SHA256SUMS.txt`, or compare the hashes directly. This is a pre-release, not a stable release. The executable is unsigned. GitHub has no stable `v2.2.0` release.

Version 2.2.0 adds a **Smart Download Queue**, a **Batch Link Inspector**, **Download Tools** and the **Graphite & Ember** interface. The queue queues many links, resolves them in the background, uses a different download manager for each item when requested, schedules sequential or parallel downloads with priority and per-host limits, tracks live progress and speed, pauses/resumes where the manager allows it, retries temporary failures with a limit, re-resolves expired links, and keeps queue state, history and notifications across app restarts. It includes search and status filters, drag-and-drop ordering and per-event notification preferences. The **Batch Link Inspector** validates many pasted links, groups them by provider, finds duplicates, shows unavailable and unsupported links, can read available metadata one link at a time, and adds chosen ready links to the queue. **Download Tools** adds duplicate checks with saved file hashes, aria2c bandwidth limits, local download collections with JSON export/import, and passive host health from queue resolutions. Optional **clipboard monitoring** (off by default in **Settings**) shows a notice when you copy a supported link and lets you resolve or ignore it; nothing downloads without your click.

The redesigned window uses a fixed navigation rail with eleven pages: **Overview**, **Link Resolver**, **Batch Inspector**, **Download Queue**, **Download Tools**, **Speed Benchmark**, **Analytics**, **Download Managers**, **Supported Hosts**, **History** and **Settings**. The default **Classic** look composes each page as an open editorial sheet rather than a grid of cards: full-width flat sections, typography-led headings, slim status rules and hairline ledgers, with raised surfaces kept for inputs, terminals, menus and the appearance tiles. Four liquid-glass looks — **Liquid Ember** (warm light, floating glass sidebar), **Aurora Deck** (dark, slim icon rail), **Tide Glass** (pearl light, floating top dock) and **Prism Command** (dark bento cards, cobalt and violet rims) — restyle the shell, cards and controls; pick them from the header **Look** menu or **Settings > Appearance**. The **Overview** dashboard summarizes live queue telemetry, active downloads, recent files, manager detection and provider availability from real local data. Warm-paper light and graphite dark themes, four accent colours (Ember, Tide, Cobalt and Moss), Bahnschrift/Segoe UI/Consolas typography and the Relay mark give every page one consistent identity. Existing resolver, queue, benchmark, provider and handoff workflows are kept.

Version 2.1.0 added the local speed benchmark. It compares real download managers against one locally generated test file, with a live speed graph, comparison matrix, detailed results, saved history, CSV export and URL handoff.

Version 2.2.0 is the successor to **VikingFile Download Resolver**, 2.0.0 and 2.1.0. All VikingFile features, including consent-based browser sign-in, verification-page help, signed-URL expiry notes and the FDM handoff, are kept, and the resolver and benchmark features are unchanged.

All five manager integrations are included. FDM handoff, aria2c, JDownloader 2 (FolderWatch and LinkGrabber) and Motrix were also checked live against the local benchmark server on Windows 11; see [Verification notes and limits](#verification-notes-and-limits).

![Overview dashboard in the light theme](docs/overview.png)

*The Overview dashboard: live transfer telemetry, active queue items, recent files, manager detection and provider availability from real local data.*

![Link Resolver after resolving a file](docs/screenshot.png)

*The Link Resolver page after resolving a local demo file through two redirects: host detection, slim status rule, extension marker, open result sheet, terminal-style Final URL, queue manager (Auto recommended), priority and destination selectors, and Open in browser / Copy URL / Open in FDM / Add to queue actions.*

![Speed Benchmark after an aria2c benchmark](docs/benchmark.png)

*The Speed Benchmark page after a live aria2c benchmark with two repeats: comparison matrix with average-speed bars, fastest note, and session readout.*

![Speed Benchmark in progress with live speed graph](docs/benchmark-live.png)

*A benchmark in progress: live speed and progress graphs, comparison matrix and running state.*

![Download Queue in the light theme](docs/queue-light.png)

*The Download Queue page in the light theme during a live aria2c download: open progress ledger, per-row status rail, manager and priority selectors, speed, ETA, and Pause / Cancel / Remove actions.*

![Download Queue in the dark theme](docs/queue-dark.png)

*The Download Queue page in the graphite dark theme, reached from the global theme toggle.*

![Overview dashboard in the dark theme](docs/overview-dark.png)

*The Overview dashboard in the graphite dark theme with the Ember accent.*

*All screenshots in this section show the v2.2.0-pre.2 interface.*

## Supported hosts

Auto-detection runs in this priority order:

| # | Provider | Link forms | Method and credential |
| --- | --- | --- | --- |
| 1 | **VikingFile** | `vikingfile.com/f/<id>` and the VikingFile landing domains | Existing resolver (redirect + range probe + page parser). Optional consent-based browser sign-in for VikingFile only. |
| 2 | **Pixeldrain** | `pixeldrain.com/u/<id>`, `pixeldrain.com/api/file/<id>` | Official API: `GET /api/file/<id>/info` (HTTP Basic with `PIXELDRAIN_API_KEY` when set), then a one-byte probe of `/api/file/<id>?download`. Optional `PIXELDRAIN_API_KEY`. |
| 3 | **GoFile** | `gofile.io/d/<code>` | Official API: `GET https://api.gofile.io/contents/<code>` with `GOFILE_TOKEN`. The returned file link is probed anonymously first, then with the token only on `*.gofile.io` hosts if needed. |
| 4 | **MediaFire** | `mediafire.com/file/...`, `/download/...`, `/view/...`, `app.mediafire.com/file/...` | Documented web API: `POST get_info.php`, then `get_links.php` with `MEDIAFIRE_SESSION_TOKEN` when set. Without a token, the normal download link is probed. |
| 5 | **Google Drive** | `drive.google.com/file/d/<id>`, `/open?id=`, `/uc?id=`, `drive.usercontent.google.com/download`, Docs/Sheets/Slides links | Official Drive API v3 `files.get` with `GOOGLE_DRIVE_API_KEY` or `GOOGLE_DRIVE_ACCESS_TOKEN`. With an access token, `files.get?alt=media` is probed too; otherwise `webContentLink` is probed anonymously. |
| 6 | **Dropbox** | `dropbox.com/s/...`, `/scl/fi/...`, `/scl/fo/...`, `/sh/...`, `dl.dropboxusercontent.com/...` | Public links get `dl=1` (keeping `rlkey`) and are probed with redirects. Optional `DROPBOX_ACCESS_TOKEN` adds metadata from `get_shared_link_metadata`. |
| 7 | **OneDrive** | `1drv.ms/...`, `onedrive.live.com/...`, `onedrive.com/...`, `*.sharepoint.com/...` | Microsoft Graph `GET /v1.0/shares/{share}/driveItem` with `ONEDRIVE_ACCESS_TOKEN`. Short `1drv.ms` links are resolved first. The download URL is probed without the token. |
| 8 | **MEGA** | `mega.nz/file/<handle>#<key>` and legacy `mega.nz/#!<handle>!<key>` | MEGA public API file request; file name is decrypted locally with AES-128-CBC. No token. Downloads open in MEGA's web client only. |
| 9 | **DataNodes** | `datanodes.to/<code>`, `datanodes.to/<code>/<filename>`, `datanodes.to/f/<folder_id>` | Public links use DataNodes' browser flow (countdown and robot check for signed-out visitors; free accounts skip the robot check and keep the wait and ads). Optional `DATANODES_API_KEY` calls only `GET /api/file/info` for file details. The app does not call `/api/file/direct_link` or `/api/files/check` for public links. |
| 10 | **FileKeeper** | `filekeeper.net/<code>`, `filekeeper.net/<code>/<filename>`, `filekeeper.net/preview/<code>` | Public links stay in the browser. FileKeeper documents a `direct_link` API call with a `key` query parameter, but its scope for other users' files and the link lifetime are not verified. No FileKeeper API request or key is used. |
| 11 | **BZZHR** | `bzzhr.co/<id>`, `bzzhr.to/<id>`, `buzzheavier.com/<id>`, and the `www.` hosts | Public HTMX download button flow: share page → signed `/<id>/download` request → `HX-Redirect` → one-byte probe of the signed CDN link. No token. Cloudflare browser checks stay in the browser. |
| — | **Other sites / direct links** | Any other `http://` or `https://` link, including CDN links such as `store-*.gofile.io`, `download*.mediafire.com`, `s1.datanodes.to`, `s1.filekeeper.net` or `ts.bzzhr.to` | Generic fallback: direct file links are reported as ready; HTML pages are reported as **Action needed** with a browser hint. |

### Provider notes and limits

- **VikingFile** works as before. Free share pages redirect to `vik1ngf1le.online` and may ask for a Cloudflare Turnstile check. The app does not solve or bypass captchas. It shows the filename and listed size, marks the reply as an HTML web page, and enables **Open in browser**. After you finish verification in the browser, copy the final link, paste it into the link box, and resolve again. If the page already contains a ready direct file link (for example for a signed-in account), the app checks and reports it.
- **Pixeldrain** supports single files. List and folder links (`/l/`, `/d/`) are reported as **Action needed** and are not expanded. A file with downloads disabled or availability marked otherwise is reported as **Action needed** with its API metadata. `PIXELDRAIN_API_KEY` is optional and uses HTTP Basic authentication with an empty username and the key as the password (Pixeldrain's docs also accept Bearer; this app uses Basic). The key is sent only to Pixeldrain hosts: the `/info` call, and a download-probe retry if anonymous access is refused. Public files resolve anonymously and can use FDM. If a file can only be downloaded with the key, the result stays **Action needed** with its metadata because the key is never put in the final URL or shared with FDM or the browser. A rejected key gives a clear error.
- **GoFile** needs `GOFILE_TOKEN`. GoFile's contents listing is a Premium feature, so without a token the app stops with a clear message and enables **Open in browser** and **Copy URL**. An API token error, missing file, non-Premium account response or multi-file folder is handled with a plain message. The returned file link is probed anonymously first. GoFile's storage hosts often need the account token as an `accountToken` cookie, so if anonymous access gets HTTP 401/403, the app retries with the token only on `*.gofile.io` hosts and strips it on any redirect to another host. If the final URL still needs the token, the result is **Action needed** with filename and size, because the token is never added to the link or shared with FDM or the browser. If GoFile redirects to a signed URL on another host that works anonymously, the result is ready and FDM is enabled. Direct `store-*.gofile.io` links are treated as generic direct links.
- **MediaFire** reads public file metadata without a token. The anonymous `normal_download` link normally leads to an HTML download page, so the result stays **Action needed**. Set `MEDIAFIRE_SESSION_TOKEN` to obtain a direct link through `get_links.php`. The token goes in the POST form body, not in a URL. Folders, password-protected files and missing files are handled without downloading anything. Direct download links on hosts such as `download123.mediafire.com` are treated as generic direct links.
- **Google Drive** needs a credential for the API metadata step: set `GOOGLE_DRIVE_API_KEY` (sent as the `key` query parameter to `www.googleapis.com`) or `GOOGLE_DRIVE_ACCESS_TOKEN` (sent as a Bearer header to `www.googleapis.com`). If both are set, the access token is used. Without either credential the app stops with **Action needed** and names both variables. With the OAuth token, the app also probes the official `GET /drive/v3/files/<id>?alt=media&supportsAllDrives=true` endpoint, sending the Bearer header only to the Google API host and stripping it on redirects. If Google redirects to a signed content URL that works anonymously, the result is ready and FDM is enabled. If the media stream itself needs the token, the result is **Action needed** with metadata and the original file link for browser download; the token never goes into a link. With an API key, or when the OAuth media probe is refused, the app probes `webContentLink` anonymously. Folders, Docs/Sheets/Slides editors and files with downloads disabled are reported as **Action needed**. A pasted direct `drive.usercontent.google.com/download` link can be probed without a credential. API key, token and browser cookies are never sent to the content host.
- **Dropbox** public links work without a token. The app changes `dl=0` to `dl=1`, keeps `rlkey`, follows redirects and probes the file. If `DROPBOX_ACCESS_TOKEN` is set, it also asks `api.dropboxapi.com` for the file name, size and folder status. If a link leads to a Dropbox sign-in/HTML page, the result is **Action needed** (with metadata when available). Folders are not expanded. A rejected token is noted in the result and the anonymous probe still runs.
- **OneDrive** requires `ONEDRIVE_ACCESS_TOKEN`, an OAuth access token for Microsoft Graph that can read the shared item. The sharing URL is encoded with the documented `u!` + base64url share ID format. `1drv.ms` short links are followed without credentials if the first Graph request fails, then the Graph request is retried. Folders, denied access and missing items are handled. The `@microsoft.graph.downloadUrl` from Graph is probed without the token and is often temporary, so use it soon. Root OneDrive/SharePoint URLs that contain no share token are reported as **Action needed**.
- **MEGA** supports public single-file links with the key in the URL fragment. The app asks MEGA's public API for the file size and encrypted attributes, decrypts the attribute block locally and shows the real filename. The decryption key is never sent to the MEGA API. MEGA does not provide a normal direct HTTP link for anonymous downloads, so the result is **Action needed**: **Open in browser** and **Copy URL** work, and **Open in FDM** stays disabled. Folder, collection, password-protected and key-less links stop with a clear message. MEGA's fragment key is part of the Final URL and copied URL because MEGA needs it to open the file; activity log lines redact the fragment.
- **DataNodes** share links use the website's browser flow. Signed-out visitors get a countdown and a robot check. Free accounts that sign in skip the robot check but keep the wait and ads. The app does not solve or bypass either one. Without `DATANODES_API_KEY`, the result is **Action needed** with **Open in browser** and no network request is made. With a key, the app calls only `GET /api/file/info` to show the filename and size. The app never calls `/api/file/direct_link` or `/api/files/check` for public links. DataNodes' docs describe the direct-link endpoint, but its public-link scope is not verified. The docs also say `/api/files/check` needs no key, but live unauthenticated checks returned `Invalid key`; that endpoint is also not used. The result stays **Action needed** with **Open in browser**, **Copy URL** works, and **Open in FDM** stays disabled. The key is sent only in the documented HTTPS query parameter to the DataNodes API host, with no redirects or cookies; it never appears in the Final URL, browser hand-off, FDM hand-off, notes, messages or logs. An invalid key, a feature not allowed for the plan, a missing file, rate limiting (HTTP 429), a server error, a network error or an unreadable reply returns **Action needed** with the browser fallback and a plain message. A reply whose `filecode` does not match the requested file is not used. `http://` share links are changed to `https://` before use. Folder links (`/f/<id>`) and site pages are **Action needed** and are not expanded. `s1.datanodes.to` storage links are treated as generic direct links.
- **FileKeeper** share links are detected and returned as **Action needed** with **Open in browser**; the provider makes no network request and uses no API key. FileKeeper documents a `direct_link` API call that uses a `key` query parameter. The docs do not show that this call resolves another user's public file, and the lifetime of a returned link is not verified. FileKeeper's docs also conflict about whether public downloads use a countdown. The app therefore leaves the download to the browser. FileKeeper supports HTTPS but does not redirect HTTP to HTTPS, so the app changes `http://` share links to `https://` before use. Folder links and site pages are **Action needed** and are not expanded. Upload and CDN hosts such as `s1.filekeeper.net` are treated as generic direct links.
- **BZZHR** supports single-file share links on `bzzhr.co`, `bzzhr.to` and its official `buzzheavier.com` mirror. BZZHR has no documented download API; its developer page covers upload, account and file-system endpoints only. The app requests the share page and its signed download button the same way the page's own HTMX script does (`HX-Request: true`, `HX-Current-URL`, `Referer`, and the button headers), reads the `HX-Redirect` header with the signed CDN address (usually `ts.<host>/d/<id>?v=...`), and checks that address with a one-byte range request. If the share page has no usable download button, the app requests the plain `/<id>/download` path with the same headers. When the CDN file is confirmed, the result is **Ready** and **Open in FDM** is enabled. BZZHR protects its pages with Cloudflare. The app sends no browser cookies and never solves or bypasses a Cloudflare check: if BZZHR answers with a check page, the result stays **Action needed** with **Open in browser**. It also stays **Action needed** with **Open in browser** when the button reply has no direct link or the CDN address does not return a file. Missing or inactive files give a plain message. `http://` and `www.` links are changed to the bare `https://` host. CDN hosts such as `ts.bzzhr.to`, `ts.bzzhr.co` and `ts.buzzheavier.com` are treated as generic direct links. Only one file is resolved at a time.
- **Other sites and direct links.** A direct file link on an unsupported host is probed with the same redirect and range logic and can use **Open in FDM**. An HTML page on an unsupported host gives **Action needed** with a hint to resolve it in a browser or paste the final direct link.

## What the app shows

The result sheet has these fields:

- **Filename** and **File size**
- **Host** — the detected provider and hostname, for example `Google Drive · drive.google.com` or `Other site · 127.0.0.1`
- **Download status** — one of the values below
- **Response status** and **Content type**
- **Final URL**, with notes below it

| Banner / badge | Download status | Meaning | Buttons |
| --- | --- | --- | --- |
| Green: **Download link ready**, badge **ACTUAL FILE** | `Ready - direct file` | The server returned an actual file. | Open in browser, Copy URL and Open in FDM work. |
| Amber: **Action needed**, badge **HTML WEB PAGE** or **ACTION NEEDED** | `Action needed - web page` or `Action needed` | The link led to an HTML page (for example a VikingFile verification page, a MediaFire download page or a Dropbox sign-in page), an API credential is needed, a folder was given, or the provider downloads only through its web client (MEGA). | Open in browser and Copy URL work. Open in FDM is disabled. |
| Red: **Link unavailable** or **Could not resolve this link** | — | The file is missing or expired, access was denied, the link loops, the API rejected the request, or the connection failed. | An error message and hint are shown. |

The app also handles HTTP 401/403/404/410/429/5xx, invalid JSON from an API, redirect loops, too many redirects, redirects without a destination, invalid links, DNS failures, timeouts, refused connections and HTTPS certificate failures.

## API tokens and environment variables

Provider API tokens are read from environment variables only. They are never stored in the project, written to logs, shown in the window, or placed in the Final URL, FDM handoff or browser handoff.

| Variable | Provider | Where it is sent | Needed for |
| --- | --- | --- | --- |
| `PIXELDRAIN_API_KEY` | Pixeldrain | `Authorization: Basic` (empty username, key as password) to Pixeldrain hosts | Optional; metadata and authenticated probe/download retry |
| `GOFILE_TOKEN` | GoFile | `Authorization: Bearer` to `api.gofile.io`; if needed, `Authorization: Bearer` and `Cookie: accountToken` to `*.gofile.io` only | Required; contents lookup and authenticated download probe |
| `MEDIAFIRE_SESSION_TOKEN` | MediaFire | `session_token` form field in a POST to `www.mediafire.com` | Optional; direct link via `get_links.php` |
| `GOOGLE_DRIVE_API_KEY` | Google Drive | `key` query parameter to `www.googleapis.com` | One of the two Google credentials for `/file/d/` links |
| `GOOGLE_DRIVE_ACCESS_TOKEN` | Google Drive | `Authorization: Bearer` to `www.googleapis.com` (metadata and `alt=media` probe) | Alternative Google credential; takes priority when both are set |
| `DROPBOX_ACCESS_TOKEN` | Dropbox | `Authorization: Bearer` to `api.dropboxapi.com` | Optional; shared-link metadata |
| `ONEDRIVE_ACCESS_TOKEN` | OneDrive | `Authorization: Bearer` to `graph.microsoft.com` | Required; Graph share lookup |
| `DATANODES_API_KEY` | DataNodes | `key` query parameter over HTTPS to the DataNodes API host (`/api/file/info` only) | Optional; file details for DataNodes links. Public links still use the browser flow. |

FileKeeper has no API key entry. The app does not read `FILEKEEPER_API_KEY`; FileKeeper's documented `direct_link` API call is not used for public links, and `FILEKEEPER_API_KEY` stays reserved so no extension can claim it. If that variable is set for another tool, the app still removes it, like `DATANODES_API_KEY`, from every child-process environment. BZZHR has no API key entry: the app reads no BZZHR environment variable and sends no credentials with BZZHR requests.

Set a variable in the same terminal or user environment before you start the app. For example, in PowerShell:

```powershell
$env:GOFILE_TOKEN = "your-token-here"
$env:GOOGLE_DRIVE_API_KEY = "your-api-key-here"
.\dist\Universal Download Link Resolver.exe
```

Token handling rules enforced in code:

- API calls go only to the provider's official API host. They use a separate HTTP client with a validated HTTPS endpoint, no browser cookies and no automatic redirect following.
- A failed or redirected API call cannot forward the token to another host. Redirects on the download probe never carry API headers.
- DataNodes sends `DATANODES_API_KEY` only in the documented HTTPS query parameter to `/api/file/info`. That request does not follow redirects, and the key is never included in the Final URL, browser hand-off, FDM hand-off, notes, messages or logs. DataNodes' `/api/file/direct_link` and `/api/files/check` endpoints are never called for public links. FileKeeper links make no API request and use no key. BZZHR links send only public HTMX request headers to BZZHR hosts and no credentials.
- Probe credentials are origin-bound: the app sends `Authorization` or `Cookie` only to the provider hosts listed for that provider over HTTPS (loopback HTTP only in tests). The redirect handler removes credential headers before following a redirect and adds them again only when the new host is still approved. A provider token is never sent to an external host, FDM or the browser.
- No token is ever passed to FDM or the browser, put in the Final URL, shown in the UI, or written to logs. If a file can only be downloaded with a provider token, the result stays **Action needed** instead of offering FDM or a token-free link as ready.
- MEGA's decryption key is different: it is part of the user's link and stays local. It is never sent to the MEGA API. It stays in the Final URL so **Open in browser** and **Copy URL** work.

## Run the app

**Executable:** double-click `dist\Universal Download Link Resolver.exe`, or download the published pre-release from the [v2.2.0-pre.3 release](https://github.com/Dabinthemansion/universal-download-link-resolver/releases/tag/v2.2.0-pre.3).

The executable is not code-signed. Windows SmartScreen may show a warning for an unknown publisher; choose **More info → Run anyway** if you trust this source.

**From source** (Python 3.11 or newer):

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m vikingfile_resolver
```

On this machine Python is at `C:\Python315\python.exe`, so `C:\Python315\python.exe -m venv .venv` also works.

## How to use it

1. Open **Universal Download Link Resolver**.
2. Paste any supported share link or a direct file link, for example `https://vikingfile.com/f/0NIvZlfmqX` or `https://pixeldrain.com/u/<id>`. A missing `https://` is added for you.
3. Select **Resolve link** (or press Enter). The host is detected automatically.
4. Read the status rule and the **Result** sheet: filename, size, host, download status, response status, content type and final URL.
5. On an **Action needed** result, select **Open in browser**. For a VikingFile verification page, complete the check in the browser, copy the final download link, return to the app (the link box takes focus with the old link selected), paste the final link, and select **Resolve link** again.
6. Use **Copy URL**, **Open in browser**, or **Open in FDM** when they are enabled. **Copy URL** keeps the URL on the Windows clipboard after the app closes.
7. Open the **Speed Benchmark** page to send the resolved link to another download manager or to compare download-manager speed with a local test file. See **Download managers and Speed Benchmark page** below. **Add to queue** on the result sheet queues the ready link directly and opens **Download Queue**. The result sheet includes **Queue manager**, **Priority** and **Destination** (with **Change**) controls, so the first queue handoff needs no extra setup.
8. Optional: open **Settings > Clipboard Monitoring** and tick **Watch the clipboard for supported links** to see a notice when you copy a supported link. See [Clipboard Monitoring](#clipboard-monitoring).

## VikingFile and verification steps

VikingFile share pages (`https://vikingfile.com/f/<id>`) redirect to a landing page on `vik1ngf1le.online`. On a free link, that page shows the filename and size, but the file link is created only after a Cloudflare Turnstile check.

The app does the following:

1. It detects VikingFile first and follows the redirect with the shared resolver.
2. If the page already contains a ready direct file link (for example, a page served to a signed-in account), the app checks that link and reports it.
3. If the page still asks for Turnstile, the app shows the filename and listed size, marks the reply as an **HTML web page**, sets **Download status** to `Action needed - web page`, and enables **Open in browser**. Select it, complete the verification in your browser, copy the final download link, paste it into the link box, and select **Resolve link** again. **The app does not solve or bypass captchas.**
4. A missing or expired file page gives a plain message: `VikingFile reports that this file was not found`, with a note that free files can expire after 15 days without a download.

## Temporary and signed URLs

The app reads an expiry time from common signed-link parameters such as `Expires`, `exp`, `expires`, `deadline`, `se`, and `X-Amz-Date` + `X-Amz-Expires`. It shows one of these notes:

- **Temporary link: expires …** with the local time and remaining time.
- **Temporary signed link** when a signature is present but no expiry is stated.
- **The signed download link expired at …** when the server rejects an expired URL, or when the server still serves a file past its stated expiry.

Resolve the original link again to get a fresh signed URL. Copy it or open it in FDM soon after resolving.

## Browser sign-in and privacy

Browser sign-in is optional, off by default, and used only for VikingFile. For any other link (another provider or an unsupported site), the app skips browser sign-in and reads no browser cookies, even if the box is ticked.

When you tick **Use my VikingFile sign-in from a browser** and select **Resolve link**, the app asks for explicit permission in a dialog. If you choose **No**, nothing is read from any browser, any old result is cleared, and the resolve does not start. Consent is tied to the selected browser. If you change the browser choice or untick the option, consent is cleared and the next resolve asks again.

What the app does with consent:

- Reads only cookies whose domain is `vikingfile.com`, `vik1ngfile.site` or `vik1ngf1le.online`, from the selected browser's cookie database (all normal profiles of that browser).
- Sends those cookies only to VikingFile domains, only over HTTPS. A small allowlist in code enforces this on every redirect.
- Keeps cookies in memory only for that one resolve. They are not written to disk, shown in the window, written to logs, or passed to FDM or the browser.
- Drops cookie rows that contain line breaks, semicolons or control characters.

What the app never does:

- No telemetry, analytics, accounts or cloud service.
- No cookies, passwords, browser session tokens or provider API tokens are uploaded anywhere except the provider's own API host as described above.
- Browser cookies are never given to another provider. The app checks the link first: for non-VikingFile links it skips browser sign-in and does not read browser cookies at all, even when the sign-in box is ticked. Every provider download probe is created with the cookie jar removed, and API requests use a separate cookie-free client.
- FDM and the browser receive only the final URL from the app. They do not receive browser cookies or provider API tokens. The browser uses its own profile and sign-ins. If a final CDN URL still needs a cookie, an FDM download may fail; the app tells you this after a browser-session resolve.

### Supported browser data

| Browser | Cookie reading |
| --- | --- |
| Mozilla Firefox | Reads `cookies.sqlite` values from `%APPDATA%\Mozilla\Firefox\Profiles` for VikingFile domains. |
| Zen Browser | Reads `cookies.sqlite` values from `%APPDATA%\zen\Profiles` for VikingFile domains. Zen uses the Firefox cookie format. |
| Google Chrome, Microsoft Edge, Brave, Chromium | Decrypts `v10` cookies with the Windows DPAPI-protected key from `Local State` (AES-256-GCM). |
| Chrome/Edge and other Chromium builds using `v20` app-bound encryption | **Not readable by this app.** It skips those cookies and explains that Firefox, Zen Browser or an anonymous resolve is the alternative. It does not try to bypass app-bound encryption. |

The **Browser** list shows only supported browsers that have a cookie database (`cookies.sqlite` or `Cookies`) in their standard locations. A newly installed browser appears after it has been started and has created that database. **Auto** tries Microsoft Edge, Google Chrome, Mozilla Firefox, Zen Browser, Brave, then Chromium, and uses the first one with readable VikingFile cookies. If you select **Zen Browser**, the consent dialog names Zen Browser before any cookie is read. If no sign-in cookies are found, or decryption is blocked, the app logs a warning and continues anonymously, then tells you in the banner that the browser session was not used.

## Open in browser

**Open in browser** passes the Final URL to Windows' default browser. It accepts only `http://` and `https://` links without a username, password or control characters. On Windows it calls `os.startfile`, so it does not run a shell command and does not pass browser cookies or API tokens. The browser uses its own profile and sign-ins.

Windows does not report whether a browser tab loaded. For that reason the banner says **Sent to your browser**, not that the page opened. If no browser window appears, use **Copy URL**.

- On an **Action needed** result from a VikingFile verification page, the banner then tells you to copy the final download link from the browser, paste it into the link box, and resolve again. When you return to the app, the link box takes focus with the old link selected, so a paste replaces it.
- On a **Download link ready** result, the final file URL is sent to your browser. You can still use **Copy URL** or **Open in FDM**.
- If Windows cannot start the browser, the result stays on screen and the banner suggests **Copy URL**.

## Open in FDM

**Open in FDM** is enabled only when the result is an actual file. MEGA results stay web-only. The app locates `fdm.exe` in this order:

1. `fdm` on `PATH`
2. `%ProgramFiles%\Free Download Manager\fdm.exe`
3. `%ProgramFiles%\FreeDownloadManager.ORG\Free Download Manager\fdm.exe`
4. `%ProgramFiles%\Softdeluxe\Free Download Manager\fdm.exe`
5. The same relative folders under `%LOCALAPPDATA%\Programs`
6. Windows `App Paths` registry entries for `fdm.exe` (64-bit and 32-bit views)

It starts FDM with the URL as the only argument: `fdm.exe "<final-url>"`. FDM gets only the final URL, never cookies or API tokens. With FDM closed, this opens FDM's **New download** window. If FDM is not found, the result stays on screen, **Copy URL** stays available, and the banner explains how to fix it. Some provider download URLs are short-lived (for example OneDrive's Graph download URL), so open FDM soon after resolving.

## Download managers and Speed Benchmark page

The window has a fixed navigation rail with eleven pages: **Overview**, **Link Resolver**, **Batch Inspector**, **Download Queue**, **Download Tools**, **Speed Benchmark**, **Analytics**, **Download Managers**, **Supported Hosts**, **History** and **Settings**. **Open in FDM** and **Add to queue** on the result sheet keep the resolver workflow; the result sheet also chooses the queue manager (**Auto (recommended)** or a specific manager), priority and download folder for that handoff. The **Speed Benchmark** page adds URL handoff to five download managers, a measured benchmark mode for the four that have an unattended command-line or automation interface, and saved history. The **Download Queue** page uses the same manager adapters for scheduled downloads; see [Smart Download Queue](#smart-download-queue). The **Download Tools** page adds duplicate checks, bandwidth limits, collections and host health; see [Download Tools](#download-tools). Optional clipboard monitoring shows a notice under the top bar for a copied supported link; see [Clipboard Monitoring](#clipboard-monitoring). The **Download Managers** page shows live detection and capability details for all five integrations.

### Supported download managers

| Manager | URL handoff | Benchmark | Resume test | Folder | Filename | Allowed headers | Connection limit | Documented interface used |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Free Download Manager (FDM)** | Yes | No | No | No | No | No | No | `fdm.exe "<final-url>"` only. The documented command line has no unattended test options. |
| **Internet Download Manager (IDM)** (not live-tested) | Yes | Yes | No | Yes | Yes | No | No | Official CLI `IDMan.exe /n /d URL /p folder /f name`. `/q` is added only when IDM is not already running. |
| **aria2c** | Yes | Yes | Yes | Yes | Yes | Yes | Yes | `aria2c --dir --out --split --max-connection-per-server --header ... URL`. Benchmark runs add `--continue=true`, `--auto-save-interval=1`, `--piece-length=1M`, `--allow-overwrite=true` and `--file-allocation=none`. |
| **JDownloader 2** | Yes | Yes, with FolderWatch | No | Yes (crawljob) | Yes (crawljob) | No | Yes (`chunks`) | FolderWatch `.crawljob` file when `<JDownloader home>\folderwatch` exists; otherwise `JDownloader2.exe -a URL` adds the link to the LinkGrabber. |
| **Motrix** | Yes | Yes | Yes | Yes | Yes | Yes | Yes | Documented `motrix` CLI / MDXP bridge (`@motrix/cli`): `--json add URL --save-dir folder --connections N [--filename name] [--header ...]`, plus `list`, `pause`, `resume`, `remove`. The Motrix desktop app must be running. |

Manager notes:

- **FDM** is available for URL handoff only. Its documented CLI takes a URL and has no test folder, filename, header, connection limit or unattended control, so the app refuses FDM benchmarks with a clear message instead of reporting an estimated result. FDM cannot report progress or completion to the app. In the queue, check the finished file in FDM, then select **Mark done**.
- **IDM** is **not live-tested in this release** because IDM was not installed on the test computer. The app labels IDM **Untested in this release** and **not live-tested**; its integration is covered by unit tests with fake executables only. Folder and filename are passed; IDM's own settings control connections and it does not accept HTTP headers through the CLI. If IDM is already running, the app does not pass `/q` and leaves your IDM window open. Benchmarking uses the CLI with `/n /d URL /p folder /f name` and monitors the test file; resume tests are marked not supported. If a cancelled or leftover benchmark task remains in IDM, remove it in IDM. The app never closes IDM.
- **aria2c** passes folder, filename, the allowed HTTP headers and the connection limit (`--split=N`, `--max-connection-per-server=N`). Resume is measured by stopping aria2c after completed pieces are saved and restarting it with `--continue=true`. A handoff starts aria2c as a background process; it may rename the file if a file with that name already exists.
- **JDownloader 2** is never closed or restarted. With FolderWatch enabled, a `.crawljob` file sets the download folder, filename, chunk count and auto-start. Without the `folderwatch` folder, handoff falls back to `JDownloader2.exe -a URL` (LinkGrabber, confirmation needed, no folder/filename/chunk settings). If JDownloader is already running, its launcher forwards the URL and then exits with code 1 ("JD2 is already running!"). The queue reads the launcher output only to check for proof of a running instance, and treats that exit as a normal LinkGrabber handoff, not a failure; a code 1 exit without that proof fails the item. The launcher output is never logged or shown because it can contain the signed URL. FolderWatch is an add-on: enable it in JDownloader under **Settings > Extensions > Folder Watch**, fully close JDownloader, then start JDownloader again once; it then creates the `folderwatch` folder next to `JDownloader2.exe`. Benchmarking requires FolderWatch; if the folder is missing, the app stops before the run and shows the expected folder and setup hint. Cancelling before JDownloader picks up the job removes the `.crawljob`; after pickup, remove the download in JDownloader.
- **Motrix** uses the documented `@motrix/cli` tool and the running Motrix desktop app. Install the command-line tool from Motrix **Settings > Integration**; it needs Node.js 22 or newer. The app resolves a `motrix.cmd` shim safely to `node.exe` plus the `@motrix/cli` script and never runs a `.cmd` through a shell. When Node.js is not on `PATH`, it also checks the standard Windows install folders (`%ProgramFiles%\nodejs`, `%ProgramFiles(x86)%\nodejs`, `%LOCALAPPDATA%\Programs\nodejs`), including upper-case environment keys in a copied `os.environ`. If the CLI is present but Node.js is missing, detection shows a setup message and disables that manager. It never reads or passes bridge tokens; the CLI discovers the local bridge. Pause/resume is used for the resume test; `remove` is used when a benchmark run is cancelled or fails. A completed benchmark task can stay in Motrix's task list, where you can remove it if you do not want it.
- **Detection and manual paths.** Each manager is detected from `PATH`, common install folders and Windows `App Paths` registry entries. A valid manual program path set in the **Download managers** section is preferred over automatic detection; an empty field uses automatic detection. **Refresh detection** rechecks all rows. Paths, the download folder and the handoff manager are saved in `settings.json`.
- **URL handoff rules.** **Send resolved link** sends the final resolved URL exactly as resolved, including its signed query parameters. Only `http://` and `https://` URLs without a username, password or control characters are sent. Folder, filename, connection limit and headers are applied only when that manager's documented interface supports them; unsupported items are noted in the result instead of being silently assumed. The optional header field accepts one `Name: value` line from the allowlist `Referer`, `User-Agent`, `Accept`, `Accept-Language`, `Origin`. `Cookie`, `Authorization` and all other headers are rejected. The **Connection limit** line in the handoff section shows the value from Benchmark settings and whether the selected manager accepts it. The optional handoff header and connection limit are used for **Send resolved link** only; benchmarks use identical conditions for every manager. Provider API token variables (`PIXELDRAIN_API_KEY`, `DATANODES_API_KEY`, `FILEKEEPER_API_KEY`, `GOFILE_TOKEN`, `MEDIAFIRE_SESSION_TOKEN`, `GOOGLE_DRIVE_API_KEY`, `GOOGLE_DRIVE_ACCESS_TOKEN`, `DROPBOX_ACCESS_TOKEN`, `ONEDRIVE_ACCESS_TOKEN`) are removed from every child-process environment, including benchmark managers. Cookies and tokens are never passed to a download manager; URL query strings and secrets are redacted in error text and logs.

### How the benchmark works

The benchmark measures real download-manager transfers from a local test server; it does not estimate or invent results.

1. The app generates one deterministic test file (`ulr-benchmark-test.bin`) and records its SHA-256. It serves that file on `127.0.0.1` (a dynamic loopback port) for the whole session. No third-party or remote host is contacted by the benchmark.
2. Selected managers are tested one after another (sequential by default) under the same conditions: same test file, server, speed cap, connection cap and repeat count.
3. Each full run asks the manager to download the test file into an empty per-run folder. The app monitors the output file and the server. A run is **Completed** only when the saved file has the exact expected size and its SHA-256 matches the test file.
4. Failed runs, cancelled runs, hash mismatches, timeouts and skipped resume tests are recorded as real results. They are never counted as completed runs.

Benchmark settings in the UI:

| Setting | Choices and default | Effect |
| --- | --- | --- |
| **Test-file size** | 1, 4, 8, **16 (default)**, 32, 64 MiB | Size of the generated local test file. |
| **Server speed cap** | Unlimited, 2, 4, **8 (default)**, 16, 32 MiB/s | Shared throughput cap for all connections to the local test server. Throttle pacing is recorded. |
| **Connections per manager** | 1, 2, **4 (default)**, 8, 16 | Passed when the manager supports it. The server allows at most this many active connections. An extra connection waits up to 2.0 s for a free slot, then receives HTTP 503 with `Retry-After: 1`; rejected connections are counted. |
| **Repeats per manager** | **2 (default)**, 3, 5 | Number of full runs, each followed by a resume test when the manager supports resume. |
| **Delete temporary benchmark files after the run** | On by default | When off, session files stay under the benchmark folder's `downloads\<session_id>` folder and can be deleted later from the History page. |

Metrics and fair comparison:

- **Average Speed** — for a full run, verified downloaded bytes divided by elapsed time. For a resume run, bytes the server delivered during the resumed phase divided by resumed-phase elapsed time. The manager summary averages the valid full runs.
- **Peak Speed** — the highest server-side delivery rate in any 0.5 s sliding window during the run. It can be slightly above the configured cap because of the window granularity; the test file is verified by SHA-256, so it still reflects a real transfer.
- **Time** — wall-clock duration of the run. For a full run it ends when the complete file is verified; for a resume run it covers the resumed phase.
- **Live speed graph** — sampled every 30 ms from the local server's recent delivery window (0.4 s, with a short ramp at start) and drawn per manager and phase. Progress normally comes from the file size on disk; some managers flush buffered pieces in steps, so the percentage can jump while the final speed and result come from server timing and SHA-256 verification. If a manager creates a full-size preallocated target file, progress and completion use server bytes delivered until the file passes SHA-256 verification, so a preallocated file is not mistaken for a finished or corrupt download.
- **Resume test** — only aria2c and Motrix support it here. After the partial phase, the app stops (aria2c) or pauses (Motrix) the transfer after some data is saved. It records `Resumed From Bytes` (partial file size at the pause), `Initial Phase Bytes Served` (server bytes delivered before the pause) and `Resumed Bytes Served` (server bytes delivered during the resumed phase), then restarts/resumes the same file and verifies the final SHA-256. Resume average speed uses the resumed bytes served and resumed elapsed time. IDM and JDownloader 2 show resume as skipped/not supported. If a manager finishes before the pause, leaves no partial file, or cannot resume, the real status is recorded. If a manager preallocates the full output file, the result adds a note; resumed-from bytes show the file size and resumed speed still uses server bytes delivered during the resumed phase.
- **Server observations per run** — configured vs observed peak connections, total requests, Range requests, rejected connections (HTTP 503), throttle events and pacing seconds, plus manager notes. These show whether a manager honored connection limits and how the server restricted the transfer.

**Fastest manager rule.** The app names a fastest manager only when at least two eligible managers each have at least two valid completed runs. It compares the mean average speed of valid completed full runs. If the best two are within 0.005 MiB/s, they are shown as a statistical tie. Otherwise, the dashboard shows **Fastest manager: not identified** with the reason: for example, one manager only, fewer than two completed runs, or fewer than two eligible managers. A single run never names a fastest manager.

### Speed Benchmark page layout

- **01 / Benchmark control** — test-file size, server speed cap, connections, repeats, delete-files checkbox, **Start benchmark** and **Stop**. A progress bar, current run line and live stats appear during a run.
- **02 / Live speed and progress** — draws one or more real speed traces for the active manager and phase while the benchmark runs, with a dashed cursor for the latest sample, and keeps the finished traces visible after the run. A second graph shows download progress over time from live samples. Live stats show current, average and peak speed, percentage, elapsed time and estimated time left.
- **03 / Comparison matrix** — metric strip (top average, top peak, test file, repeats), fastest banner, and table with columns **Download Manager | Average Speed | Peak Speed | Time | Result**. Average speed is reinforced with a manager-coloured bar. Session conditions appear below the table.
- **04 / Download managers** — one row per manager with a checkbox, optional program path field with **Browse**, detection status, and capability summary. FDM is marked handoff-only. JDownloader 2 shows a FolderWatch hint when the add-on folder is missing.
- **05 / Send resolved link** — shows the currently resolved file from the **Link Resolver** page, plus **Send with** manager, **Download folder**, **Browse folder**, optional header, a **Connection limit** line (showing whether the selected manager accepts it) and **Send resolved link**. Resolve a link on the Link Resolver page, then return here to send it.
- **06 / Detailed results** — per-manager selector and terminal-style text details: summary, run-by-run measurements, server restrictions, SHA-256 verification, notes and resume results.
- **07 / History & export** — saved-session selector, **Export CSV**, **Delete kept files**, saved-session count and info. Selecting a saved session loads its matrix, graph and details.

### Analytics page

The **Analytics** page turns the recorded benchmark and queue data into local views and never invents a value. It keeps controlled benchmark results and real-world download history separate.

- **01 / Live analytics** — benchmark live samples show current speed, average speed, peak speed, progress, elapsed time and ETA. Queue live values show active downloads, overall current speed, overall progress and overall ETA from the queue snapshot. An ETA is shown only when measured bytes remaining and measured average speed exist; a dash means no measurement is available yet.
- **02 / Benchmark history by manager** — totals across saved benchmark sessions for each manager: valid/failed/cancelled trials, benchmark success rate (valid divided by valid plus failed), weighted average speed, peak speed, average time, resume results (measured/failed plus resume speed when available) and session count. Only completed, verified trials count toward speeds and times. These are controlled local test results, not everyday download speed.
- **03 / Real download history by provider** — queue history grouped by hosting provider: total, completed/failed/cancelled counts, success rate (completed divided by completed plus failed, so cancelled items are excluded), average time and average/peak speed. Averages use only completed items with recorded timing; average speed is weighted by recorded duration so longer downloads count in proportion to their transfer time.
- **04 / Real download history by manager** — the same measured real-download totals grouped by download manager.
- **05 / Benchmark session comparison** — each saved benchmark session is listed separately with its measured manager averages and peak speeds, so repeated runs can be compared without mixing sessions.

Queue history now records the current attempt's start time, wall-clock duration, average speed for completed items (bytes moved during that attempt divided by attempt duration) and the peak sampled speed for that attempt. Each start, restart, retry or manager change begins a new measured attempt; partial bytes carried into a retry are subtracted so they do not inflate the recorded speed. Untracked handoffs confirmed manually (FDM and JDownloader LinkGrabber) record no timing or speed, because the app cannot measure their transfer. Old history entries without these fields still load; their time and speed cells show a dash, and the measured-item count is shown next to an average when data exists.

### History, settings and CSV export

- Benchmark data folder: `%LOCALAPPDATA%\Universal Download Link Resolver\benchmark\`. Set `VIKINGFILE_RESOLVER_BENCHMARK_DIR` to use another folder.
- `history.json` stores up to 30 sessions, newest first. Invalid history JSON is ignored and logged as a warning. Saved sessions include trial samples, server observations and summaries.
- `settings.json` stores manager paths, download folder, handoff manager, selected benchmark managers, test size, throttle, connections, repeats and the delete-files flag. Unknown values fall back to safe defaults.
- Kept downloads live under `downloads\<session_id>` inside the benchmark folder. **Delete kept files** refuses any path that is not inside that `downloads` folder, deletes only that session folder, and updates the history entry.
- **Export CSV** writes 35 columns with summary rows and per-trial detail rows. The columns cover: session id, start time (UTC), row type, manager name/id, repeat, run type, status, result, fastest flag, average/peak speed, time, downloaded bytes, configured and observed connections, server requests, Range requests, rejected 503 connections, throttle events and pacing seconds, failed/interrupted counts, resume status, resumed-from bytes, initial phase bytes served, resumed bytes served, resume time and speed, SHA-256 verification, test file size and SHA-256, server throttle, error and notes.

### Safety and limits

- Use the benchmark only with files and links you own or are permitted to download, and in line with each service's terms. The built-in benchmark deliberately uses a generated local file on `127.0.0.1`, never a third-party or remote host.
- Defaults are modest (16 MiB, 8 MiB/s cap, 4 connections, 2 repeats); connections are limited to at most 16 and the UI offers no excessive request pattern. The server records rejects and throttle pacing instead of hiding them.
- No captcha, paywall, login or access control is bypassed. Cookies, passwords, API tokens and authorization headers are never sent to download managers, written to benchmark history/CSV or written to logs. Optional handoff headers are restricted to the five safe headers listed above.
- **Stop** cancels the current benchmark and closes child processes the app owns. Closing the window during a benchmark also cancels the run and waits (up to 12 s) for the worker to stop owned child processes and remove temporary files. JDownloader 2 and Motrix run inside their own apps; the app never closes or restarts your open download manager, so a completed or already-accepted task there may need manual removal.
- Benchmark files are temporary and deleted after the run by default. Use the delete-files option only when you want to inspect kept files; kept files stay inside the benchmark downloads folder.

## Download Tools

The **Download Tools** page groups four local download-management tools. None of them sends a network request.

### Duplicate check and file hashes

- Paste links into **Check duplicates** to compare them offline with the list itself, the current queue and completed queue history. URL comparison ignores fragments and host letter case. Repeated links, links already in the queue and links downloaded before are reported and would be skipped by **Add to queue**.
- A link whose file name matches a completed file that still exists is flagged as a possible previous file. It is still added, with a note, and gets a unique file name. On the Queue add card, Link Resolver **Add to queue** and Batch Inspector add, skipped duplicates and previous-file notes are counted and shown.
- Completed tracked downloads record SHA-256 for the file when it exists and is 128 MiB or smaller. Manual **Mark done** for untracked handoffs (FDM, JDownloader LinkGrabber) records no hash because the app did not verify the file. The **Previous downloads and saved file hashes** list shows completed history newest first with the full saved hash, or says no hash was saved. Files whose hashes match are marked **SHA-256 match ×N** and count as duplicate content. Older history entries may have no hash.

### Bandwidth Controller

- The global limit and the aria2c limit are entered in KiB/s; 0 means unlimited. **Apply limits** saves them and **Set all unlimited** clears them. Limits apply only to downloads that start after saving.
- Only aria2c has a verified speed-limit option here (`--max-download-limit=<bytes>/s`). The global limit is split across active aria2c downloads when each one starts, and the aria2c manager limit caps that share. Running downloads keep the limit they started with; a new download picks up the current split. Other manager integrations show **Not supported by this manager integration; no limit is sent** because their documented interfaces have no verified speed-limit option.

### Download Collections

- Enter a name and paste links, then select **Save collection**. Items keep a manager and priority (new collections use **Auto** routing and **Normal** priority). **Queue all** restores the links into the queue with those values and reports added links, skipped duplicates and previous-file notes. **Export** writes one collection as JSON; **Import JSON** validates and adds exported collections. **Delete** asks for confirmation first.
- Collections are stored locally in `collections.json` inside the queue data folder with atomic writes. Limits: 100 collections, 500 links per collection, and 2 MiB per import file. Invalid URLs, empty collections and malformed files are rejected with a message. Import checks the collection limit before changing anything, keeps the previous list if writing fails, and gives an imported collection a new id when its id already exists. Restore adds the collection in one batched queue update.

### Host Health Monitor

- Health comes only from queue resolution attempts that already happen: each result records the host, provider, outcome (ready, browser step or failed), response time and a sanitized latest error. URL queries and token/password text are redacted before an error is stored, and again when `health.json` is loaded. It never probes a provider, never runs in the background, and stores no URLs. Data is kept in `health.json` with a maximum of 200 hosts; **Clear health history** resets it.
- Each row shows attempts, ready/browser-step/failed counts, average and last response time, reliability (ready ÷ all attempts), availability (ready + browser step ÷ all attempts), the latest outcome, recent outcome glyphs and the latest sanitized error. The monitor fills in as the queue resolves links; links resolved only in Link Resolver do not appear until they go through the queue.

## Clipboard Monitoring

Optional clipboard monitoring is off by default. Turn it on in **Settings > Clipboard Monitoring** with **Watch the clipboard for supported links**; clear the checkbox to turn it off. The choice is saved in `preferences.json` in the local UI data folder.

- **Checks:** While monitoring is on and the app is running, it reads the clipboard about every 0.7 seconds. When you turn it on, the text already on the clipboard is used as a silent starting point, so no old link triggers a notice.
- **What counts as a supported link:** Exactly one copied link for one of the eleven supported providers, or one direct `http://` or `https://` link whose path ends with a file extension such as `.zip`, `.exe` or `.pdf`. Text with spaces, several lines, bare words, plain web pages and `.html` pages are ignored.
- **Notice:** A slim notice appears under the top bar with the provider name and the link with its query string replaced by `?<redacted>`, any fragment removed and user info dropped; MEGA links keep the host and path only. It has two buttons: **Resolve link** and **Ignore**.
  - **Resolve link** opens **Link Resolver**, puts the link in the box and starts a resolve. If a resolve is already running, the notice stays open with a short message and you can select **Resolve link** again when it finishes. It never queues or downloads a file: you still choose **Add to queue** or **Copy URL** on the result.
  - **Ignore** hides the notice and suppresses that link while the clipboard text stays the same. Copy something else, then copy the link again, to show the notice again.
- **Nothing happens on its own:** Detecting a link makes no network request, adds no queue item and starts no download. The notice closes when the clipboard changes to different text, when you select **Ignore** or **Resolve link**, or when monitoring is turned off. **Copy URL** in the app closes any notice for another link and does not trigger a notice for its own copy.
- **Unrelated clipboard text** is reduced to a SHA-256 fingerprint in memory to detect a change and is not kept after the check. It is never shown, saved or logged; the log records only the redacted supported link. Turning monitoring off stops polling and clears the in-memory clipboard state.

## Batch Link Inspector

The **Batch Inspector** page checks a list of links before you add them to the queue. Use it only for links you are authorized to download.

### Batch Inspector page layout

- **01 / Batch link input** — a box for one or more links (one per line), **Inspect links**, **Stop**, **Clear** and **Check metadata online**. A help line under the controls explains the anonymous resolver, duplicate handling, the 200-link batch limit and the per-host pause.
- **Progress** — a slim progress bar and a status line show local validation and provider detection, each online check and the final link and addable counts. The inspector pauses between requests to the same host. Large result lists are drawn in small chunks so the window can process input between chunks. **Stop** cancels after the current short step; **Clear** empties the input and results.
- **02 / Inspection summary** — counts for pasted links, groups, addable links, duplicates, unsupported links and online states, plus **Select addable**, **Clear selection**, **Add selected to queue** and the current selection and queue messages.
- **03 / Links by provider** — one section per provider, in registry order, then **Other sites** for generic direct links and **Unsupported links**. Each row shows a checkbox, filename or link, input line number, host, size and type when known, a status tag, and a detail line. Rows already added show **Added** and a disabled checkbox.

### Batch inspection rules

- **Local first:** every line is checked locally before any network request. Empty lines are ignored. A line with spaces inside gives **Unsupported** and a hint to paste one link per line. Non-HTTP(S) links, links with embedded credentials and bare words without a site name are **Unsupported**.
- **Duplicates:** links are normalized and deduplicated before online checks. A repeated link is marked **Duplicate** with the line number of the first copy, sends no extra request and cannot be added.
- **Online check off:** locally valid links are marked **Valid** and can be added to the queue. No provider or host is contacted. The queue resolves each link again when it starts.
- **Online check on:** unique links are checked one at a time in input order through the existing anonymous resolver (no browser cookies). Available metadata such as filename, size, content type and message is shown. Each row becomes **Ready** (direct file, addable), **Action needed**, **Unavailable** or **Unsupported**. A duplicate is never checked again.
- **Rate limits and pacing:** there is a short pause between requests to the same host (default 1 second) and a cooldown (default 5 seconds) after a failed result or error that looks like a rate limit, such as HTTP 429. Checks run sequentially, do not retry automatically, and stop at the 200-link limit; extra lines are skipped and counted.
- **Add to queue:** only ticked addable links are sent to the queue. The queue uses its current **Manager**, **Priority** and destination defaults; **Auto (recommended)** routing applies when selected. The page does not switch tabs automatically and shows a link and a status message after adding. Links marked **Not checked** after **Stop**, plus duplicates, unsupported, action-needed and unavailable links, cannot be added.
- **Memory only:** pasted links and batch results are not saved by the inspector. Logs record counts only, not link text.

## Smart Download Queue

The **Download Queue** page is a persistent download scheduler built into the same window. It uses the existing resolver for share links and direct links, the existing manager adapters for detection and manual paths, and its own background worker so the window stays responsive with many queued items.

### Download Queue page layout

- **Queue engine header** — manager detection summary, **Refresh managers**, and the **Dark theme / Light theme** switch. This switch, the header **Dark theme / Light theme** toggle, the **Classic theme** tiles and the accent tiles in **Settings > Appearance** all change the same app-wide classic theme, accent and saved preference; every page follows it. The header **Look** menu and the **Design look** tiles in **Settings > Appearance** switch between Classic and the four liquid-glass looks.
- **Add downloads** — a box for one or more links (one per line), **Manager** and **Priority** selectors, **Add to queue**, and **Add current resolved link** (enabled when the **Link Resolver** page has a ready direct file). The manager list starts with **Auto (recommended)**, followed by the five specific managers. A routing line under the buttons shows the current recommendation or the active manual override. Each item keeps its own resolved manager and priority and can be changed per row before it starts. The **Link Resolver** result sheet uses the same queue defaults for manager, priority and destination, and can change them before adding.
- **Queue monitor** — status strip coloured by state, overall progress bar, counts by state, overall speed, overall ETA, active/idle badge, **Pause all**, **Resume all**, **Clear completed**, search box, status filter, visible-item counter and the latest notification banner.
- **Transfer ledger** — one row per download with a state-coloured rail, drag handle, download name, filename, hosting provider, file size, manager selector, priority selector, individual progress bar and percent, live speed, ETA, status tag, detail/error line and action buttons. Row actions change with the state: **Pause**, **Cancel**, **Remove**, **Resume**, **Retry**, **Restart**, and **Mark done** (only for untracked managers, so you can confirm the result yourself).
- **Queue settings** — download folder with **Browse folder**, parallel/sequential mode, maximum simultaneous downloads, connections per download, max active downloads per host, automatic retry limit and interval, **Auto routing preference** (Balanced, Prefer measured speed, Prefer resume support), retry temporary failures, organize folders by provider, and delete temporary files on cancel.
- **Notifications** — recent in-app notifications and checkboxes for **Download started**, **Download completed**, **Download failed**, **Download interrupted**, **Download resumed** and **Queue completed**.
- **Download history** — recent completed, failed and cancelled downloads, with **Clear history**. Clearing history never deletes downloaded files.

Status values are **Waiting**, **Resolving**, **Downloading**, **Paused**, **Completed**, **Failed** and **Cancelled**. Download names, filenames, providers, sizes, progress, speed, ETA and status are always shown for each item.

### Automatic manager routing

**Auto (recommended)** is the default manager option for new queue items. When a link is added, the router selects a ready manager for that link and saves the choice and the reason on the item. A manual selection in the **Manager** list or the **Link Resolver** result sheet is an override: the chosen manager is used as-is. Per-row manager selectors remain available for waiting, failed and cancelled items.

The router ranks only managers that are ready for URL handoff. It uses these local facts:

- **Current workload** — unfinished queue items already assigned to each manager; a busy manager scores lower so a batch spreads across equal managers.
- **Resume support** — from each manager's declared capabilities. The **Prefer resume support** preference gives this factor more weight; **Prefer measured speed** gives it less.
- **Recorded provider results** — completed and failed local queue history entries for the same provider or host. Generic labels such as **Other site** match by host only, so history from one host never counts for another host. A compatibility bonus applies only after at least two completed or failed results and is neutral at a 50% success rate; one result is shown as a fact but is not scored.
- **Measured performance** — saved benchmark sessions (valid runs only) or recorded real-download speeds for the same provider. A speed factor is applied only when at least two ready managers each have enough comparable measurements (at least two valid benchmark runs, or at least two recorded real-download speed samples for this provider). The text "speed not compared across managers yet" appears until then. The app never claims one manager is faster from a single run.
- **Capabilities and verification** — untracked managers (FDM and JDownloader LinkGrabber) and managers not live-verified (IDM) score lower than tracked, verified managers. They are still selected when they are the only ready choice, with a clear note.

The selected manager and a short reason list are saved in the item note (`Auto routing selected ...`). If no manager is ready, the item is queued for aria2c with a note to set a program path or choose a manager. Automatic routing never probes a provider and never invents a capability or measurement.

### Queue management and scheduling

- **Add multiple links** — paste many links at once, or add the ready result from the **Link Resolver** page. Each link is resolved in the background, one resolver request at a time, in priority and queue order. Duplicate links in the input, already in the queue or matching a completed history link are skipped and counted; a possible previous file match is added with a duplicate-check note.
- **Order and priority** — drag the handle at the left of a row to reorder it. Priority choices are **High**, **Normal** and **Low**; the scheduler always chooses High before Normal before Low, then follows the queue order you set by dragging. New items default to **Normal** unless you choose another priority in the add section.
- **Per-item manager** — each queued item stores its own manager. The row selector changes the manager for waiting, failed or cancelled items. Changing the manager of a failed item puts it back in Waiting; partial files are cleaned before a different manager starts.
- **Controls** — pause and resume a single item, pause all, resume all paused items, cancel an active/waiting/paused item, remove an item, retry a failed item, restart a completed item, and clear completed items. Restarting a completed download keeps the old file and chooses a new unique filename.
- **Scheduling settings** — maximum simultaneous downloads (1, 2, 3, 4, 5, 6 or 8; default 2), connections per download (1, 2, 4, 8 or 16; default 4), parallel or sequential mode (sequential always runs one download at a time), max active downloads per host (1, 2 or 3; default 1), and priority ordering. The default per-host limit prevents many rapid requests to one hosting provider.
- **Retries** — automatic retry applies only to temporary failures. The retry limit is 0, 1, 2, 3 or 5 (default 2); the retry interval is 5, 10, 30 or 60 seconds (default 10). A 429/rate-limit failure uses twice the configured interval. The retry count is bounded: an item is attempted at most once plus the retry limit, and is then marked **Failed** with a manual-action message. A manual **Retry** starts a fresh bounded cycle. There is no infinite retry loop.

### Queue manager integration

The queue uses documented manager interfaces only. A manager is never marked completed only because it was launched.

| Manager | Queue behavior | Progress and completion | Pause | Resume | Cancel |
| --- | --- | --- | --- | --- | --- |
| **Free Download Manager (FDM)** | Sends the final URL with `fdm.exe "<url>"`. FDM chooses its own folder and filename. | **Not tracked.** The item stays **Downloading** with a note; it is never marked completed automatically. Select **Mark done** to confirm it yourself. | No | No | No; the app marks it cancelled with a note and never closes FDM. |
| **Internet Download Manager (IDM)** | `IDMan.exe /n /d URL /p folder /f name`, with `/q` only when IDM is not already running. Uses IDM's own connection settings. | Monitors the target file and requires the exact expected size plus a stable modification time. If no size is known, a longer stable-file check is used. | No | No | No; marks cancelled with a note that IDM may continue. |
| **aria2c** | `aria2c --no-conf=true --dir --out --split --max-connection-per-server --piece-length=1M --continue=true --auto-file-renaming=false --allow-overwrite=false --auto-save-interval=1 --file-allocation=none --max-tries=1 ... URL`. Owns the process. | Real process exit code plus target file size check. Live progress comes from the target file; preallocated full-size files show at most 99% until verified. | Yes: saves progress safely and stops the process. | Yes: restarts with `--continue=true` and reuses the partial file. | Yes: stops the process and removes partial files when cleanup is on. |
| **JDownloader 2** | After you enable Folder Watch in JDownloader and restart JDownloader once, a `folderwatch` folder appears next to `JDownloader2.exe`; the app then writes a `.crawljob` with folder, filename, chunks and auto-start. Without it, falls back to `JDownloader2.exe -a URL` (LinkGrabber). Never closes or restarts JDownloader. | FolderWatch: monitors the target file like IDM. LinkGrabber fallback: **not tracked**; never marked completed automatically. Select **Mark done** to confirm it yourself. | No | No | FolderWatch: removes the `.crawljob` only if JDownloader has not picked it up; otherwise a note says to remove it in JDownloader. LinkGrabber: not supported. |
| **Motrix** | Documented `motrix` CLI / MDXP bridge: `--json add URL --save-dir ... --connections ... --filename ...`, then `list`, `pause`, `resume`, `remove`. The desktop app must be running; bridge tokens are never read or passed. | Real task status from `motrix --json list`, plus target file size verification. | Yes: `pause` command; a paused task is resumed after a restart by its saved task id when Motrix still lists it. | Yes: continues the same task. | Yes: `remove` command and cleans partial files when cleanup is on. |

Manager notes for the queue:

- **Missing manager** — if a manager is not installed or no valid manual path is found, the item fails with a clear manual-action message and no retry loop. Set the program path in **Speed Benchmark** or **Download Managers** (the queue reads the same manual paths) or choose another manager on the row, then select **Retry**. **Refresh managers** rechecks detection.
- **Connection limit** — passed to aria2c (`--split`, `--max-connection-per-server`), Motrix (`--connections`) and JDownloader 2 FolderWatch (`chunks`). IDM uses its own settings; FDM and JDownloader LinkGrabber do not accept a connection limit.
- **Untracked handoffs** — FDM and JDownloader LinkGrabber cannot report progress or completion. They stay **Downloading** with a clear note; only you can confirm the result in that manager. Check the finished file in FDM or the JDownloader LinkGrabber, then select **Mark done** on the row to record your confirmation (the note says the queue did not verify the file), or select **Cancel** or **Remove**. Pause is not offered for FDM or IDM downloads. For FDM, IDM and JDownloader LinkGrabber, **Cancel** only marks the item **Cancelled** with a note because the manager may keep running; remove the task in that manager if needed. JDownloader's launcher exits with code 1 after forwarding `-a` to an already-running instance. When the launcher output confirms the running instance, the queue adds this note to the item (it appears on the row) and keeps the item in the untracked **Downloading** state. A code 1 exit without that confirmation fails the item. Notes a driver adds during polling are copied to the queue item and saved with the queue state.
- **Preallocation** — a manager may create a full-size target file before the content is complete. For file-monitored managers the queue requires the exact size and a stable modification time, with a longer window for a file that was already full size when first seen. Preallocated files display at most 99% until verification. Managed aria2c/Motrix transfers wait for the manager's own completion state.
- **Actual status** — Motrix uses its task list; aria2c uses process exit code and the saved file; IDM and JDownloader FolderWatch use the target file; FDM and JDownloader LinkGrabber are explicitly untracked. Completion is never inferred from a launch alone.

### Automatic recovery and expired links

1. When a download fails, the queue classifies the error as a temporary error, rate limit, expired/rejected link, missing manager, disk/folder problem, file-integrity problem, sign-in problem or permanent error. The error kind and a user-facing message are saved on the item.
2. **Temporary network failures** (timeouts, connection reset/refused, temporary DNS, HTTP 5xx, aria2c exit codes 2/6/7/29, Motrix/IDM-equivalent messages) are retried only when automatic retry is on and the retry budget is not used. Rate limits wait longer. The user sees a **Download interrupted** notification with the retry count and delay.
3. **Expired or rejected links** (HTTP 401/403/404/410 text, aria2c exit codes 3/22/24/28, signed-link errors) trigger a fresh resolution of the original link when automatic retry and budget allow. A **Download stopped making progress** stall from a file-monitored manager (IDM or JDownloader FolderWatch) uses the same bounded re-resolution path, because those managers cannot report an HTTP rejection; if the fresh link still fails, the item ends as **Failed** with action needed. Manual **Retry** re-resolves the original link whenever the failure was an expired link, sign-in/verification need, resolution failure or file-monitor stall, and reuses the current resolved link for other temporary failures. Resolution is anonymous and uses configured provider API tokens from the environment; it never reads browser cookies. A ready new link replaces the old final URL and is tried again. If the provider now needs browser verification (for example a VikingFile page), the item becomes **Failed** with **Action needed** and a manual-action notification; the queue does not open pages or solve captchas.
4. **Partial files** are kept on pause, temporary failure, final failure, app close and manual retry when safe to resume. aria2c and Motrix continue from the partial file. Cancel and remove clean partial files for processes the app owns when temporary-file cleanup is on. Completed files are never deleted by clearing the queue or history.
5. **Manual intervention** — after the retry limit, or for missing managers, disk/permission errors, integrity failures, sign-in/verification needs and provider failures, the item stays **Failed** with an action-needed note, a **Download failed - action needed** notification, and a visible row error. It is not retried again until you select **Retry** or change the manager.
6. **Resolution failures** — a provider error, missing file, unsupported link or verification requirement produces **Failed** with the provider message and hint. Temporary resolver errors follow the same bounded retry rule.

### Organization, filenames and history

- **Download folder** — choose any writable folder. The folder is created and checked before settings are saved or a download starts. Every output path is resolved and confirmed to stay inside the chosen download folder.
- **Provider folders** — optional **Organize folders by hosting provider** creates safe subfolders such as `VikingFile` or `Google Drive` under the download folder. Provider names are sanitized, and paths are checked for traversal and invalid characters.
- **Duplicate filenames** — the queue checks existing files and other queued output paths before starting. A duplicate becomes `name (1).ext`, `name (2).ext` and so on; existing files are never overwritten. Paths planned for failed or cancelled IDM, JDownloader and FDM items stay reserved while those items remain in the queue, because those managers run outside the app and may still create the file; **Remove** the item to release the reservation. aria2c also runs with `--allow-overwrite=false` and `--auto-file-renaming=false` so a race fails safely instead of overwriting.
- **Automatic filename handling** — resolved filenames are sanitized (invalid characters, reserved Windows names, length limits). If a resolved name is missing, a safe name is derived from the URL. If a filename was renamed to avoid a duplicate, a note on the item explains it.
- **Temporary cleanup** — aria2c control/partial files are removed after verified completion; cancelled aria2c/Motrix tasks remove their partial files when **Delete temporary files on cancel** is on; completed files stay.
- **Download history** — every Completed, Failed (final) and Cancelled item adds an entry to local queue history (up to 100 entries, newest first). Clearing history never touches files.

### Notifications

- Events: **Download started**, **Download completed**, **Download failed** (with action-needed wording when manual intervention is needed), **Download interrupted** (pause, app close, temporary retry), **Download resumed**, and **Queue completed** (when the queue moves from pending/active to all terminal states).
- Preferences: each event has its own checkbox in the **Event feed** section. Choices are saved in queue settings and apply immediately.
- Delivery: the latest event appears in the slim status rule in **Queue monitor**; the last 8 events appear in the **Event feed** section. When the Download Queue page is not visible, the navigation rail shows an unread badge on **Download Queue** (such as `2`); opening the page marks notifications as read. Notifications are in-app only (no Windows toast or sound).

### Queue settings, state and restart recovery

- Queue data folder: `%LOCALAPPDATA%\Universal Download Link Resolver\queue\`. Set `VIKINGFILE_RESOLVER_QUEUE_DIR` to use another folder.
- `settings.json` stores download folder, mode, limits, retry values, provider-folder and cleanup flags, default manager (`auto` or a specific manager), auto routing preference, theme and notification preferences. Unknown or invalid values fall back to safe defaults; old files without these fields load with `auto` and `balanced`.
- `state.json` stores the ordered items and their saved metadata; `history.json` stores terminal history; `notifications.json` stores recent notifications. Writes are atomic (temporary file plus replace). Invalid JSON is ignored safely.
- **On normal close** the worker stops active downloads the app owns safely (aria2c is stopped after saving pieces, Motrix is paused), keeps partial files, marks active items **Paused** with an interruption note, saves state and joins the worker before the window closes. Managers that cannot be paused (FDM, IDM, JDownloader LinkGrabber) get a note that their task may still run; the app never closes those apps.
- **On restart** waiting items continue automatically. Items that were downloading when the app closed (or crashed) are restored as **Paused** with an interruption note and kept partial files; select **Resume** (or **Resume all**) to continue. Items that were resolving restart resolution. Paused Motrix items try to reattach to their saved task id when Motrix still lists it. Completed/Failed/Cancelled items and history are restored.
- **Automatic retry** schedules stay bounded across restart because the retry count is saved.

### Queue safety and limits

- Queue resolution is anonymous: it never reads browser cookies. Provider API tokens from environment variables are used by the resolver when set, and are removed from every download-manager child process environment (`PIXELDRAIN_API_KEY`, `GOFILE_TOKEN`, `MEDIAFIRE_SESSION_TOKEN`, `GOOGLE_DRIVE_API_KEY`, `GOOGLE_DRIVE_ACCESS_TOKEN`, `DROPBOX_ACCESS_TOKEN`, `ONEDRIVE_ACCESS_TOKEN`).
- Logs and notification text never include query strings, cookies, passwords or API tokens; URLs in logs are redacted with `redact_url`, and error text is sanitized. Queue state stores the original and resolved links locally because resume and re-resolution need them; it stores no cookies, passwords or API tokens. Queue files live in your user profile's local app data folder.
- Downloads only use `http://` and `https://` URLs without a username or password. Download folders and output paths are validated, invalid filenames are rejected or sanitized, and existing files are not overwritten.
- Defaults are modest: 2 simultaneous downloads, 4 connections, 1 active download per host, 2 retries with a 10-second interval. There is no infinite retry, no provider rate-limit bypass, and no captcha/paywall/login bypass. The queue only downloads links you own or may download.
- IDs and error text from managers are sanitized; FDM, IDM, JDownloader 2 and Motrix are never closed, restarted or reconfigured by the queue.
- The queue is local and does not send data anywhere except the link requests needed to resolve and download the files you added.

## Getting started and troubleshooting

Read the [User guide](docs/USER_GUIDE.md) for installation, first-time setup, manager setup, hosts and limits, adding and managing links, troubleshooting, known limitations, and privacy and security.

Common fixes:

- **Manager not found:** install it or set its program path in **Speed Benchmark** or **Download Managers**, then select **Refresh detection** (or **Refresh managers** in **Download Queue**).
- **JDownloader FolderWatch missing:** enable **Folder Watch** in JDownloader under **Settings > Extensions**, fully close JDownloader, start JDownloader again once, then select **Refresh detection**. Check that `folderwatch` exists next to `JDownloader2.exe`.
- **Motrix says Node.js was not found:** install Node.js 22 or newer, then select **Refresh detection**. The app checks `PATH` and the standard Node.js install folders.
- **Queue item stays Downloading:** FDM and JDownloader LinkGrabber are untracked. Check the file in that manager, then select **Mark done**, or **Cancel** or **Remove**.
- **Action needed:** the link is a web page, a folder, needs verification, or needs an API token. Use **Open in browser** or **Copy URL**.
- **Download failed:** select **Retry** to resolve the original link again, especially after an expired-link error. See the log folder from the Activity section if the problem continues.

## Logs

- Location: `%LOCALAPPDATA%\Universal Download Link Resolver\logs\app.log`
- Rotation: 1 MB per file, 3 old files kept.
- The **Activity** section shows recent lines. **Open log folder** opens the log folder in File Explorer.
- Query strings and fragments are replaced with `?<redacted>` in logs. Cookie values, passwords, API keys, JWTs, OAuth tokens and session tokens are never logged. MEGA's fragment key is redacted in logs too.

## Provider extensions

Providers live in `vikingfile_resolver/providers/`. Each provider inherits `Provider` (or `ExtensionProvider` for the standard hook flow) and declares:

- An `id`, `name`, `version`, `api_version` and host rules through `HostMatcher` (`exact` and `suffixes`). Host detection is separate from link parsing and resolution.
- `parse_link(url)` and `detect(url)` for local link detection without network calls. `ExtensionProvider` subclasses must implement `parse_link()`.
- `capabilities` (`ProviderCapabilities`) for link detection, metadata, direct download, browser fallback, official API, public access and batch metadata. The UI reads these labels from the registry.
- `credentials()` with one `CredentialSpec` per allowed environment variable. Each name must start with the provider id in uppercase plus `_`, and each spec declares its transport and `allowed_hosts`. `FILEKEEPER_API_KEY` stays reserved.
- `allowed_api_hosts()` for API calls through `ProviderContext.api_request()`, which accepts HTTPS only (loopback HTTP in tests).

During resolution, `ProviderContext.credential()` returns only a credential declared by that provider, and `api_request()` refuses hosts the provider did not declare. `probe()` and `follow_redirects()` keep the same host and credential rules as before. `ExtensionProvider.resolve()` runs `fetch_metadata()`, then `resolve_direct()`, then `browser_fallback()` in order. Existing providers keep their own `resolve()` flow as working examples.

Add a provider with `register_provider(instance)` from `vikingfile_resolver.providers`. Registration checks the extension contract, host detection and credential ownership before the provider joins the registry. The resolver validates detection data and every result before it reaches the UI, wraps unexpected failures as standardized provider errors, and blocks results that contain a credential value. `child_env.clean_child_environment()` removes the declared credential names of all registered providers from child processes.

A new provider needs no resolver or UI edits. Add a test class against a local fixture server, plus a contract check through the registry. The full compatibility and security checks are in `tests/test_provider_extensions.py`.

See [docs/PROVIDER_EXTENSIONS.md](docs/PROVIDER_EXTENSIONS.md) for the full developer guide: a worked example, the `ExtensionProvider` hook flow, `ProviderContext` helpers, declaration and validation rules, error kinds, how to register an extension in code (automatic plugin loading is not included in 2.2.0), and the test checklist.

## Build the executable from source

Requirements: Windows, Python 3.11 or newer, and internet access for the first package install. This project was built with Python 3.15.0, PyInstaller 6.22.3, CustomTkinter 6.0.0 and cryptography 51.0.1.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File build.ps1
```

`build.ps1` creates `.venv` if needed, installs `requirements-dev.txt`, runs the unit tests, then builds `dist\Universal Download Link Resolver.exe` with the spec file. To run the steps by hand:

```powershell
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m unittest discover -s tests
.venv\Scripts\python -m PyInstaller --noconfirm --clean "Universal Download Link Resolver.spec"
```

The spec bundles `assets\app.ico`, `assets\version_info.txt`, CustomTkinter's theme/font files, and cryptography. The download-manager, benchmark and queue modules are collected automatically from the imports in `app.py` and `ui.py`. On Python 3.15 it also bundles `abi3t-compat\python3t.dll`, which cryptography's Rust binding needs; PyInstaller does not find that DLL on its own.

## Tests and diagnostics

```powershell
# 305 unit tests: 142 resolver/provider/extension/analytics, 46 download-manager, 23 benchmark, 27 queue, 24 routing, 13 batch inspector, 22 download tools and 8 clipboard monitor tests
.venv\Scripts\python -m unittest discover -s tests -v

# Optional UI checks (open and close the window automatically)
.venv\Scripts\python tools\ui_smoke.py
.venv\Scripts\python tools\ui_preview.py --out-dir "$env:TEMP\vfr_shots" --live

# Packaged executable: check bundled libraries, providers, benchmark and queue, then resolve one link
"dist\Universal Download Link Resolver.exe" --self-test "$env:TEMP\vfr_selftest.json"
"dist\Universal Download Link Resolver.exe" --resolve "https://vikingfile.com/f/0NIvZlfmqX" "$env:TEMP\vfr_result.json"
```

- **Unit tests:** 130 resolver/provider/extension tests (including DataNodes browser fallback, HTTPS URL upgrade, optional metadata lookup without direct-link calls or key leaks, network-error fallback and mismatched-filecode rejection; FileKeeper detection with zero network requests; BZZHR HTMX flow, browser fallback, header and redirect checks; provider directory key-state checks; provider contract compatibility for all eleven built-ins; extension registration and standard hook flow through the registry; credential isolation and child-env stripping; API host allowlist; result validation and safe internal errors; and Phase 1 public-link regressions), 12 analytics tests (live ETA and snapshots, benchmark manager totals and separation from real history, session comparisons, provider/manager success rates and measured averages, invalid and old queue-history data, peak-speed round trip and queue history recording), 46 download-manager tests (shared security/process helpers plus independent FDM, IDM, aria2c, JDownloader 2 and Motrix tests with fake executables, including Motrix Node.js lookup in standard Windows install folders, Motrix missing-Node detection, the IDM untested label and IDM handoff/queue notes, and JDownloader LinkGrabber exit-code-1 handling that requires running-instance output proof), 23 benchmark tests (local server, throttle/connection gate, summary/fastest rules, config validation, fake-manager engine flows including a preallocated target, failure/hash mismatch/cancel/kept files/safe delete, serialization/CSV/details, store, and a live aria2c full+resume integration test), 27 queue tests (models, filename/path safety, cleanup, error classification, store corruption, scheduler limits, priority, host limit, connection limit and token stripping, pause/resume/cancel/remove/clear/FDM untracked, unmanaged partial-file preservation, bounded temporary retries, attempt history reset on restart/retry/manager change, expired-link re-resolution, provider/resolution failures, missing manager and launch failure, duplicate names and provider folders, preallocated and file-monitored completion, file-monitor stall re-resolution and manual retry, user-confirmed completion for untracked handoffs, driver notes added during polling reaching the item, a real JDownloader driver code-1 note reaching the item through the engine, output-path reservation for cancelled external managers, restart persistence, notification preferences, history, redaction, pause/resume all, manager changes, app-close interruption, and a live aria2c queue download with pause/resume and SHA-256 verification). Total: 195 tests.
- **Routing tests:** 24 tests cover no ready manager, only ready manager, workload spreading, finished items ignored, the one-run speed guard, single-measured-manager guard, two-run benchmark comparison, resume/speed preferences, provider/host history thresholds and generic-label host isolation, neutral 50% history, recorded real speed threshold, untracked and untested ranking with pinned warnings, settings validation, auto routing for added links and resolved links, manual override and fallback.
- **Batch inspector tests:** 13 tests cover local validation and provider grouping, duplicate detection with one online check, unsupported links including inner spaces and bare words, empty input and the 200-link limit, online metadata states (**Ready**, **Action needed**, **Unavailable**, **Unsupported**), hidden unexpected errors, progress events including local validation, cancellation leaving unchecked links not addable, per-host wait slices and cancellation, rate-limit cooldown and hint for both raised errors and failed 429 results, and no resolver calls when online checking is off.
- **Download tools tests:** 22 tests cover URL fingerprints and filename helpers, hash size limits, duplicate findings for batch, queue, downloaded URL and existing file, completed hash history, engine duplicate skipping and flags, completion hash recording and duplicate-content notes, resolved-link duplicate rejection (including a refreshed final URL for a downloaded share link), untracked Mark done recording no hash, previous-file resolve notes, speed-limit sanitizing and settings round trip, aria2c limit command building, engine manager cap and global share split (aria2c only), host health totals, persistence, pruning, corrupt-file handling, error redaction and passive queue health recording, collection validation, deduplication, limits, atomic import capacity check, export/import round trips and batched collection restore.
- **Clipboard monitor tests:** 8 tests cover detection of supported provider links with redacted display (including Pixeldrain query strings, MEGA keys and bare domains), direct file-link detection, ignoring web pages, query-only URLs and bare file names, unrelated or multi-line clipboard text, credentials and over-long text, display shortening, the one-way SHA-256 clipboard fingerprint (stable, length 64, hides the source text, empty for unreadable snapshots), preference round trips with the clipboard flag, strict boolean parsing and corrupt preference fallbacks.
- **Provider extension tests:** 21 tests cover contract compliance and priority order for all eleven built-ins, local detection without network calls, documented capabilities, registration through `register_provider()`, the standard `ExtensionProvider` hooks (metadata, direct download, browser fallback), credential ownership and isolation, API host allowlists, blocked credential leaks in results, detection and metadata validation, safe internal errors, child-environment stripping and the DataNodes/FileKeeper public-link regressions. They resolve a local fixture file from an extension against a loopback server; no third-party file is used.
- **`tools\ui_smoke.py`** passes 35 checks, including the design-look check and the 22 resolver/benchmark checks (Speed Benchmark rows, manual path override, URL handoff, connection-limit label, rejected `Cookie` header, live aria2c benchmark with 2 full + 2 resume runs and live graph and progress samples, comparison matrix, details, settings, history, CSV export, kept-file deletion, close cleanup), 1 Analytics check (benchmark history, real provider/manager history and live queue state), 8 Queue checks (Download Queue controls/six manager choices including auto routing/empty state, multiple links resolving in order with dashboard fields, search and status filter, pause all, drag reorder, resume all, completion/notifications/history, light/dark theme switching with rows preserved, restart completed with a unique filename, notification preferences, clear notifications/history/completed, auto routing recommendation and saved reason), and 1 Batch Inspector check (offline validation of valid, duplicate and unsupported links, provider grouping order, progress, default selection, adding selected links to the queue with auto routing, added markers, and theme rebuild keeping the input and results), and 1 Download Tools check (duplicate check against history, saved hash list, speed-limit saving and validation, collection save/restore/export/import/delete, host health display and clear, and theme rebuild keeping the duplicate text and speed settings), and 1 Clipboard Monitoring check (off by default, silent baseline when enabled, unrelated clipboard text ignored and kept only as a SHA-256 fingerprint, a copied Pixeldrain link shown with its query redacted, Ignore suppression while the clipboard is unchanged and across an unreadable snapshot, a direct link Resolve fills the resolver and starts a resolve without queuing or downloading, the app's own Copy URL closes another link's notice and does not notify, the master switch stops polling and clears in-memory clipboard state, the preference never stores clipboard text, and an Overview theme toggle recolours its static widgets while active and after being hidden).
- **`tools\ui_preview.py`** saves `overview-light.png`, `settings-light.png`, `managers-light.png`, `hosts-light.png`, `history-light.png`, `ready.png`, `benchmark-settings.png`, `benchmark-managers.png`, `benchmark-handoff.png`, `benchmark-details.png`, `benchmark-live.png`, `benchmark.png`, `queue-light.png`, `queue-dark-add.png`, `queue-dark.png`, `overview-dark.png`, `resolver-dark.png`, `benchmark-dark.png` and `settings-tide-dark.png`; with `--live` it also resolves one live VikingFile link and saves `live-page.png`. The Queue screenshots use a local 8 MiB test file at 1.2 MiB/s with three items so the ledger is populated by a real aria2c download; each item has its own URL so the duplicate check accepts all three. It uses one temporary preview folder under the Windows temp directory for logs, benchmark files, queue data, UI preferences and downloads, so screenshots show a neutral download path without a user name; it saves that path as the queue download folder before the window starts and deletes the preview folder when done. The README screenshots are copies of `overview-light.png`, `ready.png`, `benchmark.png`, `benchmark-live.png`, `queue-light.png`, `queue-dark.png` and `overview-dark.png`.
- `--self-test` checks bundled cryptography (AES-GCM), SQLite, CustomTkinter, resolver and browser-choice basics (including Zen Browser), all eleven provider detections in priority order, browser-launch validation, the benchmark runtime (manager registry and capabilities, header allowlist, config validation, CSV column count, and a local benchmark server full + Range request with SHA-256 verification), and the queue runtime (queue modules, manager order, error classification, settings/state store round trip, unique filename and partial-file cleanup), then writes a JSON report.
- `--resolve` resolves one link anonymously (no browser cookies; provider API tokens from the environment are used when set) and writes a JSON result with `provider`, `host`, `state`, `kind`, `download_status`, `filename`, `size`, `content_type`, `final_url`, `redirects`, `message`, `hint` and `notes`. It is a diagnostic mode, not a download manager.
- To run one test group on its own, for example `.venv\Scripts\python -m unittest tests.test_benchmark -v`, `.venv\Scripts\python -m unittest tests.test_provider_extensions -v` or `.venv\Scripts\python -m unittest tests.test_download_managers.IdmAdapterTests -v`.

`tools\ui_smoke.py` and `tools\ui_preview.py` need Pillow from `requirements-dev.txt`. They are developer tools and are not bundled in the executable.

## Project layout

```text
app.py                          Entry point; diagnostics and GUI launch
vikingfile_resolver/
  providers/
    __init__.py                 Provider registry, priority order, registration and local detection
    contract.py                 Extension contract, capabilities, credentials, validators and redaction
    base.py                     Provider and ExtensionProvider bases, ProviderContext, safe API client and probes
    vikingfile.py               VikingFile provider (existing engine)
    pixeldrain.py               Pixeldrain provider
    gofile.py                   GoFile provider
    mediafire.py                MediaFire provider
    google_drive.py             Google Drive provider
    dropbox.py                  Dropbox provider
    onedrive.py                 OneDrive provider
    mega.py                     MEGA provider (public API + local attribute decrypt)
    datanodes.py                DataNodes provider (browser flow + optional file-info API)
    filekeeper.py               FileKeeper provider (browser flow; no API calls)
    bzzhr.py                    BZZHR provider (HTMX download button flow + browser fallback)
  resolver.py                   Shared redirect, range probe, page parsing, expiry, generic fallback
  browser_launch.py             Default-browser launch
  url_safety.py                 URL checks shared by the browser and FDM handoffs
  browser_sessions.py           Consent-scoped Firefox, Zen Browser and Chromium cookie reader
  child_env.py                  Removes provider tokens from every child process environment
  fdm.py                        FDM discovery and URL handoff
  download_managers/
    __init__.py                 Manager registry, detection, manual paths, send_with_manager
    base.py                     Shared task/result types, URL/header/filename checks, process driver
    fdm.py                      FDM (URL handoff only)
    idm.py                      Internet Download Manager CLI
    aria2.py                    aria2c CLI
    jdownloader.py              JDownloader 2 FolderWatch / LinkGrabber
    motrix.py                   Motrix CLI (MDXP bridge)
  benchmark_server.py           Local loopback test-file server, throttle, Range, connection gate, stats
  benchmark.py                  Benchmark engine, full/resume trials, SHA-256, summaries, fastest rule, CSV/details
  benchmark_store.py            history.json / settings.json and safe kept-file deletion
  theme.py                      Graphite & Ember palettes, accents, retint helpers, Relay mark, UI preferences
  clipboard_monitor.py          Optional clipboard link detection, supported-link check and redacted display
  ui_kit.py                     Shared panel, section header, tag, button and empty-state helpers
  catalog.py                    Real provider configuration and manager detection directory
  benchmark_panel.py            Speed Benchmark UI: control, live speed/progress, comparison matrix, managers, handoff, details, history
  analytics.py                  Pure analytics from recorded benchmark sessions and queue history
  analytics_panel.py            Analytics UI: live values, benchmark/provider/manager totals and session comparison
  batch_inspector.py            Batch validation, provider grouping, duplicates, online metadata checks, pacing and cancellation
  batch_inspector_panel.py      Batch Link Inspector UI: input, progress, summary, grouped rows and add-to-queue
  duplicates.py                 Offline duplicate checks, URL fingerprints, filename hints and SHA-256 helpers
  host_health.py                Passive host health totals and health.json storage
  collections.py                Named download collections, validation and collections.json import/export
  download_tools_panel.py       Compatibility facade for the Download Tools page import path
  download_tools/
    __init__.py                 Package export for DownloadToolsPanel
    base.py                     Shared helpers, constants and widget builders
    duplicates_section.py       Duplicate check and saved file-hash section
    bandwidth_section.py        Bandwidth Controller section
    collections_section.py      Download Collections section
    health_section.py           Host Health Monitor section
    panel.py                    DownloadToolsPanel layout and lifecycle
  routing.py                    Evidence-based automatic manager routing (workload, capabilities, history, benchmarks)
  queue_models.py               Queue items, settings, notifications, history, safe filenames, paths and cleanup
  queue_store.py                Queue settings.json / state.json / history.json / notifications.json
  queue_drivers.py              Queue manager drivers: FDM, IDM, aria2c, JDownloader 2 and Motrix
  queue_engine.py               DownloadQueue worker: scheduler, tracking, retry, recovery, persistence
  queue_panel.py                Download Queue UI: monitor, ledger rows, drag order, settings, notifications, history
  overview_panel.py             Overview dashboard: telemetry, live speed chart, active items, recent files, managers, hosts
  info_panels.py                Download Managers, Supported Hosts, History and Settings pages
  logging_setup.py              Rotating log file and UI log queue
  models.py                     Result, state and error types
  domains.py                    VikingFile domain allowlist
  ui.py                         CustomTkinter shell: navigation rail, topbar, Link Resolver page, theme wiring
tests/
  test_providers.py             One test class per provider + registry and API safety
  test_provider_extensions.py   Provider contract, extension flow, isolation, validation and Phase 1 regressions
  test_resolver.py              Shared resolver tests (also used by the VikingFile provider)
  test_cookies.py               Cookie reader tests
  test_fdm.py                   FDM discovery and handoff tests
  test_browser_launch.py        Browser launch tests
  test_logging.py               Logging tests
  test_download_managers.py     46 download-manager and shared safety/process tests
  test_benchmark.py             23 benchmark server, engine, store, CSV and live aria2c tests
  test_queue.py                 27 queue model, store, driver, engine and live aria2c tests
  test_analytics.py             12 live, benchmark, history, provider/manager and model analytics tests
  test_routing.py               24 automatic manager routing, settings and engine tests
  test_batch_inspector.py      13 batch validation, grouping, metadata, progress, cancellation and pacing tests
  test_download_tools.py       22 duplicate, hash, speed-limit, host-health and collection tests
  test_clipboard_monitor.py    8 clipboard link detection, fingerprint and preference tests
tools/                          Icon generator, UI smoke and preview helpers
assets/                         app.ico and Windows version resource
docs/                           Screenshots, USER_GUIDE.md, PROVIDER_EXTENSIONS.md and PRE_RELEASE_CHECKLIST.md
Universal Download Link Resolver.spec   PyInstaller one-file, windowed build
build.ps1                       One-command build
requirements.txt                Runtime dependencies
requirements-dev.txt            Build and developer tools
```

## Verification notes and limits

Checked while building version 2.2.0:

- All **305 unit tests** pass in the current suite: 130 resolver, provider, extension, cookie, FDM, logging and browser-launch tests; 12 analytics tests; 46 download-manager tests; 23 benchmark tests; 27 queue tests; 24 routing tests; 13 batch inspector tests; 22 download tools tests; and 8 clipboard monitor tests.
- Download-manager tests cover the shared registry, URL/header/filename checks, token-environment stripping (including case variants and the actual FDM child `env`), part-file byte measurement, process-driver control and every manager independently: FDM handoff-only behavior and manual Mark done note, IDM command building and running-app handling (with the untested label in display names, handoff notes, benchmark notes and queue notes), aria2c command and resume flags, JDownloader 2 FolderWatch and LinkGrabber fallbacks (exit code 1 is accepted only with running-instance output proof; other code 1 exits and other codes fail; setup hints mention the restart), and Motrix CLI/shim/task/resume handling plus Node.js lookup in standard Windows install folders and missing-Node detection. IDM, JDownloader 2 and Motrix tests use fake executables and local test folders; they do not require those apps to be installed.
- Benchmark tests cover the local server (deterministic test file, HEAD/GET/Range/416/404, shared throttle, connection gate returning 503, live-speed sampling), config validation, summary and fastest rules, engine flows with fake managers (fastest selection, full + resume, a preallocated full-size target receiving real server data, failure, hash mismatch with cancel, cancel, kept files and safe deletion including refusal to delete the downloads root), serialization, CSV and details, history/settings store, and a live aria2c integration test with full and resume runs.
- Queue tests cover settings/store round trips and corrupted JSON, safe filenames and destinations, unique filenames, cleanup helpers and unmanaged partial preservation, the error-classification table, multiple queued links with simultaneous/sequential/host/connection limits and priority, different managers per item, pause/resume/cancel/remove/clear/restart, FDM untracked handoff, bounded temporary retries and retry-off behavior, expired-link re-resolution and final action-needed failure, file-monitor stall re-resolution with automatic retry and manual retry, user-confirmed completion for untracked handoffs, output-path reservation after cancelling an external manager, provider and resolution failures, missing manager and launch failures, duplicate filenames with provider folders, file-monitored and preallocated completion checks, restart restoration of queued and interrupted downloads, notification preferences, history, log and state redaction, pause/resume all, manager changes for waiting/failed items, and a live aria2c queue download with pause, resume and SHA-256 verification.
- Download tools tests cover duplicate URL normalization (fragment and host case), batch/queue/history/existing-file findings, saved SHA-256 history and the 128 MiB hash cap, engine duplicate skipping and previous-file notes, completion hash recording and duplicate-content notes, refreshed-final-URL blocking for a downloaded share link, untracked Mark done recording no hash, aria2c speed-limit commands, global share and manager cap behavior (aria2c only), host health totals, persistence, pruning, corrupt-file handling, error redaction on record and load, passive queue recording, collection validation, local save, deduplication, limits, atomic import capacity checks, export/import round trips and batched engine restore of collection entries with manager and priority. Duplicate checks, collections and host health run locally; host health never probes providers and records queue resolutions only.
- `tools\ui_smoke.py` passes all **34 checks**: the 22 resolver/benchmark checks (Speed Benchmark rows, FDM as handoff-only, manual path override, URL handoff stub with the connection-limit label, rejected `Cookie` header, start-without-manager rejection, live aria2c 4 MiB @ 2 MiB/s with 2 connections and 2 repeats verified, live graph and progress samples, dashboard, detailed results, settings, history with an unknown saved fastest id, CSV export, kept-file deletion and window-close waiting for benchmark worker cleanup), 1 Analytics check (benchmark history, real provider/manager history and live queue state), 8 Queue checks (Download Queue controls/six manager choices including auto routing/theme toggle/empty state, multiple links resolving in order with dashboard fields, search and status filter, pause all, drag reorder, resume all, completion dashboard/notifications/history, light and dark theme switching with rows preserved, restart completed with a unique filename, notification preferences, clear notifications/history/completed, auto routing recommendation and saved reason) and 1 Batch Inspector check (valid, duplicate and unsupported links, provider group order, progress, addable selection, add selected to queue, added markers and theme rebuild), and 1 Download Tools check (duplicate check against completed history, saved hash list, speed-limit validation and saving, collection save/restore/export/import/delete, host health display and clear, and theme rebuild keeping the duplicate text and speed settings), and 1 Clipboard Monitoring check (off by default, silent baseline when enabled, unrelated clipboard text ignored and kept only as a SHA-256 fingerprint, a copied Pixeldrain link shown with its query redacted, Ignore suppression while the clipboard is unchanged and across an unreadable snapshot, a direct link Resolve fills the resolver and starts a resolve without queuing or downloading, the app's own Copy URL closes another link's notice and does not notify, the master switch stops polling and clears in-memory clipboard state, the preference never stores clipboard text, and an Overview theme toggle recolours its static widgets while active and after being hidden).
- The redesigned UI was reviewed in screenshots for Overview (light and dark), Link Resolver (light and dark), Download Queue (light and dark), Speed Benchmark (control, managers, handoff, details, live trace and finished comparison matrix, light and dark), Download Managers, Supported Hosts, History and Settings (including the Tide accent in dark). The Batch Inspector was also reviewed in populated screenshots at 1320×900 and 1020×680 with grouped rows. The Download Tools page was reviewed in populated screenshots at 1320×900 and 1020×680 with all eleven navigation items, plus scrolled views of the bandwidth, collections and host health sections. The Settings **02 / Clipboard Monitoring** section and the clipboard notice under the top bar were reviewed in screenshots at 1320×900 and 1020×680 in light and dark themes, including the redacted query string. The live preview ran real aria2c for the benchmark (full runs averaged about 1.9 MiB/s, peaked at 2.12 MiB/s, final SHA-256 matched, fastest not identified with one manager) and for the queue (a local 8 MiB file at 1.2 MiB/s; three queued items; live progress, speed, ETA and completing/downloading/waiting rows).
- The live VikingFile link `https://vikingfile.com/f/0NIvZlfmqX` resolved to the expected verification page, filename `PPSA14376.exfat` and listed size `6.03 GB (as listed by VikingFile)`.
- **December 22 build, superseded by the December 23 rebuild below:** the rebuilt executable `dist\Universal Download Link Resolver.exe` (20,462,879 bytes, 19.5 MiB, SHA-256 `ad800b44d9f6bd6cf8885d7813ef48804a61235bbd4c9225d4e73504c4b0bc18`) has file and product version 2.2.0 and includes the open-sheet UI pass. In a clean-folder stripped-environment run it passed `--self-test` with all eight checks (version 2.2.0, `frozen=true`, including `providers`, `benchmark` and `queue`), resolved a local loopback file through `--resolve` (`ready`, `demo.bin`), and opened a window titled **Universal Download Link Resolver** that showed the new Overview layout. The bundle includes the open-sheet UI modules (`ui_kit`, `overview_panel`, `info_panels`, `catalog`, `theme`), both new providers and the new Relay icon; `PIL` stays excluded. No release folder was changed and nothing was pushed.

Local rebuild (December 26, 2026):

- **Rebuilt executable with the four design looks:** `dist\Universal Download Link Resolver.exe` is 20,708,895 bytes (19.7 MiB), SHA-256 `fade91706142ff53a9998903141dad4333593136b38c9a79ea60bf0921da323d`. It was built from the current source with PyInstaller 6.22.3 on Python 3.15.0 after all 305 unit tests passed. The archive holds the look labels and navigation helpers in the bundled `theme` and `ui` modules and no `PIL` or `_imaging` entries. In a copied clean folder with a stripped environment, `--self-test` passed all 8 checks (version 2.2.0, `frozen=true`), and the packaged GUI started and stayed up, writing its log only to the isolated folder. At that point the rebuild had changed `dist\` only; the same executable is published below as `v2.2.0-pre.3` (see **Pre-release publication (December 26, 2026)**).

Pre-release publication (December 26, 2026):

- **v2.2.0-pre.3 is published on GitHub:** [Universal Download Link Resolver v2.2.0-pre.3](https://github.com/Dabinthemansion/universal-download-link-resolver/releases/tag/v2.2.0-pre.3), release id `498869669`, marked **Pre-release**, published `2026-12-26T21:18:32Z`. Local annotated tag `v2.2.0-pre.3` (tag object `128fa3ccca89f40cdce1e4aad93c5ba88eb37061`) points to commit `bc9a58ed68188ccba5704aa0d5dd956966a2e240` (short `bc9a58e`) on branch `pre-release/v2.2.0`. Only the tag was pushed to `origin`; no branch was pushed.
- **Published assets:** `Universal.Download.Link.Resolver.exe` (label `Universal Download Link Resolver.exe`), 20,708,895 bytes, SHA-256 `fade91706142ff53a9998903141dad4333593136b38c9a79ea60bf0921da323d`; `universal-download-link-resolver-2.2.0-pre.3-source.zip`, 10,575,284 bytes, SHA-256 `00ee6edbd7eec519ee20212e10c21102177e6f3733b5a3f510aa5d9854134743`; `SHA256SUMS.txt`, 225 bytes, SHA-256 `cc7747b2dffdc6307311de7bc06dff361365927df42b02eea5bf535b87639af4`.
- **What the release contains:** the four selectable looks (Liquid Ember, Aurora Deck, Tide Glass, Prism Command) beside Classic, the BZZHR provider (eleventh host), and the Overview Active Queue fix (a failed item no longer counts toward queue-wide completion, and overall progress stays below 100% until every item is completed), on top of `v2.2.0-pre.2`. The source ZIP was built from tag `v2.2.0-pre.3` and holds the same 106 files as the tagged tree, including the four concept images in `docs/redesign/`. The README screenshots still show the `v2.2.0-pre.2` Classic interface.
- **Publish checks:** the public release notes match `release/v2.2.0-pre.3/PRE_RELEASE_NOTES.md`; all three public asset downloads match the local files byte-for-byte; the release is marked **Pre-release**, and the release page returned HTTP 200. Remote branches `main` and `pre-release/v2.2.0` stay at `cde793c2`, the `v2.2.0-pre.1` and `v2.2.0-pre.2` tags and releases are unchanged, and GitHub has no stable `v2.2.0` tag or release. The local `v2.2.0` tag and `main` branch stay at `9dab9b4`.
- **Release folder:** `release/v2.2.0-pre.3/` (ignored by git) holds the executable, source ZIP, notes, publish instructions (`GITHUB_PUBLISH.md`, which records the published status) and checksums. `SHA256SUMS.txt` uses the spaced name `Universal Download Link Resolver.exe`; GitHub shows the executable asset as `Universal.Download.Link.Resolver.exe`.
- **Documentation after the tag:** this record, the checklist entry and `release/v2.2.0-pre.3/GITHUB_PUBLISH.md` were written after the tag was pushed. They do not move the tag, the release assets or the remote branches. The README and checklist inside the source ZIP are the versions from the tagged commit, so that README still names `v2.2.0-pre.2` as the current pre-release; this README holds the `v2.2.0-pre.3` record.

Pre-release publication (December 24, 2026):

- **v2.2.0-pre.2 is published on GitHub:** [Universal Download Link Resolver v2.2.0-pre.2](https://github.com/Dabinthemansion/universal-download-link-resolver/releases/tag/v2.2.0-pre.2), release id `495488806`, marked **Pre-release**, published `2026-12-24T01:48:32Z`. Local annotated tag `v2.2.0-pre.2` (tag object `abb7dc0256deff8a9c77611008296a3d6ecf51e2`) points to commit `4159820d748ad4d7424215c31bc00ac113ebfa47` (short `4159820`) on branch `pre-release/v2.2.0`. Only the tag was pushed to `origin`; no branch was pushed.
- **Published assets:** `Universal.Download.Link.Resolver.exe` (label `Universal Download Link Resolver.exe`), 20,671,096 bytes, SHA-256 `3c7b58ee3abcdfe0c62b8529a8e470367254e51f54e455d07fa332bd1bb5d5a4`; `universal-download-link-resolver-2.2.0-pre.2-source.zip`, 921,679 bytes, SHA-256 `35bc6dce8172bc1f1679ba7093ba6d89d0e95fb2ff6f6ffc68037c9955e3e855`; `SHA256SUMS.txt`, 225 bytes, SHA-256 `e81ec649ed4760f0261210879e67c5d6bdc82b259fbaee21b21407a0b8019286`.
- **Publish checks:** the public release notes match `release/v2.2.0-pre.2/PRE_RELEASE_NOTES.md`; all three public asset downloads match the local files byte-for-byte; the release is marked **Pre-release**, and the release page returned HTTP 200. Remote branches `main` and `pre-release/v2.2.0` stay at `cde793c2`, the `v2.2.0-pre.1` tag and release are unchanged, and GitHub has no stable `v2.2.0` tag or release. The local `v2.2.0` tag and `main` branch stay at `9dab9b4`.
- **Release folder:** `release/v2.2.0-pre.2/` (ignored by git) holds the executable, source ZIP, notes, publish instructions (`GITHUB_PUBLISH.md`, which records the published status) and checksums. `SHA256SUMS.txt` uses the spaced name `Universal Download Link Resolver.exe`; GitHub shows the executable asset as `Universal.Download.Link.Resolver.exe`.

Pre-release checks on branch `pre-release/v2.2.0` (December 23, 2026 — Phases 6–8):

- **Unit tests:** all **296 tests** passed (module counts above). The provider modules ran separately: 44 provider tests, 21 provider-extension tests and 24 resolver tests, all OK.
- **UI smoke:** `tools\ui_smoke.py` passed all **34 checks** with an isolated `LOCALAPPDATA` and `VIKINGFILE_RESOLVER_UI_DIR`, and printed `UI_SMOKE_OK`.
- **Rebuilt executable:** `dist\Universal Download Link Resolver.exe` is 20,671,096 bytes (19.7 MiB), SHA-256 `3c7b58ee3abcdfe0c62b8529a8e470367254e51f54e455d07fa332bd1bb5d5a4`. It was built from the current source with PyInstaller 6.22.3 on Python 3.15.0. In a copied clean folder with a stripped environment (system `PATH` only, empty Program Files folders, separate app-data folders): `--self-test` passed all 8 checks (version 2.2.0, `frozen=true`), `--resolve` on a local loopback file returned **ready** with `phase8-clean.bin` and `256.00 KB (262,144 bytes)`, and the GUI started and stayed up, writing its log only to the isolated `LOCALAPPDATA` folder. An archive scan found the new modules (`clipboard_monitor`, `download_tools.panel`, `analytics_panel`, `providers.datanodes`, `providers.filekeeper`) and no `PIL` or `_imaging` entries. This rebuild changed `dist\` only; `release/v2.2.0/` and `release/v2.2.0-pre/` were not changed.
- **Providers:** all ten built-ins were detected locally in priority order (`vikingfile`, `pixeldrain`, `gofile`, `mediafire`, `google_drive`, `dropbox`, `onedrive`, `mega`, `datanodes`, `filekeeper`) and every provider test class passed against local fixtures. A live anonymous check of `https://vikingfile.com/f/0NIvZlfmqX` returned **Action needed** (the verification page) with filename `PPSA14376.exfat` and listed size `6.03 GB (as listed by VikingFile)`. The other eight providers' API success paths were tested with local fixtures only; no real accounts or tokens were used.
- **Download managers:** detection reported FDM, aria2c, JDownloader 2 and Motrix ready; IDM is not installed and stays labelled untested. All 46 download-manager tests passed, and the live aria2c benchmark test (full + resume) passed in the suite. A separate live local queue run with aria2c (4 MiB at a 2 MiB/s cap, 2 connections) paused at 1,048,576 bytes with the partial file kept, restored the paused item after the queue engine was closed and reopened, resumed, completed with SHA-256 matched, and left no `.aria2` file. A 404 link failed with a clear error; manual **Retry** re-queued it and it failed again with the retry note. The Motrix benchmark, Motrix queue pause/resume, FDM handoff and JDownloader handoff were not covered in that first pass; they were re-run later the same day against commit `d855c86` (see the next bullet).
- **Download manager live re-run (later on December 23, 2026, against commit `d855c86`):** run from source with local loopback files only; Motrix 2.7.1 (`@motrix/cli` 0.5.0), FDM 6.37.0.7199 and JDownloader 2 (2.0.261130, build revision 50639) were started for the checks and closed afterwards, with no test processes left.
  - **Motrix benchmark** (4 MiB at 2 MiB/s, 2 connections, 2 repeats): 2/2 full runs completed and verified (2.37 s and 2.34 s; 1.68 and 1.71 MiB/s; peak 2.12 MiB/s; 2 connections) and 2/2 resume runs measured and verified (resumed from 2,359,296 bytes; 1.07 s and 1.12 s; 1.63 and 1.56 MiB/s; one Range request each); temporary files were deleted. The four completed benchmark tasks stayed in Motrix's task list, as documented, and were removed afterwards (0 test tasks left).
  - **Motrix queue pause/resume** (4 MiB at 1 MiB/s, 2 connections): paused at 1,048,576 bytes reported, with a `.motrix` part file of 1,179,648 bytes unchanged across 0.8 s; resumed the same task and completed at 4,194,304 bytes with SHA-256 matched, the part file removed and the history entry **Completed**; task removed afterwards (0 test tasks left).
  - **FDM handoff:** one 1 MiB handoff started a new `fdm.exe` process; the item stayed untracked in **Downloading** and **Mark done** moved it to **Completed** and history; the test-started FDM process was closed.
  - **JDownloader handoff:** one 1 MiB handoff used the LinkGrabber `-a` path (no `folderwatch` folder). With JDownloader running, the launcher logged "existing jD instance found!" and "Send parameters to existing jD instance and exit", exited with code 1, and the queue showed its "already running ... forwarded the link" note; the running instance logged `Incomming Message: [-a, http://127.0.0.1:<port>/benchmark/vfr-phase8-jdownloader-handoff.bin]`. The item stayed untracked in **Downloading** and **Mark done** moved it to **Completed** and history. The JDownloader link was not confirmed or downloaded, and FDM is untracked, so neither handoff verified a file.
- **Analytics:** the 12 analytics tests passed. A report built from the live queue history above showed aria2 with 3 entries, 1 completed and 2 failed, 1 measured time, average speed about 1.27 MiB/s and peak about 1.90 MiB/s. A controlled live snapshot (1 MiB total, 50% done, 1.25 MiB/s average) returned 50.0% and a 0.40 s ETA.
- **Provider extensions:** the 21 provider-extension tests passed, including a fake extension registered at runtime that read metadata with a Bearer token and resolved a local fixture file through the loopback server, browser fallback, credential isolation, API host allowlist, blocked result leaks, validation of bad detections, metadata and results, safe internal errors, and child-environment stripping.
- **Credential and URL redaction:** a live local queue and resolve run used fake `PIXELDRAIN_API_KEY` and `GOOGLE_DRIVE_API_KEY` values and a URL with `?token=...`. A scan of every file in the isolated app-data, log, benchmark and queue folders found no API key value; the query token was absent from the logs and host health file. Queue state keeps the user's pasted URL by design.
- **Dependency audit:** `pip-audit -r requirements.txt` reported **No known vulnerabilities found**. `pip-audit -r requirements-dev.txt` reported `pillow 13.0.0` with `CVE-2026-137940` and no fix version; Pillow is a developer-tool dependency only and is excluded from the executable.
- **Release protection at that point:** during the December 23 checks, no tag, release folder or remote repository was changed. The rebuilt executable stayed local to `dist\` (ignored by git). The December 24 publication is recorded above.

Pre-release checks on branch `pre-release/v2.2.0` (December 22, 2026):

- **Clean-folder simulation (not a clean Windows VM):** No separate clean Windows 11 machine or virtual machine was available. The final packaged executable was copied to an empty folder and run with a stripped environment (no project path, no Node.js on `PATH`, empty Program Files folders, and separate local app-data, roaming and profile folders). `--self-test` passed all 8 checks, `--resolve` on a local test file returned **ready** with the expected filename and size, the window opened, and the app wrote its log only to the isolated app-data folder. This checks that the single-file executable does not need project files, Python, or Node.js to start and resolve. It does not replace a real clean-machine test with download managers installed; do that before a stable release.
- **Missing-manager messages:** With the same empty environment and registry detection off, all five managers reported clear "was not found on this computer" messages. Motrix with a CLI shim but no Node.js reports a missing-Node setup message and is disabled. JDownloader without `folderwatch` reports that Folder Watch must be enabled and JDownloader restarted once. IDM is labelled **Untested in this release**.
- **Security review:** `pip-audit -r requirements.txt` reported no known vulnerabilities for the pinned runtime dependencies. `pip-audit -r requirements-dev.txt` reports `pillow 13.0.0` with `CVE-2026-137940` and no fix version. Pillow is used only by the developer icon tool (`tools/make_icon.py`), not by the app; `PIL` is excluded from the PyInstaller bundle, and the rebuilt executable was scanned to confirm that Pillow code is not bundled. Update Pillow when a fixed version is released before using the icon tool on untrusted images. Source scans found no personal names, development-machine paths or project IDs in tracked files, the executable or the source ZIP. Review of logging, URL handling, token stripping, header allowlists, cookie scope, queue storage and temporary files matched the existing redaction and safety tests; no security check was weakened. Release publish instructions in the new pre-release folder use placeholders instead of a local user path.
- **Manager retest:** aria2c 4 MiB at 2 MiB/s, 2 connections, 2 repeats: 2/2 full runs verified and 2/2 resume runs verified (full average 1.94 MiB/s). Motrix under the same conditions: 2/2 full runs verified and 2/2 resume runs verified (full average 1.69 MiB/s). The four Motrix test tasks were removed afterwards. A live queue run with aria2c paused at 1,523,712 bytes, resumed, completed with SHA-256 matched, and a 404 link failed cleanly with an action-needed message and history entry.
- **Release protection:** The original tag `v2.2.0` (commit `9dab9b4`) and every file in `release/v2.2.0/` were left unchanged. Pre-release files use a separate folder and tag.

Download manager live verification (Windows 11, December 22, 2026):

- **Installed managers:** Free Download Manager 6.37.0.7199, aria2c 1.37.0, JDownloader 2 (2.0.261130, build revision 50639) and Motrix 2.7.1 with Node.js 26.15.1 and `@motrix/cli` 0.5.0. IDM was excluded and is not installed. The live tests used local files served by the built-in benchmark server on `127.0.0.1`; no third-party file was downloaded.
- **aria2c:** benchmark 4 MiB at 2 MiB/s with 2 connections and 2 repeats: 2/2 full runs completed with SHA-256 verified, average 1.93 MiB/s; 2/2 resume runs measured and verified. Queue downloads, pause/resume and completion with SHA-256 verification also passed.
- **Motrix:** benchmark 4 MiB at 2 MiB/s with 2 connections and 2 repeats: 2/2 full runs completed and verified, average 1.72 MiB/s, peak 2.125 MiB/s; 2/2 resume runs measured and verified. Queue download (4 MiB at 1 MiB/s) paused at 1,048,576 bytes through the CLI, resumed the same task, reached **Completed** and matched SHA-256. The Motrix task created by the test was removed afterwards.
- **JDownloader 2 FolderWatch:** verified in an isolated copy of the installed JDownloader build with the official FolderWatch add-on, because the running JDownloader was not restarted. Queue download (4 MiB at 2 MiB/s) created a `.crawljob`, JDownloader moved it to `folderwatch\added`, downloaded the file, the queue detected the file and marked it **Completed**; SHA-256 matched. Benchmark (4 MiB, 1 repeat): 1/1 completed and verified, 17.8 s (average 0.225 MiB/s including JDownloader crawl/start delay), peak 2.125 MiB/s; resume is not supported. FolderWatch becomes active after JDownloader restarts; while the running JDownloader has no `folderwatch` folder, the app uses the LinkGrabber fallback.
- **JDownloader 2 LinkGrabber fallback (running installed JDownloader):** queue handoff forwarded the link with `JDownloader2.exe -a URL`; the launcher reported "existing jD instance" and exited with code 1. The queue matched the running-instance output, copied the code-1 note to the item, kept it untracked in **Downloading**, and **Mark done** worked. JDownloader stayed open. A fake launcher with code 1 and no running-instance output fails the item in the unit tests.
- **FDM:** queue handoff sent the URL; the item stayed untracked in **Downloading** and **Mark done** worked. FDM stayed open. FDM correctly refuses benchmark runs because it has no unattended test interface.
- **Fixes found by live testing and review:** Motrix now finds Node.js in the standard Windows install folders even when it is not on `PATH` and when environment keys are upper-case; the JDownloader queue driver accepts the launcher exit code 1 only when the launcher output proves a running instance; notes a driver adds during polling now reach the queue item and its saved state.

Not checked, and worth knowing:

- **December 23 pass limits.** The later December 23 live re-run covered the Motrix benchmark (2 full + 2 resume runs), Motrix queue pause/resume, one FDM handoff and one JDownloader LinkGrabber handoff from source. It did not confirm the link in JDownloader's LinkGrabber or download it, and FDM handoffs are untracked, so neither handoff verified a file. Only VikingFile and a local direct link were checked live against provider answers on December 23; the other provider flows rely on local fixture tests. The frozen executable's live queue and benchmark were exercised from source and with local engines, not driven through the packaged window.
- **IDM was not tested live.** IDM is not installed on this computer. Its command building, running-app handling and file monitoring are covered by unit tests with fake executables and temporary files only. The app labels IDM **Untested in this release** in the manager status, **not live-tested** in its capability line, **Internet Download Manager (untested)** in Download Queue manager menus and rows, and adds untested notes to IDM handoff and queue items.
- **JDownloader FolderWatch was not activated inside the already-running JDownloader.** FolderWatch requires a JDownloader restart, and the live FolderWatch checks used a separate copy of the same JDownloader build and official add-on. The running JDownloader stayed open and was tested through the LinkGrabber fallback. After JDownloader restarts with the add-on enabled, the `folderwatch` folder should appear next to `JDownloader2.exe` and the app will switch to FolderWatch mode.
- **FDM is untracked by design.** Its documented CLI takes a URL only. A queued FDM item stays **Downloading** with a note and is never marked completed automatically; cancel only marks it cancelled locally. The live check used the queue handoff; the Link Resolver **Open in FDM** button was not clicked separately.
- **The packaged executable's live queue and benchmark were not driven through its window.** The packaged `--self-test` verifies that the queue modules, manager order, error classification, store, unique filenames, cleanup and benchmark modules are bundled and working; live queue and benchmark runs and UI interactions were verified from source with `tools/ui_smoke.py` and direct engine calls.
- **Only local links were used for manager tests.** Multi-link scheduling, interruption, expired links, provider failure, missing managers, simultaneous limits and restart persistence were tested with fake drivers and a local server plus live local-server manager downloads. Downloading from real third-party hosts through the queue depends on the same resolver and host rules; no third-party file was downloaded during these checks.
- **Batch Link Inspector online checks were not run against live provider hosts in this pass.** Engine tests use fake resolvers only; the UI smoke uses offline local validation. Online mode reuses the existing resolver, one link at a time, with a per-host pause and a short cooldown after a rate-limit reply. It does not read browser cookies, so links that need sign-in can show **Action needed**. A batch can stop part way, and links left as **Not checked** cannot be added until you inspect again.
- **Clipboard monitoring was not used to start a live provider download.** The UI smoke uses real Windows clipboard text with a copied Pixeldrain link and a direct local demo file: detection, redaction, Ignore, Resolve and the master switch are covered, and Resolve uses the same Link Resolver path tested above. A live provider download started from the notice was not run.
- **Real provider accounts and tokens were not used.** GoFile, MediaFire, Google Drive, Dropbox and OneDrive authenticated flows, Pixeldrain API-key flows, and the live API success paths for Pixeldrain, GoFile and MEGA were checked only against local fixture tests. Real API responses can change; each provider has clear error handling and hints.
- **Token-dependent downloads cannot be handed to a manager.** When a provider's download server needs the account token and does not redirect to an anonymous signed URL, the app reports **Action needed** instead of ready, because download managers and the browser never receive API tokens. Open the link in the browser instead.
- **MEGA real links were not downloaded.** The decrypt and metadata flow is tested with synthetic AES-CBC data. MEGA downloads open in the browser; FDM is disabled for MEGA by design.
- **No real signed-in VikingFile account was used.** Real Zen cookies were not read during these checks; the app reads them only after you tick the sign-in option and approve the consent dialog. Chromium `v20` app-bound cookies are not readable by design.
- The app does not solve Cloudflare Turnstile. A free VikingFile page stops at the HTML web page / Action needed state until a browser completes verification and provides a direct link.
- The executable is unsigned. Code signing was not set up.

BZZHR provider addition (December 24–25, 2026, source run after the `v2.2.0-pre.2` tag):

- **Tests:** 9 new BZZHR tests cover the HTMX flow, header and redirect checks, the primary button and old `/download` path, a relative redirect, a same-page redirect, Cloudflare browser-check fallback on the share page and on the download button, missing and inactive files from both requests, a reply without a redirect, a web-page probe result, a failed probe, a generic site title, a download button on another host, and non-file links with no network call. All **305 unit tests** pass (see **Tests and diagnostics**), `tools\ui_smoke.py` passed all **34 checks** at that point (the current suite has 35 checks), and the source `--self-test` passes all 8 checks with all eleven provider detections.
- **Live check (source run):** `https://bzzhr.to/hj3zygfdybru`, `https://bzzhr.co/hj3zygfdybru` and `https://buzzheavier.com/hj3zygfdybru` returned **Ready** with the same file: `broken_hierarchy-0.2.0-pc.zip`, `106,325,809` bytes, `application/zip`, a one-byte range request answered with HTTP 206, and a signed final URL on `ts.<host>`. A missing ID (`https://bzzhr.co/doesnotexist999x`) returned the plain not-found error. Only the share page HTML, the button redirect and a one-byte range request were fetched; no file was downloaded. Cloudflare browser-check pages, inactive files and changed page flows were checked with local fixtures only.
- **Not rebuilt:** the published `v2.2.0-pre.2` executable was not rebuilt and does not include BZZHR. BZZHR and the four looks are included in the later rebuild published as `v2.2.0-pre.3` (see **Pre-release publication (December 26, 2026)**).

This is an independent helper. It is not affiliated with VikingFile, Pixeldrain, GoFile, MediaFire, Google Drive, Dropbox, OneDrive, MEGA, DataNodes, FileKeeper, BZZHR, BuzzHeavier, Free Download Manager, Internet Download Manager, aria2, JDownloader or Motrix. Use it only for links and files you are allowed to access and in line with each service's terms.
