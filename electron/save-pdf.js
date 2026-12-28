const fs = require("node:fs/promises");
const path = require("node:path");
const { randomUUID } = require("node:crypto");

async function savePdf(dir, id, filename, showDialog) {
  if (typeof id !== "string" || !/^[0-9a-f]{32}$/.test(id)) throw new Error("Invalid PDF ID.");
  const source = path.join(dir, id + ".pdf");
  const name = typeof filename === "string" && /^[^<>:"/\\|?*\x00-\x1f]+\.pdf$/i.test(filename)
    ? filename : "cards.pdf";
  const info = await fs.stat(source);
  if (!info.isFile() || !info.size) throw new Error("The prepared PDF is empty.");
  const { canceled, filePath } = await showDialog({
    title: "Save printable PDF", defaultPath: name,
    filters: [{ name: "PDF documents", extensions: ["pdf"] }],
  });
  if (canceled || !filePath) {
    await fs.unlink(source);
    return false;
  }
  // Finish the copy beside the destination before replacing any existing file.
  const partial = path.join(path.dirname(filePath), "." + randomUUID() + ".tmp");
  try {
    await fs.copyFile(source, partial, fs.constants.COPYFILE_EXCL);
    if ((await fs.stat(partial)).size !== info.size) throw new Error("Incomplete PDF copy.");
    await fs.rename(partial, filePath);
  } catch (error) {
    await fs.unlink(partial).catch(() => {});
    throw error;
  }
  await fs.unlink(source).catch(() => {});
  return true;
}

module.exports = { savePdf };
