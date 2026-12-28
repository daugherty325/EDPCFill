const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

// Exercise the shipped UI handlers with a small DOM substitute.
const source = fs.readFileSync(path.join(__dirname, '../outputs/mtg_art_picker_web.py'), 'utf8');
function section(start, end) {
  return source.slice(source.indexOf(start), source.indexOf(end, source.indexOf(start)));
}
function setup() {
  const nodes = new Map();
  function node(id) {
    if (!nodes.has(id)) nodes.set(id, {
      value: '', hidden: false, checked: false, style: {}, handlers: {},
      addEventListener(event, handler) { this.handlers[event] = handler; },
      replaceChildren() {}, appendChild() {}, closest() { return this; },
    });
    return nodes.get(id);
  }
  const els = Object.fromEntries(['listCardTitle', 'addDecklistCard', 'addSideboardCard', 'addPrintImages', 'printModal', 'deckText'].map(id => [id, node(id)]));
  const state = {printCards: [{name: 'Deck A card', preference_id: 'a'}], printHistory: [], standaloneDecks: [], listsOnly: false,
    deckSections: {mainboard: [{name: 'Forest', quantity: 20}]}};
  els.listCardTitle.value = 'Deck A';
  els.addDecklistCard.checked = true;
  const settings = {card_width_mm: 63, card_height_mm: 88};
  const context = vm.createContext({state, els, document: {getElementById: node, createElement: () => node(Symbol()), body: {style: {}}},
    printSettings: () => settings, renderPrintPreview() {}, console});
  vm.runInContext(section('function listCardsForSection(', 'function selectedImages()') +
    section('function rememberPrintCards()', 'function openPrintSetup()'), context);
  return {state, els, settings, node, run: code => vm.runInContext(code, context)};
}
const decks = ['Deck B', 'Deck C', 'Deck D'].map(title => ({title, sections: {mainboard: [{name: 'Island', quantity: 10}]}}));

test('append B/C/D after Deck A cards and list, preserving job and allowing undo', () => {
  const ui = setup();
  ui.state.jobId = 'original-job';
  ui.run('refreshListCards(false)');
  ui.node('appendPrintLists').handlers.click();
  assert.equal(ui.els.printModal.hidden, true);
  ui.state.standaloneDecks = structuredClone(decks);
  ui.node('previewLists').handlers.click();
  assert.deepEqual(Array.from(ui.state.printCards, c => c.title || c.name), ['Deck A card', 'Deck A', 'Deck B', 'Deck C', 'Deck D']);
  assert.equal(ui.state.jobId, 'original-job');
  assert.equal(ui.state.listsOnly, false);
  assert.equal(ui.els.printModal.hidden, false);
  assert.equal(ui.state.standaloneDecks.length, 0);
  ui.run('undoPrintEdit()');
  assert.deepEqual(Array.from(ui.state.printCards, c => c.title || c.name), ['Deck A card', 'Deck A']);
});

test('attached lists survive current list toggles and resizing; deleted lists stay deleted', () => {
  const ui = setup();
  ui.run('refreshListCards(false); openLists(true)');
  ui.state.standaloneDecks = structuredClone(decks);
  ui.node('previewLists').handlers.click();
  ui.els.addDecklistCard.checked = false;
  ui.settings.card_width_mm = 50;
  ui.run('refreshListCards(false)');
  assert.deepEqual(Array.from(ui.state.printCards, c => c.title || c.name), ['Deck A card', 'Deck B', 'Deck C', 'Deck D']);
  ui.state.printCards.splice(2, 1);
  ui.els.addDecklistCard.checked = true;
  ui.els.listCardTitle.value = 'Renamed A';
  ui.run('refreshListCards(false)');
  assert.deepEqual(Array.from(ui.state.printCards, c => c.title || c.name), ['Deck A card', 'Renamed A', 'Deck B', 'Deck D']);
});

