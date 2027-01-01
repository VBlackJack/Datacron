# Questions fréquentes

**Français** | [English](../en/faq.md)

Ces réponses décrivent le comportement actuel de Datacron. Pour les procédures complètes, voir le
[guide d'installation et de configuration](setup.md), le
[guide de l'installeur Windows](installation-windows.md) et la
[santé opérationnelle et durabilité](operational-health.md).

## Datacron a configuré le mauvais dossier - ou mon profil utilisateur - comme vault. Pourquoi et comment le réparer ?

Le setup interactif utilise le chemin de vault sélectionné ; son défaut est le dossier courant,
sauf quand tu le lances depuis ton dossier utilisateur : il propose alors un dossier `Datacron` dans
tes Documents, et il redemande si tu saisis ton dossier utilisateur lui-même ou un fichier.
Les versions actuelles expliquent ce choix avant de poser la question. Le mode non interactif
`setup --yes` n'adopte plus un dossier arbitraire : il exige `--vault`,
`DATACRON_VAULT_ROOT` ou un `.datacron/VAULT.yaml` existant dans le dossier courant. La racine du
dossier de ton profil utilisateur est toujours refusée dans le setup CLI et Datacron Companion,
même si elle est passée explicitement. Un sous-dossier dédié dans le profil reste valide.

Retire uniquement les entrées MCP de Datacron pour la mauvaise cible, puis configure le bon
dossier :

```bash
datacron unregister --client all --scope both --vault "MAUVAIS_CHEMIN"
datacron setup --client all --scope both --vault "BON_CHEMIN"
```

`unregister` préserve les autres serveurs MCP et ne supprime aucune note. Si tu as aussi installé
un protocole mémoire au scope projet, retire séparément son bloc marqué depuis le workspace où il
a été installé :

```bash
datacron protocol uninstall --client all --scope project --project "CHEMIN_WORKSPACE"
```

N'utilise pas `--reset` pour déplacer un vault : reset agit seulement sur la configuration et
l'index Datacron du vault sélectionné, pas sur les enregistrements clients.

## Pourquoi mon assistant IA ne peut-il pas écrire de notes ?

Par défaut, les assistants IA peuvent lire tes notes mais jamais les modifier. Pour leur permettre
de créer et mettre à jour des notes, coche **Autoriser mes assistants IA à écrire des notes**
dans l'installeur Windows (`Datacron-Setup.exe`). L'autorisation par défaut couvre uniquement trois sous-dossiers dédiés :
`<vault>/_memory`, `<vault>/_drafts` et `<vault>/_journal`. Tout le reste reste intouchable. Le mode
certifié `--read-only` et une politique entreprise verrouillée `policy.yaml` (`force_read_only`,
`allowed_write_roots`) bloquent l'écriture même quand cette autorisation est activée.

Par la voie graphique, ouvre Datacron Companion > Clients MCP, choisis l'assistant sous
**Assistant à configurer**, coche **Autoriser ces assistants à écrire des notes (seulement dans
_memory, _drafts et _journal)**, clique sur **Configurer**, confirme, puis redémarre l'assistant IA.
Si la case est déjà cochée, l'assistant choisi peut déjà écrire.

En mode Dual-Vault, `_memory` se trouve dans le vault mémoire. La page **Clients MCP** du
Companion dit ce que chaque assistant peut faire. **Diagnostics** nomme, sous **Dossiers où
l'écriture est autorisée**, les dossiers où le panneau lui-même peut modifier des notes : cela ne
veut pas dire qu'un assistant peut y écrire.

Tu peux aussi activer l'écriture plus tard en relançant le setup, puis redémarrer l'assistant IA
pour qu'il recharge la configuration :

```bash
datacron setup --yes --vault "CHEMIN_VAULT" --client all --scope both --enable-write
```

Utilise `--write-path` pour remplacer les trois sous-dossiers par défaut par un emplacement
explicite ; tous les autres chemins restent protégés. L'option de l'installeur **Retenir cette
autorisation pour les assistants IA installés plus tard**, ou le flag CLI `--machine-wide-write`,
réutilise la même autorisation pour les assistants ajoutés à l'avenir. Elle n'élargit jamais les
emplacements d'écriture sélectionnés.

## Pourquoi Antigravity ne voit-il pas Datacron ?

Datacron détecte le profil Antigravity actif uniquement dans `~/.gemini/antigravity`. Au scope
utilisateur, il fusionne le serveur `datacron` dans `~/.gemini/config/mcp_config.json`. Au scope
projet, il écrit `<vault>/.agents/mcp_config.json` ; Antigravity ne charge ce fichier que lorsque
le dossier du vault est ouvert comme workspace dans l'IDE. Redémarre Antigravity après le setup
pour qu'il recharge la configuration MCP.

```bash
datacron setup --yes --vault "CHEMIN_VAULT" --client antigravity --scope both
```

Le chemin workspace a été validé E2E le 2026-07-19. Datacron écrit et teste unitairement la cible
utilisateur, mais la découverte de ce fichier global par Antigravity doit encore être validée avec
la version installée de l'IDE. Si la route globale ne se charge pas, ouvre le vault comme
workspace et utilise la route `.agents/mcp_config.json` validée. Les anciens dossiers de profil
`antigravity-ide` et `antigravity-backup` sont volontairement ignorés.

## Pourquoi LM Studio ne voit-il pas Datacron ?

LM Studio 0.3.17+ possède une seule configuration MCP utilisateur dans
`~/.lmstudio/mcp.json` et aucune configuration projet. Datacron détecte le vrai dossier de
profil `~/.lmstudio`, puis fusionne uniquement l'entrée `datacron` et préserve tous les autres
serveurs et réglages.

```bash
datacron setup --yes --vault "CHEMIN_VAULT" --client lmstudio --scope user
```

Redémarre LM Studio après le setup pour qu'il recharge le fichier. N'utilise pas
`--scope project` : LM Studio ne possède aucune cible projet. Son absence de
`datacron protocol install` est aussi volontaire, car la documentation officielle ne définit
aucun fichier d'instructions globales. Le [deeplink du README](../../README.fr.md#ajouter-datacron-à-lm-studio)
est une alternative manuelle pour les installations Python, mais ses placeholders
`<YOUR_VAULT>` doivent être remplacés dans l'éditeur MCP.

## Pourquoi l'installation du protocole mémoire échoue-t-elle pour Windsurf ?

Windsurf garde ses règles globales dans `~/.codeium/windsurf/memories/global_rules.md` et
n'accepte pas plus de 6000 caractères dans ce fichier. Datacron installe un bloc compact dédié à
Windsurf d'environ 1520 caractères (laissant environ 4470 caractères pour tes propres règles, contre
environ 5800 caractères pour les autres clients). L'installation n'est refusée pour Windsurf que si
tes règles existantes plus ce bloc compact dépassent 6000 caractères.

Ce qui se passe :

- le fichier reste exactement tel qu'il était : Datacron ne tronque jamais le bloc ni tes règles ;
- l'enregistrement MCP est une étape distincte et n'est pas touché : Windsurf voit toujours les
  outils de Datacron, seules les instructions mémoire manquent ;
- `datacron protocol install` (et l'installeur Windows, qui l'exécute) signale l'échec pour
  Windsurf, avec la taille du bloc, la taille de tes règles existantes et le nombre de caractères
  en trop. Les autres clients sont installés normalement.

Pour libérer la place, déplace l'excédent hors de `global_rules.md`, par exemple dans une règle
d'espace de travail sous `.windsurf/rules/` du projet concerné, jusqu'à libérer assez de place pour
tes règles et le bloc compact d'environ 1520 caractères. Relance ensuite l'installation :

```bash
datacron protocol install --client windsurf
```

Si tu préfères garder tes règles globales où elles sont, laisse le protocole hors de Windsurf :
les outils continuent de fonctionner, et les autres clients reçoivent toujours le protocole.

## Pourquoi la CLI répond-elle "Unknown client X" alors que la documentation le mentionne ?

La documentation peut provenir d'une révision du dépôt plus récente que l'exécutable présent sur
ton `PATH`. Vérifie à la fois la version et l'exécutable lancé :

```bash
datacron --version
```

Sous Windows, `where datacron` ou `Get-Command datacron` identifie l'exécutable. Réinstalle ou
mets à niveau la release Datacron courante - avec le dernier `Datacron-Setup.exe` ou
`python -m pip install --upgrade datacron` - puis ouvre un nouveau terminal et redémarre le client
IA. Lancer un ancien binaire installé depuis un checkout source récent n'ajoute pas les nouveaux
identifiants clients présents dans le checkout.

## Mon index est-il à jour ?

Les écritures réalisées par Datacron réconcilient l'index de façon synchrone. Une réponse
d'écriture réussie avec `indexed: true` suffit comme preuve pour cette modification. Les lectures
adossées à l'index réparent aussi périodiquement les changements de fichiers externes ; il ne faut
donc pas interroger `get_health` après chaque opération.

Appelle `get_health` après des modifications hors Datacron, lorsque la confirmation d'indexation
manque ou lorsque les résultats de recherche paraissent incohérents. Il réalise un scan live
exact : examine `consistent_with_vault`, `stale_entries` et `hash_divergences`. Si l'index est
incohérent, arrête tous les writers, réalise une sauvegarde vérifiée de `.datacron` hors du vault,
puis lance :

```bash
datacron reindex --vault "CHEMIN_VAULT"
```

[`datacron export`](backup-and-transfer.md) produit une archive vérifiée de la mémoire, de `.datacron` et des dossiers d'écriture.

`reindex` est une maintenance hors ligne. Il valide et publie atomiquement un remplacement
complet, et échoue de manière fermée tant qu'un fichier SQLite `-wal`, `-shm` ou `-journal` se
trouve à côté de l'index.

## L'index de recherche est endommagé, que faire ?

Reconstruis-le. L'index est fabriqué à partir de tes notes, donc rien n'est perdu : tes notes ne
sont pas modifiées, et leur historique comme le journal des opérations ne sont pas stockés dans
l'index.

Ce que tu peux voir :

- le Companion dit `L'index de recherche est endommagé` ;
- `datacron status` affiche `unreadable` (`illisible` avec `DATACRON_LANG=fr`) sur la ligne
  `index`, et `datacron index` dit `The search index is damaged` (`L'index de recherche est
  endommagé`) ;
- `datacron doctor` signale `Search index could not be read` (`L'index de recherche n'a pas pu
  être lu`) ;
- ton assistant IA peut ne plus démarrer Datacron, ou sa recherche échouer.

Ce qu'il faut faire :

1. Ferme tes assistants IA.
2. Reconstruis, de l'une de ces deux façons :
   - dans le Companion, ouvre la page **Vaults & Index**, clique sur **Reconstruire tout l'index**
     et confirme ;
   - ou lance la commande ci-dessous (ajoute `--memory-vault "CHEMIN_MEMOIRE"` quand la mémoire a
     son propre vault).
3. Rouvre ton assistant IA.

```bash
datacron reindex --vault "CHEMIN_VAULT"
```

Le mode lecture seule refuse la reconstruction : désactive-le d'abord. Si la reconstruction nomme
un fichier qui finit par `-journal`, un programme a été arrêté pendant une écriture : lance une
fois `datacron index` avec les mêmes options, puis reconstruis de nouveau. Dans le Companion, le
message est `La reconstruction de l'index n'a pas été publiée` : assistants fermés, clique une fois
sur **Mettre l'index à jour**, puis reconstruis de nouveau.

Si l'index est encore signalé endommagé après cela et que la reconstruction est toujours refusée,
supprime le fichier `datacron.db-journal`, et lui seul, dans le dossier `.datacron/index` de ton
vault (du vault mémoire quand la mémoire a le sien), puis reconstruis.

## Pourquoi ma note n'est-elle pas gouvernée par l'organisation ?

Parce qu'aucune règle ne la réclame. `datacron reorganize` ne gouverne une note que si elle porte
un tag déclaré dans `organization.rules`. Une note sans tag gouverné n'est pas en faute : elle est
comptée dans `unmatched`, jamais signalée comme écart, et Datacron ne lui invente aucun placement.

Trois causes, à distinguer par les compteurs du rapport :

- **Elle ne porte aucun des tags déclarés.** Elle apparaît alors dans `unmatched`. C'est aussi le
  cas d'une note sans frontmatter du tout : elle est bien admise et comptée dans `scanned`, mais
  sans tag elle ne peut correspondre à aucune règle.
- **Elle est hors de la portée.** Seul le sous-arbre déclaré dans `organization.scope` est
  balayé ; le reste du vault n'est même pas ouvert, et la note n'apparaît dans aucun compteur.
- **Elle est exclue à l'admission.** Un dossier listé dans `excluded_folders`, un fichier listé
  dans `excluded_files` ou tout répertoire commençant par un point ne sont jamais parcourus.

Pour trancher entre le premier cas et les deux autres, compare `scanned` au nombre réel de
fichiers `.md` de la portée : si la note manque à `scanned`, elle est exclue ou hors portée, pas
simplement non appariée.

Un cas surprend souvent : un `#tag` écrit dans le corps de la note compte autant qu'un tag de
frontmatter. Il peut donc faire gagner une autre règle que celle attendue, et changer le dossier
attendu. Voir [Organisation du vault](organization.md).

## Que supprime et que préserve `datacron setup --reset` ?

Reset supprime exactement deux cibles autorisées sous le vault sélectionné :
`.datacron/VAULT.yaml` et le dossier `.datacron/index/` complet. Le setup recrée ensuite la
configuration et l'index selon les options courantes. Le `VAULT.yaml` précédent, sauf s'il est
vide, est d'abord copié à côté de lui-même sous le nom `VAULT.yaml.datacron-backup` (les copies
suivantes portent une date) ; s'il ne peut pas être copié, rien n'est supprimé. Les gardes contre les symlinks et reparse
points empêchent reset de suivre une cible redirigée.

