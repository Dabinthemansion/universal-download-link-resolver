# Universal Download Link Resolver — User Guide

This guide is for new users of Universal Download Link Resolver 2.2.0 on Windows 11. It covers installation, first-time setup, download managers, supported hosts, queue use, troubleshooting, and privacy.

## 1. Installation

1. Download `Universal Download Link Resolver.exe` from the release page.
2. Check the SHA-256 checksum against `SHA256SUMS.txt` on the release page:

   ```powershell
   Get-FileHash ".\Universal Download Link Resolver.exe" -Algorithm SHA256
   ```

3. Keep the `.exe` in any folder you can write to, for example `C:\Tools\Universal Download Link Resolver\`. It is a single-file app. It does not need Python, Node.js, or other files from the source project to start.
4. Double-click the `.exe`. Windows can show a SmartScreen warning because the executable is unsigned. Select **More info > Run anyway** only if you trust the source and the checksum matches.
5. The app is portable in one sense: there is no installer. It writes settings, queue data, benchmark history, and logs to:

   ```text
   %LOCALAPPDATA%\Universal Download Link Resolver\
   ```

   To remove the app, delete the `.exe` and that folder. Downloaded files are stored in the folder you choose and are not removed.

**Requirements:** Windows 11. Download managers are optional. Install only the managers you want to use.

## 2. First-time setup

1. **Resolve a link.** Open **Link Resolver** in the left navigation rail, paste one link, and select **Resolve link**. The field label above the box shows the detected host or provider. The app follows redirects, checks the reply, and shows the filename, size, status, and final URL.
2. **Choose an action.**
   - **Add to queue** queues the ready file with the chosen queue manager, priority and destination, then opens **Download Queue**.
   - **Open in browser** opens the final URL in your default browser.
   - **Copy URL** copies the final URL.
   - **Open in FDM** sends the final URL to Free Download Manager.
   - Use **Download Queue** or **Speed Benchmark** for the other managers.
3. **Optional provider tokens.** Some hosts need an API token or key. Set the environment variable before you start the app. See section 4.
4. **Optional browser sign-in for VikingFile.** On **Link Resolver**, tick the browser sign-in option and approve the consent dialog. The app reads only VikingFile cookies from the selected browser and sends them only to VikingFile sites over HTTPS. **Download Queue** never reads browser cookies.
5. **Set up a download manager (optional).** Install a manager, then open **Speed Benchmark** or **Download Managers** and select **Refresh detection**. If a manager is not found, enter its program path in the **Download managers** section and press Enter.
6. **Try a local benchmark (optional).** Select a manager and select **Start benchmark**. The benchmark uses a generated file on `127.0.0.1`, not a remote host. Wait for **Completed** and the SHA-256 verification note.
7. **Queue a download.** On a ready result, choose the **Queue manager**, **Priority** and **Destination** (**Change**) and select **Add to queue**. Or open **Download Queue**, paste one or more links, choose a manager for each item, and select **Add to queue**. Select **Start queue** if the queue is paused.
8. **Check many links first (optional).** Open **Batch Inspector**, paste one link per line, and select **Inspect links**. Leave **Check metadata online** off for a quick local check, or tick it to read available metadata from each host. Review the provider groups, duplicates and unsupported rows, then select **Add selected to queue**. See **Batch Link Inspector page** in section 5.
9. **Manage downloads (optional).** Open **Download Tools** to check duplicates and saved file hashes, set aria2c bandwidth limits, save or restore download collections, and review passive host health. See **Download Tools page** in section 5.
10. **Clipboard monitoring (optional).** Open **Settings**, find **02 / Clipboard Monitoring**, and tick **Watch the clipboard for supported links** to see a notice when you copy a supported link. See **Clipboard monitoring** in section 5.

**Interface and themes:** The left rail opens **Overview**, **Link Resolver**, **Batch Inspector**, **Download Queue**, **Download Tools**, **Speed Benchmark**, **Analytics**, **Download Managers**, **Supported Hosts**, **History** and **Settings**. **Overview** summarizes live queue speed and states, active items, recent files, manager detection and provider availability. Use the **Look** menu in the header or **Settings > Appearance** to pick one of four liquid-glass designs (**Liquid Ember**, **Aurora Deck**, **Tide Glass**, **Prism Command**) or the default **Classic** look. Each look sets its own colours, glass cards and navigation layout (sidebar, slim rail or top dock). The **Dark theme / Light theme** button in the header, the matching button on **Download Queue**, the Classic theme tiles and the accent colours (Ember, Tide, Cobalt, Moss) apply to the Classic look. The choice is saved in `preferences.json` in the local UI data folder, and existing queue and benchmark settings are kept. The same folder stores the optional **Clipboard Monitoring** switch from **Settings**; it is off by default.

## 3. Supported download managers

| Manager | URL handoff | Benchmark | Pause / resume | Queue tracking | Status in 2.2.0 |
| --- | --- | --- | --- | --- | --- |
| **Free Download Manager (FDM)** | Yes (`fdm.exe "<url>"`) | No | No | Not tracked; confirm with **Mark done** | Live-tested handoff |
| **aria2c** | Yes | Yes | Yes / Yes | Tracked: process exit plus file check | Live-tested |
| **JDownloader 2** | Yes (FolderWatch or LinkGrabber) | Yes, with FolderWatch | No | FolderWatch tracked; LinkGrabber not tracked | Live-tested (FolderWatch in a separate copy; LinkGrabber with the running app) |
| **Motrix 2.7+** | Yes (`@motrix/cli`) | Yes | Yes / Yes | Tracked: task list plus file check | Live-tested |
| **Internet Download Manager (IDM)** | Yes | Yes (file check) | No | File check | **Not live-tested in this release** |

**Verification note (December 23, 2026):** live checks with local test files covered aria2c queue pause, restart, resume and manual retry; the Motrix benchmark (2 full and 2 resume runs) and queue pause/resume; one FDM handoff; and one JDownloader LinkGrabber handoff to the running app. FDM and JDownloader LinkGrabber items are untracked, so **Mark done** is manual; the JDownloader test link was not confirmed in the LinkGrabber. IDM was not installed and is untested. Motrix and JDownloader need their desktop apps running (or Folder Watch enabled for JDownloader) before queue or benchmark use.

**Download manager setup:**

- **FDM.** Install FDM, or set the path to `fdm.exe`. FDM receives only the final URL. It chooses its own folder, filename, and connection settings. The app cannot see FDM progress or completion. In the queue, the item stays **Downloading** until you check FDM and select **Mark done** (or **Cancel** or **Remove**). FDM does not support benchmarks because its command line has no unattended test interface.
- **aria2c.** Install aria2c and make sure `aria2c.exe` is on `PATH`, or set its path manually. The app passes the folder, filename, allowed headers, and connection limit. It owns the aria2c process for queue downloads.
- **JDownloader 2.** Install JDownloader 2 and set its path if detection misses it. JDownloader is never closed or restarted by the app.
  - **FolderWatch mode (tracked):** In JDownloader, open **Settings > Extensions**, enable **Folder Watch**, fully close JDownloader, then start JDownloader again once. JDownloader creates a `folderwatch` folder next to `JDownloader2.exe`. Select **Refresh detection** in this app. Queue and benchmark downloads now use `.crawljob` files and track the target file. If the folder does not exist, open the folder shown in the status hint.
  - **LinkGrabber fallback (untracked):** If the `folderwatch` folder is missing, handoff uses `JDownloader2.exe -a URL`. JDownloader adds the link to its LinkGrabber; you must confirm it there. If JDownloader is already running, its launcher forwards the URL and exits with code 1. The queue checks the launcher output for proof of a running instance, shows a note on the item, and keeps it in **Downloading** until you select **Mark done**.
- **Motrix.** Install Motrix 2.7.1 or newer, start the desktop app, and install the command-line tool from **Motrix Settings > Integration**. The tool needs **Node.js 22 or newer**. The app finds Node.js on `PATH` or in the standard Windows install folders (`%ProgramFiles%\nodejs`, `%ProgramFiles(x86)%\nodejs`, `%LOCALAPPDATA%\Programs\nodejs`). If the CLI exists but Node.js is missing, the app shows a setup message and disables that manager.
- **IDM.** IDM is included from earlier versions, but it was not tested live in this release because IDM was not installed on the test computer. The app labels it **Untested in this release** in **Speed Benchmark**, **Internet Download Manager (untested)** in **Download Queue** menus and rows, and adds an untested note to IDM handoff results and queue items. Do not rely on it for critical downloads until it is verified.

**Manual paths:** Open **Speed Benchmark** or **Download Managers**, find the **Download managers** section, type or browse to the program, and press Enter. A valid manual path is used before automatic detection. To return to automatic detection, clear the path. **Download Queue** uses the same paths.

## 4. Supported file hosts and limits

| Host | Link forms | Credential | Limits |
| --- | --- | --- | --- |
| **VikingFile** | `vikingfile.com/f/<id>` and VikingFile landing domains | Optional consent-based browser sign-in | The app does not solve Cloudflare Turnstile. A verification page stops at **Action needed**; finish it in the browser, copy the final link, and resolve again. |
| **Pixeldrain** | `pixeldrain.com/u/<id>`, `/api/file/<id>` | Optional `PIXELDRAIN_API_KEY` | Single files only. List/folder links need the browser. Keys are never added to the final URL. |
| **GoFile** | `gofile.io/d/<code>` | `GOFILE_TOKEN` (Premium account) | Needs a token. Folders and multiple files are not expanded. |
| **MediaFire** | `mediafire.com/file/...`, `/download/...`, `/view/...` | Optional `MEDIAFIRE_SESSION_TOKEN` | Without a token, links often lead to an HTML download page (**Action needed**). Folders and password-protected files are not expanded. |
| **Google Drive** | `drive.google.com/file/d/<id>`, `/open?id=`, `/uc?id=`, Docs/Sheets/Slides links | `GOOGLE_DRIVE_API_KEY` or `GOOGLE_DRIVE_ACCESS_TOKEN` | A credential is needed for metadata. Folders and Google editor files are **Action needed**. Tokens are sent only to Google API hosts. |
| **Dropbox** | `dropbox.com/s/...`, `/scl/fi/...`, `/scl/fo/...`, `/sh/...` | Optional `DROPBOX_ACCESS_TOKEN` | Public links work without a token. Folders and sign-in pages are **Action needed**. |
| **OneDrive / SharePoint** | `1drv.ms/...`, `onedrive.live.com/...`, `*.sharepoint.com/...` | `ONEDRIVE_ACCESS_TOKEN` | Needs a Microsoft Graph token that can read the shared item. Folders and bare root URLs are **Action needed**. Temporary download links expire; use them soon. |
| **MEGA** | `mega.nz/file/<handle>#<key>` | None | Filename and size work, but MEGA downloads open only in the browser. FDM is disabled for MEGA. |
| **DataNodes** | `datanodes.to/<code>`, `/<code>/<filename>`, `/f/<folder_id>` | Optional `DATANODES_API_KEY` | Public links use the browser flow: a countdown and robot check for signed-out visitors; free accounts skip the robot check and keep the wait and ads (**Action needed**). The key only reads file details from `/api/file/info`; the app does not call direct-link or file-check endpoints, and FDM stays disabled. The key is never added to the final URL. `http://` links are changed to `https://`. |
| **FileKeeper** | `filekeeper.net/<code>`, `/<code>/<filename>`, `/preview/<code>` | None | Public links stay in the browser (**Action needed**). FileKeeper documents a `direct_link` API call with a `key` query parameter, but its scope for other users' files and the link lifetime are not verified. The app makes no API request and uses no key. FDM stays disabled. `http://` links are changed to `https://` because FileKeeper does not redirect them. |
| **BZZHR** | `bzzhr.co/<id>`, `bzzhr.to/<id>`, `buzzheavier.com/<id>` | None | Uses BZZHR's public HTMX download button request to get the signed CDN link, then checks it with a one-byte range request. If the share page has no usable download button, it requests the plain `/<id>/download` path. If BZZHR shows a Cloudflare browser check, the result stays **Action needed** with **Open in browser**; the app does not solve or bypass the check and reads no browser cookies. Single files only. Signed CDN links expire; resolve the share link again for a fresh one. `http://` and `www.` links are changed to the bare `https://` host. |
| **Other sites / direct links** | Any `http://` or `https://` link | None | Direct file links can be copied or sent to a manager. HTML pages give **Action needed** with a browser hint. |

