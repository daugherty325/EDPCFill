const { test } = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { updateOnStartup } = require("./updater");

function fixture() {
  const updater = new EventEmitter();
  const installEvents = new EventEmitter();
  const calls = [];
  const cancellationToken = { cancel: () => calls.push("cancel") };
  updater.checkForUpdates = async () => ({ isUpdateAvailable: true, updateInfo: { version: "2.0.0" }, cancellationToken });
  updater.downloadUpdate = async (token) => { assert.equal(token, cancellationToken); calls.push("download"); };
  updater.quitAndInstall = (silent, restart) => {
    assert.equal(silent, true);
    assert.equal(restart, true);
    calls.push("install");
    installEvents.emit("before-quit-for-update");
  };
  return { updater, installEvents, calls, status: () => {}, logger: { warn() {} } };
}

test("downloads then silently installs and restarts a newer release", async () => {
  const f = fixture();
  assert.equal(await updateOnStartup(f), true);
  assert.deepEqual(f.calls, ["download", "install"]);
  assert.equal(f.updater.allowPrerelease, false);
  assert.equal(f.updater.allowDowngrade, false);
  assert.equal(f.updater.autoInstallOnAppQuit, false);
});

test("opens normally when no update is available", async () => {
  const f = fixture();
  f.updater.checkForUpdates = async () => ({ isUpdateAvailable: false });
  assert.equal(await updateOnStartup(f), false);
  assert.deepEqual(f.calls, []);
});

for (const stage of ["checkForUpdates", "downloadUpdate"]) {
  test(`${stage} failure opens current version without installing`, async () => {
    const f = fixture();
    f.updater[stage] = async () => { throw new Error("Network or checksum failure"); };
    assert.equal(await updateOnStartup(f), false);
    assert.ok(!f.calls.includes("install"));
  });
}

test("a late check cannot restart the editor after startup timed out", async () => {
  const f = fixture();
  let finish;
  f.updater.checkForUpdates = () => new Promise((resolve) => { finish = resolve; });
  assert.equal(await updateOnStartup({ ...f, checkTimeout: 5 }), false);
  finish({ isUpdateAvailable: true, updateInfo: { version: "2.0.0" } });
  await new Promise(setImmediate);
  assert.deepEqual(f.calls, []);
});

test("a stuck download is cancelled and never installed", async () => {
  const f = fixture();
  f.updater.downloadUpdate = () => new Promise(() => {});
  assert.equal(await updateOnStartup({ ...f, downloadTimeout: 5 }), false);
  assert.deepEqual(f.calls, ["cancel"]);
});

test("installer error falls back to opening the current version", async () => {
  const f = fixture();
  f.updater.quitAndInstall = () => f.updater.emit("error", new Error("Installer failed"));
  assert.equal(await updateOnStartup(f), false);
});
