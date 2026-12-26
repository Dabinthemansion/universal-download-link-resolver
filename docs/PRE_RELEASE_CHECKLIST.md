# v2.2.0 Pre-release checklist and verification record

This record covers preparation of the first public GitHub pre-release of Universal Download Link Resolver 2.2.0, and the later `v2.2.0-pre.2` and `v2.2.0-pre.3` publications recorded at the end of this file. It is intentionally separate from the stable `v2.2.0` tag.

## Phase 1 — Protect the current version

- Original commit and annotated tag: `v2.2.0` at `9dab9b45332a71cc3da7bf1fc3afaf47bd354bdb` on `main`.
- New development branch: `pre-release/v2.2.0`.
- Existing `release/v2.2.0/` files were not edited, overwritten, or deleted. New release files are prepared under a separate folder, `release/v2.2.0-pre/`, with a separate pre-release tag.
- Baseline recorded before changes on `9dab9b4`:
  - 182 unit tests passed (89 existing, 44 download-manager, 23 benchmark, 26 queue).
  - `tools/ui_smoke.py` passed 29 checks.
  - Packaged executable `--self-test`: 8/8 checks, version 2.2.0, `frozen=true`.
  - Packaged executable: 26,735,743 bytes, SHA-256 `6620697171656a296f53a7d7333f587b71b632e932465204e84cf5c3ba40936f`.
  - Live manager results: aria2c and Motrix full + resume verified; JDownloader FolderWatch queue + benchmark verified in a separate copy; JDownloader LinkGrabber and FDM handoffs verified; IDM not installed and not tested live.

## Phase 2 — Clean-machine testing

**Status: simulated clean environment completed; a separate clean Windows 11 machine or VM was not available on this computer.**

What was tested:

- Copied the packaged executable to an empty temporary folder and started it with a stripped environment: `PATH` limited to `C:\Windows\System32;C:\Windows`, no Node.js on `PATH`, empty `ProgramFiles`/`ProgramFiles(x86)`, and separate `LOCALAPPDATA`, `APPDATA`, `USERPROFILE`, and `TEMP` folders outside the project.
- `--self-test` passed all 8 checks (`version=2.2.0`, `frozen=true`).
- `--resolve` against a local loopback test file returned **ready**, filename `clean-test.bin`, size `256.00 KB (262,144 bytes)`.
- The GUI started from the copied folder; its process path was the copied executable, and its log was written to the isolated `LOCALAPPDATA` folder, not the project folder.
- With the same empty environment and registry detection off, each manager reported a clear missing-manager message. Missing Node.js for a Motrix CLI shim now disables Motrix with a setup message.

What was not covered by this simulation:

- A real Windows 11 installation without Python, Node.js, build tools, or download managers was not available. The packaged executable was built as a PyInstaller one-file bundle, so it carries its own Python runtime and libraries; the clean-folder run confirms it starts without project files, Python, or Node.js.
- Installing and exercising download managers from scratch on a clean machine was not done. Available managers were tested on this computer with local loopback test files only:
  - **aria2c 1.37.0:** benchmark 4 MiB at 2 MiB/s, 2 connections, 2 repeats: 2/2 full completed and SHA-256 verified (average 1.94 MiB/s), 2/2 resume measured and SHA-256 verified. Live queue run paused at 1,523,712 bytes, resumed, completed with SHA-256 matched.
  - **Motrix 2.7.1 / Node.js 26.15.1 / `@motrix/cli` 0.5.0:** same benchmark conditions: 2/2 full completed and verified (average 1.69 MiB/s), 2/2 resume measured and verified. Test tasks removed afterwards.
  - **FDM 6.37.0.7199:** queue handoff verified in the earlier run; untracked by design. It was not opened again for this clean-machine pass (see Phase 8 for the December 23 live re-run).
  - **JDownloader 2:** FolderWatch queue and benchmark verified in an isolated copy with the official add-on in the earlier run; LinkGrabber handoff to the running installed JDownloader verified, including the code-1 note on the item. The app was not closed or restarted during this clean-machine pass (see Phase 8 for the December 23 live re-run).
  - **IDM:** not installed; not live-tested. Labelled **Untested in this release**.
- Queue error handling: a live 404 link in the queue failed with a clear action-needed message and was added to history. Automated queue tests cover temporary retries, expired links, retry limits, missing managers, integrity failures, cancellation, and restart recovery.

