<img src="https://raw.githubusercontent.com/VBlackJack/Datacron/main/docs/assets/datacron-icon.png" alt="Icône de Datacron" width="96">

# Datacron

> Datacron donne à ton assistant IA une mémoire qui dure d'une conversation à l'autre : il
> enregistre les décisions, les personnes et les faits de tes projets dans de simples notes
> Markdown sur ton ordinateur, les retrouve quand tu le demandes, et te laisse voir et annuler
> tout ce qu'il a écrit.

**Français** | [English](https://github.com/VBlackJack/Datacron/blob/main/README.md)

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](https://github.com/VBlackJack/Datacron/blob/main/LICENSE)
[![Python: 3.11+](https://img.shields.io/badge/Python-3.11%2B-blue)](https://github.com/VBlackJack/Datacron/blob/main/pyproject.toml)
[![MCP: local stdio](https://img.shields.io/badge/MCP-local_stdio-purple)](#mcp-tools)
[![CI](https://github.com/VBlackJack/datacron/actions/workflows/ci.yml/badge.svg)](https://github.com/VBlackJack/datacron/actions/workflows/ci.yml)

Datacron est un serveur MCP local : il permet à Claude, Codex, Gemini ou un autre client MCP
stdio d'interroger et de maintenir un vault Markdown sans envoyer tout le vault dans le contexte.

## Essai en 5 minutes (Windows)

1. Télécharge `Datacron-Setup.exe` depuis la
   [dernière Release](https://github.com/VBlackJack/datacron/releases/latest) et double-clique
   dessus. Aucun Python, aucun terminal, aucun droit administrateur. L'installeur n'est pas signé,
   Windows peut donc afficher une fenêtre bleue : uniquement pour ce fichier venu de cette page,
   après l'avoir [comparé à `SHA256SUMS`](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/installation-windows.md#contrôler-le-fichier-recommandé),
   clique sur **Informations complémentaires**, puis sur **Exécuter quand même**.
2. Choisis ton dossier de notes comme vault et laisse cochée la case **Indexer mes notes maintenant (recommandé)**. Ton
   assistant peut lire les notes mais pas les modifier : l'écriture reste désactivée tant que tu
   ne la coches pas.
3. Termine, puis redémarre Claude Desktop (ou ton client) pour qu'il charge Datacron. Claude
   Desktop ne présente pas les instructions du serveur : copie cette ligne dans les préférences de
   Claude (l'installeur ne l'affiche pas) :

   ```text
   Begin memory-dependent work with session_context; if unavailable, read _memory/INIT.md with get_note.
   ```

   Avec Cursor, [un bloc de règles se colle à la main](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/installation-windows.md#après-linstallation).
4. Demande : "Retrouve les notes de mon projet et résume son état avec les sources."
5. Facultatif : dans un nouveau terminal, lance `datacron demo`. Il crée un vault d'exemple
   temporaire, y fait une écriture confinée, une mise à jour auditée et une annulation, puis
   supprime le vault d'exemple.

Guide détaillé : [Installation sous Windows](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/installation-windows.md).
Autres plateformes : voir [Installation](#installation).

## À quoi sert Datacron ?

Retrouver le contexte d'un projet, préparer un échange et garder la trace des engagements :
Datacron donne à ton assistant accès à une mémoire durable, lisible et modifiable en Markdown.
Les notes restent utilisables indépendamment du client choisi.

| Besoin | Exemple de demande à ton assistant |
|---|---|
| Reprendre un projet | "Où en étions-nous ? Retrouve les décisions et les prochaines actions." |
| Préparer une réunion | "Résume nos derniers échanges et les points encore ouverts, avec leurs sources." |
| Retrouver une personne | "Qui est cette personne, dans quel contexte l'ai-je rencontrée et que devons-nous suivre ?" |
| Suivre des objectifs | "Retrouve les engagements et les réalisations utiles à mon prochain entretien." |
| Garder une trace fiable | "Enregistre cette décision, rattache-la au projet et vérifie qu'elle est sauvegardée." |

L'assistant orchestre ces demandes avec les outils disponibles et les droits accordés.
Le protocole commun guide la lecture, l'enrichissement des fiches personnes et la vérification
des écritures. Une identité ambiguë demande clarification ; une échéance enregistrée ne programme
pas de rappel. [Découvrir le suivi quotidien](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/memory-discipline.md).

**Bibliothèque hors ligne :** prépare une
bibliothèque Markdown consultable dans Obsidian ou un lecteur local, avec accueil et
index thématiques. Révise les réécritures, découpages et archives proposés avant de
modifier le vault source. Voir le [guide hors ligne](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/human-library.md) et les
[notes de version 2026.0913.02](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/offline-library-release-notes.md).

**Commencer :** [installer](#installation) · [première session](#première-session) ·
[guide utilisateur](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/user-guide.md) · [référence MCP](#mcp-tools) ·
[vie privée](#vie-privée-et-sécurité).

## Installation

### Windows : installeur en un double-clic

Le plus simple sous Windows : télécharge `Datacron-Setup.exe` depuis la
[dernière Release](https://github.com/VBlackJack/datacron/releases/latest), double-clique,
et choisis ton vault. Aucun Python, aucun terminal, aucun droit administrateur ; Datacron
s'enregistre automatiquement dans tes clients IA. Guide détaillé :
[Installation sous Windows](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/installation-windows.md).

### Python : depuis PyPI

Installe-le dans un environnement virtuel ou avec `pipx install datacron` : sous Windows, un
`pip install` simple hors environnement virtuel peut placer `datacron.exe` dans un dossier
Scripts absent de ton `PATH`.

```bash
python -m pip install datacron
datacron setup
```

### Depuis les sources

Depuis un clone du repo :

```bash
python -m pip install -e ".[dev]"
```

Ou, pour installer seulement l'application :

```bash
python -m pip install -e .
```

### Binaires autonomes

Chaque [Release](https://github.com/VBlackJack/datacron/releases/latest) joint aussi un
téléchargement autonome par plateforme, sans Python requis, et un fichier `SHA256SUMS` :

| Plateforme | Fichier |
|---|---|
| Windows (x64) | `datacron-windows-x64.zip` |
| macOS (Apple silicon, arm64 uniquement) | `datacron-macos-arm64` |
| Linux (x64) | `datacron-linux-x64` |

Vérifie le téléchargement avec `SHA256SUMS` avant de le lancer. Sous Windows, extrais le dossier
`datacron` entier : `datacron.exe` a besoin du dossier `_internal-<version>` à côté de lui. Les
deux autres sont des binaires uniques. Chacun embarque toute la CLI, y compris `datacron setup`.
`datacron-windows-x64.exe` n'est plus publié ; un script qui le télécharge doit télécharger
`datacron-windows-x64.zip` et extraire le dossier entier.

### Prérequis

Ils valent pour toutes les voies d'installation :

- Python 3.11+ (inutile avec l'installeur Windows)
- `ripgrep` disponible dans le `PATH` pour `search_regex` (recommandé ; l'installeur Windows l'inclut déjà, pas l'installation PyPI) ; sans lui, cet outil se rabat sur un balayage plus lent des corps de chunks indexés
- un dossier de notes Markdown
- un client MCP stdio pris en charge, par exemple Claude Desktop, Codex CLI ou Gemini CLI

## Première session

1. Choisis ton dossier de notes avec l'installeur ou `datacron setup`.
2. Reconnecte Datacron dans ton client MCP pour charger les outils et les instructions. Le
   chat de Claude Desktop ne présente pas les instructions du serveur : colle la ligne de
   démarrage de session montrée plus haut dans tes préférences Claude ;
   `datacron protocol install --client claude-desktop` l'affiche aussi (voir
   [setup](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/setup.md)).
3. Demande : "Retrouve les notes de mon projet et résume son état avec les sources."

Pour voir ce que fait Datacron avant de le brancher sur tes vraies notes, lance `datacron demo` :
il crée un vault d'exemple temporaire, y fait une écriture confinée, une recherche avec
expurgation des secrets, une mise à jour auditée et une annulation, puis supprime ce vault.

Pour les sessions de mémoire, `session_context` fournit un contexte borné et le protocole
commun. `prepare_follow_up` prépare les mises à jour sourcées ; les outils d'écriture les
appliquent selon les permissions. `get_follow_up` retrouve les dernières révisions structurées.
Les anciennes notes en prose restent à consulter ; elles ne sont pas converties automatiquement.

Le serveur travaille localement. Ton client peut transmettre les extraits retournés à son
fournisseur de modèle : voir [vie privée et sécurité](#vie-privée-et-sécurité).

Pour le contexte de session, les archives, la reprise des écritures et les évaluations,
consulte [les parcours quotidiens](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/daily-workflows.md).

## Démarrage rapide

Le plus simple - une commande détecte tes clients IA, initialise le vault, l'indexe et
enregistre Datacron partout :

```bash
datacron setup            # interactif : demande le vault et chaque option
datacron setup --yes --vault /path/to/vault --scope user   # sans surveillance
```

`--yes` accepte tous les défauts sans poser de question : il doit donc connaître le vault. Passe
`--vault`, définis `DATACRON_VAULT_ROOT`, ou lance-le depuis un dossier qui contient déjà
`.datacron/VAULT.yaml`. `--scope user` garde les fichiers de configuration des clients hors du
dossier du vault.

Voir le [guide d'installation](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/setup.md) pour les options (`--client`, `--scope`,
écriture, durabilité). Ou étape par étape :

```bash
datacron init /path/to/vault
datacron index --vault /path/to/vault
datacron status --vault /path/to/vault
datacron mcp install --client claude-desktop --vault /path/to/vault
```

La sous-commande `mcp install` ci-dessus est dédiée à Claude Desktop et ne peut pas nommer un vault
mémoire séparé : pour cette disposition, lance
`datacron setup --client claude-desktop --scope user --vault V --memory-vault M`. Pour Codex CLI,
Gemini CLI, Antigravity, LM Studio, Cursor et les autres clients, utilise le setup multi-client avec
`datacron setup --client <identifiant>` ou l'auto-détection avec `--client all`.

### Ajouter Datacron à LM Studio

LM Studio 0.3.17+ possède une configuration utilisateur unique et aucun scope projet. La
commande recommandée est :

```bash
datacron setup --yes --vault "CHEMIN_VAULT" --client lmstudio --scope user
```

Pour une installation Python où `datacron-mcp` est dans le `PATH`, la configuration
équivalente en lecture seule peut aussi être importée avec ce deeplink officiel :

[Add to LM Studio](lmstudio://add_mcp?name=datacron&config=eyJjb21tYW5kIjoiZGF0YWNyb24tbWNwIiwiYXJncyI6W10sImVudiI6eyJEQVRBQ1JPTl9WQVVMVF9ST09UIjoiPFlPVVJfVkFVTFQ%2BIiwiREFUQUNST05fUkVBRF9QQVRIUyI6IjxZT1VSX1ZBVUxUPiIsIkRBVEFDUk9OX0RVUkFCSUxJVFkiOiJiZXN0LWVmZm9ydCJ9fQ%3D%3D)

Le lien importe cet exemple. Ouvre l'éditeur MCP de LM Studio et remplace les deux
placeholders `<YOUR_VAULT>` avant de démarrer le serveur :

```json
{
  "mcpServers": {
    "datacron": {
      "command": "datacron-mcp",
      "args": [],
      "env": {
        "DATACRON_VAULT_ROOT": "<YOUR_VAULT>",
        "DATACRON_READ_PATHS": "<YOUR_VAULT>",
        "DATACRON_DURABILITY": "best-effort"
      }
    }
  }
}
```

L'exemple n'active pas les outils d'écriture. Le setup CLI est plus sûr pour les
installations packagées, car il écrit automatiquement le vrai chemin de l'exécutable.

Les petits modèles locaux choisissent mieux dans une liste d'outils courte : ajoute
`--tool-profile essential` à la commande de setup ci-dessus (ou `DATACRON_TOOL_PROFILE=essential`
dans le bloc `env`) pour enregistrer le
[profil essentiel](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/essential-profile.md)
de 5 outils.

Redémarre le ou les clients configurés après l'installation.

Pour lancer le serveur manuellement :

```bash
datacron mcp serve --vault /path/to/vault
```

L'entrée script directe utilisée par l'installateur est aussi disponible :

```bash
datacron-mcp
```

`datacron-mcp` lit le vault depuis `DATACRON_VAULT_ROOT`.

## Configuration

`datacron init` crée `.datacron/VAULT.yaml`. Ce fichier peut porter la configuration
vault-local, notamment la query-expansion :

```yaml
query_expansion:
  supervision: [monitoring]
  sauvegarde: [backup]
  restauration: [restore]
  chiffrement: [encryption]
  sécurité: [security]
  validité: [validity]
  certificat: [certificate]
```

Variables d'environnement utiles :

| Variable | Défaut | Rôle |
|---|---:|---|
| `DATACRON_VAULT_ROOT` | non définie | racine principale du vault documentaire utilisateur (fallback après `--vault` ; le répertoire courant n'est accepté que s'il contient `.datacron/VAULT.yaml`) |
| `DATACRON_MEMORY_ROOT` | non définie | racine optionnelle dédiée au vault mémoire hébergeant `.datacron/` et `_memory/` (mode Dual-Vault) |
| `DATACRON_EXTRA_READ_VAULTS` | vide | montages secondaires optionnels en lecture seule (`prefix=chemin` séparés par le séparateur OS ou objet JSON) |
| `DATACRON_READ_PATHS` | vide | allowlist de lecture ; le setup des clients la fixe au(x) vault(s) |
| `DATACRON_WRITE_PATHS` | vide | allowlist d'écriture ; vide = write tools désactivés |
| `DATACRON_POLICY_FILE` | non définie | complément explicite pour la politique verrouillée `policy.yaml` (fusionné au plafond le plus strict avec le chemin système de l'OS) |
| `DATACRON_BLOCK_SECRET_WRITES` | `false` | garde d'écriture optionnelle qui refuse une écriture dont la note résultante contient un identifiant à haute confiance qu'elle ne contenait pas déjà (les notes d'un manifeste sont vérifiées en entier, son `VAULT.yaml` est comparé au fichier actuel) |
| `DATACRON_MAX_RESULT_COUNT` | `20` | nombre max de résultats retournés (les pages de `list_notes` vont jusqu'à 100) |
| `DATACRON_MAX_RESULT_TOKENS` | `8000` | budget token des résultats de recherche |
| `DATACRON_REPAIR_MIN_INTERVAL_SECONDS` | `30` | intervalle minimal entre les sweeps repair-on-read ; `0` = chaque lecture |
| `DATACRON_GET_NOTE_MAX_TOKENS` | `25000` | budget de `get_note(format="full")` |
| `DATACRON_MAX_READ_RESPONSE_CHARS` | `131072` (minimum `4096`) | plafond du JSON de `get_note` et `list_notes`, métadonnées et échappement compris |
| `DATACRON_SESSION_CONTEXT_SECTIONS` | `{}` (aucune section) | objet JSON associant les notes aux chemins de titres des [extraits d'orientation](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/note-sections.md) |
| `DATACRON_CHUNK_MAX_TOKENS` | `1024` | taille cible max des chunks |
| `DATACRON_RIPGREP_PATH` | `rg` | binaire ripgrep |

Les listes de chemins utilisent le séparateur de l'OS (`:` sous Unix, `;` sous Windows).

## Écriture

Les writes sont volontairement OFF par défaut. Sans `DATACRON_WRITE_PATHS`, les tools
d'écriture renvoient une erreur claire et ne créent aucun fichier.

Pour activer l'écriture sur un sous-dossier précis :

```powershell
$env:DATACRON_VAULT_ROOT = "C:\Notes"
$env:DATACRON_READ_PATHS = "C:\Notes"
$env:DATACRON_WRITE_PATHS = "C:\Notes\_memory"
datacron mcp serve --vault C:\Notes
```

`datacron setup` peut aussi poser l'allowlist au niveau du poste (variable
d'environnement utilisateur, opt-in) pour que tous les clients MCP en héritent ;
défaut : `_memory`, `_drafts`, `_journal`. Voir le [guide d'installation](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/setup.md).

Tools d'écriture disponibles :

- `create_note_ai` : crée une note Markdown typée, sans overwrite.
- `append_journal` : ajoute une entrée sous un heading d'une note ; un heading absent est créé en section de niveau 2 à la fin de la note.
- `set_frontmatter` : met à jour les champs de cycle de vie, la liste `rejected` et le compteur monotone `last_id` sans modifier le corps Markdown.
- `patch_note_preamble` : remplace ou supprime le préambule Markdown avant le premier titre Markdown reconnu (ATX ou Setext), avec contrôle CAS obligatoire.
- `patch_note_section` : remplace le contenu sous un heading existant avec contrôle CAS.
- `delete_note_section` : supprime explicitement une section H2-H6 (ATX ou Setext) et son sous-arbre.
- `rename_note_section` : renomme uniquement le titre d'une section H2-H6 (ATX ou Setext).
- `move_note_section` : prévisualise ou applique le déplacement exact d'un sous-arbre H2-H6 dans une note, avec CAS obligatoire.
- `revert_note` : restaure les octets exacts d'une version conservée dans l'historique.
- `apply_organization_manifest` : valide puis applique un bundle local adressé par contenu,
  après confirmation liée au pré-état exact admis de l'organisation.

Garanties :

- confinement strict des notes dans `DATACRON_WRITE_PATHS` ; les sources et cibles notes d'un batch
  d'organisation doivent aussi rester dans le `organization.scope` live inchangé et passer la
  politique live d'admission des notes, exclusions comprises
- deux cibles internes sous CAS exact pour un batch d'organisation : `.datacron/VAULT.yaml`,
  seulement pour modifier le mapping top-level `organization` sans changer `organization.scope`,
  et `.datacron/ulids.json`, seulement quand Datacron dérive la migration de clé imposée par un
  `move_replace_exact`
- overwrite atomique via fichier temporaire + `os.replace`
- historique adressé par contenu avant modification d'une note existante
- `reconcile()` synchrone après un write normal ; la disponibilité immédiate dans la recherche
  n'est garantie que si cette réconciliation réussit
- audit log local
- pour un manifeste d'organisation : transaction récupérable après crash et remplacement
  atomique de chaque fichier ; la visibilité simultanée de plusieurs chemins n'est pas garantie

Le mode concurrent multi-machines n'est pas supporté pour les écritures : garde une règle
single-writer sur le vault.

Pour `apply_organization_manifest`, arrête aussi les autres clients et serveurs Datacron pendant
la fenêtre de maintenance. Avant l'application, conserve hors du vault une sauvegarde exacte aux
octets et vérifiée des notes affectées et du répertoire `.datacron` complet jusqu'à ce que tous les
contrôles post-commit soient verts. Appelle d'abord `mode="validate"`, contrôle les hashes bornés retournés,
puis réutilise l'exact `confirmation_token` avec `mode="apply"`. Le token lie le manifeste et ses
payloads, toutes les notes Markdown admises dans `organization.scope`, la configuration exacte du
vault et les sidecars d'identité, ainsi que le rapport projeté. Il ne lie délibérément pas les
octets de notes sans rapport situées hors de `organization.scope`. Toute modification d'un
composant authentifié invalide la confirmation avant mutation. `history_mode=full` est requis dès
la validation. Si Datacron dérive un nettoyage de collisions de casse du sidecar, contrôle aussi
`identity_sidecar_case_canonicalization_count` et son SHA-256 content-free avant d'appliquer ; ces
deux preuves sont liées au token et conservées dans le reçu durable.
Une source existante de `replace_exact` sans `id` de frontmatter est acceptée lorsque le sidecar
ULID associe son chemin exact à l'identité nommée par le manifeste et que la charge écrit cet `id`
dans le frontmatter ; une source `move_replace_exact` doit porter son `id` dans le frontmatter. Si
le batch a déjà atteint son commit durable mais que la réconciliation ou l'oracle planner échoue,
la réponse le dit explicitement (`committed_index_incomplete` ou `committed_report_mismatch`) et le
même appel peut être rejoué avec le même token.
Un blocage de batch d'organisation est rapporté par `datacron ops inspect` avec une raison
`pending_batch_` et les deux réparations limitées à une note indisponibles ; applique alors le
rollback hors ligne complet du guide de santé opérationnelle, sans réparer ni isoler un seul membre.
La sauvegarde préalable décrite plus haut se fait avec
[`datacron export`](docs/fr/backup-and-transfer.md).

## Fonctions disponibles

Datacron indexe un dossier de notes Markdown, expose un serveur MCP local, puis renvoie
au client les notes ou chunks pertinents au lieu d'un dump complet. Le vault reste un
dossier Markdown normal : Datacron ajoute seulement un sidecar `.datacron/` pour l'index,
les logs, les ULID internes, l'historique et le journal d'opérations. Seule exception, et
elle fait partie du défaut : `datacron setup` au périmètre projet écrit aussi la configuration
projet de chaque client détecté à la racine du vault, par exemple `.mcp.json`,
`.cursor/mcp.json`, `.gemini/settings.json`, `.agents/mcp_config.json`, `.codex/config.toml`
ou `.vscode/mcp.json`. Ces fichiers portent des chemins absolus propres à la machine, donc un
vault synchronisé les emporte partout. Passer `--scope user` pour en garder le vault exempt.

| Surface | État actuel |
|---|---|
| Lecture vault | `list_notes`, `get_note`, resources `datacron://vault/map`, `vault/info`, `policy/active` |
| Recherche | SQLite FTS5/BM25, expansion lexicale insensible aux diacritiques (mots, locutions multi-mots et traits d'union) via `query_expansion`, verdicts `freshness`, re-rank temporel, `ripgrep` via `search_regex` |
| Graphe local | Wikilinks et backlinks via `get_backlinks` |
| Écriture | 9 tools de note + 1 lot d'organisation, confinés et journalisés, désactivés par défaut sans `DATACRON_WRITE_PATHS` |
| Transport MCP | SDK Python MCP v2 via `MCPServer`, stdio local uniquement ; protocole moderne `2026-07-28` et compatibilité legacy `2025-11-25`, sans listener HTTP |
| Index | `datacron index` incrémental, `datacron reindex` complet, réparation conditionnelle à la lecture |
| Organisation | Bloc `organization` facultatif dans `VAULT.yaml` ; `datacron reorganize --dry-run` mesure l'écart en lecture seule, `apply_organization_manifest` applique |
| Évaluation | `datacron eval` sur le pipeline MCP réel : recall@k, MRR, nDCG, fraîcheur, latence et payload tokens |
| Setup guidé | `datacron setup` : init + index + enregistrement MCP en une commande (`--memory-vault`, `--single-vault`, `--preset enterprise-readonly` ou `team-runbook`, `--from-template`) |
| Panneau graphique | `datacron companion` : panneau de contrôle graphique local (`127.0.0.1`, 9 vues) pour la topologie, la recherche, le graphe, l'archivage du journal, les clients MCP, l'export d'audit (JSON/CSV), la boîte de réception mémoire, Diagnostics avec les chiffres du vault (`GET /api/stats`) et les réglages CAS |
| Gouvernance entreprise & CI | Plafonds `policy.yaml` verrouillés, `datacron doctor` (`--support-bundle`), `datacron stats`, `datacron scan-secrets`, `datacron check --format sarif`, `datacron audit export`, `datacron policy`/`template`, `datacron glossary import` et `datacron demo` |
| Sauvegarde et transfert | Datacron sauvegarde, exporte et importe un vault : `datacron backup` pour les sauvegardes régulières planifiées, `datacron export` et `import` pour changer d'ordinateur, `--include-docs` pour prendre tous les fichiers des vaults. Pour retrouver les notes depuis une copie, le Companion ne demande aucune commande : **Retrouver mes notes depuis une copie**. Pour poser sur internet ou sur une clé une copie que seuls 8 mots ouvrent : **Faire une copie verrouillée** ([guide](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/backup-and-transfer.md)) |
| Clients | Auto-détection et enregistrement via `datacron setup --client all` : Claude Desktop, Claude Code, Cursor, Gemini CLI, Antigravity, LM Studio, Codex CLI, Windsurf, VS Code |
| Mémoire quotidienne | `session_context`, `prepare_follow_up`, `get_follow_up` : contexte borné, suivis sourcés et états structurés |
| Graphe & Compaction | `datacron graph-health` (liens cassés, orphelins, hubs, liens inter-vaults) et `datacron compact-memory` (digests mensuels du journal) |
| Protocole mémoire | Contrat commun versionné pour le serveur et les clients ; `protocol status` vérifie sa distribution, pas le comportement du modèle |
| Distribution | Installeur Windows (`Datacron-Setup.exe`), exécutable autonome (PyInstaller) sans Python requis, paquet PyPI, ou installation depuis les sources |

## MCP Tools

Les tableaux ci-dessous décrivent le profil standard (23 outils). Pour les assistants qui
choisissent mieux dans une liste courte, `DATACRON_TOOL_PROFILE=essential` enregistre 5 outils à
la place : `remember`, `recall`, `what_changed`, `get_note` et `get_health`. Voir le
[profil d'outils essentiel](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/essential-profile.md).

### Lecture

| Tool | Description |
|---|---|
| `session_context` | Contexte initial borné et protocole commun versionné. |
| `prepare_follow_up` | Prépare les suivis sourcés sans écrire. |
| `get_follow_up` | Dernières révisions des suivis structurés avec pagination liée à un instantané. |
| `list_notes` | retourne une liste paginée, filtrable par dossier, tags et paires frontmatter clé/valeur, avec ULID, titre, tags, alias et dates |
| `get_note` | lit une note, un sous-arbre de titres exact ou une version historique (`as_of`), avec pagination, lecture de fragment ou plan de titres |
| `search_text` | effectue une recherche BM25 sur l'index FTS5 avec snippets classés, verdicts `freshness` quand des délais de révision existent, et notes obsolètes démotées par défaut |
| `search_regex` | effectue une recherche regex via ripgrep et résout les lignes trouvées vers les chunks indexés |
| `get_backlinks` | retourne les chunks dont les wikilinks ciblent un ULID ou un alias résolu |

### Écriture

| Tool | Description |
|---|---|
| `create_note_ai` | crée une nouvelle note `_memory` typée, confinée aux chemins autorisés, sans overwrite et avec journal durable |
| `append_journal` | ajoute une entrée Markdown sous un heading (créé en fin de note s'il manque), avec confinement, historique exact et écriture atomique |
| `set_frontmatter` | modifie les champs de cycle de vie autorisés, `rejected`, le compteur monotone `last_id` et `updated`, en préservant le corps Markdown |
| `patch_note_preamble` | remplace ou supprime le préambule avant le premier titre Markdown reconnu (ATX ou Setext), avec CAS obligatoire et préservation du suffixe |
| `patch_note_section` | remplace le contenu d'un heading existant avec CAS, historique exact et préservation des autres sections |
| `move_note_section` | prévisualise ou applique le déplacement exact d'un sous-arbre sous un titre existant de la même note |
| `delete_note_section` | supprime explicitement une section H2-H6 (ATX ou Setext) et son sous-arbre, avec CAS optionnel et historique exact |
| `rename_note_section` | renomme le titre d'une section H2-H6 (ATX ou Setext) sans modifier son contenu ni son sous-arbre |
| `revert_note` | restaure une note depuis son historique adressé par contenu ; l'opération reste durable, réversible et auditée |
| `apply_organization_manifest` | valide un bundle local content-addressed contenant au moins une opération exacte sur une note et/ou un remplacement exact de la configuration `organization`, puis applique ses membres déclarés et, si nécessaire, la migration dérivée du sidecar ULID sous CAS ; l'application est journalisée et récupérable après crash |

### Opérationnel

| Tool | Description |
|---|---|
| `get_health` | retourne l'état réel de fraîcheur de l'index, d'intégrité, de checksum, de durabilité et des invariants |
| `get_write_progress` | Consulte les reçus multi-notes, conflits et indexations actuelles sans rejouer les écritures. |
| `get_note_history` | liste les métadonnées d'opérations validées d'une note sans lire le contenu historique ni modifier le journal |
| `audit_query` | interroge les métadonnées d'opérations par période, tool ou note sans modifier le journal ni le vault |

### Advisory (expérimental)

| Tool | Description |
|---|---|
| `contradiction_scan` | scan live, déterministe et borné des contradictions/raffinements entre sections ; propose puis confirme en lecture seule un appel CAS explicite, sans jamais écrire automatiquement |

Resources MCP :

- `datacron://vault/map`
- `datacron://vault/info`
- `datacron://policy/active`

Les runbooks de projet passent par un outil à part, `runbook_capture`, qui range chaque fait
durable d'un projet dans le runbook de ce projet. Voir [Runbooks](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/runbooks.md).

## Recherche

`search_text` combine plusieurs signaux :

- FTS5/BM25 pour le score lexical de base
- un poids plus fort sur le titre de la note et le chemin des titres que sur le corps du
  chunk : une note consacrée à un sujet passe devant une note qui ne fait que le citer
- expansion lexicale de mots, expressions multi-mots et traits d'union (`query_expansion`) configurée dans `VAULT.yaml` (ou importée via `datacron glossary import`)
- re-rank temporel conservateur :
  - une note citée dans le `supersedes` d'une autre est fortement démotée
  - `confidence: low` et `confidence: needs_verification` appliquent une pénalité légère
  - `include_superseded=true` permet de remonter les notes historiques
- périmètre optionnel : `folder`, `tags` et `frontmatter` restreignent les notes cherchées
  avec la même sémantique que `list_notes` ; la réponse rappelle les filtres appliqués
- regroupement optionnel : `group_by_note=true` garde le meilleur chunk de chaque note et
  indique combien de ses chunks correspondaient, ce qui réduit d'environ 40 pour cent les
  tokens renvoyés sur le corpus d'évaluation

`search_regex` reste littéral : il n'applique ni query-expansion ni re-rank temporel.

<details>
<summary>Mesures historiques de recherche - 17 juillet 2026</summary>

Ces mesures portent sur un jeu de 19 questions et une configuration précise. Elles ne
constituent pas un benchmark de la version courante ni une garantie sur un autre vault.

Mesure locale du pipeline `tool/impl` réellement reçu par l'agent, 19 questions,
configuration 8k tokens / 20 résultats, 17 juillet 2026 :

```text
recall@5       0.89
recall@10      0.95
recall@20      0.95
MRR            0.73
nDCG@10        0.79
latence p50    57 ms
latence p95    276 ms
payload tokens 90567
```

Sur ce jeu historique, le recall@5 du tool atteignait celui du store BM25. Pour mesurer
le comportement sur tes propres notes, utilise `datacron eval` et un jeu de questions adapté.

</details>

## Vie privée et sécurité

- Datacron ne fait pas de télémétrie.
- Datacron n'appelle pas de LLM cloud.
- Le client MCP, par exemple Claude, Codex ou Gemini, peut envoyer à son fournisseur les
  chunks que Datacron lui retourne. Datacron ne lui envoie pas le vault complet.
- Le contenu retourné aux clients est enveloppé dans `<vault_content>...</vault_content>`.
- Les résultats sont bornés par nombre et par budget token.
- Les accès filesystem sont confinés par `DATACRON_READ_PATHS` et `DATACRON_WRITE_PATHS`, avec plafonds non contournables au niveau OS via `policy.yaml` / `DATACRON_POLICY_FILE`.
- Les secrets probables sont expurgés dans les journaux et dans le texte renvoyé aux clients, et `DATACRON_BLOCK_SECRET_WRITES=true` (ou `block_secret_writes: true` dans `policy.yaml`) refuse, avant commit, une écriture dont la note résultante contient un identifiant à haute confiance qu'elle ne contenait pas déjà (les notes d'un manifeste sont vérifiées en entier, son `VAULT.yaml` est comparé au fichier actuel).
- Les opérations MCP sont auditées dans les logs locaux et exportables via `datacron audit export --format json|csv` (preuve `chain_verified` et neutralisation des formules).

## Commandes CLI

```bash
datacron companion                  # lance le panneau de contrôle graphique local (127.0.0.1)
datacron setup                      # parcours guidé : init + index + config client
datacron setup --yes --vault /path/to/vault  # tout par défaut, sans question
datacron setup --client all --scope both --vault /path/to/vault
datacron setup --vault /path/to/docs --memory-vault /path/to/memory  # setup Dual-Vault
datacron migrate-memory --vault /path/to/docs --memory-vault /path/to/memory
datacron graph-health --vault /path/to/vault --json
datacron compact-memory --vault /path/to/vault --older-than-days 30 --dry-run
datacron compact-memory --vault /path/to/vault --older-than-days 30 --apply
datacron config get --vault /path/to/vault --json
datacron config set --vault /path/to/vault --expected-hash sha256:... --values-json '{"excluded_folders":[".git"]}'
datacron config set --vault /path/to/vault --values-file values.json   # Windows PowerShell 5.1 retire les guillemets de --values-json : utilise un fichier
datacron setup --protocol           # installe aussi les règles mémoire des clients
datacron protocol install --client all
datacron protocol status --client all --scope user
datacron init /path/to/vault
datacron status --vault /path/to/vault
datacron index --vault /path/to/vault
datacron reindex --vault /path/to/vault
datacron scrub-init --vault /path/to/vault
datacron scrub --vault /path/to/vault
datacron reorganize --vault /path/to/vault --dry-run          # mesure l'organisation, lecture seule
datacron reorganize --vault /path/to/vault --dry-run --json   # rapport machine stable
datacron eval --questions examples/eval-questions.example.yaml --vault /path/to/vault
datacron eval --questions local/golden.yaml --vault /path/to/vault --save-baseline
datacron eval --questions local/golden.yaml --vault /path/to/vault --compare --json
datacron setup --vault /path/to/vault --preset enterprise-readonly --client all --yes
datacron setup --vault /path/to/vault --from-template team-template.yaml --client all --yes
datacron demo
datacron doctor --vault /path/to/vault --json
datacron doctor --vault /path/to/vault --support-bundle support-bundle.json
datacron stats --vault /path/to/vault --json
datacron scan-secrets --vault /path/to/vault --format sarif
datacron check --vault /path/to/vault --format sarif --strict
datacron policy validate policy.yaml --json
datacron policy show
datacron policy schema
datacron template validate team-template.yaml --json
datacron template schema
datacron audit export --vault /path/to/vault --format csv --output audit.csv
datacron glossary import glossary.csv --vault /path/to/vault
datacron backup configure --vault /path/to/vault   # sauvegardes régulières : choisir quoi et où
datacron backup run                 # sauvegarde maintenant
datacron backup schedule            # une sauvegarde par jour
datacron backup list
datacron backup verify ARCHIVE.zip
datacron export /path/to/datacron-move.zip --vault /path/to/vault      # un seul fichier, pour changer d'ordinateur
datacron import /path/to/datacron-move.zip --vault /path/to/new-vault --dry-run
datacron library prepare --vault /path/to/vault --options options.json --output /path/to/new-folder
datacron ops inspect --vault /path/to/vault        # écritures interrompues
datacron mcp serve --vault /path/to/vault
datacron mcp install --client claude-desktop --vault /path/to/vault  # dédié Claude Desktop
datacron unregister --client all --scope both --vault /path/to/vault
datacron protocol uninstall --client all
```

## Limites actuelles

- Recherche lexicale : pas de recherche vectorielle ni d'embeddings.
- Pas d'agent autonome : le client MCP orchestre.
- Pas de writes concurrents multi-machines.
- La détection des clients par `datacron setup` est best-effort (présence d'un dossier de config
  ou d'un binaire sur le `PATH`) ; une installation dans un emplacement non standard peut être
  manquée et se configure alors à la main.

## Documentation

Sommaire complet : [docs/fr/index.md](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/index.md) | [English index](https://github.com/VBlackJack/Datacron/blob/main/docs/en/index.md).

Pour démarrer :

- [Installer sous Windows (commence ici)](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/installation-windows.md)
- [Guide utilisateur](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/user-guide.md)
- [Sauvegarde, export et import](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/backup-and-transfer.md)
- [Questions fréquentes](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/faq.md)
- [Guide d'installation et de configuration](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/setup.md)
- [Utiliser Datacron avec Ollama](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/ollama.md)
- [Bibliothèque hors ligne et consolidation des notes](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/human-library.md)
- [Mémoire quotidienne, personnes et engagements](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/memory-discipline.md)
- [Profil d'outils essentiel](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/essential-profile.md)

Références techniques :

- [Conventions du vault (SPEC)](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/spec.md)
- [Organisation du vault](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/organization.md)
- [Runbooks](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/runbooks.md)
- [Lire et réorganiser les sections](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/note-sections.md)
- [Architecture et surface publique](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/architecture.md)
- [Frontière de sécurité](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/security-boundary.md)
- [Scrubber d'intégrité](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/integrity-scrubber.md)
- [Santé opérationnelle et durabilité](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/operational-health.md)
- [Guide d'adoption en entreprise](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/enterprise-adoption.md)
- [Contrat de fraîcheur](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/freshness-contract-v1.md)

## Développement

La CI exécute les invariants et toute la suite de régression sur Linux/Python 3.12 pour les changements limités aux README, au CHANGELOG et aux pages Markdown de `docs/fr/` ou `docs/en/`. Une pull request qui ne change que les littéraux de version exécute six jambes (Linux et Windows sur Python 3.11-3.13). Tout autre changement conserve les sept jambes de la matrice complète (les six mêmes, plus macOS sur Python 3.12). Les publications imposent la matrice complète ; un diff vide ou invérifiable aussi. ShellCheck, l'audit des dépendances, la vérification du plancher des dépendances (`lowest-direct`) et le contrôle obligatoire `Quality gate` restent actifs dans les deux parcours. La première poussée d'une nouvelle branche utilise également la matrice complète, faute de point de comparaison précédent.

```bash
python -m pip install -e ".[dev]"
ruff check .
ruff format --check .
mypy
pytest
python scripts/check_invariants.py
```

`python scripts/check_invariants.py` est le contrôle local : lance-le avec les commandes
ci-dessus avant de pousser. La CI exécute les mêmes contrôles, et exécute les tests marqués
`invariants` une seule fois, au sein de la suite complète.

## Licence

Copyright 2026 Julien Bombled.

Licensed under the [Apache License, Version 2.0](https://github.com/VBlackJack/Datacron/blob/main/LICENSE).

[Écritures fiables et contrôles qualité](https://github.com/VBlackJack/Datacron/blob/main/docs/fr/improvements.md)
