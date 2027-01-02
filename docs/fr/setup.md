# Guide d'installation et de configuration

**Français** | [English](../en/setup.md)

Ce guide t'amène d'un dossier de notes Markdown à un serveur Datacron opérationnel,
branché sur Claude Desktop ou Claude Code. Il complète le [README](../../README.fr.md) et le
[guide utilisateur](user-guide.md). Pour un dépannage par symptôme, consulte les
[questions fréquentes](faq.md).

> Datacron ne modifie jamais tes notes sans que tu l'actives explicitement, et n'envoie
> rien vers un service cloud. Il ajoute un dossier `.datacron/` à côté de tes notes, et au
> périmètre projet, qui est celui par défaut, il écrit aussi la configuration projet de chaque
> client détecté à la racine du vault : `.mcp.json`, `.cursor/mcp.json`,
> `.gemini/settings.json`, `.agents/mcp_config.json`, `.codex/config.toml` ou
> `.vscode/mcp.json`, selon ce qui est installé. Ces fichiers portent des chemins absolus
> propres à la machine. Passer `--scope user` pour les garder hors du vault.

## Parcours guidé (le plus simple)

Une seule commande fait tout - initialisation du sidecar, branchement du client MCP et
construction de l'index :

```bash
datacron setup
```

Par défaut (`--client all`), elle **détecte tous les clients IA installés et enregistre
Datacron dans chacun** : Claude Desktop, Claude Code, Cursor, Gemini CLI, Antigravity,
LM Studio, Codex CLI, Windsurf et VS Code. Chaque config est fusionnée sans écraser les serveurs déjà
présents (JSON ou TOML selon le client). Elle pose des questions avec des valeurs par défaut
(emplacement du vault, client, portée, écriture, durabilité, lecture seule), puis exécute
`init`, enregistre les clients, indexe, et affiche un récapitulatif par client. Un échec
d'indexation est différé et n'annule jamais l'enregistrement des clients.

Elle demande aussi avant deux actions, et la réponse proposée aux deux est **non**, ce qui termine
sans rien écrire :

- créer un dossier de notes, de mémoire, de runbooks ou d'écriture qui n'existe pas. Les
  sous-dossiers par défaut `_memory`, `_drafts`, `_journal` et `_runbooks` sont créés sans question ;
- déplacer tes assistants IA vers un autre dossier, quand tous ceux qu'elle configure en utilisent
  un autre aujourd'hui. Elle nomme les deux dossiers et affiche la commande qui renvoie chaque
  assistant en arrière.

Avec `--yes`, elle crée les dossiers absents et le dit, et elle ne fait que nommer les dossiers quand
les assistants se déplacent. Un script qui lance `setup` sans `--yes` et avec une entrée fermée
s'arrête désormais à ces questions.

Options utiles :

- `datacron setup --yes --vault CHEMIN` - accepte tous les défauts, sans question (installation automatique). `--yes` doit connaître le vault : passe `--vault`, définis `DATACRON_VAULT_ROOT`, ou lance-le depuis un dossier qui contient déjà `.datacron/VAULT.yaml`.
- `datacron setup --scope both` - écrit la config au niveau **utilisateur** et **projet** (défaut) ; `user` ou `project` pour restreindre.
- `datacron setup --vault CHEMIN --client claude-desktop` - cible un seul client précis.
- `datacron setup --vault CHEMIN --client antigravity` - enregistre Antigravity dans ses
  configurations MCP utilisateur et workspace.
- `datacron setup --vault CHEMIN --client lmstudio --scope user` - enregistre LM Studio
  dans sa configuration MCP utilisateur.
- `datacron setup --enable-write --write-path CHEMIN` - active l'écriture sur un sous-dossier explicite ; sans `--write-path`, les défauts sont `<vault>/_memory`, `<vault>/_drafts` et `<vault>/_journal` (ou `<memory-vault>/_memory`, `<vault>/_drafts` et `<vault>/_journal` lorsque `--memory-vault` est défini).
- `datacron setup --vault CHEMIN_DOCS --memory-vault CHEMIN_MEMOIRE` - sépare le vault de documentation utilisateur du vault mémoire Datacron (`.datacron/` et `_memory/` résident dans `CHEMIN_MEMOIRE`).
- `datacron setup --vault CHEMIN_DOCS --single-vault` - ramène une installation Dual-Vault en vault unique : les entrées clientes perdent `DATACRON_MEMORY_ROOT`. Sans cette option, une nouvelle exécution sur le même vault conserve le vault mémoire déjà nommé par son entrée cliente, et une exécution sur un autre vault démarre en vault unique, sauf si `DATACRON_MEMORY_ROOT` est défini dans le shell (voir "Vault mémoire de l'environnement" dans la section 12).
- **Ce qu'une nouvelle exécution fait d'une installation existante** :
  - Quand les clients à configurer n'ont pas encore d'entrée pour le vault, setup regarde les entrées des autres clients installés, et seulement si aucun n'en a, celles laissées par des clients disparus : il reprend leur vault mémoire s'ils nomment tous le même.
  - Quand les entrées utilisent des vaults mémoire différents, ou que certaines sont en vault unique et d'autres en Dual-Vault, chacune garde son organisation, un client sans entrée pour ce vault reste intact et n'est pas enregistré, et `--reset`, `--force` et les modèles d'équipe sont refusés tant que `--memory-vault` ou `--single-vault` ne dit pas quel vault est visé.
  - Un changement de mode qui ferait disparaître des notes mémoire est annoncé par un avertissement ; l'exécution continue.
  - Des racines vault et mémoire imbriquées sont refusées avant toute création de dossier. Un client dont l'entrée contiendrait un montage `DATACRON_EXTRA_READ_VAULTS` qui les recouvre n'est pas écrit et est signalé en échec.
  - L'extrait Claude Code (et le repli Cursor) est construit par-dessus l'entrée déjà présente : le coller conserve ses dossiers d'écriture, son profil d'outils et son mode lecture seule.
  - Avant de modifier un fichier client, setup le copie dans `<nom>.datacron-backup`. Cette première copie n'est jamais écrasée ; les versions suivantes prennent un nom daté, et les cinq plus récentes sont conservées.
  - `.datacron/VAULT.yaml` est copié de la même façon à côté de lui-même avant une modification qui ferait perdre ses commentaires, avant que `--reset` ne le supprime et avant que `--force` (`init` ou `setup`) ne le remplace.
