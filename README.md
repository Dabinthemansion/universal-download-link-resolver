# Universal Download Link Resolver

A lightweight Windows 11 desktop app for share links and direct file links from eight file hosts. Paste a link and the app detects the host, uses that host's official API or documented method where one exists, follows redirects, and checks what the server really returns: an actual file, an HTML web page, or another response. It shows the filename, file size, host, download status and final URL. It can copy the URL, open it in your default browser, or hand a verified file to Free Download Manager (FDM) or another supported download manager.

New users: read the [User guide](docs/USER_GUIDE.md) for installation, first-time setup, download-manager setup, adding and managing links, troubleshooting, known limitations, and privacy and security.

Version 2.2.0 adds a **Smart Download Queue** tab. It queues many links, resolves them in the background, uses a different download manager for each item when requested, schedules sequential or parallel downloads with priority and per-host limits, tracks live progress and speed, pauses/resumes where the manager allows it, retries temporary failures with a limit, re-resolves expired links, and keeps queue state, history and notifications across app restarts. The tab includes light and dark themes, search and status filters, drag-and-drop ordering and per-event notification preferences.

Version 2.1.0 added the **Benchmark** tab. It compares real download managers against one locally generated test file, with a live speed graph, comparison dashboard, detailed results, saved history, CSV export and URL handoff.

Version 2.2.0 is the successor to **VikingFile Download Resolver**, 2.0.0 and 2.1.0. All VikingFile features, including consent-based browser sign-in, verification-page help, signed-URL expiry notes and the FDM handoff, are kept, and the resolver and benchmark features are unchanged.

