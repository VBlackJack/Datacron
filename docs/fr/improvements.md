# Écritures fiables et qualité de recherche

**Français** | [English](../en/improvements.md)

## Rejouer une écriture

Les neuf outils ordinaires d'écriture acceptent `request_id`, facultatif : 1 à 128 caractères
ASCII parmi lettres, chiffres, points, tirets et underscores, avec une lettre ou un chiffre
en premier. Utiliser un identifiant unique par opération logique. Lors d'une nouvelle tentative,
conserver **tous les arguments**, y compris `expected_hash`. La clé est commune au vault,
entre outils et clients. Sa réutilisation avec un contenu ou une cible différente est refusée.

```json
{
  "rel_path": "_memory/exemple.md",
  "heading": "Journal",
  "entry": "Jalon vérifié.",
  "request_id": "jalon-20260905-001"
}
```

Le journal conserve les empreintes de la clé et des arguments, sans leur contenu brut. La
récupération et le contrôle de la clé se font sous le verrou interprocessus, avant le CAS et avant
la modification. Une transaction interrompue avant écriture peut être tentée à nouveau ; une
transaction déjà écrite et récupérée renvoie son reçu sans répéter la modification. Un nouvel essai
identique de `remember` ou de `runbook_capture` termine aussi l'écriture interrompue qu'il répète,
avec les autres écritures de notes restées inachevées dans le vault que rien ne bloque. Un manifeste
d'organisation inachevé n'en fait pas partie : l'essai peut alors répondre `recovery_required`. Si
un autre programme a changé le fichier entre les deux, le nouvel essai répond `recovery_required` :
voir la [santé opérationnelle](operational-health.md). Répète donc l'appel avant de modifier le
fichier. Quand cette écriture a été close par `datacron ops repair --action adopt-disk`, le même
`request_id` est refusé : relis la note, et utilise-en un nouveau si le changement est toujours
voulu.

Le premier succès contient `operation_id`, `committed=true`, `replayed=false`, `rel_path`,
`content_hash`, `indexed=true` et le résultat habituel de l'outil. Le rejeu contient le reçu commun,
`replayed=true` et `indexed=false`. Il ne reconstruit pas le résultat propre à chaque outil.
Les contrôles actuels de périmètre et d'autorisation d'écriture restent applicables.

Un reçu ne rejoue qu'une écriture que la note porte encore. La clé est comparée aux octets
courants de la note, et un reçu dont le résultat n'est plus sur le disque n'est pas traité
comme une reprise :

- la note porte encore ce que le reçu a enregistré : l'appel est rejoué, inchangé.
- la note a bougé et l'appel porte `expected_hash` : l'écriture se poursuit et le CAS tranche.
  Une note revenue à l'état que l'appel attend est réécrite ; une reprise périmée obtient
  `WriteConflictError`.
- la note a bougé et l'appel ne porte pas `expected_hash` : `WriteConflictError`, en demandant
  de relire et de reprendre avec un hash exact. Plus rien ne distingue là une reprise d'une
  écriture nouvelle.

Le deuxième cas est ce qui rend une écriture annulée récupérable. Un plan que
`prepare_follow_up` dérive de son contenu garde le même `request_id` d'une préparation à
l'autre : avant cela, le reçu du premier apply supprimait tous les suivants et annonçait
`committed: true` sans rien écrire.

Pour retrouver le reçu sans écrire :
`get_note_history(note="_memory/exemple.md", request_id="jalon-20260905-001")`.
L'absence de reçu ne prouve pas qu'une transaction en attente n'a rien écrit : effectuer la
récupération d'abord. Conserver le journal d'opérations est nécessaire à cette protection.
Les appels sans clé et les lots d'organisation conservent leur fonctionnement existant.
Redémarrer le serveur pour exposer les nouveaux schémas aux clients.

## Indexation ciblée

Une écriture ordinaire réindexe sa seule note cible et invalide le cache des alias.
`indexed=true` décrit cette note, pas la santé globale du vault. Une autre note malformée
ne perturbe plus l'acquittement. La vérification du hash refuse de confirmer l'indexation si
la cible a changé entre son écriture et sa relecture. Un échec sur la cible reste signalé par
`committed_index_incomplete` avec le hash écrit.

