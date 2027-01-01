# Architecture et fonctionnement du firmware Philips TAV3000 (« The Stevie »)

[English](firmware.md)

Documentation technique non officielle du firmware `Philips_TAV3000_V55_20261123.bin` (version `0.0.55`), établie par analyse statique complète de l'image binaire, croisée avec les captures live et les notes du [protocole BLE](protocol.fr.md). Pour les firmwares personnalisés `V56` et `V57` validés sur matériel réel, voir [custom-firmware.fr.md](custom-firmware.fr.md).

> [!IMPORTANT]
> Ce document est indépendant et n'est ni publié, ni approuvé, ni pris en charge par Philips ou TP Vision. Il décrit le fonctionnement observé dans nos propres mots, sans code source vendeur ni extrait binaire brut.

Les faits vérifiés directement sur le binaire ou en live sont distingués explicitement des **hypothèses** et des **points inconnus / hors portée**.

---

## 1. Vue d'ensemble matérielle et architecture multi-puces

### 1.1 Fiche d'identité de l'image analysée

| Propriété | Valeur vérifiée |
|---|---|
| Fichier | `Philips_TAV3000_V55_20261123.bin` |
| Taille | `1 504 278` octets (`0x16f416`) |
| SHA-256 | `07ab1e43fc6c4be804295646e9c8757292267bf091ba49bcec7feb95b4dadf9b` |
| MD5 | `790870a6bf8abe8181daf8fbdc47650c` |
| CRC32 enveloppe (`[0x08:]`) | `0x37bcba67` (IEEE, little-endian à `0x04`) |
| Horodatage enveloppe (`0x0c`) | `1795413295` (`2026-11-23 05:54:55 UTC`) |
| Identifiant SoC (`chipid`) | `QUEN\x01\x00\x00\x00` — **Bluetrum (`zklx`) série BT895x** |
| Architectures embarquées | **RISC-V RV32IC** (avec extensions Bluetrum) + **DSP Xtensa HiFi 4** |

> [!NOTE]
> **Divergence de métadonnées FOTA** : l'API HTTP officielle (`prod.tpvdevices.com/register`) enregistre tous les appareils `BT_SPEAKER` avec `chipsetvendor = "RSR"` et `chipsetsolution = "JL7012C6"` (identifiant JieLi hérité côté application mobile / serveur). Le binaire effectivement livré et exécuté par la TAV3000 est bien un firmware **Bluetrum (`zklx`) BT895x (`QUEN`)**.

### 1.2 Architecture multi-puces et versions

```mermaid
flowchart LR
    APP["Client BLE (app mobile / Stevie Control)"] <-->|"GATT 0x55 0xAA (MTU 517, 1 client)"| BT["SoC principal Bluetrum BT895x (QUEN)<br/>RV32IC + XIP 0x10000000<br/>BT: 0.0.55 (codé en dur)"]
    BT <-->|"IPC mémoire<br/>IRAM 0x40000000 / SRAM 0x41000000"| DSP["DSP Xtensa HiFi 4<br/>Overlays: std / lc3d / lc3e<br/>EQ, MBDRC, Sonic abp, LC3 V1.1"]
    BT <-->|"UART1 (trames 0x99)<br/>statuts, scan, OTA 14/15, version 17"| BTOUT["Sous-système BT Out<br/>BT OUT: 0.0.36 (dynamique)"]
    BT <-->|"SPI1 (rgb_spi1_init) / evt UART 1941"| MCU["MCU auxiliaire / LEDs RGB<br/>MCU: 26.11.20 (codé en dur)<br/>réf. 7rgbmcu.bin"]
```

| Composant | Version retournée par `(16, 1, 1)` | Origine dans `xcod_plain.bin` | Rôle vérifié / observé |
|---|---|---|---|
| **BT** (SoC principal) | `0.0.55` (version courte `"000055"`) | Chaîne **codée en dur** (`0x100a73c0` / `0x100a7378`) | Contrôle système, BLE GATT, pile BT/LE Audio, Auracast, FOTA, routage audio |
| **BT OUT** | `0.0.36` | **Dynamique** (formatée à `0x15574` depuis `sys_cb.soft_bt_out_ver` reçue via UART1 cmd `17`) | Émission Bluetooth classique (A2DP TX) vers enceinte/casque externe |
| **MCU** | `26.11.20` | Chaîne **codée en dur** (`0x100a73b0`) | Référencé comme `7rgbmcu.bin` dans la section `INFO` (`0x16e53b`) ; interaction exacte (LEDs/boutons/moteur/veille) **non entièrement tracée** |
| **DSP HiFi 4** | *(non exposé en BLE)* | 3 overlays dans `XRES` (`LC3_CODEC V1.1`) | EQ/MBDRC stéréo, volume DAP, synthèse **Sonic** (alpha/bêta/bruit rose), encodage/décodage **LC3** |

*Chaînes système codées en dur dans `xcod_plain.bin`* : nom modèle `(16, 1, 3)` = **`"TAFA5"`**, numéro de série `(16, 1, 5)` = **`0x004a3201`**, date descripteur USB UTF-16LE résiduel du SDK Bluetrum = **`"20220701093623"`**. Aucune chaîne `__DATE__`/`__TIME__` propre à l'application TP Vision n'est présente.

### 1.3 Identités Bluetooth / BLE

Toutes les identités suivantes figurent dans la section `INFO` (`0x16e516`–`0x16e815`) ou dans `.rodata` de `xcod_plain.bin` :

