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

1. **Resolve a link.** Open the **Resolve link** tab, paste one link, and select **Resolve**. The app detects the host, follows redirects, checks the reply, and shows the filename, size, status, and final URL.
2. **Choose an action.**
   - **Open in browser** opens the final URL in your default browser.
   - **Copy URL** copies the final URL.
   - **Open in FDM** sends the final URL to Free Download Manager.
   - Use the **Benchmark** or **Queue** tab for the other managers.
3. **Optional provider tokens.** Some hosts need an API token or key. Set the environment variable before you start the app. See section 4.
4. **Optional browser sign-in for VikingFile.** On the Resolve link tab, tick the browser sign-in option and approve the consent dialog. The app reads only VikingFile cookies from the selected browser and sends them only to VikingFile sites over HTTPS. The Queue tab never reads browser cookies.
5. **Set up a download manager (optional).** Install a manager, then open the **Benchmark** tab and select **Refresh detection**. If a manager is not found, enter its program path in the **Download managers** card and press Enter.
6. **Try a local benchmark (optional).** Select a manager and select **Start benchmark**. The benchmark uses a generated file on `127.0.0.1`, not a remote host. Wait for **Completed** and the SHA-256 verification note.
7. **Queue a download.** Open the **Queue** tab, paste one or more links, choose a manager for each item, and select **Add to queue**. Select **Start queue** if the queue is paused.

## 3. Supported download managers

| Manager | URL handoff | Benchmark | Pause / resume | Queue tracking | Status in 2.2.0 |
| --- | --- | --- | --- | --- | --- |
| **Free Download Manager (FDM)** | Yes (`fdm.exe "<url>"`) | No | No | Not tracked; confirm with **Mark done** | Live-tested handoff |
| **aria2c** | Yes | Yes | Yes / Yes | Tracked: process exit plus file check | Live-tested |
| **JDownloader 2** | Yes (FolderWatch or LinkGrabber) | Yes, with FolderWatch | No | FolderWatch tracked; LinkGrabber not tracked | Live-tested (FolderWatch in a separate copy; LinkGrabber with the running app) |
| **Motrix 2.7+** | Yes (`@motrix/cli`) | Yes | Yes / Yes | Tracked: task list plus file check | Live-tested |
| **Internet Download Manager (IDM)** | Yes | Yes (file check) | No | File check | **Not live-tested in this release** |

**Download manager setup:**

- **FDM.** Install FDM, or set the path to `fdm.exe`. FDM receives only the final URL. It chooses its own folder, filename, and connection settings. The app cannot see FDM progress or completion. In the queue, the item stays **Downloading** until you check FDM and select **Mark done** (or **Cancel** or **Remove**). FDM does not support benchmarks because its command line has no unattended test interface.
- **aria2c.** Install aria2c and make sure `aria2c.exe` is on `PATH`, or set its path manually. The app passes the folder, filename, allowed headers, and connection limit. It owns the aria2c process for queue downloads.
- **JDownloader 2.** Install JDownloader 2 and set its path if detection misses it. JDownloader is never closed or restarted by the app.
  - **FolderWatch mode (tracked):** In JDownloader, open **Settings > Extensions**, enable **Folder Watch**, fully close JDownloader, then start JDownloader again once. JDownloader creates a `folderwatch` folder next to `JDownloader2.exe`. Select **Refresh detection** in this app. Queue and benchmark downloads now use `.crawljob` files and track the target file. If the folder does not exist, open the folder shown in the status hint.
  - **LinkGrabber fallback (untracked):** If the `folderwatch` folder is missing, handoff uses `JDownloader2.exe -a URL`. JDownloader adds the link to its LinkGrabber; you must confirm it there. If JDownloader is already running, its launcher forwards the URL and exits with code 1. The queue checks the launcher output for proof of a running instance, shows a note on the item, and keeps it in **Downloading** until you select **Mark done**.
