# Runbooks

**Français** | [English](../en/runbooks.md)

Un runbook, c'est un dossier par projet, un fichier Markdown par thème numéroté
(`00-architecture`, `50-troubleshooting`, `90-variables`, etc.) et un dossier
`quickref/` de fiches de survie par service. Datacron range les runbooks dans un
dossier de ton vault, le vault runbooks. Quand une conversation porte sur un
projet, `runbook_capture` range chaque fait durable dans le runbook de ce projet et
dans la bonne section, dès que le travail l'établit, et crée le runbook depuis ton
gabarit quand le projet n'en a pas encore.

## Configurer le vault runbooks

Le vault runbooks est facultatif. Sans lui, les runbooks vont dans `_runbooks`, à côté
de `_memory` : dans le vault mémoire si tu en utilises un, à la racine du vault sinon.

Pour choisir un autre dossier, `datacron setup` en mode interactif le demande (Entrée
conserve le réglage actuel ou le défaut). Dans l'installeur Windows, coche **Utiliser un dossier de
runbooks dédié** sur la première page et choisis le dossier sur la page suivante : un dossier dans le
dossier de notes, ou `_runbooks` (ou un dossier en dessous) dans le dossier de la mémoire, mais ni un
dossier `.git` ni un dossier d'export Confluence et, avec une mémoire séparée, ni `_memory` ni
`_runbooks` du dossier de notes. La ligne de commande le prend directement :

```powershell
datacron setup --vault C:\Notes --runbook-vault C:\Notes\Runbooks
```

`setup` écrit `DATACRON_RUNBOOK_VAULT` dans l'entrée du client ; une nouvelle
exécution sans l'option le conserve. Tu peux aussi définir la variable toi-même :

| Variable | Défaut | Rôle |
|---|---|---|
| `DATACRON_RUNBOOK_VAULT` | `_runbooks` à côté de `_memory` | Le dossier qui contient les runbooks, un sous-dossier par projet. |

Le vault runbooks doit se trouver dans le vault servi : n'importe quel dossier du vault
de documentation, ou `_runbooks` (ou un dossier en dessous) dans le vault mémoire. Ses
fichiers partagent alors les chemins, les verrous et le journal d'opérations du vault,
si bien qu'une reprise après incident les retrouve là où ils ont été écrits. Un autre
dossier est refusé par `setup`, et le serveur journalise un avertissement et ne propose
pas la capture. En mode Dual-Vault, un dossier `_runbooks` du vault de documentation est
masqué par celui du vault mémoire, comme `_memory`. Le nom d'un dossier que tu
choisis t'appartient ; Datacron n'en connaît aucun d'avance.

## Le bloc `runbooks`

Le bloc de `.datacron/VAULT.yaml` dit à quoi ressemble un runbook. Il est facultatif :
un vault qui n'en a pas se comporte exactement comme avant, et la capture n'est pas
proposée. Les clés inconnues sont refusées au démarrage : une clé mal orthographiée
échoue bruyamment au lieu d'être ignorée.

```yaml
runbooks:
  directory_naming: "{slug}-runbook"   # valeur par défaut
  default_template: infra              # requis avec plusieurs gabarits
  assignments: {bench: lab}            # facultatif : slug du runbook -> gabarit
  protected_paths: [shared/archive]    # relatifs au vault runbooks ; vide par défaut
  templates:
    infra:
      language: en
      readme: README
      observation_label: On site
      roles:
        architecture:    {stem: 00-architecture,    match: '^\d{2}-architecture$', title: Architecture}
        troubleshooting: {stem: 50-troubleshooting, match: '^\d{2}-troubleshooting$', title: Troubleshooting}
        escalation:      {stem: 60-escalation,      match: '^\d{2}-.*escalation$', title: Escalation}
        variables:       {stem: 90-variables,       match: '^\d{2}-variables$', title: Variables}
      quickref: {folder: quickref, language: fr}
      labels:
        readme_title: "{slug} runbook"
        documents: Documents
        skeleton: "Not captured yet."
        symptom: Symptom
        cause: Cause
        fix: Fix
        not_captured: Not captured
        update: Update
        machine: Machine
        output: Output
        placeholder: Placeholder
        meaning: Meaning
        value: Value
        decisions: Decisions
        reason: Reason
        discarded: Discarded options
        open_questions: Open questions
        owner: Owner
      routing:
        error_fix: troubleshooting
        contact: escalation
        server: variables
        variable: variables
        decision: architecture
        fact: architecture
```

