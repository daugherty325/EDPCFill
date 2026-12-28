const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("artPicker", {
  savePdf: (id, filename) => ipcRenderer.invoke("save-print-pdf", id, filename),
});
