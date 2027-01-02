---
title: Santé opérationnelle, mode lecture seule certifié et politique de durabilité
verified: 2026-09-20
tested_on: "Datacron 2026.0828.01 / MCP stdio / mcp 2.3.0 / Python 3.11.15"
---

# Santé opérationnelle, mode lecture seule certifié et politique de durabilité

**Français** | [English](../en/operational-health.md)

## `get_health`

`get_health` est un outil MCP en lecture seule destiné à fournir des preuves aux opérateurs et
aux acheteurs. Il ne répare pas l'index, ne récupère pas les opérations en attente, ne purge
pas l'historique et n'écrit pas de résultat en cache.

La réponse contient :

- `status`, `server_version` et le drapeau `read_only` actif ;
- `index` : compteur de génération terminée, hash de génération déterministe, dernier
  horodatage d'indexation stocké par note exposé sous `last_reindex`, nombres de notes
  indexées/vivantes, nombre de chunks, cohérence chemin-et-hash-de-contenu, nombre d'entrées
  obsolètes, nombre de divergences de hash d'octets et secondes d'obsolescence ;
- `integrity` : compteurs en lecture seule vivants pour les incohérences d'ID, les wikilinks
  cassés (`broken_wikilinks`) et leur sous-ensemble bloquant (`broken_wikilinks_misdirected`),
  les notes Markdown à EOL mixtes, les cycles de `supersedes` et les erreurs de lecture, de
  décodage ou de parsing du frontmatter ;
- `vault_checksum` : rollup SHA-256 des chemins relatifs triés et des hashes de contenu de note
  exacts aux octets, sur toute note Markdown lisible hors répertoires cachés et de build -
  y compris les dossiers que `excluded_folders` écarte des lectures admises, de l'indexation et
  des compteurs d'intégrité, et portant son propre `notes_count` parce que cette portée est plus
  large que celle sur laquelle `integrity` rapporte ;
- `durability` : backend filesystem, support du flush de répertoire, mode sélectionné,
  condition de politique et de durabilité `writes_allowed`, présence d'au moins un chemin
  d'écriture configuré (`write_paths_configured`) et leur conjonction
  (`effective_writes_enabled`). Cette conjonction est un prérequis de politique/configuration,
  pas la preuve que les ACL, l'espace libre, l'état de récupération ou une E/S concrète
  autoriseront l'écriture ;