| Clé | Sens |
|---|---|
| `directory_naming` | Nom d'un dossier de runbook dans le vault runbooks. Il contient `{slug}` une seule fois plus une partie fixe, pour que tout dossier de cet endroit ne soit pas un runbook. Par défaut `{slug}-runbook`. |
| `domains` | Facultatif : des domaines séparés dans le vault runbooks, chacun avec sa racine et sa règle d'appartenance (voir [Domaines](#domaines)). S'il est défini, les quatre clés qui décrivent un domaine passent à l'intérieur de chaque domaine. |
| `templates` | Un ou plusieurs gabarits (ci-dessous). |
| `default_template` | Le gabarit d'un runbook sans affectation. Requis quand plusieurs gabarits sont déclarés. |
| `assignments` | Table facultative du slug d'un runbook vers le gabarit qu'il utilise, pour les runbooks qui ne suivent pas le gabarit par défaut. |
| `protected_paths` | Chemins, relatifs au vault runbooks, que l'écrivain de runbooks refuse toujours, comparés sans tenir compte de la casse. Vide par défaut. |

### Gabarits

| Clé | Sens |
|---|---|
| `language` | Langue des fichiers numérotés (`en`, `fr`). Chaque reçu la rappelle, pour que l'appelant écrive l'entrée dans cette langue. |
| `readme` | Nom du fichier d'index, sans `.md`. Aucun rôle ne peut l'utiliser. |
| `roles` | Une entrée par rôle de fichier (identifiant en minuscules). |
| `quickref` | Facultatif : `folder`, sa propre `language`, et `naming` avec `{service}` une seule fois (par défaut `{service}`). Le dossier est réservé ; la capture n'écrit pas encore de fiche de survie. |
| `observation_label` | Libellé des encadrés d'observation datés, par exemple `On site`. |
| `labels` | Chaque mot que Datacron écrit, dans la langue du gabarit. Une capture dont le type demande un libellé que le gabarit ne déclare pas est refusée, en le nommant. Créer un runbook demande `readme_title` (où `{slug}` est remplacé), `documents` et `skeleton`. Datacron n'embarque aucun texte de runbook. |
| `routing` | Type de capture vers rôle : `error_fix`, `command`, `server`, `variable`, `contact`, `decision`, `fact`, `open_question`. Un type absent n'a pas de rôle par défaut, et une capture de ce type doit en nommer un. |

### Rôles

Un rôle se trouve par le motif auquel répond le nom de son fichier, pas par son
numéro : un runbook range le troubleshooting dans `50-troubleshooting`, un
autre dans `70-troubleshooting`, et les deux répondent à
`^\d{2}-troubleshooting$`.

| Clé | Sens |
|---|---|
| `stem` | Nom de fichier qu'utilise une création, sans `.md`. Il doit répondre à son propre `match`, et au motif d'aucun autre rôle, sinon la capture suivante ne retrouverait pas le fichier. |
| `match` | Expression régulière appliquée au nom entier. Un motif à répétition imbriquée est refusé, et un motif qui dépasse le délai d'exécution ne trouve aucun rôle (un avertissement est journalisé). Un nom de plus de 255 caractères n'est jamais comparé. |
| `title` | Le titre `# ` d'un fichier que ce rôle crée. Un rôle sans titre n'est jamais créé ; on n'écrit dedans que si son fichier existe. |

## Domaines

Certains propriétaires gardent des runbooks de natures différentes qui ne doivent jamais se
mélanger : les runbooks professionnels dans un dossier, les projets personnels dans un autre.
`runbooks.domains` découpe le vault runbooks en **domaines** séparés. `DATACRON_RUNBOOK_VAULT`
reste le plafond extérieur : les domaines le subdivisent et ne peuvent jamais l'étendre. Sans
`domains`, le bloc se comporte exactement comme avant, comme un domaine implicite nommé
`default` dont la racine est le vault runbooks lui-même.

```yaml
runbooks:
  templates:
    infra: {...}          # partagé par tous les domaines
  domains:
    work:                 # <vault>/CORP/<nom>-runbook/
      root: CORP
      directory_naming: "{slug}-runbook"
    personal:             # <vault>/projects/<nom>/, sans suffixe, liste explicite
      root: projects
      members: [datacron, heimdall]
      default_template: infra
      assignments: {heimdall: infra}
      protected_paths: [heimdall/private]   # relatif à la racine du domaine
```

