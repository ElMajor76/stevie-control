# Firmwares personnalisés Philips TAV3000 (`V56` et `V57`)

[English](custom-firmware.md)

Ce guide documente les firmwares personnalisés développés pour la platine Philips TAV3000 (« The Stevie »), les découvertes matérielles associées, et la manière de les reconstruire localement à partir de votre propre image officielle `V55` grâce à [`scripts/patch_firmware.py`](../scripts/patch_firmware.py).

> [!CAUTION]
> **Flasher un firmware personnalisé peut rendre votre platine définitivement inutilisable en cas d'interruption ou d'erreur.** Aucun binaire firmware propriétaire n'est inclus dans ce dépôt. Ne flashez qu'une platine que vous acceptez de risquer, et conservez l'image officielle `V55` pour pouvoir revenir en arrière. Ce projet est indépendant et n'est ni créé, ni approuvé, ni pris en charge par Philips ou TP Vision.

---

## 1. Découvertes matérielles et logicielles vérifiées

Les faits suivants ont été confirmés par analyse statique de `V55` (`0.0.55`) et essais en direct sur une TAV3000 réelle :

- **Absence de puce Wi-Fi** : le groupe de commandes `MAIN 5` (`0x1002eee8` / `0x1002efc4`) est un stub SDK inutilisé renvoyant l'IP factice codée en dur `"192.168.2.14"`.
- **Absence d'invites vocales** : la TAV3000 émet **uniquement des bips** (les fichiers `en_*.mp3`/`.wav` de `XRES` ne sont pas lus).
- **Puces BT secondaire et BT Out** : `BT: 0.0.55` et `BT OUT: 0.0.36` s'exécutent hors de `XCOD`. En lecture Bluetooth réelle, `(1, 8, 1)` renvoie `PAUSED/STOPPED` avec zéro notification `(1, 8, 33)`, et aucune métadonnée AVRCP (titre/artiste/album) ne remonte en BLE.
- **Sortie RCA et volume** : la sortie RCA passive 2 broches (aucun GPIO de détection) suit le volume général.
- **GPIO ampli et casque** :
  - `0x600` (SET) / `0x604` (CLR) bit 13 (`0x2000`) = `AMP_MUTE` / `AMP_UNMUTE` — registres GPIOA partagés comportant **53 sites d'écriture** dans `XCOD`.
  - `0x648` bit 8 (`0x100`) = détection du jack casque 3,5 mm (`1` = débranché, `0` = casque inséré).
  - `0x680` / `0x684` bit 9 (`0x200`) = `EARPHONE_UNMUTE` / `EARPHONE_MUTE` (distinct des enceintes intégrées).
- **Commande `(9, 3, 17)` occupée** : utilisée par l'application mobile officielle (`wake_up_vai_app_set`), elle a été écartée.
- **CRC `XRES` officiel** : l'entrée 1 de la table des régions (`0xbe66`) couvre les 1 476 blocs de données `XRES` **plus** le bloc #1476 (512 octets à zéro). Le ré-encodage de `XRES` est bit-exact et intégralement vérifié.

---

## 2. Firmware personnalisé `V56` — Réveil BLE depuis la veille

Le firmware officiel `V55` coupe les annonces BLE à l'entrée en veille, rendant la platine injoignable jusqu'à l'appui sur un bouton physique.

`V56` applique **3 patchs RV32IC minimaux** pour garder l'annonce BLE active en veille tout en laissant la platine en repos basse consommation jusqu'à réception d'une commande (plus version courte `"000055" → "000056"`) :

| Adresse | Stock (`V55`) | Patch (`V56`) | Effet |
|---|---|---|---|
| `0x1002c974` | `75 45` (`c.li a0, 29`) | `79 45` (`c.li a0, 30`) | Garde l'annonce BLE active à l'entrée de `func_idle` |
| `0x10030294` | `63 05 f7 00` (`beq a4, a5, skip`) | `13 00 00 00` (`nop`) | Ne saute plus la mise à jour d'annonce en veille |
| `0x1002f302` | `dd 67` (`c.lui a5, 0x17`) | `82 80` (`ret`) | La simple connexion BLE ne réveille pas la platine avant une commande |
| `0x100a7378` | `"000055\0"` | `"000056\0"` | Met à jour la version courte retournée par `(16, 1, 1)` |