| Identité | Emplacement | Rôle |
|---|---|---|
| `The Stevie` | `INFO` (`0x16e56f`) | Nom Bluetooth classique / produit |
| `The Stevie-LE` | `INFO` (`0x16e5b8`) | Nom d'annonce BLE observé en live, marqueur modèle FOTA |
| `The Stevie-TX` | `INFO` (`0x16e5d8`) | Identité BLE associée à l'émetteur TX (rôle exact non observé en live) |
| `The Stevie Broadcast` | `xcod` (`0x0a856c`) | Nom de diffusion Auracast TX |
| `BT-Photo` | `INFO` (`0x16e597`) | Résidu SDK (`take_photo.mp3` est un stub de `0` o) |
| `LEA-TEST` | `INFO` (`0x16e5fd`) | Identité résiduelle / de test LE Audio |
| `Philips TAV3000-LE` | `protocol.md` | Nom alternatif accepté par Stevie Control |

*(Des chaînes résiduelles SDK comme `"BT895X-LE_AUD"` et `"bluetrum earbuds"` subsistent également dans `.rodata`.)*

---

## 2. Anatomie complète du fichier firmware

Les **`1 504 278` octets** (`0x000000`–`0x16f415`) sont **100 % contigus**, sans aucun octet orphelin.

### 2.1 Carte globale du conteneur

