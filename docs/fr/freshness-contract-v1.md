# Contrat de fraîcheur v1

**Français** | [English](../en/freshness-contract-v1.md)

## `freshness-contract-v1`

Ce contrat définit le hash d'une note Markdown. L'entrée est la séquence ordonnée
exacte d'octets retournée par une lecture binaire réussie du fichier. L'algorithme
est SHA-256 et la sortie est une chaîne de 64 caractères hexadécimaux ASCII en
minuscules. Il n'y a aucune normalisation : ni conversion des fins de ligne, ni
suppression de BOM, ni ré-encodage texte, ni ajout ou retrait du newline final, ni
normalisation Unicode. La frontière normative est `bytes -> hash` ; l'implémentation
de référence Datacron est `sha256_bytes(path.read_bytes())`.

`get_note` retourne ce digest sous `note_content_hash` et conserve `content_hash`
comme alias compatible. Il retourne aussi `content_hash_contract` avec la valeur
`freshness-contract-v1`. Un consommateur autonome peut appliquer cette spécification
localement : Cortex n'appelle jamais Datacron au runtime pour décider de sa fraîcheur. Ce
contrat de hash de contenu n'a aucun rapport avec le verdict de revérification `freshness` que
renvoient `get_note`, `recall`, `search_text` et `session_context` quand le vault déclare des délais.

Le manifeste partagé `tests/fixtures/freshness-contract-v1.json` contient les vecteurs
Base64 pour LF, CRLF, BOM et Unicode NFD. Les tests les écrivent en binaire avant le hash.

## Fenêtre de fraîcheur de l'index MCP

Les lectures appuyées sur l'index (`search_text`, `search_regex` et `get_backlinks`)
déclenchent un repair-on-read au plus une fois par intervalle. L'intervalle est configuré
par `DATACRON_REPAIR_MIN_INTERVAL_SECONDS` et vaut 30 secondes par défaut. Entre deux
sweeps, ces outils servent l'index courant : une modification effectuée hors de Datacron
peut donc rester invisible jusqu'à la première lecture indexée suivant l'expiration de
l'intervalle. La valeur `0` restaure un sweep avant chaque lecture indexée.

Cette fenêtre ne s'applique pas aux écritures réalisées par les tools Datacron : leur
reconcile reste synchrone et la modification est indexée avant la réponse du tool. Elle ne
s'applique pas non plus à `get_health`, qui relit exhaustivement le vault et l'index à
chaque appel afin de fournir un diagnostic ponctuel exact.

## Hash de chunk dérivé

Pour une lecture par `chunk_id`, `get_note` retourne aussi `chunk_content_hash` : le
`content_hash` déjà indexé du chunk, calculé à partir de `chunk.content.encode("utf-8")`.
Le chunk est dérivé du parsing ; ce digest n'est pas celui d'une tranche d'octets source.

## `sha256-path-content-hash-rollup-v1`

`vault_checksum` est un contrat distinct et inchangé. Il calcule un rollup SHA-256 des
chemins relatifs triés et des hashes de note déjà calculés : chemin UTF-8, NUL, hash ASCII,
puis LF. Il sert de checksum ponctuel du vault, pas de hash d'une note.