Reset préserve les notes Markdown, les identités stables des notes, l'historique, les journaux
d'opérations, les données d'audit, les logs et le reste du sidecar `.datacron`. Il ne retire ni
les entrées des clients MCP, ni les blocs du protocole mémoire, ni l'application installée, ni un
réglage d'écriture utilisateur. Utilise `unregister` ou `protocol uninstall` pour ces sujets
distincts.

## Quels switches sont disponibles pour une installation Windows silencieuse ?

`/VAULT` est obligatoire en mode silencieux. Les autres switches Datacron sont opt-in :

```bat
Datacron-Setup.exe /VERYSILENT /SUPPRESSMSGBOXES /VAULT="C:\Users\me\Notes" /INDEX /ENABLEWRITE
```

- `/VAULT="CHEMIN"` : sélectionne le vault ; obligatoire pour une installation silencieuse.
- `/MEMORYVAULT="CHEMIN"` : racine optionnelle du Vault Mémoire dédié en mode Dual-Vault.
- `/SINGLEVAULT` : ramène une installation Dual-Vault à un vault unique (incompatible avec `/MEMORYVAULT=`).
- `/RUNBOOKVAULT="CHEMIN"` : dossier optionnel des runbooks dans le vault.
- `/INDEX` : construit l'index pendant l'installation. Sans lui, le setup silencieux n'indexe pas.
- `/RESETCONFIG` : supprime la configuration et l'index généré du vault avant le setup.
- `/PRESET=enterprise-readonly` ou `/PRESET=team-runbook` : applique le preset de déploiement correspondant.
- `/ENABLEWRITE` : active les outils d'écriture avec l'allowlist `_memory`, `_drafts` et
  `_journal`.