**Verification note (December 23–24, 2026):** every built-in host integration is covered by local fixture tests. Live anonymous checks were made for VikingFile, direct links and BZZHR (public share links on `bzzhr.co`, `bzzhr.to` and `buzzheavier.com`, one-byte range probe only); the other hosts' API success paths were tested against local fixtures without real accounts or tokens. Real API responses can change.

**Token-dependent downloads:** If a provider's download server needs an account token and does not offer an anonymous signed link, the app reports **Action needed**. Download managers and the browser never receive API tokens. Open the link in the browser instead.

## 5. Add and manage download links

**Link Resolver page:**

1. Paste one link in the box and select **Resolve link**.
2. Read the status rule:
   - **Download link ready** (green) means the server returned a real file.
   - **Action needed** (amber) means the link is a web page, a folder, needs a credential, or needs browser verification. Use **Open in browser** or **Copy URL**.
   - **Link unavailable** (red) means the server rejected the link or the request failed. Read the hint.
3. The **Result** section shows an extension marker, preview line and open field sheet, plus **Queue manager** (**Auto (recommended)** or a specific manager), **Priority** and **Destination** (**Change**) controls for the next handoff and the **Add to queue**, **Open in browser**, **Copy URL** and **Open in FDM** actions. **Add to queue** is enabled only for a ready direct file; **Change** updates the shared queue download folder after validation.
4. Signed final URLs can expire. The result shows a note when the app detects an expiry. Resolve the original share link again to get a fresh final URL.

