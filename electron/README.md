# MTG Art Picker desktop packaging

The Electron shell starts the Python web backend on a private local port and
closes only the backend process it owns. It never starts the bulk cache
migration. It starts its own select-first backend on a free port.

Build on Windows:

1. Install Node dependencies with `pnpm install`.
2. Install PyInstaller in the selected build Python environment.
3. Set `MTG_ART_PICKER_BUILD_PYTHON` if `python` is not on PATH.
4. Run `pnpm run build:backend`.
5. Run `pnpm run dist`.

The installer is written to `release`. The multi-gigabyte art cache is not
embedded. Installed settings and new cache files live in the user's app-data
folder. This locally built installer seeds the current settings on first launch
when that cache path exists, so it safely reuses the ongoing cache and its GPU
lock. On another computer it falls back to a fresh user cache.

## Automatic updates

Installed Windows builds check public GitHub releases in
`daugherty325/EDPCFill` each time the app starts. Before opening the editor,
the app downloads a newer stable version, verifies it through electron-updater,
then runs the NSIS installer silently and relaunches. Settings and caches remain
in user app-data. Source runs skip updates. Only one app instance runs at a time.

An unavailable release, missing metadata, offline connection, failed download,
or failed installation lets the current version open. Checks time out after
10 seconds; downloads time out and cancel after 10 minutes. Updates never start
after the editor has opened. Windows may request elevation when required by
the existing installation.

For each release, increase `package.json`'s version, rebuild the backend if it
changed, and run `pnpm run dist`. Publish these matching files together to a
stable GitHub release tagged `v<version>`:

- `MTG-Art-Picker-Select-First-Setup-<version>.exe`
- `MTG-Art-Picker-Select-First-Setup-<version>.exe.blockmap`
- `latest.yml`

Publish the release only after all three assets are uploaded. Local builds do
not publish automatically. No GitHub token is embedded in the app. Older builds
without the updater need one manual installation of version 1.3.17 or newer.

Run updater tests with `pnpm run test:updater`.
