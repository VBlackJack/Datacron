# Organisation du vault

**Français** | [English](../en/organization.md)

Un vault peut déclarer où ses notes appartiennent, comment elles doivent être nommées et
quelle taille elles ne doivent pas dépasser. Datacron mesure l'écart entre cette
déclaration et l'état réel du vault. La mesure est en lecture seule : elle ne déplace, ne
renomme et ne réécrit jamais une note.

Datacron connaît la *forme* d'une règle et rien d'autre. Les noms de dossiers et les noms
de tags viennent du sidecar du vault, jamais de ce paquet. Aucune taxonomie n'est fournie,
suggérée ni attendue : deux vaults aux conventions opposées sont servis identiquement.

Un vault sans bloc `organization` n'est pas affecté. La fonctionnalité est entièrement
facultative.

## Le modèle en une minute

Une règle associe **un tag** à **un dossier**, avec un gabarit de nom optionnel et un
plafond de taille optionnel. Une note est gouvernée par la première règle déclarée dont le
tag figure sur elle. Une note qu'aucune règle ne réclame n'est pas en faute : elle est hors
périmètre.

```text
tags de la note  ->  première règle déclarée qui correspond  ->  dossier + nom attendus
                                                             ->  écart mesuré, jamais corrigé
```

## Le bloc `organization` de `.datacron/VAULT.yaml`

Le bloc porte six clés, et six seulement.