**Batch Link Inspector page:**

1. Open **Batch Inspector** and paste one or more authorized links, one per line. Select **Inspect links**. Empty lines are ignored. A line with spaces inside gives **Unsupported** and a hint to paste one link per line. A bare word with no site name is also **Unsupported**.
2. Choose whether to tick **Check metadata online**.
   - **Off:** links are checked locally only. No host is contacted. Locally valid links show **Valid** and can be added.
   - **On:** unique links are checked one at a time in input order through the same anonymous resolver as **Link Resolver** (it does not read browser cookies). The page shows each step and pauses between requests to the same host. A failed result or error that looks like a rate limit (for example HTTP 429) adds a short cooldown before the next request to that host. Available filename, size, type and message details appear when the check finishes.
3. Read the provider sections. Links are grouped by provider, then **Other sites** for generic direct links and **Unsupported links**. Repeated links are marked **Duplicate** with the first line number and are checked only once. Online results can be **Ready** (direct file, addable), **Action needed**, **Unavailable** or **Unsupported**. **Valid** is the offline result.
4. Tick the links you want, or use **Select addable**. Addable links are selected by default when an inspection finishes. Select **Add selected to queue**. The queue uses its current **Manager**, **Priority** and destination defaults; **Auto (recommended)** routing applies when selected. Added rows show **Added** and their checkbox is disabled. Open **Download Queue** to see the new items.
5. Use **Stop** to cancel a long inspection. Links already checked stay listed; links not checked are **Not checked** and cannot be added. Select **Inspect links** again to finish. Use **Clear** to remove the input and results.
6. A batch holds up to 200 links; extra lines are skipped and counted. The inspector does not save pasted links or results, and logs record counts only.