- **Motrix.** Install Motrix 2.7.1 or newer, start the desktop app, and install the command-line tool from **Motrix Settings > Integration**. The tool needs **Node.js 22 or newer**. The app finds Node.js on `PATH` or in the standard Windows install folders (`%ProgramFiles%\nodejs`, `%ProgramFiles(x86)%\nodejs`, `%LOCALAPPDATA%\Programs\nodejs`). If the CLI exists but Node.js is missing, the app shows a setup message and disables that manager.
- **IDM.** IDM is included from earlier versions, but it was not tested live in this release because IDM was not installed on the test computer. The app labels it **Untested in this release** in the Benchmark tab, **Internet Download Manager (untested)** in Queue tab menus and rows, and adds an untested note to IDM handoff results and queue items. Do not rely on it for critical downloads until it is verified.

**Manual paths:** Open the **Benchmark** tab, find the **Download managers** card, type or browse to the program, and press Enter. A valid manual path is used before automatic detection. To return to automatic detection, clear the path. The Queue tab uses the same paths.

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
| **Other sites / direct links** | Any `http://` or `https://` link | None | Direct file links can be copied or sent to a manager. HTML pages give **Action needed** with a browser hint. |

**Token-dependent downloads:** If a provider's download server needs an account token and does not offer an anonymous signed link, the app reports **Action needed**. Download managers and the browser never receive API tokens. Open the link in the browser instead.

## 5. Add and manage download links

**Resolve link tab:**

1. Paste one link in the box and select **Resolve**.
2. Read the status banner:
   - **Download link ready** (green) means the server returned a real file.
   - **Action needed** (amber) means the link is a web page, a folder, needs a credential, or needs browser verification. Use **Open in browser** or **Copy URL**.
   - **Link unavailable** (red) means the server rejected the link or the request failed. Read the hint.
3. Signed final URLs can expire. The result shows a note when the app detects an expiry. Resolve the original share link again to get a fresh final URL.

**Queue tab:**

1. Paste one or more links (one per line), choose the manager and priority for each item, and select **Add to queue**. You can also send the currently resolved link from the **Benchmark** tab.
2. Use **Start**, **Pause all**, **Resume all**, **Retry**, **Mark done**, **Cancel**, or **Remove** as needed.
   - **Mark done** is for untracked handoffs (FDM and JDownloader LinkGrabber). The queue records that you confirmed the file; it does not verify it.
   - **Retry** re-resolves the original link for expired-link failures.
3. Use search, the status filter, and drag handles to reorder waiting items.
4. Open **Settings** on the Queue tab to set the download folder, parallel or sequential mode, simultaneous limit, per-host limit, connections per download, automatic retry and limit, provider folders, and temporary-file cleanup.
5. The queue keeps waiting items, paused items, history, notifications, and settings after a restart. Completed, failed, cancelled, and removed items stay in history until you clear it.

**Benchmark tab:**

1. Resolve a link on the first tab if you want to use **Send resolved link**.
2. Select managers and choose test size, server speed cap, connections, repeats, and whether to delete temporary files.
3. Select **Start benchmark**. Read the dashboard for verified results and **Detailed results** for per-run data.
4. The app names a fastest manager only when at least two eligible managers each have at least two valid completed runs. A single run never names a fastest manager.

## 6. Troubleshooting

