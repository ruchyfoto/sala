/* Sala — configuració
   Aquest fitxer és l'únic que cal tocar per activar les connexions. */
window.SALA_CONFIG = {
  version: "1.0.4",

  spotify: {
    // Client ID de l'app de Spotify (públic, no és cap secret).
    clientId: "1062e1c4f6d74f0b80cecc0524d641f1",
    deviceName: "Sala",
    // Quan es connecta, la tauleta passa a ser el dispositiu de reproducció.
    autoTransfer: true,
    scopes: "streaming user-read-playback-state user-modify-playback-state user-read-currently-playing playlist-read-private playlist-read-collaborative"
  },

  photos: {
    // Marc de fotos de Google Photos: funció de Supabase que parla amb l'API Ambient.
    // La clau del dispositiu arriba a l'enllaç (#k=...) i es queda al navegador.
    ambientUrl: "https://fwpogtzmqawmgkqbpeot.supabase.co/functions/v1/sala",
    json: "photos.json",
    refreshMinutes: 30,

    // Carpeta del núvol: el servidor de fotos de casa (l'iMac, des del 29/12/2026).
    // Des del 30/12/2026 la llista i les fotos surten pel mateix port que la
    // resta del servidor (el 8443 de Tailscale va deixar de respondre).
    cloud: {
      url: "https://servidor.tailf5b9ef.ts.net",
      folder: "fotos-familia",
      refreshMinutes: 5
    }
  },

  display: {
    intervalSeconds: 14,
    nightDim: true
  }
};