**Download Queue page:**

1. Paste one or more links (one per line), choose the manager (**Auto (recommended)** by default, or a specific manager as an override) and priority for each item, and select **Add to queue**. You can also select **Add to queue** on a ready **Link Resolver** result (with its manager, priority and destination choices), or send the currently resolved link from **Speed Benchmark**. Under the add buttons, the routing line shows the current automatic recommendation and its facts, or confirms the manual override.
2. Use **Pause all**, **Resume all**, **Retry**, **Mark done**, **Cancel**, or **Remove** as needed.
   - **Mark done** is for untracked handoffs (FDM and JDownloader LinkGrabber). The queue records that you confirmed the file; it does not verify it.
   - **Retry** re-resolves the original link for expired-link failures.
3. Use search, the status filter, and drag handles to reorder waiting items. The coloured strip under the queue monitor summarizes active, waiting, paused, completed and failed items.
4. Use the **Scheduling & destination** section on **Download Queue** to set the download folder, parallel or sequential mode, simultaneous limit, per-host limit, connections per download, automatic retry and limit, **Auto routing preference** (Balanced, Prefer measured speed, or Prefer resume support), provider folders, and temporary-file cleanup.
5. Automatic manager routing works when **Manager** is **Auto (recommended)**. It considers ready managers, current queue workload, resume support, saved benchmark results, past results for the same provider or host, and the auto routing preference. It selects a ready manager for each link and saves the reason in the item note. Select a specific manager in the **Manager** list or on the row to override it. If no manager is ready, the item is queued for aria2c with a note. A manager is never called faster from one run: speed affects the choice only when at least two ready managers each have at least two valid benchmark runs or two recorded real-download speed samples for the provider, and the app says when speed is not compared yet.
6. The queue keeps waiting items, paused items, history, notifications, and settings after a restart. Completed, failed, cancelled, and removed items stay in history until you clear it.