**Empreintes de référence** (à partir du `V55` officiel SHA-256 `07ab1e43…f9b`) :
- Taille : `1 504 278` octets
- MD5 : `220264bf6505f4a5e10b90505e42bd53`
- SHA-256 : `79b848521a64b0246df590130de18d0bec7251a8c30b1728a33a433ede8c3d1a`

**Validation matérielle** : flashé via FOTA BLE, version `00.00.56` affichée, reste visible en veille, se réveille à la commande (ex. `POWER` / changement de source), et reste joignable après débranchement/rebranchement secteur.

---

## 3. Firmware personnalisé `V57` — Tout-en-un (`V56` + Audio Phono + Enceintes intégrées)

`V57` repart de `V56` et ajoute deux améliorations :

### 3.1 Alignement du niveau Phono / Vinyle et DRC (`XRES`)

Le `V55` d'origine atténue fortement l'entrée Phono par rapport au Bluetooth (pré-gain `-2,80 dB` contre `+2,00 dB`, et plafond post-DRC `-6,0 dB` contre `-1,5 dB` en Bluetooth) :

| Ressource `XRES` | Décalage | Stock (`V55`) | Patch (`V57`) | CRC-16 interne |
|---|---:|---|---|---|
| `eq_lp_phono_eq.eq` | `0x2e2a0` | pré-gain `0x005cba51` (`-2,80 dB`, `-280`) | pré-gain `0x00800000` (`0,00 dB`, `0` ; 17 biquads intacts) | `0x7d95 → 0xfc09` |
| `eq_dac_post_cj.drc` | `0x2e1a0` | plafond `-6,00 dB` | copié depuis `eq_dac_post_aux.drc` (`-3,00 dB`) | `0xf08a → 0x68ba` |
| `eq_dac_post_cj1.drc` | `0x2e220` | plafond `-6,00 dB` | copié depuis `eq_dac_post_aux.drc` (`-3,00 dB`) | `0xf08a → 0x68ba` |

> [!NOTE]
> À `0,00 dB` de pré-gain, le pic cumulé de la cascade EQ Phono 17 biquads atteint exactement `0,000 dBFS` (marge nulle au-dessus des filtres, protégée par le limiteur DRC à `-3,0 dB`).

### 3.2 Interrupteur non-collant des enceintes intégrées (`(5, 1, 2)`)

Comme `0x600`/`0x604` sont des registres GPIOA partagés comportant **53 sites d'écriture** (SPI, UART, LEDs, etc.), bloquer tous les `AMP_UNMUTE` pour obtenir un « OFF collant » présenterait un risque élevé de corruption matérielle indétectable statiquement.

`V57` adopte donc un interrupteur **minimal, non-collant, à la demande**, écrit **en place** dans le stub Wi-Fi mort `(5, 1, 2)` (`0x1002eeec..0x1002ef9f`, 134 octets RV32IC assemblés depuis [`scripts/spk_handler.s`](../scripts/spk_handler.s) + 23 `c.nop` = 180 octets) :

- **Zéro code cave, zéro variable BSS, table de dispatch intacte.**
- **Prologue stock (`0x1002eee8..0x1002eeeb`) et fin stock 13 octets (`0x1002efa0..0x1002efc3`, checksums BSD + externe) conservés à 100 %.**
- **Action dans `code_l` (`frame[7]`)** :
  - `0` → **STATUS** (aucune écriture GPIO).
  - `1` → **ON** (`AMP_UNMUTE` `0x604` bit 13, **uniquement** si `0x648` bit 8 indique aucun casque branché).
  - `2` → **OFF** (`AMP_MUTE` `0x600` bit 13 ; RCA et casque intacts).