- `/DISABLEWRITE` : retire la liste d'autorisation d'écriture de chaque entrée cliente.
- `/MACHINEWIDEWRITE` : persiste aussi cette allowlist dans l'environnement utilisateur ; ignoré
  sans `/ENABLEWRITE` ni `/PRESET=team-runbook` (et incompatible avec `/PRESET=enterprise-readonly`).

Sans `/RESETCONFIG`, la configuration existante est conservée. Sans `/ENABLEWRITE`, `/DISABLEWRITE`
ni `/PRESET=...`, l'installeur ne passe aucun flag d'écriture au setup et laisse inchangé un
environnement utilisateur d'écriture existant, à une exception près : quand `/VAULT=` désigne un
autre dossier que celui enregistré, la valeur que cet installeur avait créée est supprimée après une
configuration réussie.

Un script qui passe `/VAULT=` doit aussi passer `/MEMORYVAULT=` (et `/RUNBOOKVAULT=`) quand il les
utilise : voir [Installation silencieuse](installation-windows.md#5-installation-silencieuse-déploiement).

## Que supprime le désinstalleur Windows et que laisse-t-il en place ?

Avant de désinstaller, ferme tes assistants IA et le panneau de contrôle de Datacron, et supprime la
ligne Datacron que tu as collée dans les préférences de Claude, le cas échéant. Le désinstalleur ne
peut pas atteindre cette ligne.

Le désinstalleur tente de retirer les entrées MCP de Datacron des configurations utilisateur et
de la configuration projet sous le vault mémorisé par l'installeur. Il retire les blocs du
protocole mémoire Datacron au scope utilisateur, le dossier de l'application et les raccourcis,
l'entrée Datacron du `PATH` utilisateur et l'état de l'installeur dans le registre. Les autres
serveurs MCP des fichiers de configuration partagés sont préservés. Il retire aussi la tâche de
sauvegarde quotidienne créée par `datacron backup schedule`.

Les archives de sauvegarde et le fichier de réglages de sauvegarde ne sont jamais supprimés.

Il ne supprime jamais le vault, les notes Markdown ni le sidecar `.datacron`, y compris la
configuration, l'index, les identités, l'historique, le journal d'opérations, les données d'audit
et les logs. Il retire `DATACRON_WRITE_PATHS` de l'environnement utilisateur uniquement si cet
installeur l'a créée (`/MACHINEWIDEWRITE` ou la seconde case d'écriture) et que personne ne l'a
modifiée depuis ; une valeur préexistante ou modifiée manuellement reste inchangée. Les blocs de
protocole projet installés manuellement et les enregistrements projet d'autres vaults
peuvent rester ; retire-les avec `datacron protocol uninstall` ou `datacron unregister` avant de
désinstaller l'exécutable.

