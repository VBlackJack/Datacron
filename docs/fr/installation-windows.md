# Installation sous Windows (installeur)

**Français** | [English](../en/installation-windows.md)

Cette page décrit l'installeur graphique `Datacron-Setup.exe` : un double-clic, sans
Python et sans terminal, qui installe Datacron pour ton compte utilisateur et
**enregistre automatiquement Datacron dans les clients IA détectés** (Claude Desktop,
Claude Code, Cursor, Gemini CLI, Antigravity, LM Studio, Codex CLI, Windsurf, VS Code). Il installe
aussi le protocole mémoire pris en charge au scope utilisateur.

Si tu préfères la ligne de commande (`datacron setup`), va plutôt sur le
[guide d'installation et de configuration](setup.md). Pour le dépannage après installation,
consulte les [questions fréquentes](faq.md).

> Datacron ne modifie jamais tes notes sans que tu l'actives explicitement, et n'envoie
> rien vers un service cloud. Il ajoute seulement un dossier `.datacron/` à côté de tes
> notes, enregistre son serveur MCP et ajoute uniquement un bloc d'instructions balisé dans
> les règles globales prises en charge.

## 1. Installer

Les libellés ci-dessous sont copiés de l'installeur en français.

### Récupérer l'installeur

1. Ouvre la page officielle : <https://github.com/VBlackJack/datacron/releases/latest>.
2. Clique sur `Datacron-Setup.exe`. Ton navigateur l'enregistre, en général dans ton dossier
   **Téléchargements**.

### Contrôler le fichier (recommandé)

L'installeur n'est pas signé. Tu peux vérifier que ta copie est bien celle qui est publiée.

1. Sur la même page, clique sur `SHA256SUMS`, puis ouvre le fichier enregistré avec le
   Bloc-notes.
2. Ouvre le menu Démarrer, tape `PowerShell` et ouvre-le.
3. Copie cette ligne dans la fenêtre, puis appuie sur Entrée :

   ```powershell
   (Get-FileHash "$HOME\Downloads\Datacron-Setup.exe" -Algorithm SHA256).Hash
   ```

4. Compare les caractères affichés avec ceux placés devant `Datacron-Setup.exe` dans
   `SHA256SUMS`. Les majuscules et les minuscules ne comptent pas.
5. S'ils diffèrent, supprime le fichier et ne le lance pas.
6. Ferme la fenêtre PowerShell.

### Le lancer

1. Double-clique sur `Datacron-Setup.exe`. L'installation ne concerne que ton compte : aucun
   droit administrateur n'est demandé.
2. Windows peut afficher une fenêtre bleue parce que l'installeur n'est pas signé. Uniquement
   pour ce fichier, téléchargé depuis la page ci-dessus : clique sur **Informations
   complémentaires**, puis sur **Exécuter quand même**.
3. Une petite fenêtre, **Langue de l'assistant d'installation**, demande la langue. Choisis-la et
   clique sur **OK**.

### Page "Où sont vos notes ?"

1. Sous **Dossier de vos notes :**, garde le dossier proposé, ou clique sur
   **Parcourir...** et choisis le dossier des notes que tu as déjà (Obsidian, fichiers `.md`).
   Tout ton dossier utilisateur est refusé.
2. Laisse cochée la case **Indexer mes notes maintenant (recommandé)**, pour que ton assistant puisse chercher
   dans tes notes tout de suite.
3. Laisse décochée la case **Garder la mémoire dans un dossier séparé**, sauf si tu veux que ce
   que Datacron retient soit rangé à part de tes notes.
4. Laisse décochée la case **Utiliser un dossier de runbooks dédié**, sauf si tu ranges des
   runbooks de projet dans un dossier à toi.
5. Clique sur **Suivant**.

### Page "Dossier de la mémoire" (seulement si tu as coché la case de la mémoire)

1. Sous **Dossier de la mémoire :**, clique sur **Parcourir...** et choisis un dossier en
   dehors de ton dossier de notes. Datacron y garde `.datacron/` (index, configuration,
   historique) et `_memory/`, pas dans ton dossier de notes. Si tu autorises l'écriture, `_drafts`
   et `_journal` sont quand même créés dans ton dossier de notes : seul `_memory` va dans le dossier
   de la mémoire.
2. Clique sur **Suivant**.

### Page "Dossier des runbooks" (seulement si tu as coché la case des runbooks)

1. Sous **Dossier des runbooks :**, choisis un dossier dans ton dossier de notes, ou `_runbooks`
   (ou un dossier en dessous) dans le dossier de la mémoire. Un dossier `.git` et un dossier
   d'export Confluence sont refusés. Avec une mémoire séparée, `_memory` et `_runbooks` du
   dossier de notes le sont aussi.
2. Clique sur **Suivant**.

### Page "Configuration Datacron existante" (seulement si le dossier a déjà servi avec Datacron)

1. Garde **Garder ma configuration Datacron actuelle (recommandé)**. Voir la
   [section 3](#3-réinstaller-garder-ou-réinitialiser) pour l'autre choix.
2. Clique sur **Suivant**.

### Page "Type d'utilisation"

1. Garde **Standard (recommandé pour la plupart des personnes)**. Les deux autres choix sont
   destinés aux entreprises et aux équipes :
   - **Entreprise, lecture seule (Enterprise Read-Only) : les assistants n'écrivent jamais** :
     lecture seule certifiée, durabilité stricte et [profil essentiel](essential-profile.md) en
     lecture seule (4 outils : `recall`, `what_changed`, `get_note`, `get_health`) ;
   - **Équipe (Team Runbook) : runbooks partagés, écriture autorisée** : durabilité stricte,
     écritures confinées, les 23 outils standard et des runbooks partagés.
2. Clique sur **Suivant**. Avec l'un des deux autres choix, la page suivante est sautée.

### Page "Autoriser l'écriture de notes" (Standard seulement)

1. Pour permettre à tes assistants IA de créer et de mettre à jour des notes, coche **Autoriser
   mes assistants IA à écrire des notes (dans 3 sous-dossiers dédiés uniquement)**. Ils écrivent
   alors seulement dans `_memory`, `_drafts` et `_journal` (et dans le dossier des runbooks, si
   ton vault en utilise). Avec un dossier de mémoire séparé, `_drafts` et `_journal` sont quand
   même créés dans ton dossier de notes : seul `_memory` va dans le dossier de la mémoire.
2. Case décochée à la première installation, ils peuvent seulement lire tes notes, et Datacron ne
   retient rien d'une conversation à l'autre, sauf si tu avais déjà autorisé l'écriture dans ce
   dossier. Pour une mise à jour, voir la [section 3](#3-réinstaller-garder-ou-réinitialiser).
3. Coche **Retenir cette autorisation pour les assistants IA installés plus tard** seulement si tu
   veux donner la même autorisation aux assistants que tu ajouteras ensuite.
4. Clique sur **Suivant**.

### Page "Dossier de destination" (première installation seulement)

1. Garde le dossier proposé et clique sur **Suivant**.

### Page "Prêt à installer"

1. Lis le résumé : **Vos notes :**, **Dossier de la mémoire :** et **Dossier des runbooks :** si
   tu les as choisis, et une ligne qui commence par **Les assistants IA peuvent écrire :**.
2. **Les assistants IA peuvent écrire : non, sauf si vous l'aviez déjà autorisé dans ce dossier**
   veut dire que cette installation ne donne aucune nouvelle autorisation : tes assistants ne
   peuvent écrire que si tu l'avais autorisé dans ce dossier auparavant.
3. Pour changer quelque chose, clique sur **Précédent**. Sinon, clique sur **Installer**.
4. Patiente. Avec l'indexation cochée, la fenêtre indique **Connexion de vos assistants IA et
   lecture de vos notes. Cela peut prendre plusieurs minutes.**

### Dernière page, "Fin de l'installation de Datacron"

1. Lis le message. **Datacron est prêt** signifie que la configuration a réussi. Il peut aussi
   dire qu'aucun assistant IA n'a été trouvé sur cet ordinateur (installes-en un, puis relie-le dans
   Datacron Companion, sur la page **Clients MCP**), que la configuration n'est pas allée au bout, ou que les instructions mémoire
   n'ont pas pu être écrites.
2. **Ouvrir Datacron Companion** est décochée : coche-la pour ouvrir le panneau de contrôle
   maintenant.
3. Clique sur **Terminer**.

Pour retrouver des notes depuis une copie sur un nouvel ordinateur, coche cette case, puis appuie
sur **Retrouver mes notes depuis une copie** dans le panneau : voir
[Retrouver tes notes depuis une copie](backup-and-transfer.md#retrouver-tes-notes-depuis-une-copie).

### Après l'installation

1. Ferme complètement ton assistant IA, puis rouvre-le, pour qu'il charge Datacron.
2. **Claude Desktop seulement :** son chat ne reçoit pas les instructions du serveur. Copie cette
   ligne dans les préférences de Claude (dans ses réglages). L'installeur ne l'affiche pas :

   ```text
   Begin memory-dependent work with session_context; if unavailable, read _memory/INIT.md with get_note.
   ```

3. **Cursor seulement :** ses règles pour tous les projets se collent à la main. Ouvre une
   nouvelle fenêtre PowerShell (une fenêtre ouverte avant l'installation ne connaît pas
   `datacron`), lance la commande ci-dessous, puis colle dans Cursor, dans **Settings > Rules**, le
   bloc qu'elle affiche :

   ```powershell
   datacron protocol install --client cursor --scope user
   ```

   Voir [mémoire quotidienne](memory-discipline.md) pour le rôle de ces instructions.

**Ce qui est installé** (dans `%LOCALAPPDATA%\Programs\Datacron`, sauf si tu as choisi un
autre dossier) :

- `datacron.exe`, le programme lui-même (son dossier est ajouté à ton PATH utilisateur) ;
- `_internal-<version>\`, le runtime Python et les fichiers que le programme charge. Chaque
  version a son propre dossier : `datacron.exe` ne fonctionne donc pas seul, ne le déplace pas
  et ne le copie pas sans ce dossier ;
- `Datacron-Setup.exe`, une copie de l'installeur que tu as lancé. La
  [copie d'urgence](backup-and-transfer.md#tout-emporter-maintenant--la-copie-durgence) le met sur
  le disque, pour un ordinateur sans internet ;
- `LICENSE.txt`, la licence de Datacron (Apache 2.0), et `THIRD-PARTY-NOTICES.txt`, les
  textes de licence des paquets Python et des bibliothèques natives livrés avec le
  programme ;
- `ripgrep\rg.exe`, l'outil de recherche [ripgrep](https://github.com/BurntSushi/ripgrep)
  officiel que `search_regex` utilise, rangé dans son propre sous-dossier pour ne pas être
  ajouté à ton PATH ;
- `ripgrep\THIRD-PARTY-NOTICES.txt`, les notices de licence de ripgrep et des bibliothèques
  qui y sont liées (dont PCRE2).

La version de ripgrep est épinglée. À la construction de l'installeur, le SHA-256 de l'archive
téléchargée et celui de `rg.exe` extrait sont tous deux comparés à `ripgrep.lock`, et `rg.exe`
doit annoncer la version épinglée. La désinstallation retire tous ces fichiers.

Les versions précédentes se décompressaient dans ton dossier temporaire à chaque démarrage, et
un programme arrêté brutalement y laissait son dossier `_MEI...`. Cette version n'en crée
aucun, et ne supprime pas les anciens : d'autres programmes emploient les mêmes noms. Pour
récupérer la place, redémarre l'ordinateur, puis supprime les dossiers `_MEI...` de `%TEMP%`
avant d'ouvrir d'autres programmes.

## 2. Le choix du vault

Le vault est **ton dossier de notes** : la source de vérité. Datacron y ajoute `.datacron/`, et
`_memory`, `_drafts` et `_journal` si tu autorises l'écriture. En mode Dual-Vault, `.datacron/` et
`_memory/` sont placés dans le Vault Mémoire dédié ; `_drafts` et `_journal` restent dans ton
dossier de notes. Si tu pointes vers un dossier qui n'existe pas encore, il est créé.

## 3. Réinstaller (Garder ou Réinitialiser)

Ferme d'abord tes assistants IA et le panneau de contrôle de Datacron, et laisse finir une
sauvegarde en cours. Lance ensuite le nouveau `Datacron-Setup.exe` par-dessus l'ancienne
installation. Les pages reviennent avec
les dossiers de la dernière fois, et **Dossier de destination** n'est pas réaffichée.

Quand tu cliques sur **Suivant** sur la première page, l'installeur peut poser une question :

- **Vos assistants IA utilisent `A`, et non `B`. Garder `A` ?** Tous tes assistants utilisent un
  autre dossier de notes que celui que l'installeur mémorise (tu les as déplacés avec le panneau ou
  avec `datacron setup`). **Oui**, la réponse proposée, place leurs dossiers sur la page :
  vérifie-les, puis clique encore sur **Suivant**. **Non** garde le dossier affiché.
- **Vos assistants IA gardent leur mémoire dans `A`, et non dans `B`. Garder `A` ?** La même chose
  pour le dossier de la mémoire. Les installations silencieuses ne posent aucune des deux
  questions.

Si tu as changé de dossier de notes avant cette version et qu'aucune question n'apparaît, vérifie
le dossier sur la première page.

Si une configuration Datacron existe déjà dans le vault choisi, l'installeur propose :

- **Garder ma configuration Datacron actuelle (recommandé)**, sélectionné par défaut : rien n'est
  écrasé, ta configuration et ton index sont conservés, ainsi que l'autorisation d'écriture et la
  disposition Dual-Vault de tes entrées clientes, sauf si tu les modifies sur les autres pages.
- **Réinitialiser ces réglages (valeurs par défaut)** : efface la configuration (`VAULT.yaml`) et
  l'index et repart des réglages par défaut : tes synonymes et tes règles de dossiers sont effacés.
  Le `VAULT.yaml` précédent est conservé à côté sous le nom `VAULT.yaml.datacron-backup` (une
  copie suivante porte une date). L'index est reconstruit tout de suite si **Indexer mes notes maintenant (recommandé)** est coché.
  Sont **préservés** : tes notes `.md`, l'identité stable des notes, l'historique et le journal
  d'audit.

Sur les dossiers et la case d'écriture lors d'une réinstallation :

- La case de la mémoire est cochée quand un dossier de mémoire est enregistré ou utilisé par tes
  assistants. La décocher est la façon de revenir à un seul dossier ; une case qui n'a jamais été
  cochée laisse le dossier de mémoire que tes assistants utilisent déjà.
- Décocher une case de runbooks cochée ramène au dossier `_runbooks` par défaut, sauf si une
  politique système est en place.
- La case d'écriture montre l'autorisation actuelle quand Datacron peut la lire, sinon ton dernier
  choix dans l'installeur. Elle est décochée quand tu passes à un dossier de notes où les droits de
  tes assistants diffèrent. La laisser telle quelle conserve l'autorisation ; la décocher la retire.
  Après un changement de dossier de notes, une case cochée autorise l'écriture dans le nouveau
  dossier et une case décochée n'y donne aucune autorisation.
- Quand tu as demandé l'écriture avant qu'un assistant soit installé, la case s'ouvre cochée et la
  page le dit. La laisser cochée autorise l'écriture.
- Après un changement de dossier de notes, une autorisation retenue pour les assistants installés
  plus tard, et créée par cet installeur, est retirée : recoche la seconde case si tu la veux.
- Après une installation **Entreprise, lecture seule**, cocher la case d'écriture fait demander
  **Vos assistants sont en lecture seule. Les autoriser à écrire des notes ?** La réponse proposée
  est **Non**. Rien n'est demandé quand une politique système impose la lecture seule.

Si quelque chose utilise encore Datacron après ton clic sur **Installer**, une page
**Préparation de l'installation** dit que Datacron est en cours d'utilisation et doit être fermé
pour être mis à jour :

1. Garde **Arrêter les applications automatiquement**.
2. Continue avec le bouton en bas de la fenêtre.
3. Après l'installation, ferme complètement ton assistant IA, puis rouvre-le.

L'installeur arrête un Datacron encore lancé depuis ce dossier : une session restée ouverte
pendant une mise à jour doit donc être rouverte. Le dossier de la version précédente est retiré à
la fin de l'installation ; si quelque chose le tient encore, il reste jusqu'à la suivante.

Réinstaller la même version remet les fichiers manquants, mais garde ceux qui sont déjà là, même
abîmés. Si Datacron ne démarre toujours pas après une réinstallation :

1. Ferme complètement tes assistants IA.
2. Dans le dossier d'installation (`%LOCALAPPDATA%\Programs\Datacron`, sauf si tu en as choisi un
   autre), supprime le dossier `_internal-<version>`.
3. Relance le même installeur.

Tes notes et tes réglages ne sont pas touchés. Si Windows refuse de supprimer le dossier,
redémarre d'abord l'ordinateur.

Si tu pointes vers un **autre vault**, la configuration remplace d'abord les entrées de tes
assistants, puis retire les entrées Datacron rangées dans les fichiers de réglages des assistants
de l'ancien dossier. Tes notes, `_memory` et `.datacron` y restent ; rien n'est supprimé.

Si la configuration échoue avant d'atteindre un assistant, rien ne bouge : tes assistants et le
dossier mémorisé restent tels quels. Si seuls certains assistants n'ont pas pu être modifiés, les
autres utilisent déjà le nouveau dossier et l'installeur le mémorise : corrige le problème qu'il
nomme, puis relance l'installeur.

## 4. Raccourcis du menu Démarrer

- **Datacron Companion** : ouvre le panneau de contrôle graphique local (`127.0.0.1`) dans ton navigateur, pour gérer la topologie des vaults, la recherche, la santé du graphe, l'archivage des anciennes notes de journal, les clients MCP, l'historique d'audit et les réglages. Sa page d'accueil dit si Datacron est prêt, donne l'étape suivante, montre l'état de la sauvegarde et permet de choisir où elle va. À sa première ouverture, le panneau prend la langue de l'installeur. Une langue déjà présente dans le profil est conservée (une version antérieure enregistrait le français à sa première ouverture). Pour la changer, utilise la liste **Langue** dans un panneau en français, **Language** dans un panneau en anglais. Le raccourci ne remplit le profil Companion avec le vault de l'installeur que si le profil n'en désigne encore aucun : les vaults choisis dans le panneau sont donc conservés ; pour faire passer le panneau sur un autre vault après une réinstallation, change-le dans **Vaults & Index**. Un raccourci laissé par une version antérieure est réécrit quand tu relances l'installeur. La dernière page de l'installeur propose aussi d'ouvrir le Companion (case décochée). Cette case fait passer le Companion sur le vault que tu viens de choisir quand son profil en désigne un autre ; un profil déjà sur ce vault n'est pas modifié, ni un profil dont le dossier contient des notes alors que celui choisi n'en contient aucune.
- **Datacron Status** : ouvre une console sur l'état du vault, de l'index et de la santé.
- **Datacron Setup** : relance la configuration pour tous les assistants IA détectés, pour ton
  compte utilisateur, avec les instructions mémoire (par exemple après avoir installé un nouvel
  assistant).

Après une installation en français, **Datacron Status** et **Datacron Setup** parlent français. Les
deux ouvrent les dossiers choisis à l'installation : relance l'installeur après avoir déplacé tes
notes.

## 5. Installation silencieuse (déploiement)

Pour un déploiement scripté, `/VAULT=` est **obligatoire** en mode silencieux. Un script qui passe
`/VAULT=` doit aussi passer `/MEMORYVAULT=` (et `/RUNBOOKVAULT=`) quand il les utilise : les dossiers
que l'installeur mémorise suivent désormais un déplacement fait avec le panneau ou `datacron setup`,
donc un script qui nomme encore l'ancien dossier y renvoie tes assistants sans le dossier de mémoire
enregistré depuis. Passe
`/SUPPRESSMSGBOXES` avec lui : sans ce commutateur, un échec de configuration, par exemple
un `/VAULT=` absent ou vide, ouvre une boîte de dialogue modale qu'une exécution sans
surveillance ne peut pas fermer, et le déploiement se bloque jusqu'au délai d'attente de la
tâche au lieu d'échouer :

```bat
Datacron-Setup.exe /VERYSILENT /SUPPRESSMSGBOXES /VAULT="C:\Users\moi\Notes"
```

Options :

- `/MEMORYVAULT="C:\Users\moi\Datacron-Memory"` : racine optionnelle du Vault Mémoire dédié pour le mode Dual-Vault.
  Sans lui, le Vault Mémoire enregistré par l'installation précédente n'est conservé que si
  `/VAULT=` désigne le même vault (changer de vault n'hérite pas d'un ancien chemin mémoire).
- `/SINGLEVAULT` : ramène une installation Dual-Vault à un vault unique (en mode silencieux,
  `/SINGLEVAULT` efface aussi un `RunbookVaultRoot` hérité s'il se trouvait dans le Vault
  Mémoire retiré). Incompatible avec `/MEMORYVAULT=`.
- `/RUNBOOKVAULT="C:\Users\moi\Notes\_runbooks"` : dossier optionnel des runbooks dans le vault
  (conservé en mise à jour silencieuse seulement si `/VAULT=` désigne le même vault ; une
  exécution silencieuse qui désigne un autre vault sans ce commutateur oublie le dossier
  enregistré). Dans les pages, décocher la case des runbooks le retire.
- `/RESETCONFIG` : réinitialise la config et l'index (au lieu de garder).
- `/INDEX` : indexe pendant l'installation. Sans ce commutateur, l'index n'est pas
  construit à ce moment-là.
- `/ENABLEWRITE` : active les outils d'écriture confinés (`_memory`, `_drafts`,
  `_journal`).
- `/DISABLEWRITE` : retire la liste d'autorisation d'écriture de chaque entrée cliente.
  Incompatible avec `/ENABLEWRITE`.
- Sans aucun de ces deux commutateurs, l'installeur ne transmet aucun choix d'écriture
  au setup : chaque entrée cliente conserve l'autorisation d'écriture qu'elle a déjà, et
  une variable utilisateur `DATACRON_WRITE_PATHS` existante reste inchangée, à une exception
  près : quand `/VAULT=` désigne un autre dossier que celui enregistré, la valeur que cet
  installeur avait créée est supprimée après une configuration réussie.
- `/MACHINEWIDEWRITE` : applique aussi la liste d'autorisation d'écriture à
  l'environnement utilisateur. Pris en compte avec `/ENABLEWRITE` ou `/PRESET=team-runbook` ;
  désactiver l'écriture via `/DISABLEWRITE` ou `/PRESET=enterprise-readonly` supprime une
  entrée `DATACRON_WRITE_PATHS` créée par l'installeur.
- `/PRESET=enterprise-readonly` ou `/PRESET=team-runbook` : applique le preset de déploiement
  correspondant pendant la configuration (également sélectionnable sur la page **Type
  d'utilisation**) et enregistre l'état d'écriture effectif dans l'installeur.
  `/PRESET=enterprise-readonly` est incompatible avec `/ENABLEWRITE` et `/MACHINEWIDEWRITE` ;
  `/PRESET=team-runbook` est incompatible avec `/DISABLEWRITE`.

## 6. Désinstaller

Avant de commencer :

1. Ferme Claude et tes autres assistants IA, ainsi que le panneau de contrôle de Datacron.
2. Si tu as collé une ligne Datacron dans les préférences de Claude, supprime-la.

Désinstalle ensuite depuis **Paramètres Windows > Applications**. L'installeur demande **Retirer
Datacron de cet ordinateur ? Vos notes, leur historique et vos sauvegardes restent où ils sont. La
sauvegarde programmée, si vous en avez créé une, s'arrête.** Si Datacron est encore en cours
d'exécution, il prévient d'abord que des fichiers peuvent rester sur l'ordinateur (un retrait
silencieux ne prévient pas). L'opération, dans l'ordre :
retire l'entrée MCP `datacron` de tes clients, retire la tâche de sauvegarde quotidienne
créée par `datacron backup schedule` (tes archives et les réglages de sauvegarde sont
conservés), retire les blocs d'instructions gérés par Datacron, retire `datacron.exe` de ton PATH utilisateur, retire la variable
d'environnement utilisateur `DATACRON_WRITE_PATHS` quand cet installeur l'a créée
(`/MACHINEWIDEWRITE` ou la seconde case d'écriture) et que personne ne l'a modifiée
depuis, puis supprime le programme.
**Ton vault et tes notes ne sont jamais touchés.** Si un assistant était encore ouvert, une partie d'un dossier
`_internal-<version>` peut rester dans le dossier d'installation : supprime-la après un
redémarrage.

## 7. Vérifier

- Depuis Claude, demande un `get_health`, ou
- lance **Datacron Status** au menu Démarrer (ou `datacron status --vault "<vault>"`).

L'installeur inclut ripgrep (voir **Ce qui est installé** plus haut) : tu n'as donc pas à
l'installer toi-même. La ligne `recherche:` de **Datacron Status** (`regex:` quand il parle anglais) indique le backend de recherche
utilisé ; voir [Ai-je besoin de ripgrep ?](faq.md#ai-je-besoin-de-ripgrep-) si elle signale le
balayage intégré.

## 8. Windsurf : la limite des règles globales

Windsurf n'accepte pas plus de 6000 caractères dans son fichier de règles globales. Datacron
installe un bloc compact dédié à Windsurf d'environ 1520 caractères (laissant environ 4470
caractères pour tes propres règles, contre environ 5800 caractères sur les autres clients). Si
tes règles existantes plus ce bloc compact dépassent malgré tout 6000 caractères, l'installeur
enregistre Datacron mais signale que les instructions mémoire n'ont pas pu être installées dans
tous les clients : le fichier de règles de Windsurf reste intact, et les outils Datacron y
fonctionnent toujours. La
[FAQ explique ce qui se passe et comment libérer la place](faq.md#pourquoi-linstallation-du-protocole-mémoire-échoue-t-elle-pour-windsurf-).