**Download Tools page:**

1. **Duplicate check.** Paste links and select **Check duplicates**. The check is offline: it compares the list with itself, the queue and completed history, and never contacts a host. Links already downloaded or queued, and repeated lines, are reported as skipped. A link whose file name matches an existing completed file is flagged as a possible previous file; it is still added with a note. The same duplicate messages appear when you add links from **Download Queue**, **Link Resolver** or **Batch Inspector**. The **Previous downloads and saved file hashes** list shows completed tracked files with their saved SHA-256 (saved when the file exists and is 128 MiB or smaller). Manual **Mark done** for untracked FDM or JDownloader LinkGrabber handoffs records no hash because the file was not verified. Files with the same hash are marked **SHA-256 match ×N**.
2. **Bandwidth Controller.** Enter limits in KiB/s (0 means unlimited) for the global limit and the aria2c limit, then select **Apply limits**. **Set all unlimited** clears them. Limits apply only to downloads that start after saving. Only aria2c has a verified speed-limit option; the global limit is divided across active aria2c downloads when each starts and the aria2c limit caps it. Running downloads keep the limit they started with. Other manager rows say that speed limits are not supported.
3. **Download Collections.** Enter a collection name, paste links and select **Save collection**. **Queue all** adds the saved links to the queue in one batch with their saved manager and priority, and reports added links, skipped duplicates and queue-limit rejections separately. **Export** saves one collection as JSON; **Import JSON** validates and checks the collection limit before saving, and **Delete** asks first. Collections stay in `collections.json` in the queue data folder. Limits are 100 collections, 500 links per collection and 2 MiB per import file.
4. **Host Health Monitor.** This is passive: it uses only resolution attempts the queue already makes. Each row shows host and provider, attempts, ready/browser-step/failed counts, average and last response time, reliability (ready divided by all attempts), availability (ready plus browser step divided by all attempts), the latest outcome, recent outcome symbols and the latest sanitized error. URL queries and token or password text are redacted before the error is saved. It never probes providers in the background and stores no URLs. **Clear health history** resets it. Link Resolver-only checks do not appear until a link goes through the queue.

**Clipboard monitoring:**

