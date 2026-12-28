// Keep startup updates ahead of the editor so automatic restarts cannot lose work.
async function updateOnStartup({ updater, installEvents, status, logger = console, checkTimeout = 10000, downloadTimeout = 600000 }) {
  updater.autoDownload = false;
  updater.autoInstallOnAppQuit = false;
  updater.allowPrerelease = false;
  updater.allowDowngrade = false;
  updater.logger = logger;
  updater.on("error", (error) => logger.warn("Automatic update failed:", error.message));
  updater.on("download-progress", (progress) => status(`Downloading update… ${Math.round(progress.percent)}%`));

  async function bounded(promise, milliseconds, cancel = () => {}) {
    let timer;
    try {
      return await Promise.race([
        promise,
        new Promise((_, reject) => {
          timer = setTimeout(() => {
            reject(new Error("Update timed out; opening the current version."));
            cancel();
          }, milliseconds);
        }),
      ]);
    } finally {
      clearTimeout(timer);
    }
  }

  try {
    status("Checking GitHub for updates…");
    const result = await bounded(updater.checkForUpdates(), checkTimeout);
    // The updater compares semantic versions and rejects older/prerelease releases.
    if (!result || !result.isUpdateAvailable) return false;
    status(`Downloading version ${result.updateInfo.version}…`);
    await bounded(updater.downloadUpdate(result.cancellationToken), downloadTimeout, () => result.cancellationToken.cancel());
    status("Installing update and restarting…");
    // Installation errors can be emitted asynchronously instead of thrown.
    return await new Promise((resolve) => {
      updater.once("error", () => resolve(false));
      installEvents.once("before-quit-for-update", () => resolve(true));
      updater.quitAndInstall(true, true);
    });
  } catch (error) {
    logger.warn("Opening without an update:", error.message);
    return false;
  }
}

module.exports = { updateOnStartup };
