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

1. Télécharge `Datacron-Setup.exe` depuis la page **Releases** du dépôt.
2. Double-clique dessus. L'installation est **par utilisateur** : aucun droit
   administrateur, aucune élévation (UAC).
3. **Choisis ton vault (Single-Vault ou Dual-Vault)** :
   - **Vault de documentation principal** : le dossier de notes Markdown que tu ouvres déjà dans Obsidian.
   - **Vault Mémoire dédié (mode Dual-Vault optionnel)** : laisse ce second champ vide pour tout garder dans un seul dossier, ou choisis un second dossier dédié pour que Datacron y stocke `.datacron/` (index, config, audit) et `_memory/` séparément sans jamais toucher à ton dossier de documentation.
     Lors d'une réinstallation, le champ affiche le Vault Mémoire enregistré par
     l'installation précédente. Le vider est la façon de revenir à un vault unique ;
     sinon le setup conserve le Vault Mémoire que tes entrées clientes nomment déjà.
   - **Dossier des runbooks dans le vault (optionnel)** : laisse vide pour le dossier `_runbooks` par défaut à côté de `_memory`, ou indique un dossier dédié aux runbooks projet.
4. Laisse cochée la case **Indexer ce vault maintenant** pour construire l'index tout de
   suite (recommandé), ou décoche-la pour le faire plus tard.
5. **Choisir un profil de déploiement** (page **Profil de déploiement**, optionnel) : choisis **Configuration personnalisée** pour régler manuellement les droits d'écriture à l'étape suivante, **Enterprise Read-Only** pour la lecture seule certifiée, la durabilité stricte et le [profil essentiel](essential-profile.md) en lecture seule (4 outils : `recall`, `what_changed`, `get_note`, `get_health`), ou **Team Runbook** pour la durabilité stricte avec écritures confinées, les 23 outils standard et des runbooks partagés. Choisir **Enterprise Read-Only** ou **Team Runbook** saute la page d'écriture manuelle et ignore une éventuelle case machine précédente.
6. **Autoriser l'écriture de notes** (facultatif, profil personnalisé) : par défaut, tes assistants IA peuvent
   lire tes notes mais jamais les modifier. À la première installation, les deux cases
   sont décochées ; lors d'une réinstallation, la première case reprend le choix
   enregistré par l'installation précédente. Coche
   **Autoriser mes assistants IA à écrire des notes (dans 3 sous-dossiers dédiés
   uniquement)** pour leur permettre de créer et mettre à jour des notes uniquement dans
   `_memory`, `_drafts` et `_journal` (en mode Dual-Vault, `_memory` est placé dans ton
   Vault Mémoire dédié) ; tout le reste reste intouchable. Coche **Retenir
   cette autorisation pour les assistants IA installés plus tard** pour réutiliser la même
   autorisation avec les assistants ajoutés à l'avenir. Laisser la première case telle
   que tu l'as trouvée conserve l'autorisation actuelle de tes clients ; décocher une case
   cochée la retire. Laisser la seconde case décochée ne modifie pas une autorisation déjà
   mémorisée.
7. Termine. L'installeur ajoute `datacron.exe` à ton **PATH utilisateur**, crée les
   raccourcis du menu Démarrer, puis lance la configuration : il enregistre Datacron
   dans chaque client IA détecté, installe les instructions mémoire globales prises en charge
   et indexe le vault. Cursor affiche encore une étape manuelle dans **Settings > Rules** ;
   Claude Desktop n'a pas de fichier de règles et son chat ne présente pas les instructions
   du serveur au modèle : colle la ligne de démarrage de session affichée par l'installation
   dans tes préférences Claude (voir [mémoire quotidienne](memory-discipline.md)).

Après l'installation, redémarre Claude Desktop (ou ton client) pour qu'il charge le
serveur Datacron.

**Ce qui est installé** (dans `%LOCALAPPDATA%\Programs\Datacron`, sauf si tu as choisi un
autre dossier) :

- `datacron.exe`, le programme lui-même (son dossier est ajouté à ton PATH utilisateur) ;
- `LICENSE.txt`, la licence de Datacron (Apache 2.0), et `THIRD-PARTY-NOTICES.txt`, les
  textes de licence des paquets Python et des bibliothèques natives embarqués dans
  `datacron.exe` ;
- `ripgrep\rg.exe`, l'outil de recherche [ripgrep](https://github.com/BurntSushi/ripgrep)
  officiel que `search_regex` utilise, rangé dans son propre sous-dossier pour ne pas être
  ajouté à ton PATH ;
- `ripgrep\THIRD-PARTY-NOTICES.txt`, les notices de licence de ripgrep et des bibliothèques
  qui y sont liées (dont PCRE2).

La version de ripgrep est épinglée. À la construction de l'installeur, le SHA-256 de l'archive
téléchargée et celui de `rg.exe` extrait sont tous deux comparés à `ripgrep.lock`, et `rg.exe`
doit annoncer la version épinglée. La désinstallation retire tous ces fichiers.

## 2. Le choix du vault

