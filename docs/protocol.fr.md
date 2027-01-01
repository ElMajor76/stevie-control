# Protocole de contrôle Bluetooth de la TAV3000

[English](protocol.md)

Notes d'interopérabilité pour la platine Philips TAV3000 « The Stevie », rédigées pour Stevie Control. Elles ne sont pas officielles : Philips et TP Vision ne les publient ni ne les approuvent.

Les faits ci-dessous proviennent de l'observation d'une platine (firmware `0.0.55`, puis firmwares personnalisés `0.0.56` et `0.0.57`) et de l'étude des échanges avec l'application mobile officielle. Ils sont décrits avec nos propres mots ; aucun code vendeur n'est inclus. Les éléments marqués *non vérifié* n'ont pas été confirmés sur une platine réelle.

Les nombres sont en décimal sauf lorsqu'ils commencent par `0x`. Une commande est notée `(main, sub, cmd)`.

## 1. Connexion

La platine se contrôle uniquement en Bluetooth Low Energy (GATT). Elle s'annonce sous le nom `The Stevie-LE` ou `Philips TAV3000-LE`.

| Rôle | UUID |
|------|------|
| Service | `80727376-7380-8365-8665-658568737983` |
| Caractéristique (écriture et notification) | `80727376-7380-8365-8665-667669658073` |
| Descripteur de notification (CCCD standard) | `00002902-0000-1000-8000-00805f9b34fb` |

1. Se connecter, découvrir les services et laisser le système négocier le MTU (517 observé, chaque réponse tient dans une seule notification).
2. Activer les notifications sur la caractéristique.
3. Envoyer la demande d'accès (section 3).
4. Lire les blocs d'état (section 4).

Le protocole de contrôle n'ajoute aucun chiffrement ni authentification propre.

## 2. Trames

Les commandes et notifications utilisent la même enveloppe :

| Décalage | Taille | Contenu |
|----------|--------|---------|
| 0 | 2 | `0x55 0xAA` |
| 2 | 2 | longueur de la charge utile *N*, little-endian |
| 4 | *N* | charge utile |
| 4+*N* | 1 | somme de contrôle : valeur rendant la somme des octets 2 à la fin nulle modulo 256 |

La charge utile commence par huit octets :

| Octet | Contenu |
|-------|---------|
| 0, 1, 2 | `main`, `sub`, `cmd` |
| 3, 4 | `code`, octet faible puis octet fort |
| 5, 6 | `data`, octet faible puis octet fort |
| 7 | somme BSD (rotation à droite sur 8 bits puis addition) des octets 0 à 6 |

Certaines commandes ajoutent des octets d'extension après l'octet 7. Seule la somme de contrôle de l'enveloppe les couvre.

Plages de `cmd` : `0x01`–`0x0F` lecture, `0x11`–`0x1F` écriture, `0x2x` notification spontanée, `0x5x` réponse à une lecture, `0x6x` réponse à une écriture. Quelques réponses utilisent `0x3x`.

Dans ce document, `n[i]` désigne l'octet *i* de la notification complète, enveloppe incluse : `code` commence à `n[7]` et `data` à `n[9]`.

## 3. Accès et association

| Action | Commande | Paramètres |
|--------|----------|------------|
| Demander l'accès | `(3, 3, 8)` | CRC32 d'un identifiant client stable, 32 bits little-endian |
| Demander confirmation | `(3, 3, 5)` | zéros |
| Annuler | `(3, 3, 21)` | code `4` |

La réponse `(3, 3, 88)` contient `2` dans `n[7]` lorsqu'il faut appuyer sur un bouton de la platine, et une autre valeur lorsque le client est déjà autorisé. La confirmation arrive sous forme `(3, 3, 37)` ou `(3, 3, 85)` avec `n[7] = 1`. Un client doit conserver le même identifiant afin d'être reconnu la fois suivante.

Sur la platine testée, les lectures et une écriture de volume étaient acceptées même avant confirmation.

## 4. Blocs d'état

| Bloc | Commande | Réponse | Taille observée |
|------|----------|---------|-----------------|
| A | `(16, 3, 2)` | `(16, 3, 82)` | 281 octets |
| B | `(16, 3, 3)` | `(16, 3, 83)` | 133 octets |
| C | `(16, 3, 4)` | `(16, 3, 84)` | 145 octets |

Chaque requête utilise `data = 4` et l'extension `00 00 FF FF FF FF`.

Décalages utiles dans la notification du bloc A :