| Clé | Type | Rôle |
|---|---|---|
| `scope` | chaîne | Sous-arbre du vault sur lequel porte la mesure. |
| `rules` | liste | Règles de placement, dans l'ordre de priorité. |
| `tags` | dictionnaire | La [politique de tags](#le-bloc-tags--une-politique-de-tags-déclarée) optionnelle. |
| `state_note_min_notes` | entier, au moins 1 | A partir de combien de notes un dossier de sujet doit porter une note d'état. Absente : `NO_STATE_NOTE` n'est pas mesuré. |
| `linking_since` | date | A partir de quelle date calendaire une nouvelle note d'un dossier de sujet doit lier sa note d'état. Absente : `UNLINKED` n'est pas mesuré. |
| `archive_subfolder` | chaîne | Sous-dossier daté d'un dossier de règle où vont les notes archivées, par exemple `archive/{year}`. Absente : rien ne change. Voir les [notes archivées](#notes-archivées). |

`state_note_min_notes` et `linking_since` sont lues strictement : un booléen n'est pas un
compte, un nombre n'est pas une date, et l'une ou l'autre déclarée sans politique `tags`
portant un `subject_namespace` est une erreur au chargement qui nomme la clé, parce que les
mesures de dossier n'existent que sur les règles de sujet. **Mettre à niveau chaque
installation de Datacron avant de les déclarer** : un exécutable antérieur à cette version
refuse tout le `VAULT.yaml` avec une erreur de validation `extra_forbidden`, ce qui arrête
son serveur, exactement comme pour le bloc `tags`.

`scope` est **obligatoire dès qu'au moins une règle est déclarée**. Une liste de règles sans
portée est une erreur de configuration, pas une portée implicite couvrant tout le vault.

`scope` doit être relatif au vault. Un chemin absolu, un `:` ou un segment `..` ou `.` sont
refusés. La portée doit exister et être un répertoire.

Une clé inconnue dans le bloc est une erreur bruyante au chargement. C'est délibéré : une
clé mal orthographiée acceptée en silence laisserait une configuration qui paraît active et
ne mesure rien.

## Une règle

| Clé | Obligatoire | Défaut | Rôle |
|---|---|---|---|
| `tag` | oui | - | Le tag qui déclenche la règle. |
| `folder` | oui | - | Le dossier attendu, relatif au vault. |
| `naming` | non | `{slug}` | Gabarit du nom de fichier. |
| `max_kb` | non | aucun plafond | Taille maximale, entier strictement positif. |
| `review_after_days` | non | pas de délai | Nombre de jours pendant lesquels une date `last_verified` reste fraîche pour les notes de ce type, entier strictement positif. |

**`max_kb` compte en kibioctets de 1024 octets.** `max_kb: 80` autorise donc 81920 octets.

### Délais de revérification

`review_after_days` donne un délai de revérification à un type de note. Le type d'une note est
la règle qui la gouverne, résolue exactement comme pour le rangement : la première règle
déclarée dont la note porte le tag. Dès qu'au moins une règle déclare un délai, les résultats
de `recall`, les sources de `session_context` et les lectures `get_note` (tous les formats,
lectures de chunk comprises) portent un objet `freshness` :

| Statut | Sens |
|---|---|
| `fresh` | `last_verified` date d'au plus `review_after_days` jours. |
| `stale` | `last_verified` est plus ancien que le délai. |
| `unverified` | Le type a un délai mais la note n'a pas de `last_verified`. `updated` n'est jamais utilisé à la place : une modification n'est pas une vérification. |
| `invalid` | `last_verified` n'est pas une date utilisable, ou tombe à plus d'un jour dans le futur. Seule une date reconnue est renvoyée. |
| `not_governed` | Aucune règle ne gouverne la note, ou sa règle ne déclare pas de délai. Rendu par le statut seul. |

Hors `not_governed`, l'objet porte aussi `rule_tag`, `review_after_days`, `last_verified` et
`age_days`, mesuré par rapport à la date calendaire UTC. Un vault qui ne déclare aucun délai
ne reçoit aucun champ `freshness` : chaque source renvoyée le paie sur un budget de réponse
fixe, et un `session_context` serré perdrait sinon une source. Dans `get_note`, le champ
compte dans `DATACRON_MAX_READ_RESPONSE_CHARS` comme tout autre.

Une note lue depuis un montage de lecture supplémentaire est jugée selon les règles du vault
principal, dans les trois outils.

Le signal n'écrit jamais. Seule une session qui a revérifié une note déplace son
`last_verified`, par `set_frontmatter`. Le contrat mémoire (1.3.0) le demande à l'agent pour
le profil standard ; le profil essentiel ne reçoit cette consigne que par la description de
`recall`. `create_note_ai` écrit la date que l'appel passe. Sans date, une note d'origine
`ai` (toute capture `remember`) ne reçoit pas de `last_verified` et se lit `unverified` sous
un délai : écrire une note n'est pas la vérifier. Une note d'origine `human` ou `merged`
reçoit toujours la date de création.

**Déclarer un délai exige un serveur à jour.** `review_after_days` est une nouvelle clé de
règle, et une règle d'organisation refuse toute clé qu'elle ne connaît pas. Un serveur Datacron
antérieur à ce champ refuse de charger un `VAULT.yaml` qui le déclare, au lieu de l'ignorer :
mettre à jour chaque serveur qui sert le vault, sur chaque machine, avant d'ajouter la clé.

`folder` est **relatif au vault**, pas à la portée, mais il doit néanmoins résoudre à
l'intérieur de la portée. Avec `scope: knowledge`, un `folder: knowledge/meetings` est
valide et un `folder: archive` est refusé. Les antislashs sont normalisés en barres
obliques ; un chemin absolu, un `:` ou une traversée de répertoire sont refusés.

Deux règles ne peuvent pas déclarer le même `tag`.

Comme pour le bloc, une clé inconnue dans une règle est refusée au chargement. Le risque
évité est précis : une règle dont la clé est mal écrite matcherait sans rien contraindre.

### L'ordre est la priorité

L'ordre de déclaration est normatif. La première règle dont le tag est présent sur la note
gagne, et la recherche s'arrête là.

C'est le seul départage pour une note qui porte plusieurs tags gouvernés à la fois, et il se
contrôle en réordonnant la liste, sans lire le code.

## Les gabarits de nom

Trois tokens existent, et trois seulement : `{slug}`, `{date}` et `{iso_date}`. Un token
inconnu est une erreur au chargement, dont le message liste les tokens permis. Un `naming`
vide est refusé.

Le gabarit est évalué sur le **stem**, c'est-à-dire le nom de fichier sans son extension
`.md`. Le texte littéral entre les tokens est échappé : un gabarit reste un gabarit et ne
devient jamais une expression régulière accidentelle.

| Token | Reconnaît | Lien avec le frontmatter |
|---|---|---|
| `{slug}` | `[^/\\]+`, tout sauf un séparateur de chemin | aucun |
| `{date}` | la date calendaire de la note | `created`, puis repli sur `updated` |
| `{iso_date}` | une date ASCII `YYYY-MM-DD` calendairement valide | **aucun** |

`{slug}` est délibérément permissif : ni slugification, ni contrainte de casse. Un gabarit
réduit à `{slug}` seul ne contraint donc rien. C'est ce qui l'entoure qui contraint.

La distinction entre les deux tokens de date est la seule subtilité de ce modèle, et elle
compte :

- `{date}` est **comparé au frontmatter**. Le nom doit porter la date de `created`, ou celle
  de `updated` si `created` est absent ou illisible. Un fichier daté d'un autre jour est un
  écart de nommage.
- `{iso_date}` est **structurel**. Il exige une date réelle, mais ne la compare à rien : ni
  au jour courant, ni à `created`, ni à `updated`. Toute date valide passe.

Contrainte de gabarit sur `{iso_date}` : un gabarit en contient au plus un, et s'il en
contient un, il doit commencer par lui.

## Notes archivées

Par défaut, une note archivée reste dans le dossier de sa règle. La clé facultative
`archive_subfolder` permet à un vault de ranger ses notes archivées dans un sous-dossier
daté de ce dossier. Elle est à activer explicitement : **quand la clé est absente, rien ne
change** et le rapport est identique, octet pour octet, à celui d'une version antérieure.

```yaml
organization:
  scope: knowledge
  archive_subfolder: "archive/{year}"
  rules:
    - tag: kind/meeting
      folder: knowledge/meetings
```

Avec ce bloc, une note archivée `kind/meeting` va dans `knowledge/meetings/archive/2026`
quand sa date `created` tombe en 2026.

### Ce qui compte comme archivé

Le test est celui que l'index applique déjà au classement. Une note est archivée quand elle
a l'un de ces éléments :

- `archived: true` dans son frontmatter ;
- un `status` valant `archived`, `historical` ou `superseded` ;
- un tag listé dans [`archive_tags`](#le-bloc-tags--une-politique-de-tags-déclarée) (déclaré
  ou par défaut).

Deux choses ne rendent **pas** une note archivée : une date `invalid_at`, et le fait qu'une
autre note la remplace. Ni l'une ni l'autre n'envoie une note dans le dossier d'archive.

### Le motif

`archive_subfolder` est un motif de dossier, relatif au dossier de la règle de chaque note
gouvernée (pas au vault). Les antislashs sont lus comme `/`, et les barres obliques
extérieures sont retirées.

- `{year}` est le seul token. Il peut partager un segment avec du texte littéral :
  `archive-{year}`.
- Toute autre accolade, ou une accolade non appariée, est refusée.
- Le motif est validé comme un dossier de règle : pas de segment `..` ou `.`, pas de `:`,
  pas de chemin absolu, pas de segment vide, pas de segment caché (commençant par `.`), pas
  de nom réservé Windows, pas de point ou d'espace final.
- Aucun segment littéral ne peut être un dossier exclu, car le planner et l'index n'en lisent
  jamais. La comparaison est NFC plus repli de casse : le `_archive` exclu par défaut ne peut
  donc pas servir (ni `_Archive`). Un segment avec `{year}` est refusé quand un dossier exclu
  lui correspond avec quatre chiffres quelconques.

Une erreur de configuration au chargement fait échouer tous les tools, comme pour les autres
clés d'`organization`.

### L'année

`{year}` est l'année de la date `created` de la note, telle qu'écrite. Un datetime avec fuseau
garde son année écrite : aucune conversion en UTC.

`updated` n'est jamais utilisé. `{date}` d'un [gabarit de nom](#les-gabarits-de-nom) se
replie sur `updated`, mais pas l'année d'archive : `updated` bouge à chaque modification, et
archiver une note la modifie, donc le dossier attendu dériverait. Quand `created` manque ou
est inutilisable, la note n'a **aucun emplacement d'archive**. Elle n'est en place qu'à plat
dans le dossier de sa règle. Dans tout autre dossier, elle est `WRONG_FOLDER`, avec
`expected` valant le dossier de la règle et un `detail` de
`in <dossier> (archived, no created date)`. Le planner n'invente jamais une date.

Un motif sans `{year}` (`archive`) n'a besoin d'aucune date : la règle ci-dessus sur un `created`
absent ne vaut que pour les motifs avec `{year}`.

### Où une note archivée peut se trouver

| Situation | Verdict |
|---|---|
| Archivée, dans le bon dossier d'archive | En place. |
| Archivée, à plat dans le dossier de la règle | En place. La clé n'impose jamais un déplacement. |
| Non archivée, dans un dossier d'archive | `WRONG_FOLDER`, `expected` = le dossier de la règle. |
| Archivée, dans le mauvais dossier d'année ou plus profond | `WRONG_FOLDER`, `expected` = le bon dossier d'archive (le dossier de la règle quand `created` est inutilisable). |
| Archivée, ailleurs | `WRONG_FOLDER`, `expected` = le dossier d'archive (le dossier de la règle sans année utilisable). |

Le dossier d'archive d'`expected` est toujours écrit comme dans le motif. Sur un système de
fichiers insensible à la casse, le suffixe est comparé sans tenir compte de la casse (NFC
plus repli de casse) : un dossier nommé `Archive/2026` sur le disque satisfait
`archive/{year}` et n'est pas rapporté. Sur un système sensible à la casse, la comparaison
est exacte.

### Interactions

- **Dossiers de sujet.** Une note archivée en place, à plat ou dans son dossier d'archive,
  compte toujours pour `NO_STATE_NOTE` et `UNLINKED` de son sujet. Une note d'état archivée
  dans le dossier d'archive satisfait toujours `NO_STATE_NOTE`. Déplacer une note archivée
  entre le plat et l'archive ne change donc aucun écart, hormis son `rel_path`.
  Quand un dossier de sujet contient plusieurs notes d'état, `UNLINKED` nomme la première
  note vivante (non archivée) dans l'ordre des chemins, et une note d'état archivée seulement
  s'il n'en existe aucune autre.
- **Ordre des règles.** Une règle portée par un tag d'archive place les notes selon son propre
  dossier, avec l'ordre habituel (la première déclarée gagne). La clé ne supplante aucune
  règle.
- **Blocs d'accumulation.** Les séries et regroupements par nom suivent le dossier parent
  d'une note. Ils restent informatifs et hors de la projection du manifeste.
- **Manifestes.** `apply_organization_manifest` accepte un `move_replace_exact` vers
  `<dossier>/archive/2026/<nom>.md`. Le rapport projeté est mesuré par le même planner et
  garde sa forme. Le lot crée les dossiers manquants. Dans une cible de manifeste, écrire un
  dossier existant exactement comme sur le disque (sinon `target_case_mismatch`), même quand
  `expected` montre l'orthographe du motif : la note y est en place de toute façon. Un lot dont
  les nouveaux dossiers cibles ne diffèrent que par la casse ou par la forme de normalisation
  Unicode est refusé avec `target_folder_case_conflict`.
- **Mise à niveau.** Un exécutable antérieur à cette version refuse tout le `VAULT.yaml` avec
  une erreur de validation `extra_forbidden`, ce qui arrête son serveur. Mettre à niveau
  chaque installation avant de déclarer la clé.

## Le bloc `tags` : une politique de tags déclarée

Les règles de placement disent où va une note gouvernée. Elles ne disent rien d'une note
sans tag gouverné, d'une note qui en porte deux, d'un nom de sujet écrit de trois façons, ou
d'un espace de noms inventé par un client. Le bloc optionnel `tags`, à l'intérieur
d'`organization`, ferme cette brèche, et il est appliqué là où cela compte : à l'écriture,
pas seulement dans un rapport.

| Clé | Obligatoire | Rôle |
|---|---|---|
| `placement_namespace` | oui | L'espace de noms des tags de placement (`memory` quand les règles sont `memory/fact`, `memory/project`, ...). Chaque tag de règle y vit, ou nomme un sujet déclaré (voir [les règles de sujet](#les-règles-de-sujet)). |
| `markers` | non | Tags de règle qui peuvent accompagner le tag de placement comme marqueur transversal (`memory/decision` sur un fait qui tranche quelque chose). |
| `subject_namespace` | non | L'espace de noms qui nomme le sujet auquel une note appartient (`project`). |
| `subjects` | non | Le registre fermé des tags de sujet, chacun avec des `aliases` optionnels : les graphies à signaler plutôt qu'à accepter en silence. Une chaîne seule est un sujet sans alias. |
| `subject_exempt_tags` | non | Tags de placement dont les notes peuvent porter plusieurs sujets (une fiche personne se rattache à plusieurs projets). |
| `allowed_namespaces` | non | Les autres espaces de noms admis à côté de ceux du placement et du sujet (`org`, `meta`). Tout autre tag contenant `/` est refusé. |
| `archive_tags` | non | Tags qui marquent une note comme archivée pour le classement et pour la bibliothèque hors ligne. Défaut : `meta/archive`, `memory/archive`, `archive/compacted`, `archive/journal-digest`. Ici, une liste vide ou `null` ne déclare aucun tag d'archive ; cela ne restaure pas le défaut. Une clé `archive_tags` de premier niveau dans `VAULT.yaml`, hors de `organization`, l'emporte sur celle-ci et s'applique aussi sans politique de tags ; au premier niveau, `null` signifie que la clé est absente, donc cette liste ou le défaut s'applique, alors qu'une liste vide ne déclare aucun tag d'archive. Une note est aussi archivée par `archived: true` ou par un `status` valant `archived`, `historical` ou `superseded` ; les tags sont comparés après normalisation (casse repliée, `#` initial retiré, tags en ligne du corps inclus). Un exécutable plus ancien que cette version refuse un `VAULT.yaml` qui déclare cette clé, comme il le fait pour tout le bloc `tags` : mettre à jour chaque installation d'abord. |

La politique se lit ainsi. Une note porte **exactement un tag de placement** parmi les tags
de règle, éventuellement accompagné d'un marqueur ; **au plus un tag de sujet** pris dans le
registre, sauf si son tag de placement est exempté ; **aucun alias** d'un sujet enregistré,
nu (`heimdall`) ou préfixé (`projet/heimdall`) ; **aucun espace de noms non déclaré**, et
aucun tag `memory/*` qui ne soit pas un tag de règle. Les tags sans `/` qui ne sont pas des
alias sont des descripteurs libres et passent toujours. La comparaison ignore la casse, et
les occurrences `#tag` du corps comptent, de sorte qu'un frontmatter conforme ne peut pas
être défait par la prose.

Trois surfaces appliquent la même évaluation :

- `create_note_ai` refuse une note de la portée dont les tags effectifs enfreignent la
  politique, avec une erreur typée dont le `code` est `tag_policy_violation` et dont le
  message nomme chaque infraction et ce qui était attendu. Rien n'est écrit. La politique
  est lue au démarrage du serveur, avec le reste de `VAULT.yaml` : redémarre le serveur
  après l'avoir modifiée.
- `apply_organization_manifest` refuse, à la validation, un lot dont les notes
  **résultantes** enfreignent la politique de la configuration cible, avec le même code. Les
  notes que le lot ne touche pas ne sont pas jugées, pour qu'un nettoyage incrémental reste
  possible.
- `datacron reorganize` rapporte les trois natures d'écart décrites plus bas.

Une création conforme à la politique peut encore atterrir dans le mauvais dossier ou laisser
en retard la note d'état de son sujet. `create_note_ai` ne la refuse pas : sa réponse porte
un objet `organization` qui nomme le dossier attendu par la règle et les notes d'état du
sujet, comme décrit dans [discipline mémoire](memory-discipline.md).

Un vault sans ce bloc n'est pas jugé ; rien de tout cela n'existe tant que le vault ne le
déclare pas. La politique exige au moins une règle de placement, chaque marqueur et chaque
tag exempté doit être un tag de règle de placement, les tags de règle doivent être en
minuscules (le résolveur de règles les compare exactement, la politique les compare en
minuscules), un alias ne peut pas entrer en collision avec un tag de règle, et une clé
inconnue est un échec bruyant au chargement, comme partout ailleurs dans le bloc.

### Les règles de sujet

Une fois la politique déclarée, une règle peut être portée par un **tag de sujet du
registre** au lieu d'un tag de placement : `project/heimdall` vers
`_memory/subjects/perso/heimdall`. La règle se comporte comme les autres, la première
déclarée qui correspond gagne, et elle porte le dossier, le gabarit de nom et le plafond des
notes qu'elle gouverne. Ce qui change, c'est la lecture de la note : le dossier dit à quel
sujet elle appartient, le tag de placement dit toujours ce qu'elle est.

- La politique ne change pas. Une note gouvernée par une règle de sujet porte toujours
  **exactement un tag de placement** et au plus un marqueur ; le tag de la règle de sujet est
  jugé comme un sujet, jamais compté comme tag de placement. Une note avec un tag de sujet et
  sans tag de placement est `UNGOVERNED`, même quand une règle de sujet décide de son dossier.
- Un tag de règle qui n'est ni dans l'espace de placement ni un sujet déclaré est refusé au
  chargement, de même qu'un alias utilisé comme tag de règle. Les marqueurs et les tags
  exemptés doivent nommer des règles de placement, et au moins une règle de placement doit
  rester.
- L'ordre de déclaration fait le reste. Déclarer les règles des types qui doivent rester
  ensemble (`memory/contact`, `memory/preference`, ...) **avant** les règles de sujet, et les
  règles de sujet **avant** les règles de placement qui servent de repli aux notes sans sujet.
  Une règle de sujet déclarée en premier attirerait chaque fiche personne dans le dossier du
  sujet.
- La règle gagnante porte tout : déclarer `max_kb` sur chaque règle de sujet, car le plafond
  de `memory/fact` ne s'applique pas à un fait gouverné par son sujet.

### Ce que la politique ne couvre pas

- **Seules la création et les manifestes sont gardés.** `append_journal`,
  `patch_note_section`, `patch_note_preamble`, `rename_note_section`, `delete_note_section`, `move_note_section`
  et `revert_note` modifient un corps sans rejuger ses tags : une entrée qui écrit
  `#topic/x` en prose, ou une version historique restaurée, peut dériver.
  `datacron reorganize` mesure cette dérive ; c'est le contrôle à lancer après ces
  écritures, pas une raison d'écrire des tags en ligne.
- **Les tags en ligne suivent les heuristiques de l'extracteur.** Un `#tag` dans un span à
  un backtick ou dans un bloc de code délimité symétrique est ignoré ; un tag dans un bloc de
  code indenté, ou dans un bloc fermé par un marqueur d'une autre longueur, compte encore.
  Un tag en ligne commence par une lettre ASCII ou `_` et continue par des lettres ASCII,
  des chiffres, `_`, `-` et `/` ; un tag accentué ou contenant un point est tronqué au
  premier autre caractère. Écrire les tags dans le frontmatter, jamais en prose.
- **Toute installation de Datacron doit être mise à niveau avant de déclarer le bloc.** Un
  exécutable antérieur à la politique refuse tout le `VAULT.yaml` avec une erreur de
  validation `extra_forbidden`, ce qui arrête son serveur ; la clé n'est pas ignorée.
- **Le rapport JSON liste neuf compteurs même sans politique.** Les trois compteurs de
  politique valent alors toujours zéro, et `--kind` accepte leurs noms ; l'identité
  `scanned = governed + unmatched + skipped` et tous les autres champs sont inchangés.

```yaml
organization:
  scope: _memory
  rules:
    - tag: memory/contact
      folder: _memory/people
    - tag: project/heimdall
      folder: _memory/subjects/perso/heimdall
      max_kb: 121
    - tag: memory/fact
      folder: _memory/facts
      naming: "{iso_date}-{slug}"
    - tag: memory/decision
      folder: _memory/decisions
      naming: "{iso_date}-{slug}"
  tags:
    placement_namespace: memory
    markers: [memory/decision]
    subject_namespace: project
    subjects:
      - tag: project/heimdall
        aliases: [heimdall, projet/heimdall]
      - project/datacron
    subject_exempt_tags: [memory/contact]
    allowed_namespaces: [org, meta]
```

## Ce qui est mesuré, et ce qui ne l'est pas

Neuf écarts sont rapportés, et rien d'autre. Les trois premiers mesurent une note gouvernée
contre sa règle ; les trois suivants n'existent que si le vault déclare une politique
`tags` ; les trois derniers mesurent les dossiers de sujet et les blocs de code. Chacun
compare le vault à une intention déclarée : le planner n'invente jamais un placement, un
lien ni une note.

| Nature | Signification |
|---|---|
| `WRONG_FOLDER` | La note n'est pas dans le dossier que sa règle déclare. |
| `NAMING` | Le stem ne satisfait pas le gabarit de sa règle. |
| `OVER_SIZE` | La note dépasse le `max_kb` de sa règle. |
| `UNGOVERNED` | La note ne porte aucun tag de placement (politique déclarée seulement). |
| `UNKNOWN_TAG` | Un tag est l'alias d'un sujet enregistré, un sujet hors registre, un espace de noms non déclaré, ou un tag `memory/*` qui n'est pas un tag de règle (politique déclarée seulement). |
| `TAG_CARDINALITY` | Plusieurs tags de placement, ou plusieurs tags de sujet sur une note dont le tag de placement n'est pas exempté (politique déclarée seulement). |
| `NO_STATE_NOTE` | Un dossier de sujet contient au moins `state_note_min_notes` notes et aucune ne porte un tag `kind/*` (clé déclarée seulement). |
| `UNLINKED` | Une note d'un dossier de sujet datée à partir de `linking_since` ne porte aucun wikilink vers la note d'état du dossier (clé déclarée seulement). |
| `UNBALANCED_FENCE` | Le corps d'une note gouvernée compte un nombre impair de lignes de délimitation de bloc de code. |

### Notes d'état et rattachements

Un **dossier de sujet** est le dossier d'une [règle de sujet](#les-règles-de-sujet) : une
règle dont le tag vit dans le `subject_namespace` de la politique. Les deux clés exigent
donc une politique `tags` avec un `subject_namespace` ; en déclarer une sans lui est refusé
au chargement plutôt que mesuré comme rien. Seules comptent les notes gouvernées qui sont
réellement dans le dossier de la règle ; une note mal placée est déjà `WRONG_FOLDER`.

La **note d'état** d'un dossier se reconnaît à un tag de l'espace `kind` (`kind/platform`,
`kind/development`, `kind/mission`), jamais à son stem. Un dossier peut en contenir
plusieurs ; n'importe laquelle satisfait un lien. `NO_STATE_NOTE` est rapporté une fois
par dossier : son `rel_path` est le dossier, son `detail` le nombre de notes, et il se
trie avec les écarts de notes par chemin.

`UNLINKED` s'applique aux notes que la convention demande de rattacher, et à elles
seulement : une note dont la date calendaire (`created`, puis `updated`, la même que pour
`{date}`) est égale ou postérieure à `linking_since`, qui n'est pas elle-même une note
d'état, et dont le stem ne contient pas `-history-` (une note d'historique scindée se
nomme `<sujet>-history-<periode>`). Le stock antérieur n'est pas repris. Une note est
rattachée quand l'une de ses cibles `[[...]]` nomme une note d'état de son dossier par son
**stem**, par son **titre** de frontmatter ou par l'un de ses **alias**, sans tenir compte
de la casse ; `[[cible#ancre]]` et `[[cible|libellé]]` comptent pour `cible`, un wikilink
dans un bloc de code délimité ne compte pas. Quand le dossier n'a pas de note d'état, aucun
`UNLINKED` n'est rapporté : le dossier est soit sous le seuil, soit déjà `NO_STATE_NOTE`.

