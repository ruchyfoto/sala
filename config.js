/* Sala — configuració
   Aquest fitxer és l'únic que cal tocar per activar les connexions. */
window.SALA_CONFIG = {
  version: "1.0.0",

  spotify: {
    // Client ID de l'app de Spotify (públic, no és cap secret).
    clientId: "",
    deviceName: "Sala",
    // Quan es connecta, la tauleta passa a ser el dispositiu de reproducció.
    autoTransfer: true,
    scopes: "streaming user-read-playback-state user-modify-playback-state user-read-currently-playing"
  },

  photos: {
    // Llista generada automàticament des de Google Photos (destacades).
    json: "photos.json",
    refreshMinutes: 30
  },

  display: {
    intervalSeconds: 14,
    nightDim: true
  }
};