| Décalage | Contenu |
|----------|---------|
| 18–19 | styles sonores disponibles |
| 20–23 | égaliseur 7 bandes, une valeur 4 bits par bande |
| 24–25 | style sonore actuel |
| 26–27 / 28–29 | volume maximum / volume actuel |
| 30–31 | sourdine (`1` muet, `2` actif) |
| 40–41 / 42–43 | graves / aigus |
| 94–97 | bits de fonctionnalités 0 à 31 |
| 100–103 | liste des sources et source actuelle, 16 bits faibles |
| 104–113 | bits de fonctionnalités 32 à 111 |
| 114–117 | liste des sources et source actuelle, 16 bits forts |
| 250–255 | état de l'émission Auracast |

Dans le bloc B, les octets 102–103 contiennent l'état LE Audio et les octets 122–123 l'état BT Out (`1` désactivé, `2` activé).

Bits de fonctionnalités actifs sur la platine testée :

| Bit | Fonction | Bit | Fonction |
|-----|----------|-----|----------|
| 0 | volume | 32 | Auracast |
| 1 | égaliseur | 38 | LE Audio |
| 2 | graves et aigus | 47 | données d'état supplémentaires |
| 13 | sélection de source | 60, 61 | émission Auracast publique et privée |
| 15 | données de configuration supplémentaires | 70 | Sonic |
| 17 | contrôle de lecture | 71 | BT Out |
| 28 | touches de télécommande | 82 | réinitialisation de l'égaliseur |
| 29 | réveil | 83 | graves et aigus verrouillés par certains styles |

La platine ne signale aucune horloge, minuterie de veille générale ni réglage d'affichage.

## 5. Son

| Action | Commande | Paramètres | Réponse / notification |
|--------|----------|------------|------------------------|
| Lire le volume | `(1, 2, 2)` | aucun | `(1, 2, 50)` / `(1, 2, 34)`, niveau dans `n[9]` |
| Régler le volume | `(1, 2, 18)` | `data` = 0–32 | `(1, 2, 98)` / `(1, 2, 34)` |
| Pas de volume | `(1, 2, 19)` | `code` : `1` monter, `2` baisser | `(1, 2, 99)` |
| Sourdine | `(1, 2, 20)` | `code` : `1` couper, `2` rétablir | `(1, 2, 100)` / `(1, 2, 36)` |
| Lire le style sonore | `(1, 1, 3)` | aucun | `(1, 1, 83)` / `(1, 1, 35)` |
| Régler le style sonore | `(1, 1, 19)` | `code` = style | `(1, 1, 99)` |
| Lire les 7 bandes | `(1, 1, 2)` | `code` : `1` bandes 1–4, `2` bandes 5–7 | `(1, 1, 82)` |
| Régler les 7 bandes | `(1, 1, 18)` | même `code`, valeurs 4 bits dans `data` | `(1, 1, 98)` |
| Réinitialiser l'égaliseur | `(1, 1, 20)` | `code` `0x80` | `(1, 1, 100)` |
| Lire graves / aigus | `(2, 1, 1)` / `(2, 1, 2)` | aucun | `(2, 1, 81)` / `(2, 1, 82)` |
| Régler graves / aigus | `(2, 1, 17)` / `(2, 1, 18)` | `data` = niveau | `(2, 1, 97)` / `(2, 1, 98)` |
| Styles verrouillant graves / aigus | `(2, 1, 4)` / `(2, 1, 5)` | aucun | `(2, 1, 84)` / `(2, 1, 85)` |
| Réinitialiser graves et aigus | `(2, 1, 19)` | `code` : `1` graves, `2` aigus | `(2, 1, 99)` |

Il n'existe pas de commande dédiée de lecture de la sourdine : son état provient du bloc A (décalages 30–31).

Styles sonores : `0x01` lumineux (*Bright*), `0x02` chaleureux (*Warm*), `0x04` équilibré (*Balanced*), `0x08` puissant (*Powerful*), `0x10` clair (*Clear*), `0x80` personnalisé (*Custom*). La TAV3000 utilise le type d'égaliseur `1`, envoyé dans les quatre bits de poids fort de l'octet fort du code (`0x10`).

Les niveaux de bandes, graves et aigus vont de `1` à `11` avec `6` au centre, correspondant à `−5` à `+5 dB`. Graves et aigus ne sont modifiables qu'avec les styles équilibré et personnalisé.

## 6. Source, lecture et LE Audio

