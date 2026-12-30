// Copia els fitxers estàtics a _site per publicar-los a GitHub Pages.
import fs from "node:fs/promises";
import path from "node:path";

const SITE = "_site";
const FILES = ["index.html", "config.js", "qr.js", "oauth.html", "README.md"];

await fs.rm(SITE, { recursive: true, force: true });
await fs.mkdir(SITE, { recursive: true });

for (const f of FILES) {
  try {
    await fs.copyFile(f, path.join(SITE, f));
  } catch (e) {
    console.warn("no s'ha pogut copiar", f, e.message);
  }
}

// Llista de fotos buida: l'aplicació fa servir les fotos triades a la tauleta.
await fs.writeFile(
  path.join(SITE, "photos.json"),
  JSON.stringify({ updated: new Date().toISOString(), photos: [] }, null, 1)
);

console.log("publicat:", FILES.join(", "));
