---
title: Frontière de sécurité locale de Datacron
verified: 2026-12-02
tested_on: "Datacron MCP stdio / mcp 2.3.x / Python 3.11"
---

# Frontière de sécurité locale de Datacron

**Français** | [English](../en/security-boundary.md)

Datacron sert aujourd'hui un seul vault Markdown local via MCP stdio. La garantie de sécurité
du serveur est délibérément plus étroite qu'une résistance à l'injection de prompt pour un
agent ou un modèle.

## Frontière de responsabilité

Le serveur garantit que :

- l'accès filesystem aux notes passe par un unique `VaultScope` ;
- les lectures restent dans le vault configuré et les écritures exigent en plus
  `DATACRON_WRITE_PATHS` ;
- le texte du vault est renvoyé dans une enveloppe de données seule ;
- les outils enregistrés n'évaluent pas le contenu des notes et ne le transforment pas en
  commande filesystem, processus arbitraire ou requête réseau ;
- l'attribution d'écriture vient du contexte de transport MCP, jamais du contenu d'une note ;
- les valeurs probablement secrètes sont expurgées aux frontières de sortie configurées.

Le consommateur MCP reste responsable de décider s'il appelle un autre outil. Un modèle peut
toujours être influencé par une prose hostile et recopier cette prose dans un nouvel appel
d'outil explicite. L'enveloppe et l'échappement côté serveur ne prouvent pas la conformité du
modèle.

## Identité de l'appelant

Le transport supporté est le stdio local. `StdioCallerIdentityProvider` est le seul point
d'attribution de l'appelant. La connexion du processus OS local est la frontière de confiance ;
le nom du client MCP, sa version et son identifiant client sont des métadonnées d'attribution
auto-déclarées, pas des identifiants vérifiés cryptographiquement. Le contenu du vault ne peut
pas fixer l'acteur dans le journal d'opérations durable.

Un transport distant doit remplacer le fournisseur d'identité par un fournisseur qui valide
les identifiants avant de construire un acteur. L'authentification distante, le SSO, les
espaces de noms par tenant et les ACL inter-tenants ne sont pas implémentés.

## Périmètre du vault

`SingleTenantVaultScope` confine tout chemin à une racine de vault configurée, et les deux
frontières la rétrécissent différemment.