`UNBALANCED_FENCE` n'a besoin d'aucune clé. Une ligne de délimitation est une ligne du
corps qui commence par trois accents graves après au plus trois espaces d'indentation ;
l'ouverture et la fermeture suivent la même règle, donc un corps équilibré en compte un
nombre pair. Une délimitation par tildes (`~~~`) est hors périmètre. L'écart compte parce
qu'une scission de note sur une ligne située dans un bloc de code laisse le reste de la
note non analysé : le sélecteur de sections ne voit plus les titres qui suivent, alors
que l'index reste sain.

La règle est une heuristique par ligne, et ses limites sont mesurées, pas garanties. Une
délimitation ouverte avec quatre accents graves ou plus qui contient une ligne à trois
accents graves, et une délimitation fermante suivie de texte sur la même ligne, sont
comptées par la même règle, de sorte qu'un tel corps peut être rapporté comme
déséquilibré ou passer pour équilibré. Un corps dont la toute première ligne est une
délimitation indentée de quatre espaces est mesuré comme non indenté, parce que l'analyseur
de frontmatter retire les espaces de tête du corps. L'exclusion des wikilinks suit la même
parité, donc un lien dans un tel bloc peut encore compter comme un lien. Les fins de ligne
sont ramenées à LF avant le comptage, de sorte qu'une note en CRLF se mesure de la même
façon depuis le système de fichiers et depuis un payload de manifeste.

