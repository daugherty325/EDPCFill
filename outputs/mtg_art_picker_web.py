from __future__ import annotations

import json
import io
import os
import base64
import shutil
import sys
import tempfile
import threading
import traceback
import time
import urllib.parse
import webbrowser
from functools import lru_cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import mtg_art_picker as core
import pokemon_cards
import riftbound_cards


APP_DIR = Path(__file__).resolve().parent
HOST = os.environ.get("MTG_ART_PICKER_HOST", "127.0.0.1")
PORT = int(os.environ.get("MTG_ART_PICKER_PORT", "8765"))
SELECT_FIRST_MODE = "--select-first" in sys.argv or os.environ.get("MTG_ART_PICKER_SELECT_FIRST", "").casefold() in {
    "1",
    "true",
    "yes",
    "on",
}
JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()
OPERATIONS: dict[str, dict] = {}
OPERATIONS_LOCK = threading.Lock()


HTML = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>MTG Scryfall Art Picker</title>
  <link rel="stylesheet" href="/app.css?v=set-filter17" />
</head>
<body>
  <header class="topbar">
    <div>
      <h1>MTG Scryfall Art Picker</h1>
      <p id="status">Paste a decklist, fetch arts, then choose printings.</p>
    </div>
    <div class="actions">
      <button id="fetchButton" class="primary">Fetch arts</button>
      <button id="undoCardDelete" disabled>Undo delete</button>
      <button id="exportButton">Print setup</button>
      <button id="printListsButton">Print deck lists only</button>
    </div>
  </header>

  <main>
    <section class="panel setup">
      <label>
        <span>Cache folder</span>
        <input id="cacheDir" />
      </label>
      <label class="check-field">
        <input id="updateScryfallImages" type="checkbox" />
        <span>Refresh card listings</span>
      </label>
      <label class="check-field">
        <input id="ignoreBasics" type="checkbox" />
        <span>Ignore Basics</span>
      </label>
    </section>

    <section class="panel ordering-panel">
      <div class="art-filter-controls">
        <label>
          <span>Art order</span>
          <select id="sortOrder">
            <option value="oldest">Oldest first</option>
            <option value="newest">Newest first</option>
          </select>
        </label>
        <label class="check-field compact foil-filter">
          <input id="hideFoilOnly" type="checkbox" />
          <span>Hide foil-only printings</span>
        </label>
        <label class="check-field compact">
          <input id="highlightDoubleSided" type="checkbox" />
          <span>Highlight double-sided cards</span>
        </label>
      </div>
      <details class="preference-editor">
        <summary>
          <span>Priority order</span>
          <small id="categoryPrioritySummary">Open to reorder or hide art categories</small>
        </summary>
        <div class="preference-editor-body">
          <label class="check-field compact priority-sort-toggle">
            <input id="useCategoryPriority" type="checkbox" />
            <span>Sort by category priority</span>
          </label>
          <p>Disabled categories are hidden unless a line requests that exact printing. Turn sorting off to use only the Oldest/Newest order.</p>
          <div class="preference-heading" aria-hidden="true">
            <span>Enabled</span><span>Category</span><span>Drag</span>
          </div>
          <div id="preferenceCategories" class="preference-categories"></div>
        </div>
      </details>
      <details class="preference-editor set-filter-editor">
        <summary>
          <span>Excluded sets</span>
          <small id="excludedSetsSummary">No sets excluded</small>
        </summary>
        <div class="preference-editor-body">
          <p>Checked sets are hidden the next time you fetch arts.</p>
          <input id="setFilterSearch" type="search" placeholder="Search by set name or code" aria-label="Search sets" />
          <div id="excludedSets" class="excluded-sets"></div>
        </div>
      </details>
    </section>

    <section class="panel deck-panel">
      <label>
        <span>Card game</span><select id="cardGame"><option value="mtg">Magic: The Gathering</option><option value="pokemon">Pokémon</option><option value="riftbound">Riftbound</option></select><span id="gameHelp">Enter card names with quantities.</span><span>Decklist</span>
        <textarea id="deckText" spellcheck="false"></textarea>
      </label>
      <div class="progress-row">
        <progress id="progress" value="0" max="1"></progress>
        <span id="progressText">Idle</span>
      </div>
      <div id="activityLog" class="activity-log">Waiting for a decklist.</div>
    </section>

    <section id="grid" class="grid"></section>
  </main>

  <input id="customArtFiles" type="file" accept="image/*" multiple hidden />
  <div id="toast" class="toast" hidden></div>
  <div id="operationProgress" class="operation-progress" hidden aria-live="polite">
    <div class="operation-progress-card">
      <h2 id="operationTitle">Preparing selected arts</h2>
      <progress id="operationBar" value="0" max="100"></progress>
      <div class="operation-progress-row">
        <strong id="operationPercent">0%</strong>
      </div>
      <p id="operationStatus">Starting...</p>
    </div>
  </div>
  <div id="artModal" class="modal" hidden>
    <div class="modal-panel" role="dialog" aria-modal="true" aria-labelledby="modalTitle">
      <div class="modal-head">
        <div>
          <h2 id="modalTitle">Select version</h2>
          <p id="modalMeta"></p>
        </div>
        <button id="modalClose" class="icon-button" aria-label="Close">X</button>
      </div>
      <div id="modalGameplay"></div>
      <div id="modalThumbs" class="modal-thumbs"></div>
    </div>
  </div>
  <div id="listsModal" class="modal" hidden>
    <div class="modal-panel" role="dialog" aria-modal="true" aria-labelledby="listsTitle">
      <div class="modal-head"><h2 id="listsTitle">Print deck lists only</h2><button id="listsClose" aria-label="Close deck lists">X</button></div>
      <p>Print text decklist cards without fetching artwork. Add each deck separately or import several text files.</p>
      <label><span>Deck name</span><input id="standaloneListTitle" maxlength="60" placeholder="Decklist" /></label>
      <label><span>Decklist</span><textarea id="standaloneListText" spellcheck="false"></textarea></label>
      <button id="queueList">Add deck to print queue</button>
      <button id="importLists">Import text files</button>
      <input id="listFiles" type="file" accept=".txt,.dek,.dec,text/plain" multiple hidden />
      <ul id="listQueue"></ul>
      <p id="listError" role="status"></p>
      <button id="previewLists" class="primary" disabled>Preview queued lists</button>
    </div>
  </div>
  <div id="printModal" class="modal" hidden>
    <div class="modal-panel print-panel" role="dialog" aria-modal="true" aria-labelledby="printTitle">
      <div class="modal-head">
        <div>
          <h2 id="printTitle">Print setup</h2>
          <p id="printSummary">Arrange the selected cards on printable pages.</p>
        </div>
        <button id="printClose" class="icon-button" aria-label="Close print setup">X</button>
      </div>
      <div class="print-layout">
        <aside class="print-controls">
          <label><span>PDF filename</span><input id="pdfFilename" value="" /></label>
          <label><span>Page size</span><select id="pageSize"><option value="letter">Letter (8.5 x 11 in)</option><option value="a4">A4 (210 x 297 mm)</option></select></label>
          <label><span>Orientation</span><select id="orientation"><option value="portrait">Portrait</option><option value="landscape">Landscape</option></select></label>
          <div class="print-control-pair">
            <label><span>Card width (mm)</span><input id="cardWidth" type="number" min="20" max="200" step="0.1" value="63" /></label>
            <label><span>Card height (mm)</span><input id="cardHeight" type="number" min="20" max="200" step="0.1" value="88" /></label>
          </div>
          <label><span>Bleed edge (mm)</span><input id="bleed" type="number" min="0" max="10" step="0.1" value="1.5" /></label>
          <label class="check-field compact"><input id="cutLines" type="checkbox" checked /><span>Draw cut lines</span></label>
          <label><span>Cut-line width (mm)</span><input id="guideWidth" type="number" min="0.05" max="2" step="0.05" value="0.3" /></label>
          <label><span>List-card title</span><input id="listCardTitle" value="Decklist" maxlength="80" /></label>
          <label class="check-field compact"><input id="addDecklistCard" type="checkbox" /><span>Add decklist card(s)</span></label>
          <label class="check-field compact"><input id="addSideboardCard" type="checkbox" /><span>Add sideboard card(s)</span></label>
          <input id="printImageFiles" type="file" accept="image/*" multiple hidden />
          <button id="addPrintImages" type="button">Add image files</button>
          <button id="appendPrintLists" type="button">Add decklists to this print</button>
          <button id="undoPrintEdit" type="button" disabled>Undo last card change</button>
          <button id="downloadPdf" class="primary">Download printable PDF</button>
          <div id="pdfProgress" class="pdf-progress" hidden aria-live="polite">
            <progress id="pdfProgressBar" value="0" max="100"></progress>
            <span id="pdfProgressText">Preparing PDF...</span>
          </div>
          <p class="print-note">Print at 100% / Actual size. Turn off “Fit to page” in the print dialog.</p>
        </aside>
        <section id="printPreview" class="print-preview" aria-label="Print preview"></section>
      </div>
    </div>
  </div>
  <script src="/app.js?v=set-filter17"></script>
</body>
</html>
"""

if SELECT_FIRST_MODE:
    HTML = (
        HTML.replace("<title>MTG Scryfall Art Picker</title>", "<title>MTG Art Picker — Select First</title>")
        .replace("<h1>MTG Scryfall Art Picker</h1>", "<h1>MTG Art Picker — Select First</h1>")
        .replace(
            "Paste a decklist, fetch arts, then choose printings.",
            "Browse first; only your selected printings are downloaded and AI-upscaled.",
        )
        .replace(">Fetch arts</button>", ">Find arts</button>")
        .replace(">Refresh card listings</span>", ">Refresh card listings</span>")
    )


CSS = r""":root {
  color-scheme: dark;
  --bg: #111820;
  --panel: #1b2630;
  --panel-2: #243340;
  --line: #344757;
  --text: #f5f2e9;
  --muted: #b7c4cd;
  --accent: #3fb9a8;
  --warn: #ffd082;
  --danger: #ff917d;
}

* { box-sizing: border-box; }

body {
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font-family: "Segoe UI", system-ui, sans-serif;
}

.topbar {
  position: sticky;
  top: 0;
  z-index: 10;
  display: flex;
  justify-content: space-between;
  gap: 16px;
  align-items: center;
  padding: 14px 20px;
  background: rgba(17, 24, 32, 0.94);
  border-bottom: 1px solid var(--line);
  backdrop-filter: blur(10px);
}

h1 {
  margin: 0 0 3px;
  font-size: 22px;
  letter-spacing: 0;
}

p { margin: 0; color: var(--muted); }

main {
  width: min(1680px, calc(100vw - 32px));
  margin: 16px auto 28px;
}

.panel {
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 14px;
  margin-bottom: 14px;
}

.setup {
  display: grid;
  grid-template-columns: minmax(280px, 2fr) repeat(2, minmax(145px, 1fr));
  gap: 12px;
}

label span {
  display: block;
  margin: 0 0 6px;
  color: var(--muted);
  font-size: 13px;
}

.check-field {
  display: flex;
  align-items: end;
  gap: 8px;
  min-height: 58px;
}

.check-field input {
  width: 18px;
  height: 18px;
  margin: 0 0 9px;
}

.check-field span {
  margin: 0 0 7px;
  color: var(--text);
  font-size: 14px;
}

input, textarea {
  width: 100%;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: #0f151c;
  color: var(--text);
  font: inherit;
  outline: none;
}

input { height: 36px; padding: 7px 9px; }
select {
  width: 100%;
  height: 36px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: #0f151c;
  color: var(--text);
  font: inherit;
  padding: 7px 9px;
}
textarea {
  min-height: 130px;
  resize: vertical;
  padding: 10px;
  font-family: Consolas, "Courier New", monospace;
}

.ordering-panel {
  display: grid;
  grid-template-columns: minmax(160px, 220px) minmax(360px, 1fr) minmax(300px, 0.85fr);
  gap: 20px;
  align-items: start;
}

.art-filter-controls {
  display: grid;
  gap: 12px;
}

.priority-sort-toggle {
  min-height: 36px;
  padding: 7px 9px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--panel-2);
}

.foil-filter {
  min-height: 36px;
  padding: 7px 9px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: #17212a;
}

.preference-editor {
  border: 1px solid var(--line);
  border-radius: 7px;
  background: #17212a;
  overflow: hidden;
}

.preference-editor summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  min-height: 46px;
  padding: 9px 12px;
  cursor: pointer;
  user-select: none;
  font-weight: 750;
  list-style: none;
}

.preference-editor summary::-webkit-details-marker {
  display: none;
}

.preference-editor summary::after {
  content: "▾";
  color: var(--accent);
  font-size: 17px;
  transition: transform 140ms ease;
}

.preference-editor[open] summary::after {
  transform: rotate(180deg);
}

.preference-editor summary:hover {
  background: var(--panel-2);
}

.preference-editor summary small {
  margin-left: auto;
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
}

.preference-editor-body {
  display: grid;
  gap: 9px;
  padding: 10px;
  border-top: 1px solid var(--line);
}

.preference-editor-body p {
  font-size: 12px;
}

.preference-heading,
.preference-row {
  display: grid;
  grid-template-columns: 92px minmax(150px, 1fr) 92px;
  gap: 10px;
  align-items: center;
}

.preference-heading {
  padding: 0 10px;
  color: var(--muted);
  font-size: 12px;
  font-weight: 700;
}

.preference-categories {
  display: grid;
  gap: 5px;
}

.excluded-sets {
  display: grid;
  gap: 5px;
  max-height: 330px;
  overflow-y: auto;
  padding-right: 3px;
}

.excluded-set-row {
  display: grid;
  grid-template-columns: 22px minmax(0, 1fr) auto;
  gap: 8px;
  align-items: center;
  min-height: 40px;
  padding: 6px 9px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--panel-2);
  cursor: pointer;
}

.excluded-set-row input {
  width: 17px;
  height: 17px;
  margin: 0;
}

.excluded-set-code {
  color: var(--accent);
  font: 700 12px Consolas, "Courier New", monospace;
}

.excluded-sets-empty {
  padding: 10px;
  color: var(--muted);
  font-size: 12px;
  text-align: center;
}

.preference-row {
  min-height: 48px;
  padding: 6px 10px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--panel-2);
  transition: opacity 120ms ease, box-shadow 120ms ease, transform 120ms ease;
}

.preference-row.is-disabled {
  opacity: 0.62;
}

.preference-row.is-dragging {
  opacity: 0.35;
}

.preference-row.drop-before {
  box-shadow: inset 0 3px 0 var(--accent);
}

.preference-row.drop-after {
  box-shadow: inset 0 -3px 0 var(--accent);
}

.category-toggle {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
}

.category-toggle input {
  width: 18px;
  height: 18px;
  margin: 0;
}

.category-name {
  font-weight: 650;
}

.category-drag {
  display: flex;
  justify-content: flex-end;
}

.drag-handle {
  display: grid;
  place-items: center;
  width: 42px;
  min-height: 32px;
  border: 1px solid var(--line);
  border-radius: 5px;
  color: var(--muted);
  cursor: grab;
  font-size: 22px;
  font-weight: 800;
  letter-spacing: -2px;
  line-height: 1;
  user-select: none;
}

.drag-handle:hover {
  color: var(--text);
  border-color: var(--accent);
}

.drag-handle:active {
  cursor: grabbing;
}

button {
  border: 1px solid var(--line);
  border-radius: 6px;
  background: #e9e4da;
  color: #18222b;
  min-height: 36px;
  padding: 7px 12px;
  font-weight: 650;
  cursor: pointer;
}

button.primary { background: var(--accent); color: #071411; border-color: #56d1bf; }
button.danger { background: #3a2020; color: #ffd7cf; border-color: #82483f; }
button:disabled { opacity: 0.55; cursor: default; }

.actions { display: flex; gap: 8px; flex-wrap: wrap; justify-content: flex-end; }

.progress-row {
  display: grid;
  grid-template-columns: 1fr auto;
  gap: 12px;
  align-items: center;
  margin-top: 12px;
}

progress { width: 100%; height: 14px; accent-color: var(--accent); }
#progressText { color: var(--muted); font-size: 13px; min-width: 96px; text-align: right; }

.activity-log {
  margin-top: 10px;
  min-height: 58px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: #0f151c;
  color: var(--muted);
  padding: 8px 10px;
  font-family: Consolas, "Courier New", monospace;
  font-size: 12px;
  line-height: 1.45;
  white-space: pre-wrap;
}

.grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(245px, 1fr));
  gap: 14px;
}

.card {
  content-visibility: auto;
  contain-intrinsic-size: auto 540px;
  background: var(--panel-2);
  border: 1px solid var(--line);
  border-radius: 8px;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  min-height: 520px;
}

.grid.highlight-double-sided .card[data-double-sided="true"] {
  border-color: #ffc857;
  box-shadow: 0 0 0 2px #ffc857;
}
.double-sided-badge { display: none; }
.grid.highlight-double-sided .double-sided-badge {
  display: block;
  position: absolute;
  top: 8px;
  left: 8px;
  z-index: 1;
  padding: 3px 7px;
  border-radius: 4px;
  background: #ffc857;
  color: #17120a;
  font-size: 11px;
  white-space: nowrap;
}
.card-head {
  position: relative;
  flex: 0 0 58px;
  height: 58px;
  min-height: 58px;
  padding: 10px 48px;
  display: flex;
  align-items: center;
  justify-content: center;
  text-align: center;
  font-weight: 800;
  gap: 6px;
}

.card-name {
  min-width: 0;
  width: 100%;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.add-card-entry {
  position: absolute;
  top: 8px;
  right: 8px;
  width: 32px;
  height: 32px;
  padding: 0;
  font-size: 22px;
}

.image-wrap {
  position: relative;
  height: 344px;
  background: #0b1117;
  display: grid;
  place-items: center;
  border-top: 1px solid var(--line);
  border-bottom: 1px solid var(--line);
}

.image-wrap img {
  max-width: 100%;
  max-height: 100%;
  object-fit: contain;
  display: block;
  cursor: zoom-in;
}

.missing {
  color: var(--warn);
  font-weight: 800;
  padding: 12px;
  text-align: center;
}

.meta {
  min-height: 68px;
  padding: 9px 10px 0;
  text-align: center;
  color: var(--muted);
  font-size: 13px;
}

.warning {
  min-height: 18px;
  padding: 0 10px;
  color: var(--warn);
  font-size: 12px;
  text-align: center;
}

.gameplay-controls { display: grid; gap: 8px; padding: 12px; border-bottom: 1px solid var(--line); }
.gameplay-controls select { width: 100%; min-width: 0; }
.gameplay-controls .check-field { display: flex; align-items: center; gap: 8px; }
.gameplay-controls small { color: var(--muted); }
.gameplay-details { white-space: pre-wrap; font-size: 13px; line-height: 1.5; }
.card-actions {
  margin-top: auto;
  padding: 10px;
  display: grid;
  gap: 8px;
}

.nav {
  display: grid;
  grid-template-columns: 42px 1fr 42px;
  gap: 8px;
  align-items: center;
}

.counter { text-align: center; font-weight: 800; }

.toast {
  position: fixed;
  right: 18px;
  bottom: 18px;
  background: #edf7f4;
  color: #10211f;
  border-radius: 8px;
  padding: 12px 14px;
  box-shadow: 0 12px 35px rgba(0, 0, 0, 0.35);
  max-width: min(440px, calc(100vw - 36px));
  z-index: 20;
}

.operation-progress {
  position: fixed;
  inset: 0;
  z-index: 50;
  display: grid;
  place-items: center;
  padding: 24px;
  background: rgba(4, 8, 12, 0.78);
  backdrop-filter: blur(4px);
}
.operation-progress[hidden] { display: none; }
.operation-progress-card {
  width: min(560px, 100%);
  padding: 24px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--panel);
  box-shadow: 0 18px 60px rgba(0, 0, 0, 0.55);
}
.operation-progress-card h2 { margin: 0 0 16px; }
.operation-progress-card progress { width: 100%; height: 22px; }
.operation-progress-row {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  margin-top: 8px;
  color: var(--muted);
}
.operation-progress-row strong { color: var(--accent); }
.operation-progress-card p { margin: 14px 0 0; color: var(--text); }