- `datacron setup --enable-write --machine-wide-write` - active aussi explicitement l'allowlist dans l'environnement utilisateur pour les futurs clients.
- `datacron setup --durability strict --read-only` - mode durabilité strict et lecture seule certifiée.
- `datacron setup --preset enterprise-readonly` / `--preset team-runbook` - applique un profil d'entreprise préconfiguré :
  - `enterprise-readonly` : lecture seule certifiée, durabilité stricte et le [profil essentiel](essential-profile.md) en lecture seule (4 outils : `recall`, `what_changed`, `get_note`, `get_health`). Il refuse `--enable-write`, `--write-path`, `--runbook-vault` et `--no-read-only`.
  - `team-runbook` : écriture dans les dossiers par défaut (`_memory`, `_drafts`, `_journal`), durabilité stricte, le profil standard de 23 outils et un dossier `_runbooks` à côté de `_memory`. Il refuse `--read-only` et `--no-write`. En mode Single-Vault, ce dossier `_runbooks` est créé dans le vault.
  - `--durability` et `--tool-profile` (et `--runbook-vault` pour `team-runbook`) remplacent les valeurs du preset ; une relance avec un preset réapplique son profil d'outils.
- `datacron setup --from-template CHEMIN` - applique un gabarit YAML d'équipe versionné, validable via `datacron template validate`.
- `datacron setup --tool-profile essential` - enregistre le [profil essentiel](essential-profile.md) de 5 outils (`standard` revient aux 23 outils). Une nouvelle exécution sans l'option conserve ce que chaque configuration de client contient déjà.
- `datacron setup --no-write` / `datacron setup --no-read-only` - retire une allowlist d'écriture ou un mode lecture seule existant des configs client. Une relance qui ne nomme aucune des deux formes garde ce que chaque config client contient déjà, et le récapitulatif affiche les réglages réellement écrits, conservés compris. Pointer le setup vers un autre vault retire les chemins d'écriture conservés qui sont en dehors. En interactif, les questions écriture et lecture seule proposent par défaut le réglage que contient déjà l'entrée client de ce vault : Entrée le garde, seule une réponse explicite le change.
- `datacron setup --no-index` - saute la construction de l'index.
- `datacron setup --client claude-code` - affiche un snippet de config stdio prêt à coller dans Claude Code.
- `datacron setup --client none` - configure le vault sans écrire ni afficher de config client.
- `datacron setup --protocol` - installe aussi le protocole mémoire dans les instructions des clients détectés ; sans ce flag, la réponse unattended par défaut est non. L'installeur Windows active cette étape automatiquement.

Pour essayer Datacron sur des notes d'exemple d'abord, lance `datacron demo` : il travaille dans
un vault temporaire, montre une écriture confinée, une recherche avec expurgation des secrets, une
mise à jour auditée et une restauration, puis supprime ce vault. Tes notes et les configurations de
tes clients ne sont pas touchées.

Les sections ci-dessous décrivent les **mêmes étapes manuellement**, si tu préfères tout
contrôler pas à pas.

## 1. Prérequis

Avant de commencer, vérifie que tu disposes de :

| Prérequis | Détail |
|---|---|
| Python 3.11+ (inutile avec l'installeur Windows) | `python --version` doit renvoyer 3.11 ou plus. |
| `ripgrep` (recommandé) | Le binaire `rg` dans le `PATH` rend `search_regex` rapide. Sans lui, `search_regex` se rabat sur un balayage plus lent des notes indexées, avec la syntaxe des expressions régulières de Python. L'installeur Windows embarque un binaire ripgrep vérifié (`rg.exe`) dans son dossier d'installation. |
| Un vault Markdown | N'importe quel dossier de fichiers `.md`. Il reste un dossier normal. |
| Un client MCP | Claude Desktop (installeur automatique) ou tout client MCP stdio. |

Vérification rapide de `ripgrep` :

```bash
rg --version
```

Si `rg` n'est pas trouvé, installe-le (`winget install BurntSushi.ripgrep.MSVC` sous
Windows, `apt install ripgrep` / `brew install ripgrep` ailleurs) ou pointe Datacron vers
un binaire précis avec la variable `DATACRON_RIPGREP_PATH`.

## 2. Installation

Choisis une voie :

### Installeur Windows

`Datacron-Setup.exe` installe `datacron.exe` pour ton compte utilisateur, sans Python ni
terminal, et lance le parcours guidé pour toi. Voir [Installation Windows](installation-windows.md) ;
tu peux sauter le reste de cette section.

### Depuis PyPI

Installe-le dans un environnement virtuel ou avec `pipx install datacron` : sous Windows, un
`pip install` simple hors environnement virtuel peut placer `datacron.exe` dans un dossier
Scripts absent de ton `PATH`.

```bash
python -m pip install datacron
```

### Depuis les sources

Depuis un clone du dépôt :

```bash
python -m pip install -e ".[dev]"
```

Pour installer uniquement l'application, sans les outils de développement :

```bash
python -m pip install -e .
```

Une installation Python (PyPI ou sources) expose deux commandes :

- `datacron` - la CLI (init, index, statut, éval, gestion du serveur MCP).
- `datacron-mcp` - l'entrée directe du serveur stdio, utilisée par l'installeur.

Vérifie que la CLI répond :

```bash
datacron --help
```

## 3. Initialiser le vault

