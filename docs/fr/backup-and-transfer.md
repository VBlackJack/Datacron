# Sauvegarde, export et import

**Français** | [English](../en/backup-and-transfer.md)

Datacron écrit un seul type d'archive, qui sert aux sauvegardes régulières et au changement
d'ordinateur. C'est un fichier ZIP ordinaire, lisible sans Datacron, avec un `manifest.json` qui
liste chaque fichier, sa taille et son SHA-256.

## Ce que contient une archive

| Inclus | Non inclus |
|---|---|
| `_memory`, `_runbooks` | l'index de recherche (reconstruit à l'import) |
| `.datacron` : configuration, identités des notes, journal des opérations, versions stockées | verrous, journaux, fichiers temporaires, état du scrubber |
| les dossiers d'écriture et le dossier des runbooks du vault documents | les autres fichiers du vault documents, sauf si tu les demandes avec `export --include-docs` |
| | les dossiers vides : ils ne sont pas restaurés |

La troisième ligne compte. Les documents rangés dans le vault hors des dossiers d'écriture et de
runbooks ne sont **pas** dans une sauvegarde régulière. La commande dit combien de fichiers
Markdown elle a laissés de côté : sauvegarde-les avec ton outil habituel, ou exporte-les avec
`--include-docs` (les dossiers de gestion de versions `.git` restent dehors).

Les archives ne sont **pas chiffrées**. Elles contiennent tes notes et, par défaut, leurs versions
précédentes, qui peuvent porter des secrets que tu as retirés depuis.

L'export et la sauvegarde sont refusés en mode lecture seule : une copie cohérente a besoin du
verrou d'écriture placé dans `.datacron`.

## Quand une archive est incomplète

Datacron ne cache jamais qu'il manque quelque chose. Un fichier illisible, un lien, un nom que
Windows ne peut pas porter, une version stockée ou un journal endommagé, ou un dossier attendu
absent ou vide n'arrête pas l'archive : elle est publiée, marquée **incomplète**, avec chaque
chemin et sa raison dans `manifest.json` et à l'écran, et la commande sort avec le code `3`.

Deux autres cas sont des problèmes : une écriture encore en attente qui touche une note que
l'archive ne couvre pas, et des notes qu'une migration de la mémoire a laissées dans un dossier
`.datacron/migration-tombstone-*`. Pour celles-ci,
compare le dossier avec ton vault mémoire et déplaces-y les notes qui lui manquent, ou déplace-les
toutes dans un dossier hors du vault, puis relance la sauvegarde.

| Code de sortie | Sens |
|---|---|
| `0` | terminé |
| `1` | échec : aucune nouvelle archive sur laquelle compter. Aussi : un import a restauré le vault mais le client demandé avec `--client` n'a pas pu être configuré |
| `2` | la commande n'a pas été comprise : option fausse ou manquante, ou vault inexistant |
| `3` | une archive a été écrite ou restaurée, et il lui manque quelque chose. Aussi : `backup run` a sauvegardé un vault mémoire que son vault de documentation n'utilise plus |
| `4` | rien n'a été fait : une autre sauvegarde ou un export de ce vault était en cours |

Un dossier de vault absent, un disque débranché par exemple, fait échouer la sauvegarde. De même
pour un fichier de configuration, d'identités ou de journal illisible.

Un dossier attendu est un dossier d'écriture ou de runbooks que tu as configuré, ou dont la
dernière sauvegarde complète contenait des fichiers. C'est un problème quand il est absent.

`_memory` et `_runbooks`, dans le vault mémoire, sont réservés : une fois qu'ils ont contenu des
fichiers, en trouver un vide rend l'archive incomplète. Un client de synchronisation ou un
assistant peut les vider par erreur. Restaure leurs fichiers depuis la dernière archive complète.

Tu peux vider n'importe quel autre de ces dossiers : l'archive est complète. Tant que le dossier ne
contient pas de nouveau des fichiers et fait partie de ta configuration, le passage, `--json`,
`backup verify`, `backup list`, `datacron doctor` et le Companion disent depuis quelle archive il
est vide et combien de fichiers il contenait : c'est l'archive à ouvrir si tu veux les récupérer.

Un autre cas est un problème : un volume était monté sur le dossier lors de la dernière sauvegarde
complète, et le dossier est maintenant vide et n'est plus un point de montage. Remonte le volume.
Un vault mémoire absent ou vide arrête le passage.

`backup configure` relancé conserve ce qu'il sait de ces dossiers. Pour ne plus attendre un dossier
d'écriture ou de runbooks, retire-le de tes réglages et relance `backup configure` : il nomme les
dossiers qu'il n'attend plus.

## Changer d'ordinateur

Sur l'ancien ordinateur :

1. Arrête tes clients IA, pour que rien ne change après la copie.
2. Exporte vers une clé USB ou un partage :