**Sans politique `tags`, une note qu'aucune règle ne réclame n'est pas un écart.** Elle est
comptée dans `unmatched`, et Datacron ne lui invente jamais un placement. C'est une
propriété du modèle, pas une tolérance : un vault peut contenir autant de notes non
gouvernées qu'il le souhaite. Avec une politique déclarée, une telle note reste comptée dans
`unmatched` et est en plus rapportée comme `UNGOVERNED`, de sorte que l'identité ci-dessous
reste vraie.

Une note que le planner ne parvient pas à lire est reportée dans `skipped` avec son motif.
Il en va de même d'un dossier qu'il ne parvient pas à lister, sous la forme `dossier/` : les
notes qu'il contient n'ont pas été vues. Ni l'une ni l'autre n'interrompt le balayage.

Les écarts sont triés par chemin puis par nature, jamais par l'ordre de parcours du
système de fichiers : deux exécutions sur un vault inchangé rendent le même rapport.

### Quels tags comptent

Les tags effectifs d'une note agrègent deux sources : le champ `tags` du frontmatter **et**
les occurrences `#tag` présentes dans le corps. Ils sont mis en minuscules, dédupliqués, et
conservent l'ordre de première apparition.

Les tags de prose ayant exactement la forme d'une couleur hexadécimale sont écartés. Les
tags du frontmatter ne sont jamais filtrés.

