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
| les dossiers d'écriture et le dossier des runbooks du vault documents | tout autre fichier du vault documents |

La dernière ligne compte. Les documents rangés dans le vault hors des dossiers d'écriture et de
runbooks ne sont **pas** dans l'archive. La commande dit combien de fichiers Markdown elle a
laissés de côté : sauvegardez-les avec votre outil habituel.

Les archives ne sont **pas chiffrées**. Elles contiennent vos notes et, par défaut, leurs versions
précédentes, qui peuvent porter des secrets que vous avez retirés depuis.

## Changer d'ordinateur

Sur l'ancien ordinateur :

```powershell
datacron export D:\datacron-move.zip --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

Sans vault mémoire séparé, omettez `--memory-vault`. `--no-history` laisse de côté les versions
précédentes : après l'import, un retour vers l'une d'elles signale un historique absent.

Sur le nouvel ordinateur, dans des dossiers vides ou inexistants :

```powershell
datacron import D:\datacron-move.zip --vault C:\Notes\docs --memory-vault C:\Notes\memory --dry-run
datacron import D:\datacron-move.zip --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

L'import contrôle d'abord toute l'archive, n'écrase jamais rien, reconstruit l'index et affiche la
commande `datacron setup` qui enregistre vos clients. Il ne configure aucun client sans `--client`.

## Sauvegardes régulières

### 1. Choisir où elles vont

```powershell
datacron backup configure --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

La destination est toujours votre choix. Dans un terminal, la commande propose les dossiers
trouvés (OneDrive d'entreprise, OneDrive personnel, autres disques fixes) et accepte tout chemin
saisi. Il peut aussi être donné directement :

```powershell
datacron backup configure --destination E:\Backups --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

Tout dossier convient : local, autre disque, partage réseau comme `\\serveur\partage\sauvegardes`,
ou dossier synchronisé. `--destination onedrive` est un raccourci qui ne fonctionne que si un seul
compte OneDrive est présent. Un dossier situé dans un vault est refusé, et un dossier sur le même
disque que le vault est accepté avec un avertissement.

### 2. Dossiers synchronisés (OneDrive d'entreprise ou personnel)

Les archives ne sont pas chiffrées, et les personnes qui administrent le compte qui détient le
dossier peuvent les lire. `configure` le dit une fois et demande une confirmation, ou accepte
`--acknowledge-cleartext`. La commande affiche aussi le nombre de secrets possibles que le scan
trouve dans vos notes actuelles.

Dans un dossier synchronisé, Datacron écrit par défaut :

- dans ce dossier, une archive **allégée**, sans les versions précédentes des notes ;
- sur cet ordinateur seulement, une archive **complète**, dans le dossier `backups` voisin de
  `backup.json`.

Avec `--with-history`, l'archive complète va dans le dossier synchronisé. Datacron écrit dans le
dossier mais ne peut pas confirmer l'envoi : vérifiez votre client de synchronisation.

### 3. Les lancer

```powershell
datacron backup run
datacron backup schedule --at 12:30
```

`schedule` enregistre pour votre utilisateur une tâche Windows qui lance chaque jour
`datacron backup run --if-due`. Elle se rattrape après une mise en veille et tourne aussi sur
batterie. Sous Linux et macOS, la commande affiche la ligne cron ou l'entrée launchd à installer
et ne modifie rien. `--remove` supprime la tâche Windows.

Si votre poste est administré et que la tâche ne peut pas être enregistrée, vos réglages sont
conservés et la commande à lancer autrement est affichée. Une politique d'entreprise qui restreint
`allowed_write_roots` refuse une destination située ailleurs : un administrateur doit l'ajouter.

`--if-due` ne fait rien tant que 24 heures (`--interval-hours`) ne sont pas écoulées depuis la
dernière sauvegarde réussie.

### 4. Les contrôler

```powershell
datacron backup list
datacron backup verify datacron-1a2b3c4d-20261221T123000Z-5e6f7a8b-full.zip
```

`list` n'ouvre jamais les archives, donc les fichiers disponibles uniquement dans le cloud ne sont
pas téléchargés. `verify` en ouvre une. Testez une restauration de temps en temps : importez une
archive dans un dossier temporaire.

## Combien sont conservées

| Dossier | Conservées |
|---|---|
| destination | les 7 derniers jours qui ont une archive, et 4 semaines |
| archives complètes sur cet ordinateur | 3 |

Seules les archives écrites et enregistrées par cet ordinateur sont supprimées, et uniquement tant
que le fichier a le nom et la taille enregistrés. La plus récente vérifiée n'est jamais supprimée.
Une archive prise pendant qu'une écriture était en attente ou bloquée n'est jamais supprimée. Après
un changement de destination, les archives de l'ancien dossier y restent.

## Fichier des réglages

`backup.json` se trouve à côté du profil Companion : `%LOCALAPPDATA%\Datacron\` sous Windows,
`~/.config/datacron/` ailleurs. `DATACRON_BACKUP_CONFIG` désigne un autre fichier. Une tâche
planifiée n'hérite pas des variables définies dans votre terminal.

## Restaurer après une perte

1. Arrêtez vos clients MCP.
2. Importez l'archive dans de nouveaux dossiers vides.
3. Lancez la commande `datacron setup` affichée pour pointer les clients vers eux.