| Clé d'un domaine | Signification |
|---|---|
| `root` | Obligatoire. Dossier du domaine, relatif au vault runbooks : un chemin relatif simple, sans traversée ni chemin absolu. |
| `directory_naming` | Appartenance par le nom : `{slug}` exactement une fois plus une partie littérale, comme la clé de premier niveau. |
| `members` | Appartenance par liste : une liste non vide de noms de dossier simples, uniques sans tenir compte de la casse. |
| `default_template`, `assignments`, `protected_paths` | Par domaine. `protected_paths` est relatif à la racine du domaine. Chaque gabarit référencé doit exister dans les `runbooks.templates` partagés. |

Un membre qui n'est pas un slug de runbook (majuscules, tirets bas, points, etc.) n'est
atteignable que par son chemin de dossier (`projects/My_Project`), jamais depuis un sujet
simple, et ne peut pas avoir d'entrée dans `assignments`, car les clés d'affectation sont des
slugs ; il utilise le `default_template` du domaine.

Un domaine déclare **exactement une** des clés `directory_naming` et `members` : il n'existe pas
de mode "tous les sous-dossiers", donc un dossier voisin comme `projects/tools-draft` n'est
jamais un runbook, jamais inscriptible et jamais trouvé par une capture. Quand `domains` est
présent, les clés de premier niveau `directory_naming`, `default_template`, `assignments` et
`protected_paths` ne doivent pas être définies ; le mélange est refusé au démarrage.

### Les racines de domaine sont validées, et échouent en fermant

Chaque racine doit exister, se trouver dans le vault runbooks et dans le vault servi, passer les
masques du vault mémoire et des vaults de lecture supplémentaires, ne porter aucun lien
symbolique ni jonction sur son chemin, et n'être ni dans ni égale à `.git`, `confluence-source`
ou `confluence-updates` où que ce soit sur son chemin relatif au vault. Toutes les racines
doivent être deux à deux disjointes (aucune égale à une autre, ni dedans, ni la contenant),
comparées après résolution et sans tenir compte de la casse sur un système de fichiers qui la
replie. La même règle des dossiers exclus s'applique désormais aussi au vault runbooks lui-même,
qui n'était pas contrôlé jusqu'ici.

Toute violation désactive la capture entière : `runbook_capture` n'est pas proposé, la raison
est journalisée en avertissement, et `datacron doctor` la signale sous `write_boundary` (depuis
un shell sans `DATACRON_RUNBOOK_VAULT`, passe `--runbook-vault <chemin>` pour que doctor
vérifie le vault du serveur). Un serveur ne démarre jamais un ensemble de domaines à moitié configuré. Le seul cas partiel est la
politique système verrouillée : un domaine dont la racine est hors de `allowed_write_roots` est
écarté seul, avec un avertissement, et les autres domaines restent disponibles.

Un disque verrouillé n'entre pas dans ce cas : quand le dossier du vault runbooks ou d'un seul
domaine est illisible, le serveur démarre sans `runbook_capture`, pour tous les domaines, et n'écrit
rien dans un autre dossier. Redémarre l'assistant une fois le disque revenu.

### Un écrivain par domaine

Chaque domaine a son propre écrivain, confiné à la racine du domaine, avec les verrous, le
journal et l'admission des notes ordinaires. Une erreur de routage ne peut donc pas écrire dans
un autre domaine : le chemin serait refusé par l'écrivain du domaine vers lequel la capture a
été routée.

### Routage entre domaines

`runbook_capture` accepte un argument facultatif `domain`.

- **Fourni** : seul ce domaine est cherché. Un domaine inconnu est refusé, avec la liste des
  domaines.
- **Absent** : tous les domaines sont cherchés. Une correspondance est utilisée. Des
  correspondances dans plusieurs domaines sont refusées, avec les candidats `domaine:dossier` ;
  reprendre avec `domain`.
- **Créer** (`create_runbook=true`) quand le vault a plus d'un domaine exige `domain` : il n'est
  jamais mis par défaut ni déduit, et le refus liste les domaines. Un sujet qui désigne déjà un
  seul runbook existant est simplement utilisé, puisque rien n'est créé.
- Dans un domaine `members`, un runbook n'est créé que pour un nom listé dans `members` dont le
  dossier n'existe pas encore. Tout autre nom est refusé, avec un message disant de l'ajouter
  d'abord aux `members` du domaine dans `.datacron/VAULT.yaml`.