.modal {
  position: fixed;
  inset: 0;
  z-index: 30;
  display: grid;
  place-items: center;
  padding: 20px;
  background: rgba(5, 8, 12, 0.78);
}

.modal[hidden] { display: none; }
.print-controls label[hidden], .print-controls button[hidden] { display: none; }
#listsModal .modal-panel { width: min(760px, calc(100vw - 40px)); padding: 20px; }
#listsModal label { margin-bottom: 14px; }
#standaloneListText { min-height: 180px; }
#listQueue { padding-left: 24px; }
#listQueue li { margin: 8px 0; }

.modal-panel {
  width: min(1760px, calc(100vw - 40px));
  max-height: calc(100vh - 40px);
  display: block;
  overflow-y: auto;
  overflow-x: hidden;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--panel);
  box-shadow: 0 22px 70px rgba(0, 0, 0, 0.55);
}

.modal-head {
  position: sticky;
  top: 0;
  z-index: 50;
  display: flex;
  align-items: start;
  justify-content: space-between;
  gap: 14px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--line);
  background: var(--panel);
}

.modal-head h2 {
  margin: 0 0 4px;
  font-size: 18px;
  letter-spacing: 0;
}

.icon-button {
  min-width: 38px;
  padding: 6px 10px;
}

.modal-thumbs {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(207px, 1fr));
  grid-auto-rows: max-content;
  align-items: start;
  gap: 14px;
  overflow: visible;
  padding: 18px;
}

.modal-thumb {
  content-visibility: auto;
  contain-intrinsic-size: auto 350px;
  min-width: 0;
  align-self: start;
  display: flex;
  flex-direction: column;
  gap: 8px;
  border: 2px solid transparent;
  border-radius: 6px;
  padding: 8px;
  overflow: hidden;
  background: #0b1117;
  color: var(--text);
  min-height: 0;
}

.modal-thumb img {
  flex: 0 0 auto;
  width: 100%;
  aspect-ratio: 488 / 680;
  object-fit: contain;
  display: block;
  background: #05080c;
  border-radius: 4px;
}

.modal-thumb span {
  min-height: 34px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.25;
  overflow-wrap: anywhere;
}

.modal-thumb.active {
  border-color: var(--accent);
}