Le vault est **ton dossier de notes** : la source de vérité. En mode Single-Vault,
l'installeur ajoute seulement `.datacron/` ; en mode Dual-Vault, `.datacron/` et `_memory/`
sont placés dans le Vault Mémoire dédié pour que ton dossier de notes principal reste
100 % intact. Si tu pointes vers un dossier qui n'existe pas encore, il est créé.

## 3. Réinstaller (Garder ou Réinitialiser)

Si une configuration Datacron existe déjà dans le vault choisi, l'installeur propose :

- **Garder** (par défaut) : rien n'est écrasé, ta configuration et ton index sont
  conservés, ainsi que l'autorisation d'écriture et la disposition Dual-Vault de tes
  entrées clientes, sauf si tu les modifies sur les autres pages.
- **Réinitialiser** : efface la config (`VAULT.yaml`) et l'index, puis les
  reconstruit. Sont **préservés** : tes notes `.md`, l'identité stable des notes,
  l'historique et le journal d'audit.

Si tu réinstalles en pointant vers un **autre vault**, l'installeur désenregistre
d'abord l'ancien vault de tes clients, pour éviter les entrées fantômes.

## 4. Raccourcis du menu Démarrer

- **Datacron Companion** : ouvre le panneau de contrôle graphique local (`127.0.0.1`) dans ton navigateur pour gérer la topologie des vaults, la recherche, la santé du graphe, la compaction, les clients MCP, l'historique d'audit et les réglages. Le raccourci ne remplit le profil Companion avec le vault de l'installeur que si le profil n'en désigne encore aucun : les vaults choisis dans le panneau sont donc conservés ; pour faire passer le panneau sur un autre vault après une réinstallation, change-le dans **Vaults & Index**. Un raccourci laissé par une version antérieure est réécrit quand tu relances l'installeur. La dernière page de l'installeur propose aussi d'ouvrir le Companion (case décochée). Cette case fait passer le Companion sur le vault que tu viens de choisir quand son profil en désigne un autre ; un profil déjà sur ce vault n'est pas modifié.
- **Datacron Status** : ouvre une console sur l'état du vault, de l'index et de la santé.
- **Datacron Setup** : relance la configuration (par exemple pour réenregistrer un client).

## 5. Installation silencieuse (déploiement)

Pour un déploiement scripté, `/VAULT=` est **obligatoire** en mode silencieux. Passer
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
  (conservé en mise à jour silencieuse seulement si `/VAULT=` désigne le même vault ; le
  vider supprime la valeur de registre HKCU `RunbookVaultRoot`).
- `/RESETCONFIG` : réinitialise la config et l'index (au lieu de garder).
- `/INDEX` : indexe pendant l'installation. Sans ce commutateur, l'index n'est pas
  construit à ce moment-là.
- `/ENABLEWRITE` : active les outils d'écriture confinés (`_memory`, `_drafts`,
  `_journal`).
- `/DISABLEWRITE` : retire la liste d'autorisation d'écriture de chaque entrée cliente.
  Incompatible avec `/ENABLEWRITE`.
- Sans aucun de ces deux commutateurs, l'installeur ne transmet aucun choix d'écriture
  au setup : chaque entrée cliente conserve l'autorisation d'écriture qu'elle a déjà, et
  une variable utilisateur `DATACRON_WRITE_PATHS` existante reste inchangée.
- `/MACHINEWIDEWRITE` : applique aussi la liste d'autorisation d'écriture à
  l'environnement utilisateur. Pris en compte avec `/ENABLEWRITE` ou `/PRESET=team-runbook` ;
  désactiver l'écriture via `/DISABLEWRITE` ou `/PRESET=enterprise-readonly` supprime une
  entrée `DATACRON_WRITE_PATHS` créée par l'installeur.
- `/PRESET=enterprise-readonly` ou `/PRESET=team-runbook` : applique le preset de déploiement
  correspondant pendant la configuration (également sélectionnable sur la page Profil de
  déploiement) et enregistre l'état d'écriture effectif dans l'installeur.
  `/PRESET=enterprise-readonly` est incompatible avec `/ENABLEWRITE` et `/MACHINEWIDEWRITE` ;
  `/PRESET=team-runbook` est incompatible avec `/DISABLEWRITE`.

## 6. Désinstaller

Désinstalle depuis **Paramètres Windows > Applications**. L'opération, dans l'ordre :
retire l'entrée MCP `datacron` de tes clients, retire la tâche de sauvegarde quotidienne
créée par `datacron backup schedule` (tes archives et les réglages de sauvegarde sont
conservés), retire les blocs d'instructions gérés par Datacron, retire `datacron.exe` de ton PATH utilisateur, retire la variable
d'environnement utilisateur `DATACRON_WRITE_PATHS` quand cet installeur l'a créée
(`/MACHINEWIDEWRITE` ou la seconde case d'écriture) et que personne ne l'a modifiée
depuis, puis supprime le programme.
**Ton vault et tes notes ne sont jamais touchés.**

## 7. Vérifier

- Depuis Claude, demande un `get_health`, ou
- lance **Datacron Status** au menu Démarrer (ou `datacron status --vault "<vault>"`).

L'installeur inclut ripgrep (voir **Ce qui est installé** plus haut) : tu n'as donc pas à
l'installer toi-même. La ligne `regex:` de **Datacron Status** indique le backend de recherche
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