| Plage fichier | Taille | Région | Format / Protection / Vérification |
|---|---:|---|---|
| `0x000000`–`0x000015` | `22` o | Enveloppe externe `zklx` | CRC32 IEEE `0x37bcba67` sur `fw[0x08:]`, taille `0x16f416`, timestamp `2026-11-23 05:54:55 UTC`, ASCII `"000048"` |
| `0x000016`–`0x000215` | `512` o | En-tête `FOT\x00` (#1) | Tags TLV `'INFO'\|0x80`, `'DEV\0'\|0x80`, `'DATA'\|0x80` (copie identique à #2) |
| `0x000216`–`0x000e15` | `3 072` o | En-tête `XCOD` (`'XCOD'\|0x80`) | `hsz=0xc00`, `dsz=0xb3e00`, `wtw=0x0010`, CRC16 entête `0x4be2`, table de `1 439` CRC16 par bloc |
| `0x000e16`–`0x0b4c15` | `736 768` o | Données `XCOD` (`1 439 × 512` o) | LFSR couche 1 (`0xc3ebd2e3 ^ blk_crc`) + XOR périodique 512 o couche 2 (`seed=0x79d5c85d`) ; CRC16 global `0x400b` |
| `0x0b4c16`–`0x0b5815` | `3 072` o | En-tête `XRES` (`'XRES'\|0x80`) | `hsz=0xc00`, `dsz=0xb8800`, `wtw=0x0010`, CRC16 entête `0x9a4c`, table de `1 476+1` CRC16 par bloc |
| `0x0b5816`–`0x16e015` | `755 712` o | Données `XRES` (`1 476 × 512` o) | LFSR (`0x00000000 ^ blk_crc`) ; `1 476/1 476` blocs CRC16 valides |
| `0x16e016`–`0x16e215` | `512` o | Bloc `XRES` #1476 (padding) | `512 × 0x00` chiffrés avec `LFSR(0x000077ae)` → CRC16 global **`0xbe66`** exact |
| `0x16e216`–`0x16e415` | `512` o | En-tête `FOT\x00` (#2) | Copie bit-à-bit identique à #1 |
| `0x16e416`–`0x16e455` | `64` o | En-tête de boot | Chiffré `LFSR(0x474d564c)` ; `hmagic=5a0100a5`, `QUEN\x01\0\0\0`, `bootload=bootentry=0x10800`, `bootoff=0x400`, `bootsz=0xc00`, `bootcrc=0xe130`, CRC16 `0x7d6b` |
| `0x16e456`–`0x16e495` | `64` o | Table des régions | Chiffrée `LFSR(0x50504158 ^ 0x7b307b30)` ; CRC16 `0x7b30` |
| `0x16e496`–`0x16e4d5` | `64` o | Bloc méta / résumé | Contient `rt_crc16=0x7b30`, `0x0169d0cb`, `0x0079e037`, `6` |
| `0x16e4d6`–`0x16e515` | `64` o | Section `DOWN` (`0xc4cfd7ce`) | Somme mod 256 `== 0` ; paramètre taille flash `0x0040` → `(0x40 << 15) - 0x2000 = 0x1fe000` (flash **2 MiB**) |
| `0x16e516`–`0x16e815` | `768` o | Section `INFO` | Somme mod 256 `== 0` ; `7rgbmcu.bin`, 5 noms BLE et paramètres produit/RF |
| `0x16e816`–`0x16f415` | `3 072` o | `boot-code.bin` (`6 × 512` o) | Chiffré `LFSR((0x474d564c ^ 0xe130e130) ^ (i + 1))` ; CRC16 `0xe130` exact ; `1 628` o RV32IC + zéros |

### 2.2 Carte flash et table des régions

La table des régions décodée (`0x16e456`) décrit une disposition flash contiguë :

| Index | Offset flash | Taille | CRC16 global | Flags (`+14`/`+15`) | Cohérence |
|---:|---|---:|---|---|---|
| 0 (`XCOD`) | `0x002000` | `0x0b3e00` (`736 768` o) | `0x400b` | `0x00` / `0x01` | `0x002000 + 0x0c00 + 0x0b3e00 = 0x0b6a00` |
| 1 (`XRES`) | `0x0b6a00` | `0x0b8800` (`755 712` o) | `0xbe66` | `0x01` / `0x01` | Couvre les `1 476` blocs + bloc #1476 (`0x00 × 512`) |

### 2.3 Algorithmes de contrôle et de brouillage Bluetrum

1. **CRC16** (logiciel et accélérateur matériel `0x340`/`0x344`) : **CRC-16/CCITT-FALSE** (`poly = 0x1021`, `init = 0xffff`, sans réflexion ni xorout).
   - Chaque entrée `i` des tables d'en-tête `XCOD` et `XRES` (`header + 0x10 + 2i`) vaut :
     $$\text{CRC16}(\text{bloc}_i,\ \text{init} = i + 1)$$
   - Vérification exhaustive : **`0 / 1 439` erreur** sur `XCOD`, **`0 / 1 476` erreur** sur `XRES`.
2. **LFSR 32 bits Fibonacci à décalage droit** : polynôme $x^{32} + x^{30} + x^{26} + x^{25} + 1$ (masque `0xc5`). Avant d'émettre les octets, l'octet de poids fort (`bits 24..31`) subit la pré-transformation linéaire sur `b0 = seed & 0xff` avec les masques `[0x00, 0x01, 0x03, 0x06, 0x0c, 0x18, 0x31, 0x62]`.
3. **Dérivation de la clé `XCOD` (`codekey`)** :
   - Le bootloader applique : `key = ((bootcrc << 16) | bootcrc) ^ (codekey ^ MAGICKEY_XAPP)` avec `MAGICKEY_XAPP = 0x50504158` et `bootcrc = 0xe130`.
   - Avec la clé observée `0xc3ebd2e3`, on obtient exactement `codekey = 0x728b728b` (**clé 16 bits symétrique `0x728b`**).
4. **Deuxième couche `XCOD` (décodage complet)** :
   - Après la couche LFSR par bloc, `xcod_stage1.bin` présentait encore une entropie de `7.9904` (avec des creux périodiques à `7.5665`).
   - Il s'agit d'un **XOR périodique de 512 octets** généré par le même LFSR avec la graine **`0x79d5c85d`** (`0 / 4 096` bits d'erreur).
   - Propriété remarquable : **`CRC16(ks512, init = 0) == 0x0000`**, ce qui laisse **strictement invariants** tous les CRC16 de blocs ainsi que le CRC16 global `0x400b`.
   - Une fois cette 2e couche retirée, l'entropie tombe à **`6.8317`**, les zones de zéros apparaissent clairement et le binaire se désassemble intégralement en code **RV32IC en clair**.

*(Hypothèse : `0x79d5c85d` est une constante de blanchiment/pré-chiffrement choisie pour préserver les CRC16, ou une clé gérée de manière transparente par la ROM `0x8402c` / le contrôleur XIP.)*

---

## 3. Séquence de démarrage et architecture de l'application (`RV32IC`)

### 3.1 Bootloader `boot-code.bin` (`0x10800`–`0x10e5c`)

Le bootloader (`1 628` o de code utile, suivi de `1 444` o de zéros) suit la séquence suivante :

1. **Initialisation bas niveau** (`0x10e40` → `0x10a48`) : horloges, IO, enregistrement du callback UART TX (`0x10804` via ROM `0x8401c`), init SPI/flash (`0x800b8`).
2. **Table des régions et section `DOWN`** : lit `bootcrc` à `base+0x80`, déchiffre et vérifie `region_table` (`0x120a0`), lit `DOWN` (`0x12060`), contrôle le magic `0xced7cfc4` et la somme mod 256 `== 0`, ajuste les offsets selon la taille flash (`2 MiB`).
3. **Validation `XCOD` et `XRES`** : vérifie les en-têtes (`0xc4cfc3d8` / `0xd3c5d2d8`, `wtw = 0x10`, CRC16), récupère `codekey` via la ROM `0x800a0`, calcule `xcod_key` (`0x12108`), puis **ne contrôle à chaque démarrage que le dernier bloc de 512 octets** de `XCOD` et de `XRES` via le CRC16 matériel (`0x340`/`0x344`).
4. **Activation OTP & XIP** : lit 32 o d'OTP/eFuse (`0x5f4`–`0x5fc`), verrouille le contrôleur OTP (`0x5f4 |= 0x0c`), transmet la table de contexte (`0x120f0`) à la ROM `0x8402c`, active le mapping XIP **`0x3b8 |= 0x10000`**, efface les registres de clé `0x880`/`0x884`, et saute vers **`0x10000000`**.

### 3.2 Cartographie mémoire de `xcod_plain.bin` (`736 768` o, XIP `0x10000000`)

| Plage offset | Plage VMA | Taille | Rôle vérifié |
|---|---|---:|---|
| `0x000000`–`0x00004d` | `0x10000000`–`0x1000004d` | `78` o | `_start` : configure `tp=0x84800`, `sp=0x10c00`, `memset(0x10800, 0x23, 0x400)`, saute vers `0x1004a356` |
| `0x000200`–`0x0014ff` | `0x10000200`–`0x100014ff` | `4 864` o | Copié en RAM **`0x00016d00`** (vecteurs `0x16da0`, callback GATT `0x17c90`, sous-tables BLE `MAIN 2/5/17`) |
| `0x001500`–`0x002eff` | `0x10001500`–`0x10002eff` | `6 656` o | Copié en SRAM rapide **`0x000e0000`** (routines audio/DSP temps réel dont **Sonic `abp`** à `0xe07f4`/`0xe0f70`) |
| `0x002f00`–`0x00caff` | `0x10002f00`–`0x1000caff` | `39 936` o | Copié en RAM **`0x00026000`** (tampon TX BLE `0x26820`, `p_env=0x26a20`, inclut `7 786` o de zéros `0x3a06..0x586f`) |
| `0x005870`–`0x0a342d` | `0x10005870`–`0x100a342d` | `646 078` o | Code principal XIP RV32IC (pile BT/LEA, TP Vision, FOTA, pilotes, BSP) |
| `0x0a3430`–`0x0b0639` | `0x100a3430`–`0x100b0639` | `53 770` o | `.rodata` (chaînes, UUIDs `0x0a5040`, table dispatch `0x100a4af0`, 74 noms de features `0x100a75ac`, tables EQ `0x100a99d4`/`0x100a99fc`) |
| `0x0b063a`–`0x0b3dff` | `0x100b063a`–`0x100b3dff` | `14 278` o | Padding final à zéro |

Autres régions RAM/ROM notables : **BSS 1** `0x15000` (`0x1be0` o, contient `xcfg_cb` à `0x15210`, `func_cb` à `0x16988`, `sys_cb` à `0x169d4`), **BSS 2** `0x40000` (`0x5d94` o), table de sauts **ROM** pointée par `tp = 0x84800`, ressources **`XRES`** mappées en `0x11000000+`, mémoires **HiFi 4** en `0x40000000` (IRAM), `0x40020000` (DRAM) et `0x41000000` (SRAM).

### 3.3 Dispatcher BLE (`0x1002f14c`) et constat de sécurité

> [!WARNING]
> **Absence de validation en réception** : ni le callback GATT (`0x1003025a`), ni le récepteur (`0x1002f296`), ni le dispatcher (`0x1002f14c`) ne vérifient l'en-tête `0x55 0xAA`, la longueur de trame, le checksum BSD ou le checksum d'enveloppe en réception (les chaînes d'erreur `0x100a4b40..0x100a4bbc` n'ont aucune référence dans le code). De plus, le dispatcher **n'applique aucun contrôle d'autorisation d'appairage `(3, 3, *)`** avant d'exécuter un handler — ce qui explique pourquoi des lectures et écritures sont acceptées même avant l'appui sur Play/Pause.

En revanche, les trames émises (`TX`) calculent systématiquement le checksum BSD (`0x1003964c`) et le checksum d'enveloppe (`0x100395ea`), puis sont transmises avec réessai sur erreur `0x57` (50 ms).

### 3.4 Communication inter-puces et NVRAM

- **`BT OUT` sur UART1** (`uart1_io_init`, `0x100298da`) : protocole binaire à en-tête **`0x99`** suivi d'une catégorie :
  - Cat. `1` : événements/statuts (`14` = OTA en cours, `15` = OTA OK, `17` = mise à jour dynamique de `sys_cb.soft_bt_out_ver`).
  - Cat. `2` : appareil scanné / appairé (`addr` + `name`).
  - Cat. `3` : appareil connecté (ajouté à la liste des appairés).
  - Commandes sortantes identifiées : `EMIT_BT_OUT_ON`, `EMIT_BT_OUT_OFF`, `EMIT_OPEN_SCAN`, `EMIT_CLOSE_SCAN`, `EMIT_AUTO_CONN`, `EMIT_OPEN_EAR`, `EMIT_CLOSE_EAR`.
- **LEDs RGB / MCU** : pilotage SPI1 direct (`rgb_spi1_init`, `0x10041a52`, diviseur `25`) et événement interne `EVT_RGB_MCU_UART_BLOCK_SEND` (`1941`). La fonction `rgb_fw_update_data_set` n'a **aucune xref** (non câblée).
- **NVRAM (`cm_*`)** : gestionnaire flash Bluetrum (`0x10049744`) stockant notamment jusqu'à **20 UUID clients BLE** (`addr 1025`, 80 o), les métadonnées de reprise FOTA (`addr 227/233/237`), `bass_tre_table`, `custom_eq` et `compatible_switch`.
- **Robustesse** : watchdog rafraîchi via le registre `0x68` (`0x0a000110`), journalisation des causes de reset (`UART DET`, `WKO10S`, `WKUP`, `VUSB`, `WDT`, `SW`).

---

## 4. Architecture DSP Xtensa HiFi 4

Les 6 images actives `hifi4_iram*.bin` / `hifi4_sram*.bin` totalisent **`561 696` o** (**74,9 %** de la charge utile `XRES`). Elles sont **en clair** (ni chiffrées ni compressées). Les 3 entrées `hifi4_dram*.bin` font `0` octet (inactives).

### 4.1 Les 3 overlays chargés par `bsp_hifi4_init` (`0x10049d66`)

| Mode `bsp_hifi4_init` | Fichiers | Taille SRAM | Point d'entrée SRAM (`IRAM[0x294]`) | `.bss` (`IRAM[0x540]`) | Rôle |
|---|---|---|---|---|---|
| Standard (défaut) | `hifi4_iram.bin` + `hifi4_sram.bin` | `116 736` o | `0x41005540` | `0x410251c0` | Sources locales (Bluetooth, Phono, Audio In) + effets voix SDK résiduels |
| `1` ou `3` (**LC3 Dec**) | `hifi4_iram_lc3d.bin` + `hifi4_sram_lc3d.bin` | `264 576` o | `0x41010a40` | `0x410492b0` | Décodeur **Cadence `xa_lc3`** (`LC3_CODEC V1.1`) — Auracast RX / LE Audio RX |
| `2` (**LC3 Enc**) | `hifi4_iram_lc3e.bin` + `hifi4_sram_lc3e.bin` | `175 680` o | `0x41009870` | `0x410337a0` | Encodeur **Cadence `xa_lc3`** (`LC3_CODEC V1.1`, `VERIFY_DEVICEID`) — Auracast TX / LE Audio TX |

- Les 3 fichiers `hifi4_iram*.bin` (`1 568` o, liés à **`0x40000000`**) contiennent la table de vecteurs Xtensa standard (`WindowOverflow/Underflow 4/8/12`, interruptions niveaux 2/3, exceptions noyau/utilisateur) et ne diffèrent que sur **5 pointeurs 32 bits** vers la SRAM (`0x41000000`).
- **Partage de code** : environ **77 Ko** de tronc commun aux 3 overlays (`std` + `lc3d` + `lc3e`), plus ~**31–32 Ko** communs aux deux overlays LC3. L'écart exact `lc3d - lc3e = 0x15b40` (`88 896` o) provient de `+28,6 Ko` de tables et `+59,8 Ko` de code propres au décodeur (compatible avec PLC / IMDCT / synthèse).
- *Hypothèse mémoire* : les pointeurs `.bss` culminant à `0x41075ee0` suggèrent une SRAM DSP de `512 Ko`.

### 4.2 Fonctions DSP identifiées

- **Tronc commun (3 overlays)** : `music_eq_drc_init`, `music_bass_treble_init`, **`msc_stereo_mbdrc_eq_set_param`** (filtrage 3 bandes **LP/BP/HP**), `eq_param_set_by_calcula` (calcul dynamique des biquads), volume numérique `dap->vol_l` / `dap->vol_r`, **`alpha_beta_pink_generation` (= générateur Sonic)**, ainsi que des modules vocaux résiduels (`mic_eq_drc_init`, `howling_control`, `MIC AGC` compatible mode `2,5 ms`).
- **Overlay standard uniquement** : ajoute `mic_bass_treble_init`, `echo_v2`, `vcc` (pitch/formant) et une table sinus Q15 quart d'onde (`std:0x1c330`).
- **Absences notables dans le DSP** : aucune chaîne `SBC`, `AAC`, `MP3`, `Opus`, `ANC`, `AEC`, `V3D`, `spatial` ou `binaural` dans les 6 images HiFi 4.

---

## 5. Chaîne audio, profils EQ/DRC et ressources `XRES`

### 5.1 Inventaire global des 180 entrées `ENTR` (`XRES`)

`xres.bin` (`755 712` o) contient une table `ENTR` (`\xc5\xce\xd4\xd2`) de **`180` entrées** (`0x0000`–`0x169f`), suivie de **`749 792` o** de données contiguës sans trou (`0x16a0`–`0xb877f`, **75 payloads uniques** par SHA-256) et `128` o de bourrage final.

| Catégorie | Total | Actives | Stubs (`0` o) | Taille active | Part |
|---|---:|---:|---:|---:|---:|
| DSP HiFi 4 (`hifi4_*`) | 9 | 6 | 3 | `561 696` o | 74,91 % |
| Invites vocales EN (`en_*`) | 38 | 24 | 14 | `160 960` o | 21,47 % |
| Invites génériques (`max_vol.wav`, etc.) | 9 | 1 | 8 | `12 864` o | 1,72 % |
| EQ audio (`eq_*.eq`) | 36 | 26 | 10 | `7 136` o | 0,95 % |
| DRC audio (`eq_*.drc`) | 22 | 22 | 0 | `2 816` o | 0,38 % |
| ANC (`anc_*`, résidus SDK) | 32 | 29 | 3 | `2 784` o | 0,37 % |
| Config/algos (`res2.bin`, etc.) | 3 | 1 | 2 | `1 536` o | 0,20 % |
| Invites vocales ZH (`zh_*`) | 31 | 0 | 31 | `0` o | 0,00 % |
| **Total** | **180** | **109** | **71** | **`749 792` o** | **100 %** |

**`res2.bin` (`1 536` o)** est une table `ENTR` imbriquée (entropie `2.40`) listant les 32 entrées ANC **toutes à `size = 0`** (`0x11000420`), confirmant que l'ANC est désactivé sur la platine malgré la présence résiduelle de 29 fichiers `anc_*` dans la table principale.

### 5.2 Formats binaires `.eq` et `.drc` vérifiés

- **`Eq` v1 (46/46 CRC-16 valides, 263/263 biquads exacts)** : magic `"Eq"`, version `1`, `fs_id` (`0`=44,1 kHz, `1`=48 kHz, `2`=8 kHz, `3`=16 kHz, `5`=384 kHz), `band_count` (`uint32 BE`), `pregain` Q9.23 (`uint32 LE`), biquads en **Q5.27** dans l'ordre **`(b0, b2, -a1, b1, -a2)`**, `pregain` `0,01 dB`, descripteurs 7 o/bande (`tag` = `(idx<<3)|type`, `fc` Hz, `gain` 0,01 dB, `Q` avec bit 15 = échelle `Q×10` utilisé pour `Q=12.0` sur la bande 17 BT), CRC-16/CCITT-FALSE LE.
  - Types : `1`=PEQ, `2`=Low Shelf, `3`=High Shelf, `4`=LP, `5`=HP, `6`=Notch.
- **`EQ` v0 hérité (1 fichier : `eq_normal.eq`)** : 10 bandes @ 44,1 kHz en Q9.23, courbe de test extrême (`125 Hz -18 dB`, `4 kHz +13,4 dB`), CRC-16 `0xeff9` valide.
- **`DR` v2 (24/24 CRC-16 valides, `128` o)** : magic `"DR"`, version `2`, `fs_id`, `4` points (`uint32 BE`), 5 constantes IIR `alpha = round((1 - exp(-2.2/(t_s·fs))) × 2²³)` exactes à **0 LSB** sur les 24 fichiers, 4 segments en log2-amplitude Q8.23 (pente finale vers `-96 dBFS`), temps `t0..t4` (ms/0,01 ms), octet `0x53 = 0x80` constant (signification exacte inconnue), courbe `(in, out)` en 0,01 dB, CRC-16 LE.

### 5.3 Accordage acoustique : Bluetooth vs Phono/LP

La fonction `music_set_eq_diff_mode` (`0x1002e490`) sélectionne les tables d'EQ selon `func_cb.sta` (`8` = Phono, table `0x100a99d4` ; sinon BT/autre, table `0x100a99fc`).

#### Pré-EQ principaux (17 bandes @ 48 kHz)
| Paramètre | `eq_bt_mode_eq.eq` (Bluetooth) | `eq_lp_phono_eq.eq` (Phono/LP) |
|---|---|---|
| Pré-gain global | **`+2,00 dB`** | **`-2,80 dB`** (écart **4,80 dB**) |
| Passe-haut (B1) | `55 Hz` (Q=0,75) | **`85 Hz`** (Q=0,70, anti-rumble renforcé) |
| Graves (60–100 Hz) | Boosts (`+2` / `+3` / `+5 dB`) | Plus retenus (`+1` / `+2` / `+1 dB`) |
| Médium / aigu | Creux modérés (`-2` à `-3 dB`), boost `4,5 kHz +4 dB` | Creux marqués `2,8 kHz -3 dB` (Q=6), `3,5 kHz -5,5 dB`, `12,5 kHz -4 dB` ; boost `5,8 kHz +4 dB` |
| Notch étroit | **`13 kHz -6,0 dB` (Q=12,0)** | Absent |

#### Post-EQ des 5 styles sonores (`44,1 kHz`, pré-gain `0 dB`)
| Style (code BLE) | Bluetooth | Phono/LP | Identiques ? |
|---|---|---|---|
| **Balanced** (`0x04`) | 7 bandes plates (`0 dB`) | 8 bandes plates (`0 dB`) | Fonctionnellement identiques |
| **Bright** (`0x01`) | LS `200 Hz -4 dB`, HS `7 kHz +3 dB` | *(identique)* | **Oui** |
| **Clear** (`0x10`) | PEQ `1,2 kHz +5 dB` (Q=0,5) | *(identique)* | **Oui** |
| **Powerful** (`0x08`) | LS `200 Hz +4 dB`, PEQ `4 kHz -5 dB`, HS `6 kHz +3 dB` | *(identique)* | **Oui** |
| **Warm** (`0x02`) | LS `120 Hz +6 dB` (Q=1,2) | LS `120 Hz +4 dB` (Q=1,2) + **HP `30 Hz`** (Q=0,75) | **Non** |

*(Le 6e style **`Custom` `0x80`** est calculé dynamiquement en DSP via `eq_param_set_by_calcula`.)*

#### Architecture DRC
- **Multi-Band DRC 3 bandes symétrique** (`eq_dac{l,r}_{lp,bp,hp}.drc` @ 48 kHz) :
  - `lp` : limiteur ultra-rapide (`t0=0,01 ms`), genou `-23,6 dB`, plafond **`-2,0 dB`**.
  - `bp` : ratio `1,80:1`, genou `-4,5 dB`, plafond **`-2,0 dB`**.
  - `hp` : ratio `1,38:1`, genou `-18,0 dB`, plafond **`-5,0 dB`**.
- **DRC post-source** (`eq_dac_post_*.drc`, `t1=100 ms`) : `bt` **`-1,5 dB`**, `aux` **`-3,0 dB`**, `bt1` **`-4,0 dB`**, `cj`/`cj1` **`-6,0 dB`** (*hypothèse : `cj` = 唱机, platine vinyle*).
- **Anomalie** : `eq_bt_mic_16k.drc` est une copie exacte de `eq_bt_mic_8k.drc` (`8 kHz`).

### 5.4 Invites audio (`.wav` et `.mp3`)

- **3 WAV PCM 16 b valides** : `max_vol.wav` (16 kHz mono, `0,400 s`), `en_max_vol.wav` (16 kHz stéréo, `0,504 s`), `en_poweroff.wav` (8 kHz stéréo, `0,516 s`).
- **12 MP3 en clair** (MPEG-2 L3 16 kHz mono, sauf `en_process_on.mp3` en MPEG-2.5 L3 8 kHz taggé ID3 `2023 / Blues`) :
  - **Doublon exact** : `en_bt_mode.mp3` == `en_pairing.mp3` (`20 352` o, `5,076 s`).
  - Coexistences `.mp3`/`.wav` pour `max_vol` et `poweroff` ; **3 résidus TWS** (`en_tws_con*.mp3`).
- **10 `en_num_0..9.mp3`** : MPEG-2 L3 `22 050 Hz` `24 kbps` mono (LAME), mais **obfusqués par XOR segmenté** (clé 2 o sur `0x00..0x3f`, clé 4 o sur `0x40..0x264`, puis changement de clé). Algorithme complet inconnu ; résidus SDK probables.

---

## 6. Fonctionnement logique et protocole BLE

Pour le détail des trames filaires, voir [docs/protocol.fr.md](protocol.fr.md). Cette section synthétise ce que révèle l'analyse croisée du code `xcod_plain.bin`, des blocs d'état live et de l'application officielle.

### 6.1 Transport GATT et blocs d'état A (`sys2`), B (`sys3`), C (`sys4`)

- Service `80727376-7380-8365-8665-658568737983`, caractéristique unique `80727376-7380-8365-8665-667669658073` (`read`, `write-without-response`, `write`, `notify`), **MTU 517**, **1 seul client BLE actif**, sans chiffrement applicatif.
- **`sys2` (`281` o)** : `eq_type = 1`, styles dispo `0x009f`, volume max `32`, volume/muet, EQ 7 bandes, basses/aigus (`6` = 0 dB), sources `0x00050048` (`BLUETOOTH`, `AUDIO_IN`, `AURA`, `PHONO`), **17 bits de capacités actifs** (`0, 1, 2, 13, 15, 17, 28, 29, 32, 38, 47, 60, 61, 70, 71, 82, 83`), état Auracast TX (`sys2[250..255] = 13 00 01 00 01 00`).
- **`sys3` (`133` o)** : touches virtuelles ID `1`, masque lecture `0x001c` (play/pause, préc., suiv.), `NOT_FIRST_TIME = 2`, état LE Audio (`sys3[102..103]`, `1` = off / `2` = on), état BT Out (`sys3[122..123]`).
- **`sys4` (`145` o)** : entièrement à `0x00` entre les offsets `14` et `143`.
- **Absences notables** : aucune horloge, minuterie de veille générale, alarme, affichage/LED, batterie ni réseau. Fait notable : le bit de capacité dédié à l'égaliseur 7 bandes (bit `100`) est à `0` bien que l'EQ 7 bandes fonctionne.

### 6.2 Dispatcher `0x100a4af0` : les **92 handlers** et commandes non documentées

Le firmware expose **10 entrées principales** (8 actives, **92 handlers R/W**). En plus des commandes déjà décrites dans [protocol.md](protocol.md), le code contient les commandes suivantes **non documentées** :

- **EQ / Volume / Lecture** : `(1, 1, 1)` liste styles, `(1, 2, 1)` volume max, `(1, 8, 2)` liste actions lecture *(à noter : `read mute (1, 2, 4)` est absent de la table `xcod` et retiré de [protocol.md](protocol.md) — l'état muet est lu dans le bloc d'état A ; les réponses confirmées sont `(1, 1, 100)` pour `cmd_reset_eq (1, 1, 20)` code `0x80` et `(2, 1, 99)` pour `cmd_reset_bass_treble (2, 1, 19)` codes `1` basses / `2` aigus ; le pas de volume relatif `(1, 2, 19)` `1`/`2` → `(1, 2, 99)` est documenté dans [protocol.md](protocol.md))*.
- **Capacités / Accès / Pièce** : `(3, 2, 4/5)` capacités & canaux, `(3, 3, 1/2/3/19/20/22/23)` statut/erreur/pièce (`Living Room1..2`, etc.)/LE app/commande connexion.
- **Stub Wi-Fi hérité** : `(5, 1, 1/2)` renvoie l'IP factice codée en dur **`"192.168.2.14"`**.
- **Sources / Sonic** : `(7, 1, 1)` liste sources, `(7, 4, 1/2)` listes types et minuteries Sonic *(`(7, 3, 1)` lecture LE Audio est documentée dans [protocol.md](protocol.md))*.
- **Touches / Wake** : `(9, 1, 1)` liste touches virtuelles, `(9, 3, 17)` `wake_up_vai_app_set` (stub inactif).
- **Système / FOTA** : `(16, 1, 3)` modèle **`"TAFA5"`**, `(16, 1, 5)` série **`0x004a3201`**, `(16, 1, 7)` batterie, `(16, 1, 8)` mode OTA, `(16, 1, 17/18)`, `(16, 5, 1)` features étendues.
- **Auracast étendu** : `(17, 3, 6)` liste modes TX, `(17, 3, 8)` partylink TX, `(17, 3, 9/25/26)` stéréo TX *(`(17, 3, 5)` infos programme RX et l'ACK `(17, 3, 104)` de `(17, 3, 24)` sont documentés dans [protocol.md](protocol.md))*.

Aucune commande dédiée au mode usine, à la calibration matérielle ou au contrôle LED/RGB direct n'apparaît dans la table.

### 6.3 Comportements clés des sous-systèmes

- **Verrouillage basses / aigus** : `(2, 1, 4)` et `(2, 1, 5)` retournent la constante codée en dur **`0x101b`** (`eq_type=1`, bits `0x01|0x02|0x08|0x10`) : seuls **Balanced (`0x04`)** et **Custom (`0x80`)** autorisent le réglage des graves et aigus.
- **Sonic (synthèse temps réel)** : `sonic_playback_ctrl_set (7, 4, 21)` pilote `mic_effect_abp_set_type` → `0x1003c5f8` → primitives DSP `0xe0f70` / `0xe07f4` (**aucun fichier audio dans `XRES`**). Les durées `1/2/4/16/64/256` sont mappées sur **`300 / 600 / 900 / 1800 / 3600 / 5400` s** (`0x16ac4`). Volumes initiaux observés en live : `15 / 10 / 20` (plage UI `0..100` dans l'app officielle).
- **Auracast TX / RX** :
  - **Mot de passe TX par défaut codé en dur** (`0x100368f0`) : **`"cgmy2025"`**. (En live, un mot de passe vide est renvoyé sur 8 octets nuls.)
  - Le démarrage TX prend **> 3 s** et la platine perd un `stop` reçu entre-temps (garde-fous : `12 s` dans Stevie Control, `15 s` dans l'app officielle).
  - Bascule vers `AURA` : ACK en ~90 ms, mais mise à jour d'état retardée jusqu'à ~3,7 s et scans spontanés `(17, 3, 36)` émis tant que la source `AURA` est active.
- **BT Out & LE Audio** : `disconnect (1, 12, 21)` et `unpair (1, 12, 22)` restent *non vérifiés en live* ; la touche RC `BT_OUT (37)` est acquittée sans changement d'état observé. L'écriture **LE Audio `(7, 3, 17)`** a échoué sur timeout BlueZ (`5 006 ms`) dans la suite live archivée.
- **Accès / appairage `(3, 3, 8)`** : stocke jusqu'à **20 UUID clients** en NVRAM (`addr 1025`).

---

## 7. Mécanisme de mise à jour FOTA

> [!WARNING]
> Le transfert OTA BLE est une opération sensible : un échec ou une coupure peut rendre la platine définitivement inutilisable. *(Des transferts complets vers les firmwares personnalisés `V56` et `V57` ont été validés avec succès sur une platine TAV3000 de test — voir [custom-firmware.fr.md](custom-firmware.fr.md).)*

### 7.1 Découverte serveur (`prod.tpvdevices.com`)

1. `POST /register` : envoie `deviceid` (MAC BLE), `devicetype="BT_SPEAKER"`, `modelname="TAV3000"`, `chipsetvendor="RSR"`, `chipsetsolution="JL7012C6"`, `fwversion`.
2. `POST /signon` : obtient un jeton Bearer (`expiresIn`).
3. `POST /latestfirmware` : renvoie `415` si déjà à jour, sinon URL de téléchargement, `firmwarehash` (MD5), `fwversion`, `forceupgrade`.

### 7.2 Transfert BLE et flashage côté firmware (`func_philips_ota`)

```mermaid
stateDiagram-v2
    [*] --> GET_SIZE: (16,1,4) -> 489 o
    GET_SIZE --> GET_RBV: (16,1,6) offset reprise
    GET_RBV --> GET_VER: (16,1,9) si rbv != 0
    GET_RBV --> SET_VER: (16,1,25) si rbv == 0
    GET_VER --> START: (16,2,17) version identique
    GET_VER --> SET_RBV: (16,1,22) reset offset=0
    SET_RBV --> SET_VER: (16,1,25)
    SET_VER --> START: (16,2,17)
    START --> TRANSFERRING: fenêtres (16,2,97/98) + blocs (16,2,18)
    TRANSFERRING --> REBOOT: notif (16,2,35) code=1
    REBOOT --> [*]
```

- **Taille de bloc** : **`489` octets (`0x1e9`)** annoncée par `(16, 1, 4)` (plafond GATT 512 o).
- **Premier paquet `(16, 2, 18)`** : sauvegarde en NVRAM `total_len` (`addr 233`), `crc_value` (`addr 237`) et version distante (`addr 227`), puis alimente le moteur **`ota_pack_*`** Bluetrum (zone tampon + dépaquetage avec préservation de l'adresse MAC et des pilotes, *pas* un simple ping-pong XIP A/B).
- **Reprise** : `(16, 1, 22)` (`setDeviceRBV`) est encodé en **big-endian** côté app officielle alors que `(16, 1, 6)` (`getDeviceRBVRes`) est en **little-endian** ; sur le firmware `0.0.55`, `(16, 1, 22)` ignore l'offset envoyé et réinitialise la reprise à `0`.
- **Commandes non appelées** : `(16, 2, 19)` (`fw_update_complete`) n'est jamais envoyée ; le flux attend directement la notification `(16, 2, 35)`.
- **Mises à jour secondaires** : le parseur UART1 `BT OUT` gère les statuts OTA `14` (en cours) et `15` (OK) ; côté MCU RGB, `rgb_fw_update_data_set` n'a aucune xref.

---

## 8. Limites d'analyse et zones non observables

| Domaine | Statut | Détail |
|---|---|---|
| **BootROM Bluetrum** (`0x800a0`, `0x84000`–`0x84080`) | Absent | Code masqué en silicium, non contenu dans le fichier `.bin` |
| **Génération des seeds `0x171d1714` et `0x79d5c85d`** | Inconnu | Non présents en clair dans `boot-code.bin` ; mécanisme interne ROM/packer |
| **Champs d'en-tête mineurs** | Inconnu | 12 octets `fot+0x18..0x23`, 8 octets `fot+0x38..0x3f`, chaîne `"000048"`, champ `w1=0`, queue inutilisée des tables CRC |
| **Désassemblage complet Xtensa HiFi 4** | Limité | Pas de plugin Xtensa dans `rizin`/`objdump` locaux (structure, chaînes, vecteurs, constantes et partage confirmés sans désassemblage exhaustif) |
| **Fréquences de coupure MBDRC (`lp`/`bp`/`hp`)** | Inconnu | Non stockées dans les `.drc` ; définies dans le code compilé |
| **Octet `0x53 = 0x80` des `.drc` et libellés `t0..t4`** | Hypothèse | Formule mathématique prouvée à 0 LSB ; noms UI déduits |
| **Déchiffrement complet `en_num_0..9.mp3`** | Partiel | Format MPEG-2 L3 22,05 kHz 24 kbps LAME prouvé sur `0x40..0x264` ; algorithme de changement de clé non inversé |
| **Écart `fs_id` post-EQ (44,1 kHz) vs pré-EQ (48 kHz)** | Hypothèse | Recalcul runtime des biquads ou réglage d'export par défaut |
| **Délai d'auto-standby 15 min** | Inconnu | Observé sur la platine réelle, mais aucune constante directe `900` s dans l'init tracée de `sys_cb.sleep_time`/`pwroff_time` (possiblement dans `xcfg_cb` ou dans le MCU externe `7rgbmcu.bin`) |
| **Contenu du MCU `7rgbmcu.bin` & puce `BT OUT`** | Hors fichier | Absents de `Philips_TAV3000_V55_20261123.bin` ; seule l'interface côté BT895x est visible |
| **Transfert FOTA réel, `BT Out` disconnect/unpair, écriture LE Audio** | Partiel | Transfert FOTA validé vers `V56`/`V57` sur une platine de test ; `BT Out` disconnect/unpair et écriture LE Audio restent non vérifiés (ou en timeout dans la suite live archivée) |