1. Open **Settings** and find **02 / Clipboard Monitoring**. Tick **Watch the clipboard for supported links** to turn monitoring on. Clear the checkbox to turn it off. The switch is off by default, and the choice is saved in `preferences.json`.
2. While monitoring is on and the app is running, copy one supported link. A supported link is a link for one of the eleven supported hosts, or a direct `http://` or `https://` link whose path ends with a file extension such as `.zip`, `.exe` or `.pdf`. Text with spaces, several lines, bare words, plain web pages and `.html` pages are ignored.
3. A notice appears under the top bar. It shows the provider name and the link with its query string replaced by `?<redacted>`, any fragment removed and user info dropped (MEGA links show the host and path only). Select **Resolve link** to open **Link Resolver** with the link in the box and start a resolve, or select **Ignore** to dismiss it. If a resolve is already running, the notice stays open and asks you to select **Resolve link** again when it finishes.
4. Nothing is queued or downloaded without your click. **Resolve link** only runs the usual Link Resolver check; you still select **Add to queue** or **Copy URL** on the result. **Ignore** hides the notice while the clipboard text stays the same; copy different text, then copy the link again, to see the notice again. The notice also closes when the clipboard changes to different text.
5. Turning the setting off stops the clipboard checks and clears the in-memory clipboard state. When you turn it on, what is already on the clipboard is used as a silent starting point. **Copy URL** in the app closes any open notice for another link and does not trigger a notice for its own copy.

**Speed Benchmark page:**

1. Resolve a link on **Link Resolver** if you want to use **Send resolved link**.
2. Select managers and choose test size, server speed cap, connections, repeats, and whether to delete temporary files in **01 / Benchmark control**.
3. Select **Start benchmark**. Read **02 / Live speed and progress** while it runs for current, average and peak speed, progress over time and estimated time left. Read **03 / Comparison matrix** for verified results, **06 / Detailed results** for per-run data, and **07 / History & export** for saved sessions and CSV export.
4. The app names a fastest manager only when at least two eligible managers each have at least two valid completed runs. A single run never names a fastest manager.

**Analytics page:**

1. **01 / Live analytics** shows current, average and peak speed, progress, elapsed time and ETA from an active benchmark, plus active downloads, overall speed, progress and ETA from the download queue.
2. **02 / Benchmark history by manager** combines saved benchmark sessions. These are controlled local test results. It shows valid/failed/cancelled counts, benchmark success rate, average and peak speed, average time, resume results and session count. Only completed, verified trials are used for speeds and times.
3. **03 / Real download history by provider** and **04 / Real download history by manager** group queue history by provider and manager. They show completed, failed and cancelled counts, success rate (cancelled items are excluded), average completion time, average speed and peak speed. Average speed is weighted by recorded duration. Averages appear only for completed items that have recorded timing.
4. **05 / Benchmark session comparison** lists saved benchmark sessions separately with their measured manager averages and peak speeds.
5. Queue history records the current attempt's duration, average speed for completed tracked items and peak sampled speed. Each start, restart, retry or manager change starts a new measured attempt, and partial bytes carried into a retry are not counted again. Manual **Mark done** confirmations for untracked managers (FDM and JDownloader LinkGrabber) have no timing or speed. Older history rows also have no timing data, so their time and speed cells show a dash. The two sources are never mixed: benchmark speed is not shown as everyday download speed.

## 6. Troubleshooting

