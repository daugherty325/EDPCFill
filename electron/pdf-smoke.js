const {app, dialog} = require('electron');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const dir = fs.mkdtempSync(path.join(app.getPath('temp'), 'picker-test-'));
app.setPath('userData', dir);
const dest = path.join(dir, 'test.pdf');
dialog.showSaveDialog = async (_win, options) => {
  assert.equal(options.defaultPath, 'test.pdf');
  return {filePath: dest, canceled: false};
};
const deadline = setTimeout(() => { console.error('PDF smoke test timed out'); app.exit(2); }, 60000);
app.on('browser-window-created', (_, win) => {
  win.webContents.once('did-finish-load', async () => {
    try {
      const saved = await win.webContents.executeJavaScript(`(async () => {
        const item = {kind:'list',title:'Deck',entries:[{name:'Forest',quantity:20}]};
        const {operation_id} = await api('/api/start-pdf', {
          method:'POST',body:JSON.stringify({filename:'test',print_items:Array(99).fill(item)})
        });
        const status = await waitForOperation(operation_id, () => {});
        if (!status.native_save || status.page_count !== 11) throw Error('Expected 11 pages in desktop mode');
        return globalThis.artPicker.savePdf(operation_id,status.filename);
      })()`);
      assert.equal(saved, true);
      const data = fs.readFileSync(dest, 'latin1');
      assert.ok(data.startsWith('%PDF-'));
      assert.equal(data.match(/\/Type\s*\/Page\b/g).length, 11);
      console.log('Verified 11-page native PDF save');
      clearTimeout(deadline);
      app.quit();
    } catch (error) {
      console.error(error);
      app.exit(1);
    }
  });
});
require('./main');