Les lectures ne sont **pas** autorisées dans tout le vault. Toute lecture de note passe aussi
l'admission : le chemin doit finir par `.md`, aucun composant parent ne doit commencer par un
point ni figurer dans `excluded_folders`, et le nom de fichier ne doit pas figurer dans
`excluded_files`, les deux venant de `VAULT.yaml` et comparés sans tenir compte de la casse. Un
fichier que le vault contient mais que la politique exclut est refusé à tous les outils de
lecture. Chaque entrée est un nom unique : celle de `excluded_folders` est comparée aux
dossiers parents d'une note, celle de `excluded_files` à son nom de fichier, n'importe où dans
le vault. Un `/` final est retiré, et une entrée qui
contient encore un `/` ou un `\` est refusée au démarrage, en la nommant, au lieu d'être
chargée comme une exclusion qui ne correspondrait jamais à rien. Sous Windows, un composant de
chemin contenant `:` est refusé, car il désigne un flux de données alternatif NTFS.

Les écritures sont confinées à la racine du vault et doivent en plus tomber dans une racine
`DATACRON_WRITE_PATHS` explicite. Aucune des deux frontières n'implique l'autre : un chemin peut
être lisible et non inscriptible, et un chemin hors admission n'est ni l'un ni l'autre. Toute
écriture de note passe la même admission qu'une lecture, sur le chemin tel que donné et sur le
chemin résolu, avant que la note soit ouverte, et le refus est identique que la note existe ou
non. Une écriture et toute garde de chemin hôte dans `datacron.core.link_guards` refusent aussi un
chemin qui traverse un lien symbolique, une jonction ou un point d'analyse de lien sur toute la
chaîne des ancêtres (seuls les firmlinks système macOS `/var`, `/tmp` et `/etc` étant exemptés) ;
les autres points d'analyse, comme les fichiers fantômes cloud de OneDrive, ne sont pas des liens
et sont traités normalement. La réparation de reprise (`repair_recovery`) applique également
`assert_within_write_paths` et les contrôles lexicaux de chemin et de lien avant `.resolve()`, puis
les revérifie sous verrou consultatif. Un chemin refusé est rapporté sous la forme relative au vault
envoyée par le client ; le chemin résolu sur l'hôte n'est journalisé que localement.

Les fichiers de runbook ont une seconde racine d'écriture, distincte, le vault runbooks
(`DATACRON_RUNBOOK_VAULT`, sinon `_runbooks` à côté de `_memory`), toujours dans le vault servi. Seule la
capture de runbook y écrit, et elle ne lit jamais `DATACRON_WRITE_PATHS` ; les outils
d'écriture génériques ne traitent jamais le vault runbooks comme un chemin d'écriture. Une
écriture de runbook doit aussi tomber dans un dossier qui appartient à un domaine de runbooks
(nommé comme un runbook, ou listé comme membre), et elle est toujours refusée sous les
`runbooks.protected_paths` et sous `.git`, `confluence-source` ou `confluence-updates`. Les
domaines subdivisent le vault runbooks, sont deux à deux disjoints, ont chacun leur propre
écrivain confiné à leur racine, et un domaine mal configuré désactive toute la capture. La
capture ne lance jamais git ; elle ne fait que lire des fichiers pour refuser une écriture
pendant que git est occupé ou qu'un fichier contient un conflit. Voir
[Runbooks](runbooks.md#frontière-décriture) et [Domaines](runbooks.md#domaines).

Des adaptateurs de lecture et d'écriture à périmètre médient les opérations filesystem, tandis
que les résultats d'index, la résolution de chunk, les backlinks, les ressources, les
métadonnées d'audit et la racine de recherche ripgrep fixe sont vérifiés contre la même
dépendance de périmètre. Les enregistrements du journal que renvoient `audit_query` et
`get_note_history` passent l'admission des notes quand ils désignent une note Markdown, que la
note existe encore ou non, et chaque chaîne de leurs paramètres est masquée comme leur chemin.
L'état de reprise n'est pas filtré par l'admission : une opération bloquée sur un sidecar, une
pièce jointe ou une note exclue compte toujours dans `get_health`.

Le lecteur sous-jacent et l'écrivain durable conservent leurs propres contrôles de confinement
de chemin. `VaultScope` est la couture de remplacement pour une future politique d'ACL ou
d'espace de noms ; l'implémentation actuelle n'est pas un mécanisme d'isolation multi-tenant.

## Politique système verrouillée (`policy.yaml`)

Les administrateurs peuvent déployer un fichier de politique OS en lecture seule hors de
portée utilisateur afin que la configuration locale du poste ne puisse pas relâcher les
plafonds de sécurité :

- Linux : `/etc/datacron/policy.yaml`
- macOS : `/Library/Application Support/Datacron/policy.yaml`
- Windows : `%ProgramData%\Datacron\policy.yaml` résolu via le noyau OS (`GetSystemWindowsDirectoryW`) et HKLM `SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\ProgramData`, en ignorant les variables utilisateur `PROGRAMDATA` et `SYSTEMDRIVE`
- Complément explicite : `DATACRON_POLICY_FILE` (chemin explicite ; échoue en mode fermé s'il est absent ou lié symboliquement sur l'un quelconque de ses ancêtres via `datacron.core.link_guards` ; fusionne au plafond de sécurité le plus strict champ par champ lorsqu'un `policy.yaml` OS existe déjà)

Tout fichier malformé, clé inconnue, regex invalide ou catastrophique (vérifiée via la garde AST
`re._parser` partagée dans `datacron.core.regex_safety`) ou composant lien symbolique échoue de
façon fermée au démarrage. Les plafonds de politique restent appliqués dans `Settings.model_copy`,
Companion, `compact-memory`, `migrate-memory`, `setup`, `glossary import` et `runbook_capture`.
Champs pris en charge :

- `force_read_only` : impose le mode lecture seule certifié (`DATACRON_READ_ONLY=true`) et refuse l'enregistrement des outils d'écriture.
- `forbid_disable_secret_redaction` : refuse `DATACRON_REDACT_SECRETS=off`.
- `required_redact_secrets` : impose un plancher non contournable (`log`, `retrieval` ou `all`).
- `require_strict_durability` : force `DATACRON_DURABILITY=strict`.
- `block_secret_writes` : active la garde d'écriture sur les secrets même si `DATACRON_BLOCK_SECRET_WRITES` vaut false.
- `allowed_tool_profiles` : restreint `DATACRON_TOOL_PROFILE` (par exemple `["essential"]`).
- `allowed_write_roots` : impose que chaque entrée de `DATACRON_WRITE_PATHS` se trouve sous une racine approuvée. Les entrées doivent être des chemins absolus : une entrée relative, ou relative à la racine sous Windows comme `\srv\x`, empêche le chargement de la politique.
- `extra_secret_redaction_patterns` : ajoute des expressions régulières validées à `SecretRedactor`.

Inspecter et valider les politiques hors ligne avec `datacron policy validate <fichier>`,
`datacron policy show` et `datacron policy schema`.

## Expurgation des secrets

Les secrets ne devraient pas être stockés dans un vault Markdown. Utilise un gestionnaire de
secrets et active le chiffrement de volume pour le vault et le sidecar `.datacron` au repos.

`DATACRON_REDACT_SECRETS` accepte :

- `off` : aucune expurgation optionnelle FileLogger ni de récupération ;
- `log` : expurgation FileLogger seulement ;
- `retrieval` : expurgation à la récupération MCP seulement ;
- `all` : les deux frontières, et la valeur par défaut conservatrice.

Le journal d'opérations durable expurge toujours les valeurs détectées, indépendamment de
cette politique optionnelle. Cela empêche qu'un réglage d'audit rende des identifiants clairs
durables. L'historique exact des notes n'est pas expurgé car il constitue le matériau source
réversible, pas un journal de sortie.

Le détecteur par défaut couvre les mots de passe étiquetés, les tokens, les clés et
empreintes (y compris les clés composées, entre guillemets ou mises en forme Markdown en gras,
italique ou code comme `DB_PASSWORD=`, `"api_key":`, `**Password:**` ou en scalaires de bloc YAML
`|`/`>`, ainsi que les libellés `mot de passe` et `mdp`), les identifiants Bearer et Basic, les
mots de passe placés dans une URL, les préfixes de token courants (GitHub, GitLab, HashiCorp Vault
`hvs.`/`hvb.`, npm `npm_`, PyPI `pypi-`, jetons et webhooks Slack, Stripe, clés d'API Google, clés
de type OpenAI, Anthropic, JWT), les identifiants Azure Storage `AccountKey=`, les clés d'accès
AWS, les clés privées PEM et PGP analysées en temps linéaire et les slugs de titre porteurs de
secrets, tout en ignorant les marqueurs `[REDACTED]` déjà masqués. Des expressions régulières
supplémentaires peuvent être fournies sous forme de liste JSON de chaînes dans
`DATACRON_SECRET_REDACTION_PATTERNS` ou via `extra_secret_redaction_patterns` dans `policy.yaml`
(toutes deux validées par `datacron.core.regex_safety` pour rejeter répétitions imbriquées,
alternances quantifiées, rétro-références répétées et suites de quantificateurs non bornés). Une
expression personnalisée peut définir un groupe nommé `secret` pour préserver le contexte de la
correspondance ; sinon la correspondance complète est remplacée.

Un motif personnalisé n'est pas supposé rapide. Le contrôle statique de forme ci-dessus n'est
qu'un premier filtre : chaque motif personnalisé s'exécute aussi sous un délai d'exécution
strict (module `regex`), et la syntaxe `re` reste la règle de validité, donc une syntaxe
propre à `regex` comme la correspondance approximative `{e<=1}` ou le POSIX `[[:alpha:]]`
est refusée. Si un motif dépasse le délai, Datacron échoue en mode fermé : une lecture
renvoie un marqueur de retenue au lieu du texte, une écriture est refusée et une ligne de
journal est retenue. Un texte dont l'analyse a dépassé le délai reste retenu ou refusé
jusqu'à cinq minutes (durée de vie fixe), puis le motif est de nouveau exécuté sur lui. Les
motifs intégrés sont en temps linéaire et continuent d'utiliser `re`.

Lorsque `DATACRON_BLOCK_SECRET_WRITES=true` (ou `block_secret_writes: true` dans `policy.yaml`), les
écritures courantes journalisées ou non, `apply_organization_manifest`, `runbook_capture` (y compris
son paramètre `source`) et `revert_note` inspectent le contenu cible, et passent toutes par la même
garde avant commit. Une écriture est refusée avec `SecretWriteBlockedError` lorsque la note
résultante contient un identifiant à haute confiance que la note ne contenait pas déjà. La garde
compare les identifiants trouvés dans toute la note avant et après l'écriture : assembler un secret
en plusieurs écritures est donc refusé, y compris par suppression (retirer une ligne qui cassait un
bloc PEM ou séparait un libellé de sa valeur). Un secret déjà présent dans une note ne bloque pas
les écritures suivantes, et une restauration qui rétablit une révision contenant un secret absent de
la note courante est refusée. Dans un manifeste d'organisation, les notes sont vérifiées en entier,
faute de contenu précédent, et `.datacron/VAULT.yaml` est comparé au fichier actuel : un secret qui
s'y trouve déjà ne bloque pas un autre changement. `mode="validate"` refuse ce que `mode="apply"`
refuserait. La garde couvre les notes et les manifestes, pas les réglages qu'une personne écrit avec
`datacron config set`, `glossary import` ou le Companion. Types détectés : formats de jetons connus,
identifiants `Authorization`/Bearer/Basic, mots de passe dans une URL, identifiants `AccountKey=` et
webhooks, clés privées PEM, affectations libellées avec une valeur d'allure secrète
(`password: ...`, `DB_PASSWORD=...`, y compris une valeur sur la ligne suivante ou dans un scalaire
de bloc YAML à toute profondeur) et motifs personnalisés. Les valeurs fictives (`<token>`, `${VAR}`,
`{{ var }}`, `%VAR%`, `%(name)s`, `YOUR_TOKEN_HERE`, `your-token-here`, `[REDACTED]`) et les
libellés de prose ("The token is stored in Vault", `password: documentation`) sont ignorés : une
valeur composée de lettres seules ne compte qu'en forme d'affectation ou de variable d'environnement
(`password=...`, `DB_PASSWORD: ...`), et un jeton Bearer ou Basic doit contenir un chiffre ou un
symbole, ou une valeur Basic qui se décode en `user:password`. La forme à tiret
`password-Xk9mP2vL8q` n'est pas détectée à l'écriture, car elle ne se distingue pas de la prose
comme `password-reset`. Les lectures temporelles (`get_note(as_of=...)`) conservent les mêmes
garanties de rédaction, confinement et sandbox que les lectures courantes. Les opérateurs peuvent
aussi auditer les notes admises en lecture seule avec
`datacron scan-secrets --format text|json|sarif` (ou exporter un cliché pseudonymisé via
`datacron doctor --support-bundle <fichier.json>`, qui hache les chemins, nettoie les racines
locales et passe la sortie par `SecretRedactor`).

Exemple :

```powershell
$env:DATACRON_REDACT_SECRETS = "all"
$env:DATACRON_SECRET_REDACTION_PATTERNS = '["INTERNAL-[0-9]{8}"]'
```

L'expurgation est une prévention de perte déterministe, pas une validation d'identifiants ni un
nettoyage du vault. Des faux positifs sont possibles avec la valeur par défaut conservatrice.

Les métadonnées des titres sont vérifiées dans la note parente complète, y compris
avec les motifs multilignes personnalisés. Lorsqu'un titre protégé contribue au
chemin d'un chunk, les cartes, recherches, backlinks et pointeurs de navigation
renvoient un alias opaque à la place du slug du titre. Transmets cet alias inchangé
à `get_note` : il retrouve le chunk indexé et conserve les contrôles de fraîcheur.
Les identifiants stockés, les octets des notes et leurs hashes restent inchangés.
Les snippets construits par la recherche ne peuvent pas réintroduire le titre
protégé dans leurs libellés de contexte.

## Texte retiré d'une note

Quand tu retires du texte d'une note, l'index de recherche est mis à jour en deux temps.

- La prochaine indexation de la note efface l'ancien passage du fichier d'index.
- Des mots isolés de ce passage, et avec un peu d'effort leur ordre, peuvent rester dans la partie
  recherche de l'index jusqu'à ce que `datacron index` soit lancé, ou **Mettre l'index à jour** dans
  le Companion. La lecture d'une note et les écritures d'un assistant ne font pas ce nettoyage. Si un
  autre programme utilise l'index, la commande ou le panneau le dit : ferme tes assistants IA et
  relance. Un index abîmé n'est pas nettoyé : reconstruis-le avec `datacron reindex`.

**Le texte retiré avant cette version** peut encore être dans le fichier d'index. Ferme tes
assistants IA, puis lance `datacron reindex` une fois, ou clique sur **Reconstruire tout l'index**
sur la page **Vaults & Index**. Si ta mémoire a son propre vault, donne aussi `--memory-vault`.

Cela ne concerne que l'index de recherche. L'historique des notes et les sauvegardes gardent le texte
antérieur par conception, tout comme les historiques git. Si le texte retiré était un mot de passe ou
une clé, change-le.

## Archives de sauvegarde

`datacron export` et `datacron backup` écrivent des archives ZIP **non chiffrées**. Seule la [copie
verrouillée](#copie-verrouillée), faite dans le Companion, est chiffrée. Ces archives contiennent
tes notes, l'historique des dépôts git qu'elles prennent et, sauf archive allégée ou créée avec
`--no-history`, les versions précédentes de tes notes. Avec `--include-docs`, ou quand le vault de
runbooks est le vault de documentation, elles contiennent aussi tes documents privés. Des secrets
que tu as retirés depuis peuvent rester dans ces historiques, et l'expurgation des secrets ne
s'applique pas aux archives. Une destination synchronisée envoie en ligne ce qu'elle reçoit : n'en
choisis une que si cela te convient. Voir [Sauvegarde, export et import](backup-and-transfer.md).

## Copie verrouillée

Le Companion peut faire une copie verrouillée : un ZIP d'une seule entrée, l'archive Datacron
habituelle, verrouillée en AES-256 de WinZip (AE-2) par un mot de passe de 8 mots. Les sauvegardes
régulières, `datacron export` et la copie d'urgence ne changent pas et restent lisibles.

**Ce que le verrou protège :** le contenu de ce fichier, ce qui comprend les noms des notes et leur
nombre.

**Ce que voit toute personne qui a le fichier :** son nom (date, heure, numéro de feuille), sa taille
(proche de celle des notes compressées), le commentaire du ZIP (numéro de format et numéro de
feuille), le nom de l'entrée qu'il contient, qui dit la langue, et son heure. Le numéro de feuille
est calculé à partir des mots (scrypt) : les copies faites avec les mêmes mots portent le même
numéro. Pour une seule copie, tester un mot de passe contre ce numéro coûte plus cher qu'essayer le
verrou lui-même. Qui détient les copies de nombreuses personnes différentes peut trier un même essai
parmi toutes d'un seul coup grâce au numéro de feuille, soit un gain d'environ 13 bits sur 80. Le
texte laissé à côté de la copie dit que c'est une copie verrouillée de Datacron et comment l'ouvrir ;
il ne contient ni mot ni chemin.

**Solidité.** Les mots portent 80 bits aléatoires. C'est moins que 128 bits, le repère habituel pour
un secret qui doit durer. Le format impose la dérivation PBKDF2-HMAC-SHA1 à 1 000 tours, qui ralentit
très peu chaque essai, et rien ne limite le nombre d'essais sur un fichier que quelqu'un a pris. Les
mots sont tirés par Datacron, pas choisis.

**Ce contre quoi elle ne protège pas :**

- La perte ou le remplacement : qui peut écrire dans le dossier peut effacer le fichier ou en mettre
  un autre à sa place. Un octet modifié du contenu verrouillé est détecté, et Datacron contrôle la
  copie entière avant de restaurer. Le nom du fichier et le numéro de feuille ne sont pas couverts.
  Le verrou ne dit pas qui a fait une copie : qui connaît les mots peut en faire une autre.
- Une personne qui a les mots, ou un programme lancé sur l'ordinateur qui peut lire l'écran, le
  clavier ou le presse-papiers. Datacron ne garde les mots dans aucun fichier, réglage ou journal,
  mais la feuille imprimée les porte, et Windows peut garder ce que tu copies.
- Les autres exemplaires des notes : les notes sur l'ordinateur, les sauvegardes régulières, les
  copies d'urgence et les fichiers sortis d'une copie verrouillée restent lisibles.
- Pendant qu'une copie se fait, les fichiers sont d'abord recopiés, puis l'archive est construite,
  les deux sans verrou, dans des dossiers nommés `datacron-backup-...` du dossier temporaire de
  l'ordinateur, et supprimés à la fin. Si l'ordinateur s'arrête, si le processus est tué ou si un
  autre programme garde l'un d'eux ouvert, ils peuvent y rester, à supprimer à la main, jusqu'à ce
  qu'une copie ou une sauvegarde ultérieure de Datacron, ou l'ouverture du panneau, plus d'un jour
  après, les supprime.

Le format s'ouvre sans Datacron. Il a été essayé ici avec la ligne de commande de 7-Zip et le `tar`
de Windows, sur de petits fichiers ; la fenêtre de 7-Zip, Keka et PeaZip n'ont pas été essayés.
Ce qui en sort est lisible et se pose à côté de la copie : ouverte dans un dossier synchronisé ou sur
une clé, elle y laisse les notes lisibles, et un fichier supprimé d'un compte en ligne peut rester
dans sa corbeille.

## Sortie du hash de contenu

`get_note` renvoie aussi le hash de note exact aux octets sous `content_hash` et
`note_content_hash`, plus l'identifiant `content_hash_contract`. Les lectures par chunk
renvoient `chunk_content_hash`, le SHA-256 du contenu de chunk dérivé indexé. Ces champs sont
des digests hexadécimaux minuscules de longueur fixe, pas le contenu brut d'une note ou d'un
chunk. Ils ne contournent ni l'expurgation à la récupération, ni le sandboxing, ni les
contrôles de périmètre du vault ; seuls les champs porteurs de contenu restent soumis à ces
frontières.

## Divulgation des erreurs

Une erreur système inattendue rend la même enveloppe opaque, quel que soit l'outil :

```json
{"error": {"type": "RuntimeError", "message": "internal error",
           "code": "internal_error", "correlation_id": "d5eb466345ad"}}
