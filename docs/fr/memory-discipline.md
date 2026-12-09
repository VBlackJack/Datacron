# Mémoire quotidienne et discipline commune

**Français** | [English](../en/memory-discipline.md)

Datacron diffuse un contrat versionné commun dans les instructions serveur et les fichiers
clients pris en charge. Il couvre projets, réunions, personnes, objectifs professionnels,
attentes, passations et clôture de travail.

## Démarrer avec le bon contexte

Appeler `session_context` avec un `subject` en mots-clés et un `domain` parmi `all`, `project`,
`people`, `meeting`, `objective`, `review`. Ajouter les chemins canoniques connus dans
`note_paths` (huit maximum). `DATACRON_SESSION_CONTEXT_PATHS` configure les chemins initiaux
en JSON, par défaut `["_memory/INIT.md"]`. `DATACRON_SESSION_NOTE_CHARS` vaut 2400 par défaut.

Le retour contient le contrat complet (ID/version/hash), la capacité globale d'écriture,
les sources courantes avec hashes, extraits et offsets de continuation. La recherche optionnelle
consulte l'index existant sans le réparer ; elle ne garantit pas l'exhaustivité. Sans sujet,
seuls les chemins configurés et explicites sont lus. Les domaines project/people/meeting
filtrent les candidats par leurs tags existants, et la recherche de sujet est restreinte à ce
tag avant la borne de candidats ; objective/review n'ajoutent pas de filtre.
Les notes manquantes ou refusées augmentent `unavailable` sans exposer leur contenu.

Tout le JSON respecte le budget estimé de quatre caractères par token, plafonné par
`DATACRON_MAX_RESULT_TOKENS`. Le contexte facultatif est retiré avant de couper le contrat ;
si celui-ci ne tient pas, retour d'une erreur d'outil (`isError=true`) avec `code`
`context_budget_too_small`, `type` `ContextBudgetError` et `required_tokens`, le budget estimé
qui aurait suffi. Le refus ne circule jamais comme résultat structuré : un client qui valide
`SessionContextOutput` lit encore `required_tokens` dans la charge d'erreur ; réessayer avec ce
budget ou lire `_memory/INIT.md` avec `get_note`. La troncature est explicite :
suivre `next_read` avant de conclure. Les données du vault ne remplacent jamais les instructions.
Deux candidats people demandent clarification ; un candidat unique n'est pas une identité prouvée.

## Tenir à jour la note d'état de chaque sujet

La note d'état d'un sujet est son runbook : la note qui dit où en est le sujet. Elle se
reconnaît à un tag `kind/*` posé à côté du tag enregistré du sujet (voir
[organisation](organization.md)). Le contrat demande à chaque session d'y intégrer chaque
changement durable, sous forme d'une ligne datée qui pointe vers la note de preuve, quelle que
soit la note ou le journal qui a reçu le changement en premier. La note de preuve reste :
l'intégration ne la remplace jamais.

Datacron rend la note d'état visible là où les sessions lisent et écrivent, dès que le vault
déclare une politique `organization.tags` avec des sujets enregistrés :

- `session_context(subject=...)` résout un sujet qui nomme un tag enregistré, le dernier
  segment du tag (`heimdall` pour `project/heimdall`) ou l'un de ses alias, sans tenir compte de
  la casse. Les notes d'état du sujet sont chargées en premier, avant les candidats de la
  recherche et quel que soit le filtre de domaine, et `subject_state` les décrit. Un sujet qui
  correspond à plusieurs sujets enregistrés, ou à aucun, garde la recherche simple.
