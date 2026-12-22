# v2.2.0 Pre-release checklist and verification record

This record covers preparation of the first public GitHub pre-release of Universal Download Link Resolver 2.2.0. It is intentionally separate from the stable `v2.2.0` tag.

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
  - **FDM 6.37.0.7199:** queue handoff verified in the earlier run; untracked by design. It was not opened again for this pass.
  - **JDownloader 2:** FolderWatch queue and benchmark verified in an isolated copy with the official add-on in the earlier run; LinkGrabber handoff to the running installed JDownloader verified, including the code-1 note on the item. The app was not closed or restarted.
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

- Unit tests: **184 passed** (89 existing, 46 download-manager, 23 benchmark, 26 queue).
- UI smoke checks: **29 passed**, including checks for the IDM untested label in the Benchmark capability line, manager status with a manual path, and Queue tab manager menu.
- Packaged executable (`dist\Universal Download Link Resolver.exe`): 20,357,167 bytes (19.4 MiB), SHA-256 `b1ae7f942ef2bc422e15b45b362661462dd7ce578d0f22c63c27eefd6da97948`.
  - `--self-test`: 8/8 checks passed (`version=2.2.0`, `frozen=true`).
  - `--resolve` on the live VikingFile link returned `PPSA14376.exfat` and `6.03 GB (as listed by VikingFile)`.
  - Clean-folder stripped-environment run: self-test 8/8, local resolve **ready** (`clean-test.bin`), window titled **Universal Download Link Resolver**, log written only to the isolated app-data folder.
  - Pillow exclusion: executable and build TOC scans found no `PIL` modules, `_imaging`, `PIL.Image` or Pillow strings in the bundle; the executable size dropped from 27.15 MB to 20.36 MB after excluding Pillow. UI smoke checks pass without Pillow.
- Pre-release tag: `v2.2.0-pre.1` on branch `pre-release/v2.2.0`. The stable tag `v2.2.0` remains at `9dab9b4`.
- Pre-release files: `release/v2.2.0-pre/` contains the executable, source ZIP, `SHA256SUMS.txt`, `PRE_RELEASE_NOTES.md` and `GITHUB_PUBLISH.md`. `SHA256SUMS.txt` passes `sha256sum -c`; the executable copy matches `dist\` byte for byte.
