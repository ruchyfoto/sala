# Sala

Pantalla multiusos per a l'habitació: carrusel de fotos, rellotge i Spotify.

- **Web**: https://ruchyfoto.github.io/sala/
- Fet per funcionar sempre encesa en una tauleta Android (probada en una Sony Xperia Tablet Z amb LineageOS 21).

## Què fa

- **Fotos**: carrusel a pantalla completa, amb un canvi suau cada 14 segons i ordre aleatori. Cada foto es veu sencera, amb la seva proporció, sense retallar ni deformar; l'espai que sobra es omple amb una còpia desenfocada de la mateixa foto.
- **Rellotge i data** en català, a baix a l'esquerra.
- **Atenuació nocturna** entre les 23:30 i les 07:30.
- **Pantalla encesa**: demana el *wake lock* del navegador i passa a pantalla completa al primer toc.
- **Spotify**: quan està connectat, la tauleta apareix a Spotify com un altaveu més (Spotify Connect) i la pantalla mostra què sona, amb controls.

## Com es fa servir

- Tocar la pantalla: mostra els controls (roda dentada a dalt a la dreta).
- Mantenir el dit premut un segon: obre els ajustos.
- Tocar a l'esquerra o a la dreta: foto anterior o següent.

## Fotos

Les fotos es trien **a la mateixa tauleta**, des dels ajustos, i es guarden dins del navegador (IndexedDB). No pugen a cap servidor i no són al repositori.

Per què no hi ha connexió automàtica amb Google Photos: des del 2025 l'API de Google Photos només permet llegir el contingut que ha creat la mateixa aplicació. Per llegir la fototeca d'un usuari només hi ha el *Picker API*, que obliga l'usuari a triar les fotos en una finestra de Google cada vegada. No existeix cap manera de sincronitzar automàticament les fotos destacades.

## Spotify

- Cal un **Client ID** d'una aplicació de Spotify (developer.spotify.com). És un identificador públic, no un secret; s'escriu a `config.js`.
- L'autenticació és *Authorization Code amb PKCE*: no fa servir cap secret i els testimonis es queden al navegador de la tauleta.
- La reproducció dins de la pàgina fa servir el *Web Playback SDK*, que necessita Spotify Premium i DRM (Widevine) al navegador. Si el dispositiu no ho suporta, la pantalla igualment mostra què sona i permet controlar-ho, però la música la reprodueix l'app de Spotify de la tauleta.
- El *redirect URI* registrat a Spotify ha de ser exactament `https://ruchyfoto.github.io/sala/`.

## Fitxers

- `index.html`: tota l'aplicació (HTML, CSS i JavaScript).
- `config.js`: configuració (Client ID de Spotify, nom del dispositiu, intervals).
- `scripts/build.mjs`: copia els fitxers a `_site` per publicar.
- `.github/workflows/pages.yml`: publica a GitHub Pages a cada push.

## Pantalla de la tauleta

Perquè no s'apagui mai: *Ajustos → Pantalla → Mantén la pantalla encesa* (o *Stay awake*) mentre està carregant, i deixa la pàgina oberta a pantalla completa.