| Action | Commande | Paramètres | Réponse / notification |
|--------|----------|------------|------------------------|
| Lire la source | `(7, 1, 2)` | aucun | `(7, 1, 82)` |
| Changer de source | `(7, 1, 18)` | source 32 bits little-endian sur `code` et `data` | ACK `(7, 1, 98)` (reçu, pas encore appliqué), état `(7, 1, 34)` / `(7, 1, 82)`, erreur `(7, 1, 66)` |
| Lire l'état de lecture | `(1, 8, 1)` | aucun | `(1, 8, 81)` / `(1, 8, 33)`, `code` `1` = lecture |
| Touche de lecture | `(1, 8, 17)` | `code` : `16` lecture/pause, `8` précédent, `4` suivant | `(1, 8, 97)` |
| Lire LE Audio | `(7, 3, 1)` | aucun | `(7, 3, 81)`, `code` : `1` off, `2` on |
| Régler LE Audio | `(7, 3, 17)` | `code` : `1` off, `2` on | ACK `(7, 3, 97)` (reçu, pas encore appliqué), état `(7, 3, 33)` / `(7, 3, 81)` |

Sources : Bluetooth `0x00000008`, Audio In `0x00000040`, Auracast `0x00018000`, phono `0x00048000`. La liste des sources disponibles utilise `0x10000` pour Auracast et `0x40000` pour phono, sans le bit `0x8000`.

## 7. Sonic

| Action | Commande | Paramètres |
|--------|----------|------------|
| Lire minuterie / lecture | `(7, 4, 3)` / `(7, 4, 5)` | `data` = ambiance |
| Lire le volume | `(7, 4, 4)` | `code` = ambiance |
| Régler la minuterie | `(7, 4, 19)` | `code` = minuterie, `data` = ambiance |
| Régler le volume | `(7, 4, 20)` | `code` = ambiance, `data` = niveau |
| Lancer ou arrêter | `(7, 4, 21)` | `code` : `1` stop, `2` lecture ; `data` = ambiance |

Ambiances : `1` relaxation (alpha), `2` concentration (bêta), `4` masquage (bruit rose). Codes de minuterie : `1`, `2`, `4` pour 5, 10, 15 minutes (relaxation et concentration) ; `16`, `64`, `256` pour 30 minutes, 1 heure, 1 h 30 (masquage).

## 8. Auracast

Émission :

| Action | Commande | Paramètres |
|--------|----------|------------|
| Lire l'état / le mot de passe | `(17, 3, 7)` / `(17, 3, 11)` | aucun |
| Régler la confidentialité | `(17, 3, 23)` | `code` : `1` public, `2` privé |
| Démarrer ou arrêter | `(17, 3, 24)` | octet fort de `code` : `1` démarrer, `2` arrêter (ACK `(17, 3, 104)`) |
| Définir le mot de passe | `(17, 3, 27)` | `code` `2`, `data` = longueur + 1, extension `00 00 longueur mot_de_passe` (4 à 16 octets UTF-8) |

La platine met plus de 3 secondes à démarrer l'émission et perd une commande d'arrêt reçue entre-temps. Le client doit vérifier l'état et renvoyer l'arrêt si besoin.

Réception :

| Action | Commande | Réponse / notification |
|--------|----------|------------------------|
| Diffusion actuelle | `(17, 3, 1)` | `(17, 3, 81)` / `(17, 3, 33)`, `code` `4` = actif |
| Liste des diffusions | `(17, 3, 2)` | `(17, 3, 82)` / `(17, 3, 34)` |
| Infos programme | `(17, 3, 5)` | `(17, 3, 85)` / `(17, 3, 37)` |
| Recherche | `(17, 3, 20)` | `(17, 3, 100)` / `(17, 3, 36)` : `1` erreur, `2` recherche, `4` rien trouvé, `8` trouvé |
| Rejoindre | `(17, 3, 19)` | `(17, 3, 99)` / `(17, 3, 35)` : `1` mauvais mot de passe, `2` non sélectionné, `4` rejoint, `8` mot de passe requis |

L'extension de la commande *Rejoindre* est `00 00`, l'index de la diffusion, la longueur du nom puis le nom, suivis de la longueur du mot de passe puis du mot de passe le cas échéant.

## 9. Sortie Bluetooth (BT Out)

| Action | Commande | Paramètres |
|--------|----------|------------|
| Lire l'état | `(1, 12, 1)` | aucun |
| Lister les appareils appairés | `(1, 12, 2)` | `data` `6` |
| Rechercher des appareils | `(1, 12, 3)` | `data` `6` |
| Lire l'état de connexion | `(1, 12, 4)` | aucun |
| Activer ou désactiver | `(1, 12, 17)` | `code` : `1` off, `2` on |
| Connecter / déconnecter / oublier | `(1, 12, 20)` / `(1, 12, 21)` / `(1, 12, 22)` | `data` `6`, extension `00 00` puis les 6 octets d'adresse (*déconnecter et oublier non vérifiés*) |