- **Réponse standard de 13 octets `(5, 1, 0x52)`** avec champ de bits dans `data_l` (`frame[9]`) : `0x01` = jack 3,5 mm inséré, `0x02` = `ON` exécuté, `0x04` = `OFF` exécuté.
- **L'option « Les garder coupées » est gérée côté logiciel** : Stevie Control `1.0.6+` masque la section sur les firmwares `< 00.00.57` et renvoie `OFF` après un réveil ou un changement de source — zéro risque persistant dans le firmware.

La version courte à `0x100a7378` devient `"000057\0"` (`BT: 0.0.55` de la puce secondaire reste inchangé).

**Empreintes de référence** (à partir du `V55` officiel SHA-256 `07ab1e43…f9b`) :
- Taille : `1 504 278` octets
- MD5 : `df51fa2aa04df27143c25b3598b57e7d`
- SHA-256 : `8d01026f27ad89e31f95393bbe7d9263a52a00a85849f27ed0598b620dca743b`

**Validation matérielle** (confirmée sur une TAV3000 de test) :
- Version `FW (FOTA): 00.00.57` confirmée (`BT: 0.0.55` intact).
- `(5, 1, 2)` `status` → `0b000` ; `off` → `0b100` (coupure audible confirmée des enceintes intégrées) ; `on` → `0b010` (rétablissement audible confirmé).
- Casque jack 3,5 mm branché : `status` → `0b001` (`jack_inserted=True`) ; `on` → `0b001` (`on_applied=False`, réactivation bloquée par la garde matérielle).

---

## 4. Construire localement avec `scripts/patch_firmware.py`

Procurez-vous votre propre image officielle `V55` (`Philips_TAV3000_V55_20261123.bin`, SHA-256 `07ab1e43fc6c4be804295646e9c8757292267bf091ba49bcec7feb95b4dadf9b`). Le script vérifie son empreinte avant toute opération.

```bash
# 1. Vérifier la réversibilité bit-à-bit (0 patch -> identique à V55)
python3 scripts/patch_firmware.py --roundtrip-test --orig Philips_TAV3000_V55_20261123.bin

# 2. Construire V56 (réveil BLE depuis la veille)
python3 scripts/patch_firmware.py --build-v56 \
  --orig Philips_TAV3000_V55_20261123.bin \
  --out Philips_TAV3000_V56_custom.bin

# 3. Construire V57 (tout-en-un ; nécessite riscv64-linux-gnu-as, ou --use-prebuilt-handler)
python3 scripts/patch_firmware.py --build-v57 \
  --orig Philips_TAV3000_V55_20261123.bin \
  --out Philips_TAV3000_V57_custom.bin

# 4. Vérifier indépendamment tous les CRC et les limites strictes du diff
python3 scripts/patch_firmware.py --verify Philips_TAV3000_V57_custom.bin \
  --orig Philips_TAV3000_V55_20261123.bin
```

Pour flasher : ouvrez **Stevie Control** → **Platine** → **Mise à jour du firmware** → sélectionnez votre fichier `.bin`, puis patientez jusqu'au redémarrage sans couper l'alimentation ni le Bluetooth.

### Piloter les enceintes intégrées (`V57+`)

- **Interface graphique (Linux et Windows)** : onglet **Platine** → **Enceintes intégrées** (masqué automatiquement sur firmware officiel/ancien).
- **Ligne de commande** :

```bash
stevie-ctl speakers status   # lit l'état du jack 3,5 mm (code de retour 4 si firmware < 00.00.57)
stevie-ctl speakers off      # coupe les enceintes intégrées (RCA et casque continuent)
stevie-ctl speakers on       # rallume les enceintes intégrées (bloqué si casque branché)
```

### Revenir en arrière

Conservez votre fichier original `Philips_TAV3000_V55_20261123.bin` (ou `V56`). Le reflasher depuis **Stevie Control** restaure intégralement le firmware d'origine.