```

Rien du système de fichiers hôte ne franchit la surface - ni `errno`, ni `winerror`, ni chemin,
ni `strerror`. C'est la frontière, et elle est délibérée : l'appelant d'une surface MCP n'a pas à
recevoir une carte de la machine qui le sert.

Le détail n'est pas perdu, il est local. L'exception complète, traceback compris, part dans le
FileLogger sous le même `correlation_id` que porte la charge utile, de sorte qu'un opérateur qui
tient une erreur peut retrouver la ligne de journal qui l'explique. Citer le `correlation_id`,
pas le message : `code` est le champ stable sur lequel brancher, le message est de la prose.

Le lire avec `error.get("code")`. La plupart des charges d'erreur ne portent aucun `code` - un
argument refusé ou une note absente ne rendent que `type` et `message` - de sorte que le champ
marque les classes d'échec sur lesquelles il vaut la peine de brancher, pas toutes les erreurs.

## Capacités d'outils auditées

Le manifeste fermé est `datacron.mcp.security_manifest.MCP_TOOL_CAPABILITIES`. La propriété
bloquante sur la surface d'injection le compare au registre `MCPServer` vivant. La seule capacité
adossée à un processus est `search_regex`, qui démarre l'exécutable ripgrep configuré avec des
arguments de motif et de glob fournis explicitement par l'appelant. Quand cet exécutable ne peut
pas être lancé, `search_regex` ne démarre aucun processus : il compile le motif fourni par
l'appelant avec le module `re` de Python, qui décide de sa validité, et l'évalue avec le module
`regex` (exécution seulement, sous l'échéance) contre les corps de chunks indexés dans ce
processus. Ce chemin refuse les motifs trop longs et les formes catastrophiques connues avant
toute lecture de l'index (un premier filtre, pas la protection), puis exécute chaque ligne sous
un délai strict égal au temps restant de l'échéance de recherche. En cas de dépassement, la
recherche se termine par l'erreur "regex fallback exceeded its advisory timeout" et le thread
de travail s'arrête. Cela reste un chemin au mieux et non un bac à sable : ripgrep reste le
chemin préféré et s'exécute en temps linéaire. Aucun outil MCP ne fournit d'accès réseau,
d'exécution de processus arbitraire, d'`eval` ni de dispatch dynamique d'outil.

La frontière serveur n'accède à aucun gestionnaire privé du SDK. Elle délègue à l'API publique
`MCPServer.call_tool` puis traduit un nom d'outil inconnu en erreur JSON-RPC `-32602`. Une
ressource absente utilise également `-32602`, tandis qu'une panne interne de lecture de ressource
est assainie en `-32603` sans exposer le détail de l'exception.

## Frontière HTTP locale du Companion

Datacron Companion écoute exclusivement sur l'interface locale `127.0.0.1` (`datacron companion`),
sert une page HTML unique protégée par un nonce CSP par réponse et un jeton de session en en-tête,
valide `Host` et `Origin` sur les routes API **`GET` comme `POST`**, refuse d'enregistrer la racine
du profil utilisateur (`Path.home()`) comme cible de vault, et traduit `ReadOnlyModeError`,
`PathConfinementError` et `SystemPolicyError` en statut HTTP `403`.

La page HTML porte `Content-Security-Policy` (`frame-ancestors 'none'`),
`Cross-Origin-Opener-Policy: same-origin` et `Cross-Origin-Resource-Policy: same-origin`. Les
réponses JSON de l'API portent `X-Frame-Options: DENY`, `Cross-Origin-Opener-Policy: same-origin` et
`Cross-Origin-Resource-Policy: same-origin`. Les réponses d'erreur intégrées du serveur HTTP
(méthodes non prises en charge, requêtes malformées) ne portent qu'un texte fixe.

Le jeton de session protège contre les pages web : CSRF, DNS rebinding, lectures inter-origines et
inclusion dans un cadre. Il n'authentifie pas les processus locaux. Tout ce qui peut se connecter à
`127.0.0.1`, y compris la session d'un autre compte sur un hôte partagé (Remote Desktop Session
Host, Linux multi-utilisateur), peut charger la page, lire le jeton et agir avec les droits du
vault, du profil et de l'enregistrement MCP de l'utilisateur du Companion, y compris repointer le
Companion vers n'importe quel dossier que cet utilisateur peut lire, puis le lire via l'API. Lancer le Companion
uniquement là où tous les comptes locaux sont de confiance, et l'arrêter (Ctrl+C) après usage. Les
processus du même utilisateur sont hors périmètre : ils peuvent déjà lire le vault.