| Problem | What to do |
| --- | --- |
| A manager is not found | Install it or set its program path in **Speed Benchmark** or **Download Managers**, then select **Refresh detection**. In **Download Queue**, select **Refresh managers** after changing a path. |
| JDownloader says FolderWatch is missing | Enable **Folder Watch** in JDownloader under **Settings > Extensions**, restart JDownloader once, then select **Refresh detection**. Check that a `folderwatch` folder exists next to `JDownloader2.exe`. |
| Motrix says Node.js was not found | Install Node.js 22 or newer. The app checks `PATH` and the standard Node.js install folders. Then select **Refresh detection**. |
| Motrix says the local bridge is not reachable | Start the Motrix desktop app, wait for its main window, and try again. If bridge credentials are rejected, reinstall `@motrix/cli` from Motrix **Settings > Integration**. |
| A queue item stays Downloading with a note | FDM and JDownloader LinkGrabber are untracked. Check the file in that manager, then select **Mark done** or **Cancel**. |
| A link says Action needed | The link is a web page, a folder, needs verification, or needs an API token. Use **Open in browser** or **Copy URL**. For VikingFile verification pages, finish the check in the browser and paste the final link. |
| A batch link says Not checked or cannot be ticked | The inspection was stopped or the link is not addable. Select **Inspect links** again to finish, or check the row message. Duplicate, unsupported, action-needed and unavailable links cannot be added. |
| A download fails after starting | The signed URL may have expired. Select **Retry** to resolve the original link again. Turn on automatic retry for temporary failures and expired links. |
| A file is not marked Completed although the file exists | Wait for the stability check to finish. Some managers preallocate the full file size before the content is complete. If the manager reported completion but the file size or SHA-256 is wrong, the item fails with an integrity error. |
| The app window is slow or logs are needed | Open the log folder from the Activity section. Logs are in `%LOCALAPPDATA%\Universal Download Link Resolver\logs\`. URL query strings and secrets are redacted. |
| A copied link did not show a notice | Clipboard monitoring is off by default; turn it on in **Settings > Clipboard Monitoring**. Only one supported link works: a supported host link or a direct file link whose path ends with a file extension, such as `.zip`. Text with extra words, several lines and plain web pages are ignored. If you chose **Ignore**, copy something else first, then copy the link again. |
| Settings look wrong or the app will not start | Close the app and rename or delete the `%LOCALAPPDATA%\Universal Download Link Resolver` folder to reset local data. This removes queue state and history, not downloaded files. |

## 7. Known limitations

- The executable is unsigned. Windows SmartScreen can warn on first start.
- IDM is **not live-tested** in this release. FDM is handoff-only and untracked. FDM and JDownloader LinkGrabber need manual **Mark done**.
- **Bandwidth limits** are enforced only for aria2c, the one manager integration here with a verified speed-limit option. Other managers receive no limit. The global limit is a cap per new aria2c download, split across active aria2c downloads at start time; it is not a system-wide network shaper. Running downloads keep the limit they started with.
- **Host Health Monitor** is passive and shows only queue resolution attempts. It does not probe providers, so a host with no queue activity has no health history. Reliability and availability are simple ratios of recorded outcomes, not a guarantee of future results. The latest error text is sanitized and older URLs are not stored in health data.
- **Clipboard monitoring** is optional and off by default. It works only while the app is running, checks the clipboard about every 0.7 seconds, and recognizes one supported link at a time: a supported host link or a direct link whose path ends with a file extension. Plain web pages, `.html` pages and text with extra words or several lines are ignored. It never downloads or queues automatically; **Resolve link** starts a normal Link Resolver check, and **Add to queue** stays a separate click. Unrelated clipboard text is ignored; only a one-way fingerprint is kept in memory while monitoring is on.
- **Duplicate checks** are local and do not contact hosts. A possible previous-file match is a file-name hint only when the completed file still exists; the saved SHA-256 is compared after a new download completes. History entries saved before hash tracking show no hash.
- **Batch Inspector** online checks use the anonymous resolver and do not read browser cookies. Signed-in-only links can show **Action needed**. Local checks with **Check metadata online** off do not confirm that a link is still available; the queue resolves each link again when it starts. Online batch checks were not run against live provider hosts in this pass.
- Automatic routing uses local evidence only. It never tests a hosting provider or invents a measurement. With little history it relies on readiness, workload, resume support and capabilities; speed is compared only when at least two ready managers have enough comparable measurements. Generic provider labels such as "Other site" match history by host only.
- JDownloader FolderWatch requires a one-time JDownloader restart after enabling the add-on. The app never closes or restarts JDownloader, IDM, FDM, or Motrix.
- MEGA downloads open in the browser only. DataNodes and FileKeeper public links also need the browser flow.
- BZZHR links use the site's public HTMX download button request to get a signed CDN link, then a one-byte check of that link. If BZZHR shows a Cloudflare browser check, the result stays **Action needed** with **Open in browser**. The app does not solve or bypass the check and reads no browser cookies. BZZHR CDN links are signed and may expire; resolve the share link again for a fresh one. BZZHR has no documented download API. Missing or inactive files give a plain message, and CDN hosts such as `ts.bzzhr.to` are treated as generic direct links.
- DataNodes public-link resolution with a Premium API key and FileKeeper's documented `direct_link` API call were not tested with real keys. The app does not use DataNodes' direct-link or file-check endpoints or FileKeeper's API for public links. FileKeeper supports HTTPS but does not redirect HTTP; the app upgrades `http://` links itself.
- The app does not solve captchas, bypass logins, bypass paywalls, or bypass access controls.
- Chrome/Edge app-bound cookies (`v20`) cannot be read for VikingFile sign-in. Firefox, Zen Browser, and readable Chromium cookies are supported.
- Real provider accounts and tokens and IDM were not tested live. Provider APIs can change.
- Cloudflare Turnstile on VikingFile stops at **Action needed** until you finish verification in a browser.
- Queue resolution is anonymous and does not use browser cookies.