```powershell
datacron export D:\datacron-move.zip --vault C:\Notes\docs --memory-vault C:\Notes\memory --include-docs
```

Sans vault mémoire séparé, retire `--memory-vault`. `--no-history` laisse de côté les versions
précédentes : après l'import, un retour vers l'une d'elles signale un historique absent.

Sur le nouvel ordinateur :

3. Installe Datacron. Dans l'installeur Windows, donne-lui un dossier vide temporaire comme vault
   et laisse décochée la case qui autorise tes assistants IA à écrire des notes.
4. Contrôle l'archive, puis importe-la dans de nouveaux dossiers vides ou inexistants :

```powershell
datacron import D:\datacron-move.zip --vault C:\Notes\docs --memory-vault C:\Notes\memory --dry-run
datacron import D:\datacron-move.zip --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

5. Fais pointer tes clients sur les dossiers restaurés.
   - **Installé avec l'installeur Windows :** relance l'installeur et choisis les dossiers
     restaurés (un dossier de runbooks personnalisé va dans le troisième champ), garde la
     configuration actuelle (choix recommandé) et coche l'autorisation d'écriture.
   - **Installé sans l'installeur :** lance la commande `datacron setup` affichée par l'import.
     Ne l'utilise pas sur une installation faite par l'installeur : elle ne met pas à jour le vault
     que l'installeur mémorise, et la mise à jour suivante ferait repointer tes clients vers le
     dossier temporaire.
6. Si l'import a listé d'autres dossiers d'écriture, ajoute-les à `DATACRON_WRITE_PATHS` dans
   l'entrée du client.
7. Ouvre ton client IA et demande-lui de chercher une note que tu connais.
8. Le dossier temporaire de l'étape 3 ne sert plus.
9. Configure de nouveau les sauvegardes : leurs réglages ne voyagent pas.

```powershell
datacron backup configure --vault C:\Notes\docs --memory-vault C:\Notes\memory
datacron backup run
datacron backup schedule
```

Sur l'ancien ordinateur :

10. Arrête sa sauvegarde planifiée :

```powershell
datacron backup schedule --remove
```

L'import contrôle d'abord toute l'archive et n'écrase jamais rien. Il refuse une cible située
dans un vault en service. Certains disques confondent en un seul nom deux noms qui ne diffèrent que par la casse ou
par la façon de coder un accent. Le second fichier reçoit alors un suffixe comme ` (2)` et il est
listé avec son nom d'origine, et deux dossiers de ce genre n'en font plus qu'un, ce que l'import
signale en nommant les deux. Les liens vers un fichier renommé ne sont pas réécrits. Aucun client n'est configuré
sans `--client`.

## Sauvegardes régulières

### 1. Choisir où elles vont

```powershell
datacron backup configure --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