test('cancel append preserves print; lists-only mode can append more lists', () => {
  const ui = setup();
  ui.run('openLists(true); closeLists()');
  assert.equal(ui.state.printCards.length, 1);
  assert.equal(ui.els.printModal.hidden, false);
  ui.run('openLists(false)');
  ui.state.standaloneDecks = structuredClone(decks.slice(0, 1));
  ui.node('previewLists').handlers.click();
  assert.equal(ui.state.listsOnly, true);
  ui.run('openLists(true)');
  ui.state.standaloneDecks = structuredClone(decks.slice(1));
  ui.node('previewLists').handlers.click();
  ui.run('refreshListCards(false)');
  assert.deepEqual(Array.from(ui.state.printCards, c => c.title), ['Deck B', 'Deck C', 'Deck D']);
});

test('PDF download uses the server filename and keeps the blob alive for the save dialog', async () => {
  const filename = 'Gaea’s Cradle – 日本語.pdf';
  const timers = [];
  let clicked, revoked;
  const link = { click() { clicked = [this.href, this.download]; }, remove() {} };
  const context = vm.createContext({
    els: { downloadPdf: {}, pdfProgress: {}, pdfProgressBar: {}, pdfProgressText: {}, pdfFilename: {}, status: {} },
    state: { printCards: [] }, printSettings: () => ({}),
    api: async () => ({ operation_id: 'op' }),
    waitForOperation: async () => ({ filename }),
    fetch: async () => ({ ok: true, blob: async () => ({}) }),
    URL: { createObjectURL: () => 'blob:pdf', revokeObjectURL: url => { revoked = url; } },
    document: { createElement: () => link, body: { appendChild() {} } },
    setTimeout: fn => timers.push(fn), toast() {},
  });
  await vm.runInContext(section('async function downloadPrintablePdf()', 'function escapeHtml(') + 'downloadPrintablePdf()', context);
  assert.deepEqual(clicked, ['blob:pdf', filename]);
  assert.equal(revoked, undefined);
  timers.forEach(fn => fn());
  assert.equal(revoked, 'blob:pdf');
});

test('desktop PDF bypasses fetch and reports cancellation accurately', async () => {
  for (const saved of [true, false]) {
    const els = {downloadPdf: {}, pdfProgress: {}, pdfProgressBar: {}, pdfProgressText: {}, pdfFilename: {}, status: {}};
    const context = vm.createContext({
      els, state: {printCards: Array(99).fill({preference_id:'id'})}, printSettings: () => ({}),
      api: async () => ({operation_id:'op'}),
      waitForOperation: async () => ({filename:'cards.pdf', native_save:true}),
      artPicker: {savePdf: async (id, filename) => {
        assert.equal(id, 'op');
        assert.equal(filename, 'cards.pdf');
        return saved;
      }},
      toast() {}, setTimeout() {},
    });
    await vm.runInContext(section('async function downloadPrintablePdf()', 'function escapeHtml(') + 'downloadPrintablePdf()', context);
    assert.equal(els.status.textContent, saved ? 'PDF saved.' : 'Save canceled.');
  }
});

test('native save restricts source IDs and preserves the file on a write error', async t => {
  const {savePdf} = require('./save-pdf');
  const dir = fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'print-test-'));
  t.after(() => fs.rmSync(dir, {recursive:true,force:true}));
  const id = 'a'.repeat(32), source = path.join(dir,id+'.pdf'), destination = path.join(dir,'saved.pdf');
  const data = Buffer.from('%PDF-1.4');
  fs.writeFileSync(source, data);
  await assert.rejects(savePdf(dir,'../file','test.pdf'), /Invalid PDF ID/);
  await assert.rejects(savePdf(dir,id,'test.pdf',async () => ({filePath:path.join(dir,'missing','test.pdf')})));
  assert.deepEqual(fs.readFileSync(source), data);
  assert.equal(await savePdf(dir,id,'test.pdf',async opts => {
    assert.equal(opts.defaultPath, 'test.pdf');
    return {filePath:destination};
  }),true);
  assert.deepEqual(fs.readFileSync(destination), data);
  assert.ok(!fs.existsSync(source));
  fs.writeFileSync(source, data);
  assert.equal(await savePdf(dir,id,'../file.pdf',async opts => {
    assert.equal(opts.defaultPath,'cards.pdf');
    return {canceled:true};
  }),false);
  assert.ok(!fs.existsSync(source));
});