### Arbres de travail git

Les dossiers de runbook sont souvent des arbres de travail git validés à la main. La capture ne
lance jamais git. Avant d'écrire, elle cherche le dépôt englobant le plus proche en remontant du
dossier du runbook jusqu'à la racine du vault servi, à la recherche d'un dossier `.git` ou d'un
fichier `.git` contenant `gitdir: <chemin>` comme dans les worktrees et les sous-modules, et ne
fait que lire des fichiers :

- L'écriture est **refusée** tant que le dossier git contient `index.lock`, `MERGE_HEAD`,
  `rebase-merge`, `rebase-apply`, `CHERRY_PICK_HEAD` ou `REVERT_HEAD` : une opération est en
  cours. `dry_run` refuse aussi. L'état est vérifié avant l'écriture, puis une seconde fois sous
  le verrou d'écriture juste avant la modification d'un fichier existant. Une opération git qui
  démarre après cette vérification, ou pendant la création d'un nouveau fichier, n'est pas
  détectée : git ne prend aucun verrou de Datacron.
- L'écriture est **refusée** quand le fichier à modifier contient un marqueur de conflit non
  résolu : une ligne faite de sept `<` ou de sept `>`, seuls ou suivis d'une espace. Une suite plus
  longue comme `<<<<<<<<` n'en est pas un, les lignes dans un bloc de code délimité sont ignorées,
  et un soulignement de titre Markdown `=======` seul n'est pas un conflit. Un bloc de code
  resté ouvert en fin de fichier compte pour aucun bloc : une ouverture isolée ne masque donc
  jamais un vrai conflit. Limite acceptée : un vrai conflit dont tous les marqueurs sont dans un
  seul bloc refermé n'est pas détecté ; une fusion, un rebase, un cherry-pick ou un revert en
  cours reste attrapé par le contrôle d'état git ci-dessus.
- La recherche du dépôt s'arrête à la racine du vault servi : Datacron ne lit jamais hors du
  vault. Un vault imbriqué dans un dépôt plus grand ne bénéficie donc d'aucune protection git de
  ce dépôt extérieur ; seul un `.git` situé dans le vault compte.
- Chaque écriture revérifie toutes les racines de domaine : une racine supprimée pendant que
  le serveur tourne fait refuser les écritures dans tous les domaines, jusqu'à son retour ou à
  la correction de la configuration (échec fermé).
- Quand un dépôt est trouvé et que l'écriture réussit, le reçu porte `git_worktree: true` et une
  courte `git_note` : le changement est écrit mais pas validé, il faut donc le valider (un commit
  par changement). Sans dépôt, le reçu ne porte aucune de ces deux clés.

## Capturer un fait : `runbook_capture`

L'outil n'est enregistré que si le vault déclare `runbooks`, que le vault runbooks se
trouve dans le vault servi, que le serveur n'est pas en lecture seule et que le profil
d'outils est `standard`. Sinon, la liste des outils ne
change pas.