.print-panel {
  width: min(1420px, calc(100vw - 40px));
  height: calc(100vh - 40px);
  max-height: calc(100vh - 40px);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  overflow-anchor: none;
}
.print-panel > .modal-head {
  position: relative;
  flex: 0 0 auto;
  top: auto;
}
.print-layout {
  flex: 1 1 auto;
  display: grid;
  grid-template-columns: 300px minmax(0, 1fr);
  min-height: 0;
  overflow: hidden;
}
.print-controls {
  display: flex;
  flex-direction: column;
  gap: 13px;
  padding: 16px;
  border-right: 1px solid var(--line);
  background: #16212a;
  overflow-y: auto;
  overscroll-behavior: contain;
}
.print-control-pair { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.check-field.compact { min-height: 34px; align-items: center; }
.check-field.compact input, .check-field.compact span { margin: 0; }
.print-note { font-size: 12px; line-height: 1.45; }
.pdf-progress { display: grid; gap: 6px; color: var(--muted); font-size: 12px; }
.pdf-progress[hidden] { display: none; }
.pdf-progress progress { width: 100%; }
.print-preview {
  display: flex;
  flex-wrap: wrap;
  align-content: flex-start;
  justify-content: center;
  gap: 22px;
  overflow: auto;
  min-width: 0;
  min-height: 0;
  overscroll-behavior: contain;
  padding: 24px;
  background: #0b1117;
  position: relative;
  z-index: 0;
}
.print-page {
  position: relative;
  display: grid;
  background: white;
  box-shadow: 0 8px 28px rgba(0, 0, 0, 0.5);
  overflow: hidden;
}
.print-card {
  min-width: 0;
  min-height: 0;
  width: 100%;
  height: 100%;
  object-fit: fill;
  display: block;
}
.print-cell {
  position: relative;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  isolation: isolate;
  contain: paint;
}
.print-cut-lines {
  position: absolute;
  inset: 0;
  pointer-events: none;
  z-index: 2;
}
.cut-mark {
  position: absolute;
  background-color: #adff2f;
  filter: drop-shadow(0 0 1px rgba(0, 0, 0, 0.9));
}
.cut-mark.horizontal {
  width: var(--cut-x);
  height: var(--cut-width);
}
.cut-mark.vertical {
  width: var(--cut-width);
  height: var(--cut-y);
}
.cut-mark.tl.horizontal { left: 0; top: var(--trim-top); }
.cut-mark.tl.vertical { left: var(--trim-left); top: 0; }
.cut-mark.tr.horizontal { right: 0; top: var(--trim-top); }
.cut-mark.tr.vertical { right: var(--trim-right); top: 0; }
.cut-mark.bl.horizontal { left: 0; bottom: var(--trim-bottom); }
.cut-mark.bl.vertical { left: var(--trim-left); bottom: 0; }
.cut-mark.br.horizontal { right: 0; bottom: var(--trim-bottom); }
.cut-mark.br.vertical { right: var(--trim-right); bottom: 0; }
.page-edge-guides {
  position: absolute;
  inset: 0;
  pointer-events: none;
  z-index: 3;
}
.page-edge-line {
  position: absolute;
  background: #adff2f;
  filter: drop-shadow(0 0 1px rgba(0, 0, 0, 0.9));
}
.page-edge-line.vertical { width: var(--cut-width); }
.page-edge-line.horizontal { height: var(--cut-width); }
.print-card-actions {
  position: absolute;
  top: 5px;
  right: 5px;
  z-index: 6;
  display: flex;
  gap: 4px;
}
.print-card-action {
  width: 28px;
  min-width: 28px;
  height: 28px;
  min-height: 28px;
  padding: 0;
  border: 1px solid rgba(255, 255, 255, 0.75);
  border-radius: 5px;
  background: rgba(20, 27, 34, 0.9);
  color: #fff;
  font: 700 17px/1 system-ui, sans-serif;
  box-shadow: 0 2px 7px rgba(0, 0, 0, 0.55);
}
.print-card-action:hover { background: #263746; }
.print-card-action.remove:hover { background: #8b2d2d; }
.print-quality-badge {
  position: absolute;
  left: 5px;
  bottom: 5px;
  z-index: 6;
  padding: 3px 6px;
  border: 1px solid rgba(255, 255, 255, 0.82);
  border-radius: 999px;
  color: #071018;
  font: 800 9px/1.1 system-ui, sans-serif;
  letter-spacing: 0.03em;
  box-shadow: 0 2px 7px rgba(0, 0, 0, 0.55);
  pointer-events: none;
}
.print-quality-badge.upscaled { background: #62e6c5; }
.print-quality-badge.original { background: #ffc966; }
.print-quality-badge.custom { background: #8fd3ff; }
.print-list-card {
  width: 100%; height: 100%; box-sizing: border-box; padding: 7% 6%; overflow: hidden;
  color: #000; background: #fff; font-family: Arial, sans-serif; font-weight: 400; line-height: 1.18;
}
.print-list-card h3 {
  margin: 0 0 4%; overflow: hidden; color: #000;
  font-family: Arial, sans-serif; font-weight: 700; line-height: 1.05; text-align: center;
}
.print-list-entries { column-gap: 7%; }
.print-list-entry { break-inside: avoid; overflow-wrap: anywhere; }
.print-cell:has(.print-list-card) .print-card-actions { top: auto; bottom: 8px; }
.print-quality-badge.list { background: #d9c99f; }
.print-page-number {
  position: absolute;
  right: 5px;
  bottom: 3px;
  color: #777;
  font: 10px system-ui, sans-serif;
}

@media (max-width: 1250px) {
  .setup { grid-template-columns: minmax(280px, 1fr) minmax(430px, 1.5fr); }
}

@media (max-width: 840px) {
  .topbar { align-items: flex-start; flex-direction: column; }
  .actions { justify-content: flex-start; }
  .setup, .ordering-panel { grid-template-columns: 1fr; }
  .preference-heading, .preference-row {
    grid-template-columns: 80px minmax(120px, 1fr) 88px;
  }
  .modal { padding: 10px; }
  .modal-panel {
    width: calc(100vw - 20px);
    max-height: calc(100vh - 20px);
  }
  .modal-thumbs { grid-template-columns: repeat(auto-fill, minmax(168px, 1fr)); }
  .print-panel {
    width: calc(100vw - 20px);
    height: calc(100vh - 20px);
    max-height: calc(100vh - 20px);
  }
  .print-layout {
    grid-template-columns: 1fr;
    grid-template-rows: minmax(210px, 42vh) minmax(280px, 1fr);
  }
  .print-controls { border-right: 0; border-bottom: 1px solid var(--line); }
}
"""


JS = r"""const state = {
  jobId: null,
  slots: [],
  busy: false,
  modal: null,
  previewRenderId: 0,
  printCards: [],
  standaloneDecks: [],
  listsOnly: false,
  printHistory: [],
  deckSections: { mainboard: [], sideboard: [], maybeboard: [] },
  cardHistory: [],
  pollFailures: 0,
  preferenceCategories: [],
  useCategoryPriority: true,
  excludedSetCodes: [],
  availableSets: [{ code: "lea", name: "Limited Edition Alpha" }],
  draggedCategoryKey: null,
  customArtSlotIndex: null,
};

let previewRenderTimer = null;
let categorySaveTimer = null;
let setFilterSaveTimer = null;

const CATEGORY_LABELS = {
  custom_art: "Custom art",
  non_paper: "Non-paper",
  memorabilia: "Memorabilia",
  borderless: "Borderless",
  extended_art: "Extended art",
  white_border: "White border",
  old_border: "Old border",
  new_border: "New border",
  foreign: "Foreign",
  promo: "Promo",
  the_list: "The List",
};

const els = {
  status: document.querySelector("#status"),
  cacheDir: document.querySelector("#cacheDir"),
  updateScryfallImages: document.querySelector("#updateScryfallImages"),
  ignoreBasics: document.querySelector("#ignoreBasics"),
  highlightDoubleSided: document.querySelector("#highlightDoubleSided"),
  sortOrder: document.querySelector("#sortOrder"),
  useCategoryPriority: document.querySelector("#useCategoryPriority"),
  categoryPrioritySummary: document.querySelector("#categoryPrioritySummary"),
  hideFoilOnly: document.querySelector("#hideFoilOnly"),
  preferenceCategories: document.querySelector("#preferenceCategories"),
  excludedSetsSummary: document.querySelector("#excludedSetsSummary"),
  setFilterSearch: document.querySelector("#setFilterSearch"),
  excludedSets: document.querySelector("#excludedSets"),
  deckText: document.querySelector("#deckText"),
  progress: document.querySelector("#progress"),
  progressText: document.querySelector("#progressText"),
  activityLog: document.querySelector("#activityLog"),
  grid: document.querySelector("#grid"),
  customArtFiles: document.querySelector("#customArtFiles"),
  fetchButton: document.querySelector("#fetchButton"),
  undoCardDelete: document.querySelector("#undoCardDelete"),
  exportButton: document.querySelector("#exportButton"),
  toast: document.querySelector("#toast"),
  artModal: document.querySelector("#artModal"),
  modalTitle: document.querySelector("#modalTitle"),
  modalMeta: document.querySelector("#modalMeta"),
  modalClose: document.querySelector("#modalClose"),
  modalThumbs: document.querySelector("#modalThumbs"),
  printModal: document.querySelector("#printModal"),
  printClose: document.querySelector("#printClose"),
  printSummary: document.querySelector("#printSummary"),
  printPreview: document.querySelector("#printPreview"),
  pdfFilename: document.querySelector("#pdfFilename"),
  pageSize: document.querySelector("#pageSize"),
  orientation: document.querySelector("#orientation"),
  cardWidth: document.querySelector("#cardWidth"),
  cardHeight: document.querySelector("#cardHeight"),
  bleed: document.querySelector("#bleed"),
  cutLines: document.querySelector("#cutLines"),
  guideWidth: document.querySelector("#guideWidth"),
  listCardTitle: document.querySelector("#listCardTitle"),
  addDecklistCard: document.querySelector("#addDecklistCard"),
  addSideboardCard: document.querySelector("#addSideboardCard"),
  printImageFiles: document.querySelector("#printImageFiles"),
  addPrintImages: document.querySelector("#addPrintImages"),
  undoPrintEdit: document.querySelector("#undoPrintEdit"),
  downloadPdf: document.querySelector("#downloadPdf"),
  pdfProgress: document.querySelector("#pdfProgress"),
  pdfProgressBar: document.querySelector("#pdfProgressBar"),
  pdfProgressText: document.querySelector("#pdfProgressText"),
  operationProgress: document.querySelector("#operationProgress"),
  operationTitle: document.querySelector("#operationTitle"),
  operationBar: document.querySelector("#operationBar"),
  operationPercent: document.querySelector("#operationPercent"),
  operationStatus: document.querySelector("#operationStatus"),
};

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await response.json();
  if (!response.ok || data.ok === false) throw new Error(data.error || "Request failed");
  return data;
}

function toast(message) {
  els.toast.textContent = message;
  els.toast.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { els.toast.hidden = true; }, 4200);
}

function updateOperationDisplay(data) {
  const percent = Math.max(0, Math.min(100, Number(data.percent) || 0));
  els.operationBar.value = percent;
  els.operationPercent.textContent = `${Math.round(percent)}%`;
  els.operationStatus.textContent = data.status || "Working...";
}

async function waitForOperation(operationId, onProgress) {
  while (true) {
    const data = await api(`/api/operation?id=${encodeURIComponent(operationId)}`);
    onProgress(data);
    if (data.state === "done") return data;
    if (data.state === "error") throw new Error(data.error || data.status || "Operation failed.");
    await new Promise(resolve => setTimeout(resolve, 350));
  }
}

function setBusy(busy) {
  state.busy = busy;
  els.fetchButton.disabled = busy;
  els.undoCardDelete.disabled = busy || !state.cardHistory.length;
  els.exportButton.disabled = busy;
  els.updateScryfallImages.disabled = busy;
  document.querySelector("#cardGame").disabled = busy;
  document.querySelectorAll(".gameplay-controls select, .gameplay-controls input").forEach(control => {
    control.disabled = busy;
  });
  els.ignoreBasics.disabled = busy;
  els.hideFoilOnly.disabled = busy;
  els.preferenceCategories.querySelectorAll("input, button").forEach(control => {
    control.disabled = busy;
  });
  els.preferenceCategories.querySelectorAll(".drag-handle").forEach(handle => {
    const dragEnabled = !busy && state.useCategoryPriority;
    handle.draggable = dragEnabled;
    handle.setAttribute("aria-disabled", dragEnabled ? "false" : "true");
  });
  els.useCategoryPriority.disabled = busy;
  els.setFilterSearch.disabled = busy;
  els.excludedSets.querySelectorAll("input").forEach(control => {
    control.disabled = busy;
  });
  els.grid.querySelectorAll(".custom-art-button, .add-card-entry").forEach(control => {
    control.disabled = busy;
  });
}

async function loadSettings() {
  const data = await api("/api/settings");
  els.cacheDir.value = data.settings.cache_dir;
  els.updateScryfallImages.checked = Boolean(data.settings.update_scryfall_images);
  els.ignoreBasics.checked = Boolean(data.settings.ignore_basics);
  els.hideFoilOnly.checked = Boolean(data.settings.hide_foil_only);
  els.highlightDoubleSided.checked = Boolean(data.settings.highlight_double_sided);
  updateDoubleSidedHighlight();
  state.preferenceCategories = data.settings.art_preference_categories || [];
  state.useCategoryPriority = data.settings.use_category_priority !== false;
  els.useCategoryPriority.checked = state.useCategoryPriority;
  state.excludedSetCodes = data.settings.excluded_set_codes || [];
  mergeAvailableSets(data.settings.available_sets || []);
  renderPreferenceCategories();
  renderExcludedSets();
}

function mergeAvailableSets(sets) {
  const byCode = new Map(state.availableSets.map(item => [String(item.code || "").toLowerCase(), item]));
  (sets || []).forEach(item => {
    const code = String(item.code || "").toLowerCase();
    if (!code) return;
    byCode.set(code, { code, name: String(item.name || code.toUpperCase()) });
  });
  state.excludedSetCodes.forEach(code => {
    const normalized = String(code).toLowerCase();
    if (normalized && !byCode.has(normalized)) byCode.set(normalized, { code: normalized, name: normalized.toUpperCase() });
  });
  state.availableSets = [...byCode.values()].sort((left, right) =>
    left.name.localeCompare(right.name) || left.code.localeCompare(right.code)
  );
}

function renderExcludedSets() {
  const query = els.setFilterSearch.value.trim().toLowerCase();
  const excluded = new Set(state.excludedSetCodes.map(code => String(code).toLowerCase()));
  const visible = state.availableSets.filter(item =>
    !query || item.name.toLowerCase().includes(query) || item.code.toLowerCase().includes(query)
  );
  els.excludedSets.innerHTML = "";
  visible.forEach(item => {
    const label = document.createElement("label");
    label.className = "excluded-set-row";
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.checked = excluded.has(item.code);
    checkbox.disabled = state.busy;
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) excluded.add(item.code);
      else excluded.delete(item.code);
      state.excludedSetCodes = [...excluded].sort();
      renderExcludedSets();
      scheduleSetFilterSave();
      if (state.slots.length) toast("Set filter saved. Fetch arts again to apply it.");
    });
    const name = document.createElement("span");
    name.textContent = item.name;
    const code = document.createElement("span");
    code.className = "excluded-set-code";
    code.textContent = item.code.toUpperCase();
    label.append(checkbox, name, code);
    els.excludedSets.append(label);
  });
  if (!visible.length) {
    const empty = document.createElement("div");
    empty.className = "excluded-sets-empty";
    empty.textContent = state.availableSets.length ? "No matching sets." : "Fetch arts to discover sets.";
    els.excludedSets.append(empty);
  }
  const count = excluded.size;
  els.excludedSetsSummary.textContent = count ? `${count} set${count === 1 ? "" : "s"} excluded` : "No sets excluded";
}

function scheduleSetFilterSave() {
  clearTimeout(setFilterSaveTimer);
  setFilterSaveTimer = setTimeout(async () => {
    try {
      const data = await api("/api/set-filters", {
        method: "POST",
        body: JSON.stringify({
          excluded_set_codes: state.excludedSetCodes,
          hide_foil_only: els.hideFoilOnly.checked,
          highlight_double_sided: els.highlightDoubleSided.checked,
        }),
      });
      state.excludedSetCodes = data.excluded_set_codes || [];
      els.hideFoilOnly.checked = Boolean(data.hide_foil_only);
    } catch (error) {
      toast(`Could not save set filters: ${error.message}`);
    }
  }, 250);
}

function clearDropIndicators() {
  els.preferenceCategories.querySelectorAll(".preference-row").forEach(row => {
    row.classList.remove("drop-before", "drop-after");
  });
}

function renderPreferenceCategories() {
  els.preferenceCategories.innerHTML = "";
  els.categoryPrioritySummary.textContent = state.useCategoryPriority
    ? "Reorder or hide art categories"
    : "Filtering only — priority sorting off";
  state.preferenceCategories.forEach(category => {
    const row = document.createElement("div");
    row.className = `preference-row${category.enabled ? "" : " is-disabled"}`;
    row.dataset.categoryKey = category.key;
    row.innerHTML = `
      <label class="category-toggle">
        <input type="checkbox" ${category.enabled ? "checked" : ""} aria-label="Enable ${escapeHtml(CATEGORY_LABELS[category.key] || category.key)}" />
        <span>${category.enabled ? "On" : "Off"}</span>
      </label>
      <span class="category-name">${escapeHtml(CATEGORY_LABELS[category.key] || category.key)}</span>
      <span class="category-drag">
        <span class="drag-handle" draggable="${!state.busy && state.useCategoryPriority ? "true" : "false"}" role="button" tabindex="0" aria-disabled="${!state.busy && state.useCategoryPriority ? "false" : "true"}" aria-label="Drag ${escapeHtml(CATEGORY_LABELS[category.key] || category.key)}" title="Drag to reorder">⠿</span>
      </span>`;
    const toggle = row.querySelector("input");
    const handle = row.querySelector(".drag-handle");
    toggle.addEventListener("change", () => {
      category.enabled = toggle.checked;
      renderPreferenceCategories();
      scheduleCategorySave();
    });
    handle.addEventListener("dragstart", event => {
      state.draggedCategoryKey = category.key;
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", category.key);
      row.classList.add("is-dragging");
    });
    handle.addEventListener("dragend", () => {
      state.draggedCategoryKey = null;
      clearDropIndicators();
      row.classList.remove("is-dragging");
    });
    handle.addEventListener("keydown", event => {
      if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
      event.preventDefault();
      const index = state.preferenceCategories.findIndex(item => item.key === category.key);
      const targetIndex = event.key === "ArrowUp" ? index - 1 : index + 1;
      if (targetIndex < 0 || targetIndex >= state.preferenceCategories.length) return;
      const target = state.preferenceCategories[targetIndex];
      dropPreferenceCategory(category.key, target.key, event.key === "ArrowDown");
      const movedHandle = els.preferenceCategories.querySelector(`[data-category-key="${category.key}"] .drag-handle`);
      if (movedHandle) movedHandle.focus();
    });
    row.addEventListener("dragover", event => {
      if (!state.draggedCategoryKey || state.draggedCategoryKey === category.key) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
      const after = event.clientY >= row.getBoundingClientRect().top + row.offsetHeight / 2;
      clearDropIndicators();
      row.classList.add(after ? "drop-after" : "drop-before");
    });
    row.addEventListener("drop", event => {
      event.preventDefault();
      const draggedKey = state.draggedCategoryKey || event.dataTransfer.getData("text/plain");
      const after = event.clientY >= row.getBoundingClientRect().top + row.offsetHeight / 2;
      dropPreferenceCategory(draggedKey, category.key, after);
    });
    els.preferenceCategories.append(row);
  });
  if (state.busy) setBusy(true);
}

function dropPreferenceCategory(draggedKey, targetKey, after) {
  if (!draggedKey || draggedKey === targetKey) {
    clearDropIndicators();
    return;
  }
  const sourceIndex = state.preferenceCategories.findIndex(category => category.key === draggedKey);
  let targetIndex = state.preferenceCategories.findIndex(category => category.key === targetKey);
  if (sourceIndex < 0 || targetIndex < 0) return;
  const [dragged] = state.preferenceCategories.splice(sourceIndex, 1);
  if (sourceIndex < targetIndex) targetIndex -= 1;
  if (after) targetIndex += 1;
  state.preferenceCategories.splice(targetIndex, 0, dragged);
  state.draggedCategoryKey = null;
  renderPreferenceCategories();
  scheduleCategorySave();
}

function scheduleCategorySave() {
  clearTimeout(categorySaveTimer);
  categorySaveTimer = setTimeout(async () => {
    try {
      await api("/api/category-preferences", {
        method: "POST",
        body: JSON.stringify({
          art_preference_categories: state.preferenceCategories,
          use_category_priority: state.useCategoryPriority,
        }),
      });
    } catch (error) {
      toast(`Could not save category preferences: ${error.message}`);
    }
  }, 250);
}

async function fetchArts() {
  setBusy(true);
  state.slots = [];
  state.cardHistory = [];
  render();
  els.progress.value = 0;
  els.progress.max = 1;
  els.progressText.textContent = "Starting";
  els.activityLog.textContent = "Starting fetch...";
  els.status.textContent = "Starting fetch...";
  try {
    const data = await api("/api/fetch", {
      method: "POST",
      body: JSON.stringify({
        deck_text: els.deckText.value,
        game: document.querySelector("#cardGame").value,
        cache_dir: els.cacheDir.value,
        update_scryfall_images: els.updateScryfallImages.checked,
        art_preference_categories: state.preferenceCategories,
        use_category_priority: state.useCategoryPriority,
        excluded_set_codes: state.excludedSetCodes,
        hide_foil_only: els.hideFoilOnly.checked,
        ignore_basics: els.ignoreBasics.checked,
        highlight_double_sided: els.highlightDoubleSided.checked,
        sort_order: els.sortOrder.value,
      }),
    });
    state.jobId = data.job_id;
    state.pollFailures = 0;
    pollJob();
  } catch (error) {
    setBusy(false);
    els.status.textContent = error.message;
    toast(error.message);
  }
}

async function pollJob() {
  try {
    const data = await api(`/api/job?id=${encodeURIComponent(state.jobId)}`);
    state.pollFailures = 0;
    els.status.textContent = data.status;
    els.progress.max = Math.max(data.total, 1);
    els.progress.value = data.done;
    els.progressText.textContent = `${data.done} / ${data.total}`;
    renderActivity(data.log || [data.status]);
    if (data.state === "done") {
      state.slots = data.slots;
      state.deckSections = data.deck_sections || { mainboard: [], sideboard: [], maybeboard: [] };
      if (data.game === "mtg") mergeAvailableSets(data.available_sets || []);
      renderExcludedSets();
      render();
      setBusy(false);
      toast(`Found ${data.total_options} art option(s).`);
      return;
    }
    if (data.state === "error") throw new Error(data.status);
    setTimeout(pollJob, 300);
  } catch (error) {
    if (/failed to fetch|networkerror|load failed/i.test(error.message) && state.pollFailures < 20) {
      state.pollFailures += 1;
      els.status.textContent = `Connection interrupted. Retrying (${state.pollFailures}/20)...`;
      if (state.pollFailures === 1) toast("Connection interrupted. Retrying automatically...");
      setTimeout(pollJob, 750);
      return;
    }
    setBusy(false);
    const message = /unknown job/i.test(error.message)
      ? "Fetch was interrupted. Press Fetch arts to retry."
      : error.message;
    els.status.textContent = message;
    toast(message);
  }
}

function renderActivity(log) {
  const lines = log.slice(-7);
  els.activityLog.textContent = lines.length ? lines.join("\n") : "Working...";
}

function render() {
  els.grid.textContent = "";
  const fragment = document.createDocumentFragment();
  state.slots.forEach((slot, slotIndex) => fragment.appendChild(renderCard(slot, slotIndex)));
  els.grid.appendChild(fragment);
}

function renderSlot(slotIndex) {
  const card = els.grid.children[slotIndex];
  const slot = state.slots[slotIndex];
  if (card && slot) card.replaceWith(renderCard(slot, slotIndex));
}

function visibleArtIndices(slot) {
  return slot.options.map((_, index) => index).filter(index =>
    !slot.gameplay_groups || slot.all_gameplay ||
    (slot.gameplay_group && slot.options[index].gameplay_id === slot.gameplay_group));
}

function updateGameplaySelection(slot) {
  const indices = visibleArtIndices(slot);
  if (!indices.includes(slot.current_index)) {
    slot.current_index = indices.find(index => slot.options[index].selected) ?? indices[0] ?? -1;
  }
}

function gameplayControls(slot, slotIndex) {
  const controls = document.createElement("div");
  controls.className = "gameplay-controls";
  const label = document.createElement("label");
  const title = document.createElement("span");
  title.textContent = "Gameplay version";
  const select = document.createElement("select");
  select.setAttribute("aria-label", `Gameplay version for ${slot.name}`);
  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = "Choose a gameplay version…";
  select.appendChild(placeholder);
  slot.gameplay_groups.forEach(group => {
    const option = document.createElement("option");
    option.value = group.id;
    option.textContent = `${group.label} (${group.count} art${group.count === 1 ? "" : "s"})`;
    select.appendChild(option);
  });
  select.value = slot.gameplay_group || "";
  select.disabled = state.busy;
  select.addEventListener("change", () => {
    slot.gameplay_group = select.value || null;
    slot.all_gameplay = false;
    updateGameplaySelection(slot);
    renderSlot(slotIndex);
    if (state.modal) renderModal();
  });
  label.append(title, select);
  const toggleLabel = document.createElement("label");
  toggleLabel.className = "check-field";
  const toggle = document.createElement("input");
  toggle.type = "checkbox";
  toggle.checked = Boolean(slot.all_gameplay);
  toggle.disabled = state.busy;
  const toggleText = document.createElement("span");
  toggleText.textContent = "All same-name cards";
  toggle.addEventListener("change", () => {
    slot.all_gameplay = toggle.checked;
    updateGameplaySelection(slot);
    renderSlot(slotIndex);
    if (state.modal) renderModal();
  });
  toggleLabel.append(toggle, toggleText);
  const hint = document.createElement("small");
  hint.textContent = slot.all_gameplay ? "Showing all gameplay versions."
    : slot.gameplay_group ? "Same gameplay only — artwork and rarity can vary."
    : "Choose a version to browse its matching artwork.";
  controls.append(label, toggleLabel, hint);
  const chosenGroup = slot.gameplay_groups.find(group => group.id === slot.gameplay_group);
  if (chosenGroup?.details) {
    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.textContent = "Gameplay details";
    const text = document.createElement("div");
    text.className = "gameplay-details";
    text.textContent = chosenGroup.details;
    details.append(summary, text);
    controls.appendChild(details);
  }
  return controls;
}

function renderCard(slot, slotIndex) {
  const card = document.createElement("article");
  card.className = "card";
  card.dataset.doubleSided = String(Boolean(slot.is_double_sided || slot.options.some(option => option.is_double_sided)));

  const title = document.createElement("div");
  title.className = "card-head";
  const name = document.createElement("span");
  name.className = "card-name";
  name.textContent = `${slot.quantity}x ${slot.name}`;
  name.title = name.textContent;
  title.appendChild(name);
  const addEntry = document.createElement("button");
  addEntry.type = "button";
  addEntry.className = "add-card-entry";
  addEntry.textContent = "+";
  addEntry.title = `Add one more ${slot.name} with its own art selection`;
  addEntry.setAttribute("aria-label", `Add another entry for ${slot.name}`);
  addEntry.disabled = state.busy;
  addEntry.addEventListener("click", () => addCardEntry(slotIndex));
  title.appendChild(addEntry);
  card.appendChild(title);
  if (slot.gameplay_groups) card.appendChild(gameplayControls(slot, slotIndex));

  const imageWrap = document.createElement("div");
  imageWrap.className = "image-wrap";
  if (card.dataset.doubleSided === "true") {
    const badge = document.createElement("span");
    badge.className = "double-sided-badge";
    badge.textContent = "2 sides";
    imageWrap.appendChild(badge);
  }

  const current = slot.options[slot.current_index] || null;
  if (current) {
    const img = document.createElement("img");
    img.loading = "lazy";
    img.decoding = "async";
    img.src = current.thumbnail_url || current.image_url;
    img.alt = current.display_name;
    img.title = "Click to browse all arts";
    img.addEventListener("error", () => {
      img.hidden = true;
      const missing = document.createElement("div");
      missing.className = "missing";
      missing.textContent = "Image could not load. Choose another art or add custom art. Printing needs a downloadable image.";
      const retry = document.createElement("button");
      retry.type = "button";
      retry.textContent = "Retry image";
      retry.addEventListener("click", () => {
        missing.remove();
        img.hidden = false;
        const url = new URL(current.thumbnail_url || current.image_url, window.location.href);
        url.searchParams.set("retry", Date.now());
        img.src = url.href;
      });
      missing.appendChild(retry);
      imageWrap.appendChild(missing);
    });
    img.addEventListener("click", () => openArtModal(slotIndex));
    imageWrap.appendChild(img);
  } else {
    const missing = document.createElement("div");
    missing.className = "missing";
    missing.textContent = slot.gameplay_groups?.length ? "Choose a gameplay version above" : "No card image found";
    imageWrap.appendChild(missing);
  }
  card.appendChild(imageWrap);

  const meta = document.createElement("div");
  meta.className = "meta";
  meta.innerHTML = current
    ? `<strong>${escapeHtml(current.display_name)}</strong><br>${escapeHtml(current.label)}`
    : slot.gameplay_groups?.length ? "Choose a version to see its artwork." : "Try a more exact card name.";
  card.appendChild(meta);

  const warning = document.createElement("div");
  warning.className = "warning";
  const warningMessages = [];
  if (slot.filters_bypassed) {
    warningMessages.push("No printings matched your filters, so all printings are shown for this card.");
  }
  if (slot.requested_printing_missing) {
    warningMessages.push(`Requested ${slot.requested_set_code.toUpperCase()} #${slot.requested_collector_number} image was not found.`);
  }
  if (slot.gameplay_warning) warningMessages.push(slot.gameplay_warning);
  warning.textContent = warningMessages.join(" ");
  card.appendChild(warning);

  const actions = document.createElement("div");
  actions.className = "card-actions";

  const nav = document.createElement("div");
  nav.className = "nav";
  const prev = document.createElement("button");
  prev.textContent = "<";
  const counter = document.createElement("div");
  counter.className = "counter";
  const indices = visibleArtIndices(slot);
  counter.textContent = current ? `${indices.indexOf(slot.current_index) + 1} / ${indices.length}` : "0 / 0";
  const next = document.createElement("button");
  next.textContent = ">";
  prev.disabled = next.disabled = indices.length < 2;
  prev.addEventListener("click", () => move(slotIndex, -1));
  next.addEventListener("click", () => move(slotIndex, 1));
  nav.append(prev, counter, next);
  actions.appendChild(nav);

  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "danger";
  remove.textContent = "Delete card";
  remove.title = `Remove ${slot.name} from the art picker`;
  remove.setAttribute("aria-label", `Delete ${slot.name}`);
  remove.addEventListener("click", () => deleteCard(slotIndex));
  const addCustomArt = document.createElement("button");
  addCustomArt.type = "button";
  addCustomArt.className = "custom-art-button";
  addCustomArt.textContent = "Add custom art";
  addCustomArt.title = `Import custom art for ${slot.name}`;
  addCustomArt.disabled = state.busy;
  addCustomArt.addEventListener("click", () => {
    state.customArtSlotIndex = slotIndex;
    els.customArtFiles.click();
  });
  actions.appendChild(addCustomArt);
  actions.appendChild(remove);

  card.appendChild(actions);
  return card;
}

function addCardEntry(slotIndex) {
  const slot = state.slots[slotIndex];
  if (!slot || state.busy) return;
  const added = JSON.parse(JSON.stringify(slot));
  added.quantity = 1;
  state.slots.splice(slotIndex + 1, 0, added);
  if (state.modal) closeArtModal();
  render();
  toast(`Added 1x ${slot.name}. Click its image to choose a different art.`);
}

function deleteCard(slotIndex) {
  const slot = state.slots[slotIndex];
  if (!slot) return;
  state.cardHistory.push({ slot, index: slotIndex });
  state.slots.splice(slotIndex, 1);
  if (state.modal) closeArtModal();
  render();
  setBusy(state.busy);
  toast(`Deleted ${slot.quantity}x ${slot.name}. Use Undo delete to restore it.`);
}

function undoCardDelete() {
  const deleted = state.cardHistory.pop();
  if (!deleted) return;
  const restoreIndex = Math.max(0, Math.min(deleted.index, state.slots.length));
  state.slots.splice(restoreIndex, 0, deleted.slot);
  render();
  setBusy(state.busy);
  toast(`Restored ${deleted.slot.quantity}x ${deleted.slot.name}.`);
}

function move(slotIndex, direction) {
  const slot = state.slots[slotIndex];
  if (!slot) return;
  const indices = visibleArtIndices(slot);
  if (indices.length < 2) return;
  slot.current_index = indices[(indices.indexOf(slot.current_index) + direction + indices.length) % indices.length];
  renderSlot(slotIndex);
}

function openArtModal(slotIndex) {
  const slot = state.slots[slotIndex];
  if (!slot || !slot.options.length) return;
  state.modal = { slotIndex };
  els.artModal.hidden = false;
  document.body.style.overflow = "hidden";
  renderModal();
}

function closeArtModal() {
  els.artModal.hidden = true;
  document.body.style.overflow = "";
  state.modal = null;
}

function renderModal() {
  if (!state.modal) return;
  const slot = state.slots[state.modal.slotIndex];
  if (!slot) return;

  els.modalTitle.textContent = `Select version: ${slot.quantity}x ${slot.name}`;
  const gameplayContainer = document.querySelector("#modalGameplay");
  gameplayContainer.replaceChildren();
  if (slot.gameplay_groups) gameplayContainer.appendChild(gameplayControls(slot, state.modal.slotIndex));
  const indices = visibleArtIndices(slot);
  els.modalMeta.textContent = slot.filters_bypassed
    ? `No printings matched your filters. Showing all ${slot.options.length} art option(s).`
    : `${indices.length} eligible art option(s). Click a thumbnail to use it.`;

  els.modalThumbs.textContent = "";
  const fragment = document.createDocumentFragment();
  indices.forEach(index => {
    const thumbOption = slot.options[index];
    const button = document.createElement("button");
    button.className = `modal-thumb${index === slot.current_index ? " active" : ""}`;
    button.title = `${thumbOption.display_name} | ${thumbOption.label}`;
    button.addEventListener("click", () => {
      slot.current_index = index;
      renderSlot(state.modal.slotIndex);
      closeArtModal();
    });
    const img = document.createElement("img");
    img.loading = "lazy";
    img.decoding = "async";
    img.src = thumbOption.thumbnail_url || thumbOption.image_url;
    img.alt = thumbOption.display_name;
    button.appendChild(img);
    const label = document.createElement("span");
    label.textContent = thumbOption.label;
    button.appendChild(label);
    fragment.appendChild(button);
  });
  els.modalThumbs.appendChild(fragment);
}

function selectedPrintCards() {
  const cards = [];
  state.slots.forEach(slot => {
    const selected = slot.options[slot.current_index];
    if (!selected) return;
    const quantity = Math.max(1, Number(slot.quantity) || 1);
    for (let copy = 0; copy < quantity; copy += 1) {
      cards.push({
        preference_id: selected.preference_id,
        image_url: selected.image_url,
        name: selected.display_name || slot.name || "card",
        print_upscaled: Boolean(selected.print_upscaled),
      });
    }
  });
  return cards;
}

function listCardsForSection(section, title, sections = state.deckSections) {
  const entries = (sections[section] || []).map(entry => ({
    name: String(entry.name || "").trim(),
    quantity: Math.max(1, Number(entry.quantity) || 1),
  })).filter(entry => entry.name);
  if (!entries.length) return [];
  const settings = printSettings();
  const minFont = 6;
  const maxFont = 18;
  const widthPoints = Math.max(20, (settings.card_width_mm - 8) * 72 / 25.4);
  const heightPoints = Math.max(20, (settings.card_height_mm - 19) * 72 / 25.4);
  const gapPoints = 2.5 * 72 / 25.4;
  const lineCount = (items, fontSize, columns) => {
    const columnWidth = (widthPoints - gapPoints * (columns - 1)) / columns;
    const charsPerLine = Math.max(4, Math.floor(columnWidth / (fontSize * 0.52)));
    return items.reduce((total, entry) =>
      total + Math.max(1, Math.ceil(`${entry.quantity} ${entry.name}`.length / charsPerLine)), 0);
  };
  const fits = (items, fontSize, columns) => {
    const linesPerColumn = Math.max(1, Math.floor(heightPoints / (fontSize * 1.18)));
    return lineCount(items, fontSize, columns) <= linesPerColumn * columns;
  };
  const pages = [];
  let page = [];
  entries.forEach(entry => {
    if (page.length && !fits([...page, entry], minFont, 2)) {
      pages.push(page);
      page = [];
    }
    page.push(entry);
  });
  if (page.length) pages.push(page);
  return pages.map((pageEntries, index) => {
    const textColumns = fits(pageEntries, minFont, 1) ? 1 : 2;
    let fontSize = maxFont;
    while (fontSize > minFont && !fits(pageEntries, fontSize, textColumns)) fontSize -= 0.25;
    return {
      kind: "list",
      name: pages.length > 1 ? `${title} ${index + 1}/${pages.length}` : title,
      title: pages.length > 1 ? `${title} (${index + 1}/${pages.length})` : title,
      entries: pageEntries,
      text_columns: textColumns,
      font_size_pt: fontSize,
      print_upscaled: false,
    };
  });
}

function refreshListCards(remember = true) {
  if (remember) rememberPrintCards();
  const retained = state.printCards.filter(card => card.list_origin !== "current").flatMap(card => {
    if (card.kind !== "list") return [card];
    return listCardsForSection("mainboard", card.title, {mainboard: card.entries})
      .map(updated => ({...updated, list_origin: "attached"}));
  });
  const title = els.listCardTitle.value.trim() || "Decklist";
  const listCards = [];
  if (!state.listsOnly && els.addDecklistCard.checked) listCards.push(...listCardsForSection("mainboard", title));
  if (!state.listsOnly && els.addSideboardCard.checked) listCards.push(...listCardsForSection("sideboard", "Sideboard"));
  const attachedIndex = retained.findIndex(card => card.kind === "list");
  retained.splice(attachedIndex < 0 ? retained.length : attachedIndex, 0,
    ...listCards.map(card => ({...card, list_origin: "current"})));
  state.printCards = retained;
  renderPrintPreview();
}

function selectedImages() {
  return selectedPrintCards().map(card => card.image_url);
}

function printSettings() {
  return {
    page_size: els.pageSize.value,
    orientation: els.orientation.value,
    card_width_mm: Number(els.cardWidth.value),
    card_height_mm: Number(els.cardHeight.value),
    bleed_mm: Number(els.bleed.value),
    cut_lines: els.cutLines.checked,
    guide_width_mm: Number(els.guideWidth.value),
  };
}

function layoutForPrint(settings) {
  const sizes = { letter: [215.9, 279.4], a4: [210, 297] };
  let [pageWidth, pageHeight] = sizes[settings.page_size] || sizes.letter;
  if (settings.orientation === "landscape") [pageWidth, pageHeight] = [pageHeight, pageWidth];
  const cellWidth = settings.card_width_mm + (2 * settings.bleed_mm);
  const cellHeight = settings.card_height_mm + (2 * settings.bleed_mm);
  const columns = Math.floor(pageWidth / cellWidth);
  const rows = Math.floor(pageHeight / cellHeight);
  if (columns < 1 || rows < 1) throw new Error("The card dimensions do not fit on the selected page.");
  return { pageWidth, pageHeight, cellWidth, cellHeight, columns, rows, perPage: columns * rows };
}

function printImageUrl(src, settings) {
  const url = new URL(src, window.location.origin);
  url.pathname = "/api/print-image";
  url.searchParams.set("card_width_mm", settings.card_width_mm);
  url.searchParams.set("card_height_mm", settings.card_height_mm);
  url.searchParams.set("bleed_mm", settings.bleed_mm);
  return `${url.pathname}${url.search}`;
}

function renderPrintPreview() {
  const renderId = ++state.previewRenderId;
  const cards = state.printCards;
  const settings = printSettings();
  const previousScrollTop = els.printPreview.scrollTop;
  const previousScrollLeft = els.printPreview.scrollLeft;
  try {
    const layout = layoutForPrint(settings);
    const previewWidth = 520;
    const previewHeight = previewWidth * layout.pageHeight / layout.pageWidth;
    const pageCount = Math.ceil(cards.length / layout.perPage);
    const previewFragment = document.createDocumentFragment();
    els.downloadPdf.disabled = !cards.length;
    els.undoPrintEdit.disabled = !state.printHistory.length;
    const listCount = cards.filter(card => card.kind === "list").length;
    const imageCards = cards.filter(card => card.kind !== "list");
    const customCount = imageCards.filter(card => card.kind === "custom").length;
    const pulledCards = imageCards.filter(card => card.kind !== "custom");
    const upscaledCount = pulledCards.filter(card => card.print_upscaled).length;
    const originalCount = pulledCards.length - upscaledCount;
    els.printSummary.textContent = state.listsOnly
      ? `${listCount} text list card(s). ${layout.columns} x ${layout.rows} per page, ${pageCount} page(s).`
      : `${cards.length} item(s): ${upscaledCount} AI 2×, ${originalCount} original fallback, ${customCount} added image(s), ${listCount} list card(s). ${layout.columns} x ${layout.rows} per page, ${pageCount} page(s).`;
    if (!cards.length) {
      const message = document.createElement("p");
      message.textContent = "No cards in this PDF. Close Print setup to restore the deck selection.";
      els.printPreview.replaceChildren(message);
      return;
    }
    for (let pageIndex = 0; pageIndex < pageCount; pageIndex += 1) {
      const page = document.createElement("div");
      page.className = "print-page";
      page.style.width = `${previewWidth}px`;
      page.style.height = `${previewHeight}px`;
      page.style.gridTemplateColumns = `repeat(${layout.columns}, ${layout.cellWidth}fr)`;
      page.style.gridTemplateRows = `repeat(${layout.rows}, ${layout.cellHeight}fr)`;
      page.style.padding = `${(layout.pageHeight - layout.rows * layout.cellHeight) / layout.pageHeight * previewHeight / 2}px ${(layout.pageWidth - layout.columns * layout.cellWidth) / layout.pageWidth * previewWidth / 2}px`;
      const start = pageIndex * layout.perPage;
      cards.slice(start, start + layout.perPage).forEach((card, pageCardIndex) => {
        const cardIndex = start + pageCardIndex;
        const cell = document.createElement("div");
        cell.className = "print-cell";
        if (card.kind === "list") {
          const listCard = document.createElement("div");
          listCard.className = "print-list-card";
          const physicalCardWidthPx = settings.card_width_mm * 96 / 25.4;
          const previewCardWidthPx = settings.card_width_mm / layout.pageWidth * previewWidth;
          const previewScale = previewCardWidthPx / physicalCardWidthPx;
          listCard.style.fontSize = `${card.font_size_pt * 96 / 72 * previewScale}px`;
          const heading = document.createElement("h3");
          heading.textContent = card.title;
          heading.style.fontSize = `${Math.min(18, Math.max(9, card.font_size_pt * 1.25)) * 96 / 72 * previewScale}px`;
          const entries = document.createElement("div");
          entries.className = "print-list-entries";
          entries.style.columnCount = String(card.text_columns || 1);
          (card.entries || []).forEach(entry => {
            const line = document.createElement("div");
            line.className = "print-list-entry";
            line.textContent = `${entry.quantity} ${entry.name}`;
            entries.appendChild(line);
          });
          listCard.append(heading, entries);
          cell.appendChild(listCard);
        } else {
          const src = card.image_url;
          const img = document.createElement("img");
          img.className = "print-card";
          img.loading = pageIndex < 2 ? "eager" : "lazy";
          img.decoding = "async";
          img.alt = "Selected card";
          if (settings.bleed_mm > 0 || card.kind === "custom") {
            img.classList.add("refining");
            img.addEventListener("load", () => {
              if (renderId !== state.previewRenderId || !img.isConnected) return;
              const refined = new Image();
              refined.onload = () => {
                if (renderId !== state.previewRenderId || !img.isConnected) return;
                img.src = refined.src;
                img.classList.remove("refining");
                img.classList.add("ready");
              };
              refined.onerror = () => img.classList.remove("refining");
              refined.src = printImageUrl(src, settings);
            }, { once: true });
          }
          img.src = src;
          cell.appendChild(img);
        }
        if (settings.cut_lines && settings.bleed_mm > 0) {
          const cutLines = document.createElement("div");
          cutLines.className = "print-cut-lines";
          const trimLeft = settings.bleed_mm / layout.cellWidth * 100;
          const trimTop = settings.bleed_mm / layout.cellHeight * 100;
          cutLines.style.setProperty("--trim-left", `${trimLeft}%`);
          cutLines.style.setProperty("--trim-right", `${trimLeft}%`);
          cutLines.style.setProperty("--trim-top", `${trimTop}%`);
          cutLines.style.setProperty("--trim-bottom", `${trimTop}%`);
          cutLines.style.setProperty("--cut-x", `${trimLeft}%`);
          cutLines.style.setProperty("--cut-y", `${trimTop}%`);
          cutLines.style.setProperty("--cut-width", `${Math.max(1, settings.guide_width_mm / layout.pageWidth * previewWidth)}px`);
          ["tl", "tr", "bl", "br"].forEach(position => {
            ["horizontal", "vertical"].forEach(direction => {
              const mark = document.createElement("span");
              mark.className = `cut-mark ${position} ${direction}`;
              cutLines.appendChild(mark);
            });
          });
          cell.appendChild(cutLines);
        }
        const actions = document.createElement("div");
        actions.className = "print-card-actions";
        const duplicate = document.createElement("button");
        duplicate.type = "button";
        duplicate.className = "print-card-action duplicate";
        duplicate.textContent = "+";
        duplicate.title = `Duplicate ${card.name}`;
        duplicate.setAttribute("aria-label", `Duplicate ${card.name}`);
        duplicate.addEventListener("click", () => {
          rememberPrintCards();
          state.printCards.splice(cardIndex + 1, 0, { ...card });
          renderPrintPreview();
        });
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "print-card-action remove";
        remove.textContent = "X";
        remove.title = `Remove ${card.name} from PDF`;
        remove.setAttribute("aria-label", `Remove ${card.name} from PDF`);
        remove.addEventListener("click", () => {
          rememberPrintCards();
          state.printCards.splice(cardIndex, 1);
          renderPrintPreview();
        });
        actions.append(duplicate, remove);
        cell.appendChild(actions);
        const qualityBadge = document.createElement("span");
        qualityBadge.className = `print-quality-badge ${card.kind === "list" ? "list" : (card.kind === "custom" ? "custom" : (card.print_upscaled ? "upscaled" : "original"))}`;
        qualityBadge.textContent = card.kind === "list" ? "List" : (card.kind === "custom" ? "Image" : (card.print_upscaled ? "AI 2×" : "Original"));
        qualityBadge.title = card.kind === "list" ? "Generated deck list card." : card.kind === "custom"
          ? "A local image fitted to the same printable card box."
          : card.print_upscaled
          ? "The upscaled 2× image will be used for this card in the PDF."
          : "No cached upscale was available when this deck was fetched; the original image will be used.";
        cell.appendChild(qualityBadge);
        page.appendChild(cell);
      });
      if (settings.cut_lines) {
        const edgeGuides = document.createElement("div");
        edgeGuides.className = "page-edge-guides";
        const cutWidth = Math.max(1, settings.guide_width_mm / layout.pageWidth * previewWidth);
        edgeGuides.style.setProperty("--cut-width", `${cutWidth}px`);
        const originX = (layout.pageWidth - layout.columns * layout.cellWidth) / 2;
        const originY = (layout.pageHeight - layout.rows * layout.cellHeight) / 2;
        const addEdgeLine = (direction, position, start, length) => {
          const line = document.createElement("span");
          line.className = `page-edge-line ${direction}`;
          if (direction === "vertical") {
            line.style.left = `${position / layout.pageWidth * 100}%`;
            line.style.top = `${start / layout.pageHeight * 100}%`;
            line.style.height = `${length / layout.pageHeight * 100}%`;
          } else {
            line.style.top = `${position / layout.pageHeight * 100}%`;
            line.style.left = `${start / layout.pageWidth * 100}%`;
            line.style.width = `${length / layout.pageWidth * 100}%`;
          }
          edgeGuides.appendChild(line);
        };
        for (let column = 0; column < layout.columns; column += 1) {
          const trimLeft = originX + column * layout.cellWidth + settings.bleed_mm;
          const trimRight = trimLeft + settings.card_width_mm;
          [trimLeft, trimRight].forEach(x => {
            addEdgeLine("vertical", x, 0, originY + settings.bleed_mm);
            addEdgeLine("vertical", x, layout.pageHeight - originY - settings.bleed_mm, originY + settings.bleed_mm);
          });
        }
        for (let row = 0; row < layout.rows; row += 1) {
          const trimTop = originY + row * layout.cellHeight + settings.bleed_mm;
          const trimBottom = trimTop + settings.card_height_mm;
          [trimTop, trimBottom].forEach(y => {
            addEdgeLine("horizontal", y, 0, originX + settings.bleed_mm);
            addEdgeLine("horizontal", y, layout.pageWidth - originX - settings.bleed_mm, originX + settings.bleed_mm);
          });
        }
        page.appendChild(edgeGuides);
      }
      const number = document.createElement("span");
      number.className = "print-page-number";
      number.textContent = `${pageIndex + 1} / ${pageCount}`;
      page.appendChild(number);
      previewFragment.appendChild(page);
    }
    els.printPreview.replaceChildren(previewFragment);
    const restoreScroll = () => {
      if (renderId !== state.previewRenderId) return;
      els.printPreview.scrollTop = previousScrollTop;
      els.printPreview.scrollLeft = previousScrollLeft;
    };
    requestAnimationFrame(() => {
      restoreScroll();
      requestAnimationFrame(restoreScroll);
      setTimeout(restoreScroll, 120);
    });
  } catch (error) {
    els.printSummary.textContent = error.message;
    const message = document.createElement("p");
    message.textContent = error.message;
    els.printPreview.replaceChildren(message);
  }
}

function schedulePrintPreview() {
  clearTimeout(previewRenderTimer);
  previewRenderTimer = setTimeout(renderPrintPreview, 180);
}

function rememberPrintCards() {
  state.printHistory.push(state.printCards.map(card => ({ ...card })));
  if (state.printHistory.length > 100) state.printHistory.shift();
}

function undoPrintEdit() {
  const previous = state.printHistory.pop();
  if (!previous) return;
  state.printCards = previous;
  renderPrintPreview();
}

function setListsOnly(value) {
  state.listsOnly = value;
  [els.listCardTitle, els.addDecklistCard, els.addSideboardCard].forEach(control => control.closest("label").hidden = value);
  els.addPrintImages.hidden = value;
}

const listUi = Object.fromEntries(["printListsButton", "appendPrintLists", "listsTitle", "listsModal", "listsClose", "standaloneListTitle", "standaloneListText", "queueList", "importLists", "listFiles", "listQueue", "listError", "previewLists"].map(id => [id, document.getElementById(id)]));
let appendingLists = false;
function renderListQueue() {
  listUi.listQueue.replaceChildren();
  state.standaloneDecks.forEach((deck, index) => {
    const row = document.createElement("li");
    row.textContent = `${deck.title} (${Object.values(deck.sections).flat().reduce((n, entry) => n + entry.quantity, 0)} cards) `;
    const remove = document.createElement("button");
    remove.textContent = "Remove";
    remove.addEventListener("click", () => { state.standaloneDecks.splice(index, 1); renderListQueue(); });
    row.appendChild(remove);
    listUi.listQueue.appendChild(row);
  });
  listUi.previewLists.disabled = !state.standaloneDecks.length;
}
async function queueDeckLists(decks) {
  listUi.queueList.disabled = listUi.importLists.disabled = listUi.previewLists.disabled = true;
  listUi.listError.textContent = "Reading deck lists...";
  try {
    const data = await api("/api/parse-print-lists", {method: "POST", body: JSON.stringify({game: document.querySelector("#cardGame").value, decks})});
    state.standaloneDecks.push(...data.decks);
    listUi.listError.textContent = `Added ${data.decks.length} deck(s).`;
    return true;
  } catch (error) {
    listUi.listError.textContent = error.message;
    return false;
  } finally {
    listUi.queueList.disabled = listUi.importLists.disabled = false;
    renderListQueue();
  }
}
function openLists(append = false) {
  appendingLists = append;
  listUi.listsTitle.textContent = append ? "Add decklists to this print" : "Print deck lists only";
  listUi.previewLists.textContent = append ? "Add queued lists to print" : "Preview queued lists";
  if (!listUi.standaloneListText.value) listUi.standaloneListText.value = els.deckText.value;
  listUi.listError.textContent = "";
  renderListQueue();
  listUi.listsModal.hidden = false;
  if (append) els.printModal.hidden = true;
  document.body.style.overflow = "hidden";
}
listUi.printListsButton.addEventListener("click", () => openLists(false));
listUi.appendPrintLists.addEventListener("click", () => openLists(true));
function closeLists() {
  listUi.listsModal.hidden = true;
  if (appendingLists) els.printModal.hidden = false;
  document.body.style.overflow = els.printModal.hidden ? "" : "hidden";
}
listUi.listsClose.addEventListener("click", closeLists);
listUi.queueList.addEventListener("click", async () => {
  if (await queueDeckLists([{title: listUi.standaloneListTitle.value, deck_text: listUi.standaloneListText.value}])) {
    listUi.standaloneListTitle.value = listUi.standaloneListText.value = "";
  }
});
listUi.importLists.addEventListener("click", () => listUi.listFiles.click());
listUi.listFiles.addEventListener("change", async () => {
  try {
    const decks = await Promise.all(Array.from(listUi.listFiles.files).map(async file => ({title: file.name.replace(/\.[^.]+$/, ""), deck_text: await file.text()})));
    if (decks.length) await queueDeckLists(decks);
  } catch (error) { listUi.listError.textContent = error.message; }
  finally { listUi.listFiles.value = ""; }
});
listUi.previewLists.addEventListener("click", () => {
  if (!state.standaloneDecks.length) return;
  const cards = state.standaloneDecks.flatMap(deck =>
    ["mainboard", "sideboard", "maybeboard"].flatMap(section =>
      listCardsForSection(section, section === "mainboard" ? deck.title : `${deck.title} — ${section === "sideboard" ? "Sideboard" : "Maybeboard"}`, deck.sections)))
    .map(card => ({...card, list_origin: "attached"}));
  if (appendingLists) {
    rememberPrintCards();
    state.printCards.push(...cards);
  } else {
    setListsOnly(true);
    state.printHistory = [];
    state.printCards = cards;
  }
  state.standaloneDecks = [];
  closeLists();
  els.printModal.hidden = false;
  document.body.style.overflow = "hidden";
  renderPrintPreview();
});

function openPrintSetup() {
  prepareAndOpenPrintSetup();
}

async function prepareAndOpenPrintSetup() {
  setListsOnly(false);
  const unresolved = state.slots.find(slot => slot.gameplay_groups?.length && !slot.options[slot.current_index]);
  if (unresolved) {
    toast(`Choose a gameplay version for ${unresolved.name} before printing.`);
    openArtModal(state.slots.indexOf(unresolved));
    return;
  }
  const cards = selectedPrintCards();
  if (!cards.length) {
    state.printCards = [];
    state.printHistory = [];
    els.printModal.hidden = false;
    document.body.style.overflow = "hidden";
    refreshListCards(false);
    return;
  }
  setBusy(true);
  els.exportButton.textContent = "Preparing selected arts...";
  els.status.textContent = `Downloading and AI-upscaling ${new Set(cards.map(card => card.preference_id)).size} selected art(s)...`;
  els.operationTitle.textContent = "Downloading and AI-upscaling selected arts";
  els.operationBar.value = 0;
  els.operationPercent.textContent = "0%";
  els.operationStatus.textContent = "Starting...";
  els.operationProgress.hidden = false;
  try {
    const started = await api("/api/prepare-selected", {
      method: "POST",
      body: JSON.stringify({
        job_id: state.jobId,
        print_items: cards.map(card => ({ preference_id: card.preference_id })),
      }),
    });
    const operation = await waitForOperation(started.operation_id, updateOperationDisplay);
    const data = operation.result || {};
    const prepared = data.prepared || {};
    state.slots.forEach(slot => slot.options.forEach(option => {
      const result = prepared[option.preference_id];
      if (!result) return;
      option.image_url = result.image_url;
      option.thumbnail_url = result.thumbnail_url || result.image_url;
      option.print_upscaled = Boolean(result.print_upscaled);
    }));
    state.printCards = selectedPrintCards();
    state.printHistory = [];
    els.printModal.hidden = false;
    document.body.style.overflow = "hidden";
    render();
    refreshListCards(false);
    els.status.textContent = `Prepared ${data.prepared_count} selected art(s); ${data.upscaled_count} AI-upscaled.`;
    if (data.warning) toast(data.warning);
  } catch (error) {
    els.status.textContent = error.message;
    toast(error.message);
  } finally {
    els.operationProgress.hidden = true;
    els.exportButton.textContent = "Print setup";
    setBusy(false);
  }
}

function fileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error(`Could not read ${file.name}.`));
    reader.readAsDataURL(file);
  });
}