All five manager integrations are included. FDM handoff, aria2c, JDownloader 2 (FolderWatch and LinkGrabber) and Motrix were also checked live against the local benchmark server on Windows 11; see [Verification notes and limits](#verification-notes-and-limits).

![Resolve link tab after resolving a file](docs/screenshot.png)

*The Resolve link tab after resolving a local demo file through two redirects.*

![Benchmark tab after an aria2c benchmark](docs/benchmark.png)

*The Benchmark tab after a live aria2c benchmark with two repeats: comparison dashboard, fastest note, detailed results and history controls.*

![Benchmark in progress with live speed graph](docs/benchmark-live.png)

*A benchmark in progress: progress bar, live speed and comparison dashboard.*

![Smart Download Queue in the light theme](docs/queue-light.png)

*The Queue tab in the light theme during two live aria2c downloads: overall progress, search and filter, notification banner, and rows with manager, priority, size, progress, speed, ETA, status and actions.*

![Smart Download Queue in the dark theme](docs/queue-dark.png)

*The Queue tab in the dark theme: one completed item, one active download and one waiting item.*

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
| — | **Other sites / direct links** | Any other `http://` or `https://` link, including CDN links such as `store-*.gofile.io` or `download*.mediafire.com` | Generic fallback: direct file links are reported as ready; HTML pages are reported as **Action needed** with a browser hint. |

### Provider notes and limits

- **VikingFile** works as before. Free share pages redirect to `vik1ngf1le.online` and may ask for a Cloudflare Turnstile check. The app does not solve or bypass captchas. It shows the filename and listed size, marks the reply as an HTML web page, and enables **Open in browser**. After you finish verification in the browser, copy the final link, paste it into the link box, and resolve again. If the page already contains a ready direct file link (for example for a signed-in account), the app checks and reports it.
- **Pixeldrain** supports single files. List and folder links (`/l/`, `/d/`) are reported as **Action needed** and are not expanded. A file with downloads disabled or availability marked otherwise is reported as **Action needed** with its API metadata. `PIXELDRAIN_API_KEY` is optional and uses HTTP Basic authentication with an empty username and the key as the password (Pixeldrain's docs also accept Bearer; this app uses Basic). The key is sent only to Pixeldrain hosts: the `/info` call, and a download-probe retry if anonymous access is refused. Public files resolve anonymously and can use FDM. If a file can only be downloaded with the key, the result stays **Action needed** with its metadata because the key is never put in the final URL or shared with FDM or the browser. A rejected key gives a clear error.
- **GoFile** needs `GOFILE_TOKEN`. GoFile's contents listing is a Premium feature, so without a token the app stops with a clear message and enables **Open in browser** and **Copy URL**. An API token error, missing file, non-Premium account response or multi-file folder is handled with a plain message. The returned file link is probed anonymously first. GoFile's storage hosts often need the account token as an `accountToken` cookie, so if anonymous access gets HTTP 401/403, the app retries with the token only on `*.gofile.io` hosts and strips it on any redirect to another host. If the final URL still needs the token, the result is **Action needed** with filename and size, because the token is never added to the link or shared with FDM or the browser. If GoFile redirects to a signed URL on another host that works anonymously, the result is ready and FDM is enabled. Direct `store-*.gofile.io` links are treated as generic direct links.
- **MediaFire** reads public file metadata without a token. The anonymous `normal_download` link normally leads to an HTML download page, so the result stays **Action needed**. Set `MEDIAFIRE_SESSION_TOKEN` to obtain a direct link through `get_links.php`. The token goes in the POST form body, not in a URL. Folders, password-protected files and missing files are handled without downloading anything. Direct download links on hosts such as `download123.mediafire.com` are treated as generic direct links.
- **Google Drive** needs a credential for the API metadata step: set `GOOGLE_DRIVE_API_KEY` (sent as the `key` query parameter to `www.googleapis.com`) or `GOOGLE_DRIVE_ACCESS_TOKEN` (sent as a Bearer header to `www.googleapis.com`). If both are set, the access token is used. Without either credential the app stops with **Action needed** and names both variables. With the OAuth token, the app also probes the official `GET /drive/v3/files/<id>?alt=media&supportsAllDrives=true` endpoint, sending the Bearer header only to the Google API host and stripping it on redirects. If Google redirects to a signed content URL that works anonymously, the result is ready and FDM is enabled. If the media stream itself needs the token, the result is **Action needed** with metadata and the original file link for browser download; the token never goes into a link. With an API key, or when the OAuth media probe is refused, the app probes `webContentLink` anonymously. Folders, Docs/Sheets/Slides editors and files with downloads disabled are reported as **Action needed**. A pasted direct `drive.usercontent.google.com/download` link can be probed without a credential. API key, token and browser cookies are never sent to the content host.
- **Dropbox** public links work without a token. The app changes `dl=0` to `dl=1`, keeps `rlkey`, follows redirects and probes the file. If `DROPBOX_ACCESS_TOKEN` is set, it also asks `api.dropboxapi.com` for the file name, size and folder status. If a link leads to a Dropbox sign-in/HTML page, the result is **Action needed** (with metadata when available). Folders are not expanded. A rejected token is noted in the result and the anonymous probe still runs.
- **OneDrive** requires `ONEDRIVE_ACCESS_TOKEN`, an OAuth access token for Microsoft Graph that can read the shared item. The sharing URL is encoded with the documented `u!` + base64url share ID format. `1drv.ms` short links are followed without credentials if the first Graph request fails, then the Graph request is retried. Folders, denied access and missing items are handled. The `@microsoft.graph.downloadUrl` from Graph is probed without the token and is often temporary, so use it soon. Root OneDrive/SharePoint URLs that contain no share token are reported as **Action needed**.
- **MEGA** supports public single-file links with the key in the URL fragment. The app asks MEGA's public API for the file size and encrypted attributes, decrypts the attribute block locally and shows the real filename. The decryption key is never sent to the MEGA API. MEGA does not provide a normal direct HTTP link for anonymous downloads, so the result is **Action needed**: **Open in browser** and **Copy URL** work, and **Open in FDM** stays disabled. Folder, collection, password-protected and key-less links stop with a clear message. MEGA's fragment key is part of the Final URL and copied URL because MEGA needs it to open the file; activity log lines redact the fragment.
- **Other sites and direct links.** A direct file link on an unsupported host is probed with the same redirect and range logic and can use **Open in FDM**. An HTML page on an unsupported host gives **Action needed** with a hint to resolve it in a browser or paste the final direct link.

## What the app shows

The result card has these fields:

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

Set a variable in the same terminal or user environment before you start the app. For example, in PowerShell:

```powershell
$env:GOFILE_TOKEN = "your-token-here"
$env:GOOGLE_DRIVE_API_KEY = "your-api-key-here"
.\dist\Universal Download Link Resolver.exe
```

Token handling rules enforced in code:

- API calls go only to the provider's official API host. They use a separate HTTP client with a validated HTTPS endpoint, no browser cookies and no automatic redirect following.
- A failed or redirected API call cannot forward the token to another host. Redirects on the download probe never carry API headers.
- Probe credentials are origin-bound: the app sends `Authorization` or `Cookie` only to the provider hosts listed for that provider over HTTPS (loopback HTTP only in tests). The redirect handler removes credential headers before following a redirect and adds them again only when the new host is still approved. A provider token is never sent to an external host, FDM or the browser.
- No token is ever passed to FDM or the browser, put in the Final URL, shown in the UI, or written to logs. If a file can only be downloaded with a provider token, the result stays **Action needed** instead of offering FDM or a token-free link as ready.
- MEGA's decryption key is different: it is part of the user's link and stays local. It is never sent to the MEGA API. It stays in the Final URL so **Open in browser** and **Copy URL** work.

## Run the app

**Executable:** double-click `dist\Universal Download Link Resolver.exe`.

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
4. Read the banner and the **Result** card: filename, size, host, download status, response status, content type and final URL.
5. On an **Action needed** result, select **Open in browser**. For a VikingFile verification page, complete the check in the browser, copy the final download link, return to the app (the link box takes focus with the old link selected), paste the final link, and select **Resolve link** again.
6. Use **Copy URL**, **Open in browser**, or **Open in FDM** when they are enabled. **Copy URL** keeps the URL on the Windows clipboard after the app closes.
7. Open the **Benchmark** tab to send the resolved link to another download manager or to compare download-manager speed with a local test file. See **Download managers and Benchmark tab** below.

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

## Download managers and Benchmark tab

The window has three tabs: **Resolve link**, **Queue** and **Benchmark**. **Open in FDM** on the result card keeps its original behavior. The **Benchmark** tab adds URL handoff to five download managers, a measured benchmark mode for the four that have an unattended command-line or automation interface, and saved history. The **Queue** tab uses the same manager adapters for scheduled downloads; see [Smart Download Queue](#smart-download-queue).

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
- **Detection and manual paths.** Each manager is detected from `PATH`, common install folders and Windows `App Paths` registry entries. A valid manual program path set in the **Download managers** card is preferred over automatic detection; an empty field uses automatic detection. **Refresh detection** rechecks all rows. Paths, the download folder and the handoff manager are saved in `settings.json`.
- **URL handoff rules.** **Send resolved link** sends the final resolved URL exactly as resolved, including its signed query parameters. Only `http://` and `https://` URLs without a username, password or control characters are sent. Folder, filename, connection limit and headers are applied only when that manager's documented interface supports them; unsupported items are noted in the result instead of being silently assumed. The optional header field accepts one `Name: value` line from the allowlist `Referer`, `User-Agent`, `Accept`, `Accept-Language`, `Origin`. `Cookie`, `Authorization` and all other headers are rejected. The **Connection limit** line in the handoff card shows the value from Benchmark settings and whether the selected manager accepts it. The optional handoff header and connection limit are used for **Send resolved link** only; benchmarks use identical conditions for every manager. Provider API token variables (`PIXELDRAIN_API_KEY`, `GOFILE_TOKEN`, `MEDIAFIRE_SESSION_TOKEN`, `GOOGLE_DRIVE_API_KEY`, `GOOGLE_DRIVE_ACCESS_TOKEN`, `DROPBOX_ACCESS_TOKEN`, `ONEDRIVE_ACCESS_TOKEN`) are removed from every child-process environment, including benchmark managers. Cookies and tokens are never passed to a download manager; URL query strings and secrets are redacted in error text and logs.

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
| **Delete temporary benchmark files after the run** | On by default | When off, session files stay under the benchmark folder's `downloads\<session_id>` folder and can be deleted later from the History card. |

Metrics and fair comparison:

- **Average Speed** — for a full run, verified downloaded bytes divided by elapsed time. For a resume run, bytes the server delivered during the resumed phase divided by resumed-phase elapsed time. The manager summary averages the valid full runs.
- **Peak Speed** — the highest server-side delivery rate in any 0.5 s sliding window during the run. It can be slightly above the configured cap because of the window granularity; the test file is verified by SHA-256, so it still reflects a real transfer.
- **Time** — wall-clock duration of the run. For a full run it ends when the complete file is verified; for a resume run it covers the resumed phase.
- **Live speed graph** — sampled every 30 ms from the local server's recent delivery window (0.4 s, with a short ramp at start) and drawn per manager and phase. Progress normally comes from the file size on disk; some managers flush buffered pieces in steps, so the percentage can jump while the final speed and result come from server timing and SHA-256 verification. If a manager creates a full-size preallocated target file, progress and completion use server bytes delivered until the file passes SHA-256 verification, so a preallocated file is not mistaken for a finished or corrupt download.
- **Resume test** — only aria2c and Motrix support it here. After the partial phase, the app stops (aria2c) or pauses (Motrix) the transfer after some data is saved. It records `Resumed From Bytes` (partial file size at the pause), `Initial Phase Bytes Served` (server bytes delivered before the pause) and `Resumed Bytes Served` (server bytes delivered during the resumed phase), then restarts/resumes the same file and verifies the final SHA-256. Resume average speed uses the resumed bytes served and resumed elapsed time. IDM and JDownloader 2 show resume as skipped/not supported. If a manager finishes before the pause, leaves no partial file, or cannot resume, the real status is recorded. If a manager preallocates the full output file, the result adds a note; resumed-from bytes show the file size and resumed speed still uses server bytes delivered during the resumed phase.
- **Server observations per run** — configured vs observed peak connections, total requests, Range requests, rejected connections (HTTP 503), throttle events and pacing seconds, plus manager notes. These show whether a manager honored connection limits and how the server restricted the transfer.

**Fastest manager rule.** The app names a fastest manager only when at least two eligible managers each have at least two valid completed runs. It compares the mean average speed of valid completed full runs. If the best two are within 0.005 MiB/s, they are shown as a statistical tie. Otherwise, the dashboard shows **Fastest manager: not identified** with the reason: for example, one manager only, fewer than two completed runs, or fewer than two eligible managers. A single run never names a fastest manager.

### Benchmark tab layout

- **Download managers** — one row per manager with a checkbox, optional program path field with **Browse**, detection status, and capability summary. FDM is marked handoff-only. JDownloader 2 shows a FolderWatch hint when the add-on folder is missing.
- **Send resolved link** — shows the currently resolved file from the Resolve link tab, plus **Send with** manager, **Download folder**, **Browse folder**, optional header, a **Connection limit** line (showing whether the selected manager accepts it) and **Send resolved link**. Resolve a link on the first tab, then return here to send it.
- **Benchmark settings** — size, server speed cap, connections, repeats, delete-files checkbox, **Start benchmark** and **Stop**. A progress bar, current run line and live stats appear during a run.
- **Live speed graph** — draws one or more lines for the active manager and phase while the benchmark runs, and keeps the finished graph visible after the run.
- **Comparison dashboard** — table with columns **Download Manager | Average Speed | Peak Speed | Time | Result**, a fastest banner/indicator, repeat info and session conditions.
- **Detailed results** — per-manager selector and text details: summary, run-by-run measurements, server restrictions, SHA-256 verification, notes and resume results.
- **History and export** — saved-session selector, **Export CSV**, **Delete kept files**, saved-session count and info. Selecting a saved session loads its dashboard, graph and details.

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

## Smart Download Queue

The **Queue** tab is a persistent download scheduler built into the same window. It uses the existing resolver for share links and direct links, the existing manager adapters for detection and manual paths, and its own background worker so the window stays responsive with many queued items.

### Queue tab layout

- **Smart Download Queue header** — manager detection summary, **Refresh managers**, and the **Dark theme / Light theme** switch. The theme is saved in queue settings. The dark theme restyles the Queue tab and the window frame while the Queue tab is open; the Resolve link and Benchmark tabs keep their original light design.
- **Add downloads** — a box for one or more links (one per line), default **Manager** and **Priority** selectors, **Add to queue**, and **Add current resolved link** (enabled when the Resolve link tab has a ready direct file). Each item keeps its own manager and priority and can be changed per row before it starts.
- **Queue overview** — overall progress bar, counts by state, overall speed, overall ETA, active/idle badge, **Pause all**, **Resume all**, **Clear completed**, search box, status filter, visible-item counter and the latest notification banner.
- **Download queue** — one row per download with a drag handle, download name, filename, hosting provider, file size, manager selector, priority selector, individual progress bar and percent, live speed, ETA, status badge, detail/error line and action buttons. Row actions change with the state: **Pause**, **Cancel**, **Remove**, **Resume**, **Retry**, **Restart**, and **Mark done** (only for untracked managers, so you can confirm the result yourself).
- **Queue settings** — download folder with **Browse folder**, parallel/sequential mode, maximum simultaneous downloads, connections per download, max active downloads per host, automatic retry limit and interval, retry temporary failures, organize folders by provider, and delete temporary files on cancel.
- **Notifications** — recent in-app notifications and checkboxes for **Download started**, **Download completed**, **Download failed**, **Download interrupted**, **Download resumed** and **Queue completed**.
- **Download history** — recent completed, failed and cancelled downloads, with **Clear history**. Clearing history never deletes downloaded files.

Status values are **Waiting**, **Resolving**, **Downloading**, **Paused**, **Completed**, **Failed** and **Cancelled**. Download names, filenames, providers, sizes, progress, speed, ETA and status are always shown for each item.

### Queue management and scheduling

- **Add multiple links** — paste many links at once, or add the ready result from the Resolve link tab. Each link is resolved in the background, one resolver request at a time, in priority and queue order.
- **Order and priority** — drag the handle at the left of a row to reorder it. Priority choices are **High**, **Normal** and **Low**; the scheduler always chooses High before Normal before Low, then follows the queue order you set by dragging. New items default to **Normal** unless you choose another priority in the add card.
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

- **Missing manager** — if a manager is not installed or no valid manual path is found, the item fails with a clear manual-action message and no retry loop. Set the program path in the **Benchmark** tab (the queue reads the same manual paths) or choose another manager on the row, then select **Retry**. **Refresh managers** rechecks detection.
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
- Preferences: each event has its own checkbox in the **Notifications** card. Choices are saved in queue settings and apply immediately.
- Delivery: the latest event appears in the colored banner in **Queue overview**; the last 8 events appear in the **Notifications** card. When the Queue tab is not visible, the tab label shows an unread count such as `Queue (2)`; opening the Queue tab marks notifications as read. Notifications are in-app only (no Windows toast or sound).

### Queue settings, state and restart recovery

- Queue data folder: `%LOCALAPPDATA%\Universal Download Link Resolver\queue\`. Set `VIKINGFILE_RESOLVER_QUEUE_DIR` to use another folder.
- `settings.json` stores download folder, mode, limits, retry values, provider-folder and cleanup flags, default manager, theme and notification preferences. Unknown or invalid values fall back to safe defaults.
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

- **Manager not found:** install it or set its program path in the **Benchmark** tab, then select **Refresh detection** (or **Refresh managers** in the Queue tab).
- **JDownloader FolderWatch missing:** enable **Folder Watch** in JDownloader under **Settings > Extensions**, fully close JDownloader, start JDownloader again once, then select **Refresh detection**. Check that `folderwatch` exists next to `JDownloader2.exe`.
- **Motrix says Node.js was not found:** install Node.js 22 or newer, then select **Refresh detection**. The app checks `PATH` and the standard Node.js install folders.
- **Queue item stays Downloading:** FDM and JDownloader LinkGrabber are untracked. Check the file in that manager, then select **Mark done**, or **Cancel** or **Remove**.
- **Action needed:** the link is a web page, a folder, needs verification, or needs an API token. Use **Open in browser** or **Copy URL**.
- **Download failed:** select **Retry** to resolve the original link again, especially after an expired-link error. See the log folder from the Activity card if the problem continues.

## Logs

- Location: `%LOCALAPPDATA%\Universal Download Link Resolver\logs\app.log`
- Rotation: 1 MB per file, 3 old files kept.
- The **Activity** card shows recent lines. **Open log folder** opens the log folder in File Explorer.
- Query strings and fragments are replaced with `?<redacted>` in logs. Cookie values, passwords, API keys, JWTs, OAuth tokens and session tokens are never logged. MEGA's fragment key is redacted in logs too.

## Adding a new provider

Providers live in `vikingfile_resolver/providers/`, one module per host. A provider declares its `id`, `name`, `hosts` and a `resolve(ctx)` method. It gets a `ProviderContext` with safe helpers for JSON API calls, redirect following, anonymous download probing and building results. Register the instance in `vikingfile_resolver/providers/__init__.py` in the priority list. No resolver or UI edits are needed for a new host, and each provider can have its own test class against a local fixture server.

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
# 184 unit tests: 89 existing, 46 download-manager, 23 benchmark and 26 queue tests
.venv\Scripts\python -m unittest discover -s tests -v

# Optional UI checks (open and close the window automatically)
.venv\Scripts\python tools\ui_smoke.py
.venv\Scripts\python tools\ui_preview.py --out-dir "$env:TEMP\vfr_shots" --live

# Packaged executable: check bundled libraries, providers, benchmark and queue, then resolve one link
"dist\Universal Download Link Resolver.exe" --self-test "$env:TEMP\vfr_selftest.json"
"dist\Universal Download Link Resolver.exe" --resolve "https://vikingfile.com/f/0NIvZlfmqX" "$env:TEMP\vfr_result.json"
```

- **Unit tests:** 89 existing resolver/provider/cookie/FDM/logging/browser/UI tests, 46 download-manager tests (shared security/process helpers plus independent FDM, IDM, aria2c, JDownloader 2 and Motrix tests with fake executables, including Motrix Node.js lookup in standard Windows install folders, Motrix missing-Node detection, the IDM untested label and IDM handoff/queue notes, and JDownloader LinkGrabber exit-code-1 handling that requires running-instance output proof), 23 benchmark tests (local server, throttle/connection gate, summary/fastest rules, config validation, fake-manager engine flows including a preallocated target, failure/hash mismatch/cancel/kept files/safe delete, serialization/CSV/details, store, and a live aria2c full+resume integration test), and 26 queue tests (models, filename/path safety, cleanup, error classification, store corruption, scheduler limits, priority, host limit, connection limit and token stripping, pause/resume/cancel/remove/clear/FDM untracked, unmanaged partial-file preservation, bounded temporary retries, expired-link re-resolution, provider/resolution failures, missing manager and launch failure, duplicate names and provider folders, preallocated and file-monitored completion, file-monitor stall re-resolution and manual retry, user-confirmed completion for untracked handoffs, driver notes added during polling reaching the item, a real JDownloader driver code-1 note reaching the item through the engine, output-path reservation for cancelled external managers, restart persistence, notification preferences, history, redaction, pause/resume all, manager changes, app-close interruption, and a live aria2c queue download with pause/resume and SHA-256 verification). Total: 184 tests.
- **`tools\ui_smoke.py`** passes 29 checks, including the 22 resolver/benchmark checks (Benchmark tab rows, manual path override, URL handoff, connection-limit label, rejected `Cookie` header, live aria2c benchmark with 2 full + 2 resume runs and live graph samples, dashboard, details, settings, history, CSV export, kept-file deletion, close cleanup) and 7 Queue checks (Queue tab controls/five managers/empty state, multiple links resolving in order with dashboard fields, search and status filter, pause all, drag reorder, resume all, completion/notifications/history, light/dark theme switching with rows preserved, restart completed with a unique filename, notification preferences, clear notifications/history/completed).
- **`tools\ui_preview.py`** saves `ready.png`, `benchmark-managers.png`, `benchmark-handoff.png`, `benchmark-live.png`, `benchmark.png`, `queue-light.png` and `queue-dark.png`; with `--live` it also resolves one live VikingFile link and saves `live-page.png`. The Queue screenshots use a local 4 MiB test file at 1.5 MiB/s with three items so the dashboard is populated by a real aria2c download. It uses temporary log, benchmark and queue folders and deletes them when done.
- `--self-test` checks bundled cryptography (AES-GCM), SQLite, CustomTkinter, resolver and browser-choice basics (including Zen Browser), all eight provider detections in priority order, browser-launch validation, the benchmark runtime (manager registry and capabilities, header allowlist, config validation, CSV column count, and a local benchmark server full + Range request with SHA-256 verification), and the queue runtime (queue modules, manager order, error classification, settings/state store round trip, unique filename and partial-file cleanup), then writes a JSON report.
- `--resolve` resolves one link anonymously (no browser cookies; provider API tokens from the environment are used when set) and writes a JSON result with `provider`, `host`, `state`, `kind`, `download_status`, `filename`, `size`, `content_type`, `final_url`, `redirects`, `message`, `hint` and `notes`. It is a diagnostic mode, not a download manager.
- To run one test group on its own, for example `.venv\Scripts\python -m unittest tests.test_benchmark -v` or `.venv\Scripts\python -m unittest tests.test_download_managers.IdmAdapterTests -v`.

`tools\ui_smoke.py` and `tools\ui_preview.py` need Pillow from `requirements-dev.txt`. They are developer tools and are not bundled in the executable.

## Project layout

```text
app.py                          Entry point; diagnostics and GUI launch
vikingfile_resolver/
  providers/
    __init__.py                 Provider registry, priority order and auto-detection
    base.py                     Provider protocol, safe API client, probes, metadata helpers
    vikingfile.py               VikingFile provider (existing engine)
    pixeldrain.py               Pixeldrain provider
    gofile.py                   GoFile provider
    mediafire.py                MediaFire provider
    google_drive.py             Google Drive provider
    dropbox.py                  Dropbox provider
    onedrive.py                 OneDrive provider
    mega.py                     MEGA provider (public API + local attribute decrypt)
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
  benchmark_panel.py            Benchmark tab UI: managers, handoff, settings, live graph, dashboard, history
  queue_models.py               Queue items, settings, notifications, history, safe filenames, paths and cleanup
  queue_store.py                Queue settings.json / state.json / history.json / notifications.json
  queue_drivers.py              Queue manager drivers: FDM, IDM, aria2c, JDownloader 2 and Motrix
  queue_engine.py               DownloadQueue worker: scheduler, tracking, retry, recovery, persistence
  queue_panel.py                Queue tab UI: dashboard, rows, drag order, settings, notifications, history, themes
  logging_setup.py              Rotating log file and UI log queue
  models.py                     Result, state and error types
  domains.py                    VikingFile domain allowlist
  ui.py                         CustomTkinter window and tab bar
tests/
  test_providers.py             One test class per provider + registry and API safety
  test_resolver.py              Shared resolver tests (also used by the VikingFile provider)
  test_cookies.py               Cookie reader tests
  test_fdm.py                   FDM discovery and handoff tests
  test_browser_launch.py        Browser launch tests
  test_logging.py               Logging tests
  test_download_managers.py     46 download-manager and shared safety/process tests
  test_benchmark.py             23 benchmark server, engine, store, CSV and live aria2c tests
  test_queue.py                 26 queue model, store, driver, engine and live aria2c tests
tools/                          Icon generator, UI smoke and preview helpers
assets/                         app.ico and Windows version resource
docs/                           Screenshots, USER_GUIDE.md and PRE_RELEASE_CHECKLIST.md
Universal Download Link Resolver.spec   PyInstaller one-file, windowed build
build.ps1                       One-command build
requirements.txt                Runtime dependencies
requirements-dev.txt            Build and developer tools
```

## Verification notes and limits

Checked while building version 2.2.0:

- All **184 unit tests** pass: the 89 existing resolver, provider, cookie, FDM, logging, browser-launch and UI tests; 46 download-manager tests; 23 benchmark tests; and 26 queue tests.
- Download-manager tests cover the shared registry, URL/header/filename checks, token-environment stripping (including case variants and the actual FDM child `env`), part-file byte measurement, process-driver control and every manager independently: FDM handoff-only behavior and manual Mark done note, IDM command building and running-app handling (with the untested label in display names, handoff notes, benchmark notes and queue notes), aria2c command and resume flags, JDownloader 2 FolderWatch and LinkGrabber fallbacks (exit code 1 is accepted only with running-instance output proof; other code 1 exits and other codes fail; setup hints mention the restart), and Motrix CLI/shim/task/resume handling plus Node.js lookup in standard Windows install folders and missing-Node detection. IDM, JDownloader 2 and Motrix tests use fake executables and local test folders; they do not require those apps to be installed.
- Benchmark tests cover the local server (deterministic test file, HEAD/GET/Range/416/404, shared throttle, connection gate returning 503, live-speed sampling), config validation, summary and fastest rules, engine flows with fake managers (fastest selection, full + resume, a preallocated full-size target receiving real server data, failure, hash mismatch with cancel, cancel, kept files and safe deletion including refusal to delete the downloads root), serialization, CSV and details, history/settings store, and a live aria2c integration test with full and resume runs.
- Queue tests cover settings/store round trips and corrupted JSON, safe filenames and destinations, unique filenames, cleanup helpers and unmanaged partial preservation, the error-classification table, multiple queued links with simultaneous/sequential/host/connection limits and priority, different managers per item, pause/resume/cancel/remove/clear/restart, FDM untracked handoff, bounded temporary retries and retry-off behavior, expired-link re-resolution and final action-needed failure, file-monitor stall re-resolution with automatic retry and manual retry, user-confirmed completion for untracked handoffs, output-path reservation after cancelling an external manager, provider and resolution failures, missing manager and launch failures, duplicate filenames with provider folders, file-monitored and preallocated completion checks, restart restoration of queued and interrupted downloads, notification preferences, history, log and state redaction, pause/resume all, manager changes for waiting/failed items, and a live aria2c queue download with pause, resume and SHA-256 verification.
- `tools\ui_smoke.py` passes all **29 checks**: the 22 resolver/benchmark checks (Benchmark tab rows, FDM as handoff-only, manual path override, URL handoff stub with the connection-limit label, rejected `Cookie` header, start-without-manager rejection, live aria2c 4 MiB @ 2 MiB/s with 2 connections and 2 repeats verified, live graph samples, dashboard, detailed results, settings, history with an unknown saved fastest id, CSV export, kept-file deletion and window-close waiting for benchmark worker cleanup) and 7 Queue checks (Queue tab controls/five managers/theme toggle/empty state, multiple links resolving in order with dashboard fields, search and status filter, pause all, drag reorder, resume all, completion dashboard/notifications/history, light and dark theme switching with rows preserved, restart completed with a unique filename, notification preferences, clear notifications/history/completed).
- The UI was reviewed in screenshots for the Resolve link tab, Benchmark managers/handoff/settings cards, a running benchmark with live graph, the finished benchmark dashboard, and the Queue tab in light and dark themes. The live preview ran real aria2c for the benchmark (full runs averaged about 1.94 MiB/s, peaked at 2.12 MiB/s, final SHA-256 matched, fastest not identified with one manager) and for the queue (a local 4 MiB file at 1.5 MiB/s; three queued items; overall progress, live speed, ETA, completed/downloading/waiting rows, and light/dark screenshots).
- The live VikingFile link `https://vikingfile.com/f/0NIvZlfmqX` resolved to the expected verification page, filename `PPSA14376.exfat` and listed size `6.03 GB (as listed by VikingFile)`.
- The rebuilt executable `dist\Universal Download Link Resolver.exe` (20,357,167 bytes, 19.4 MiB, SHA-256 `b1ae7f942ef2bc422e15b45b362661462dd7ce578d0f22c63c27eefd6da97948`) has file and product version 2.2.0, passes `--self-test` with all eight checks (version 2.2.0, `frozen=true`, including `benchmark` and `queue`), resolves the live VikingFile link through `--resolve` with the same filename and size, and opens a window titled **Universal Download Link Resolver**.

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

- **IDM was not tested live.** IDM is not installed on this computer. Its command building, running-app handling and file monitoring are covered by unit tests with fake executables and temporary files only. The app labels IDM **Untested in this release** in the manager status, **not live-tested** in its capability line, **Internet Download Manager (untested)** in Queue tab manager menus and rows, and adds untested notes to IDM handoff and queue items.
- **JDownloader FolderWatch was not activated inside the already-running JDownloader.** FolderWatch requires a JDownloader restart, and the live FolderWatch checks used a separate copy of the same JDownloader build and official add-on. The running JDownloader stayed open and was tested through the LinkGrabber fallback. After JDownloader restarts with the add-on enabled, the `folderwatch` folder should appear next to `JDownloader2.exe` and the app will switch to FolderWatch mode.
- **FDM is untracked by design.** Its documented CLI takes a URL only. A queued FDM item stays **Downloading** with a note and is never marked completed automatically; cancel only marks it cancelled locally. The live check used the queue handoff; the Resolve link tab's **Open in FDM** button was not clicked separately.
- **The packaged executable's live queue and benchmark were not driven through its window.** The packaged `--self-test` verifies that the queue modules, manager order, error classification, store, unique filenames, cleanup and benchmark modules are bundled and working; live queue and benchmark runs and UI interactions were verified from source with `tools/ui_smoke.py` and direct engine calls.
- **Only local links were used for manager tests.** Multi-link scheduling, interruption, expired links, provider failure, missing managers, simultaneous limits and restart persistence were tested with fake drivers and a local server plus live local-server manager downloads. Downloading from real third-party hosts through the queue depends on the same resolver and host rules; no third-party file was downloaded during these checks.
- **Real provider accounts and tokens were not used.** GoFile, MediaFire, Google Drive, Dropbox and OneDrive authenticated flows, Pixeldrain API-key flows, and the live API success paths for Pixeldrain, GoFile and MEGA were checked only against local fixture tests. Real API responses can change; each provider has clear error handling and hints.
- **Token-dependent downloads cannot be handed to a manager.** When a provider's download server needs the account token and does not redirect to an anonymous signed URL, the app reports **Action needed** instead of ready, because download managers and the browser never receive API tokens. Open the link in the browser instead.
- **MEGA real links were not downloaded.** The decrypt and metadata flow is tested with synthetic AES-CBC data. MEGA downloads open in the browser; FDM is disabled for MEGA by design.
- **No real signed-in VikingFile account was used.** Real Zen cookies were not read during these checks; the app reads them only after you tick the sign-in option and approve the consent dialog. Chromium `v20` app-bound cookies are not readable by design.
- The app does not solve Cloudflare Turnstile. A free VikingFile page stops at the HTML web page / Action needed state until a browser completes verification and provides a direct link.
- The executable is unsigned. Code signing was not set up.

This is an independent helper. It is not affiliated with VikingFile, Pixeldrain, GoFile, MediaFire, Google Drive, Dropbox, OneDrive, MEGA, Free Download Manager, Internet Download Manager, aria2, JDownloader or Motrix. Use it only for links and files you are allowed to access and in line with each service's terms.