Conséquence à connaître : un `#tag` écrit dans le corps participe à la résolution. Il peut
donc changer la règle gagnante, et par là le placement attendu, selon les autres tags
présents et l'ordre des règles.

## Mesurer : `datacron reorganize`

```text
datacron reorganize --vault G:\mon-vault --dry-run
datacron reorganize --vault G:\mon-vault --dry-run --json
datacron reorganize --vault G:\mon-vault --dry-run --kind NAMING
datacron reorganize --vault G:\mon-vault --dry-run --freshness-days 60
datacron reorganize --vault G:\mon-vault --dry-run --freshness-by-type
```

| Option | Rôle |
|---|---|
| `--vault`, `-v` | Racine du vault. Repli : `DATACRON_VAULT_ROOT`, puis le répertoire courant s'il contient un `VAULT.yaml` sous `.datacron`. |
| `--dry-run` | **Obligatoire.** Aucun autre mode n'existe, et le drapeau ne doit jamais devenir implicite. |
| `--json` | Rapport machine stable au lieu du texte. |
| `--kind` | Restreint le rapport à une nature : `WRONG_FOLDER`, `NAMING`, `OVER_SIZE`, `UNGOVERNED`, `UNKNOWN_TAG`, `TAG_CARDINALITY`, `NO_STATE_NOTE`, `UNLINKED` ou `UNBALANCED_FENCE`. |
| `--freshness-days N` | Liste en plus les notes d'état dont `last_verified` manque, date de plus de `N` jours (entier positif) ou est invalide/futur (fonctionne aussi sans `VAULT.yaml`). Informatif : le code de sortie ne change pas. |
| `--freshness-by-type` | Liste en plus les notes gouvernées `stale`, `unverified` ou `invalid` au regard du `review_after_days` de leur propre règle. Informatif : le code de sortie ne change pas. |
| `--series-min N` | Liste en plus, par dossier, les groupes d'au moins `N` notes (entier, minimum 2) qui partagent une clé de série. Informatif : le code de sortie ne change pas. Exige un `VAULT.yaml`. |
| `--cluster-min N` | Liste en plus, par dossier, les groupes d'au moins `N` notes (entier, minimum 2) qui ne portent aucun tag de sujet et partagent un préfixe de nom. Informatif : le code de sortie ne change pas. Exige un `VAULT.yaml`. |
| `--accumulation-folder REL` | Dossier relatif au vault, répétable. Restreint les blocs de séries et de regroupements par nom à ces dossiers. Passé sans `--series-min` ni `--cluster-min`, c'est une erreur de configuration (code de sortie `2`). |