## 8. Privacy and security

- **No telemetry.** The app sends only the requests needed to resolve your links and the downloads you start. The benchmark uses `127.0.0.1` only. **Batch Inspector** keeps pasted links and results in memory only; online checks send each unique link only to its own host through the resolver. Its logs record counts, not link text.
- **Clipboard monitoring.** Off by default. When you turn it on, the app reads clipboard text about every 0.7 seconds in memory only to detect a change and check for one supported link. Unrelated clipboard text is never shown, saved, logged or sent anywhere; only a one-way fingerprint is kept in memory to detect changes. Detecting a link sends no network request. The on/off choice is saved in `preferences.json`; turning it off stops polling and clears the in-memory clipboard state.
- **API tokens stay in the environment.** `PIXELDRAIN_API_KEY`, `DATANODES_API_KEY`, `GOFILE_TOKEN`, `MEDIAFIRE_SESSION_TOKEN`, `GOOGLE_DRIVE_API_KEY`, `GOOGLE_DRIVE_ACCESS_TOKEN`, `DROPBOX_ACCESS_TOKEN`, and `ONEDRIVE_ACCESS_TOKEN` are read from the environment. They are not written to settings or history and are removed from every child process started for download managers. Tokens are sent only to the provider's approved API hosts and are not added to final URLs. `DATANODES_API_KEY` is sent only in the HTTPS `key` query parameter to `/api/file/info`; it is never shown in messages, notes, logs, the browser hand-off or FDM. FileKeeper links make no API request and use no key; `FILEKEEPER_API_KEY` is reserved, is not read, and is also removed from child processes. Provider extensions must declare credentials under their provider id, and undeclared names are refused.
- **Browser cookies.** Cookies are read only after you tick the sign-in option and approve the consent dialog, only for VikingFile domains, and only on **Link Resolver**. They are sent only to VikingFile sites over HTTPS and are never written to logs, benchmark history, queue state, or download-manager commands. The app never changes browser data.
- **Safe headers only.** Handoff headers are limited to `Referer`, `User-Agent`, `Accept`, `Accept-Language`, and `Origin`. `Cookie`, `Authorization`, and other headers are rejected.
- **Redaction.** Logs replace URL query strings and fragments with `?<redacted>` and redact token, cookie, password, and authorization text. Error messages shown to you are sanitized.
- **Local data.** Queue state stores the original and resolved links, filenames, paths, settings, history, collections and passive host health in `%LOCALAPPDATA%\Universal Download Link Resolver\queue\` because resume, re-resolution and the Download Tools page need them. Host health stores no URLs, only host/provider counts, timings, recent outcomes and a sanitized latest error. UI preferences in the `ui` folder keep the look, theme, accent and clipboard monitoring on/off choice; no clipboard text is saved. No cookies, passwords, or API tokens are stored there. Protect your Windows account and profile folder as you would for any download app.
- **Temporary files.** Benchmark files live in the benchmark folder and are deleted by default. Queue partial files are kept when needed for resume. Logs rotate at 1 MB with 3 old files.
- **Checksums.** Compare the executable SHA-256 with the release checksum before you run it, especially because the app is unsigned.

For technical details, feature lists, and source build steps, see the main [README](../README.md).
