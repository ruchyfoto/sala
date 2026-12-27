// Construeix el lloc: copia els fitxers estàtics i, si hi ha credencials de
// Google a l'entorn, baixa les fotos destacades de Google Photos.
import fs from "node:fs/promises";
import path from "node:path";

const SITE = "_site";
const MAX_PHOTOS = Number(process.env.MAX_PHOTOS || 40);
const WIDTH = Number(process.env.PHOTO_WIDTH || 1920);

async function accessToken() {
  const body = new URLSearchParams({
    client_id: process.env.GOOGLE_CLIENT_ID,
    client_secret: process.env.GOOGLE_CLIENT_SECRET,
    refresh_token: process.env.GOOGLE_REFRESH_TOKEN,
    grant_type: "refresh_token"
  });
  const r = await fetch("https://oauth2.googleapis.com/token", {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body
  });
  if (!r.ok) throw new Error("token: " + r.status + " " + (await r.text()).slice(0, 300));
  return (await r.json()).access_token;
}

async function listFavourites(token) {
  const items = [];
  let pageToken;
  do {
    const r = await fetch("https://photoslibrary.googleapis.com/v1/mediaItems:search", {
      method: "POST",
      headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
      body: JSON.stringify({
        pageSize: 100,
        pageToken,
        filters: {
          includeArchivedItems: false,
          feature: "FAVORITES",
          mediaTypeFilter: { mediaTypes: ["PHOTO"] }
        }
      })
    });
    if (!r.ok) throw new Error("search: " + r.status + " " + (await r.text()).slice(0, 300));
    const j = await r.json();
    (j.mediaItems || []).forEach((m) => items.push(m));
    pageToken = j.nextPageToken;
  } while (pageToken && items.length < MAX_PHOTOS * 2);
  return items;
}

async function download(url, file) {
  const r = await fetch(url);
  if (!r.ok) throw new Error("download: " + r.status);
  const buf = Buffer.from(await r.arrayBuffer());
  await fs.writeFile(file, buf);
  return buf.length;
}

async function main() {
  await fs.rm(SITE, { recursive: true, force: true });
  await fs.mkdir(path.join(SITE, "photos"), { recursive: true });
  for (const f of ["index.html", "config.js"]) {
    await fs.copyFile(f, path.join(SITE, f));
  }

  const photos = [];
  const ready = process.env.GOOGLE_CLIENT_ID && process.env.GOOGLE_CLIENT_SECRET && process.env.GOOGLE_REFRESH_TOKEN;
  if (!ready) {
    console.log("Sense credencials de Google: es publica el lloc sense fotos automàtiques.");
  } else {
    try {
      const token = await accessToken();
      const items = await listFavourites(token);
      console.log("destacades trobades:", items.length);
      // les més noves primer, sense repetir
      const seen = new Set();
      for (const it of items) {
        if (photos.length >= MAX_PHOTOS) break;
        if (!it.id || seen.has(it.id)) continue;
        seen.add(it.id);
        const file = it.id + ".jpg";
        try {
          await download(it.baseUrl + "=w" + WIDTH, path.join(SITE, "photos", file));
          photos.push({
            id: it.id,
            file,
            w: it.mediaMetadata && it.mediaMetadata.width,
            h: it.mediaMetadata && it.mediaMetadata.height,
            date: (it.mediaMetadata && it.mediaMetadata.creationTime) || null,
            caption: it.description || ""
          });
        } catch (e) {
          console.warn("no s'ha pogut baixar", it.id, e.message);
        }
      }
    } catch (e) {
      console.error("Google Photos ha fallat:", e.message);
    }
  }

  await fs.writeFile(
    path.join(SITE, "photos.json"),
    JSON.stringify({ updated: new Date().toISOString(), count: photos.length, photos }, null, 1)
  );
  console.log("fotos publicades:", photos.length);
}

main().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
