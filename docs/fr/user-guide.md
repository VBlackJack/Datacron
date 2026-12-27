---
title: Guide utilisateur
verified: 2026-09-20
tested_on: "Datacron MCP stdio / mcp 2.3.0 / Python 3.11.15"
---

# Guide utilisateur

**Français** | [English](../en/user-guide.md)

Ce guide explique comment se servir de Datacron au quotidien depuis Claude, une fois
l'installation faite (voir [Guide d'installation](setup.md)). Datacron est un serveur MCP que ton
client (Claude Desktop, Claude Code, Codex, Gemini, etc.) interroge, complété par un panneau de
contrôle graphique local optionnel (`datacron companion` sur `127.0.0.1`). Tu travailles donc en
langage naturel, et ton assistant appelle les outils Datacron pour toi.

Tu cherches quoi demander à ton assistant ? Commence par les
[exemples de demandes concrètes](#exemples-de-demandes-concrètes), puis
[relis et annule](#relire-ce-qui-a-été-écrit--la-boîte-de-réception-mémoire-du-companion).

## Le modèle mental en une minute

Datacron donne à ton assistant IA une mémoire qui dure d'une conversation à l'autre : il
enregistre les décisions, les personnes et les faits de tes projets dans de simples notes
Markdown sur ton ordinateur, les retrouve quand tu le demandes, et te laisse voir et annuler
tout ce qu'il a écrit.

Datacron indexe ton dossier de notes et, au lieu d'envoyer tout le vault dans le contexte,
il renvoie à Claude uniquement les notes ou fragments (chunks) pertinents. Concrètement :

- Tu poses une question ou demandes une action sur tes notes.
- Claude choisit le bon outil Datacron (recherche, lecture, écriture...).
- Datacron renvoie un résultat borné (nombre et budget token limités), enveloppé dans
  `<vault_content>...</vault_content>`, accompagné des métadonnées de provenance (`source_vault` et
  `writable`) indiquant si chaque note provient du vault documentaire principal, d'un vault mémoire
  dédié Dual-Vault (`DATACRON_MEMORY_ROOT`) ou d'un vault secondaire monté en lecture seule
  (`DATACRON_EXTRA_READ_VAULTS`). `source_vault` vaut `docs`, `memory` ou `extra` ; une note
  `extra` porte aussi `source_mount`, le préfixe du montage qui la nomme.
- Quand un autre processus d'écriture Datacron tient le verrou du vault, un outil d'écriture
  refuse avec le code `vault_lock_busy` et `retryable: true` : rien n'a été écrit, et le même
  appel peut être relancé un instant plus tard.
- Tes notes restent des fichiers Markdown normaux, modifiables à la main à tout moment.

## Les outils, par usage

### Lire et chercher

| Outil | À quoi il sert |
|---|---|
| `session_context` | Contexte initial borné et protocole commun versionné ; la note d'état d'un sujet enregistré en premier. |
| `prepare_follow_up` | Prépare les suivis sourcés sans écrire. |
| `get_follow_up` | Dernières révisions des suivis structurés. |
| `list_notes` | Liste paginée des notes, filtrable par dossier, par tags et par frontmatter de premier niveau ; renvoie ULID, titre, tags, alias et dates. |
| `get_note` | Lit une note précise par ULID, par identifiant de chunk ou par chemin relatif ; contenu paginé, chunk isolé, ou plan des titres. |
| `search_text` | Recherche BM25 sur l'index FTS5 : snippets classés, notes obsolètes démotées par défaut. |
| `search_regex` | Recherche littérale par expression régulière via ripgrep (syntaxe ripgrep), résolue vers les chunks indexés. Elle ne porte que sur le corps des notes : une correspondance dans le frontmatter n'est pas renvoyée. Sans ripgrep, le balayage porte sur les corps de chunks indexés, en syntaxe regex Python : plus lent. |
| `get_backlinks` | Renvoie les chunks dont les wikilinks pointent vers un ULID ou un alias donné ; paginer avec `offset`. |

Par exemple, `list_notes(frontmatter={"confidence": "needs_verification", "origin": "ai"})`
renvoie les notes qui correspondent aux deux paires. Les clés et les valeurs de frontmatter
sont comparées sans tenir compte de la casse ; une liste correspond si l'un de ses éléments
correspond. Une requête peut contenir au maximum huit paires.

### Écrire (si activé)

Ces outils ne fonctionnent que si `DATACRON_WRITE_PATHS` est défini (voir
[Guide d'installation, §8](setup.md#8-activer-lécriture-optionnel)). Les écritures ordinaires
sont confinées, atomiques par fichier, historisées et auditées.

| Outil | À quoi il sert |
|---|---|
| `create_note_ai` | Crée une nouvelle note typée, sans écraser de fichier existant, et indique son dossier et la note d'état à mettre à jour. |
| `append_journal` | Ajoute une entrée sous un titre d'une note ; un titre absent est créé en fin de note. |
| `set_frontmatter` | Met à jour les champs de cycle de vie sans toucher au corps Markdown. |
| `patch_note_preamble` | Remplace ou supprime le préambule avant le premier titre Markdown, avec contrôle de version. |
| `patch_note_section` | Remplace le contenu sous un titre existant, avec contrôle de version (CAS). |
| `delete_note_section` | Supprime explicitement une section H2-H6 et son sous-arbre. |
| `rename_note_section` | Renomme un titre de section H2-H6 sans modifier son contenu. |
| `move_note_section` | Prévisualise ou déplace une section et son sous-arbre sous un autre titre de la même note, avec CAS. Voir les [opérations de section](note-sections.md). |
| `revert_note` | Restaure les octets exacts d'une version conservée dans l'historique. |
| `apply_organization_manifest` | Valide puis applique un bundle local adressé par contenu contenant au moins une opération exacte sur une note et/ou un remplacement exact de la configuration `organization`. |

Quand les écritures sont actives (hors mode `read_only`), que le vault déclare `runbooks` et que
le vault runbooks résolu (`DATACRON_RUNBOOK_VAULT`, sinon `_runbooks` à côté de `_memory`) réside
dans le vault servi (et sous `allowed_write_roots` si une politique `policy.yaml` est active), le
profil standard propose aussi `runbook_capture`, qui range un fait durable dans le runbook du
sujet et n'écrit nulle part ailleurs. Voir [Runbooks](runbooks.md).

`apply_organization_manifest` suit obligatoirement deux appels. `mode="validate"` authentifie le
manifeste et ses payloads, vérifie les CAS, projette le rapport d'organisation et retourne un
`confirmation_token` sans écrire. `mode="apply"` exige ce token exact et revalide le même pré-état
authentifié de l'organisation sous le verrou global avant la première mutation. Ce pré-état couvre
toutes les notes Markdown admises dans `organization.scope`, la configuration exacte du vault et
les sidecars d'identité, ainsi que le rapport projeté, mais pas les octets de notes sans rapport hors
du scope. Chaque remplacement de fichier est atomique et la transaction est récupérable après
crash ; les différents chemins ne deviennent pas visibles en un seul instant. `history_mode=full`
est requis dès la validation. Les notes sources et cibles doivent rester dans le
`organization.scope` live inchangé, passer la politique live d'admission des notes et rester dans
`DATACRON_WRITE_PATHS`. Seule la cible exacte `.datacron/VAULT.yaml` peut sortir de cette allowlist
comme membre déclaré, sous CAS, et uniquement pour remplacer le mapping de premier niveau
`organization` sans changer `organization.scope`. Datacron peut aussi ajouter un membre interne
dérivé pour `.datacron/ulids.json`, strictement limité aux migrations de clés imposées par les
déplacements validés et aux collisions de casse obsolètes prouvées mécaniquement. Le mode validate
expose leur nombre et un SHA-256 content-free, tous deux liés au token ; le reçu durable conserve
les preuves exactes nécessaires à la recovery et à la purge d'index. Une source `replace_exact` sans `id`
de frontmatter est acceptée quand le sidecar ULID associe son chemin exact à l'identité que
nomme le manifeste et que la charge écrit cet `id` dans le frontmatter ; une source
`move_replace_exact` doit porter son `id` dans le frontmatter. Arrête donc les
autres clients et serveurs Datacron pendant cette maintenance.

Le reçu distingue les opérations du manifeste des membres internes dérivés. Si les octets sont
déjà couverts par un commit durable mais que la réconciliation ou l'oracle planner échoue, le
statut devient `committed_index_incomplete` ou `committed_report_mismatch` : ne conclus pas à une
absence de write, et rejoue le même appel avec le même token.

### Superviser

| Outil | À quoi il sert |
|---|---|
| `get_health` | État réel : fraîcheur de l'index, intégrité, checksum, durabilité, invariants. |
| `get_write_progress` | Suivi des reçus multi-notes, conflits et indexations, en lecture seule. |
| `get_note_history` | Métadonnées des opérations validées d'une note, sans lire le contenu historique. |
| `audit_query` | Interroge le journal d'opérations par période, outil ou note, en lecture seule. |
| `contradiction_scan` | Analyse les contradictions et propose une mise à jour explicite sans jamais l'exécuter. |

Trois ressources MCP complètent ces outils : `datacron://vault/map` (carte du vault),
`datacron://vault/info` (métadonnées) et `datacron://policy/active` (politique active).

Si le vault déclare un bloc `organization`, la commande `datacron reorganize --dry-run`
mesure l'écart entre son état réel et l'organisation déclarée. Elle est en lecture seule :
elle mesure, et n'applique rien. C'est `apply_organization_manifest` qui applique, et
seulement après validation. Voir [Organisation du vault](organization.md).

### Relire ce qui a été écrit : la boîte de réception mémoire du Companion

La page **Boîte de réception mémoire** du Companion liste les écritures enregistrées dans le journal
d'opérations, de la plus récente à la plus ancienne, pour que tu puisses relire ce que ton assistant
a stocké et le défaire quand c'est faux. Sur l'Accueil, le bouton **Relire** l'ouvre sur les
changements qui t'attendent.

#### Ce que montre la liste

- Une ligne par écriture : le titre de la note, son état (**À relire**, **Relu**, **Annulé**,
  **Fait par vous**...), ce qui a été fait (**Création**, **Ajout**, **Modification**,
  **Restauration**, **Marquage d'archivage**...), quand en heure locale, qui a écrit, et le chemin
  de la note.
- Un changement qu'un assistant a retiré par une restauration affiche **Annulé, à relire** tant que
  tu ne l'as pas marqué.
- Par défaut, la case **Afficher seulement les changements non relus** est cochée. La liste laisse alors de
  côté ce que tu as marqué, tes propres restaurations faites dans le Companion, et les changements
  que ces restaurations ont retirés.
- **Charger plus de changements** affiche les lignes plus anciennes.
- Une note d'un dossier exclu n'est jamais listée.

#### Lire un changement

1. Clique sur une ligne.
2. Lis le texte retiré et ajouté, avec le nom de la section.
3. Ouvre **Détails techniques** pour l'outil, le code de l'auteur, la date UTC et le diff complet.

Une note nouvelle montre son premier texte et le chemin de son fichier, avec
**Copier le chemin du fichier**. Une phrase dit quand les informations techniques de la note ont
changé, et nomme les propriétés modifiées avec leur ancienne et leur nouvelle valeur. Quand
l'expurgation des secrets est active, chaque texte entier est expurgé avant la comparaison : une clé
privée sur plusieurs lignes n'apparaît donc que sous forme de marqueur, et si seul un contenu expurgé
a changé, la vue le dit.

Le texte exact n'est pas toujours conservé (la rétention de l'historique l'a purgé, le vault garde un
historique expurgé, ou la note a été modifiée à la main depuis). La ligne reste alors dans la liste.
Une création dit toujours qu'elle a créé la note. Une modification suivie d'un changement fait à la
main montre le texte que la note avait avant la modification. Sinon, la vue dit que le texte n'est
plus conservé.

#### Marquer comme relu

1. Ouvre le changement.
2. Clique sur **Marquer comme relu**.

Pour retirer une marque, décoche **Afficher seulement les changements non relus**, ouvre le
changement, puis clique sur **Marquer comme non relu**.

Pour marquer plusieurs changements d'un coup :

1. Lis les lignes.
2. Clique sur le bouton au-dessus de la liste, par exemple **Marquer ces 50 comme relus**.
3. Lis la question : s'il reste des changements à relire, elle dit combien, ou que les changements
   non chargés ne sont pas marqués.
4. Confirme.

Le bouton ne marque que des changements affichés sur la page, 200 au plus, et attend tant qu'un
filtre que tu as saisi n'est pas appliqué. Tes propres restaurations et les changements qu'elles ont
retirés ne sont jamais à relire : **Marquer comme relu** n'est donc pas proposé sur eux.

La marque est stockée dans `.datacron/companion/review-state.json`, à côté du journal d'opérations :
dans le sidecar du vault mémoire en mode Dual-Vault, dans le sidecar du vault lui-même en mode
Single-Vault. Elle n'est écrite ni dans le journal d'opérations ni dans une note. Les marques venant
de deux fenêtres ou de deux processus sont fusionnées sous un verrou de fichier, une vue périmée de
l'état est refusée puis rechargée, les marques d'opérations que le journal ne contient plus sont
supprimées, et le fichier garde au plus 10 000 marques. Le marquage fonctionne quand l'écriture est
désactivée dans ton profil, mais pas en mode lecture seule.

#### Restaurer l'état antérieur

1. Ouvre le changement.
2. Clique sur **Restaurer l'état antérieur**.
3. Lis la question. Elle dit quand la restauration retire aussi des changements plus récents de la
   note, ou des modifications faites hors de Datacron.
4. Confirme.

La note retrouve les octets exacts qu'elle avait avant ce changement, par le même chemin que l'outil
`revert_note`. Le changement est marqué comme relu. Quand il quitte la liste,
**Voir cette restauration** montre ta restauration. Une restauration est elle-même journalisée
(auteur `companion:local-operator`) : son état antérieur peut donc à son tour être restauré, et elle
rafraîchit l'index de recherche. Envoyer deux fois la même demande ne l'applique qu'une fois.

#### Quand le bouton n'est pas là

La vue dit pourquoi quand :

- une restauration plus récente a déjà retiré le changement (**Annulé**) ;
- la note contient déjà le texte d'avant ce changement ;
- la note n'est plus lisible à cet endroit (déplacée, supprimée ou verrouillée) ;
- le changement a créé la note : il n'y a pas d'état antérieur. Datacron ne supprime pas les notes,
  supprime donc son fichier, puis mets l'index à jour ;
- le texte antérieur n'est plus conservé.

Le bouton est aussi masqué quand l'écriture n'est pas possible : le profil Companion la coupe,
`DATACRON_READ_ONLY` est défini, une politique `policy.yaml` impose `force_read_only` ou restreint
`allowed_write_roots`, ou la durabilité stricte ne peut pas être assurée. Il en va de même pour une
note hors des dossiers où l'écriture est permise, et pour un changement de runbook non réversible.
Si tu as coupé l'écriture sur la page **Clients MCP**, coche à nouveau la case d'écriture (si elle
est déjà cochée, décoche-la d'abord), puis configure tes assistants.

Si la note a changé après le chargement de la liste, rien n'est écrit : le Companion recharge la
liste et te demande de relire le changement. Il ne réessaie jamais de lui-même avec un nouveau hash.
Si un autre écrivain Datacron tient le verrou du vault, rien n'est modifié et le message te demande
de réessayer dans un instant.

#### Retrouver un changement

Ouvre **Filtres**, puis utilise :

- **Le chemin ou le titre de la note contient** ;
- **Action** et **Auteur** : une partie d'un nom ou le mot affiché dans la liste suffit ;
- **Période** : **Depuis toujours**, **Dernières 24 heures**, **7 derniers jours** ou
  **30 derniers jours**.

Les majuscules et les accents ne comptent pas. Un filtre de texte s'applique quand tu appuies sur
Entrée ou quittes son champ. **Effacer les filtres** les vide tous. Quand les filtres masquent tous
les changements, la liste dit qu'aucun changement ne leur correspond.

#### Notes de journal archivées

L'archivage des anciennes notes de journal (page **Graphe & Mémoire**, ou `datacron compact-memory`)
modifie aussi des notes : ses écritures apparaissent donc dans cette liste, comme
**Synthèse mensuelle** et **Marquage d'archivage**, par **Archivage des notes de journal**.

## Comment fonctionne la recherche

Le fil contient uniquement les titres présents dans le corps Markdown. Un parent doit
avoir un niveau strictement inférieur ; les sections H2 restent soeurs même sans H1.
Le titre du frontmatter est indexé séparément et ne devient jamais une racine virtuelle.
Après une mise à jour corrigeant les fils erronés, lance un `datacron reindex` complet :
les identifiants des chunks concernés changent. Récupère des identifiants frais avant
d'utiliser des références de chunks enregistrées.

`search_text` combine plusieurs signaux, ce qui explique pourquoi les résultats ne sont pas
un simple "match de mots" :

- **FTS5 / BM25** pour le score lexical de base.
- **Poids du titre et des en-têtes** : le titre de la note et le chemin des titres au-dessus
  d'un chunk sont indexés avec son corps et pèsent trois fois plus. Demander "datacron
  backlog" classe la note qui porte le nom du projet devant celles qui citent seulement le mot.
- **Filtres de périmètre** : `folder`, `tags` et `frontmatter` restreignent les notes
  cherchées avec les règles de `list_notes` (préfixe de dossier, tous les tags présents,
  frontmatter de premier niveau insensible à la casse). La réponse rappelle les filtres
  appliqués sous `filters`.
- **Regroupement** : `group_by_note=true` ne garde que le chunk le mieux classé de chaque
  note et ajoute `note_matches`, le nombre de chunks de cette note qui correspondaient. Ce
  nombre décrit la note : il ne diminue pas quand tu demandes moins de résultats. À utiliser
  quand tu veux savoir quelles notes ouvrir plutôt que lire chaque passage.
- **Extraits** : l'extrait vient du corps du chunk ; quand seul le titre de la note ou un
  en-tête correspond, l'extrait montre ce titre ou ce chemin d'en-têtes au lieu d'une
  première ligne sans rapport.
- **Query-expansion FR↔EN** configurée dans `VAULT.yaml` (et `datacron glossary import`) :
  étend mots simples, expressions avec trait d'union et locutions multi-mots sans sensibilité
  aux diacritiques NFKD (par exemple "sauvegarde" remonte aussi "backup").
- **Re-rank temporel conservateur** :
  - une note citée dans le champ `supersedes` d'une autre est fortement démotée ;
  - une note portant `invalid_at` est démotée de façon identique ;
  - `confidence: low` et `confidence: needs_verification` reçoivent une pénalité légère ;
  - `include_superseded=true` permet de faire remonter les notes supersédées ou invalidées.

`search_text` trouve des mots entiers. Les accents sont ignorés (`cafe` trouve `café`), mais un
texte écrit sans espace entre les mots, comme le chinois ou le japonais le sont en général, forme
un seul long mot : `東京` ne trouve pas `東京都に住む`. Pour une sous-chaîne dans un tel texte,
utilise `search_regex`.

`search_regex` reste **littéral** : ni query-expansion, ni re-rank temporel. Utilise-le
quand tu cherches une chaîne exacte (un identifiant, un chemin, un bout de code).

Règle pratique : `search_text` pour "de quoi je parlais à propos de X", `search_regex`
pour "où ai-je écrit exactement cette chaîne".

### Évaluer une mise à jour de connaissance

`datacron eval` mesure par défaut le vrai pipeline `search_text` (re-rank, confinement,
budget et snippets sérialisés). Pour tester qu'une ancienne information ne pollue plus les
réponses, crée une paire : la note active déclare l'ULID de l'ancienne dans `supersedes`,
puis ajoute une question au golden set privé :

```yaml
- id: rotation-certificats-active
  question: Quelle politique de rotation des certificats est active ?
  expected_paths:
    - securite/rotation-certificats-2026.md
  forbidden_paths:
    - securite/rotation-certificats-2025.md
```

Les chemins sont relatifs au vault et utilisent `/`. La question échoue en fraîcheur si la
note remplacée apparaît dans les cinq premières notes distinctes. Rejoue ensuite :

```bash
datacron eval --vault /chemin/vault --questions local/golden.yaml --save-baseline
datacron eval --vault /chemin/vault --questions local/golden.yaml --compare
```

Le second appel renvoie le code 1 si recall@5 ou nDCG@10 baisse de plus de 0,02. Ce seuil
se règle avec `DATACRON_EVAL_REGRESSION_TOLERANCE`.

## États de confiance des notes

Le frontmatter des notes porte des signaux que Datacron respecte au classement. Les plus
utiles au quotidien :

- `confidence: low` / `confidence: needs_verification` - la note est prise en compte mais
  légèrement démotée ; utile pour marquer un brouillon ou une info à vérifier.
- `supersedes: <ULID>` - désigne la note remplacée, qui sera fortement démotée dans les
  recherches courantes.
- `invalid_at: <datetime UTC>` avec `invalidated_by: <ULID>` - invalide un fait ciblé sans le
  supprimer ni réécrire son histoire.

Résultat : tu peux garder l'historique dans le vault sans polluer les réponses, tout en
pouvant le rappeler explicitement avec `include_superseded=true`.

### Consigner les options écartées

Utilise la liste frontmatter optionnelle `rejected` pour consigner les options écartées afin
qu'elles ne soient pas proposées de nouveau. Chaque entrée suit exactement le format
`option -- raison` ; une note peut contenir au maximum 16 entrées de 300 caractères chacune.
`create_note_ai` peut définir la liste et `set_frontmatter` la remplace entièrement ; passe
`rejected=[]` pour retirer la clé.

Ce champ est déclaratif dans cette version et ne modifie ni le retrieval ni
`contradiction_scan`. `list_notes` ne peut le filtrer que par correspondance insensible à la
casse sur une entrée complète.

### Cycle de vie d'un fait

Un fait est **actif** tant qu'il n'a ni été remplacé par une note qui le cite dans `supersedes`,
ni reçu de champ `invalid_at`. Quand une correction ciblée arrive, préfère
`invalid_at + invalidated_by` : la note devient **invalidée**, reste interrogeable comme historique
avec `include_superseded=true`, et la note de remplacement peut être écrite avant ou après elle.
`valid_from` précise si nécessaire la date de début de validité ; sinon `created` fait foi.

## Exemples de demandes concrètes

Tu formules en langage naturel ; Claude traduit en appels d'outils. Quelques exemples :

- "Qu'est-ce que j'ai noté sur la rotation des certificats ?"
  → `search_text` puis `get_note` sur les meilleurs résultats.
- "Montre-moi le plan de la note sur le déploiement entreprise."
  → `get_note(format="map")`.
- "Où ai-je écrit exactement `DATACRON_WRITE_PATHS` ?"
  → `search_regex`.
- "Quelles notes renvoient vers celle sur la frontière de sécurité ?"
  → `get_backlinks`.
- "Ajoute une entrée de journal d'aujourd'hui sous "Suivi" dans la note projet Datacron."
  → `append_journal` (nécessite l'écriture activée).
- "Passe cette note en confidence: low."
  → `set_frontmatter`.
- "Est-ce que l'index est frais et intègre ?"
  → `get_health`.

## Bonnes pratiques

- **Garde un seul rédacteur** sur le vault : l'écriture concurrente multi-machines n'est pas
  supportée.
- **Sauvegarde ton vault** : voir [Sauvegarde, export et import](backup-and-transfer.md). Pour
  retrouver tes notes, appuie sur **Retrouver mes notes depuis une copie** sur la page Accueil du
  panneau ([étapes](backup-and-transfer.md#retrouver-tes-notes-depuis-une-copie)).
- **Ferme tous les autres clients et serveurs** avant un manifeste d'organisation ; ne confirme
  jamais un token produit pour un autre hash ou un autre état du vault.
- **Laisse l'écriture désactivée** tant que tu n'en as pas besoin ; active-la sur un
  sous-dossier ciblé (`_memory`, par exemple), pas sur tout le vault.
- **Édite librement à la main** : Datacron répare l'index à la lecture, donc tes
  modifications manuelles sont prises en compte automatiquement.
- **Vérifie via `get_health`** après un gros changement plutôt que de deviner.
- **Range tes notes obsolètes** avec `supersedes` au lieu de les supprimer : tu gardes la
  traçabilité sans dégrader les recherches.

## Vie privée

Datacron ne fait pas de télémétrie et n'appelle aucun LLM cloud. En revanche, le client MCP
(par exemple Claude Desktop) peut, lui, transmettre à son fournisseur les chunks que
Datacron lui renvoie - Datacron ne lui envoie jamais le vault complet, seulement les
fragments pertinents et bornés. Détails : [Frontière de sécurité](security-boundary.md).

## Langue de la ligne de commande

La ligne de commande affiche l'anglais par défaut. Définis la variable d'environnement
`DATACRON_LANG` à `fr` (`fr_FR` et `fr_FR.UTF-8` fonctionnent aussi) pour obtenir l'aide et
les messages en français de commandes comme `datacron doctor` ou `datacron stats`. Les aides de
commande et d'option, les messages d'exécution, les questions et les erreurs sont traduits. Une
valeur non reconnue retombe sur l'anglais avec un avertissement sur stderr.

Quelques éléments restent en anglais volontairement, donc une session française peut en afficher
un peu :

- les mots qu'affichent Click et Typer eux-mêmes (`Usage`, `Options`, `Commands`,
  `Show this message and exit`, erreurs d'usage) ;
- les sorties machine (`--json`, SARIF) et les autres formats structurés ;
- les identifiants de champ que tu recopies dans les options (`operation_id`, `rel_path`,
  empreintes, `vault_id`...) ;
- les détails d'erreur issus du code de bibliothèque partagé, que le serveur MCP renvoie aussi ;
- les messages d'exécution de `datacron mcp serve`.

Les messages MCP sont toujours en anglais. Le Companion a son propre réglage de langue.

## Langue du Companion

Choisis-la dans la liste **Langue** du panneau : le choix est enregistré et l'emporte
toujours, en lecture seule aussi. Tant que le profil Companion ne désigne aucune langue, le
panneau prend la première de celles-ci, et l'anglais quand aucune ne dit le français :

1. `DATACRON_LANG`, quand elle est définie ;
2. la langue de l'installeur Windows, quand le panneau est ouvert par son raccourci ou sa
   dernière page ;
3. la langue du système : la langue d'affichage de Windows, ou `LC_ALL`, `LC_MESSAGES` ou
   `LANG` ailleurs.

Ouvrir le panneau n'écrit rien pour cela. Quand le profil est enregistré, au lancement qui
retient ton vault par exemple, il garde la langue affichée.

## Pour aller plus loin

- [Guide d'installation et de configuration](setup.md)
- [Architecture et surface publique](architecture.md)
- [Conventions du vault (SPEC)](spec.md)
- [Index de la documentation](index.md)


## Garanties de lecture et erreurs après écriture

Le masquage examine le texte source avant surlignage. Si un secret est détecté, la réponse
utilise l'extrait source masqué sans surlignage ; les autres extraits restent surlignés.
Les lignes des chunks correspondent au fichier physique, avec frontmatter, LF/CRLF et BOM UTF-8.
Une lecture par ULID vérifie l'identité du fichier courant plutôt que de croire un ancien chemin.

Un secret réparti sur plusieurs chunks reste masqué : Datacron examine la note parente complète
et masque un fragment qui ne contient qu'une partie du secret. Les chunks publics indépendants
restent lisibles ; le fichier et ses hashes ne changent pas.

Le budget de recherche comprend les résultats sérialisés, leurs métadonnées et enveloppes,
avec l'estimation de quatre caractères par token ; les champs externes et la requête répétée
sont séparés. `truncated_for_tokens=true` signale une coupe ou une omission. Les extraits regex
conservent la zone correspondante si elle tient, et le frontmatter ne consomme plus leur limite.

Les réponses disent ce qu'elles laissent de côté. `limit_reached=true` signifie que la
recherche s'est arrêtée à sa limite : d'autres correspondances peuvent exister.
`get_backlinks` renvoie `next_offset` : répéter l'appel avec `offset=next_offset` jusqu'à null.
`skipped_unreadable_notes` compte les notes que le système a refusé d'ouvrir (verrouillées par
un autre programme, par exemple) : un résultat vide ne prouve alors pas une absence.
`index_repair_skipped=true` signifie qu'un autre processus tenait l'index et que la réponse
vient de l'index tel qu'il était avant les dernières modifications ; rappeler l'outil.
`search_incomplete=true`, renvoyé par `search_regex` seulement, signifie qu'un des dossiers n'a pas
pu être parcouru jusqu'au bout. Ces trois derniers champs n'apparaissent que lorsqu'ils s'appliquent.

Sur une ligne inhabituellement grande, `regex_frame_too_large` indique qu'une trame JSON ripgrep
dépasse `DATACRON_REGEX_MAX_FRAME_BYTES` (8 Mio par défaut). Réduis le glob ou augmente ce paramètre
délibérément pour une entrée de confiance. La recherche s'arrête proprement ; les appels suivants
restent disponibles.

Si une écriture ordinaire réussit mais que la réconciliation échoue, le résultat MCP est une
erreur portant `error.code="committed_index_incomplete"`, `error.committed=true`,
`error.indexed=false`, `error.content_hash` (octets validés) et `error.correlation_id` pour le diagnostic.
**Ne répète pas la mutation.** Relis la note, diagnostique/répare l'index et vérifie sa santé.
Le hash décrit cette écriture, sans garantir qu'aucun autre écrivain n'a modifié le fichier depuis.
Sans `request_id`, une relance avec l'ancien hash est refusée par CAS ; sans hash, un ajout
peut être dupliqué. Les erreurs avant commit confirmé conservent leur contrat existant.
Sans `request_id`, une annulation ou une réponse perdue impose de vérifier la note et son
historique. Avec un `request_id` stable, rejouer exactement les mêmes arguments permet
de retrouver le reçu historique sans répéter une modification déjà effectuée.


Voir [Améliorations de fiabilité](improvements.md) pour le rejeu des écritures, l'indexation ciblée, la sélection Markdown commune et les contrôles qualité.


### Filtres de fichiers regex

Les globs sont sensibles à la casse et relatifs au vault sur les deux moteurs. Utilise
`/` : `*.md` vise les noms à toute profondeur, `_memory/*.md` les fichiers directs,
et `_memory/**/*.md` inclut les descendants (`**` accepte zéro dossier). Ripgrep tourne
avec le vault comme répertoire courant et `.` comme cible de recherche.

Ripgrep ne lit aucun fichier `.gitignore` ni `.ignore` et parcourt les fichiers
commençant par un point mais pas les dossiers commençant par un point, comme le parcours
du vault derrière `search_text` ; un glob explicite ne peut pas réintégrer un tel dossier. Le fallback parcourt les
chunks indexés admis : les fichiers couverts peuvent donc différer malgré des
règles de correspondance des chemins communes.

Utilise des globs positifs avec `*`, `?`, classes de caractères et segments `**` complets.
La négation, les alternatives entre accolades et les séparateurs antislash sont refusés
avec `regex_glob_invalid`. `regex_glob_no_files` signale un filtre ne sélectionnant aucune
note indexée admise ; un succès vide signifie que le motif n'a produit aucun résultat visible.

## Bibliothèque lisible hors ligne

[Préparer la navigation, consolider les notes et revoir les archives](human-library.md).

## Lectures temporelles et diagnostics

- Passer `as_of` (date ISO-8601 ou horodatage UTC) à `get_note` pour consulter les octets historiques conservés dans `.datacron/history/` (avec isolation par ULID sur chemins réutilisés, lecture de notes supprimées, extraction des `#tags` en ligne et repli sur la note courante) avec les mêmes garanties de rédaction et de confinement que la lecture courante.
- Exécuter `datacron doctor` pour un diagnostic en lecture seule (`--json` disponible, ainsi que `--support-bundle <fichier.json>` pour un bundle de support pseudonymisé : secrets expurgés, chemins hachés, aucun contenu de note ; fonctionne même sur `policy.yaml` invalide) couvrant le vault, l'index, le confinement, le moteur regex, la politique système active et les clients ; `--runbook-vault <chemin>` désigne le vault des runbooks que doctor vérifie (son emplacement et `runbooks.domains`) quand `DATACRON_RUNBOOK_VAULT` n'est pas défini dans le shell ; une politique verrouillée (`allowed_write_roots`) peut quand même l'écarter.
- Exécuter `datacron scan-secrets` (`--format text|json|sarif`) pour détecter des secrets exposés dans les notes admises sans exposer les valeurs brutes, ou `datacron check` (`--format text|json|sarif`, `--fail-on-secrets`, `--fail-on-stale`, `--fail-on-broken-links`, `--strict`) comme porte qualité CI unifiée (échec fermé `scan_errors` / `datacron/scan-error` sur note illisible ou `VAULT.yaml` invalide, et URI SARIF encodées RFC 3986).
- Exécuter `datacron policy validate|show|schema` et `datacron template validate|schema` pour inspecter la politique système active, valider les fichiers de configuration et exporter leurs schémas JSON.
- Exécuter `datacron stats` pour afficher localement les métriques d'adoption, l'état `vault_config_valid`/`index_error`, la fraîcheur et les compteurs admis du journal d'opérations (`--json` disponible, sans aucune télémétrie sortante).
- Exécuter `datacron demo` pour lancer une démonstration autonome en 4 étapes dans un bac à sable nettoyé automatiquement.
- Exécuter `datacron audit export --format json|csv` pour exporter les métadonnées d'opérations assainies en revue de conformité (`--until YYYY-MM-DD` inclusif jusqu'à fin de journée UTC ; le JSON fournit `chain_verified` exact v1/v2 et `request_key_hash` expurgé ; le CSV neutralise les formules).
- Exécuter `datacron glossary import <fichier>` pour importer des acronymes, locutions et synonymes depuis CSV (avec ou sans BOM UTF-8), YAML ou JSON dans `.datacron/VAULT.yaml` sous protection CAS. Si ce fichier contient des commentaires, le précédent est conservé sous le nom `VAULT.yaml.datacron-backup` (les copies suivantes portent une date).
- Exécuter `datacron setup --from-template <fichier>` pour initialiser un poste à partir d'un gabarit YAML d'équipe versionné.
- Voir le [Guide d'adoption en entreprise](enterprise-adoption.md) pour les presets de déploiement (`--preset enterprise-readonly` et `--preset team-runbook`).