La réparation à la lecture, les commandes d'indexation et les contrôles de santé conservent
leur rôle global. Une indexation ciblée ne repousse pas l'échéance du prochain balayage global.

```text
uv run --frozen python scripts/benchmark_writes.py --sizes 100 1000 5000 --repeats 5
```

Cette mesure crée des vaults temporaires et produit un JSON avec les échantillons, médianes
et versions. Elle compare deux opérations distinctes ; elle ne promet pas un gain global
identique sur le vault de production.

## Sélection Markdown commune

Lecture et écriture utilisent la même identité de titre issue du parseur : formatage inline
retiré, fermeture ATX normalisée, titres Setext reconnus avec leur soulignement. Les titres
dans les blocs de code, citations et listes ne sont pas des sections racines adressables.
Les titres Setext multilignes gardent le texte concaténé utilisé par les chunks existants.
L'occurrence suit l'ordre du document après filtrage par niveau ; le CAS reste obligatoire
pour sélectionner un doublon. `append_journal` refuse désormais une sélection ambiguë.
Renommer ou supprimer H1 reste interdit. Les suffixes non touchés gardent leurs octets avec
des fins de ligne uniformes LF/CRLF et un éventuel BOM ; la règle existante reste valable
pour les fichiers à fins de ligne mixtes.

## Évaluation et livraison

Le corpus synthétique versionné `tests/fixtures/retrieval_quality/` contient 44 questions :
FR/EN, ambiguïtés, désambiguïsation, faits remplacés, chemins exclus et réponses absentes,
plus des cas durs : une note qui porte le nom du sujet face à des mentions en passant, un titre
de section jamais répété dans son corps, le même titre dans deux notes projet, des requêtes
bilingues sans expansion configurée, un index de backlog et une note d'archive qui répètent le
sujet, et une note `invalid_at` derrière sa remplaçante. Les distracteurs explicitement archivés sont rétrogradés par la politique de cycle de vie.
Le corpus les conserve pour détecter les régressions de recherche d'état actuel.

Deux seuils ne sont volontairement pas relevés davantage. Une question de fraîcheur interroge
un terme nu que cinq notes portent à l'identique : BM25 leur donne le même score au chiffre
près et leur ordre revient à l'insertion ; fixer le MRR au-dessus de 0,94 ne ferait que figer
ce départage. Les notes de remplissage qui poussent une note démotée hors des cinq premières
sont dimensionnées sur cette fenêtre pour la même raison : un jeu plus grand que la fenêtre
rendrait l'attente positive dépendante du départage elle aussi.

`expected_empty: true` est incompatible avec des chemins ou chunks attendus. Son score
`empty_accuracy` est séparé du rappel, du MRR, du nDCG et de la précision des cas positifs.
Chaque résultat garde sa catégorie, sa latence et son coût en tokens. La comparaison à une
référence refuse les régressions ou la disparition des mesures de réponses absentes et de
chemins interdits lorsqu'elles étaient présentes dans la référence.

```text
uv run --frozen --extra dev pytest tests/integration/test_retrieval_quality.py
```

Ce test passe par la sérialisation publique MCP. Il ne mesure pas la décision d'un modèle
d'appeler un outil. La campagne petit modèle reste distincte. Les chiffres historiques du
README sur 19 questions ne sont pas les résultats de ce nouveau corpus.