| Argument | Sens |
|---|---|
| `subject` | Le projet dont parle la conversation : son nom, un sujet enregistré (tag, dernier segment ou alias), ou le chemin d'un dossier de runbook comme `Runbooks/mail-runbook`. |
| `kind` | L'un des huit types ci-dessous. |
| `evidence` | `measured` (une commande réellement passée, sa sortie réelle), `said` (une réunion datée ou une personne nommée) ou `unverified`. |
| `source` | Une ligne qui dit d'où vient le fait. Elle est gardée dans le journal d'opérations, pas dans le runbook. |
| `fields` | Les champs du type, ci-dessous. Un champ inconnu est refusé. |
| `observed_on` | Date de l'événement, `AAAA-MM-JJ`, au plus un jour après aujourd'hui (UTC), ce qui absorbe un appelant dont la date locale est déjà demain. Par défaut : aujourd'hui (UTC). |
| `target_role` | Un rôle qui remplace le routage. |
| `create_runbook` | `true` crée le runbook quand le projet n'en a pas encore (ci-dessous). Par défaut `false`. |
| `domain` | Le domaine de runbooks où chercher ou créer (voir [Domaines](#domaines)). Obligatoire pour créer quand le vault a plusieurs domaines. |
| `dry_run` | `true` renvoie le plan sans rien écrire. |
| `request_id` | Rend une reprise sûre : une reprise identique rejoue le premier reçu. |

| Type | Champs requis | Champs facultatifs | Écrit sous la forme |
|---|---|---|---|
| `error_fix` | `symptom`, `fix` | `cause` | Un H2 `Symptom: <symptom>` avec `Cause`, `Fix` et la provenance. Une cause absente s'écrit avec le libellé `not_captured`. |
| `command` | `machine`, `heading`, `command` ; `output` si mesuré | `syntax`, `phase` | La machine, la commande dans un bloc de code, sa sortie réelle ou `not_captured`, sous `heading`. `phase` nomme le rôle quand `target_role` est absent. |
| `server`, `variable` | `placeholder` (`<UPPER_SNAKE>`), `meaning`, `value`, `heading` | | Une ligne du tableau sous `heading`, identifiée par son placeholder. |
| `contact` | `name`, `role`, `channel`, `heading` | | Un élément de liste sous `heading`. |
| `decision` | `decision`, `reason` | `discarded` | Un élément de liste daté sous le libellé `decisions`. |
| `fact` | `heading`, `fact` | | Un encadré d'observation daté (`> **On site, <date>.**`) sous `heading`. |
| `open_question` | `question`, `owner` | | Un élément de liste avec son responsable sous le libellé `open_questions`. |

### Créer un runbook

Le nom d'un runbook vient du projet dont parle la conversation. Un sujet qui ne
désigne aucun runbook existant est refusé, et le refus dit de recommencer avec
`create_runbook=true` ; c'est cette demande explicite qui empêche une faute de frappe
de démarrer un runbook. Avec elle, la capture crée `<slug>-runbook/` dans le vault
runbooks, le slug étant tiré du nom du projet (minuscules, chiffres et tirets) ou du
sujet enregistré, et écrit :

1. le fichier capturé, avec le titre de son rôle et l'entrée ;
2. un fichier par autre rôle qui a un titre, avec seulement ce titre et le libellé
   `skeleton` ;
3. le README, titré avec `readme_title`, qui liste tous les fichiers sous le libellé
   `documents`.

Le fait capturé est validé en premier. Un fichier du squelette qui ne peut pas être
écrit est absent de la liste `scaffold` du reçu, et la capture suivante sur son rôle le
crée. `dry_run` montre tout le plan, `scaffold` compris, sans rien écrire.

### Routage

Chaque étape refuse plutôt que de deviner, et le refus liste les candidats :

1. **Runbook.** Le sujet désigne un dossier de runbook du vault runbooks, ou un
   nouveau avec `create_runbook=true`.
2. **Rôle.** `target_role`, sinon `phase` pour une commande, sinon le routage du
   gabarit.
3. **Fichier.** Le seul fichier dont le nom répond au motif du rôle. Aucun : le
   `stem` du rôle est créé, si le rôle a un `title`. Plusieurs : refus.
4. **Section.** Le H2 que désigne le type. Il est retrouvé sans tenir compte de la
   casse ni des espaces, et créé en fin de fichier s'il manque.

### Ce qu'une capture fait à un fichier

- **Provenance** : une marque neutre par entrée, `<measured|said|unverified> AAAA-MM-JJ`,
  qui ne nomme ni outil, ni assistant, ni session.
- **Déjà présent** (le même texte dans la même section, quelle que soit la date de
  provenance) : rien n'est écrit, le reçu dit `duplicate_skipped`. Un texte présent
  dans une autre section du fichier n'est pas détecté.
- **Un symptôme connu avec un contenu nouveau** reçoit un paragraphe daté `Update`
  dans sa section ; l'entrée existante reste telle quelle.
- **Une ligne de tableau** de même placeholder est remplacée sur place ; les octets
  précédents restent dans l'historique de la note. Une ligne dont le nombre de
  cellules diffère de celui du tableau sous son titre est refusée et rien n'est écrit.
- **Tout le reste** est ajouté. Un encadré d'observation porte sa date : le même fait
  observé plus tard donne un nouvel encadré, jamais une modification de l'ancien.
- **Frontmatter** : un fichier qui n'en a pas n'en reçoit pas. Un fichier qui en a un
  reçoit `last_verified` seulement d'une capture `measured`, et `updated` seulement s'il
  a déjà cette clé. `origin` et `confidence` ne sont jamais écrits.
- **Secrets** : tout champ (y compris `source` lorsque `block_secret_writes` est actif) qui
  contient ce qui ressemble à un secret (le détecteur de masquage et
  `DATACRON_SECRET_REDACTION_PATTERNS`) est refusé sans être répété. Il est refusé plutôt que
  masqué : une commande masquée est une commande fausse. Une empreinte écrite `thumbprint=...`
  est refusée aussi ; l'écrire avec un placeholder.
- **Structure** : une prose que Markdown lirait comme un titre ou contenant un bloc de code
  clôturé (` ``` ` / `~~~`) non refermé est refusée, et chaque écriture est vérifiée pour laisser
  lisibles tous les autres titres du fichier.

Le reçu donne `domain`, `runbook`, `rel_path`, `role`, `heading`, `action` (`created`,
`appended`, `updated`, `duplicate_skipped`), `language`, `runbook_created`, `scaffold`,
`written`, et pour une écriture `content_hash`, `operation_id` et `indexed`. Dans un arbre de
travail git, un reçu d'écriture porte aussi `git_worktree` et `git_note`.

### Comment le réflexe atteint le modèle

La capture doit se faire au fil du travail, pas sur demande. Trois signaux côté
serveur portent ce réflexe, et aucun ne coûte un fichier de règles client :

- **Instructions serveur.** Quand le serveur propose `runbook_capture`, ses
  instructions sont le bloc du protocole mémoire suivi d'un paragraphe sur les runbooks,
  et rien d'autre. Sans l'outil, elles sont exactement le bloc du protocole. Le
  paragraphe ne fait pas partie du contrat mémoire : sa version et son hash ne changent
  pas, et `datacron protocol install` ne l'écrit jamais dans les règles d'un client, où
  Windsurf reçoit une variante compacte (~1 511 caractères) laissant plus de 4 400 caractères
  disponibles dans son budget de 6 000 caractères.
- **Description de l'outil.** La description de `runbook_capture` rappelle quand
  l'appeler, comment un projet obtient son runbook, les trois valeurs de provenance et
  le refus des suppositions et des secrets, pour les clients qui ignorent les
  instructions serveur.
- **`session_context`.** Avec un `subject` qui désigne un seul runbook existant, le
  résultat porte `runbook: {path, language}`. Il est ajouté après le placement des
  sources et retiré s'il ne tient pas : il ne coûte jamais une source.

### Défaire une capture

Chaque écriture est journalisée : `get_note_history` et `audit_query` la listent.
`revert_note` n'atteint pas les runbooks, parce qu'il est lié à `DATACRON_WRITE_PATHS` ;
quand un runbook est un arbre de travail git, `git diff` montre la capture et `git restore`
la défait.

## Frontière d'écriture

Un fichier de runbook n'est inscriptible que si les contrôles lexicaux et résolus passent. Les
chemins relatifs passent d'abord `assert_vault_rel_path` (refus des segments `..`, caractères de
contrôle et préfixes UNC `//`), et le chemin cible comme `runbook_vault` passent
`assert_unlinked_host_path` sur toute la chaîne des ancêtres avant `.resolve()`. Après résolution,
toutes ces conditions doivent tenir :

1. il est dans le vault runbooks, lui-même dans le vault servi (et sous `allowed_write_roots` si une politique système `policy.yaml` les restreint), et dans la racine d'un [domaine](#domaines) ;
2. son premier dossier sous cette racine de domaine appartient au domaine : nommé selon son `directory_naming`, ou listé dans ses `members` (le vault runbooks entier est l'unique domaine quand aucun n'est déclaré) ;
3. c'est un fichier Markdown ;
4. il n'est sous aucun des `protected_paths` ;
5. aucun dossier de son chemin n'est `.git`, `confluence-source` ou
   `confluence-updates`.

La règle 5 est fixe : un vault ne peut pas la lever. Ces trois noms génériques sont les
seuls noms de dossier que Datacron connaît d'avance ; tous les autres, chemins protégés
compris, viennent de ta configuration. Les règles 4 et 5 se comparent sans tenir
compte de la casse sur tout système de fichiers. L'écriture passe ensuite par
l'écrivain ordinaire, avec son verrou, son journal, son admission des notes et son
refus d'un chemin qui traverse un lien symbolique ou une jonction. Les outils
d'écriture génériques ne traitent jamais le vault runbooks comme un chemin
d'écriture.

Datacron ne lance jamais git dans un runbook : il écrit des fichiers, et la relecture
du diff comme le commit restent manuels. Il ne fait que lire des fichiers pour refuser une
écriture pendant que git est occupé ou que le fichier contient un conflit (voir
[Arbres de travail git](#arbres-de-travail-git)).