`--dry-run` est exigé explicitement. Omis, la commande refuse de s'exécuter. Une valeur de
`--kind` inconnue liste les valeurs attendues.

### Fraîcheur des notes d'état

Une session qui vérifie une note d'état renseigne sa clé de frontmatter `last_verified`.
Avec `--freshness-days N`, le rapport liste chaque note gouvernée portant un tag `kind/*`
dont `last_verified` manque, ou date de plus de `N` jours par rapport à la date
d'exécution (date calendaire UTC). Une note vérifiée il y a exactement `N` jours n'est pas
listée. La liste est triée par chemin et ne change jamais le code de sortie : c'est une
aide à la lecture, pas un écart.

### Fraîcheur par type

`--freshness-by-type` applique les [délais de revérification](#délais-de-revérification) à
chaque note gouvernée, avec le même verdict que celui de `recall` et `session_context`. Il
liste les notes `stale`, `unverified` ou `invalid`, triées par chemin ; les notes fraîches et
les types sans délai sont omis. Comme `--freshness-days`, il ne change jamais le code de
sortie, et il est absent du plan quand l'option n'est pas passée : déclarer un délai ne
déplace donc jamais le hash du plan qui lie un manifeste. Les deux options se combinent.

Sans règle déclarée, la commande ne rapporte pas une erreur : elle indique qu'il n'y a rien
à mesurer.

### Accumulation : séries et regroupements par nom

Un dossier peut se remplir d'une note par événement alors que chaque note, prise seule, est
bien placée : le nombre d'écarts reste alors à zéro. Deux blocs rendent cette accumulation
visible. Comme les blocs de fraîcheur, ils sont purement informatifs : ils n'ajoutent jamais
d'écart et ne changent jamais le code de sortie. Contrairement à `--freshness-days`, ils
exigent toujours un `VAULT.yaml`.

`--series-min N` liste, par dossier, les groupes d'au moins `N` notes qui partagent une clé
de série. La clé se calcule à partir du nom de fichier :

1. Une date `YYYY-MM-DD-` valide en tête est retirée.
2. Le reste est découpé sur `-`.
3. La clé est formée des mots qui précèdent le premier jeton numérique, en minuscules
   (`Media-Harvest-V2` donne `media-harvest`). Un jeton numérique est un `v` facultatif
   suivi de chiffres ASCII, éventuellement pointés : `2`, `v2`, `1.9.3`.

| Nom de fichier | Clé de série |
|---|---|
| `2026-11-12-epoxy-release-v2-32-0` | `epoxy-release` |
| `2026-11-20-epoxy-cc2-wave-23` | `epoxy-cc2-wave` (`cc2` est un mot, pas un nombre) |
| `2026-12-07-media-harvest-v1.9.3-release` | `media-harvest` |

Une note sans jeton numérique n'appartient à aucune série. Un nom dont le premier mot est un
nombre (une fois la date retirée), ou qui n'est qu'une date, n'appartient à aucune série ni à
aucun regroupement.

`--cluster-min N` liste, par dossier, les regroupements par nom d'au moins `N` notes qui ne
portent aucun tag de sujet et partagent un préfixe de nom. Comme la clé de série, la clé de
regroupement se calcule une fois la date de tête retirée :

- Quand le nom commence par un sujet déclaré ou un de ses alias (plus longue correspondance ;
  une égalité entre deux sujets vaut absence de correspondance), le groupe est rapporté avec
  le tag de ce sujet, et sa clé est le dernier segment de ce tag, même quand c'est un alias
  qui a correspondu. Ces notes ont probablement perdu leur tag de sujet.
- Sinon la clé est le premier mot du nom, étendu tant que toutes les notes du groupe
  partagent le mot suivant, et le sujet vaut `null` (le rapport texte l'omet). C'est un projet
  probablement absent du registre des sujets.

Le même test "aucun tag de sujet" alimente une indication à l'écriture : après un
`create_note_ai` réussi, l'objet `organization` du reçu peut porter `name_subject` et
`next_step` quand le nom de la nouvelle note commence par un sujet enregistré ou un alias et que
la note ne porte aucun tag de sujet (voir [discipline mémoire](memory-discipline.md)).
L'indication applique la même correspondance de noms et, comme le bloc de regroupements, elle
ignore les notes d'état, les notes d'historique (noms en `-history-`) et les noms qui
commencent par un nombre. `--cluster-min` rapporte après coup, par dossier, les groupes d'au
moins `N` notes de ce genre ; l'indication concerne les notes à venir, et retaguer les notes
existantes passe par un manifeste de réorganisation, décidé par le propriétaire.

`--accumulation-folder REL` restreint les deux blocs aux dossiers donnés (relatifs au vault)
et peut être répété. Il désigne le dossier parent exact d'une note, sans descendre dans les
sous-dossiers. Graphies acceptées : les barres obliques inverses sont lues comme `/`, un `./`
en tête et un `/` final sont ignorés, et les séparateurs répétés sont fusionnés. Un chemin
absolu, une lettre de lecteur, un segment `..` ou une valeur vide est une erreur de
configuration (code de sortie `2`), comme l'est l'option passée sans `--series-min` ni
`--cluster-min`. `.` et `./` sont acceptés et désignent la racine du vault, où aucune note
gouvernée ne peut se trouver : ils donnent un bloc vide. La casse est comparée comme le fait le système de fichiers (insensible
sous Windows et sur les volumes macOS par défaut, exacte ailleurs).

Les deux blocs ne mesurent que les notes situées dans `organization.scope`, et écartent les
notes d'état, les notes `-history-` et les pages de bibliothèque générées (notes dont la
valeur de frontmatter `library_generated` est lue par YAML comme vraie ou comme non vide, donc
`true`, `yes` et aussi une chaîne non vide ; `false` ou une clé absente ne compte pas). Le
bloc des regroupements par nom écarte aussi les notes qui portent déjà un tag de sujet. Un
sujet déclaré dont le tag se termine par un nom commençant par un nombre (par exemple
`7-wonders` ou `v2-api`) n'est jamais rapporté comme regroupement, car un nom qui commence par
un nombre n'appartient à aucun regroupement. Un `VAULT.yaml` sans aucune règle donne des
blocs vides. Les blocs sont hors de la projection du
manifeste : `apply_organization_manifest` n'en est pas affecté, et ils sont absents du plan
quand leur option n'est pas passée.

Limites connues :

- La mesure ne lit que les noms : une note nommée d'après un thème plutôt que d'après son
  projet n'est pas regroupée sous le projet.
- Une série dont les notes ne portent aucun nombre n'est pas vue.
- Deux graphies d'une même série (`name-v1-2-0-release` et `name-release-1-2-0`) donnent deux
  clés.
- Un nom ne correspond à un sujet que si les deux écrivent leurs séparateurs de mots avec `-`.

Datacron ne propose ni déplacement ni fusion à partir de ces blocs : ils signalent, le
propriétaire décide.

### Codes de sortie

| Code | Signification |
|---|---|
| `0` | Aucun écart. |
| `1` | Au moins un écart. |
| `2` | Le vault ou sa configuration n'a pas pu être lu. |

Les entrées ignorées et les blocs informatifs ne comptent pas : un rapport peut en lister et
sortir quand même à `0`.

**`1` n'est pas une erreur.** La séparation entre `1` et `2` existe pour qu'un écart
reste détectable en intégration continue sans faire échouer le job pour une mauvaise
raison. Une configuration invalide, une portée absente ou un vault illisible donnent `2`.

### Sortie texte

```text
Organization report for G:\mon-vault
  scanned 392 notes, 391 governed, 1 out of scope
  WRONG_FOLDER     0
  NAMING           0
  OVER_SIZE        0
  UNGOVERNED       0
  UNKNOWN_TAG      0
  TAG_CARDINALITY  0
  NO_STATE_NOTE    0
  UNLINKED         0
  UNBALANCED_FENCE 0
No deviation found.
```

Avec `--freshness-days 60`, un bloc suit les compteurs, une ligne par note d'état
périmée :

```text
Freshness (older than 60 days): 2
  knowledge/subjects/alpha/alpha.md (project/alpha, 74 days)
  knowledge/subjects/beta/beta.md (project/beta, never verified)
```

Avec `--freshness-by-type`, un bloc liste chaque note à revérifier :

```text
Freshness by type (review_after_days): 2
  knowledge/facts/cache-policy.md (memory/fact, stale, 43 of 30 days)
  knowledge/facts/retry-budget.md (memory/fact, unverified, window 30 days)
```

Avec `--series-min 3` et `--cluster-min 3`, un bloc suit pour chaque option, dans la langue
du CLI (les exemples de fraîcheur ci-dessus sont en anglais ; ce bloc reprend la sortie
française telle quelle) :

```text
Séries (au moins 3 notes) : 1
  knowledge/releases : epoxy-release (5 notes)
Regroupements par nom (au moins 3 notes) : 2
  knowledge/facts : epoxy-cc2 (4 notes)
  knowledge/facts : media-harvest (3 notes, sujet project/media-harvest)
```

## Le contrat JSON

`--json` rend un document dont le schéma est identifié par `organization-plan-v2`. La
sérialisation est déterministe : indentation de deux espaces, clés triées, caractères
non-ASCII conservés tels quels. La version 2 ajoute les trois compteurs de dossier et de
bloc de code et les champs optionnels `freshness` et `type_freshness` ; chaque champ de la
version 1 garde son sens.

| Champ | Contenu |
|---|---|
| `schema` | `organization-plan-v2` |
| `vault_root` | Racine mesurée |
| `scope` | Portée déclarée |
| `scanned` | Notes admises dans la portée |
| `governed` | Notes qu'une règle réclame |
| `unmatched` | Notes admises qu'aucune règle ne réclame |
| `counts` | Nombre d'écarts par nature, une clé par nature ; les clés sont triées alphabétiquement dans le document sérialisé, et l'ordre déclaré des natures s'applique au rapport texte |
| `deviations` | Liste d'écarts : `rel_path`, `kind`, `tag`, `detail`, `expected` |
| `skipped` | Notes illisibles, et dossiers impossibles à lister (`rel_path` finit par `/`) : `rel_path`, `reason` |
| `freshness` | Présent seulement avec `--freshness-days` : `rel_path`, `tag`, `last_verified`, `age_days` (`null` quand la date manque) |
| `type_freshness` | Présent seulement avec `--freshness-by-type` : `rel_path`, `tag`, `status`, `review_after_days`, `last_verified`, `age_days` (`null` sauf pour `stale`) |
| `series` | Présent seulement avec `--series-min` : `folder`, `key`, `count` |
| `name_clusters` | Présent seulement avec `--cluster-min` : `folder`, `key`, `count`, `subject` (`null` quand le nom ne correspond à aucun sujet déclaré) |

L'identité `scanned = governed + unmatched + skipped` est toujours vraie : une note que le
planner ne peut pas lire est balayée, puis ignorée, et n'est ni gouvernée ni hors règle ;
une entrée `dossier/` compte de la même façon, une seule fois, quel que soit son contenu.
Un écart de dossier (`NO_STATE_NOTE`) a le dossier pour `rel_path` ; il ne change aucun
des compteurs.

```json
{
  "counts": {
    "NAMING": 0,
    "NO_STATE_NOTE": 0,
    "OVER_SIZE": 0,
    "TAG_CARDINALITY": 0,
    "UNBALANCED_FENCE": 0,
    "UNGOVERNED": 0,
    "UNKNOWN_TAG": 0,
    "UNLINKED": 0,
    "WRONG_FOLDER": 0
  },
  "deviations": [],
  "governed": 391,
  "scanned": 392,
  "schema": "organization-plan-v2",
  "scope": "knowledge",
  "skipped": [],
  "unmatched": 1,
  "vault_root": "G:\\mon-vault"
}
```

## Mesurer, puis appliquer

Les deux moitiés de la fonctionnalité sont séparées, et l'ordre est le bon sens :

- `datacron reorganize` **mesure** l'écart. Il est en lecture seule, et ne propose ni plan
  d'action ni commande à lancer.
- Le tool MCP `apply_organization_manifest` **applique** un lot adressé par contenu, en deux
  temps : `mode="validate"` rend un jeton lié à l'état exact admis, puis `mode="apply"`
  n'agit que si ce jeton exact lui est présenté.

Le rapport projeté qu'une validation signe est le même rapport à neuf natures que
`reorganize` rend, calculé à partir des octets des payloads du lot : un payload qui
introduit un bloc de code déséquilibré ou retire un lien se voit dans
`projected_report_sha256` avant toute écriture. La projection n'a pas de date
d'exécution, elle ne porte donc jamais le champ `freshness` ; le rapport final après
application est calculé sans lui aussi, et les deux empreintes coïncident.

Voir le [guide utilisateur](user-guide.md) pour l'usage du tool, et la
[santé opérationnelle](operational-health.md) pour la fenêtre de maintenance qu'une
application exige.

## Exemple complet

Cet exemple est une **illustration**, pas un défaut ni une recommandation. Les tags et les
dossiers ci-dessous ne sont fournis par Datacron d'aucune manière : ils viennent
entièrement du vault qui les déclare.

```yaml
organization:
  scope: knowledge
  rules:
    - tag: kind/meeting
      folder: knowledge/meetings
      naming: "{iso_date}-{slug}"
      max_kb: 64
    - tag: kind/journal
      folder: knowledge/journal
      naming: "{date}-{slug}"
    - tag: kind/reference
      folder: knowledge/reference
      naming: "{slug}"
```

Lecture de cet exemple :

- une note portant `kind/meeting` doit vivre dans `knowledge/meetings`, s'appeler
  `2026-08-31-revue-trimestre.md` par exemple, et peser au plus 65536 octets ;
- une note portant `kind/journal` doit porter la date de son propre frontmatter, ce qui est
  une contrainte plus forte que la précédente ;
- une note portant `kind/reference` n'est contrainte que sur son dossier ;
- une note portant à la fois `kind/meeting` et `kind/reference` est gouvernée par
  `kind/meeting`, parce que cette règle est déclarée en premier ;
- une note ne portant aucun de ces trois tags est hors périmètre, et n'apparaît que dans
  `unmatched`.

## Pour aller plus loin

- [Conventions du vault (SPEC)](spec.md) : contrat du sidecar `.datacron/` et du frontmatter.
- [Guide utilisateur](user-guide.md) : usage quotidien depuis Claude.
- [Santé opérationnelle](operational-health.md) : durabilité, `get_health`, fenêtres de maintenance.
