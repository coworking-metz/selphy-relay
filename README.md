# selphy-relay

Relais d'impression pour la page **Polaroids** du site (https://www.coworking-metz.fr/polaroids/).

Le bouton « Imprimer » de chaque case récupère le PDF du polaroïd dans la page, puis l'envoie à ce service
(`http://127.0.0.1:8631/print`), qui le passe à CUPS (`lp -d Canon_SELPHY_CP1300`). Un navigateur ne sait pas parler IPP à
l'imprimante et le serveur du site n'est pas sur le réseau local : il faut donc un petit relais sur un poste du réseau,
là où la file CUPS existe (voir la passation de l'imprimante : filtre `selphyjpeg` + PPD).

## Installation (poste Linux avec la file CUPS `Canon_SELPHY_CP1300`)
```
mkdir -p ~/.config/systemd/user
cp selphy-relay.service ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now selphy-relay
loginctl enable-linger $USER      # démarre sans session ouverte
curl -H "Origin: https://www.coworking-metz.fr" localhost:8631/status
```

## Interface web
`http://<adresse du relais>:8631/` affiche la file d'attente : imprimante joignable ou non, travaux envoyés par le relais
(nom, heure, état En attente / En cours / Terminé), rafraîchie toutes les 4 secondes. JSON : `/api/queue`.
Les noms des travaux sont mémorisés dans `jobs.json` (300 derniers, variable `SELPHY_HISTORY`).

## À savoir
- Écoute sur `127.0.0.1` seulement : le bouton fonctionne **sur le poste qui fait tourner le relais** (navigateur et relais sur la même machine).
  Pour imprimer depuis un autre poste, il faut un relais par poste, ou un relais sur le réseau servi en HTTPS (un navigateur interdit
  d'appeler un service `http://` du réseau depuis une page HTTPS, sauf `localhost`).
- Chrome demande **une fois** la permission « Accéder aux appareils du réseau local » pour le site : l'accepter.
- Sécurité : seules les requêtes venant des origines `https://www.coworking-metz.fr` et `https://dev.coworking-metz.fr` sont acceptées
  (variable `SELPHY_ALLOWED_ORIGINS`), PDF uniquement, 15 Mo max, un travail à la fois.
- Variables : `SELPHY_PRINTER` (défaut `Canon_SELPHY_CP1300`), `SELPHY_RELAY_PORT` (8631), `SELPHY_RELAY_HOST` (127.0.0.1).
- L'adresse du relais côté page se règle avec la constante PHP `COWO_SELPHY_RELAY` (défaut `http://127.0.0.1:8631`).
- La Selphy imprime un travail à la fois (~1 min par photo) ; elle doit être allumée et réveillée.