| Problem | What to do |
| --- | --- |
| A manager is not found | Install it or set its program path in the **Benchmark** tab, then select **Refresh detection**. In the queue, select **Refresh managers** after changing a path. |
| JDownloader says FolderWatch is missing | Enable **Folder Watch** in JDownloader under **Settings > Extensions**, restart JDownloader once, then select **Refresh detection**. Check that a `folderwatch` folder exists next to `JDownloader2.exe`. |
| Motrix says Node.js was not found | Install Node.js 22 or newer. The app checks `PATH` and the standard Node.js install folders. Then select **Refresh detection**. |
| Motrix says the local bridge is not reachable | Start the Motrix desktop app, wait for its main window, and try again. If bridge credentials are rejected, reinstall `@motrix/cli` from Motrix **Settings > Integration**. |
| A queue item stays Downloading with a note | FDM and JDownloader LinkGrabber are untracked. Check the file in that manager, then select **Mark done** or **Cancel**. |
| A link says Action needed | The link is a web page, a folder, needs verification, or needs an API token. Use **Open in browser** or **Copy URL**. For VikingFile verification pages, finish the check in the browser and paste the final link. |
| A download fails after starting | The signed URL may have expired. Select **Retry** to resolve the original link again. Turn on automatic retry for temporary failures and expired links. |
| A file is not marked Completed although the file exists | Wait for the stability check to finish. Some managers preallocate the full file size before the content is complete. If the manager reported completion but the file size or SHA-256 is wrong, the item fails with an integrity error. |
| The app window is slow or logs are needed | Open the log folder from the Activity card. Logs are in `%LOCALAPPDATA%\Universal Download Link Resolver\logs\`. URL query strings and secrets are redacted. |
| Settings look wrong or the app will not start | Close the app and rename or delete the `%LOCALAPPDATA%\Universal Download Link Resolver` folder to reset local data. This removes queue state and history, not downloaded files. |

## 7. Known limitations

- The executable is unsigned. Windows SmartScreen can warn on first start.
- IDM is **not live-tested** in this release. FDM is handoff-only and untracked. FDM and JDownloader LinkGrabber need manual **Mark done**.
- JDownloader FolderWatch requires a one-time JDownloader restart after enabling the add-on. The app never closes or restarts JDownloader, IDM, FDM, or Motrix.
- MEGA downloads open in the browser only.
- The app does not solve captchas, bypass logins, bypass paywalls, or bypass access controls.
- Chrome/Edge app-bound cookies (`v20`) cannot be read for VikingFile sign-in. Firefox, Zen Browser, and readable Chromium cookies are supported.
- Real provider accounts and tokens and IDM were not tested live. Provider APIs can change.
- Cloudflare Turnstile on VikingFile stops at **Action needed** until you finish verification in a browser.
- Queue resolution is anonymous and does not use browser cookies.

## 8. Privacy and security

- **No telemetry.** The app sends only the requests needed to resolve your links and the downloads you start. The benchmark uses `127.0.0.1` only.
- **API tokens stay in the environment.** `PIXELDRAIN_API_KEY`, `GOFILE_TOKEN`, `MEDIAFIRE_SESSION_TOKEN`, `GOOGLE_DRIVE_API_KEY`, `GOOGLE_DRIVE_ACCESS_TOKEN`, `DROPBOX_ACCESS_TOKEN`, and `ONEDRIVE_ACCESS_TOKEN` are read from the environment. They are not written to settings or history and are removed from every child process started for download managers. Tokens are sent only to the provider's approved API hosts and are not added to final URLs.
- **Browser cookies.** Cookies are read only after you tick the sign-in option and approve the consent dialog, only for VikingFile domains, and only in the Resolve link tab. They are sent only to VikingFile sites over HTTPS and are never written to logs, benchmark history, queue state, or download-manager commands. The app never changes browser data.
- **Safe headers only.** Handoff headers are limited to `Referer`, `User-Agent`, `Accept`, `Accept-Language`, and `Origin`. `Cookie`, `Authorization`, and other headers are rejected.
- **Redaction.** Logs replace URL query strings and fragments with `?<redacted>` and redact token, cookie, password, and authorization text. Error messages shown to you are sanitized.
- **Local data.** Queue state stores the original and resolved links, filenames, paths, settings, and history in `%LOCALAPPDATA%\Universal Download Link Resolver\queue\` because resume and re-resolution need them. No cookies, passwords, or API tokens are stored there. Protect your Windows account and profile folder as you would for any download app.
- **Temporary files.** Benchmark files live in the benchmark folder and are deleted by default. Queue partial files are kept when needed for resume. Logs rotate at 1 MB with 3 old files.
- **Checksums.** Compare the executable SHA-256 with the release checksum before you run it, especially because the app is unsigned.

For technical details, feature lists, and source build steps, see the main [README](../README.md).