## 10. Touches de télécommande

`(9, 2, 17)` avec `1` dans l'octet faible de `code`, la touche dans l'octet fort de `code`, `1` (appui court) ou `2` (appui long) dans l'octet faible de `data`, et la durée dans l'octet fort de `data` (`0` pour un appui court, au moins `2` pour un appui long). Réponse : `(9, 2, 97)`.

| Touche | Code | Touche | Code |
|--------|------|--------|------|
| Power | 10 | Mute | 38 |
| Bluetooth | 18 | Volume + | 39 |
| Auracast | 20 | Volume − | 40 |
| Audio In | 22 | Play/Pause | 87 |
| Phono | 29 | Next | 88 |
| BT Out | 37 | Previous | 89 |
| | | Sound style | 128 |

## 11. Firmware

La lecture des versions ne modifie rien : `(16, 1, 1)` avec `code = 16` et `data = 6` renvoie les versions détaillées sous forme de texte à partir de `n[14]` ; avec `code = 1`, elle renvoie la version courte (six chiffres sans points).

**Un transfert échoué peut rendre la platine définitivement inutilisable.** L'application officielle Philips reste le choix le plus sûr. N'envoyez jamais ces commandes depuis un test automatisé.

Le transfert utilise `(16, 1, 4)` pour la taille de bloc, `(16, 1, 6)` / `(16, 1, 22)` pour la position de reprise, `(16, 1, 9)` / `(16, 1, 25)` pour la version transférée, `(16, 2, 17)` pour démarrer, `(16, 2, 18)` pour chaque bloc avec son CRC32, et la notification `(16, 2, 35)` en fin de transfert (`code = 1` = succès, suivi d'un redémarrage).

Sur le firmware `0.0.55`, `(16, 1, 22)` ignore le décalage envoyé et remet la position de reprise à `0`.

Dans l'image examinée, les octets 4–7 contiennent le CRC32 des octets 8 à la fin et les octets 8–11 la taille du fichier, tous deux en little-endian.

## 12. Extensions du firmware personnalisé (`≥ 00.00.57`)

Le firmware personnalisé construit avec `scripts/patch_firmware.py` (voir [custom-firmware.fr.md](custom-firmware.fr.md)) réutilise le stub Wi-Fi inutilisé `(5, 1, 2)` pour piloter directement l'ampli des enceintes intégrées, sans modifier les commandes de l'application officielle.

| Action | Commande | `code_l` (`n[7]`) | Réponse |
|--------|----------|-------------------|---------|
| Lire l'état (lecture seule) | `(5, 1, 2)` | `0` | `(5, 1, 0x52)` |
| Activer les enceintes intégrées (gardé par le jack 3,5 mm) | `(5, 1, 2)` | `1` | `(5, 1, 0x52)` |
| Couper les enceintes intégrées (RCA et casque intacts) | `(5, 1, 2)` | `2` | `(5, 1, 0x52)` |

La réponse utilise la trame standard de 13 octets (`n[2] = 8`), renvoie l'écho de `code_l` dans `n[7]`, et place un champ de bits dans `data_l` (`n[9]`) :

| Bit | Signification |
|-----|---------------|
| `0x01` (bit 0) | Casque jack 3,5 mm inséré (enceintes intégrées forcées coupées par sécurité) |
| `0x02` (bit 1) | `ON` exécuté (toujours `0` si un casque est branché) |
| `0x04` (bit 2) | `OFF` exécuté |

La coupure est **non-collante** : sortir de veille ou changer de source peut rallumer les enceintes intégrées dans le firmware. Les clients comme Stevie Control proposent une option *Les garder coupées* qui renvoie `OFF` après ces événements.

### Observations réelles en lecture Bluetooth

- Testé sur une TAV3000 réelle (firmware `0.0.57`) pendant qu'une musique jouait en Bluetooth : `(1, 8, 1)` a répondu `(1, 8, 81)` avec `PAUSED/STOPPED` et zéro notification spontanée `(1, 8, 33)` en 6 secondes. Le MCU principal **ne remonte pas** l'état Lecture/Pause réel d'un téléphone en A2DP/AVRCP (bien que les appuis `(1, 8, 17)` fonctionnent en passthrough).
- Aucune commande de métadonnées AVRCP (titre, artiste, album) n'existe dans la table du firmware, et la puce Bluetooth secondaire ne transmet pas ces informations via BLE.