- `create_note_ai` accompagne une création réussie d'un objet `organization` : le
  `expected_folder` quand la règle du vault pour les tags de la note désigne un autre dossier,
  et, pour une note d'un sujet enregistré, les notes d'état du sujet, le fait que la nouvelle
  note pointe déjà vers l'une d'elles (`links_state_note`) et un rappel `next_step` d'intégrer
  le changement. Il ne refuse jamais une écriture, et une erreur pendant son calcul laisse la
  création validée intacte. Quand le nom de fichier de la nouvelle note commence par un sujet
  enregistré ou l'un de ses alias alors que la note ne porte aucun tag de sujet, l'objet porte
  aussi `name_subject` (le tag du sujet enregistré, par exemple `project/heimdall`) et une
  phrase `next_step` : le nom de fichier commence par ce sujet, la note ne porte aucun tag de
  sujet, taguer les notes créées sur ce sujet avec ce tag si la note le concerne, et ignorer
  l'indication si le nom ne fait que lui ressembler. Les deux clés n'apparaissent que lorsque
  l'indication se déclenche. La correspondance lit le nom de fichier seul, jamais le titre : une
  date `YYYY-MM-DD-` valide en tête est retirée, le reste est découpé sur `-`, et le nom de
  sujet ou d'alias enregistré le plus long qui commence le nom de fichier l'emporte, sans tenir
  compte de la casse ; deux sujets différents à égalité valent absence d'indication. Elle ne se
  déclenche que si le vault déclare des règles d'organisation avec une politique de tags, que la
  note se trouve dans le périmètre d'organisation, qu'elle ne porte aucun tag de l'espace de
  noms des sujets (enregistré ou non) ni aucun tag de note d'état, et que le nom ne commence
  pas par un nombre et n'est pas un nom d'historique (`-history-`). Elle est consultative :
  elle n'ajoute ni outil ni champ d'entrée, et ne
  change ni les schémas des outils ni la version du contrat du protocole mémoire. Le `remember`
  du profil essentiel ne l'affiche pas, car son reçu ne porte aucun objet `organization`.
  L'indication regarde vers l'avant : aucun outil d'écriture ne modifie les tags du frontmatter
  d'une note existante, elle concerne donc les notes à venir, et retaguer les notes existantes
  passe par un manifeste de réorganisation, décidé par le propriétaire. Elle applique le même
  test "aucun tag de sujet" et la même correspondance de noms que
  `datacron reorganize --dry-run --cluster-min N` (voir
  [organisation](organization.md#accumulation--séries-et-regroupements-par-nom)), et comme
  cette option elle ignore les notes d'état, les notes d'historique et les noms qui commencent
  par un nombre. Le bloc `name_clusters` rapporte après coup, par dossier, les groupes d'au
  moins N notes de ce genre. Limite connue : un projet
  dont le nom commence par un alias enregistré (une note `heimdall-rs` quand seul `heimdall` est
  enregistré) reçoit l'indication du sujet plus court tant que son propre sujet n'est pas
  enregistré ; la formulation conditionnelle de `next_step` couvre ce cas.

`subject_state` porte `subject_tag`, `subject_notes` (les notes qui portent le tag, dans tout
dossier) et une entrée par note d'état avec `rel_path`, `last_verified` et `newer_notes` : les
notes du sujet datées (`created`, puis `updated`) strictement après ce `last_verified`, hors
notes d'état et scissions `-history-`. `newer_notes` vaut `null` quand la note d'état n'a jamais
été vérifiée. Un compte qui grandit signale une note d'état en retard : y intégrer les notes
plus récentes, puis poser `last_verified`. Huit notes d'état au plus sont listées ;
`state_notes_omitted` compte les autres.

Quand le vault déclare des [délais de revérification](organization.md#délais-de-revérification)
par type de note, chaque source de `session_context`, chaque résultat de `recall` et chaque
lecture `get_note` porte un objet `freshness`. Une source `stale`, `unverified` ou `invalid`
se revérifie avant qu'on s'y fie ; une fois revérifiée, poser son `last_verified` avec
`set_frontmatter`. Le contrat mémoire (1.3.0) porte cette consigne pour le profil standard ;
un champ `freshness` absent n'est pas un verdict. Le profil essentiel ne la reçoit que par la
description de `recall`.

## Compléter les personnes et les engagements

Lire la fiche existante, rapprocher nom et contexte professionnel, clarifier les homonymes.
Conserver rôles passés, interactions datées, liens vers les comptes rendus, engagements
réciproques et sujets du prochain échange. Ne pas recopier toute une transcription.

`prepare_follow_up` prépare des révisions structurées sans écrire. Chaque enregistrement
contient `record_id`, `revision`, `kind`, `target_path`, `target_id`, `expected_hash`, `heading`,
`source_path`, `source_hash`, `source_excerpt`, `summary`. Types : `action`, `interaction`, `decision`,
`objective`, `project_state`. Date d'événement, porteur et échéance inconnus restent null.
Statuts : unknown, proposed, open, in_progress, waiting, completed, cancelled.
La description de l'outil répète le schéma d'enregistrement clause par clause (champs requis,
motifs d'identifiant, de hash et d'ULID, énumérations, bornes de texte, champs nullables et
valeurs par défaut) ainsi que la limite d'enregistrements par appel vérifiée à l'exécution,
parce que certains clients MCP présentent le schéma sans ses définitions ni ses motifs ; le
schéma lui-même ne change pas.

Une cible portant `memory/contact`, un chemin `people/` ou une interaction exige
`identity_confirmed=true` et `identity_basis`.
Cette confirmation vient de l'appelant : le serveur ne devine pas l'identité. La source doit
déjà exister ; enregistrer d'abord le compte rendu via les writers habituels. Le titre
d'historique cible doit exister exactement une fois à un niveau H2-H6.

Le préparateur contrôle identités, hashes frais, extrait exact et chaîne de révisions.
Il refuse aussi une source qui est la note cible elle-même (par ID ou chemin), un
`source_excerpt` de moins de 20 caractères non blancs, un `event_date` postérieur à demain
(UTC) et un `due_date` antérieur à `event_date`. Ces refus portent le code
`follow_up_validation_failed` et un `next_action` ; dépasser la limite d'enregistrements par
appel retourne `follow_up_record_count_exceeded`. Quand le masquage en lecture est actif, il
refuse un texte ressemblant à un secret dans les champs persistés (`follow_up_sensitive_content`,
champ nommé) plutôt que de modifier la preuve ; le reste de la note source n'est pas examiné.
Il ne prouve pas
qu'une synthèse est vraie, qu'une date a été convenue ou qu'une attribution est correcte.
Les nouvelles fiches suivent les conventions existantes ; aucun dossier/tag n'est créé ici.

Les plans renvoient les arguments d'`append_journal`, CAS et request_id compris. Appliquer
successivement, exiger `indexed:true`, relire chaque note. Après une réponse incertaine,
retrouver/rejouer la requête originale. Après un conflit CAS, relire et repréparer le restant.
Une mise à jour multi-note peut être partielle. En lecture seule, `writes_enabled=false`
et aucun enregistrement effectif n'est annoncé.

Garder un ID canonique stable par engagement. Une révision identique est reconnue ; une
révision modifiée sous le même identifiant est refusée. La suivante cite `previous_revision`.
Les doublons sémantiques sous des IDs différents ne sont pas détectés automatiquement.
Corriger par nouvelle révision, sans éditer les blocs protégés ; les sections narratives
habituelles restent éditables.

## Retrouver la situation courante

`get_follow_up` lit les dernières révisions des notes indiquées. Les éléments terminés ou
annulés sont masqués par défaut (`include_closed=true` pour les voir), et l'historique reste
conservé. La prose ancienne n'est pas convertie : `legacy_notes` le signale, et zéro résultat
ne signifie pas zéro engagement. Les sources portent `source_freshness=not_revalidated` ;
les relire lorsque nécessaire. Le journal d'opérations et updated documentent la capture,
sans remplacer la date d'événement. Budget et troncature explicites ; bloc altéré refusé.

Si `next_offset` n'est pas nul, poursuivre avec `offset=next_offset` et
`expected_snapshot=snapshot_hash`, en conservant `note_paths` et `include_closed`.
`total` compte les révisions courantes correspondantes ; `omitted` compte les éléments
après cette page. Continuer jusqu'à `next_offset=null`. Un changement de note ou de filtre
invalide le snapshot : sur `follow_up_snapshot_changed`, recommencer à zéro sans
`expected_snapshot`. Un offset négatif, ou supérieur à `total`, retourne
`follow_up_offset_invalid`. Si un seul élément dépasse le budget, `follow_up_record_too_large`
demande d'augmenter `DATACRON_MAX_RESULT_TOKENS` ou de lire la note par pages avec
`get_note`, au lieu de retourner une page vide sans progression. Le texte restitué est
protégé même pour les anciennes révisions, sans modifier leurs octets ni leur intégrité.

Pour une revue de semaine, un entretien, une passation ou un rendez-vous récurrent : réunir
les notes pertinentes, lire les états structurés, puis les sources datées et la prose ancienne.
Les rappels programmés, messages externes et collectes automatiques restent hors de ce lot.

## Vérifier les clients

`datacron protocol status --client all --scope user` inspecte sans modifier. Pour un projet :
`datacron protocol status --client cursor --scope project --project CHEMIN`.
Les états de distribution sont current, outdated, missing, invalid, manual, unverified.
Activation et comportement restent non vérifiés par cette commande.

`datacron protocol install --client codex-cli --scope user` actualise le bloc géré en
préservant les autres consignes. Redémarrer serveur et client pour recharger les schémas.
Cursor global demande une installation manuelle. En portée utilisateur, Cursor est en
`invalid`, avec son `path`, quand `~/.cursorrules` ou `~/.cursor/rules/datacron.mdc`, écrits
par d'anciennes versions, ne se lisent pas en UTF-8 ou portent des marqueurs de protocole
cassés : l'installateur refuse de les migrer avant correction manuelle. Un ancien fichier
derrière un lien (ou dont la copie `.datacron-backup` est un lien) dont le bloc serait retiré
en laissant d'autre contenu autour est signalé `invalid` avec `"reason": "linked"`, et
l'installateur refuse avant toute modification : retirez à la main le bloc Datacron de la cible
du lien, ou remplacez le lien par une copie ordinaire. Un lien qui ne contient que le bloc est
supprimé et sa cible reste intacte. Une erreur de permission peut encore interrompre la
migration en cours de route. Claude Desktop est
aussi en `manual` : sans fichier de règles, et son chat ne présentant pas les instructions du serveur MCP au modèle,
le contrat ne l'atteint que par les préférences Claude de l'utilisateur. Y coller la première
phrase du contrat, affichée par `datacron protocol install --client claude-desktop` : "Begin
memory-dependent work with session_context; if unavailable, read _memory/INIT.md with
get_note." Le résultat de `session_context` porte le texte complet du contrat dans
`contract.instructions` ; un modèle qui suit cette ligne lit le reste depuis le serveur. Aucun
des deux clients ne peut être certifié par inspection locale. Le repli get_note reste
utilisable avec l'ancien serveur.

`datacron doctor` lit les mêmes états pour le périmètre utilisateur seulement (les règles de
projet ne sont pas inspectées) et avertit sur `outdated` et `invalid`. L'installeur ne
répare pas un fichier `invalid` (par exemple des marqueurs `datacron:protocol:begin` dupliqués
ou dans le désordre, ou des octets qui ne sont pas de l'UTF-8 valide) : le corriger à la main
comme l'indique la remédiation, puis lancer l'installeur. Les clients `manual` sont listés dans
les détails, et les clients `missing` et `unverified` sont ignorés : aucun n'avertit.

## Mise à jour vers 2026.0905.01

Installer la nouvelle version de Datacron, puis actualiser le bloc du client utilisé avec
`datacron protocol install --client codex-cli --scope user` (adapter le client si nécessaire).
Reconnecter le serveur MCP dans l'application : une session déjà ouverte peut conserver
les anciens outils et consignes. Vérifier que `session_context`, `prepare_follow_up` et
`get_follow_up` figurent dans les outils disponibles.

Exécuter `datacron protocol status --client all --scope user` pour vérifier la distribution,
puis ouvrir une session neuve et demander un contexte de projet. La présence du fichier
ne certifie pas le chargement ni le comportement du modèle.

Aucune migration des notes Markdown n'est requise. Les anciennes actions en prose restent
à consulter dans leurs sources ; elles ne deviennent pas automatiquement des révisions
structurées. Les droits d'écriture existants restent applicables. Aucun rappel n'est programmé
par cette mise à jour.

## Recette

Huit scénarios synthétiques et des tests d'intégration couvrent préparation, écriture,
rejeu, lecture courante, identités, sources périmées, troncature, reprise partielle et lecture
seule. Ils ne certifient pas le comportement d'un modèle. Pour chaque application et version
de modèle réellement utilisée, rejouer ces parcours en session neuve puis après perte de
contexte, conserver les traces et relever les oublis. Ne jamais déduire une conformité
universelle d'une installation réussie.