async function importCustomArtFiles() {
  const slotIndex = state.customArtSlotIndex;
  const slot = state.slots[slotIndex];
  const files = Array.from(els.customArtFiles.files || []);
  els.customArtFiles.value = "";
  state.customArtSlotIndex = null;
  if (!slot || !files.length) return;
  setBusy(true);
  els.status.textContent = `Adding custom art for ${slot.name}...`;
  try {
    const images = await Promise.all(files.map(async file => ({
      name: file.name,
      data_url: await fileAsDataUrl(file),
    })));
    const data = await api("/api/import-custom-art", {
      method: "POST",
      body: JSON.stringify({ job_id: state.jobId, card_name: slot.name, images }),
    });
    const firstNewIndex = slot.options.length;
    slot.options.push(...data.options);
    if (slot.gameplay_groups) slot.all_gameplay = true;
    slot.current_index = firstNewIndex;
    render();
    els.status.textContent = `Added ${data.options.length} custom art option(s) for ${slot.name}.`;
    toast(`Custom art added and selected for ${slot.name}.`);
  } catch (error) {
    els.status.textContent = error.message;
    toast(error.message);
  } finally {
    setBusy(false);
    render();
  }
}

async function addPrintImageFiles() {
  const files = Array.from(els.printImageFiles.files || []);
  if (!files.length) return;
  els.addPrintImages.disabled = true;
  els.addPrintImages.textContent = "Adding images...";
  try {
    const images = await Promise.all(files.map(async file => ({
      name: file.name,
      data_url: await fileAsDataUrl(file),
    })));
    const data = await api("/api/add-print-images", {
      method: "POST",
      body: JSON.stringify({ job_id: state.jobId, images }),
    });
    state.jobId = data.job_id;
    rememberPrintCards();
    state.printCards.push(...data.images.map(image => ({
      kind: "custom",
      preference_id: image.preference_id,
      image_url: image.image_url,
      name: image.name,
      print_upscaled: false,
    })));
    renderPrintPreview();
    toast(`Added ${data.images.length} image file(s) to the print queue.`);
  } catch (error) {
    toast(error.message);
  } finally {
    els.printImageFiles.value = "";
    els.addPrintImages.disabled = false;
    els.addPrintImages.textContent = "Add image files";
  }
}