Les publications réutilisent la CI complète : Python 3.11 à 3.13 sur Windows et Ubuntu,
couverture, invariants, dépendances et ShellCheck. `Quality gate` exige le succès de tous
ces jobs. Les règles du dépôt doivent exiger ce contrôle pour protéger réellement la branche ;
les fichiers de workflow seuls ne suffisent pas. Ces modifications ne déclenchent pas de release.
La matrice a trois niveaux, choisis par `scripts/ci_scope.py` d'après le diff Git exact : un diff
de documentation seule exécute une seule branche Ubuntu ; une pull request qui ne fait que
changer la version (les deux littéraux de version de `src/datacron/__init__.py` et `server.json`,
rien d'autre) exécute Ubuntu et Windows sans macOS ; tout autre diff, y compris un changement de
version poussé sur une branche, et tout run de tag ou de release, exécute la matrice complète avec
macOS. Au moindre doute, c'est la matrice complète.

Un run de `ci`, `publish-pypi` ou `release` terminé en échec parce qu'un job macOS hébergé n'a
jamais obtenu de runner (le `Quality gate` a échoué à cause de lui) est relancé par le workflow
`retry-unacquired` : jobs en échec seulement, trois fois au plus, jamais pour un fork, une
tentative remplacée ou un run qui n'est plus le plus récent de sa branche. Un run terminé
annulé est laissé tel quel, comme tout run avec un vrai échec. Quand un job de build de release
n'obtient jamais de runner, le run de release se termine annulé, rien n'est relancé et aucune
GitHub Release n'est publiée : il faut relancer la release à la main (`gh run rerun <id> --failed`).
Les relances automatiques ont bien lieu en pratique : le 2026-12-09, un run `ci` de pull request
dont le job macOS n'a obtenu aucun runner deux fois de suite a été relancé deux fois
automatiquement, et il a réussi à sa troisième tentative.

## Recherche ciblée et contexte des en-têtes

`search_text` accepte trois filtres de périmètre optionnels avec exactement la sémantique de
`list_notes` : `folder` (préfixe sur une frontière de dossier, confiné au vault), `tags` (chaque
tag listé doit être présent, comparaison insensible à la casse) et `frontmatter` (paires
clé/valeur de premier niveau, huit au plus, insensibles à la casse, une valeur liste correspond
sur n'importe quel élément). La réponse rappelle les filtres appliqués sous `filters`, et la
charge structurée MCP matérialise cette clé à `null` quand aucun filtre n'a restreint la
recherche, comme pour toute autre clé optionnelle. Le repli OR des requêtes à plusieurs termes
s'exécute dans le même périmètre : une recherche restreinte ne laisse jamais passer de résultat
extérieur.

```json
{
  "query": "backlog",
  "folder": "_memory/projects",
  "tags": ["memory/project"],
  "frontmatter": {"confidence": "high"}
}
```

Chaque chunk indexé porte aussi une colonne `context` : le titre de la note, puis le chemin des
titres au-dessus du chunk, joints par ` / `. BM25 pondère cette colonne trois fois plus que le
corps du chunk (`SEARCH_CONTEXT_WEIGHT` et `SEARCH_CONTENT_WEIGHT`). Une note qui porte le nom
d'un sujet passe donc devant une note qui ne fait que le citer, et un titre de section reste
trouvable même quand son corps ne répète jamais ses mots. Les accents sont repliés des deux
côtés, comme pour le corps.

Le chemin des titres commence au H1 de la note, et un titre se résout d'ordinaire depuis ce
même H1 : le titre n'est donc écrit qu'une fois. L'écrire deux fois appliquerait un
multiplicateur de poids non déclaré aux seules notes dont le H1 reprend le titre de
frontmatter, et en priverait celles dont le H1 diffère. L'emphase sur les titres appartient à
`SEARCH_CONTEXT_WEIGHT`, où elle vaut pour toutes les notes et se lit dans la configuration.

Une ouverture en écriture d'un index créé avant cette colonne renomme la table héritée, la
recrée avec la colonne et la remplit depuis ses propres lignes jointes aux titres indexés, dans
une seule transaction. Identités de chunks, hachés de contenu, ordinaux et plages de lignes sont
copiés tels quels : les références `chunk_id`, les hachés CAS et les projections de suivi
existants restent valides. Une ouverture certifiée en lecture seule ne migre jamais : elle
détecte la colonne absente et continue de servir un BM25 non pondéré jusqu'à ce que
`datacron reindex` reconstruise l'index.

Sur le corpus de recherche versionné (44 questions sur 24 notes, pipeline outil), la branche
fait passer le MRR de 0,922 à 0,950 et le nDCG@10 de 0,944 à 0,964, avec un rappel@5 par note,
une exactitude des réponses vides et un taux de violation des chemins interdits inchangés à
1,0, 1,0 et 0. Le test d'intégration échoue sous un rappel@5 de 0,99, un MRR de 0,94 ou un
nDCG@10 de 0,95 : une régression de classement ne peut plus passer en silence.

`session_context` applique le même périmètre à sa recherche de sujet : quand un domaine
correspond à un tag mémoire, la liste bornée de candidats n'est construite qu'à partir des notes
qui portent ce tag, au lieu d'être remplie par des notes que le filtre de domaine écarterait
ensuite.

## Résultats regroupés, extraits contextuels et filtres frontmatter indexés

`search_text(group_by_note=true)` garde le chunk le mieux classé de chaque note après le
re-rank temporel et avant la limite de résultats, et ajoute `note_matches` à chaque résultat
conservé. Les notes gardent leur ordre relatif ; la réponse porte `grouped_by_note: true`. Sur
le corpus versionné, les mêmes 44 questions renvoient 15929 tokens regroupés contre 26382 à
plat, pour 111 résultats au lieu de 199, mesurés sur l'implémentation d'outil qu'appelle le
harnais d'évaluation lui-même. Le regroupement est optionnel : les clients qui
parcourent les chunks gardent la forme à plat.

`note_matches` compte les chunks de la note qui correspondent, pas ceux que la réponse s'est
trouvée porter. La liste classée est une fenêtre de surlecture bornée : compter ses lignes
donnerait un nombre différent pour la même note à chaque `limit`. Le compte est demandé
directement à l'index, sous le même périmètre et les mêmes paliers AND/OR que la recherche.

Les extraits privilégient le corps du chunk. Quand le corps ne contient aucun terme surligné
et que la colonne de contexte en contient, l'extrait est pris dans le titre de la note et le
chemin des en-têtes : une note trouvée par son titre montre `Projet Datacron / **Statut**` au
lieu d'une première phrase sans rapport. Un index hérité sans colonne de contexte garde
l'extrait du corps.

La colonne qui a correspondu se décide sur des marqueurs privés, pas sur la décoration
publique `**`. FTS5 renvoie les premiers tokens d'une colonne quand rien n'y correspond, et
`**` est aussi du gras Markdown ordinaire : un corps en gras passerait donc pour une
correspondance et supprimerait l'extrait même que cette fonction sert à produire. Un extrait
de contexte porte en outre sa propre source non décorée pour la rédaction : la garde des
secrets compare au corps du chunk, et une comparaison au corps ne peut jamais voir un secret
porté par un titre ou un en-tête.

Le filtre de périmètre `frontmatter` est servi par une table `note_frontmatter` de paires
clé/valeur repliées en casse, une ligne par scalaire ou par élément de liste, produite par la
même règle d'aplatissement que la comparaison en mémoire et dérivée des mêmes métadonnées
sérialisées. Ce dernier point n'est pas un détail : `list_notes` compare au passage par JSON,
où un horodatage YAML non quoté est déjà devenu sa chaîne ISO ; des paires construites depuis
les objets Python vifs indexeraient une espace là où l'autre outil attend un `T`, et les deux
outils se contrediraient sur un même vault.

Une ouverture en écriture reconstruit la table depuis les métadonnées indexées, à chaque fois
et sans marqueur. Une version antérieure à la table écrit des notes sans paires, et un marqueur
à usage unique ferait sauter la réparation pour toujours à la mise à jour suivante : c'est une
réponse fausse, pas une réponse lente. La même ouverture regarnit le contexte des chunks qui en
manquent, pour la même raison. Une ouverture certifiée en lecture seule ne change rien et
revient au balayage des métadonnées : le filtre reste exact dans les deux modes.

La migration de la colonne de contexte consigne désormais son nombre de lignes et sa durée, et
`pytest-xdist` fait partie des dépendances de développement :
`uv run --frozen --extra dev pytest -n auto` exécute la suite en parallèle avec un répertoire
temporaire par worker. Deux sessions pytest lancées à la main dans le même dépôt partagent
toujours la racine temporaire par défaut et ne doivent pas se chevaucher. La CI exécute
aussi la suite en parallèle, et garde chaque fichier de test sur un seul processus
(`--dist=loadfile`).