Before publishing a stable release, repeat the packaged-executable checks in a clean Windows 11 VM with each manager installed and with Node.js both absent and present.

## Phase 3 — Security audit

| Area | Result |
| --- | --- |
| Logs and signed URLs | URLs are redacted with `redact_url` before logging; query strings and fragments are removed. Error text is sanitized for URLs and token/cookie/password/authorization patterns. Existing redaction tests pass. |
| Credentials | API tokens come from environment variables and are not written to settings, queue state, history, benchmark history, or logs. Browser cookies are read only for VikingFile after explicit consent. |
| Child processes | All download-manager and helper child environments are cleaned of provider token variables regardless of key case. Only the five allowed handoff headers are passed; `Cookie`, `Authorization`, and other headers are rejected. |
| URL validation | Download-manager URLs and browser launches accept only `http://` and `https://`, without username/password or control characters; leading `-` URLs are rejected. Credential headers are restricted to approved HTTPS hosts. |
| Temporary files | Benchmark temporary files are deleted by default; kept-file deletion refuses paths outside the benchmark downloads folder. JDownloader launcher output uses an anonymous temporary file that is closed when the driver closes; it is read only for the running-instance check and never logged or shown. Queue and settings writes use a temporary file in the data folder plus `os.replace`. |
| Queue and history storage | Stored locally under `%LOCALAPPDATA%\Universal Download Link Resolver\`; queue state keeps original and resolved links because resume and re-resolution need them, and contains no cookies, passwords, or API tokens. |
| Dependencies | `pip-audit -r requirements.txt` reported: **No known vulnerabilities found** for the pinned runtime dependencies (`customtkinter==6.0.0`, `cryptography==51.0.1`). `pip-audit -r requirements-dev.txt` reports `pillow 13.0.0` with `CVE-2026-137940` and no fix version. Pillow is used only by the developer icon tool (`tools/make_icon.py`), not by the app. `PIL` is excluded from the PyInstaller bundle in the spec file, and the rebuilt executable is rescanned to confirm that Pillow code and binaries are not inside it. |
| Personal information | Tracked files, the packaged executable, and the source ZIP were scanned for the local user name, project folder name, project ID, and `C:\Users\...` paths: none found. The new pre-release publish instructions use placeholders, not the local workspace path. |
| Hidden files | `.venv/`, `.freebuff/`, `build/`, `dist/`, `release/`, `.env`, and cache files are ignored by git and excluded from the source archive. |
| Executable and source archive | The release folder is generated from the tagged commit; `SHA256SUMS.txt` is checked with `sha256sum -c`; the executable copy is compared byte-for-byte with `dist\`; the bundled file list is checked for absence of `PIL`/`_imaging`. |

No security checks were removed or weakened to make a download work.

## Phase 4 — Download manager integration improvements

- **FDM:** No supported interface for progress or completion tracking was found in the documented command line; the app keeps FDM as untracked handoff. The queue item note, start status detail, handoff note, README and user guide now explicitly tell you to check FDM and select **Mark done** when the file is complete. FDM benchmarks remain disabled.
- **JDownloader 2:** Setup hints, detection status, preflight error, handoff note, queue note, README and user guide now state that Folder Watch must be enabled in JDownloader and JDownloader restarted once before the `folderwatch` folder appears. LinkGrabber fallback stays clearly untracked.
- **IDM:** Added a `live_verified` capability flag and a shared `manager_display_name` helper. The app shows **Untested in this release** in the Benchmark manager status, **not live-tested** in capabilities, **Internet Download Manager (untested)** in Queue tab menus, rows, settings and history labels, and adds untested notes to IDM handoff results, benchmark drivers and queue items. The capability note says IDM has only fake-executable tests. Documentation keeps IDM marked untested.
- **Motrix and aria2c:** Retested live after the changes: full downloads, resume, and SHA-256 verification passed for both (results above).
- **Motrix missing Node.js:** Detection now checks for Node.js when the CLI is a `.cmd`, `.bat`, `.js`, `.mjs`, or `.cjs` file. If Node.js is missing, the manager is disabled with a setup message instead of appearing ready.

## Phase 5 — Documentation and user experience

- Added [USER_GUIDE.md](USER_GUIDE.md) with installation, first-time setup, supported download managers, supported hosts and limits, adding and managing links, configuring managers, troubleshooting, known limitations, and privacy and security.
- README now links the user guide, has a quick troubleshooting section, and keeps the detailed reference material.
  - In-app messages improved for missing/unavailable managers: missing Node.js for Motrix, FolderWatch restart requirement for JDownloader, IDM untested labels in both tabs and in handoff/queue notes, and manual Mark done wording for untracked FDM and JDownloader LinkGrabber items.
- New pre-release notes and publish steps are separate from the protected `release/v2.2.0/` files.

## Verification after changes

> **Scope note (later local rebuilds):** The test counts, hashes and release-folder comparison below record the earlier `v2.2.0-pre.1` pre-release build. They are kept as history. A later local-only rebuild of `dist\Universal Download Link Resolver.exe` (20,462,879 bytes, 19.5 MiB, SHA-256 `ad800b44d9f6bd6cf8885d7813ef48804a61235bbd4c9225d4e73504c4b0bc18`) includes the open-sheet UI pass, the DataNodes and FileKeeper providers, and the new Relay icon. That rebuild passed 195 unit tests and the 29-check UI smoke test against source, and the frozen executable passed the 8-check self-test and resolved a local loopback file (`ready`, `demo.bin`) in a clean folder with a stripped environment. Its window opened with the title **Universal Download Link Resolver** and showed the new Overview layout. It did not change `release/v2.2.0-pre/`, `release/v2.2.0/`, any tag, or any remote repository.

- Unit tests: **184 passed** (89 existing, 46 download-manager, 23 benchmark, 26 queue).
- UI smoke checks: **29 passed**, including checks for the IDM untested label in the Benchmark capability line, manager status with a manual path, and Queue tab manager menu.
- Packaged executable built for this pre-release (then copied to `dist\Universal Download Link Resolver.exe` and `release/v2.2.0-pre/`): 20,357,167 bytes (19.4 MiB), SHA-256 `b1ae7f942ef2bc422e15b45b362661462dd7ce578d0f22c63c27eefd6da97948`.
  - `--self-test`: 8/8 checks passed (`version=2.2.0`, `frozen=true`).
  - `--resolve` on the live VikingFile link returned `PPSA14376.exfat` and `6.03 GB (as listed by VikingFile)`.
  - Clean-folder stripped-environment run: self-test 8/8, local resolve **ready** (`clean-test.bin`), window titled **Universal Download Link Resolver**, log written only to the isolated app-data folder.
  - Pillow exclusion: executable and build TOC scans found no `PIL` modules, `_imaging`, `PIL.Image` or Pillow strings in the bundle; the executable size dropped from 27.15 MB to 20.36 MB after excluding Pillow. UI smoke checks pass without Pillow.
- Pre-release tag: `v2.2.0-pre.1` on branch `pre-release/v2.2.0`. The stable tag `v2.2.0` remains at `9dab9b4`.
- Pre-release files: `release/v2.2.0-pre/` contains the executable, source ZIP, `SHA256SUMS.txt`, `PRE_RELEASE_NOTES.md` and `GITHUB_PUBLISH.md`. `SHA256SUMS.txt` passes `sha256sum -c`; at the time of that pre-release, the executable copy matched `dist\` byte for byte. The later local rebuild changed `dist\` only; `release/v2.2.0-pre/` still holds the old executable recorded above.

## Phase 6 — Download Management Improvements

- **Download Tools page** (in `vikingfile_resolver/download_tools/`, with `download_tools_panel.py` kept as a compatibility facade):
  - **Duplicate Detection:** URL fingerprints (fragment and host case normalized), checks against the pasted batch, queue, completed history and existing files; saved SHA-256 history for completed tracked files up to 128 MiB; previous-file flags and duplicate-content notes. Manual **Mark done** for untracked managers records no hash.
  - **Bandwidth Controller:** global and aria2c-only limits in KiB/s, saved in queue settings. The global cap is split across active aria2c downloads when each starts. Other managers report that speed limits are not supported.
  - **Download Collections:** named collections, save, queue all, JSON export/import with limits (100 collections, 500 links each, 2 MiB import), atomic imports and validation.
  - **Host Health Monitor:** passive totals from queue resolutions only, no probes; `health.json` stores counts, timings, recent outcomes and a sanitized latest error without URLs.
- **Tests:** 22 download-tools tests; 1 Download Tools smoke check; README and user guide sections.
- **Not supported by design:** speed limits for managers other than aria2c; collections are local files only; host health has no active checks.

## Phase 7 — Clipboard Monitoring

- Optional clipboard monitoring, off by default (**Settings > 02 / Clipboard Monitoring**), saved as a strict boolean in `preferences.json`.
- A pure helper (`vikingfile_resolver/clipboard_monitor.py`) detects exactly one supported link: a link for one of the ten providers or one direct `http(s)` link whose path ends with a file-style extension (2–10 alphanumeric characters, not `.html`, `.htm`, `.xhtml` or `.shtml`). Text with spaces, line breaks, bare words or more than 2048 characters is ignored.
- Polling runs about every 0.7 s using a SHA-256 fingerprint of the clipboard text. Unrelated text is not kept after the check and is never shown, saved or logged. The notice shows the provider name and the redacted link (`redact_url`: query becomes `?<redacted>`, fragment and user info are removed).
- **Resolve link** fills Link Resolver and starts a normal resolve; it never queues or downloads, and if a resolve is already running the notice stays open for a retry. **Ignore** hides the notice while the clipboard is unchanged. The notice closes when the clipboard changes to different text, when monitoring is turned off, or when the app's own **Copy URL** copies a different link. An unreadable clipboard snapshot keeps the current state.
- UI work in this phase: `download_tools_panel.py` split into the `download_tools/` package; lazy theme refresh (shell and visible page only, deferred rebuild or retint when shown, Overview retints its static widgets); `collect_tk_garbage()` keeps Tk variable finalizers off the queue worker thread, which was the cause of the slow, sometimes stalling smoke run.
- **Tests:** 8 clipboard-monitor tests; 1 clipboard smoke check (34 checks in total). Three consecutive smoke runs after the garbage-collection fix took 48–49 s; later runs in this phase took 51–70 s, all with 34 PASS and no deallocator warnings.
- **Known limits:** monitoring works only while the app runs; resolving a live provider link from the notice was not run (the smoke check uses a copied Pixeldrain link and a local demo file).

## Phase 8 — Testing and Security

**Status: completed December 23, 2026 on Windows 11 with local fixtures and local loopback files. No release folder, tag or remote was changed. Download-manager checks were extended by a later live re-run against commit `d855c86` (see below).**

1. **Unit tests:** 296 passed in 41.6 s (`python -m unittest discover -s tests -q`): 44 provider, 21 provider-extension, 24 resolver, 19 cookie, 8 FDM, 3 browser-launch, 2 logging, 12 analytics, 46 download-manager, 23 benchmark, 27 queue, 24 routing, 13 batch-inspector, 22 download-tools and 8 clipboard-monitor tests.
2. **UI smoke:** 34 checks passed with isolated `LOCALAPPDATA` and UI folders, `UI_SMOKE_OK`, 68 s, no deallocator warnings.
3. **Executable:** rebuilt with PyInstaller 6.22.3 on Python 3.15.0 to 20,671,096 bytes, SHA-256 `3c7b58ee3abcdfe0c62b8529a8e470367254e51f54e455d07fa332bd1bb5d5a4`. In a copied clean folder with a stripped environment: `--self-test` 8/8 (version 2.2.0, `frozen=true`), `--resolve` on a local loopback file returned **ready** (`phase8-clean.bin`, 256.00 KB), and the GUI started and wrote its log only to the isolated `LOCALAPPDATA` folder. Archive scan found the new modules and no `PIL` or `_imaging` entries. The rebuild was copied byte-identical to `dist\`; the previous `dist\` executable was moved aside because an app instance was still running from it, and that instance was not closed.
4. **Providers:** all ten built-ins detected locally in priority order. The 44 provider, 21 provider-extension and 24 resolver tests passed against local fixtures. A live anonymous check of the VikingFile link returned **Action needed** (verification page) with filename `PPSA14376.exfat` and listed size `6.03 GB (as listed by VikingFile)`. The other providers' API success paths were not live-tested; no real accounts or tokens were used.
5. **Download managers:** detection reported FDM, aria2c, JDownloader 2 and Motrix ready; IDM is not installed and stays labelled untested. All 46 adapter tests passed; the live aria2c benchmark full + resume test passed in the suite. A separate live aria2c queue run (4 MiB at a 2 MiB/s cap, 2 connections) paused at 1,048,576 bytes, restored the Paused item after the engine was closed and reopened, resumed, completed with SHA-256 matched and left no `.aria2` file. A 404 link failed cleanly; manual **Retry** re-queued it and it failed again with the retry note. The Motrix benchmark, Motrix queue pause/resume, an FDM handoff and a JDownloader LinkGrabber handoff were not covered in that first pass; they were re-run later on December 23 against commit `d855c86` (see the re-run note below).
6. **Pause, resume, retry and persistence:** covered by the live run above and by 27 queue tests (bounded retries, expired links, retry limits, restart restoration, pause/resume all, manager changes, cancellation, integrity checks).
7. **Analytics:** 12 tests passed. A report built from the live queue history showed aria2 with 3 entries, 1 completed and 2 failed, 1 measured time, average speed about 1.27 MiB/s and peak about 1.90 MiB/s. A controlled snapshot (1 MiB total, 50% done, 1.25 MiB/s average) returned 50.0% and a 0.40 s ETA.
8. **Provider extensions:** 21 tests passed with a runtime-registered extension that read metadata with a Bearer token and resolved a local loopback fixture file, plus browser fallback, credential isolation, API host allowlist, blocked result leaks, detection/metadata/result validation, safe internal errors and child-environment stripping.
9. **Credential and URL redaction:** a live local queue and resolve run used fake `PIXELDRAIN_API_KEY` and `GOOGLE_DRIVE_API_KEY` values and a URL with `?token=...`. A scan of every file in the isolated app-data, log, benchmark and queue folders (8 files) found no API key value; the query token was absent from the logs and the host health file. Queue state keeps the user's pasted URL by design. No security check was removed or weakened.
10. **Dependencies:** `pip-audit -r requirements.txt` reported **No known vulnerabilities found**. `pip-audit -r requirements-dev.txt` reported `pillow 13.0.0` with `CVE-2026-137940` and no fix version; Pillow is used only by developer tools and is excluded from the executable.

**Known gaps from this pass:** IDM is untested live; FDM and JDownloader LinkGrabber handoffs are untracked by design, and the JDownloader test link was delivered to the running app but not confirmed or downloaded in the LinkGrabber; only VikingFile and a local direct link were checked live for provider answers; the frozen window was started and closed by the clean-folder check but not driven through a full interactive session (the source UI smoke covers the pages).

### December 23 live download-manager re-run (commit `d855c86`)

Run from source on the committed code with local loopback files only. Motrix 2.7.1, FDM 6.37.0.7199 and JDownloader 2 (2.0.261130, build revision 50639) were started for the checks; IDM stayed untested. Motrix, FDM and JDownloader were closed afterwards and no test processes were left.

- **Motrix benchmark:** 4 MiB at 2 MiB/s, 2 connections, 2 repeats. The manager reported installed, available, benchmark and resume supported. 2/2 full runs completed and verified (2.37 s and 2.34 s; 1.68 and 1.71 MiB/s; peak 2.12 MiB/s; 2 connections and 2 server requests each). 2/2 resume runs measured and verified (resumed from 2,359,296 bytes; 1.07 s and 1.12 s; 1.63 and 1.56 MiB/s; one Range request each). Temporary files were deleted. The four completed benchmark tasks stayed listed in Motrix, as documented; they were removed with `motrix --json remove` and the task list was checked again (0 test tasks).
- **Motrix queue pause/resume:** 4 MiB at 1 MiB/s, 2 connections. Pause was sent through the bridge at 1,048,576 bytes reported; the item became **Paused** with a `...bin.motrix` part file of 1,179,648 bytes that stayed unchanged for 0.8 s. Resume continued the same task, and the item reached **Completed** at 4,194,304 bytes with SHA-256 matched; the part file was removed, the history entry was **Completed**, and the Motrix task was removed afterwards (0 test tasks left).
- **FDM handoff:** one queue handoff of a 1 MiB local file. FDM was not running before; a new `fdm.exe` process appeared. The item stayed untracked in **Downloading** with the handoff note, **Mark done** moved it to **Completed** and history, and the test-started FDM process was closed afterwards. No file was verified (untracked by design).
- **JDownloader handoff:** one queue handoff of a 1 MiB local file. No `folderwatch` folder exists next to `JDownloader2.exe`, so the LinkGrabber `-a` path was used. With JDownloader running, its launcher logged "existing jD instance found!" and "Send parameters to existing jD instance and exit", exited with code 1, and the queue added the "already running ... forwarded the link" note. The running instance logged `StartupParameterHandler ... Incomming Message: [-a, http://127.0.0.1:<port>/benchmark/vfr-phase8-jdownloader-handoff.bin]`. The item stayed untracked in **Downloading**; **Mark done** moved it to **Completed** and history. The link was not confirmed or downloaded in the LinkGrabber, so no file was verified.

## Phase 9 — Documentation

- `README.md`: clipboard monitoring section, provider extension summary with a link to the developer guide, updated test and smoke counts, Phase 8 verification notes, pass limits, project layout and a provider-extension test summary.
- `docs/USER_GUIDE.md`: clipboard monitoring steps, privacy and troubleshooting entries, local data note, and verification notes for download managers and hosts.
- `docs/PROVIDER_EXTENSIONS.md` (new): developer guide for provider extensions: worked example, `ExtensionProvider` hook flow, `ProviderContext` helpers, declaration and validation rules, runtime checks, error kinds, test checklist, steps for adding a built-in provider, built-in capability table and limitations (including no automatic plugin loading in 2.2.0).
- Provider support tables in `README.md` (**Supported hosts**, **Provider notes and limits**, **API tokens and environment variables**) and download-manager compatibility tables in `README.md` and `docs/USER_GUIDE.md` were reviewed against the code and tests; no capability was added or exaggerated. Installation, troubleshooting, security and privacy sections in both files were reviewed and updated where behaviour changed.
- `release/v2.2.0-pre/` notes were not edited because they describe the earlier `pre.1` build; no release folder or tag was changed.

## Published pre-release — v2.2.0-pre.2 (December 24, 2026)

- **Release:** [Universal Download Link Resolver v2.2.0-pre.2](https://github.com/Dabinthemansion/universal-download-link-resolver/releases/tag/v2.2.0-pre.2) is published on GitHub as a pre-release (release id `495488806`, published `2026-12-24T01:48:32Z`). It is not a stable release, and GitHub has no stable `v2.2.0` tag or release.
- **Tag and commit:** local annotated tag `v2.2.0-pre.2` (tag object `abb7dc0256deff8a9c77611008296a3d6ecf51e2`) points to commit `4159820d748ad4d7424215c31bc00ac113ebfa47` (short `4159820`) on branch `pre-release/v2.2.0`. Only this tag was pushed to `origin`; no branch was pushed.
- **Assets:**

| Asset | Size | SHA-256 |
| --- | --- | --- |
| `Universal.Download.Link.Resolver.exe` (label `Universal Download Link Resolver.exe`) | 20,671,096 bytes | `3c7b58ee3abcdfe0c62b8529a8e470367254e51f54e455d07fa332bd1bb5d5a4` |
| `universal-download-link-resolver-2.2.0-pre.2-source.zip` | 921,679 bytes | `35bc6dce8172bc1f1679ba7093ba6d89d0e95fb2ff6f6ffc68037c9955e3e855` |
| `SHA256SUMS.txt` | 225 bytes | `e81ec649ed4760f0261210879e67c5d6bdc82b259fbaee21b21407a0b8019286` |

- **Publish checks:** the published release notes match `release/v2.2.0-pre.2/PRE_RELEASE_NOTES.md`; all three public asset downloads match the local files byte-for-byte; the release is marked **Pre-release**, and the release page returned HTTP 200.
- **Unchanged:** remote branches `main` and `pre-release/v2.2.0` stay at `cde793c2cf8173612159d28176979add4f9c357b`; the `v2.2.0-pre.1` tag and release are unchanged; the local `v2.2.0` tag and `main` branch stay at `9dab9b4`. This documentation commit comes after the tag; it does not move the tag, the release or the remote branches.
- **Local release folder:** `release/v2.2.0-pre.2/` (ignored by git) holds the executable, source ZIP, `PRE_RELEASE_NOTES.md`, `GITHUB_PUBLISH.md` (with the published status) and `SHA256SUMS.txt`. GitHub replaces spaces in asset names with dots, so the executable asset is `Universal.Download.Link.Resolver.exe`; `SHA256SUMS.txt` uses the spaced name `Universal Download Link Resolver.exe`.
- **Screenshots refreshed (December 24, 2026, after publication):** the seven README screenshots (`docs/overview.png`, `docs/screenshot.png`, `docs/benchmark.png`, `docs/benchmark-live.png`, `docs/queue-light.png`, `docs/queue-dark.png`, `docs/overview-dark.png`) were captured again with `tools/ui_preview.py` from the `v2.2.0-pre.2` code at 1320×900: Overview light (idle), Link Resolver after a local two-redirect demo resolve, Speed Benchmark live and finished after a real aria2c run (4 MiB, 2 MiB/s, 2 repeats; 1.94 MiB/s average), Download Queue light and dark with three queued items during a real aria2c download, and Overview dark with the Ember accent. They replace the earlier images that showed the eight-item navigation rail; the new images show the eleven-page rail with Batch Inspector, Download Tools and Analytics. Image file names and README links are unchanged. `tools/ui_preview.py` now gives each of the three queue test items its own URL so the duplicate check accepts all three. This documentation and developer-tool change comes after the `v2.2.0-pre.2` tag; it does not move the tag, the release assets or the remote branches.
- **Neutral screenshot download folder (December 24, 2026, same day):** the first refreshed images showed `C:\Users\<local user>\Downloads` and a `C:\Users\<local user>\AppData\Local\Temp\...` queue folder, which conflicted with the Phase 3 personal-information check. `tools/ui_preview.py` now creates its temporary preview folder under `%SystemRoot%\Temp` (falling back to `%ProgramData%`) and saves a neutral `downloads` folder in the temporary queue settings before the window starts. The Link Resolver, Download Queue and Settings captures therefore show a neutral temp path with no user name or `C:\Users\...` path, and the tool deletes the preview folder when done. `docs/screenshot.png`, `docs/queue-light.png` and `docs/queue-dark.png` were recaptured from the same `v2.2.0-pre.2` code; the other four README images contain no folder paths and were reused from the earlier capture. The seven tracked PNGs and the text files contain no local user name or `C:\Users\...` path. This documentation and developer-tool change comes after the `v2.2.0-pre.2` tag; it does not move the tag, the release assets or the remote branches.

## Published pre-release — v2.2.0-pre.3 (December 26, 2026)

- **Release:** [Universal Download Link Resolver v2.2.0-pre.3](https://github.com/Dabinthemansion/universal-download-link-resolver/releases/tag/v2.2.0-pre.3) is published on GitHub as a pre-release (release id `498869669`, published `2026-12-26T21:18:32Z`). It is not a stable release, and GitHub has no stable `v2.2.0` tag or release.
- **Tag and commit:** local annotated tag `v2.2.0-pre.3` (tag object `128fa3ccca89f40cdce1e4aad93c5ba88eb37061`) points to commit `bc9a58ed68188ccba5704aa0d5dd956966a2e240` (short `bc9a58e`) on branch `pre-release/v2.2.0`, which adds the four liquid-glass looks, the BZZHR provider and the Overview Active Queue fix. Only this tag was pushed to `origin`; no branch was pushed.
- **Assets:**

| Asset | Size | SHA-256 |
| --- | --- | --- |
| `Universal.Download.Link.Resolver.exe` (label `Universal Download Link Resolver.exe`) | 20,708,895 bytes | `fade91706142ff53a9998903141dad4333593136b38c9a79ea60bf0921da323d` |
| `universal-download-link-resolver-2.2.0-pre.3-source.zip` | 10,575,284 bytes | `00ee6edbd7eec519ee20212e10c21102177e6f3733b5a3f510aa5d9854134743` |
| `SHA256SUMS.txt` | 225 bytes | `cc7747b2dffdc6307311de7bc06dff361365927df42b02eea5bf535b87639af4` |

- **Publish checks:** the published release notes match `release/v2.2.0-pre.3/PRE_RELEASE_NOTES.md`; all three public asset downloads match the local files byte-for-byte; the release is marked **Pre-release**, and the release page returned HTTP 200.
- **Unchanged:** remote branches `main` and `pre-release/v2.2.0` stay at `cde793c2cf8173612159d28176979add4f9c357b`; the `v2.2.0-pre.1` and `v2.2.0-pre.2` tags and releases are unchanged; the local `v2.2.0` tag and `main` branch stay at `9dab9b4`. This documentation commit comes after the tag; it does not move the tag, the release or the remote branches.
- **Local release folder:** `release/v2.2.0-pre.3/` (ignored by git) holds the executable, source ZIP, `PRE_RELEASE_NOTES.md`, `GITHUB_PUBLISH.md` (with the published status) and `SHA256SUMS.txt`. GitHub replaces spaces in asset names with dots, so the executable asset is `Universal.Download.Link.Resolver.exe`; `SHA256SUMS.txt` uses the spaced name `Universal Download Link Resolver.exe`.