`datacron init` crée le sidecar `.datacron/` (index, logs, historique, journal
d'opérations) et un fichier de configuration `VAULT.yaml`.

```bash
datacron init /chemin/vers/vault
```

Sortie attendue :

```text
Initialized Datacron vault at /chemin/vers/vault
  sidecar:    /chemin/vers/vault/.datacron
  config:     /chemin/vers/vault/.datacron/VAULT.yaml
  vault_id:   01J...
```

`datacron init` refuse de s'exécuter (code `2`) quand `DATACRON_MEMORY_ROOT` est défini,
que `DATACRON_VAULT_ROOT` ne l'est pas et que la cible n'est pas ce vault mémoire : la
commande pourrait sinon écrire la configuration du vault mémoire de l'environnement.
Supprime `DATACRON_MEMORY_ROOT`, définis `DATACRON_VAULT_ROOT` sur le vault auquel il
appartient, ou utilise `datacron setup` avec `--memory-vault` ou `--single-vault`.

Si un `VAULT.yaml` existe déjà, `init` le laisse intact ; utilise `--force` pour le
réécrire. Le fichier précédent est d'abord copié à côté sous le nom
`VAULT.yaml.datacron-backup` (les copies suivantes portent une date), et la commande nomme la
copie. S'il ne peut pas être copié, il reste tel quel. La commande crée le dossier du vault s'il n'existe pas encore.

## 4. Construire l'index

L'index FTS5 est ce qui permet la recherche BM25. Construis-le une première fois :

```bash
datacron index --vault /chemin/vers/vault
```

- `datacron index` est **incrémental** : il ignore les notes inchangées (gate sur mtime),
  re-découpe les notes modifiées et supprime les notes disparues.
- `datacron reindex` reconstruit un index complet dans une base séparée, la valide
  (hash + SQLite), puis la bascule atomiquement sur l'index vivant. À utiliser si l'index
  paraît incohérent ou est signalé comme endommagé : l'ancien index n'a pas besoin d'être
  lisible. Ferme d'abord tes assistants IA. `datacron index` et `datacron status` nomment cette
  commande pour un index endommagé (voir [Dépannage](#dépannage)).

À noter : le serveur MCP répare aussi l'index à la lecture, donc un `index` manuel n'est
strictement nécessaire que pour le premier peuplement ou après un gros changement hors ligne.

Une note qui n'a pas pu être lue, ou dont le contenu est invalide, est nommée sur une ligne
d'avertissement après le résultat de `index` et de `reindex` ; la commande réussit quand même. Les
deux commandes suppriment aussi les bases temporaires qu'une reconstruction interrompue a laissées
il y a plus d'un jour, sauf en mode lecture seule.

## 5. Vérifier l'état

```bash
datacron status --vault /chemin/vers/vault
```

Sortie type :

```text
Datacron 2026.0714.00
  vault_root: /chemin/vers/vault
  initialized: yes
  vault_id:   01J...
  created:    2026-07-14T...
  notes:      312
  index:      built (312 notes, 1450 chunks) (/chemin/vers/vault/.datacron/index/datacron.db)
  regex:      ripgrep (rg)
  log file:   ~/.datacron/logs/datacron_20260714.log
```

Avec `DATACRON_LANG=fr`, les libellés sont en français (`initialisé`, `id vault`, `créé`,
`recherche`, `journal`) ; `vault_root` ne change pas.

Si `initialized: no` (`initialisé: non`) apparaît, lance la commande que `status` affiche sous cette
ligne : `datacron init`, ou `datacron setup` avec un vault mémoire séparé. Quand elle n'affiche
aucune commande, ne lance pas `init` : le vault mémoire est absent ou tes assistants IA le gardent
ailleurs, ou le fichier de réglages d'un assistant est illisible (répare d'abord le fichier qu'elle
nomme). Un dossier qui n'existe pas est signalé absent, avec le code de sortie `2`. `status` vérifie
aussi les pages du fichier d'index, sans y écrire ; un dégât à l'intérieur même de l'index plein
texte n'est trouvé que par `datacron doctor`. Si `index: not built` ou `empty`, relance `datacron
index`. Quand ripgrep est introuvable, la ligne `regex:` affiche `indexed fallback - ripgrep not
found (rg)` (`recherche:` suivi de `repli sur l'index - ripgrep introuvable (rg)` en français) et
indique comment corriger.

## 6. Brancher un client MCP

### Claude Desktop (installeur automatique)

```bash
datacron mcp install --client claude-desktop --vault /chemin/vers/vault
```

La commande écrit l'entrée serveur dans la configuration de Claude Desktop et fixe
l'allowlist de lecture sur le vault. Elle ne peut pas nommer un vault mémoire séparé : pour cette
disposition, lance `datacron setup --client claude-desktop --scope user --vault V --memory-vault M`. **Redémarre Claude Desktop** pour que le changement
prenne effet. La commande `mcp install` ne vise que `claude-desktop` ; pour enregistrer
Datacron dans **tous** les clients détectés d'un coup, utilise plutôt `datacron setup`
(voir "Parcours guidé" plus haut).

Pour cibler un fichier de configuration précis (test, install non standard) :

```bash
datacron mcp install --client claude-desktop --vault /chemin/vers/vault --config-path /chemin/config.json
```

### Claude Code ou autre client stdio

Les clients qui savent lancer un serveur MCP stdio peuvent utiliser directement l'une des
deux entrées :

```bash
datacron mcp serve --vault /chemin/vers/vault
```

ou l'entrée script, qui lit le vault depuis `DATACRON_VAULT_ROOT` :

```bash
DATACRON_VAULT_ROOT=/chemin/vers/vault datacron-mcp
```

Déclare cette commande dans la configuration MCP du client. Le serveur lit les messages
JSON-RPC sur stdin et répond sur stdout ; les logs partent dans le fichier de log, jamais sur
stdout (réservé au protocole).

Antigravity est détecté uniquement par son profil actif `~/.gemini/antigravity`. Sa
configuration MCP utilisateur est `~/.gemini/config/mcp_config.json` ; sa configuration
projet est `<vault>/.agents/mcp_config.json`. Les deux utilisent l'objet racine standard
`mcpServers`. Une configuration utilisateur existante mais vide est traitée comme une
nouvelle configuration, tandis que les entrées autres que Datacron sont préservées.

LM Studio est détecté uniquement depuis son vrai dossier de profil `~/.lmstudio`. Il possède
seulement le scope utilisateur et cible `~/.lmstudio/mcp.json`, avec le même objet racine
`mcpServers`. Un scope projet demandé ne produit aucune cible LM Studio. L'installation et
la désinstallation préservent tous les autres serveurs et réglages racine.

### Installer le protocole mémoire côté client

Le branchement MCP expose les outils et transmet déjà le champ standard MCP `instructions`.
Le bloc de protocole natif renforce ce comportement dans les clients qui possèdent leur
propre fichier de règles : recherche d'abord, lecture de `_memory/INIT.md`, persistance
proactive des faits durables confirmés, jamais de spéculation. Installe-le dans tous les
clients détectés :

```bash
datacron protocol install --client all
```

Vérifier la version du contrat avec `datacron protocol status --client all --scope user`.
Voir [la discipline mémoire](memory-discipline.md) pour la mise à jour, la reconnexion
et le suivi des personnes et engagements.

Ou cible `claude-code`, `cursor`, `gemini-cli`, `antigravity`, `codex-cli`, `windsurf` ou
`vscode`. Datacron installe automatiquement les règles globales de Claude Code, Gemini CLI,
Codex, Windsurf et VS Code. Antigravity est limité au scope projet : la commande
`--client antigravity --scope project` gère le bloc marqué dans `<projet>/GEMINI.md` et
n'écrit aucun fichier d'instructions global utilisateur. Cursor demande encore un
copier-coller dans
**Settings > Rules**, car ses règles utilisateur globales ne sont exposées que dans
l'interface. Claude Desktop n'a pas non plus de fichier de règles, et son chat ne présente
pas les instructions du serveur MCP au modèle : `datacron protocol install --client
claude-desktop` affiche la ligne de démarrage de session à coller dans tes préférences
Claude, et `protocol status` le signale en `manual`.

LM Studio est volontairement absent de la liste des clients du protocole. Sa documentation
officielle ne définit aucun fichier d'instructions globales, donc Datacron configure seulement
son entrée de serveur MCP.

Datacron écrit uniquement entre les marqueurs
`<!-- datacron:protocol:begin -->` et `<!-- datacron:protocol:end -->`; une nouvelle
installation remplace ce bloc et préserve le reste du fichier. La règle VS Code est un
fichier dédié avec `applyTo: "**"`. Datacron refuse l'écriture si son ajout ferait dépasser
la limite globale de 6 000 caractères de Windsurf. Pour retirer les règles gérées par
Datacron :

```bash
datacron protocol uninstall --client all
```

## 7. Variables d'environnement

| Variable | Défaut | Rôle |
|---|---|---|
| `DATACRON_VAULT_ROOT` | non définie | Fallback après `--vault` ; le répertoire courant n'est accepté que s'il contient `.datacron/VAULT.yaml`. |
| `DATACRON_MEMORY_ROOT` | non définie | Racine optionnelle du vault mémoire dédié ; héberge `.datacron/` et `_memory/` en laissant `DATACRON_VAULT_ROOT` intact. |
| `DATACRON_EXTRA_READ_VAULTS` | vide | Montages secondaires optionnels en lecture seule (`prefix=chemin` séparés par le séparateur OS ou objet JSON). Chaque préfixe devient un dossier de premier niveau du vault et l'emporte sur un dossier docs du même nom, comparé sans tenir compte de la casse : ce dossier docs sort du parcours, de l'index et de la recherche tant que le montage est configuré (ses fichiers restent sur le disque), même quand le chemin du montage n'existe pas. Le serveur journalise un avertissement au démarrage pour un tel dossier masqué et pour un chemin de montage qui n'est pas un dossier existant. Un montage qui contient la racine du vault, la racine mémoire ou un autre montage, ou qui se trouve à l'intérieur, est refusé. |
| `DATACRON_READ_PATHS` | vide | Allowlist de lecture ; l'installeur la fixe au vault (et au vault mémoire s'il est configuré). |
| `DATACRON_WRITE_PATHS` | vide | Allowlist d'écriture ; **vide = écriture désactivée**. |
| `DATACRON_READ_ONLY` | `false` | `true` démarre le serveur en lecture seule certifiée : tous les outils d'écriture sont retirés. Voir [Santé opérationnelle](operational-health.md#mode-lecture-seule-certifié). |
| `DATACRON_DURABILITY` | `best-effort` | `strict` refuse les écritures quand le système de fichiers ne peut pas garantir un vidage durable du répertoire. Voir [Santé opérationnelle](operational-health.md#mode-de-durabilité). |
| `DATACRON_LOG_DIR` | `~/.datacron/logs` | Dossier des fichiers de log quotidiens. |
| `DATACRON_RUNBOOK_VAULT` | `_runbooks` à côté de `_memory` | Dossier qui contient les runbooks, un sous-dossier par projet ; demandé par le setup interactif, écrit par `datacron setup --runbook-vault`. Seule la capture de runbook y écrit. Depuis un terminal qui ne la définit pas, `datacron doctor --runbook-vault <chemin>` vérifie le même dossier que le serveur. Voir [Runbooks](runbooks.md#configurer-le-vault-runbooks). |
| `DATACRON_MAX_RESULT_COUNT` | `20` | Nombre max de résultats retournés. Les pages de `list_notes` vont jusqu'à 100, sauf si cette valeur est réglée sous le défaut. |
| `DATACRON_MAX_RESULT_TOKENS` | `8000` | Budget token des résultats de recherche. |
| `DATACRON_REPAIR_MIN_INTERVAL_SECONDS` | `30` | Intervalle minimal entre les sweeps repair-on-read ; `0` = chaque lecture. |
| `DATACRON_VAULT_LOCK_TIMEOUT_SECONDS` | `5.0` | Secondes d'attente d'un verrou du vault tenu par un autre processus d'écriture, avant d'abandonner ; une écriture refuse alors avec `vault_lock_busy` et peut être relancée. |
| `DATACRON_GET_NOTE_MAX_TOKENS` | `25000` | Budget de `get_note(format="full")`. |
| `DATACRON_MAX_READ_RESPONSE_CHARS` | `131072` (minimum `4096`) | Plafond du JSON de `get_note` et `list_notes`, métadonnées et échappement compris. |
| `DATACRON_SESSION_CONTEXT_SECTIONS` | `{}` (aucune section) | objet JSON associant les notes aux chemins de titres des [extraits d'orientation](note-sections.md) ; `{}` conserve la lecture de la première page. |
| `DATACRON_CHUNK_MAX_TOKENS` | `1024` | Taille cible max des chunks. |
| `DATACRON_RIPGREP_PATH` | `rg` | Binaire ripgrep. Ordre de recherche : une valeur explicite autre que `rg`, puis la copie livrée par l'installeur Windows, puis le PATH. Une valeur vide et un `rg` explicite signifient tous deux la recherche automatique. Un chemin absolu est la forme fiable : un client MCP ne transmet pas son propre PATH au serveur qu'il démarre. |
| `DATACRON_REGEX_FALLBACK_TIMEOUT_SECONDS` | `10.0` | Budget d'un balayage complet du repli indexé, utilisé seulement quand ripgrep est absent. |
| `DATACRON_REGEX_FALLBACK_MAX_PATTERN_LENGTH` | `512` | Longueur maximale de motif acceptée par le repli indexé. |
| `DATACRON_TOOL_DESCRIPTION_PROFILE` | `standard` | Profil de description : `standard` ou `compact` en opt-in. |
| `DATACRON_TOOL_PROFILE` | `standard` | Profil d'outils : `standard` (23 outils) ou `essential` en opt-in (5 outils, voir le [profil essentiel](essential-profile.md)). Une valeur inconnue empêche le démarrage. |
| `DATACRON_LANG` | `en` | Langue de l'aide et des messages de la ligne de commande : `fr` (aussi `fr_FR`, `fr_FR.UTF-8`) pour le français, toute autre valeur retombe sur l'anglais avec un avertissement sur stderr. La sortie `--json` et les messages MCP ne sont pas concernés. Le Companion garde la langue qui y a été choisie ; cette variable n'y compte que tant que son profil n'en désigne aucune (voir [Langue du Companion](user-guide.md#langue-du-companion)). |
| `DATACRON_POLICY_FILE` | non définie | Chemin explicite vers le fichier de politique système verrouillée `policy.yaml` ; fusionne au plafond de sécurité le plus strict champ par champ lorsqu'une politique OS existe déjà. Voir [Frontière de sécurité](security-boundary.md). |
| `DATACRON_BLOCK_SECRET_WRITES` | `false` | Garde d'écriture optionnelle qui refuse avant commit les écritures unitaires (journalisées ou non), lots `apply_organization_manifest` et `runbook_capture` (`source` inclus) dont la note résultante contient un identifiant à haute confiance qu'elle ne contenait pas déjà ; les notes d'un manifeste sont vérifiées en entier, son `VAULT.yaml` est comparé au fichier actuel. |

Les listes de chemins utilisent le séparateur de l'OS : `:` sous Unix, `;` sous Windows.

Le profil `compact` renforce uniquement le déclencheur d'usage de `search_text` pour les petits
modèles de langage. Les noms, schémas, annotations, handlers et contrôles d'accès restent
inchangés. Les clients MCP peuvent mettre `tools/list` en cache ; redémarre le serveur et le client
après un changement de profil. Le setup guidé ne persiste pas cet opt-in : configure-le
explicitement dans l'environnement du processus ou de l'utilisateur.

## 8. Activer l'écriture (optionnel)

Les outils d'écriture sont **désactivés par défaut**. Sans `DATACRON_WRITE_PATHS`, ils
renvoient une erreur claire et ne créent aucun fichier. Pour autoriser l'écriture sur un
sous-dossier précis :

```powershell
$env:DATACRON_VAULT_ROOT = "C:\Notes"
$env:DATACRON_READ_PATHS = "C:\Notes"
$env:DATACRON_WRITE_PATHS = "C:\Notes\_memory;C:\Notes\_drafts;C:\Notes\_journal"
datacron mcp serve --vault C:\Notes
```

L'écriture reste confinée à `DATACRON_WRITE_PATHS`, atomique (fichier temporaire +
`os.replace`), historisée par contenu avant modification, et auditée. Garde une règle
**single-writer** : l'écriture concurrente multi-machines n'est pas supportée.

### Allowlist d'écriture pour tout le poste

Le setup guidé propose un opt-in séparé et explicite pour appliquer l'allowlist résolue à
l'environnement utilisateur. Sous Windows, il écrit `DATACRON_WRITE_PATHS` dans
`HKCU\Environment` puis diffuse `WM_SETTINGCHANGE` pour les futurs processus. Si une valeur
existe déjà, le setup l'affiche et demande de la conserver ou de la remplacer ; il ne fusionne
jamais silencieusement les valeurs. Les clients MCP déjà ouverts doivent tout de même être
redémarrés.

Sous Unix, le setup ne modifie aucun dotfile. Il affiche une ligne
`export DATACRON_WRITE_PATHS=...` à copier dans le profil shell adapté. Un vault sur un chemin
UNC/réseau ou dans un dossier de synchronisation connu déclenche aussi le rappel qu'un seul
writer peut être actif.

Détails et garanties : [Frontière de sécurité](security-boundary.md).

## 9. Intégrité (optionnel)

Pour surveiller la corruption silencieuse de l'index et des notes, initialise les
sentinelles d'intégrité puis lance une passe de scrub :

```bash
datacron scrub-init --vault /chemin/vers/vault
datacron scrub --vault /chemin/vers/vault
```

`scrub` est résumable et en mode alerte seule ; il sort en code 2 si des anomalies sont
détectées. Voir [Scrubber d'intégrité](integrity-scrubber.md) et
[Santé opérationnelle](operational-health.md).

## 10. Organisation (optionnel)

Un vault peut déclarer où ses notes appartiennent et comment elles sont nommées, dans un
bloc `organization` de `.datacron/VAULT.yaml`. Sans ce bloc, rien ne change : la
fonctionnalité est entièrement facultative. Les tags et les dossiers viennent de ton vault,
Datacron n'en fournit aucun.

```yaml
organization:
  scope: knowledge
  rules:
    - tag: kind/meeting
      folder: knowledge/meetings
      naming: "{iso_date}-{slug}"
```

Mesure ensuite l'écart entre le vault et cette déclaration :

```bash
datacron reorganize --vault /chemin/vers/vault --dry-run
```

`reorganize` est en lecture seule : il ne déplace, ne renomme et ne réécrit jamais une note.
Il sort en code 1 quand il trouve des écarts, ce qui n'est pas une erreur. Voir
[Organisation du vault](organization.md).

## 11. Vérification finale

Depuis ton client MCP (Claude), demande un appel à `get_health` : il renvoie l'état réel
de fraîcheur de l'index, d'intégrité, de checksum, de durabilité et des invariants. Si tout
est vert et que `list_notes` renvoie tes notes, l'installation est opérationnelle.

Pour la suite, passe au [guide utilisateur](user-guide.md).

## 12. Datacron Companion, migration Dual-Vault et maintenance CLI

- **Panneau de contrôle graphique (`datacron companion`)** : ouvre un panneau de contrôle local dans une fenêtre de navigateur, servi sur `127.0.0.1` uniquement. Il compte 9 onglets : Accueil, Vaults & Index, Recherche, Graphe & Mémoire, Clients MCP, Historique & Audit (avec export JSON et CSV), Boîte de réception mémoire, Diagnostics (avec le panneau Chiffres de ce vault) et Réglages. L'interface passe de l'anglais au français sans redémarrage. L'archivage des anciennes notes de journal respecte les plafonds `policy.yaml`. La façon dont le panneau protège son serveur HTTP local est décrite dans la [frontière de sécurité](security-boundary.md). `--vault` et `--memory-vault` sont enregistrés dans le profil Companion avant le démarrage (un dossier qui n'existe pas est refusé avec le code de sortie `2`, et rien n'est enregistré) ; `--vault` sans `--memory-vault` est un choix Single-Vault et efface le vault mémoire enregistré. `--preset-vault` (ce que passe le raccourci du menu Démarrer de Windows, avec `--memory-vault` en Dual-Vault) ne fait que remplir un profil qui ne désigne encore aucun vault : un vault choisi dans le Companion est conservé au lancement suivant. Il ne se combine pas avec `--vault`. Avec `--switch-to-preset` (ce que passe la dernière page de l'installeur), un vault enregistré différent est aussi remplacé ; un profil déjà sur ce vault garde tout, vault mémoire compris. `--preset-language en` ou `fr` (ce que les deux passent, avec la langue de l'installeur) est la langue du panneau tant que son profil n'en désigne aucune. Un profil invalide est refusé plutôt que remplacé : le panneau nomme le fichier endommagé et demande confirmation avant qu'un enregistrement le remplace.
  ```bash
  datacron companion --vault /chemin/vers/vault
  ```
- **La page Accueil du panneau** : une phrase dit si Datacron est prêt, et le bouton mis en avant est l'étape suivante. **Retrouver mes notes depuis une copie** remet les notes d'une copie d'urgence, d'une sauvegarde ou d'une copie verrouillée dans un nouveau dossier (voir [Sauvegarde, export et import](backup-and-transfer.md#retrouver-tes-notes-depuis-une-copie)). **Relire** ouvre les changements qui t'attendent (voir le [guide utilisateur](user-guide.md#relire-ce-qui-a-été-écrit--la-boîte-de-réception-mémoire-du-companion)). La carte Sauvegarde donne l'état de la sauvegarde et ses archives (voir [Sauvegarde, export et import](backup-and-transfer.md#5-les-voir-dans-le-companion)).
- **Diagnostics, Réglages et déplacement de la mémoire** : **Diagnostics** donne un verdict, puis la liste **À faire**, garde les vérifications réussies dans une liste repliée et montre les **Chiffres de ce vault**. **Réglages** emploie des noms simples ; les mots de même sens (JSON) et l'empreinte du fichier de réglages sont sous **Avancé : mots de même sens, détails du fichier**. **Dossiers que Datacron laisse de côté** prend des noms de dossiers seulement, pas des chemins. Pour déplacer la mémoire de l'IA dans son propre dossier depuis le panneau, ouvre **Déplacer la mémoire de l'IA dans son propre dossier (avancé)** sur la page **Vaults & Index** ; **Supprimer les originaux** n'y apparaît que quand la mémoire a son propre vault.
- **CLI de diagnostics de parc, statistiques et gouvernance CI** : exécuter `datacron doctor` (`--json`, `--support-bundle <fichier.json>`), `datacron stats --json`, `datacron demo`, `datacron scan-secrets` (`--format text|json|sarif`), `datacron check` (`--format text|json|sarif`, `--strict`), `datacron policy validate|show|schema`, `datacron template validate|schema`, `datacron audit export --format json|csv` et `datacron glossary import <fichier>`. Voir le [Guide d'adoption en entreprise](enterprise-adoption.md).
- **Migration atomique Single-Vault vers Dual-Vault (`datacron migrate-memory`)** : copie `.datacron/`, `_memory/` et `_runbooks/` (s'il existe) depuis un vault unique existant vers un vault mémoire dédié sous contrôle de `policy.yaml` (`force_read_only`, `allowed_write_roots`), vérifie chaque fichier copié par SHA-256, reconstruit l'index FTS5 sur les deux racines et reconfigure les clients MCP détectés (`--client all --scope user` par défaut ; `--client none` les laisse inchangés). Les copies sources sont conservées, sauf si tu passes `--cleanup-source`. Même dans ce cas, elles restent en place quand l'écriture de la configuration d'un client échoue, ou quand la commande `datacron-mcp` est introuvable : la commande signale l'erreur et se termine avec le code 1. Elles sont aussi conservées, avec le code 1, tant qu'une configuration de client trouvée sur cet ordinateur utilise encore le vault de documentation pour sa mémoire, ou ne peut pas être vérifiée : la commande nomme chacune d'elles. Un client non détecté, ou sans configuration pour la portée choisie, ne compte pas en soi comme un échec, et un avertissement ne s'affiche que s'il n'y a aucune configuration de client à écrire. `--enable-write` / `--no-write` fixent la liste d'écriture autorisée des clients reconfigurés ; omis, chaque client garde, pour chaque portée, ses propres dossiers d'écriture (ceux qui ont été déplacés pointent vers le vault mémoire) et son mode lecture seule ; un client sans entrée pour ce vault est enregistré sans dossier d'écriture.

  **Arrête d'abord les clients MCP et les serveurs Datacron en cours d'exécution** : une écriture faite pendant la copie n'est pas reportée. Ensuite, redémarre les clients, vérifie qu'ils lisent le vault mémoire, puis supprime la source avec `--cleanup-only` (voir plus bas). Supprimer à la main `.datacron/`, `_memory/` et `_runbooks/` du vault de documentation ne vérifie rien. Avec `--client none`, lance `datacron setup --memory-vault ...` pour diriger les clients vers le nouvel emplacement.

  La suppression de la source (`--cleanup-source` ou `--cleanup-only`) la met d'abord de côté et compare chaque fichier de `_memory/` et `_runbooks/` au vault mémoire. Un fichier modifié ou apparu entre-temps fait remettre la source en place, et l'avertissement le nomme. La commande sort avec le code 1 dès que `--cleanup-source` était demandé et que la source reste. Une nouvelle exécution retire aussi du vault mémoire les copies de notes renommées ou supprimées depuis dans la source, seulement si elles contiennent encore les octets copiés : elles sont déplacées dans `.datacron/backups/` du vault mémoire, jamais supprimées, et rien n'est déplacé quand la source ne contient aucun fichier mémoire. La migration et le nettoyage sont refusés tant qu'un dossier `.datacron/migration-tombstone-*` de la source contient des notes ; remets-les d'abord en place, comme le message l'indique. Après une copie interrompue, le nettoyage n'accepte que les fichiers que le vault mémoire contient réellement. `--cleanup-only` refuse aussi quand le vault mémoire ne contient aucun fichier mémoire alors que la source en contient, et signale par un avertissement les notes de la source que le vault mémoire n'a plus. Quand la copie a été faite par la version 2026.1214.00 ou une version antérieure, une note renommée ou supprimée dans le vault mémoire fait refuser `--cleanup-only`, qui la liste : redonne-lui son ancien nom, ou copie le fichier source listé au même chemin dans le vault mémoire, lance le nettoyage, puis renomme-la ou supprime-la de nouveau. Ne relance pas la migration complète pour une note renommée : elle recopierait l'ancien nom à côté du nouveau.

  Pour supprimer plus tard la source conservée sans recopier, lance `datacron migrate-memory --vault ... --memory-vault ... --cleanup-only` : il vérifie les `_memory/` et `_runbooks/` sources par rapport au vault mémoire (ou au manifeste de copie), puis supprime les `.datacron/`, `_memory/` et `_runbooks/` sources. Il refuse, sans rien supprimer, tant qu'une configuration de client trouvée sur cet ordinateur utilise encore la source. Le contrôle lit la configuration utilisateur de chaque client pris en charge, à son emplacement par défaut, et la configuration de projet présente dans ce vault ; il ne voit pas la configuration des autres projets (y compris les entrées par projet de `~/.claude.json`), des autres comptes ni des autres ordinateurs, ni un script qui démarre Datacron sans que l'entrée du client le nomme ou contienne une variable `DATACRON_*`. Il ne modifie aucun client et ne se combine ni avec `--cleanup-source`, ni avec `--client`, `--scope` ou les options d'écriture.
  ```bash
  datacron migrate-memory --vault /chemin/vers/docs --memory-vault /chemin/vers/memoire
  ```
- **Santé du graphe et intégrité des liens (`datacron graph-health`)** : analyse le vault (ainsi que le vault mémoire et les vaults secondaires montés) pour signaler les wikilinks cassés, les notes orphelines hors journal, les notes pivots (hubs) et les liens inter-vaults. La commande dit aussi combien de notes elle n'a pas pu lire. `--json` donne ce nombre dans `unreadable_note_count`, les liens qui nomment une de ces notes dans `unverified_link_count` (ils ne comptent pas comme cassés), et le motif dans `identity_error` quand un fichier d'identités de notes est endommagé. Un `VAULT.yaml` qui ne se charge pas termine la commande avec le code de sortie `2`. Le vault se donne avec `--vault` (ou en argument positionnel) :
  ```bash
  datacron graph-health --vault /chemin/vers/vault --json
  ```
- **Compaction intelligente de la mémoire (`datacron compact-memory`)**, appelée **Archiver les anciennes notes de journal** dans le Companion : applique les plafonds `policy.yaml` (`force_read_only`, `allowed_write_roots`) et consolide les notes `_memory/journal/` plus anciennes que `--older-than-days` (défaut `30`) en digests mensuels (`_memory/archive/journal-YYYY-MM.md`) en préservant les wikilinks. Seules les notes de ce dossier sont archivées, et un aperçu n'en propose pas d'autres ; le nombre de notes remplacées porte sur tout le dossier `_memory`. `_memory` est celui du vault mémoire quand il y en a un. Quand il n'y a rien à archiver, le Companion le dit et nomme ce dossier. Avec `--apply`, chaque journal source compacté reçoit les tags `archive/compacted` et `memory/archive` et un champ `compacted_into` qui nomme son digest ; son `status` n'est pas modifié. Un mois dont le digest ne peut pas être écrit (digest illisible ou qui n'est pas en UTF-8, frontmatter impossible à lire ou à modifier en place, secret probable sous `block_secret_writes`, règle de secret personnalisée qui ne peut pas vérifier le texte à temps sous ce même réglage, ou `_memory/archive` qui est un fichier) reste tel quel et les mois suivants sont traités. Il en va de même d'un mois dont le digest change pendant l'exécution, avant d'être écrit. Une note de journal illisible, ou dont le frontmatter ne peut pas être lu ou modifié, est ignorée aussi, de même qu'une note qui change ou disparaît pendant que son mois est écrit, ou dont le digest ne contient plus le texte, ou ne peut pas être relu pour le montrer, au moment de la marquer. Les notes et les digests modifiés à la main avant l'exécution sont archivés ou complétés normalement. L'aperçu liste les mêmes entrées, avec le motif, sauf celles qui n'arrivent que pendant une exécution. `--apply` sort avec le code `3` quand il a ignoré quelque chose (résultat partiel ; une note ignorée donnait auparavant `0`). Quand les notes ont été archivées mais que le fichier de l'index de recherche était utilisé, endommagé ou impossible à écrire, la commande affiche quand même le rapport, dit que les notes sont à jour mais pas l'index, et sort avec le code `1`, même si elle a ignoré quelque chose. Un `VAULT.yaml` qui ne se charge pas termine la commande avec le code de sortie `2`. `--json` donne ces entrées dans `skipped_notes` ; `candidate_journals` et `digests_planned` ne contiennent rien de ce qui s'y trouve, à une exception près : un digest qui a perdu son texte, ou qui n'a pas pu être relu, après le marquage de ses notes figure dans `skipped_notes` et dans `digests_planned`. Après `--apply`, `digests_planned` ne contient que les digests écrits. Le vault se donne avec `--vault` (ou en argument positionnel) :
  ```bash
  datacron compact-memory --vault /chemin/vers/vault --older-than-days 30 --dry-run
  datacron compact-memory --vault /chemin/vers/vault --older-than-days 30 --apply
  ```
- **Configuration versionnée sous CAS (`datacron config get` / `datacron config set`)** : lit et met à jour atomiquement `.datacron/VAULT.yaml` ou, avec `--target companion`, le profil Companion `companion.json`, sous Compare-And-Swap (`--expected-hash` ou `--expect-absent`). `config set` n'écrit que les clés dont la valeur change, par-dessus le contenu existant du fichier ; il ne réécrit jamais les valeurs par défaut. Quand rien ne change, le fichier n'est pas réécrit. Un fichier illisible ou invalide, un fichier vide compris, est refusé (code `6`) au lieu d'être remplacé par les valeurs par défaut : corrige-le, ou passe `--reset-invalid` pour repartir des valeurs par défaut et des valeurs fournies. Les commentaires ne sont pas repris dans un `VAULT.yaml` réécrit : un fichier qui en contient, ou un fichier invalide remplacé avec `--reset-invalid`, est d'abord copié à côté sous le nom `VAULT.yaml.datacron-backup` (les copies suivantes portent une date), sauf s'il est vide, et la commande nomme la copie (`previous_copy`, le chemin complet, avec `--json`). Un `--vault` inexistant est refusé (code `2`). Les valeurs se donnent avec exactement une des options `--values-json` (en ligne) ou `--values-file` (un fichier contenant l'objet JSON) ; en donner deux ou aucune est une erreur d'usage (code `2`). Un fichier de valeurs absent, lien symbolique, non ordinaire, de plus de 1 Mio, qui n'est pas du JSON, pas un objet JSON, ou qui ne se décode pas est refusé (code `6`). Les erreurs de lecture et de décodage nomment le fichier et n'affichent jamais son contenu ; une erreur JSON donne la position de l'analyseur, comme avec `--values-json`. Encodages acceptés : UTF-8 avec ou sans BOM, ou UTF-16 avec BOM (ce qu'écrit Windows PowerShell 5.1 avec `>` ou `Out-File`) ; l'UTF-32 est refusé. Il n'y a pas de forme par entrée standard (`--values-file -`) : Windows PowerShell 5.1 envoie le texte à un programme natif via `$OutputEncoding`, qui vaut ASCII par défaut et remplace silencieusement les accents par `?`.

  Windows PowerShell 5.1 retire les guillemets doubles d'un argument passé à un programme natif : `--values-json '{"a":1}'` arrive sous la forme `{a:1}` et échoue. Utilise plutôt `--values-file` (PowerShell 7.3 et suivants conservent les guillemets pour un `.exe` ordinaire quand `$PSNativeCommandArgumentPassing` vaut `Standard` ou `Windows`, la valeur par défaut sous Windows, et en 5.1 une valeur en ligne peut aussi s'échapper ainsi : `'{\"a\":1}'`) :
  ```bash
  datacron config get --vault /chemin/vers/vault --json
  datacron config set --vault /chemin/vers/vault --expected-hash sha256:... --values-json '{"excluded_folders":[".git"]}'
  datacron config set --target companion --values-json '{"ui_language":"en"}'
  ```
  ```powershell
  Set-Content -Path values.json -Encoding utf8 -Value '{"excluded_folders":[".git"]}'
  datacron config set --vault C:\chemin\vers\vault --values-file values.json
  '{"ui_language":"en"}' > values.json
  datacron config set --target companion --values-file values.json
  ```
- **Vault mémoire de l'environnement** : `DATACRON_MEMORY_ROOT` appartient au vault que nomme `DATACRON_VAULT_ROOT`. Une commande lancée sur un autre vault l'ignore, ainsi que `DATACRON_EXTRA_READ_VAULTS` et les entrées de `DATACRON_WRITE_PATHS` hors de ce vault (un avertissement nomme le vault mémoire), et travaille en vault unique ; passe `--memory-vault` pour lui donner un vault mémoire dédié. Quand `DATACRON_VAULT_ROOT` n'est pas défini, le vault mémoire reste utilisé pour un `--vault` explicite, pour `mcp serve`, `datacron-mcp` et pour un vault trouvé depuis le dossier courant, à chaque fois avec un avertissement qui le nomme ; un `--vault` explicite (et `mcp serve --vault`) sur un vault qui possède son propre `.datacron/VAULT.yaml` est refusé (code `2`) tant que tu ne passes pas `--memory-vault` ou ne définis pas `DATACRON_VAULT_ROOT` (`datacron setup` accepte aussi `--single-vault`). `datacron setup` applique le même avertissement et refuse `--force` et `--reset` sur un vault mémoire hérité ainsi (code `2`) : passe `--memory-vault` explicitement, passe `--single-vault`, ou supprime la variable. Le code qui construit ses réglages à partir d'une racine de vault, comme l'initialisation d'un vault, n'hérite jamais du vault mémoire de l'environnement. Le Companion applique `DATACRON_MEMORY_ROOT` uniquement quand `DATACRON_VAULT_ROOT` désigne le vault du profil ; sinon il travaille en vault unique sur ce vault et l'onglet Vaults l'indique. Un vault mémoire défini dans le profil l'emporte toujours.

## Construire l'exécutable autonome (optionnel)

Pour distribuer Datacron à des utilisateurs sans Python, un programme autonome se construit
avec PyInstaller :

```powershell
# Windows
pip install -e ".[build]"
./scripts/build_installer.ps1        # produit dist/datacron/ (datacron.exe et son dossier de runtime)
```

```bash
# Linux / macOS
pip install -e ".[build]"
./scripts/build_installer.sh         # produit dist/datacron
```

Le binaire embarque la CLI complète (dont `datacron setup`) et ses données packagées ; il ne
requiert aucun Python installé. Sous Windows, le build est un dossier, `datacron.exe` avec
`_internal-<version>\` à côté : un programme monofichier se décompresse dans `%TEMP%` à chaque
démarrage et y laisse cette copie quand il est tué. Sous Linux et macOS, c'est un seul fichier.
`dist/` et `build/` ne sont pas versionnés. Contexte : ADR-017
dans [l'architecture](architecture.md).

### Binaires autonomes

Chaque Release GitHub joint aussi les programmes précompilés, inutile donc de les construire :
`datacron-windows-x64.zip`, `datacron-macos-arm64` (Apple silicon uniquement) et
`datacron-linux-x64`, avec un fichier `SHA256SUMS` pour vérifier le téléchargement. Extrais le
dossier `datacron` entier du ZIP et garde `datacron.exe` avec son dossier `_internal-<version>`.
Extraire une nouvelle version par-dessus une ancienne laisse le dossier `_internal-<version>`
précédent, que tu peux supprimer. `datacron-windows-x64.exe` n'est plus publié ; un script qui le
télécharge doit télécharger `datacron-windows-x64.zip` et extraire le dossier entier.

### Construire l'installeur Windows

Reconstruis `dist/datacron/` avant chaque compilation locale de l'installeur, puis utilise le
même wrapper fail-closed que la CI :

```powershell
./scripts/build_installer.ps1
$version = & .venv\Scripts\python.exe -c "from datacron import __version__; print(__version__)"
& .venv\Scripts\python.exe packaging\windows\build_installer.py --app-version $version --no-ripgrep
```

`--no-ripgrep` construit un installeur local sans ripgrep. Une construction de release passe
plutôt `--ripgrep-path <rg.exe>` : le wrapper exige que `rg.exe --version` corresponde à la
version épinglée dans `packaging/windows/ripgrep.lock` et que le SHA-256 de `rg.exe`
corresponde à son entrée `exe_sha256`, et exactement une des deux options est
requise. `scripts/generate_ripgrep_notices.py` régénère `ripgrep-notices.txt` quand l'épinglage
change.

Le wrapper exécute `dist/datacron/datacron.exe --version`, exige une correspondance exacte avec
la version demandée pour l'installeur et un dossier `_internal-<version>` non vide à côté, puis
transmet les `/DPayloadPath` et `/DRuntimePath` réservés à Inno Setup avant de lancer la
compilation. Sous Linux, `scripts/build_installer.sh` efface et vérifie
le drapeau de pile exécutable (`PT_GNU_STACK`) via `scripts/clear_execstack.py`. Un
exécutable absent ou périmé arrête la compilation avec une erreur explicite. La compilation
ISCC directe est volontairement refusée par le fichier `.iss` afin que les builds locaux et CI
ne puissent pas contourner ce contrôle.

## Dépannage

| Symptôme | Cause probable | Correctif |
|---|---|---|
| `No vault root provided` | Ni `--vault`, ni `DATACRON_VAULT_ROOT`, ni `.datacron/VAULT.yaml` dans le dossier courant. | Passe `--vault` ou définis `DATACRON_VAULT_ROOT`. |
| `search_regex` est lent, ou `datacron status` affiche `repli sur l'index` (`indexed fallback` en anglais) | Le serveur ne trouve pas `ripgrep`. | Installe `rg` et redémarre le client, ou définis `DATACRON_RIPGREP_PATH` avec le chemin absolu de `rg`. |
| `regex fallback exceeded its advisory timeout` | ripgrep est absent et le repli indexé a épuisé son budget, ce qu'une requête sans aucune correspondance peut faire sur un vault volumineux. | Installe ripgrep, ou restreins `glob`, ou augmente `DATACRON_REGEX_FALLBACK_TIMEOUT_SECONDS`. `datacron status` nomme le backend utilisé. |
| Les write tools renvoient une erreur | `DATACRON_WRITE_PATHS` vide (comportement normal par défaut). | Définis l'allowlist d'écriture (section 8). |
| `index: not built` dans `status` | Index jamais construit. | `datacron index --vault ...`. |
| `unreadable` sur la ligne `index` de `status` (`illisible` avec `DATACRON_LANG=fr`), ou `The search index is damaged` (`L'index de recherche est endommagé`) avec `datacron index` ou dans le Companion | Le fichier d'index est endommagé. Il est fabriqué à partir de tes notes : rien n'est perdu. | Ferme tes assistants IA, puis reconstruis : `datacron reindex --vault ...`, ou **Reconstruire tout l'index** sur la page **Vaults & Index** du Companion. Détails dans la [FAQ](faq.md#lindex-de-recherche-est-endommagé-que-faire-). |
| Claude Desktop ne voit pas Datacron | Client non redémarré après `mcp install`. | Redémarre Claude Desktop. |