La destination est toujours ton choix. Dans un terminal, la commande propose les dossiers trouvés
(OneDrive d'entreprise, OneDrive personnel, autres disques fixes) et accepte tout chemin saisi. Il
peut aussi être donné directement :

```powershell
datacron backup configure --destination E:\Backups --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

Tout dossier convient : local, autre disque, partage réseau comme `\\serveur\partage\sauvegardes`,
ou dossier synchronisé. `--destination onedrive` est un raccourci qui ne fonctionne que si un seul
compte OneDrive est présent. Un dossier situé dans un vault est refusé, et un dossier sur le même
disque que le vault est accepté avec un avertissement.

Seul `configure` crée la destination. Il y écrit un petit fichier,
`.datacron-backup-destination`, et une sauvegarde refuse un dossier qui ne l'a pas : un disque non
monté ou une lettre de lecteur réutilisée ne reçoit jamais une sauvegarde par erreur. Pour
utiliser un dossier qui a perdu ce fichier, relance `configure`.

### 2. Dossiers synchronisés

Datacron ne reconnaît que les dossiers **OneDrive**. Pour tout autre dossier synchronisé (autre
client cloud, dossier redirigé), `configure` indique qu'il le traite comme un dossier ordinaire :
ajoute `--synced`.

Les archives ne sont pas chiffrées, et les personnes qui administrent le compte qui détient le
dossier peuvent les lire. `configure` le dit une fois et demande une confirmation, ou accepte
`--acknowledge-cleartext`. La commande affiche aussi le nombre de secrets possibles que le scan
trouve dans tes notes actuelles.

Dans un dossier synchronisé, Datacron écrit par défaut :

- dans ce dossier, une archive **allégée**, sans les versions précédentes des notes ;
- sur cet ordinateur seulement, une archive **complète**, dans le dossier `backups` voisin de
  `backup.json`.

Avec `--with-history`, l'archive complète va dans le dossier synchronisé : aucune copie locale
n'est alors gardée. Quand il y a une copie locale, elle est écrite en premier : elle existe même
quand la destination est indisponible. Datacron écrit dans le
dossier mais ne peut pas confirmer l'envoi : vérifie ton client de synchronisation.

Relancer `configure` sur le même dossier garde `--synced`, `--with-history` et l'intervalle tant
que tu ne donnes pas d'option, et dit ce qui a été repris. `--not-synced` et `--without-history`
les annulent.

Un ancien vault mémoire n'est tenu pour abandonné que sur une preuve positive : les réglages ou
une entrée de client de ce vault de documentation nomment un autre vault mémoire, aucun ne nomme
l'ancien, et tous sont lisibles. Tant que le vault mémoire utilisé n'a pas sa propre sauvegarde,
`datacron doctor`, le Companion et `session_context` disent que la sauvegarde régulière enregistre
encore l'ancien vault mémoire, et `setup` et `migrate-memory` affichent la commande.

`configure` ne remplace une ancienne sauvegarde qu'après une vraie migration : l'ancienne
enregistrait un vault unique, la nouvelle un vault de documentation et un vault mémoire séparé.
Elle reprend alors sa destination et ses options, sauf si tu en donnes d'autres, et dit que les
archives déjà écrites sont conservées et ne sont plus purgées. Dans tous les autres cas, les deux
sauvegardes sont conservées, les deux tournent, et la commande qui retire l'autre est affichée.

`datacron backup configure --remove` retire exactement la sauvegarde que les options nomment, ou
rien : `--vault <dossier> --memory-vault <dossier>`, ou `--vault <dossier>` seul pour un vault
unique. Ses archives sont conservées.

### 3. Les lancer

```powershell
datacron backup run
datacron backup schedule --at 12:30
```

`schedule` enregistre pour ton utilisateur une tâche Windows qui lance chaque jour
`datacron backup run --if-due`. Elle se rattrape après une mise en veille et tourne aussi sur
batterie. Avec le `datacron.exe` installé, une fenêtre de console peut apparaître pendant
l'exécution : ne la ferme pas. Sous Linux et macOS, la commande affiche la ligne cron ou l'entrée
launchd à installer et ne modifie rien. `--remove` supprime la tâche Windows.

Si ton poste est administré et que la tâche ne peut pas être enregistrée, tes réglages sont
conservés et la commande à lancer autrement est affichée. Une politique d'entreprise qui restreint
`allowed_write_roots` refuse une destination située ailleurs : un administrateur doit l'ajouter.
Si elle n'exclut que la copie locale, celle-ci est omise et c'est signalé.

Avec l'intervalle par défaut, `--if-due` lance une sauvegarde par jour calendaire. Avec un autre
`--interval-hours`, il attend ce nombre d'heures depuis le dernier succès.

### 4. Les contrôler

```powershell
datacron backup list
datacron backup verify datacron-1a2b3c4d-20261221T123000Z-5e6f7a8b-full.zip
```

`list` montre, par vault, la dernière sauvegarde complète, le dernier succès, la dernière erreur,
et **EN RETARD** quand aucune sauvegarde complète n'a eu lieu depuis deux intervalles. Il lit
seulement la table des matières de chaque archive, pour signaler celle qui ne s'ouvre pas, et laisse
de côté les fichiers disponibles uniquement dans le cloud : rien n'est téléchargé. `verify NOM` en ouvre une et montre ce qui manque à une archive incomplète. Teste une restauration de temps en temps : importe une archive
dans un dossier temporaire.

**Une sauvegarde planifiée qui échoue n'affiche rien à l'écran.** Consulte `datacron backup list`
(et `datacron doctor`) de temps en temps.

## Combien sont conservées

| Dossier | Archives complètes conservées |
|---|---|
| destination | les 7 derniers jours qui en ont une, et 5 semaines (environ quatre semaines en arrière) |
| copies locales sur cet ordinateur | 3 |

Les archives incomplètes, et celles prises pendant qu'une écriture était en attente, sont comptées
à part : les 3 plus récentes sont gardées et elles ne chassent jamais une archive complète. "Plus
récente" suit l'ordre d'écriture, une horloge fausse ne les fait donc pas supprimer. Seules les
archives écrites et enregistrées par cet ordinateur sont supprimées, et uniquement tant que le
fichier a le nom et la taille enregistrés. La plus récente complète n'est jamais supprimée. Après
un changement de destination, les archives de l'ancien dossier y restent.

## Fichier des réglages

`backup.json` se trouve à côté du profil Companion : `%LOCALAPPDATA%\Datacron\` sous Windows,
`~/.config/datacron/` ailleurs. `DATACRON_BACKUP_CONFIG` désigne un autre fichier. Une tâche
planifiée n'hérite pas des variables définies dans ton terminal.

## Restaurer après une perte

1. Arrête tes clients IA.
2. Importe l'archive complète la plus récente dans de nouveaux dossiers vides.
3. Fais pointer les clients sur eux, comme à l'étape 5 du changement d'ordinateur.