- `recovery` : `pending_batch`, présent et vrai tant qu'un lot d'organisation attend sa récupération (la
  prochaine écriture le termine dès qu'aucun autre programme ne tient ses fichiers), besoin
  éventuel de réparer explicitement des opérations bloquées, leur nombre et,
  avec `detail=full`, des preuves bornées sans contenu de note, ainsi que `unexpected_entries`,
  les chemins relatifs au vault des fichiers d'un répertoire de reprise que la reprise ne sait pas
  classer (voir plus bas). Il reflète le dernier balayage de reprise de n'importe quel écrivain
  de ce serveur, y compris les écrivains de domaine de runbook : ils partagent un même journal
  d'opérations. `datacron ops repair` s'exécute dans son propre processus : il relit le journal,
  de sorte que les opérations et entrées qu'il n'a pas résolues restent signalées pour lui, et la
  vue `recovery` du serveur se met à jour au prochain balayage de reprise du serveur (sa prochaine
  écriture, ou un redémarrage) ;
- `backup` : la sauvegarde régulière du vault mémoire, lue uniquement dans le fichier de réglages
  de cet ordinateur : `configured`, `last_success`, `last_complete`, `late`, et `last_error` sous
  forme de clé de catalogue comme `backup.error.destination_unavailable`, jamais un chemin. Il ne
  change pas `status`. `late` est faux quand une copie d'urgence ou verrouillée complète
  est plus récente que le délai choisi pour le rappel ; les deux dates restent celles de la
  sauvegarde régulière. `session_context` ajoute une ligne sous `warnings` quand une sauvegarde
  configurée a échoué ou est en retard, et rien sinon ;
- `scrubber` : dernier scrub terminé, passe et génération d'index courantes, couverture, octets
  vérifiés, état des sentinelles et preuves d'anomalies chemin/type ;
- `invariants` : I1 à I15 depuis le `reliability_evidence.json` packagé.

Le scan est intentionnellement non mis en cache et en O(chemins Markdown + total des octets
Markdown lisibles + lignes d'index). Ne l'interroge pas comme un endpoint de métriques à haute
fréquence.

### Batchs d'organisation bloqués

Avant `apply_organization_manifest`, arrête tous les clients et serveurs Datacron et réalise une
sauvegarde exacte aux octets, vérifiée et hors du vault, des notes affectées et du répertoire
`.datacron` complet. Conserve-la jusqu'à ce que la réponse d'application, le reconcile de l'index,
l'oracle planner et les contrôles de santé soient tous verts.

[`datacron export`](backup-and-transfer.md) produit une archive vérifiée de la mémoire, de `.datacron` et des dossiers d'écriture.

`datacron ops inspect --vault CHEMIN` rapporte les blocages ordinaires et ceux des batchs
d'organisation. Une raison commençant par `pending_batch_` relève d'une transaction entière : les
deux actions sont indiquées indisponibles, car `ops repair`, limité à une note, ne peut pas résoudre
un membre en sécurité tant que le reste du batch demeure en attente. Arrête tous les writers et ne
supprime ni ne modifie le reçu pending, le stage, l'operation log ou l'historique adressé par
contenu. Préserve une copie forensique, puis restaure la sauvegarde pré-application complète et
vérifiée comme un seul rollback de maintenance hors ligne. Sans cette sauvegarde, arrête-toi et
préserve les preuves pour une récupération manuelle ; ne force ni ne mets en quarantaine un seul
membre. Redémarre Datacron, relance `datacron ops inspect`, puis réconcilie ou réindexe et vérifie
`get_health` avant de reprendre les écritures.

### Une note changée hors de Datacron pendant une écriture

Quand une écriture a été interrompue et qu'un autre programme a ensuite changé la note, Datacron ne
choisit pas entre les deux textes : chaque écriture répond `recovery_required`, et `datacron ops
inspect --vault CHEMIN` nomme la note, son `operation_id` et le hash actuel du fichier. Si
ta mémoire est dans un vault séparé, ajoute `--memory-vault CHEMIN` aux deux commandes : sans cela,
la réponse peut être que rien n'est bloqué. Pour chaque choix disponible, `inspect` affiche aussi la
commande complète, prête à copier. Choisis :

- `adopt-disk` garde la note telle qu'elle est maintenant sur le disque ;
- `restore-before` remet le texte d'avant l'écriture interrompue. Le texte actuel va dans
  l'historique.

```powershell
datacron ops repair --vault CHEMIN --operation-id ID --action adopt-disk --expected-disk-hash HASH --confirm ID
```

Relance ensuite `datacron ops inspect` : il liste ce qui bloque encore.

### Entrées inattendues dans les répertoires de reprise

La reprise lit `.datacron/oplog/pending` et les répertoires `pending` et `stage` des batchs
d'organisation. Les fichiers de métadonnées du système (`desktop.ini`, `.DS_Store`, `Thumbs.db`,
AppleDouble `._*`) y sont ignorés. Toute autre entrée, comme un fichier déposé à la main ou la
copie de conflit d'un manifeste pending créée par un client de synchronisation, n'est pas
devinée : le serveur démarre quand même et sert les lectures, chaque écriture est refusée avec
`recovery_required` en nommant l'entrée, et `get_health` la liste sous
`recovery.unexpected_entries`. `datacron ops inspect` liste chacune de ces entrées à côté des
opérations bloquées. Sans aucun writer Datacron en cours, examine chaque entrée, déplace-la hors
du répertoire `.datacron`, puis réessaie.

Une dernière ligne de l'operation log coupée par un arrêt brutal ou une coupure de courant est
réparée par la reprise : un fragment qui n'est pas du JSON valide est coupé jusqu'au dernier
enregistrement complet et sauvegardé à côté du journal sous `operations.jsonl.torn-<horodatage>`.
Un enregistrement complet qui n'a perdu que son retour à la ligne est laissé en place pour un
opérateur.

Ce cas se voit à ce que chaque écriture est refusée avec `operation log does not end at a JSONL
boundary`, et le journal du serveur le nomme : `The operation log ends with a complete record that
has no trailing newline at byte offset <n>`. La reprise n'ajoute jamais elle-même le retour à la
ligne, car elle ne sait pas distinguer un enregistrement validé d'octets écrits à la main. Pour
rétablir les écritures :

1. Arrête chaque serveur Datacron, la Companion et la CLI qui utilisent le vault.
2. Copie `.datacron/oplog/operations.jsonl` quelque part hors du répertoire `.datacron`.
3. Vérifie que la dernière ligne du journal est un objet JSON entier : elle commence par `{` et
   finit par `}`. Sinon, arrête-toi là et garde la copie : ce n'est pas ce cas.
4. Depuis la racine du vault, ajoute exactement un octet de saut de ligne (LF, pas CRLF) à la fin
   du fichier, et rien d'autre. Sous Linux ou macOS :

    ```sh
    printf '\n' >> .datacron/oplog/operations.jsonl
    ```

    En PowerShell :

    ```powershell
    [IO.File]::AppendAllText("$PWD\.datacron\oplog\operations.jsonl", "`n")
    ```

5. Redémarre Datacron, lance `datacron ops inspect`, et vérifie `get_health` avant de reprendre
   les écritures.

En mode Dual-Vault, le répertoire `.datacron` est celui du vault mémoire.

### Définition de l'obsolescence d'index

Une correspondance exacte indexé-vers-vivant sur le chemin et le hash de contenu rapporte `0.0`,
même quand l'index ne contient aucun horodatage. L'ID ne participe pas à ce booléen de cohérence ;
inspecte `integrity.id_mismatches` pour les désaccords d'identité. Quand des lignes diffèrent,
l'obsolescence est la différence positive entre le mtime le plus récent d'un fichier vivant et le
dernier horodatage d'indexation de note stocké. Si cet horodatage est indisponible ou s'il n'existe
aucun mtime de note vivante, elle rapporte `null`. Inspecte toujours `consistent_with_vault` et
`stale_entries` ; une ligne supprimée peut être obsolète même quand la différence d'horodatage est
nulle.

`stale_entries` inclut les ajouts de chemin, les suppressions de chemin et les changements de
hash de contenu. `hash_divergences` ne compte que les chemins présents dans les deux vues dont
le hash stocké diffère du SHA-256 exact aux octets courant sur disque. Le `generation` numérique
avance après qu'un reconcile incrémental a changé l'état complet de l'index, ainsi qu'après chaque
publication réussie d'un reindex complet, y compris vide. `generation_hash` reste le rollup
déterministe des lignes chemin, ID et hash de contenu indexées. Malgré son nom public,
`last_reindex` vaut `MAX(notes.indexed_at)`, pas l'heure de fin d'un reconcile : une passe qui ne
fait que supprimer peut avancer `generation` sans le modifier.

La santé reste `degraded` quand l'index est à jour mais que le scan vivant trouve des
incohérences d'ID, des wikilinks mal dirigés, des notes à EOL mixtes, des cycles de `supersedes`
ou des erreurs de lecture, de décodage ou de parsing du frontmatter. Cela sépare la fraîcheur de
l'index du backlog connu de nettoyage de contenu.

Les wikilinks cassés sont jugés par classification, pas par nombre. Un lien dont la cible
n'existe nulle part (`nonexistent`) est un lien d'intention : certains vaults s'en servent pour
marquer une note qui reste à écrire, donc il compte dans `broken_wikilinks` sans empêcher
`healthy`. Un lien dont la cible existe sous un autre titre ou un autre alias
(`existing_under_other_title_or_alias`) est toujours une erreur : il compte dans
`broken_wikilinks_misdirected` et maintient `degraded`. Sans cette distinction, une convention
d'écriture légitime fige `status` sur `degraded` en permanence, et le seul champ censé alerter
devient un champ qu'on apprend à ignorer.

Un lien se résout comme le lecteur le résout pour `get_backlinks` : par titre, puis par nom de
fichier, puis par alias, et seulement quand les trois échouent, par chemin dans le vault, avec ou
sans le suffixe `.md` et un `/` initial, sans tenir compte de la casse
(`[[_memory/subjects/perso/heimdall/heimdall]]`). Un chemin relatif à la note qui pointe n'est
pas résolu.

Une anomalie du scrubber est différente : la santé de haut niveau devient `critical`. Un point de
contrôle lisible peut porter des anomalies issues d'une comparaison directe d'octets du filesystem
primaire ou d'un contrôle de sentinelle configuré. Si le point de contrôle ne peut pas être lu ou
validé, la santé synthétise à la place une anomalie transitoire `checkpoint_unreadable` en mémoire.
`get_health` ne démarre jamais de scrub et ne répare aucune anomalie ; il lit le point de contrôle
durable quand c'est possible et signale autrement cet échec de lecture. Voir
[Scrubber d'intégrité](integrity-scrubber.md) pour le contrat d'exécution, de budget, de reprise
et de sentinelle.

### Ce que le scan regarde

Les compteurs d'`integrity` portent sur les notes admises par le `VAULT.yaml` courant :
`excluded_folders` et `excluded_files` sont rechargés à chaque scan. Le reader et l'index de longue
durée utilisent la politique capturée au démarrage du serveur ; après une modification de ces
réglages, redémarre le serveur et réconcilie l'index avant d'attendre l'accord des trois vues. Un
défaut situé dans un dossier exclu n'est pas signalé, et `get_note` refuse un tel chemin avec
`note_not_admitted`.

L'exclusion gouverne à la fois l'admission en lecture et en écriture (`admits_note_path`). Les
mutateurs ordinaires sur une note comme `apply_organization_manifest` refusent les chemins situés
dans `excluded_folders` ou couverts par `excluded_files`, même s'ils relèvent de
`DATACRON_WRITE_PATHS`, et `apply_organization_manifest` impose en plus de rester dans le
`organization.scope` live inchangé.

`vault_checksum` est l'exception délibérée. Il reste exhaustif et porte son propre `notes_count`,
donc les deux nombres diffèrent quand au moins une note Markdown lisible est réellement exclue.
Le restreindre changerait silencieusement le sens d'une comparaison avec une valeur de référence
antérieure, et une affirmation d'intégrité d'octets dont la portée change en silence vaut moins
que pas d'affirmation du tout.

### Frontière du checksum

Le rollup est un signal ponctuel pour les octets et chemins des notes Markdown. Le parcours du
filesystem n'est pas un snapshot atomique : utilise un vault au repos pour obtenir un checkpoint
reproductible, car des modifications concurrentes peuvent mélanger plusieurs instants. Comparer
un résultat stable à une valeur antérieure de confiance détecte une altération. Ce n'est pas une
preuve de durabilité future, de comportement du cache matériel, d'intégrité des pièces jointes, ni
une protection contre un attaquant capable de remplacer à la fois les données et la preuve de
référence.

## Réparer une incohérence d'identité de note

Une note porte son identité à trois endroits : le champ `id` du frontmatter, le sidecar
`.datacron/ulids.json` et l'index SQLite. `get_health` compte chaque désaccord dans
`integrity.id_mismatches`, et une seule incohérence maintient `status` à `degraded`.

`set_frontmatter` écrit les champs de cycle de vie autorisés et le compteur monotone `last_id`, `patch_note_preamble` édite le corps situé
avant le premier titre, et `datacron ops repair` résout des opérations bloquées, pas des identités.
`revert_note` peut restaurer les octets exacts d'un historique, y compris un ancien `id`, mais
seulement en inversant une opération enregistrée ; il ne peut ni choisir ni canonicaliser une
identité. Une note divergente n'avait donc aucune réparation ciblée sanctionnée. Deux commandes
`ops` comblent ce trou.

`revert_note` n'accepte que les versions enregistrées pour la note actuellement située au chemin
depuis son arrivée (création ou déplacement vers ce chemin), y compris ses propres réparations
d'`id` journalisées. Une version enregistrée pour une note antérieure au même chemin est refusée
comme si le hash était inconnu, et `get_note_history` renvoie `restore_available: false` pour
elle quand l'interrogation se fait par chemin. Une note dont l'`id` a été retiré hors de Datacron
ne peut pas être restaurée tant que l'id n'est pas rétabli. Une note qui a quitté un chemin et une
autre créée au même chemin entièrement hors de Datacron ne peuvent pas être distinguées quand
la note antérieure n'a pas d'`id` (la seconde peut en avoir un).

### `datacron ops inspect-id`

```text
datacron ops inspect-id --vault CHEMIN
```

En lecture seule. Elle liste chaque divergence avec la valeur enregistrée par chacune des trois
sources, la `classification`, le `content_hash` exact à recopier dans la réparation, et l'action
préférée qui passe ses précontrôles de collision et de sidecar migré, ou la raison pour laquelle
aucune action ne peut être proposée. Lance-la d'abord : `ops repair-id` refuse de deviner le hash
à ta place et répète ses préconditions sur l'état courant ; il peut donc encore refuser après une
inspection si cet état change.

Un `mismatch` est une note dont les sources se contredisent. Un `duplicate` est plusieurs notes
revendiquant le même ID ; il est rapporté et jamais réparé automatiquement, parce que choisir
quelle note garde l'ID est une décision éditoriale.

### `datacron ops repair-id`

L'indexation incrémentale refuse les identités vivantes dupliquées avant de modifier
les lignes de l'index. La réparation à la recherche renvoie `duplicate_note_identity`
avec les chemins concernés ; elle ne remplace pas silencieusement une note par
l'autre. Résous les doublons avant de réessayer. Un déplacement normal reste pris
en charge lorsque l'ancien chemin n'existe plus. Pour une lecture par ULID, une
absence dans le sidecar ne prouve pas l'absence de la note : Datacron vérifie les
notes vivantes, car leur frontmatter peut avoir changé depuis l'indexation.

```text
datacron ops repair-id --vault CHEMIN --rel-path NOTE.md --action adopt-index --expected-hash HASH --confirm NOTE.md
```

`--rel-path`, `--action`, `--expected-hash` et `--confirm` sont obligatoires. `--vault` est
optionnel et se replie sur `DATACRON_VAULT_ROOT`, ou sur le répertoire courant seulement s'il
contient `.datacron/VAULT.yaml`. `--confirm` répète `--rel-path` à l'identique, et
`--expected-hash` est un compare-and-swap strict sur les octets de la note : une note modifiée
depuis l'inspection est refusée, pas écrasée.

`--action adopt-index` est le cas nominal. Quand le frontmatter diffère, l'ID canonique - SQLite,
ou le sidecar quand l'index n'en porte aucun - est écrit par le chemin de note atomique et
journalisé ordinaire. Quand le frontmatter porte déjà cet ID, la note n'est pas réécrite et seules
les sources sidecar/index divergentes sont réalignées. Pour une note réécrite, le BOM et les octets
du corps sont préservés quand les fins de ligne sont uniformes. Une note qui mélange CRLF et LF est
au contraire normalisée vers son EOL dominant, exactement comme n'importe quelle autre écriture
structurée de note la normalise. Dans le frontmatter, seules les valeurs `id` et `updated` sont
modifiées ; toutes les autres lignes, commentaires compris, sont conservées telles qu'écrites.
Quand cette modification ne peut pas être faite précisément (une ancre ou un alias YAML sur `id`
ou `updated`, un mapping en style flow), la réparation est refusée et la note reste inchangée,
comme le fait toute écriture structurée dans ce cas : le bloc n'est jamais re-sérialisé.

`--action adopt-frontmatter` promeut l'ID propre à la note au rang de canonique et réaligne le
sidecar et l'index à la place. Il ne touche pas à la note, et il est refusé quand l'ID du
frontmatter n'est pas un ULID Crockford canonique de 26 caractères. Ce refus est le coeur du
sujet : adopter un ID malformé propagerait exactement le défaut que la commande existe pour
supprimer.

La commande ne génère jamais d'ID neuf et n'en accepte jamais un saisi à la main. Elle échoue
aussi en mode fermé quand la note n'a pas de frontmatter, quand aucune divergence n'est
enregistrée pour ce chemin, quand la divergence est un duplicate, et quand
`.datacron/ulids.json.migrated` associe encore le chemin à un autre ID. `JsonIdStore` donne la
priorité au fichier migré, tandis que le scanner de fiabilité et la migration d'index préfèrent le
sidecar primaire. Le refus empêche ces lecteurs de diverger silencieusement après la réparation.

Après l'écriture, l'identité réparée est réalignée par la même réconciliation incrémentale
qu'utilise la commande `index` : aucun `datacron reindex` hors ligne n'est nécessaire pour cette
réparation. La réconciliation parcourt tout le vault et supprime les lignes des notes disparues,
mais son filtre mtime fait confiance aux autres lignes dont le mtime n'a pas changé, sans les relire
ni les hasher. Une dérive étrangère limitée à l'index peut donc persister et exige un reindex hors
ligne. La commande rescanne ensuite le vault et affiche le nombre de divergences qu'elle a
résorbées, par exemple `id_mismatches: 1 -> 0` ; elle sort en code non nul si ce nombre n'a pas
baissé.

## Réindex atomique hors ligne

`datacron reindex --vault CHEMIN` construit une base SQLite complète sous un nom temporaire
unique dans le répertoire d'index vivant. Elle lit les notes sans les écrire, stocke des hashes
de contenu exacts aux octets et utilise le parser de wikilinks conscient des fences et de Bash
configuré. Avant publication, elle valide l'égalité exacte de chemin, d'ID et de hash de contenu
contre le vault, vérifie le nombre de notes et la génération suivante, exécute
l'`integrity_check` SQLite et flush la base temporaire. L'ancien index n'a pas besoin d'être lisible :
quand sa génération ne peut pas être lue, le nouvel index repart à la génération 1.

Sous Windows, la commande refuse de démarrer quand un autre processus tient l'index vivant ouvert :
`os.replace` ne peut pas remplacer un fichier ouvert, et un `datacron mcp serve` en cours le tient
ouvert tant qu'il sert. POSIX permet de remplacer un fichier ouvert ; aucun précontrôle équivalent
n'y existe et un lecteur déjà ouvert peut rester attaché à l'ancien fichier jusqu'à sa réouverture.
Arrête tous les clients et serveurs MCP du vault avant l'opération sur toutes les plateformes. Le
contrôle Windows coûte un descripteur de fichier ; découvrir la même condition à la publication
coûte la réindexation entière.

La publication utilise un remplacement atomique sur le même filesystem puis tente un flush de
répertoire. Un flush échoué ou indisponible est journalisé comme dégradé ; la nouvelle génération
peut donc être visible sans durabilité confirmée des métadonnées de répertoire. Un échec avant le
remplacement préserve l'ancienne génération complète ; un échec après le remplacement expose la
nouvelle génération complète. La commande échoue en mode fermé si un fichier `-wal`, `-shm` ou
`-journal` se trouve à côté de l'index. Exécute-la comme une opération de maintenance hors ligne, avec les écrivains de
notes au repos et une sauvegarde `.datacron` vérifiée hors du vault.

## Mesurer l'organisation en intégration continue

`datacron reorganize --dry-run` rapporte l'écart entre le vault et le bloc `organization` de
`VAULT.yaml`. La commande est en lecture seule par construction : elle ne déplace, ne renomme
et ne réécrit jamais une note. `--dry-run` est obligatoire et ne doit jamais devenir implicite.

| Code de sortie | Signification |
|---|---|
| `0` | Aucun écart |
| `1` | Au moins un écart |
| `2` | Le vault ou sa configuration n'a pas pu être lu |

Les entrées ignorées et les blocs informatifs ne comptent pas : un rapport peut en lister et
sortir quand même à `0`. `1` n'est pas une erreur. La séparation entre `1` et `2` existe
précisément pour qu'un écart reste détectable en intégration continue sans faire échouer le job pour une mauvaise
raison : un job distingue une dérive d'organisation d'une configuration cassée par le seul code
de sortie.

```text
datacron reorganize --vault /path/to/vault --dry-run --json
```

`--json` rend un document stable identifié par `organization-plan-v2`, sérialisé de façon
déterministe : deux exécutions sur un vault inchangé produisent le même rapport. Les compteurs
vérifient toujours `scanned = governed + unmatched + skipped`, et une note qu'aucune règle ne réclame est
comptée dans `unmatched` sans être un écart.

Schéma complet, gabarits de nom et contrat de rapport :
[Organisation du vault](organization.md).

## Diagnostics de parc, statistiques locales et porte qualité CI

Datacron fournit des diagnostics opérationnels en lecture seule, des exports d'audit
assainis et des contrôles qualité au format SARIF pour les postes et pipelines CI :

- **`datacron doctor`** (`--json`) : vérifie que le vault est accessible, que `VAULT.yaml` est valide, l'index de recherche, les écritures interrompues, la santé des notes, les frontières d'écriture, le moteur regex utilisé, la politique `policy.yaml` active et les instructions installées dans chaque client. Une ligne `read_only: true` dans `VAULT.yaml` alors que la lecture seule n'est pas vraiment active est un avertissement : cette ligne ne protège rien. Un `policy.yaml` invalide est signalé comme une erreur au lieu d'arrêter la commande. Pour l'index de recherche, SQLite contrôle les pages du fichier, les données de recherche plein texte comprises : un index endommagé est une erreur (code de sortie `1`), et un index utilisé par un autre programme est un avertissement qui demande de relancer la vérification. Une ligne `backup` rapporte la [sauvegarde régulière](backup-and-transfer.md) du vault mémoire : aucune configurée, à jour, en retard, couverte par une copie d'urgence ou verrouillée récente, en échec, incomplète ou réglages illisibles. Elle avertit au plus et ne change jamais le code de sortie. `--runbook-vault <chemin>` désigne le vault des runbooks que doctor vérifie (son emplacement et `runbooks.domains`) quand `DATACRON_RUNBOOK_VAULT` n'est pas défini dans le shell ; l'option l'emporte sur l'environnement, et une politique verrouillée (`allowed_write_roots`) peut quand même l'écarter.
  - `--support-bundle <fichier.json>` écrit le même rapport dans un fichier à joindre à une demande de support. Les secrets sont expurgés ; les racines locales et le nom d'utilisateur deviennent des marqueurs ; les autres chemins et noms d'acteurs deviennent des hashs courts pseudonymisés avec une clé aléatoire propre à chaque bundle (les marqueurs ne sont comparables qu'à l'intérieur d'un même bundle, et un même chemin peut porter des marqueurs différents selon l'endroit et la manière dont il est écrit, par exemple en valeur entière de `details` ou dans un texte de message) ; aucun contenu de note n'est inclus.
- **`datacron stats`** (`--json`) : mesures locales en lecture seule : nombre de notes par vault, répartition de fraîcheur, opérations journalisées, vérification de la chaîne d'audit, état de `VAULT.yaml` et de l'index. Rien n'est envoyé.
- **`datacron scan-secrets`** (`--format text|json|sarif`) : liste les notes qui contiennent des secrets probables, sans afficher leurs valeurs. Codes de sortie : `0` rien à signaler, `1` quand un secret est trouvé ou qu'une note est illisible, `2` pour une erreur d'usage (`--format` ou chemin de vault invalide).
- **`datacron check`** (`--format text|json|sarif`) : une seule porte CI pour les secrets, les wikilinks cassés et les notes périmées. `--fail-on-secrets` est actif par défaut ; ajoute `--fail-on-stale`, `--fail-on-broken-links`, ou `--strict` pour les trois. Code de sortie `1` quand une porte échoue, qu'une note est illisible ou que `VAULT.yaml` est invalide ; `2` pour une erreur d'usage (`--format` ou chemin de vault invalide). La sortie SARIF est acceptée par les outils d'analyse de code.
- **`datacron audit export`** (`--format json|csv`, `--output <fichier>`) : exporte le journal des opérations pour une revue de conformité, sans contenu de note et avec les secrets expurgés. Filtres : `--since`, `--until` (une date seule est lue en UTC ; `--until` inclut toute la journée), `--actor`, `--tool`, `--rel-path`, `--op`. L'export JSON indique si la chaîne du journal se vérifie ; l'export CSV s'ouvre sans risque dans un tableur (les préfixes de formules sont neutralisés). L'enveloppe JSON contient `omitted_count` : le nombre d'enregistrements correspondants écartés parce qu'ils sont hors des notes que le serveur peut lire (`null` avec `--rel-path`) ; la CLI affiche une note sur stderr quand il n'est pas nul, ce qui couvre aussi le CSV. Les erreurs d'usage (`--format`, `--since` ou `--until` invalides) sortent avec le code `2`.

Voir le [Guide d'adoption en entreprise](enterprise-adoption.md) pour les parcours de déploiement.

## Mode lecture seule certifié

Définis :

```text
DATACRON_READ_ONLY=true
```

Le serveur doit recevoir cette variable. `datacron setup --read-only` l'écrit dans l'entrée de chaque
assistant qu'il configure. Posée seulement sur le compte de l'utilisateur, elle ne suffit pas : un
assistant peut lancer Datacron sans la lui transmettre.

Le registre MCP vivant omet alors `create_note_ai`, `append_journal`, `set_frontmatter`,
`patch_note_preamble`, `patch_note_section`, `delete_note_section`, `rename_note_section`, `move_note_section`,
`revert_note`, `apply_organization_manifest`, `remember` et `runbook_capture`. Les appels directs échouent aussi avec
`ReadOnlyModeError`.

La garantie inclut le sidecar `.datacron` : la récupération au démarrage est sautée, l'index
SQLite préconstruit s'ouvre avec `mode=ro`, et la réparation à la lecture de la recherche est
désactivée. Le lecteur vivant conserve le verrouillage et la détection des changements SQLite afin
de suivre sans incohérence les commits d'un autre processus. Le FileLogger reste actif dans
`DATACRON_LOG_DIR` ; sa valeur par défaut est `~/.datacron/logs`, mais le réglage est configurable
et le mode lecture seule certifié ne garantit pas que le répertoire de logs soit hors du vault.
Un index préconstruit est requis ; le mode certifié n'en crée jamais.

## Mode de durabilité

Définis l'un de :

```text
DATACRON_DURABILITY=best-effort
DATACRON_DURABILITY=strict
```

`best-effort` est le défaut. Si la sonde de flush de répertoire au démarrage n'est pas supportée,
les mutations gouvernées par la politique d'écriture continuent avec un avertissement FileLogger
bruyant et le repli par-écriture existant.

`strict` refuse ces mutations gouvernées par la politique avec `DurabilityUnavailableError` quand
la sonde n'est pas supportée. Les commandes de maintenance qui contournent
`WritePolicy.ensure_writable` sont hors de cette gate. Les lectures restent disponibles depuis un
index préconstruit ouvert en lecture seule.

Sous Windows, la sonde ouvre le répertoire existant avec `FILE_FLAG_BACKUP_SEMANTICS` et appelle
`FlushFileBuffers`. Sous POSIX, elle ouvre le répertoire et appelle `fsync`. La sonde ne crée
aucun fichier. Le succès prouve seulement que la primitive est supportée pour le filesystem, les
permissions et le moment de démarrage courants. Les écritures de notes par VaultWriter tentent leur
propre flush de répertoire ; si cette tentative est indisponible ou échoue, elles utilisent un
fallback dégradé de fsync du fichier cible et journalisent un avertissement. Les chemins de
maintenance qui contournent VaultWriter appellent `atomic_durable_write` directement (`ops repair-id`
réaligne `ulids.json` par fichier temporaire, flush du fichier cible et flush de répertoire au
mieux, sans passer par les contrôles de politique de durabilité de VaultWriter).