Ferme d'abord tes assistants : les fichiers qu'un Datacron en cours utilise ne peuvent pas être
supprimés, une partie d'un dossier `_internal-<version>` peut donc rester dans le dossier
d'installation. Supprime-la après un redémarrage.

## Comment retrouver mes notes depuis une copie ?

Branche la clé ou le disque, ou télécharge la copie sur l'ordinateur. Ouvre Datacron Companion, et
sur la page **Accueil** appuie sur **Retrouver mes notes depuis une copie**. Pour une copie
verrouillée, tape d'abord ses 8 mots et appuie sur **Ouvrir avec les 8 mots**. Appuie ensuite sur
**Remettre mes notes en place**, puis **Utiliser ces notes**. Rien de ce qui est utilisé ne change
avant ce dernier bouton. Les étapes, ce
qui n'est pas remis, et quoi faire si l'ordinateur s'est arrêté en route sont dans
[Retrouver tes notes depuis une copie](backup-and-transfer.md#retrouver-tes-notes-depuis-une-copie).

## Ai-je besoin de ripgrep ?

Non, mais c'est recommandé. `search_regex` utilise ripgrep quand le serveur le trouve. Sans
ripgrep, il se rabat sur un balayage intégré, qui :

- est plus lent et ne parcourt que les notes indexées : une note modifiée hors de Datacron est
  vue une fois que l'index l'a rattrapée ;
- utilise la syntaxe des expressions régulières de Python au lieu de celle de ripgrep, si bien
  que quelques motifs se comportent différemment ;
- refuse les motifs de plus de 512 caractères et s'arrête quand son budget de temps
  (`DATACRON_REGEX_FALLBACK_TIMEOUT_SECONDS`) est épuisé, ce qu'une requête sans aucune
  correspondance peut atteindre sur un vault volumineux.

L'installeur Windows inclut ripgrep : les étapes ci-dessous ne servent donc qu'avec une
installation PyPI (ou si la copie de l'installeur a été retirée). `datacron status` indique le
backend utilisé sur sa ligne `regex:`
(`recherche:` avec `DATACRON_LANG=fr`). Pour ajouter ripgrep :

1. Installe-le : `winget install BurntSushi.ripgrep.MSVC` sous Windows, `apt install ripgrep`
   ou `brew install ripgrep` ailleurs.
2. Redémarre ton client IA : un client déjà lancé garde son ancien `PATH`.
3. Vérifie ce que voit le serveur : `datacron status` vérifie le `PATH` du terminal où il
   s'exécute, tandis que le serveur lancé par ton client donne sa propre vue dans
   `capabilities.regex_search_ripgrep` de `session_context`. S'il vaut toujours `false` après
   le redémarrage, définis `DATACRON_RIPGREP_PATH` avec le chemin absolu de `rg` (sous Windows,
   `(Get-Command rg).Source` l'affiche) dans l'environnement du serveur.

## Comment mettre à jour Datacron ?

1. Ferme tes assistants IA et le panneau de contrôle de Datacron.
2. Relance le dernier `Datacron-Setup.exe` et choisis **Garder** quand il trouve ta
   configuration existante, ou lance `python -m pip install --upgrade datacron` pour une
   installation PyPI.
3. Redémarre tes clients IA pour qu'ils chargent la nouvelle version.
4. Lance `datacron doctor` pour confirmer que tout est toujours branché.

## Que se passe-t-il si mon antivirus bloque un fichier pendant une sauvegarde ?

Un fichier que Datacron ne peut pas lire, parce qu'un antivirus le bloque par exemple, est nommé
dans la sortie et dans `manifest.json` : l'archive est écrite mais marquée incomplète (code de
sortie `3`). S'il s'agit d'un fichier dont aucune archive ne peut se passer (configuration,
identités ou journal), l'exécution échoue. Un fichier que l'antivirus a supprimé n'est plus dans
les sauvegardes suivantes : reprends-le dans une archive antérieure qui le contient, tant que cette
archive est conservée. Datacron ne modifie jamais l'antivirus ni ses réglages. Voir
[Sauvegarde, export et import](backup-and-transfer.md#quand-une-archive-est-incomplète).

## Où sont les logs et comment diagnostiquer un problème ?

Le setup crée `<vault>/.datacron/logs/`, `datacron status --vault "CHEMIN_VAULT"` affiche le
vault, le nombre de notes, l'état de l'index, la base d'index et le chemin attendu du log quotidien
dans le sidecar, et `datacron doctor --vault "CHEMIN_VAULT"` (ou `--support-bundle support-bundle.json`,
fonctionnel même si `policy.yaml` est invalide et nettoyant chemins et secrets) contrôle politique
système, index et clients en lecture seule. Commence le diagnostic par ces commandes sur le vault
voulu. Doctor s'exécute dans ton terminal, mais le serveur tourne avec l'environnement que
`datacron setup` a écrit dans chaque entrée de client. Pour le contrôle de la frontière
d'écriture, doctor lit donc dans les entrées de client enregistrées pour le vault la variable,
parmi `DATACRON_MEMORY_ROOT` et `DATACRON_RUNBOOK_VAULT`, qui manque à ton terminal :
`--memory-vault`, `--runbook-vault` et l'environnement du terminal l'emportent toujours, et une
entrée qui les contredit n'est pas utilisée. Quand des entrées divergent entre elles, chaque paire
distincte est vérifiée et les clients en échec sont nommés. Les chemins relatifs d'une entrée sont
ignorés, car le serveur les résout depuis un dossier que doctor ne peut pas connaître. Le vault
mémoire reçoit le même traitement pour tous les contrôles, y compris la configuration du vault,
l'index de recherche et l'analyse de santé (dont le sidecar vit sous lui) : quand ton terminal n'en
définit aucun, que toutes les entrées nomment le même vault mémoire existant et que le vault n'a pas
de `.datacron/VAULT.yaml` propre, doctor l'utilise et une ligne `memory_root` nomme les clients.
Quand les entrées divergent, que l'une ne nomme aucun vault mémoire, que le dossier manque ou chevauche
le vault, ou que le vault a sa propre configuration, la ligne `memory_root` avertit et nomme les
clients, et doctor garde les valeurs de ton terminal : passe `--memory-vault` ou relance
`datacron setup`. Quand une entrée définit sa propre `DATACRON_EXTRA_READ_VAULTS` (setup ne
l'écrit jamais, mais conserve une valeur écrite à la main), doctor valide les chemins de runbook de
ce client avec les montages de l'entrée, comme le fait le serveur qu'il lance ; une valeur vide signifie aucun montage, et une entrée dont la
valeur est illisible ou contient un chemin relatif est ignorée. Limite connue : quand ce terminal
définit lui-même `DATACRON_RUNBOOK_VAULT`, les entrées ne sont utilisées que si elles concordent
avec lui.

L'emplacement des fichiers de log d'exécution est contrôlé par `DATACRON_LOG_DIR` ; son défaut actuel est
`~/.datacron/logs`. Si le dossier de logs du sidecar est vide, vérifie cette variable
d'environnement et le dossier par défaut. Définis `DATACRON_LOG_DIR` sur
`<vault>/.datacron/logs` dans l'environnement du serveur si tu veux colocaliser les logs et le
vault. Les fichiers quotidiens se nomment `datacron_YYYYMMDD.log`. Le journal change
de fichier à minuit local et reprend le fichier du jour après redémarrage. Les
fichiers de plus de 14 jours sont supprimés au démarrage et au changement de date.
Les warnings sont aussi envoyés
sur stderr. Pour signaler un échec, joins la sortie de `datacron status`, la version de Datacron,
le nom et le scope du client, ainsi que les lignes de log pertinentes après suppression des
secrets.