function closePrintSetup() {
  els.printModal.hidden = true;
  document.body.style.overflow = "";
}

async function downloadPrintablePdf() {
  els.downloadPdf.disabled = true;
  els.downloadPdf.textContent = "Preparing PDF...";
  els.pdfProgress.hidden = false;
  const cardCount = state.printCards.length;
  els.pdfProgressBar.value = 0;
  els.pdfProgressText.textContent = `Preparing ${cardCount} card(s)... 0%`;
  try {
    const started = await api("/api/start-pdf", {
      method: "POST",
      body: JSON.stringify({
        job_id: state.jobId,
        filename: els.pdfFilename.value,
        slots: state.slots,
        print_items: state.printCards.map(card => card.kind === "list"
          ? { kind: "list", title: card.title, entries: card.entries }
          : { kind: "image", preference_id: card.preference_id }),
        ...printSettings(),
      }),
    });
    const operation = await waitForOperation(started.operation_id, data => {
      const percent = Math.max(0, Math.min(100, Number(data.percent) || 0));
      els.pdfProgressBar.value = percent;
      els.pdfProgressText.textContent = `${data.status || `Preparing ${cardCount} card(s)`} — ${Math.round(percent)}%`;
    });
    if (operation.native_save) {
      els.pdfProgressText.textContent = "PDF ready. Choose a save location.";
      if (!globalThis.artPicker?.savePdf) throw new Error("The desktop save dialog is unavailable. Restart the app.");
      const saved = await globalThis.artPicker.savePdf(started.operation_id, operation.filename);
      els.pdfProgressText.textContent = saved ? "PDF saved." : "Save canceled.";
      els.status.textContent = els.pdfProgressText.textContent;
      if (saved) toast("Printable PDF saved. Print it at 100% / Actual size.");
      return;
    }
    const response = await fetch(`/api/pdf-download?id=${encodeURIComponent(started.operation_id)}`);
    if (!response.ok) {
      const data = await response.json();
      throw new Error(data.error || operation.error || "Could not download the PDF.");
    }
    const blob = await response.blob();
    els.pdfProgressText.textContent = "PDF ready. Starting download...";
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = operation.filename || "cards.pdf";
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    els.status.textContent = "Printable PDF created.";
    toast("Printable PDF downloaded. Print it at 100% / Actual size.");
  } catch (error) {
    els.pdfProgressText.textContent = `PDF failed: ${error.message}`;
    toast(error.message);
  } finally {
    els.downloadPdf.disabled = !state.printCards.length;
    els.downloadPdf.textContent = "Download printable PDF";
    setTimeout(() => { els.pdfProgress.hidden = true; }, 1800);
  }
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

document.querySelector("#cardGame").addEventListener("change", (event) => {
  document.querySelector("#gameHelp").textContent = event.target.value === "pokemon"
    ? "Paste an English Limitless or Pokémon TCG Live export, or enter names and quantities. Set codes and card numbers select the requested printing."
    : event.target.value === "riftbound"
    ? "Enter full Riftbound card names and quantities, e.g. 3 Ahri, Alluring. Optional printing: (OGN) 066. Legends, battlefields, and runes are included. Artwork from Riftcodex."
    : "Enter card names with quantities.";
});
function updateDoubleSidedHighlight() {
  els.grid.classList.toggle("highlight-double-sided", els.highlightDoubleSided.checked);
}
els.highlightDoubleSided.addEventListener("change", () => {
  updateDoubleSidedHighlight();
  scheduleSetFilterSave();
});
updateDoubleSidedHighlight();
els.fetchButton.addEventListener("click", fetchArts);
els.undoCardDelete.addEventListener("click", undoCardDelete);
els.exportButton.addEventListener("click", openPrintSetup);
els.modalClose.addEventListener("click", closeArtModal);
els.printClose.addEventListener("click", closePrintSetup);
els.undoPrintEdit.addEventListener("click", undoPrintEdit);
els.downloadPdf.addEventListener("click", downloadPrintablePdf);
els.addPrintImages.addEventListener("click", () => els.printImageFiles.click());
els.printImageFiles.addEventListener("change", addPrintImageFiles);
els.customArtFiles.addEventListener("change", importCustomArtFiles);
els.setFilterSearch.addEventListener("input", renderExcludedSets);
els.useCategoryPriority.addEventListener("change", () => {
  state.useCategoryPriority = els.useCategoryPriority.checked;
  renderPreferenceCategories();
  scheduleCategorySave();
  if (state.slots.length) toast("Category sorting preference saved. Fetch arts again to apply it.");
});
els.hideFoilOnly.addEventListener("change", () => {
  scheduleSetFilterSave();
  if (state.slots.length) toast("Foil-only filter saved. Fetch arts again to apply it.");
});
[els.pageSize, els.orientation, els.cardWidth, els.cardHeight, els.bleed, els.cutLines, els.guideWidth]
  .forEach(control => control.addEventListener("input", () => {
    if ((state.printCards.some(card => card.kind === "list") || els.addDecklistCard.checked || els.addSideboardCard.checked) &&
        (control === els.cardWidth || control === els.cardHeight)) refreshListCards(false);
    else schedulePrintPreview();
  }));
[els.addDecklistCard, els.addSideboardCard].forEach(control =>
  control.addEventListener("change", () => refreshListCards(true)));
els.listCardTitle.addEventListener("input", () => {
  if (els.addDecklistCard.checked) refreshListCards(false);
});
els.artModal.addEventListener("click", event => {
  if (event.target === els.artModal) closeArtModal();
});
document.addEventListener("keydown", event => {
  if (event.key !== "Escape") return;
  if (state.modal) closeArtModal();
  if (!els.printModal.hidden) closePrintSetup();
  if (!listUi.listsModal.hidden) closeLists();
});
setBusy(false);
loadSettings().catch(error => toast(error.message));
"""


PREVIEW_IMAGE_VERSION = "validated-upscale-v5"


def local_image_url(job_id: str, preference_id: str) -> str:
    return (
        f"/api/image?job={urllib.parse.quote(job_id)}"
        f"&id={urllib.parse.quote(preference_id)}"
        f"&v={PREVIEW_IMAGE_VERSION}"
    )


def option_to_json(option: core.ArtOption, job_id: str, upscaled_ids: set[str] | None = None) -> dict:
    image_url = (
        local_image_url(job_id, option.preference_id)
        if option.cache_path.exists()
        else option.preview_url or option.png_url
    )
    return {
        "preference_id": option.preference_id,
        "display_name": option.display_name,
        "set_code": option.set_code,
        "collector_number": option.collector_number,
        "label": option.label,
        "selected": option.selected,
        "print_upscaled": option.preference_id in (upscaled_ids or set()),
        "image_url": image_url,
        "thumbnail_url": (
            image_url + f"&thumbnail=1&mtime={option.cache_path.stat().st_mtime_ns}"
            if option.cache_path.is_file() else image_url
        ),
        "preference_categories": list(option.preference_categories),
        "foil_only": option.foil_only,
        "is_double_sided": option.is_double_sided,
    }


def option_source_to_json(option: core.ArtOption) -> dict:
    return {
        "card_id": option.card_id,
        "oracle_id": option.oracle_id,
        "display_name": option.display_name,
        "printed_name": option.printed_name,
        "set_code": option.set_code,
        "set_name": option.set_name,
        "collector_number": option.collector_number,
        "released_at": option.released_at,
        "artist": option.artist,
        "png_url": option.png_url,
        "preview_url": option.preview_url,
        "cache_path": str(option.cache_path),
        "preference_key": option.preference_key,
        "preference_categories": list(option.preference_categories),
        "foil_only": option.foil_only,
        "is_double_sided": option.is_double_sided,
    }


def option_from_source(data: dict) -> core.ArtOption:
    return core.ArtOption(
        card_id=str(data.get("card_id") or ""),
        oracle_id=str(data.get("oracle_id") or ""),
        display_name=str(data.get("display_name") or ""),
        printed_name=str(data.get("printed_name") or ""),
        set_code=str(data.get("set_code") or ""),
        set_name=str(data.get("set_name") or ""),
        collector_number=str(data.get("collector_number") or ""),
        released_at=str(data.get("released_at") or ""),
        artist=str(data.get("artist") or ""),
        png_url=str(data.get("png_url") or ""),
        cache_path=Path(str(data.get("cache_path") or "")).expanduser(),
        preview_url=str(data.get("preview_url") or ""),
        preference_key=str(data.get("preference_key") or ""),
        preference_categories=tuple(str(value) for value in (data.get("preference_categories") or [])),
        foil_only=bool(data.get("foil_only")),
        is_double_sided=bool(data.get("is_double_sided")),
    )


def slot_to_json(slot: core.CardSlot, job_id: str, upscaled_ids: set[str] | None = None, gameplay: dict | None = None) -> dict:
    result = {
        "name": slot.entry.name,
        "is_double_sided": slot.is_double_sided or any(option.is_double_sided for option in slot.options),
        "quantity": slot.entry.quantity,
        "section": slot.entry.section,
        "requested_set_code": slot.entry.requested_set_code,
        "requested_collector_number": slot.entry.requested_collector_number,
        "requested_printing_missing": slot.requested_printing_missing,
        "filters_bypassed": slot.filters_bypassed,
        "current_index": slot.current_index,
        "options": [option_to_json(option, job_id, upscaled_ids) for option in slot.options],
    }
    if gameplay is not None:
        result.update({key: value for key, value in gameplay.items() if key != "option_gameplay"})
        for option in result["options"]:
            option["gameplay_id"] = gameplay["option_gameplay"].get(option["preference_id"])
        eligible = [index for index, option in enumerate(result["options"])
                    if result["gameplay_group"] and option["gameplay_id"] == result["gameplay_group"]]
        if result["current_index"] not in eligible:
            result["current_index"] = eligible[0] if eligible else -1
    return result


def parse_print_lists(payload: dict) -> list[dict]:
    """Parse standalone lists locally, without creating an artwork fetch job."""
    game = str(payload.get("game") or "mtg")
    if game not in {"mtg", "pokemon", "riftbound"}:
        raise ValueError("Choose Magic: The Gathering, Pokémon, or Riftbound.")
    decks = payload.get("decks")
    if not isinstance(decks, list) or not decks or len(decks) > 100:
        raise ValueError("Add between 1 and 100 deck lists at a time.")
    parser = {"pokemon": pokemon_cards.parse_deck_list, "riftbound": riftbound_cards.parse_deck_list}.get(game, core.parse_deck_list)
    result = []
    for index, deck in enumerate(decks, 1):
        if not isinstance(deck, dict):
            raise ValueError("Each deck must contain a name and decklist text.")
        title = str(deck.get("title") or "").strip()[:60] or f"Decklist {index}"
        entries = parser(str(deck.get("deck_text") or "").lstrip("\ufeff"))
        if not entries:
            raise ValueError(f"{title}: paste at least one card name.")
        result.append({"title": title, "sections": deck_sections_to_json(entries)})
    return result


def deck_sections_to_json(entries: list[core.DeckEntry]) -> dict[str, list[dict]]:
    sections = {"mainboard": [], "sideboard": [], "maybeboard": []}
    positions: dict[tuple[str, str], int] = {}
    for entry in entries:
        section = entry.section if entry.section in sections else "mainboard"
        key = (section, core.normalize_name(entry.name))
        if key in positions:
            sections[section][positions[key]]["quantity"] += entry.quantity
        else:
            positions[key] = len(sections[section])
            sections[section].append({"name": entry.name, "quantity": entry.quantity})
    return sections


def apply_default_selection(entry: core.DeckEntry, options: list[core.ArtOption], preferences: dict[str, str]) -> tuple[int, bool]:
    for option in options:
        option.selected = False
    if not options:
        return 0, bool(entry.requested_set_code and entry.requested_collector_number)

    for index, option in enumerate(options):
        if (
            entry.requested_set_code
            and entry.requested_collector_number
            and option.set_code.casefold() == entry.requested_set_code
            and core.normalize_collector_number(option.collector_number) == entry.requested_collector_number
        ):
            option.selected = True
            return index, False

    requested_missing = bool(entry.requested_set_code and entry.requested_collector_number)
    for index, option in enumerate(options):
        if option.set_code.casefold() == "custom":
            option.selected = True
            return index, requested_missing

    preferred_id = preferences.get(core.normalize_name(entry.name), "")
    for index, option in enumerate(options):
        if option.preference_id == preferred_id:
            option.selected = True
            return index, requested_missing
    return 0, requested_missing


def failed_deck_line(entry: core.DeckEntry) -> str:
    return entry.source_line or f"{entry.quantity}x {entry.name}"


def fetch_completion_log(
    total_options: int,
    slots: list[core.CardSlot],
    total_entries: int,
    failed_lines: list[str],
) -> list[str]:
    found = sum(1 for slot in slots if slot.options)
    lines = [f"Finished. Found {total_options} art option(s) across {found}/{total_entries} card(s)."]
    if failed_lines:
        lines.append(f"Failed to find: {'; '.join(failed_lines)}")
    return lines


def card_client_class(game):
    return {"pokemon": pokemon_cards.PokemonClient, "riftbound": riftbound_cards.RiftboundClient}.get(game, core.ScryfallClient)


def start_fetch_job(payload: dict) -> str:
    game = str(payload.get("game") or "mtg")
    if game not in {"mtg", "pokemon", "riftbound"}:
        raise ValueError("Choose Magic: The Gathering, Pokémon, or Riftbound.")
    parser = {"pokemon": pokemon_cards.parse_deck_list, "riftbound": riftbound_cards.parse_deck_list}.get(game, core.parse_deck_list)
    entries = parser(str(payload.get("deck_text", "")))
    if not entries:
        raise ValueError("Paste at least one card name.")

    deck_sections = deck_sections_to_json(entries)
    ignore_basics = core.coerce_setting_bool(payload.get("ignore_basics"), core.DEFAULT_IGNORE_BASICS)
    ignored_basic_count = 0
    if ignore_basics and game == "mtg":
        original_count = len(entries)
        entries = core.exclude_basic_lands(entries)
        ignored_basic_count = original_count - len(entries)
        if not entries:
            raise ValueError("Every listed card was a basic land and Ignore Basics is enabled.")

    update_scryfall_images = core.coerce_setting_bool(
        payload.get("update_scryfall_images"),
        core.DEFAULT_UPDATE_SCRYFALL_IMAGES,
    )
    current_settings = core.load_settings()
    preference_categories = core.normalize_art_preference_categories(
        payload.get("art_preference_categories"),
        current_settings,
    )
    use_category_priority = core.coerce_setting_bool(
        payload.get("use_category_priority"),
        core.coerce_setting_bool(
            current_settings.get(core.USE_CATEGORY_PRIORITY_SETTING),
            core.DEFAULT_USE_CATEGORY_PRIORITY,
        ),
    )
    excluded_set_codes = core.normalize_excluded_set_codes(
        payload.get("excluded_set_codes", current_settings.get(core.EXCLUDED_SET_CODES_SETTING))
    )
    hide_foil_only = core.coerce_setting_bool(
        payload.get("hide_foil_only"),
        core.coerce_setting_bool(
            current_settings.get(core.HIDE_FOIL_ONLY_SETTING),
            core.DEFAULT_HIDE_FOIL_ONLY,
        ),
    )
    settings = {
        "cache_dir": str(payload.get("cache_dir") or core.DEFAULT_CACHE_DIR),
        "export_parent": str(payload.get("export_parent") or core.DEFAULT_EXPORT_PARENT),
        core.UPDATE_SCRYFALL_IMAGES_SETTING: "true" if update_scryfall_images else "false",
        core.ART_PREFERENCE_CATEGORIES_SETTING: json.dumps(preference_categories),
        core.USE_CATEGORY_PRIORITY_SETTING: "true" if use_category_priority else "false",
        core.EXCLUDED_SET_CODES_SETTING: json.dumps(excluded_set_codes),
        core.HIDE_FOIL_ONLY_SETTING: "true" if hide_foil_only else "false",
        core.IGNORE_BASICS_SETTING: "true" if ignore_basics else "false",
        "highlight_double_sided": "true" if core.coerce_setting_bool(payload.get("highlight_double_sided"), core.coerce_setting_bool(current_settings.get("highlight_double_sided"), False)) else "false",
    }
    core.save_settings(settings)

    job_id = uuid4().hex
    initial_log = []
    if ignored_basic_count:
        initial_log.append(f"Ignored {ignored_basic_count} basic land line(s).")
    initial_log.append(f"Queued {len(entries)} card(s).")
    job = {
        "state": "running",
        "status": f"Fetching art options for {len(entries)} card(s)...",
        "done": 0,
        "total": len(entries),
        "total_options": 0,
        "game": game,
        "cache_dir": settings["cache_dir"],
        "sort_order": str(payload.get("sort_order") or "oldest"),
        "log": initial_log,
        "slots": [],
        "deck_sections": deck_sections,
    }
    with JOBS_LOCK:
        JOBS[job_id] = job

    ordering = {
        "game": game,
        "sort_order": str(payload.get("sort_order") or "oldest"),
        "preference_categories": preference_categories,
        "use_category_priority": use_category_priority,
        "excluded_set_codes": excluded_set_codes,
        "hide_foil_only": hide_foil_only,
    }
    thread = threading.Thread(
        target=run_fetch_job,
        args=(
            job_id,
            entries,
            settings,
            update_scryfall_images,
            False,
            False,
            False,
            ordering,
        ),
        daemon=True,
    )
    thread.start()
    return job_id


def run_fetch_job(
    job_id: str,
    entries: list[core.DeckEntry],
    settings: dict[str, str],
    force_refresh: bool = False,
    hide_promo_arts: bool = False,
    hide_foreign_arts: bool = False,
    hide_list_arts: bool = False,
    ordering: dict | None = None,
) -> None:
    ordering = ordering or {}
    preferences = {}
    game = ordering.get("game", "mtg")
    pokemon = game == "pokemon"
    client_class = card_client_class(game)
    client = client_class(Path(settings["cache_dir"]).expanduser())
    if game != "mtg":
        ordering = dict(ordering, excluded_set_codes=[], hide_foil_only=False, use_category_priority=False)
    slots: list[core.CardSlot] = []
    gameplay_views: list[dict | None] = []
    failed_lines: list[str] = []
    available_sets: dict[str, str] = {}
    try:
        if game == "mtg" and hasattr(client, "prepare_bulk_cache"):
            client.prepare_bulk_cache(lambda text: update_job(job_id, status=text), force_refresh=force_refresh)
            # Refresh the shared bulk snapshot once, then use local lookups for the deck.
            if (client.bulk_dir / core.BULK_DEFAULT_CARDS_NAME).exists():
                force_refresh = False
        for index, entry in enumerate(entries, start=1):
            verb = "Refreshing" if force_refresh else "Fetching"
            update_job(job_id, done=index - 1, status=f"[{index}/{len(entries)}] {verb} {entry.name}")
            try:
                options = client.fetch_options(
                    entry.name,
                    lambda text: update_job(job_id, status=text),
                    force_refresh=force_refresh,
                    hide_promos=hide_promo_arts,
                    hide_foreign=hide_foreign_arts,
                    hide_list=hide_list_arts,
                    defer_images=SELECT_FIRST_MODE,
                )
            except Exception as exc:
                failed_lines.append(failed_deck_line(entry))
                update_job(job_id, status=f"Skipping {entry.name}: {exc}")
                update_job(job_id, done=index)
                continue
            for option in options:
                code = option.set_code.casefold()
                if code:
                    available_sets[code] = option.set_name or option.set_code.upper()
            double_sided = any(option.is_double_sided for option in options)
            options, filters_bypassed = core.filter_art_options_with_fallback(
                options,
                sort_order=str(ordering.get("sort_order") or "oldest"),
                requested_set_code=entry.requested_set_code,
                requested_collector_number=entry.requested_collector_number,
                preference_categories=ordering.get("preference_categories"),
                excluded_set_codes=ordering.get("excluded_set_codes"),
                hide_foil_only=core.coerce_setting_bool(ordering.get("hide_foil_only")),
                use_category_priority=core.coerce_setting_bool(
                    ordering.get("use_category_priority"),
                    core.DEFAULT_USE_CATEGORY_PRIORITY,
                ),
            )
            selection_entry = client.selection_entry(entry, options) if game != "mtg" else entry
            current_index, missing = apply_default_selection(selection_entry, options, preferences)
            gameplay_views.append(client.gameplay_view(
                entry, options, lambda text: update_job(job_id, status=text), force_refresh
            ) if pokemon else None)
            slots.append(core.CardSlot(
                entry=entry,
                options=options,
                current_index=current_index,
                requested_printing_missing=missing,
                filters_bypassed=filters_bypassed,
                is_double_sided=double_sided,
            ))
            if not options:
                failed_lines.append(failed_deck_line(entry))
            update_job(job_id, done=index)

        total_options = sum(len(slot.options) for slot in slots)
        completion_log = fetch_completion_log(total_options, slots, len(entries), failed_lines)
        update_job(job_id, status="Preparing art picker results...")
        # File/database work must not hold the progress endpoint's shared lock.
        image_paths = {
            option.preference_id: str(option.cache_path)
            for slot in slots for option in slot.options
        }
        option_sources = {
            option.preference_id: option_source_to_json(option)
            for slot in slots for option in slot.options
        }
        sources = list(dict.fromkeys(option.cache_path for slot in slots for option in slot.options))
        if SELECT_FIRST_MODE and hasattr(client.upscaler, "cached_paths_for_display"):
            cached_paths = client.upscaler.cached_paths_for_display(sources)
        else:
            cached_paths = {source: client.upscaler.cached_path(source) for source in sources}
        print_image_paths = {
            option.preference_id: str(cached_paths[option.cache_path])
            for slot in slots for option in slot.options
        }
        upscaled_ids = {
            preference_id for preference_id, print_path in print_image_paths.items()
            if Path(print_path) != Path(image_paths.get(preference_id, print_path))
        }
        serialized_slots = [slot_to_json(slot, job_id, upscaled_ids, gameplay)
                            for slot, gameplay in zip(slots, gameplay_views)]
        with JOBS_LOCK:
            job = JOBS[job_id]
            job.update(
                {
                    "state": "done",
                    "status": f"Ready: found {total_options} art option(s) across {sum(1 for slot in slots if slot.options)}/{len(slots)} card(s).",
                    "done": len(entries),
                    "total_options": total_options,
                    "log": job.get("log", [])[-8:] + completion_log,
                    "failed_lines": failed_lines,
                    "available_sets": [
                        {"code": code, "name": name}
                        for code, name in sorted(available_sets.items(), key=lambda item: (item[1].casefold(), item[0]))
                    ],
                    "image_paths": image_paths,
                    "print_image_paths": print_image_paths,
                    "option_sources": option_sources,
                    "slots": serialized_slots,
                }
            )
    except Exception as exc:
        update_job(job_id, state="error", status=str(exc))


def update_job(job_id: str, **updates) -> None:
    with JOBS_LOCK:
        if job_id in JOBS:
            job = JOBS[job_id]
            status = updates.get("status")
            if status:
                log = list(job.get("log", []))
                if not log or log[-1] != status:
                    log.append(str(status))
                updates["log"] = log[-12:]
            job.update(updates)


def create_operation(kind: str, status: str) -> str:
    operation_id = uuid4().hex
    with OPERATIONS_LOCK:
        OPERATIONS[operation_id] = {
            "kind": kind,
            "state": "running",
            "status": status,
            "percent": 0,
        }
    return operation_id


def update_operation(operation_id: str, percent: float, status: str, **updates) -> None:
    percent = max(0.0, min(100.0, float(percent)))
    with OPERATIONS_LOCK:
        operation = OPERATIONS.get(operation_id)
        if operation is None:
            return
        operation.update(
            {
                "percent": round(percent, 1),
                "status": status,
                **updates,
            }
        )


def operation_for_client(operation_id: str) -> dict:
    with OPERATIONS_LOCK:
        operation = dict(OPERATIONS.get(operation_id) or {})
    operation.pop("pdf_data", None)
    return operation


def _bounded_float(payload: dict, key: str, default: float, minimum: float, maximum: float) -> float:
    try:
        value = float(payload.get(key, default))
    except (TypeError, ValueError):
        value = default
    if not minimum <= value <= maximum:
        raise ValueError(f"{key.replace('_', ' ').title()} must be between {minimum} and {maximum}.")
    return value


def prepare_selected(payload: dict, progress_callback=None) -> dict:
    job_id = str(payload.get("job_id") or "")
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        job_snapshot = dict(job or {})
    if not job_snapshot:
        raise ValueError("Find arts before preparing selected images.")

    requested_ids = []
    seen_ids: set[str] = set()
    for item in payload.get("print_items") or []:
        preference_id = str(item.get("preference_id") or "")
        if preference_id and preference_id not in seen_ids:
            requested_ids.append(preference_id)
            seen_ids.add(preference_id)
    if not requested_ids:
        raise ValueError("There are no selected images to prepare.")

    source_records = dict(job_snapshot.get("option_sources") or {})
    missing_ids = [preference_id for preference_id in requested_ids if preference_id not in source_records]
    if missing_ids:
        raise ValueError("One or more selected arts no longer belong to this fetch. Find arts again.")

    client_class = card_client_class(job_snapshot.get("game", "mtg"))
    client = client_class(Path(str(job_snapshot.get("cache_dir") or core.DEFAULT_CACHE_DIR)).expanduser())
    options = [option_from_source(source_records[preference_id]) for preference_id in requested_ids]
    prepared_sources: list[Path] = []
    if progress_callback:
        progress_callback(2, f"Checking {len(options)} selected art(s)...")
    for index, option in enumerate(options, start=1):
        update_job(
            job_id,
            status=f"Preparing selected art {index}/{len(options)}: {option.display_name}",
        )
        if not option.cache_path.exists():
            if not option.png_url:
                raise ValueError(f"The selected custom art is missing: {option.display_name}")
            try:
                client._download_png(option, lambda text: update_job(job_id, status=text))
            except urllib.error.HTTPError as exc:
                if exc.code == 403:
                    raise ValueError(
                        f"Cannot download {option.display_name} ({option.set_code.upper()} "
                        f"#{option.collector_number}): the image host refused access (HTTP 403). "
                        "Waiting in this screen will not retry it. Check access to cards.scryfall.io, "
                        "choose another available art, or add custom art, then retry Print setup."
                    ) from exc
                raise ValueError(f"Cannot download {option.display_name}: image host returned HTTP {exc.code}.") from exc
            except urllib.error.URLError as exc:
                raise ValueError(
                    f"Cannot download {option.display_name}: image host could not be reached. "
                    "Check your connection, then retry Print setup."
                ) from exc
        if not option.cache_path.exists():
            raise ValueError(f"Could not download the selected art: {option.display_name}")
        prepared_sources.append(option.cache_path)
        if progress_callback:
            progress_callback(
                5 + (20 * index / max(1, len(options))),
                f"Downloaded or found {index}/{len(options)} selected art(s)",
            )

    warning = ""
    try:
        pending_upscales = sum(
            1 for source in prepared_sources if client.upscaler.cached_path(source) == source
        )

        def upscale_progress(done: int, total: int) -> None:
            if not progress_callback:
                return
            if total:
                progress_callback(
                    25 + (68 * done / total),
                    f"AI-upscaling selected arts: {done}/{total}",
                )
            else:
                progress_callback(93, "All selected arts already have cached AI upscales")

        if progress_callback and pending_upscales:
            progress_callback(25, f"Starting AI upscale for {pending_upscales} art(s)...")

        def upscale_status(text: str) -> None:
            update_job(job_id, status=text)
            if progress_callback and text.startswith("Validating and saving AI-upscaled arts:"):
                progress_callback(93, text)

        client.upscaler.ensure_batch(
            prepared_sources,
            status_callback=upscale_status,
            progress_callback=upscale_progress,
        )
    except (OSError, core.UpscaleError) as exc:
        failed = [option.display_name for option in options
                  if client.upscaler.cached_path(option.cache_path).resolve() == option.cache_path.resolve()]
        raise core.UpscaleError(
            "AI upscaling failed for: " + ", ".join(failed) + ". " + str(exc)
        ) from exc

    failed = [option.display_name for option in options
              if client.upscaler.cached_path(option.cache_path).resolve() == option.cache_path.resolve()]
    if failed:
        raise core.UpscaleError("Valid AI upscales are required for: " + ", ".join(failed)
                               + ". Try Print setup again.")

    prepared = {}
    image_paths = dict(job_snapshot.get("image_paths") or {})
    print_image_paths = dict(job_snapshot.get("print_image_paths") or {})
    upscaled_count = 0
    if progress_callback:
        progress_callback(95, "Finalizing prepared images...")
    for option in options:
        image_paths[option.preference_id] = str(option.cache_path)
        print_path = client.upscaler.cached_path(option.cache_path)
        print_image_paths[option.preference_id] = str(print_path)
        is_upscaled = print_path != option.cache_path
        if is_upscaled:
            upscaled_count += 1
        prepared[option.preference_id] = {
            "image_url": local_image_url(job_id, option.preference_id),
            "thumbnail_url": local_image_url(job_id, option.preference_id) + f"&thumbnail=1&mtime={option.cache_path.stat().st_mtime_ns}",
            "print_upscaled": is_upscaled,
        }

    with JOBS_LOCK:
        current_job = JOBS.get(job_id)
        if current_job is not None:
            current_job["image_paths"] = image_paths
            current_job["print_image_paths"] = print_image_paths
            current_job["status"] = (
                f"Prepared {len(options)} selected art(s); {upscaled_count} AI-upscaled."
            )

    return {
        "prepared": prepared,
        "prepared_count": len(options),
        "upscaled_count": upscaled_count,
        "warning": warning,
    }


def start_prepare_operation(payload: dict) -> str:
    operation_id = create_operation("prepare", "Starting selected-art preparation...")

    def worker() -> None:
        try:
            result = prepare_selected(
                payload,
                progress_callback=lambda percent, status: update_operation(
                    operation_id, percent, status
                ),
            )
            update_operation(
                operation_id,
                100,
                f"Prepared {result['prepared_count']} selected art(s).",
                state="done",
                result=result,
            )
        except Exception as exc:
            # Frozen desktop builds have no visible stderr. Keep the traceback
            # so a missing runtime file can be identified from the failing step.
            try:
                core.DATA_DIR.mkdir(parents=True, exist_ok=True)
                (core.DATA_DIR / "print_setup_error.log").write_text(traceback.format_exc(), encoding="utf-8")
            except OSError:
                pass
            update_operation(operation_id, 100, str(exc), state="error", error=str(exc))

    threading.Thread(target=worker, daemon=True).start()
    return operation_id


def require_print_upscale(job: dict, image_id: str, source: Path) -> None:
    record = (job.get("option_sources") or {}).get(image_id)
    if not record:
        return  # Directly uploaded print images and list cards do not use AI preparation.
    original = Path(record["cache_path"]).expanduser().resolve()
    cache = card_client_class(job.get("game", "mtg"))(
        Path(str(job.get("cache_dir") or core.DEFAULT_CACHE_DIR))
    ).upscaler
    prepared = cache.cached_path(original).resolve()
    if prepared == original or prepared != source.resolve():
        raise ValueError(f"{record.get('display_name') or image_id}: valid AI upscale required. "
                         "Run Print setup again to retry this card.")


def selected_image_paths(payload: dict, job: dict) -> list[Path]:
    image_paths = dict(job.get("image_paths") or {})
    print_image_paths = dict(job.get("print_image_paths") or image_paths)
    selected: list[Path] = []
    if "print_items" in payload:
        for item in payload.get("print_items") or []:
            source = Path(str(print_image_paths.get(str(item.get("preference_id") or ""), ""))).expanduser()
            require_print_upscale(job, str(item.get("preference_id") or ""), source)
            if source.exists():
                selected.append(source)
        return selected
    for slot in payload.get("slots") or []:
        options = slot.get("options") or []
        try:
            current_index = int(slot.get("current_index") or 0)
        except (TypeError, ValueError):
            current_index = 0
        current = options[current_index] if 0 <= current_index < len(options) else None
        if not current:
            continue
        source = Path(str(print_image_paths.get(str(current.get("preference_id") or ""), ""))).expanduser()
        require_print_upscale(job, str(current.get("preference_id") or ""), source)
        if not source.exists():
            continue
        try:
            quantity = max(1, int(slot.get("quantity") or 1))
        except (TypeError, ValueError):
            quantity = 1
        selected.extend([source] * quantity)
    return selected


def selected_print_items(payload: dict, job: dict) -> list[dict]:
    """Resolve printable images while retaining generated list cards in queue order."""
    if "print_items" not in payload:
        return [{"kind": "image", "source": source} for source in selected_image_paths(payload, job)]
    image_paths = dict(job.get("image_paths") or {})
    print_image_paths = dict(job.get("print_image_paths") or image_paths)
    resolved: list[dict] = []
    for raw_item in payload.get("print_items") or []:
        if str(raw_item.get("kind") or "image").casefold() == "list":
            entries = []
            for raw_entry in (raw_item.get("entries") or [])[:300]:
                name = str(raw_entry.get("name") or "").strip()[:200]
                if not name:
                    continue
                try:
                    quantity = max(1, min(999, int(raw_entry.get("quantity") or 1)))
                except (TypeError, ValueError):
                    quantity = 1
                entries.append({"name": name, "quantity": quantity})
            if entries:
                resolved.append({
                    "kind": "list",
                    "title": str(raw_item.get("title") or "Decklist").strip()[:80] or "Decklist",
                    "entries": entries,
                })
            continue
        preference_id = str(raw_item.get("preference_id") or "")
        source = Path(str(print_image_paths.get(preference_id, ""))).expanduser()
        require_print_upscale(job, preference_id, source)
        if source.exists():
            resolved.append({"kind": "image", "source": source})
    return resolved


def decode_uploaded_images(raw_images) -> list[tuple[str, bytes]]:
    """Decode and validate browser-provided image data before anything is written."""
    from PIL import Image

    if not isinstance(raw_images, list) or not raw_images:
        raise ValueError("Choose at least one image file.")
    if len(raw_images) > 50:
        raise ValueError("Add no more than 50 images at a time.")

    validated = []
    total_bytes = 0
    for raw_image in raw_images:
        if not isinstance(raw_image, dict):
            raise ValueError("One of the selected files is not a readable image.")
        name = Path(str(raw_image.get("name") or "image")).name[:200] or "image"
        data_url = str(raw_image.get("data_url") or "")
        if "," not in data_url:
            raise ValueError(f"{name} is not a readable image file.")
        try:
            encoded = data_url.split(",", 1)[1]
            image_data = base64.b64decode(encoded, validate=True)
        except Exception as exc:
            raise ValueError(f"{name} is not a readable image file.") from exc
        total_bytes += len(image_data)
        if not image_data or len(image_data) > 25 * 1024 * 1024:
            raise ValueError(f"{name} must be 25 MB or smaller.")
        if total_bytes > 100 * 1024 * 1024:
            raise ValueError("The selected images must total 100 MB or less.")
        try:
            with Image.open(io.BytesIO(image_data)) as opened:
                width, height = opened.size
                opened.verify()
        except Exception as exc:
            raise ValueError(f"{name} is not a supported image file.") from exc
        if width < 1 or height < 1 or width * height > 100_000_000:
            raise ValueError(f"{name} has unsupported image dimensions.")
        validated.append((name, image_data))
    return validated


def add_print_images(payload: dict) -> dict:
    """Validate local image uploads and attach them to a printable job."""
    validated = decode_uploaded_images(payload.get("images") or [])
    job_id = str(payload.get("job_id") or "")
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            job_id = uuid4().hex
            JOBS[job_id] = {
                "state": "done",
                "status": "Local images ready for printing.",
                "done": 0,
                "total": 0,
                "slots": [],
                "deck_sections": {"mainboard": [], "sideboard": [], "maybeboard": []},
                "image_paths": {},
                "print_image_paths": {},
            }

    upload_dir = Path(tempfile.gettempdir()) / "mtg-art-picker-print-images" / job_id
    upload_dir.mkdir(parents=True, exist_ok=True)

    added = []
    for name, image_data in validated:
        preference_id = f"local-{uuid4().hex}"
        destination = upload_dir / f"{preference_id}.img"
        destination.write_bytes(image_data)
        with JOBS_LOCK:
            current_job = JOBS[job_id]
            current_job.setdefault("image_paths", {})[preference_id] = str(destination)
            current_job.setdefault("print_image_paths", {})[preference_id] = str(destination)
        added.append({
            "preference_id": preference_id,
            "name": name,
            "image_url": f"/api/image?job={urllib.parse.quote(job_id)}&id={urllib.parse.quote(preference_id)}",
        })
    return {"job_id": job_id, "images": added}


def import_custom_art(payload: dict) -> dict:
    """Persist user-selected artwork for a fetched card and expose it immediately."""
    from PIL import Image, ImageOps

    job_id = str(payload.get("job_id") or "")
    requested_name = str(payload.get("card_name") or "").strip()
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        job_snapshot = dict(job or {})
    if not job_snapshot:
        raise ValueError("Find arts before adding custom art.")
    matching_names = [
        str(slot.get("name") or "")
        for slot in (job_snapshot.get("slots") or [])
        if core.normalize_name(str(slot.get("name") or "")) == core.normalize_name(requested_name)
    ]
    if not requested_name or not matching_names:
        raise ValueError("That card no longer belongs to the current art search.")
    card_name = matching_names[0]
    validated = decode_uploaded_images(payload.get("images") or [])

    converted = []
    for original_name, image_data in validated:
        with Image.open(io.BytesIO(image_data)) as opened:
            image = ImageOps.exif_transpose(opened).convert("RGBA")
        output = io.BytesIO()
        image.save(output, format="PNG", compress_level=3)
        converted.append((Path(original_name).stem, output.getvalue()))

    card_folder = core.DEFAULT_CUSTOM_ART_DIR / core.safe_folder_name(card_name)
    card_folder.mkdir(parents=True, exist_ok=True)
    destinations = []
    for original_stem, png_data in converted:
        base_name = core.safe_filename(original_stem) or "custom art"
        destination = unique_destination(card_folder, f"{base_name}.png")
        destination.write_bytes(png_data)
        destinations.append(destination.resolve())

    destination_set = set(destinations)
    options = [
        option for option in core.custom_art_options(card_name, core.DEFAULT_CUSTOM_ART_DIR)
        if option.cache_path.resolve() in destination_set
    ]
    if len(options) != len(destinations):
        raise ValueError("The custom art was saved but could not be added to the current card.")

    with JOBS_LOCK:
        current_job = JOBS.get(job_id)
        if current_job is None:
            raise ValueError("The current art search has expired.")
        image_paths = current_job.setdefault("image_paths", {})
        print_image_paths = current_job.setdefault("print_image_paths", {})
        option_sources = current_job.setdefault("option_sources", {})
        for option in options:
            image_paths[option.preference_id] = str(option.cache_path)
            print_image_paths[option.preference_id] = str(option.cache_path)
            option_sources[option.preference_id] = option_source_to_json(option)
        for slot in current_job.get("slots") or []:
            if core.normalize_name(str(slot.get("name") or "")) != core.normalize_name(card_name):
                continue
            existing_ids = {
                str(raw_option.get("preference_id") or "") for raw_option in (slot.get("options") or [])
            }
            slot.setdefault("options", []).extend(
                option_to_json(option, job_id) for option in options
                if option.preference_id not in existing_ids
            )
        current_job["total_options"] = int(current_job.get("total_options") or 0) + len(options)

    return {"card_name": card_name, "options": [option_to_json(option, job_id) for option in options]}


def _wrap_pdf_text(text: str, font_name: str, font_size: float, max_width: float) -> list[str]:
    from reportlab.pdfbase.pdfmetrics import stringWidth

    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if current and stringWidth(candidate, font_name, font_size) > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
        while current and stringWidth(current, font_name, font_size) > max_width and len(current) > 1:
            split_at = max(1, int(len(current) * max_width / stringWidth(current, font_name, font_size)))
            lines.append(current[:split_at])
            current = current[split_at:]
    if current:
        lines.append(current)
    return lines or [""]


def fit_pdf_list_layout(entries: list[dict], content_width: float, content_height: float) -> dict:
    """Prefer one column and return the largest exact ReportLab font size that fits."""
    gap = 2.5 * 72 / 25.4

    def try_layout(font_size: float, columns: int) -> dict | None:
        column_width = (content_width - gap * (columns - 1)) / columns
        capacity = max(1, int(content_height // (font_size * 1.18)))
        wrapped = [
            _wrap_pdf_text(f"{entry['quantity']} {entry['name']}", "Helvetica", font_size, column_width)
            for entry in entries
        ]
        column = 0
        used = 0
        positioned = []
        for lines in wrapped:
            if used and used + len(lines) > capacity:
                column += 1
                used = 0
            if column >= columns or len(lines) > capacity:
                return None
            positioned.append((column, used, lines))
            used += len(lines)
        return {
            "font_size": font_size,
            "columns": columns,
            "column_width": column_width,
            "leading": font_size * 1.18,
            "positioned": positioned,
        }

    # A second column is used only when one column cannot fit at a readable 6 pt.
    columns = 1 if try_layout(6.0, 1) is not None else 2
    font_size = 18.0
    while font_size >= 3.0:
        result = try_layout(font_size, columns)
        if result is not None:
            return result
        font_size -= 0.25
    return try_layout(3.0, columns) or {
        "font_size": 3.0, "columns": columns, "column_width": content_width,
        "leading": 3.54, "positioned": [],
    }


def draw_list_card(pdf, item: dict, x_mm: float, y_mm: float, card_width_mm: float,
                   card_height_mm: float, bleed_mm: float) -> None:
    from reportlab.lib.units import mm

    cell_width_mm = card_width_mm + 2 * bleed_mm
    cell_height_mm = card_height_mm + 2 * bleed_mm
    pdf.saveState()
    pdf.setFillColorRGB(1, 1, 1)
    pdf.rect(x_mm * mm, y_mm * mm, cell_width_mm * mm, cell_height_mm * mm, fill=1, stroke=0)
    trim_x = (x_mm + bleed_mm) * mm
    trim_y = (y_mm + bleed_mm) * mm
    trim_width = card_width_mm * mm
    trim_height = card_height_mm * mm
    margin = 4 * mm
    gap = 2.5 * mm
    content_width = trim_width - 2 * margin
    title_y = trim_y + trim_height - 7 * mm
    top_y = title_y - 8 * mm
    bottom_y = trim_y + 4 * mm
    layout = fit_pdf_list_layout(item.get("entries") or [], content_width, top_y - bottom_y)
    title_size = min(18.0, max(9.0, layout["font_size"] * 1.25))
    pdf.setFillColorRGB(0, 0, 0)
    pdf.setFont("Helvetica-Bold", title_size)
    title = str(item.get("title") or "Decklist")
    while title_size > 6 and pdf.stringWidth(title, "Helvetica-Bold", title_size) > content_width:
        title_size -= 0.5
        pdf.setFont("Helvetica-Bold", title_size)
    pdf.drawCentredString(trim_x + trim_width / 2, title_y, title)
    pdf.setFont("Helvetica", layout["font_size"])
    for column, start_line, lines in layout["positioned"]:
        text_x = trim_x + margin + column * (layout["column_width"] + gap)
        for offset, line in enumerate(lines):
            pdf.drawString(text_x, top_y - (start_line + offset) * layout["leading"], line)
    pdf.restoreState()


def trim_custom_print_bleed(image):
    """Recognize a black 1/8-inch bleed on a standard 2.75 x 3.75 upload."""
    from PIL import ImageStat

    if abs(image.width / image.height - 2.75 / 3.75) > 0.003:
        return image
    inset_x = round(image.width / 22)
    inset_y = round(image.height / 30)
    if min(inset_x, inset_y) < 1:
        return image
    # Require every discarded strip to be black; never crop colored artwork
    # merely because its aspect ratio happens to match a print-ready card.
    rgb = image.convert("RGB")
    strips = (
        (0, 0, image.width, inset_y),
        (0, image.height - inset_y, image.width, image.height),
        (0, inset_y, inset_x, image.height - inset_y),
        (image.width - inset_x, inset_y, image.width, image.height - inset_y),
    )
    if any(max(ImageStat.Stat(rgb.crop(box)).extrema[channel][1]
               for channel in range(3)) > 40 for box in strips):
        return image
    return image.crop((inset_x, inset_y, image.width - inset_x, image.height - inset_y))


def is_custom_image_id(image_id: str) -> bool:
    return image_id.startswith(("custom__", "local-"))


@lru_cache(maxsize=256)
def build_thumbnail_image(source_path: str, source_mtime_ns: int, custom_art: bool = False) -> bytes:
    """Bound browsing decode/transfer costs without altering print sources."""
    from PIL import Image, ImageOps

    del source_mtime_ns  # Part of the cache key.
    with Image.open(source_path) as opened:
        image = ImageOps.exif_transpose(opened)
        if custom_art:
            image = trim_custom_print_bleed(image)
        image.thumbnail((488, 680), Image.Resampling.LANCZOS)
    output = io.BytesIO()
    image.save(output, format="PNG", compress_level=3)
    return output.getvalue()


@lru_cache(maxsize=128)
def build_preview_image(source_path: str, source_mtime_ns: int, custom_art: bool = False) -> bytes:
    """Return the original display PNG without changing any card colors."""
    from PIL import Image, ImageOps

    del source_mtime_ns  # Included in the cache key so refreshed art invalidates the result.
    source_data = Path(source_path).read_bytes()
    if source_data.startswith(b"\x89PNG\r\n\x1a\n") and not custom_art:
        return source_data

    # Locally added print images may be JPEG, WebP, or another Pillow-supported
    # format. Convert the decoded pixels to PNG without applying color filters.
    with Image.open(io.BytesIO(source_data)) as opened:
        image = ImageOps.exif_transpose(opened)
        image.load()
    if custom_art:
        image = trim_custom_print_bleed(image)
    output = io.BytesIO()
    image.save(output, format="PNG", compress_level=3)
    return output.getvalue()


@lru_cache(maxsize=128)
def build_print_image(
    source_path: str,
    source_mtime_ns: int,
    card_width_mm: float,
    card_height_mm: float,
    bleed_mm: float,
    output_format: str = "PNG",
    custom_art: bool = False,
) -> bytes:
    """Normalize a card to trim size and extend its artwork through the bleed."""
    from PIL import Image, ImageDraw, ImageOps

    def js_round(value: float) -> int:
        """JavaScript Math.round for the non-negative values used by devprint."""
        return int(value + 0.5)

    del source_mtime_ns  # Included in the cache key so refreshed art invalidates the result.
    with Image.open(source_path) as opened:
        source = ImageOps.exif_transpose(opened).convert("RGBA")
    if custom_art:
        source = trim_custom_print_bleed(source)

    # Match devprint's calculateDpi/addBleedEdge sizing exactly: calculate an
    # average DPI from both source dimensions, round it, then cover-crop onto the
    # physical card dimensions derived from that DPI.
    dpi_width = source.width / (card_width_mm / 25.4)
    dpi_height = source.height / (card_height_mm / 25.4)
    dpi = js_round((dpi_width + dpi_height) / 2)
    pixels_per_mm = dpi / 25.4
    card_width_px = max(1, js_round(card_width_mm * pixels_per_mm))
    card_height_px = max(1, js_round(card_height_mm * pixels_per_mm))
    card = ImageOps.fit(
        source,
        (card_width_px, card_height_px),
        method=Image.Resampling.BICUBIC,
        centering=(0.5, 0.5),
    )
    bleed_px = max(0, js_round(bleed_mm * pixels_per_mm))

    if bleed_px:
        # Direct translation of devprint's addBleedEdge implementation.
        dpi_scale = dpi / 300
        corner_size = max(1, min(js_round(30 * dpi_scale), card_width_px, card_height_px))
        sample_inset = js_round(10 * dpi_scale)
        corner_radius = max(1, js_round(2.5 * pixels_per_mm))
        corner_overlap = max(1, js_round(0.4 * pixels_per_mm))
        cut_radius = max(1, corner_radius - corner_overlap)

        corner_configs = (
            (0, 0, False, False),
            (card_width_px - corner_size, 0, True, False),
            (0, card_height_px - corner_size, False, True),
            (card_width_px - corner_size, card_height_px - corner_size, True, True),
        )
        for rect_x, rect_y, from_right, from_bottom in corner_configs:
            corner = card.crop((rect_x, rect_y, rect_x + corner_size, rect_y + corner_size))
            pixels = list(corner.getdata())
            needs_corner_fill = any(
                a == 0 or (r > 200 and g > 200 and b > 200) for r, g, b, a in pixels
            )
            if not needs_corner_fill:
                continue

            # devprint samples a fixed 10x10 square at its DPI-scaled inset and
            # fills with that square's average color; it does not copy a texture.
            sample_x = card_width_px - sample_inset - 10 if from_right else sample_inset
            sample_y = card_height_px - sample_inset - 10 if from_bottom else sample_inset
            sample = card.crop((sample_x, sample_y, sample_x + 10, sample_y + 10))
            sample_pixels = [pixel for pixel in sample.getdata() if pixel[3] != 0]
            if sample_pixels:
                fill_color = tuple(
                    js_round(sum(pixel[channel] for pixel in sample_pixels) / len(sample_pixels))
                    for channel in range(3)
                ) + (255,)
            else:
                fill_color = (0, 0, 0, 255)
            fill = Image.new("RGBA", (corner_size, corner_size), fill_color)
            mask = Image.new("L", (corner_size, corner_size), 255)
            mask_draw = ImageDraw.Draw(mask)
            center_x = corner_size - corner_radius if from_right else corner_radius
            center_y = corner_size - corner_radius if from_bottom else corner_radius
            mask_draw.ellipse(
                (center_x - cut_radius, center_y - cut_radius, center_x + cut_radius, center_y + cut_radius),
                fill=0,
            )
            card.paste(fill, (rect_x, rect_y), mask)

        # Inspect the original edge colors without rewriting any pixels in the
        # printable card face. Bleed preparation must not mute the artwork.
        pixels = card.load()

        # Mirrored corner patches are sampled a few pixels in from the card and
        # can therefore pick up artwork that does not match the true corner.
        # Preserve black corners explicitly in the disposable bleed area.
        black_bleed_corners = (
            pixels[0, 0][:3] == (0, 0, 0),
            pixels[card_width_px - 1, 0][:3] == (0, 0, 0),
            pixels[0, card_height_px - 1][:3] == (0, 0, 0),
            pixels[card_width_px - 1, card_height_px - 1][:3] == (0, 0, 0),
        )

        final_width = card_width_px + 2 * bleed_px
        final_height = card_height_px + 2 * bleed_px
        extended = Image.new("RGBA", (final_width, final_height))
        extended.paste(card, (bleed_px, bleed_px))

        black_threshold = 30
        left_edge = card.crop((0, 0, 1, card_height_px)).convert("RGB")
        black_pixels = sum(
            1 for r, g, b in left_edge.getdata()
            if r < black_threshold and g < black_threshold and b < black_threshold
        )
        mostly_black_border = black_pixels / card_height_px > 0.7

        if mostly_black_border:
            # devprint uses an unscaled, fixed eight-pixel slice.
            edge_slice = min(8, card_width_px, card_height_px)
            boxes = (
                ((0, 0, edge_slice, card_height_px), (0, bleed_px), (bleed_px, card_height_px)),
                ((card_width_px - edge_slice, 0, card_width_px, card_height_px), (bleed_px + card_width_px, bleed_px), (bleed_px, card_height_px)),
                ((0, 0, card_width_px, edge_slice), (bleed_px, 0), (card_width_px, bleed_px)),
                ((0, card_height_px - edge_slice, card_width_px, card_height_px), (bleed_px, bleed_px + card_height_px), (card_width_px, bleed_px)),
                ((0, 0, edge_slice, edge_slice), (0, 0), (bleed_px, bleed_px)),
                ((card_width_px - edge_slice, 0, card_width_px, edge_slice), (bleed_px + card_width_px, 0), (bleed_px, bleed_px)),
                ((0, card_height_px - edge_slice, edge_slice, card_height_px), (0, bleed_px + card_height_px), (bleed_px, bleed_px)),
                ((card_width_px - edge_slice, card_height_px - edge_slice, card_width_px, card_height_px), (bleed_px + card_width_px, bleed_px + card_height_px), (bleed_px, bleed_px)),
            )
            for source_box, destination, size in boxes:
                extended.paste(card.crop(source_box).resize(size, Image.Resampling.BICUBIC), destination)
        else:
            # devprint uses different source offsets for sides and corners. That
            # distinction is essential: the corner sources reach the actual card
            # corner, while the side sources overscan four pixels farther inward.
            overscan = 4
            span = bleed_px + overscan
            side_x = overscan
            side_y = overscan
            right_edge_x = card_width_px - bleed_px - overscan * 2
            bottom_edge_y = card_height_px - bleed_px - overscan * 2
            right_corner_x = card_width_px - bleed_px - overscan
            bottom_corner_y = card_height_px - bleed_px - overscan
            paste_x_right = bleed_px + card_width_px - overscan
            paste_y_bottom = bleed_px + card_height_px - overscan

            left = ImageOps.mirror(card.crop((side_x, 0, side_x + span, card_height_px)))
            right = ImageOps.mirror(card.crop((right_edge_x, 0, right_edge_x + span, card_height_px)))
            top = ImageOps.flip(card.crop((0, side_y, card_width_px, side_y + span)))
            bottom = ImageOps.flip(card.crop((0, bottom_edge_y, card_width_px, bottom_edge_y + span)))
            extended.paste(left, (0, bleed_px))
            extended.paste(right, (paste_x_right, bleed_px))
            extended.paste(top, (bleed_px, 0))
            extended.paste(bottom, (bleed_px, paste_y_bottom))

            corners = (
                (ImageOps.flip(ImageOps.mirror(card.crop((side_x, side_y, side_x + span, side_y + span)))), (0, 0)),
                (ImageOps.flip(ImageOps.mirror(card.crop((right_corner_x, side_y, right_corner_x + span, side_y + span)))), (paste_x_right, 0)),
                (ImageOps.flip(ImageOps.mirror(card.crop((side_x, bottom_corner_y, side_x + span, bottom_corner_y + span)))), (0, paste_y_bottom)),
                (ImageOps.flip(ImageOps.mirror(card.crop((right_corner_x, bottom_corner_y, right_corner_x + span, bottom_corner_y + span)))), (paste_x_right, paste_y_bottom)),
            )
            for corner, destination in corners:
                extended.paste(corner, destination)

        black_corner = Image.new("RGBA", (bleed_px, bleed_px), (0, 0, 0, 255))
        bleed_corner_positions = (
            (0, 0),
            (bleed_px + card_width_px, 0),
            (0, bleed_px + card_height_px),
            (bleed_px + card_width_px, bleed_px + card_height_px),
        )
        for is_black, position in zip(black_bleed_corners, bleed_corner_positions):
            if is_black:
                extended.paste(black_corner, position)
        card = extended

    output = io.BytesIO()
    if output_format.upper() == "JPEG":
        card.convert("RGB").save(output, format="JPEG", quality=92, subsampling=0)
    else:
        card.convert("RGB").save(output, format="PNG", compress_level=3)
    return output.getvalue()


def create_print_pdf(payload: dict, progress_callback=None) -> tuple[bytes, str, int, int]:
    from concurrent.futures import ThreadPoolExecutor, as_completed

    from reportlab.lib.utils import ImageReader
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas

    job_id = str(payload.get("job_id") or "")
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        items = payload.get("print_items")
        if not isinstance(items, list) or not items or not all(
            isinstance(item, dict) and item.get("kind") == "list" for item in items
        ):
            raise ValueError("Fetch arts before creating a PDF with card images.")
        job = {}

    print_items = selected_print_items(payload, job)
    if not print_items:
        raise ValueError("There are no selected cards to print.")
    if progress_callback:
        progress_callback(2, f"Checking {len(print_items)} card(s)...")

    page_sizes_mm = {"letter": (215.9, 279.4), "a4": (210.0, 297.0)}
    page_size_name = str(payload.get("page_size") or "letter").casefold()
    if page_size_name not in page_sizes_mm:
        raise ValueError("Page size must be Letter or A4.")
    page_width_mm, page_height_mm = page_sizes_mm[page_size_name]
    orientation = str(payload.get("orientation") or "portrait").casefold()
    if orientation not in {"portrait", "landscape"}:
        raise ValueError("Orientation must be portrait or landscape.")
    if orientation == "landscape":
        page_width_mm, page_height_mm = page_height_mm, page_width_mm

    card_width_mm = _bounded_float(payload, "card_width_mm", 63.0, 20.0, 200.0)
    card_height_mm = _bounded_float(payload, "card_height_mm", 88.0, 20.0, 200.0)
    bleed_mm = _bounded_float(payload, "bleed_mm", 1.5, 0.0, 10.0)
    guide_width_mm = _bounded_float(payload, "guide_width_mm", 0.3, 0.05, 2.0)
    cut_lines = bool(payload.get("cut_lines", True))
    cell_width_mm = card_width_mm + 2 * bleed_mm
    cell_height_mm = card_height_mm + 2 * bleed_mm
    columns = int(page_width_mm // cell_width_mm)
    rows = int(page_height_mm // cell_height_mm)
    if columns < 1 or rows < 1:
        raise ValueError("The card dimensions do not fit on the selected page.")
    per_page = columns * rows
    pages = (len(print_items) + per_page - 1) // per_page

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(page_width_mm * mm, page_height_mm * mm), pageCompression=1)
    grid_width_mm = columns * cell_width_mm
    grid_height_mm = rows * cell_height_mm
    origin_x_mm = (page_width_mm - grid_width_mm) / 2
    origin_y_mm = (page_height_mm - grid_height_mm) / 2
    unique_sources = list(dict.fromkeys(
        item["source"] for item in print_items if item.get("kind") == "image"
    ))

    def prepare_source(source: Path) -> tuple[Path, bytes]:
        return (
            source,
            build_print_image(
                str(source),
                source.stat().st_mtime_ns,
                card_width_mm,
                card_height_mm,
                bleed_mm,
                "JPEG",
                custom_art=source in custom_sources,
            ),
        )

    custom_sources = {
        Path(str(path)).expanduser()
        for key in ("image_paths", "print_image_paths")
        for image_id, path in (job.get(key) or {}).items()
        if is_custom_image_id(image_id)
    }
    worker_count = min(4, max(1, len(unique_sources)))
    prepared_images = {}
    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        futures = {executor.submit(prepare_source, source): source for source in unique_sources}
        for completed_count, future in enumerate(as_completed(futures), start=1):
            source, prepared = future.result()
            prepared_images[source] = prepared
            if progress_callback:
                progress_callback(
                    5 + (65 * completed_count / max(1, len(unique_sources))),
                    f"Preparing card images: {completed_count}/{len(unique_sources)} unique art(s)",
                )

    for page_index in range(pages):
        for local_index, item in enumerate(print_items[page_index * per_page : (page_index + 1) * per_page]):
            column = local_index % columns
            row_from_top = local_index // columns
            x_mm = origin_x_mm + column * cell_width_mm
            y_mm = page_height_mm - origin_y_mm - (row_from_top + 1) * cell_height_mm
            if item.get("kind") == "list":
                draw_list_card(pdf, item, x_mm, y_mm, card_width_mm, card_height_mm, bleed_mm)
            else:
                source = item["source"]
                image_reader = ImageReader(io.BytesIO(prepared_images[source]))
                pdf.drawImage(
                    image_reader,
                    x_mm * mm,
                    y_mm * mm,
                    width=cell_width_mm * mm,
                    height=cell_height_mm * mm,
                    preserveAspectRatio=False,
                    mask="auto",
                )
            if cut_lines and bleed_mm > 0:
                trim_x = (x_mm + bleed_mm) * mm
                trim_y = (y_mm + bleed_mm) * mm
                trim_right = trim_x + card_width_mm * mm
                trim_top = trim_y + card_height_mm * mm
                bleed = bleed_mm * mm
                segments = (
                    (trim_x - bleed, trim_y, trim_x, trim_y),
                    (trim_x, trim_y - bleed, trim_x, trim_y),
                    (trim_right, trim_y, trim_right + bleed, trim_y),
                    (trim_right, trim_y - bleed, trim_right, trim_y),
                    (trim_x - bleed, trim_top, trim_x, trim_top),
                    (trim_x, trim_top, trim_x, trim_top + bleed),
                    (trim_right, trim_top, trim_right + bleed, trim_top),
                    (trim_right, trim_top, trim_right, trim_top + bleed),
                )
                pdf.saveState()
                pdf.setStrokeColorRGB(173 / 255, 1, 47 / 255)
                pdf.setLineWidth(guide_width_mm * mm)
                pdf.setDash()
                for segment in segments:
                    pdf.line(*segment)
                pdf.restoreState()
        if cut_lines:
            pdf.saveState()
            pdf.setStrokeColorRGB(173 / 255, 1, 47 / 255)
            pdf.setLineWidth(guide_width_mm * mm)
            pdf.setDash()
            top_trim = page_height_mm - origin_y_mm - bleed_mm
            bottom_trim = origin_y_mm + bleed_mm
            for column in range(columns):
                trim_left = origin_x_mm + column * cell_width_mm + bleed_mm
                trim_right = trim_left + card_width_mm
                for x_position in (trim_left, trim_right):
                    pdf.line(x_position * mm, 0, x_position * mm, bottom_trim * mm)
                    pdf.line(x_position * mm, top_trim * mm, x_position * mm, page_height_mm * mm)
            left_trim = origin_x_mm + bleed_mm
            right_trim = page_width_mm - origin_x_mm - bleed_mm
            for row_from_bottom in range(rows):
                trim_bottom = origin_y_mm + row_from_bottom * cell_height_mm + bleed_mm
                trim_top = trim_bottom + card_height_mm
                for y_position in (trim_bottom, trim_top):
                    pdf.line(0, y_position * mm, left_trim * mm, y_position * mm)
                    pdf.line(right_trim * mm, y_position * mm, page_width_mm * mm, y_position * mm)
            pdf.restoreState()
        pdf.showPage()
        if progress_callback:
            progress_callback(
                70 + (28 * (page_index + 1) / max(1, pages)),
                f"Building PDF pages: {page_index + 1}/{pages}",
            )
    pdf.save()
    if progress_callback:
        progress_callback(99, "Finalizing PDF download...")

    filename = core.safe_filename(str(payload.get("filename") or "cards")) or "cards"
    if not filename.casefold().endswith(".pdf"):
        filename += ".pdf"
    return buffer.getvalue(), filename, len(print_items), pages


def pdf_disposition(filename: str) -> str:
    # HTTP headers must not contain raw Unicode or control characters.
    if filename.isascii() and filename.isprintable() and '"' not in filename and '\\' not in filename:
        return f'attachment; filename="{filename}"'
    encoded = urllib.parse.quote(filename, safe="")
    return f"""attachment; filename="cards.pdf"; filename*=UTF-8''{encoded}"""


def start_pdf_operation(payload: dict) -> str:
    operation_id = create_operation("pdf", "Starting PDF preparation...")

    def worker() -> None:
        try:
            pdf_data, filename, card_count, page_count = create_print_pdf(
                payload,
                progress_callback=lambda percent, status: update_operation(
                    operation_id, percent, status
                ),
            )
            # Electron saves from a private session directory. Only the operation
            # ID crosses the bridge, never the PDF or a renderer-supplied path.
            pdf_dir = os.environ.get("MTG_ART_PICKER_PDF_DIR")
            if pdf_dir:
                (Path(pdf_dir) / f"{operation_id}.pdf").write_bytes(pdf_data)
                pdf_data = None
            update_operation(
                operation_id,
                100,
                f"PDF ready: {card_count} card(s) on {page_count} page(s).",
                native_save=bool(pdf_dir),
                state="done",
                filename=filename,
                card_count=card_count,
                page_count=page_count,
                pdf_data=pdf_data,
            )
        except Exception as exc:
            update_operation(operation_id, 100, str(exc), state="error", error=str(exc))

    threading.Thread(target=worker, daemon=True).start()
    return operation_id


def export_selected(payload: dict) -> dict:
    job_id = str(payload.get("job_id", ""))
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        raise ValueError("Fetch arts before exporting.")

    export_parent = Path(str(payload.get("export_parent") or core.DEFAULT_EXPORT_PARENT)).expanduser()
    export_parent.mkdir(parents=True, exist_ok=True)
    base_name = core.safe_folder_name(str(payload.get("export_name") or "selected-print-arts"))
    output_folder = export_parent / base_name
    counter = 2
    while output_folder.exists():
        output_folder = export_parent / f"{base_name}-{counter}"
        counter += 1
    output_folder.mkdir(parents=True)

    image_paths = dict(job.get("image_paths") or {})
    copied = 0
    skipped = 0
    lines = []
    for slot_index, slot in enumerate(payload.get("slots") or [], start=1):
        options = slot.get("options", [])
        current_index = int(slot.get("current_index") or 0)
        current_option = options[current_index] if 0 <= current_index < len(options) else None
        if not current_option:
            skipped += 1
            lines.append(f"{slot.get('quantity', 1)}x {slot.get('name', '')}\n  - no selected art")
            continue
        quantity = max(1, int(slot.get("quantity") or 1))
        lines.append(f"{quantity}x {slot.get('name', '')}")
        for copy_number in range(1, quantity + 1):
            source = Path(str(image_paths.get(str(current_option.get("preference_id") or ""), ""))).expanduser()
            if not source.exists():
                continue
            base = core.safe_filename(
                f"{slot_index:03d} {slot.get('name', '')} {current_option.get('set_code', '').upper()} {current_option.get('collector_number', '')}"
            )
            if quantity > 1:
                base = f"{base} copy {copy_number}"
            destination = unique_destination(output_folder, f"{base}.png")
            shutil.copy2(source, destination)
            copied += 1
        lines.append(f"  - {current_option.get('display_name', '')} | {current_option.get('label', '')}")

    (output_folder / "_selected_arts.txt").write_text(
        f"Copied {copied} deck image file(s).\nCards with no selected art: {skipped}\n\n" + "\n".join(lines),
        encoding="utf-8",
    )
    return {"copied": copied, "skipped": skipped, "output_folder": str(output_folder)}


def unique_destination(folder: Path, filename: str) -> Path:
    destination = folder / filename
    if not destination.exists():
        return destination
    stem = destination.stem
    suffix = destination.suffix
    counter = 2
    while True:
        candidate = folder / f"{stem} {counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/":
            self.send_text(HTML, "text/html; charset=utf-8")
        elif parsed.path == "/app.css":
            self.send_text(CSS, "text/css; charset=utf-8")
        elif parsed.path == "/app.js":
            self.send_text(JS, "application/javascript; charset=utf-8")
        elif parsed.path == "/api/settings":
            settings = core.load_settings()
            self.send_json(
                {
                    "ok": True,
                    "settings": {
                        "cache_dir": settings.get("cache_dir", str(core.DEFAULT_CACHE_DIR)),
                        "export_parent": settings.get("export_parent", str(core.DEFAULT_EXPORT_PARENT)),
                        "highlight_double_sided": core.coerce_setting_bool(settings.get("highlight_double_sided"), False),
                        "update_scryfall_images": core.coerce_setting_bool(
                            settings.get(core.UPDATE_SCRYFALL_IMAGES_SETTING),
                            core.DEFAULT_UPDATE_SCRYFALL_IMAGES,
                        ),
                        "art_preference_categories": core.normalize_art_preference_categories(
                            settings.get(core.ART_PREFERENCE_CATEGORIES_SETTING),
                            settings,
                        ),
                        "use_category_priority": core.coerce_setting_bool(
                            settings.get(core.USE_CATEGORY_PRIORITY_SETTING),
                            core.DEFAULT_USE_CATEGORY_PRIORITY,
                        ),
                        "excluded_set_codes": core.normalize_excluded_set_codes(
                            settings.get(core.EXCLUDED_SET_CODES_SETTING)
                        ),
                        "hide_foil_only": core.coerce_setting_bool(
                            settings.get(core.HIDE_FOIL_ONLY_SETTING),
                            core.DEFAULT_HIDE_FOIL_ONLY,
                        ),
                        "available_sets": [
                            {"code": "lea", "name": "Limited Edition Alpha"},
                        ],
                        "ignore_basics": core.coerce_setting_bool(
                            settings.get(core.IGNORE_BASICS_SETTING),
                            core.DEFAULT_IGNORE_BASICS,
                        ),
                        "export_name": "",
                    },
                }
            )
        elif parsed.path == "/api/job":
            query = urllib.parse.parse_qs(parsed.query)
            job_id = query.get("id", [""])[0]
            with JOBS_LOCK:
                job = dict(JOBS.get(job_id) or {})
            if not job:
                self.send_json({"ok": False, "error": "Unknown job."}, HTTPStatus.NOT_FOUND)
            else:
                self.send_json({"ok": True, **job})
        elif parsed.path == "/api/operation":
            query = urllib.parse.parse_qs(parsed.query)
            operation_id = query.get("id", [""])[0]
            operation = operation_for_client(operation_id)
            if not operation:
                self.send_json({"ok": False, "error": "Unknown operation."}, HTTPStatus.NOT_FOUND)
            else:
                self.send_json({"ok": True, **operation})
        elif parsed.path == "/api/pdf-download":
            query = urllib.parse.parse_qs(parsed.query)
            operation_id = query.get("id", [""])[0]
            with OPERATIONS_LOCK:
                operation = OPERATIONS.get(operation_id)
                pdf_data = operation.get("pdf_data") if operation else None
                filename = str(operation.get("filename") or "cards.pdf") if operation else "cards.pdf"
            if not pdf_data:
                self.send_json({"ok": False, "error": "The PDF is not ready."}, HTTPStatus.NOT_FOUND)
            else:
                self.send_bytes(
                    pdf_data,
                    "application/pdf",
                    {"Content-Disposition": pdf_disposition(filename)},
                )
                with OPERATIONS_LOCK:
                    if operation_id in OPERATIONS:
                        OPERATIONS[operation_id]["pdf_data"] = None
        elif parsed.path == "/api/image":
            self.send_image(parsed)
        elif parsed.path == "/api/print-image":
            self.send_print_image(parsed)
        else:
            self.send_json({"ok": False, "error": "Not found."}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        try:
            payload = self.read_json()
            if self.path == "/api/parse-print-lists":
                self.send_json({"ok": True, "decks": parse_print_lists(payload)})
            elif self.path == "/api/fetch":
                job_id = start_fetch_job(payload)
                self.send_json({"ok": True, "job_id": job_id})
            elif self.path == "/api/prepare-selected":
                operation_id = start_prepare_operation(payload)
                self.send_json({"ok": True, "operation_id": operation_id})
            elif self.path == "/api/start-pdf":
                operation_id = start_pdf_operation(payload)
                self.send_json({"ok": True, "operation_id": operation_id})
            elif self.path == "/api/add-print-images":
                self.send_json({"ok": True, **add_print_images(payload)})
            elif self.path == "/api/import-custom-art":
                self.send_json({"ok": True, **import_custom_art(payload)})
            elif self.path == "/api/export":
                self.send_json({"ok": True, **export_selected(payload)})
            elif self.path == "/api/print-pdf":
                pdf_data, filename, card_count, page_count = create_print_pdf(payload)
                self.send_bytes(
                    pdf_data,
                    "application/pdf",
                    {"Content-Disposition": pdf_disposition(filename), "X-Card-Count": str(card_count), "X-Page-Count": str(page_count)},
                )
            elif self.path == "/api/category-preferences":
                settings = core.load_settings()
                categories = core.normalize_art_preference_categories(
                    payload.get("art_preference_categories"),
                    settings,
                )
                use_category_priority = core.coerce_setting_bool(
                    payload.get("use_category_priority"),
                    core.coerce_setting_bool(
                        settings.get(core.USE_CATEGORY_PRIORITY_SETTING),
                        core.DEFAULT_USE_CATEGORY_PRIORITY,
                    ),
                )
                settings[core.ART_PREFERENCE_CATEGORIES_SETTING] = json.dumps(categories)
                settings[core.USE_CATEGORY_PRIORITY_SETTING] = (
                    "true" if use_category_priority else "false"
                )
                core.save_settings(settings)
                self.send_json({
                    "ok": True,
                    "art_preference_categories": categories,
                    "use_category_priority": use_category_priority,
                })
            elif self.path == "/api/set-filters":
                settings = core.load_settings()
                excluded_set_codes = core.normalize_excluded_set_codes(
                    payload.get("excluded_set_codes")
                )
                hide_foil_only = core.coerce_setting_bool(
                    payload.get("hide_foil_only"),
                    core.coerce_setting_bool(
                        settings.get(core.HIDE_FOIL_ONLY_SETTING),
                        core.DEFAULT_HIDE_FOIL_ONLY,
                    ),
                )
                settings["highlight_double_sided"] = "true" if core.coerce_setting_bool(payload.get("highlight_double_sided"), core.coerce_setting_bool(settings.get("highlight_double_sided"), False)) else "false"
                settings[core.EXCLUDED_SET_CODES_SETTING] = json.dumps(excluded_set_codes)
                settings[core.HIDE_FOIL_ONLY_SETTING] = "true" if hide_foil_only else "false"
                core.save_settings(settings)
                self.send_json({
                    "ok": True,
                    "excluded_set_codes": excluded_set_codes,
                    "hide_foil_only": hide_foil_only,
                })
            else:
                self.send_json({"ok": False, "error": "Not found."}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)

    def send_image(self, parsed) -> None:
        query = urllib.parse.parse_qs(parsed.query)
        job_id = query.get("job", [""])[0]
        image_id = query.get("id", [""])[0]
        with JOBS_LOCK:
            job = JOBS.get(job_id)
        if not job or not image_id:
            self.send_error(404)
            return
        path = Path(str((job.get("image_paths") or {}).get(image_id, ""))).expanduser()
        if not path.is_file():
            self.send_error(404)
            return
        builder = build_thumbnail_image if query.get("thumbnail") == ["1"] else build_preview_image
        data = builder(str(path), path.stat().st_mtime_ns, is_custom_image_id(image_id))
        # Only timestamped URLs are reusable; the source may change after import.
        cache_control = "private, max-age=86400" if query.get("mtime") == [str(path.stat().st_mtime_ns)] else "no-store"
        self.send_bytes(data, "image/png", {"Cache-Control": cache_control})

    def send_print_image(self, parsed) -> None:
        query = urllib.parse.parse_qs(parsed.query)
        job_id = query.get("job", [""])[0]
        image_id = query.get("id", [""])[0]
        with JOBS_LOCK:
            job = JOBS.get(job_id)
        if not job or not image_id:
            self.send_error(404)
            return
        source = Path(str((job.get("print_image_paths") or job.get("image_paths") or {}).get(image_id, ""))).expanduser()
        if not source.exists():
            self.send_error(404)
            return
        values = {
            "card_width_mm": query.get("card_width_mm", [63.0])[0],
            "card_height_mm": query.get("card_height_mm", [88.0])[0],
            "bleed_mm": query.get("bleed_mm", [1.5])[0],
        }
        try:
            card_width_mm = _bounded_float(values, "card_width_mm", 63.0, 20.0, 200.0)
            require_print_upscale(job, image_id, source)
            card_height_mm = _bounded_float(values, "card_height_mm", 88.0, 20.0, 200.0)
            bleed_mm = _bounded_float(values, "bleed_mm", 1.5, 0.0, 10.0)
            data = build_print_image(
                str(source), source.stat().st_mtime_ns, card_width_mm, card_height_mm, bleed_mm,
                custom_art=is_custom_image_id(image_id),
            )
        except Exception as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        self.send_bytes(data, "image/png", {"Cache-Control": "private, max-age=86400"})

    def read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8") if length else "{}"
        return json.loads(raw)

    def send_text(self, text: str, content_type: str) -> None:
        data = text.encode("utf-8")
        self.send_bytes(data, content_type, {"Cache-Control": "no-store"})

    def send_bytes(self, data: bytes, content_type: str, headers: dict[str, str] | None = None) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, data: dict, status: HTTPStatus = HTTPStatus.OK) -> None:
        raw = json.dumps(data).encode("utf-8")
        self.send_response(status.value)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format: str, *args) -> None:
        return


def main() -> int:
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    url = f"http://{HOST}:{PORT}/"
    if "--no-browser" not in sys.argv:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    mode_name = "Select First" if SELECT_FIRST_MODE else "Classic"
    print(f"MTG Scryfall Art Picker Web ({mode_name}) is running at {url}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


