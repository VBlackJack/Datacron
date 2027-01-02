# Sauvegarde, export et import

**Français** | [English](../en/backup-and-transfer.md)

Datacron écrit un seul type d'archive, qui sert aux sauvegardes régulières et au changement
d'ordinateur. C'est un fichier ZIP ordinaire, lisible sans Datacron, avec un `manifest.json` qui
liste chaque fichier, sa taille et son SHA-256. La seule archive qui ne se lit pas librement est la
[copie verrouillée](#une-copie-verrouillée-pour-internet-ou-une-clé) : la même archive, derrière
8 mots.

## Tout emporter maintenant : la copie d'urgence

Pour quand il faut partir, changer d'ordinateur, ou remettre tes notes à quelqu'un d'autre. Il te
faut une clé ou un disque USB, et le panneau de contrôle (**Datacron Companion**).

1. Branche la clé ou le disque.
2. Sur la page **Accueil**, dans **Copie d'urgence**, appuie sur
   **Tout copier sur une clé ou un disque USB**.
3. Vérifie le disque sous **Où copier**. S'il n'y en a qu'un que tu peux débrancher, il est déjà
   choisi. Puis appuie sur **Lancer la copie**.
4. Laisse le disque branché et Datacron ouvert jusqu'à ce que la page dise que la copie est
   terminée. Ne ferme pas le capot de l'ordinateur.
5. Éjecte le disque.

**Toute personne qui a ce disque peut tout lire : tes notes ne sont pas verrouillées.** Si le
disque demande un mot de passe quand tu le branches (BitLocker), il le demandera aussi sur l'autre
ordinateur : garde ce mot de passe, ou sa clé de récupération, ailleurs que sur cet ordinateur.

Ce qui est copié : tes notes et ce que tes assistants retiennent, avec leurs versions précédentes,
leurs dépôts git et les autres fichiers de ces dossiers. Pas le reste de l'ordinateur, ni les
dossiers que Datacron ne fait que lire.

La copie va dans un nouveau dossier du disque. Rien de ce qui y est déjà n'est modifié, et tes
sauvegardes régulières gardent leurs réglages. À côté de la copie, `LISEZ-MOI - READ ME.txt`
explique comment lire les notes tout de suite en ouvrant le ZIP, sans rien installer.

La page le dit en premier quand la copie n'est pas complète, et nomme ce qui manque. Quand Datacron
ne peut pas faire son archive habituelle (un fichier de réglages abîmé, par exemple), il écrit un
simple ZIP de tous les fichiers qu'il arrive à lire.

Un fichier dont l'archive habituelle ne peut pas prendre le nom (un nom très long, ou contenant `?`
ou `:`) n'est pas laissé de côté : il va dans `Datacron-files.zip`, à côté de la copie, sous un nom
que tous les ordinateurs savent écrire. Quand le disque n'a pas la place, ou si tu choisis de
laisser ces fichiers de côté, la page et le texte sur le disque les nomment comme non copiés.

Sous macOS et Linux, un disque n'est choisi pour toi que si le système dit qu'il est amovible ;
quand le système ne dit rien, un disque monté sous `/media` ou `/run/media` compte aussi. Les
autres indiquent qu'ils sont peut-être à l'intérieur de cet ordinateur. La copie est relue après
l'écriture, mais pas sur le disque lui-même.

Une copie d'urgence complète compte aussi pour le
[rappel de sauvegarde](#5-les-voir-dans-le-companion), quand tu y as choisi un délai. Un simple ZIP,
une copie incomplète ou une copie faite avec une version antérieure ne comptent pas. Le rappel se
fie à ce que Datacron a noté à la fin de la copie : il ne vérifie pas que la copie existe encore.

Pour retrouver les notes dans Datacron, suis la section suivante.

## Une copie verrouillée, pour internet ou une clé

Pour quand tu veux mettre tes notes ailleurs, sur internet (OneDrive, Google Drive, Proton
Drive...) ou sur une clé USB, sans que la personne qui les trouve puisse les lire. C'est un seul
fichier, ouvert par 8 mots. Il te faut le panneau de contrôle (**Datacron Companion**).

1. Sur la page **Accueil**, dans **Copie verrouillée**, appuie sur
   **Faire une copie verrouillée**.
2. Choisis où la poser, puis appuie sur **Continuer**. Le panneau propose le dernier endroit
   utilisé, tes comptes OneDrive (sous Windows), tes autres disques (clé, disque USB, second disque de
   l'ordinateur) et le dossier Téléchargements de cet ordinateur (pour envoyer ensuite le fichier
   avec ton navigateur). **Autre dossier** prend un chemin que tu tapes : sur Mac ou Linux, c'est le
   moyen d'atteindre ton dossier OneDrive.
3. La première fois, appuie sur **Créer 8 nouveaux mots**. Appuie sur **Imprimer la feuille**, ou
   recopie à la main les 8 mots et le numéro de feuille à 4 chiffres. Puis appuie sur
   **J'ai gardé mes mots**.
4. Tape ou colle les 8 mots, puis appuie sur **Faire la copie**.
5. Laisse Datacron ouvert jusqu'à ce que la page dise que la copie est faite. Ne ferme pas le capot
   de l'ordinateur, et laisse la clé ou le disque branché.
6. Si le fichier part sur internet, attends qu'il soit entièrement envoyé. Si tu l'as fait dans
   Téléchargements, envoie-le toi-même, avec le texte qui est à côté.

**Si tu perds les mots, personne ne peut ouvrir la copie, pas même Datacron.** Il ne les garde pas :
tu les tapes ou les colles à chaque copie.

- Ne prends pas les mots en photo, ne les écris pas dans tes notes, et ne les range pas dans le même
  compte que la copie. Un gestionnaire de mots de passe convient. Range la feuille loin de
  l'ordinateur.
- Reprends les mêmes mots la fois suivante. Si tu en crées de nouveaux, garde les deux feuilles :
  chaque copie ne s'ouvre qu'avec les mots qui l'ont faite, et le nom du fichier finit par le numéro
  de leur feuille.
- **Avec les mots et une copie, n'importe qui peut tout lire.**

**Ce qu'elle contient :** la même chose que la [copie d'urgence](#tout-emporter-maintenant--la-copie-durgence) :
tes notes, ce que tes assistants retiennent, leurs versions précédentes et les autres fichiers de
ces dossiers. Pas les dossiers que Datacron ne fait que lire : la page
les nomme, avant la copie et à la fin. Trois différences :

- un fichier dont le nom est trop long, ou contient `?` ou `:`, n'est **pas** dans la copie, ni
  posé à côté : la page le nomme comme manquant, comme un fichier qui n'a pas pu être lu ;
- l'installeur de Datacron n'est pas posé à côté : sur un nouvel ordinateur, télécharge-le ;
- quand Datacron ne peut pas faire son archive (un fichier de réglages abîmé, par exemple), rien
  de lisible n'est écrit à la place : la page renvoie alors à la copie d'urgence.

**Ce qui se voit sans les mots :** le nom du fichier (date, heure et numéro de feuille), sa taille,
et le fait que c'est une copie verrouillée de Datacron. Ni tes notes, ni leurs noms.

**Le verrou ne protège que cette copie.** Les notes sur l'ordinateur, les sauvegardes régulières et
les copies d'urgence restent lisibles. Sur un compte en ligne ou un disque amovible que Datacron
reconnaît, la page te prévient quand elle y trouve tes dossiers de notes ou des sauvegardes de
Datacron. Elle ne voit pas tout : regarde toi-même.

Chaque copie est un nouveau fichier. Datacron n'en fait aucune de lui-même et n'efface pas les
anciennes. Une copie complète compte pour le [rappel de sauvegarde](#5-les-voir-dans-le-companion),
quand tu y as choisi un délai. Une copie incomplète, ou faite avec une version antérieure, ne compte
pas. Le rappel se fie à ce que Datacron a noté à la fin de la copie : il ne vérifie pas que la copie
existe encore.

**Pour retrouver les notes**, voir [la section suivante](#retrouver-tes-notes-depuis-une-copie).

### Ouvrir une copie verrouillée sans Datacron

Sous Windows, un double clic ne suffit pas : l'Explorateur de fichiers ne sait pas ouvrir ce
fichier.

1. Mets la copie dans le dossier **Téléchargements** de l'ordinateur, sauf si elle y est déjà :
   télécharge-la si elle est sur internet, sinon fais un copier-coller (la faire glisser pourrait la
   déplacer). Ne l'ouvre pas dans OneDrive, Google Drive, Proton Drive ni sur une clé USB : ce qui en
   sort se pose à côté d'elle et se lit sans les 8 mots. Si ton dossier Téléchargements part lui-même
   sur internet, prends un autre dossier de l'ordinateur.
2. Installe [7-Zip](https://www.7-zip.org).
3. Dans Téléchargements, fais un clic droit sur la copie (sous Windows 11, puis **Afficher plus
   d'options**), choisis **7-Zip**, puis **Extraire Ici**.
4. Tape les 8 mots : en minuscules, sans accents, avec un seul espace entre deux mots.
5. Un second fichier `.zip` sort, avec `notes` dans son nom. Ouvre-le : il ne demande aucun mot de
   passe.

**Pour vérifier les mots sans rien sortir :** fais un clic droit sur la copie comme à l'étape 3,
choisis **7-Zip**, puis **Contrôler l'archive**, et tape les 8 mots. Rien n'est écrit : la copie peut
rester où elle est. Si les mots sont bons, 7-Zip dit **Il n'y a pas d'erreurs**.

Si tu ne peux pas installer 7-Zip, Windows a son propre outil, `tar`, qui s'utilise en tapant une
ligne. Ouvre le dossier **Téléchargements**, où tu as mis la copie, fais un clic droit dans un espace
vide et choisis **Ouvrir dans le Terminal** (Windows 11). Tape cette ligne, avec le nom de ton fichier à la place de
`copy.zip` et tes mots à la place de `les 8 mots`, en gardant les guillemets, puis appuie sur
**Entrée** :

```
tar -xf "copy.zip" --passphrase "les 8 mots"
```

Le second fichier `.zip` sort dans le même dossier. **Le terminal peut garder cette ligne, avec tes
mots, même après sa fermeture :** ne le fais pas sur l'ordinateur de quelqu'un d'autre. La feuille
imprimée ne cite pas cet outil, mais il fait partie de Windows : tu peux y taper tes mots.

Sur Mac ou Linux, prends un programme qui ouvre les fichiers ZIP protégés par mot de passe
(AES-256), par exemple Keka ou PeaZip.

Ce qui a été essayé : la ligne de commande de 7-Zip et le `tar` de Windows, sur de petits fichiers.
Les étapes ci-dessus dans la fenêtre de 7-Zip, Keka et PeaZip n'ont pas été essayés avec une copie
verrouillée.

- Si le programme dit que le mot de passe est mauvais ou que les données sont erronées, la copie
  n'est pas forcément abîmée : relis les mots, supprime le fichier `.zip` qui vient de sortir (pas
  la copie), puis recommence. Si cela échoue encore, prends une autre copie.
- Si tu n'as pas d'autre copie, ne supprime pas le fichier sorti la dernière fois : ouvre-le. La
  plupart des notes peuvent encore y être.
- Si le second `.zip` sort sans que les mots aient été demandés, arrête : ce n'est pas ta copie.
- Ne tape jamais les mots dans la fenêtre qui s'ouvre quand tu télécharges la copie.
- Garde la copie d'origine. Sur l'ordinateur de quelqu'un d'autre, supprime ensuite la copie que tu y
  as mise et tout ce qui en est sorti, même dans la corbeille.
- **Si tu as déjà ouvert une copie dans OneDrive, dans un autre dossier envoyé sur internet ou sur une
  clé**, supprimes-en `vos-notes-ouvrir-ensuite.zip` (ou `your-notes-open-next.zip`) et ce que tu as
  sorti, puis supprime-les aussi de la corbeille de l'ordinateur et de celle du site. Sur un OneDrive
  de travail ou d'école, ton organisation peut peut-être encore les récupérer.
- Le texte posé à côté de la copie et la feuille de la version 2026.1226.00 ne disaient pas où ouvrir
  la copie. Datacron remplace ce texte quand il fait une nouvelle copie dans le même dossier, sauf si
  tu l'as modifié ou s'il est gardé seulement en ligne (un nuage à côté de son nom) : supprime-le
  alors d'abord, et la copie suivante apporte le nouveau. Sur une feuille déjà imprimée, ajoute à la
  main : "ouvrir la copie dans Téléchargements".

**Les faits techniques.** Un ZIP à une seule entrée, verrouillé en AES-256 de WinZip (AE-2). Les
mots viennent d'une liste de 2 048, en français ou en anglais, et portent 80 bits aléatoires, ce qui
est moins que 128 bits : voir la [frontière de sécurité](security-boundary.md#copie-verrouillée). Sur
un disque FAT32, une copie de plus de 4 Go est refusée. Faire une copie demande de la place libre sur
cet ordinateur, environ deux fois la taille de ce qui est copié, trois fois quand la copie reste sur
le même disque. En ouvrir une sans Datacron demande de la place pour deux fois la taille de la copie,
et pour les notes que tu en sors. Les dépôts git des dossiers vont dans la copie avec leur historique. Les commandes
`datacron import` et `datacron backup verify` n'ouvrent pas une copie verrouillée.

## Retrouver tes notes depuis une copie

Pour un nouvel ordinateur, un dossier de notes perdu, ou des notes qu'on te remet. Il faut la clé ou
le disque qui porte la copie, ou la copie dans un fichier reçu ou téléchargé, et le panneau de
contrôle (**Datacron Companion**). Aucune commande à taper.

1. Branche la clé ou le disque. Si Windows l'affiche avec un cadenas, ouvre-le d'abord dans
   l'Explorateur de fichiers. Si la copie est sur internet, télécharge-la d'abord sur cet
   ordinateur, dans Téléchargements par exemple.
2. Ouvre **Datacron Companion** depuis le menu Démarrer. Si Datacron n'est pas sur l'ordinateur,
   lance `Datacron-Setup.exe` depuis le dossier de la copie (ou télécharge-le depuis la
   [dernière version](https://github.com/VBlackJack/datacron/releases/latest)), garde ce qui est
   proposé, et coche **Ouvrir Datacron Companion** à la dernière page. Une copie verrouillée n'a
   pas d'installeur à côté d'elle : télécharge-le.
3. Sur la page **Accueil**, appuie sur **Retrouver mes notes depuis une copie**.
4. Une copie est déjà choisie : la plus récente des copies lisibles qui contiennent tes propres
   notes, complète ou non. Une copie verrouillée n'est choisie d'avance que quand aucune copie
   lisible n'est utilisable : si une copie verrouillée de la liste est plus récente, choisis-la
   toi-même. Vérifie le choix dans la liste. Le nouveau dossier est déjà rempli. Pour une
   [copie verrouillée](#une-copie-verrouillée-pour-internet-ou-une-clé), tape d'abord ses 8 mots et
   appuie sur **Ouvrir avec les 8 mots** : le nouveau dossier apparaît une fois la copie ouverte.
5. Appuie sur **Remettre mes notes en place**. Laisse le disque branché et Datacron ouvert pendant
   ce temps. Tu peux annuler.
6. Quand la page dit que tes notes sont revenues, appuie sur **Utiliser ces notes**.

**Rien de ce qui est utilisé ne change avant Utiliser ces notes.** Les fichiers vont dans un nouveau
dossier ; la copie est seulement lue. Garde la copie tant que tu n'as pas vu tes notes.

**Où les copies sont cherchées :** dans les dossiers nommés `Datacron ...` à la racine des disques
(copies d'urgence, et sauvegardes rangées dans `Datacron Backups`), et dans les dossiers de
sauvegarde que cet ordinateur connaît déjà. Sous Windows, le disque de Windows n'est pas fouillé ;
sous macOS et Linux, les disques montés sous `/Volumes`, `/media`, `/run/media` et `/mnt` le sont.

**Les copies verrouillées** sont aussi cherchées dans Téléchargements, sur le Bureau, à la racine des disques que tu
peux débrancher et, sous Windows, dans tes dossiers OneDrive (à leur racine et dans les dossiers
nommés `Datacron ...`). Sur Mac ou Linux, tape le chemin d'une copie rangée dans OneDrive (voir
plus bas). Dans la liste, une telle copie se lit **Copie verrouillée**, avec
son numéro de feuille. Ses mots sont vérifiés avant toute restauration, et la copie entière est
contrôlée avant que quoi que ce soit soit remis en place. Si les mots ne conviennent pas, la page
dit ce qu'elle peut : un mot qui n'est pas dans la liste, un mot qui manque, deux mots peut-être
inversés, ou la feuille que cette copie demande.

**Pour une copie rangée ailleurs :** dans le champ **Ou le chemin complet d'une autre copie (.zip),
même reçue ou téléchargée, ou de son dossier**, tape ou colle son chemin, ou celui de son dossier,
puis appuie sur **Entrée**
(dans l'Explorateur de fichiers, clic droit dessus puis **Copier en tant que chemin d'accès**). Le
panneau cherche à cet endroit et coche dans la liste la copie nommée ou, pour un dossier, sa copie
utilisable la plus récente, avec tes propres notes quand il y en a une. Appuie ensuite sur
**Remettre mes notes en place**. Si tu appuies sur ce bouton sans avoir appuyé sur Entrée, le premier
appui ne fait que chercher, et le suivant démarre. Quand le chemin ne donne aucune copie utilisable,
rien n'est coché et la page dit pourquoi ; vide le champ et appuie sur **Entrée** pour revenir à la
liste.

**Le nouveau dossier** est `Datacron` dans ton dossier personnel, ou `Datacron 2` et ainsi de suite
quand ce nom est pris. Les notes sont dans `notes` et, pour une copie qui a une mémoire séparée, ce
que les assistants ont mémorisé est dans `memory`. Le panneau refuse un dossier qui n'est ni nouveau
ni vide, qui est dans un dossier utilisé, sur un partage réseau (Windows), sur le disque amovible de
la copie, sur une lettre de lecteur Windows qui n'est pas un disque, ou dans un dossier qui porte
le nom d'un espace envoyé sur internet : OneDrive, Google Drive, Proton Drive, Dropbox, Nextcloud,
iCloud Drive, pCloud Drive, kDrive et quelques autres. Il les reconnaît à leur nom, il ne peut donc
pas tous les reconnaître, par exemple un dossier renommé : choisis un dossier qui reste sur cet
ordinateur. Sur Mac, Bureau et Documents sont envoyés sur internet quand iCloud les garde.

**Après Utiliser ces notes**, le panneau utilise ces dossiers et met à jour son index de recherche.
Relie tes assistants IA sur la page **Clients MCP**, y compris ceux qui étaient déjà reliés à un
autre dossier. Configure de nouveau les sauvegardes régulières : leurs réglages ne voyagent pas. Si
tes assistants écrivaient aussi dans d'autres dossiers, ajoute-les à `DATACRON_WRITE_PATHS` dans
l'entrée Datacron de chaque assistant ; l'entrée du premier ordinateur en donne la liste. **N'ouvre les dépôts git des notes que si tu fais
confiance à qui a fait la copie** : une configuration git ou un hook peut lancer un programme.

**Les fichiers qui ne sont pas remis en place :** ceux de `Datacron-files.zip`, quand il est à côté
de la copie. Ouvre ce ZIP et copie-les toi-même.

**Si quelque chose ne va pas**, la page dit quoi faire :

- la copie a été faite par un Datacron plus récent : elle est bonne. Lance le `Datacron-Setup.exe`
  qui est à côté, ou installe la dernière version (une copie verrouillée n'a pas d'installeur à côté
  d'elle). Ne coche pas **Ouvrir Datacron Companion** à sa dernière page : ouvre le panneau depuis le
  menu Démarrer, il garde ainsi les dossiers qu'il utilise aujourd'hui ;
- la copie est abîmée : choisis-en une autre. Pour une copie verrouillée,
  [7-Zip et les 8 mots](#ouvrir-une-copie-verrouillée-sans-datacron) peuvent encore sortir la
  plupart des notes ;
- le dossier ne contient qu'un simple `Datacron-files.zip` : Datacron ne le remet pas en place.
  Extrais-le avec l'Explorateur de fichiers dans le nouveau dossier que sa ligne nomme, puis tape
  sur la page **Vaults & Index** les dossiers que la ligne donne ;
- des fichiers sont en place mais leurs chemins sont trop longs pour ce Windows : avant d'appuyer
  sur **Utiliser ces notes**, autorise les [chemins longs](#les-chemins-longs-sous-windows) et
  redémarre, ou remets les notes dans un dossier plus court. Pour cela, appuie sur **Fermer**, puis
  **Retrouver mes notes depuis une copie**, puis **Choisir une autre copie**, tape un nouveau dossier
  court comme `C:\Coffre`, et appuie sur **Remettre mes notes en place**.

**Fermer la fenêtre du navigateur n'arrête pas une restauration.** Fermer Datacron lui-même, si.

**Si l'ordinateur s'est arrêté pendant une restauration :** rouvre Datacron et appuie sur
**Retrouver mes notes depuis une copie**. Quand la restauration était finie, la page propose
**Utiliser ces notes**. Sinon appuie de nouveau sur **Remettre mes notes en place** : la copie est
intacte, et le nouveau dossier est alors `Datacron 2`. Le dossier inachevé `Datacron` contient un
dossier dont le nom commence par `.dc-import-` (masqué sous macOS et Linux) : tu peux supprimer ce
dossier `Datacron` inachevé une fois tes notes revenues.

### Notes remises dans un dossier envoyé sur internet

Jusqu'à la version 2026.1226.00, le panneau pouvait accepter un nouveau dossier dans Google Drive,
Proton Drive, Dropbox, Nextcloud, iCloud Drive ou un autre espace de ce genre. La commande
`datacron import` le pouvait aussi, jusqu'à la version 2026.1227.00. Tes notes y sont lisibles. Si la
page propose encore **Utiliser ces notes** pour ce dossier, n'appuie pas dessus.
Ramène tes notes sur cet ordinateur :

1. Ferme tes assistants IA et Datacron.
2. Copie le dossier entier, celui qui contient `notes` et peut-être `memory`, à un endroit court
   comme `C:\Coffre`. Pas dans Documents ni sur le Bureau : OneDrive ou iCloud peuvent les envoyer.
   Si un fichier ne peut pas être copié, arrête-toi là et garde l'ancien dossier.
3. Ouvre Datacron. Sur la page **Vaults & Index**, tape le nouveau dossier `notes` dans le champ de
   tes notes et, s'il y en a un, le nouveau dossier `memory` dans le champ de la mémoire. Clique sur
   **Enregistrer les vaults**.
4. Configure de nouveau tes assistants sur la page **Clients MCP**, et choisis de nouveau où vont les
   sauvegardes sur la page **Accueil**.
5. Une fois que tu as vu tes notes dans le nouveau dossier, supprime l'ancien, puis supprime-le aussi
   de la corbeille de l'ordinateur et de celle du site.

Les sauvegardes régulières réglées pour l'ancien dossier échouent une fois qu'il est supprimé.
Retire-les avec `datacron backup configure --remove` et les options `--vault` et `--memory-vault` de
l'ancien dossier.

## Ce que contient une archive

| Inclus | Non inclus |
|---|---|
| `_memory`, `_runbooks` | l'index de recherche (reconstruit à l'import) |
| `.datacron` : configuration, identités des notes, journal des opérations, versions stockées | verrous, journaux, fichiers temporaires, fichiers système comme `Thumbs.db`, état du scrubber |
| les dossiers d'écriture et le dossier des runbooks du vault documents | les autres fichiers des deux vaults, sauf si tu les demandes (voir plus bas) |
| les dépôts git trouvés dans ce que l'archive prend, avec leur historique | les fichiers `*.lock` d'un dossier `.git` et ses objets `tmp_*` inachevés |
| | les dossiers vides : ils ne sont pas restaurés, sauf ceux dont un dépôt git a besoin |

La troisième ligne compte. Les documents rangés hors des dossiers d'écriture et de runbooks ne sont
**pas** dans une sauvegarde régulière tant que tu ne les demandes pas :

```powershell
datacron backup configure --include-docs --vault C:\Notes\docs --memory-vault C:\Notes\memory
datacron export D:\datacron-move.zip --include-docs --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

L'archive contient alors tous les fichiers du vault documents et du vault mémoire, quel que soit le
nom des dossiers (`.obsidian`, `node_modules` et autres compris). Restent dehors : ce que nomme la
colonne de droite du tableau, le dossier `.datacron` propre au vault documents quand le vault
mémoire est séparé, et les liens, qui rendent l'archive incomplète. Quand ton vault de runbooks est
le vault documents lui-même, tous les fichiers sont déjà pris, et `--without-docs` est refusé parce
qu'il laisserait des runbooks de côté. `export` et `backup run` disent combien de fichiers ils ont
laissés.

Dans un terminal, `export` demande s'il faut prendre ces fichiers, et la touche Entrée les prend.
`--include-docs` et `--without-docs` répondent à l'avance, et `--json` ne demande jamais. Un script
qui lance `export` dans un terminal doit passer l'une de ces deux options.

### Dépôts git

Un dossier `.git` est copié fichier par fichier, avec ses commits, ses branches, sa configuration et
ses hooks. Sous Linux et macOS, rends les hooks de nouveau exécutables après un import. Aucun
programme git n'est nécessaire. Cela vaut aussi pour les archives allégées et pour
`export --no-history` : ce que tu as commité un jour, un secret retiré depuis compris, voyage avec
le dépôt.

Les fichiers sont listés, copiés, puis listés de nouveau jusqu'à ce que plus rien ne bouge, quatre
listages au maximum à chaque tentative. Un dépôt qui change encore est alors signalé "modifié sans
cesse pendant la lecture" (`keeps_changing` dans le manifeste) et l'archive est incomplète : relance
la sauvegarde quand le travail sur ce dépôt est arrêté. Ce que tu modifies après le dernier listage
part dans la sauvegarde suivante.

Un dépôt peut garder une partie de son historique ailleurs : un fichier `.git` qui renvoie vers un
autre dossier (un worktree lié par exemple), ou un fichier `objects/info/alternates`. Quand cet
endroit est hors de ce que l'archive prend, le passage affiche le fichier qui y renvoie : cet
historique n'est **pas** sauvegardé. L'archive compte quand même comme complète, et `backup verify`
et `backup list` ne répètent pas l'avertissement : lance une fois `datacron backup run` à la main
pour le voir.

Un worktree lié restauré à un autre endroit pointe encore vers l'ancien. Lance
`git worktree repair <nouveau dossier du worktree>` dans le dépôt principal restauré pour le
corriger.

Ces archives ne sont **pas chiffrées**, sauf la
[copie verrouillée](#une-copie-verrouillée-pour-internet-ou-une-clé). Elles contiennent tes notes et, par défaut, leurs versions
précédentes et l'historique de tes dépôts git, qui peuvent porter des secrets que tu as retirés
depuis.

L'export et la sauvegarde sont refusés en mode lecture seule : une copie cohérente a besoin du
verrou d'écriture placé dans `.datacron`.

### Noms trop longs pour Windows

Windows n'affiche le contenu d'un ZIP au double-clic que si les noms qu'il contient sont assez
courts : au-delà de 259 octets (dossiers compris, une lettre accentuée comptant pour deux), il peut
dire que le dossier n'est pas valide. Un fichier dont le nom dans l'archive serait plus long y est
donc rangé sous un nom plus court, fait du début du nom, d'une marque de 8 caractères tirée du vrai
nom et de l'extension : `docs/.../Début du nom (a8086a9b).docx`. La marque reste la même d'une
archive à l'autre. Le contenu du fichier ne change pas.

Une telle archive porte aussi, à sa racine, `NOMS-RACCOURCIS_SHORTENED-NAMES.txt`, qui donne le vrai
nom de chaque nom raccourci, en français et en anglais. `import` rend à chaque fichier son vrai nom,
et le Companion compte les notes par leurs vrais noms. La liste n'est jamais restaurée. Elle n'est
omise que si elle devait dépasser 256 Mio, ce qui demande des centaines de milliers de noms
raccourcis.

Une archive qui contient un nom raccourci est au **format 2**. Datacron 2026.1224.00 et les versions
antérieures ne savent pas le lire : ils disent qu'elle vient d'un Datacron plus récent, et un import
n'écrit rien. Mets Datacron à jour avant de l'importer. Une vérification faite par l'une de ces
versions (`backup verify`, ou le bouton de vérification du Companion) note aussi cette archive en
échec alors qu'elle est saine : vérifie-la de nouveau après la mise à jour. Une archive sans nom
raccourci reste au format 1, qu'ils lisent.

**Les archives déjà écrites** gardent leurs noms longs : Datacron les vérifie et les restaure
toujours. Pour en ouvrir une que Windows refuse, utilise Datacron, 7-Zip ou WinRAR, jamais la
commande `tar` de Windows. La sauvegarde suivante porte les noms courts.

Cela vaut pour le nom complet dans l'archive, pas pour un seul nom de fichier ou de dossier. Un nom
de fichier ou de dossier de plus de 255 octets en UTF-8 (environ 85 caractères japonais ou 127
lettres accentuées) est un nom que d'autres systèmes ne peuvent pas contenir : le fichier est
**laissé hors** de l'archive, qui est signalée incomplète. Raccourcis le nom pour qu'il soit
sauvegardé.

### Les chemins longs sous Windows

Un Windows laissé à ses réglages par défaut refuse un chemin complet d'environ 260 caractères ou
plus (dossiers et nom du fichier compris), sauf si les chemins longs sont autorisés (le réglage
système `LongPathsEnabled`, "Activer les chemins d'accès Win32 longs" dans les stratégies de
groupe). Sous Windows, la sauvegarde et `import` atteignent ces fichiers quand même : ils sont
copiés dans l'archive, puis restaurés, que le réglage soit actif ou non.

Après une restauration, **les fichiers sont là, mais certains programmes ne peuvent pas les ouvrir**
tant que les chemins longs ne sont pas autorisés. Sans les chemins longs :

- l'index de Datacron laisse de côté les notes dont le chemin complet est trop long, et il n'est pas
  construit du tout quand le chemin du dossier restauré qui porte l'index atteint environ 180
  caractères ou plus, car le fichier d'index et son nom temporaire ont besoin du reste ;
- Datacron ne peut pas y écrire une note ;
- git a besoin de `core.longpaths`, réglé sur `true`, pour lire les fichiers longs d'un dépôt
  restauré, et il peut encore échouer à entrer dans un dossier trop long.

`import` dit alors combien de fichiers restaurés sont dans ce cas (`over_path_limit` avec
`--json`), et `import --dry-run` combien le seraient.

Pour l'éviter, restaure dans un dossier court comme `C:\Coffre`. Sinon autorise les chemins longs,
redémarre, et lance `datacron reindex`, ou, dans le panneau, appuie sur **Mettre l'index à jour**
sur la page **Vaults & Index**. Pour remettre des notes depuis le panneau dans un dossier plus court,
voir [Retrouver tes notes depuis une copie](#retrouver-tes-notes-depuis-une-copie).

La destination d'une sauvegarde et d'un `export` doit être courte elle aussi : une archive est
d'abord écrite sous un nom temporaire, plus long de 42 caractères que le sien. Sans les chemins
longs, garde le dossier d'une sauvegarde régulière sous environ 160 caractères, et le chemin complet
d'une archive d'`export` sous environ 210.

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
| `1` | échec : aucune nouvelle archive sur laquelle compter. Aussi : un import a restauré le vault mais le client demandé avec `--client` n'a pas pu être configuré. Aussi : `backup run` ou `export` a écrit l'archive, mais le programme qui lisait sa sortie s'est arrêté avant la fin (une archive incomplète garde le code `3`) |
| `2` | la commande n'a pas été comprise : option fausse ou manquante, ou vault inexistant |
| `3` | une archive a été écrite ou restaurée, et il lui manque quelque chose. Aussi : `backup run` a sauvegardé un vault mémoire que son vault de documentation n'utilise plus |
| `4` | rien n'a été fait : une autre sauvegarde ou un export de ce vault était en cours |

Un dossier de vault absent, un disque débranché par exemple, fait échouer la sauvegarde. De même
pour un fichier de configuration, d'identités ou de journal illisible.

Quand tous les fichiers sont pris, les deux dossiers de vault sont eux aussi attendus. Un dossier
qui disparaît pendant le passage, ou trouvé vide alors qu'il contenait des fichiers, rend l'archive
incomplète. Si tu as vidé le vault documents exprès, lance `backup configure --without-docs` ; quand
il est aussi le vault de runbooks, lance `backup configure --remove` avec les options `--vault` et
`--memory-vault` de cette sauvegarde, puis de nouveau `configure` (les archives antérieures restent,
sans plus être purgées).

Un dossier attendu est un dossier d'écriture ou de runbooks que tu as configuré, ou dont une
sauvegarde, même incomplète, contenait des fichiers. C'est un problème quand il est absent. Tant
qu'il est vide ou absent, l'archive qui a contenu ses fichiers en dernier est gardée à la
destination, et aussi sur cet ordinateur tant que les passages atteignent la destination.

`_memory` et `_runbooks`, dans le vault mémoire, sont réservés : une fois qu'ils ont contenu des
fichiers, en trouver un vide rend l'archive incomplète. Un client de synchronisation ou un assistant
peut les vider par erreur. Restaure leurs fichiers depuis une archive antérieure :
`datacron backup list` les montre.

Tu peux vider n'importe quel autre de ces dossiers : l'archive est complète. Tant que le dossier ne
contient pas de nouveau des fichiers et fait partie de ta configuration, le passage, `--json`,
`backup verify`, `backup list`, `datacron doctor` et le Companion disent depuis quelle archive il
est vide et combien de fichiers il contenait : c'est l'archive à ouvrir si tu veux les récupérer.
Pour la nouvelle archive, `backup verify` et `import --dry-run` disent alors que ses fichiers sont
intacts et qu'elle ne contient pas tout.

Un autre cas est un problème : un volume était monté sur le dossier lors d'une sauvegarde
précédente, et le dossier est maintenant vide et n'est plus un point de montage. Remonte le volume.
Un vault mémoire absent ou vide arrête le passage.

`backup configure` relancé conserve ce qu'il sait de ces dossiers. Pour ne plus attendre un dossier
d'écriture ou de runbooks, retire-le de tes réglages et relance `backup configure` : il nomme les
dossiers qu'il n'attend plus.

## Changer d'ordinateur

Tout le déménagement dans l'ordre, pour ne rien oublier :

1. **Ancien ordinateur :** arrête tes assistants IA.
2. **Ancien ordinateur :** exporte avec `--include-docs`, pour que tous tes fichiers partent, pas
   seulement la mémoire.
3. **Nouvel ordinateur :** installe Datacron.
4. **Nouvel ordinateur :** contrôle l'archive avec `--dry-run`, qui n'écrit rien.
5. **Nouvel ordinateur :** importe dans de nouveaux dossiers.
6. **Nouvel ordinateur :** fais pointer tes assistants IA sur ces dossiers.
7. **Nouvel ordinateur :** si l'import a listé d'autres dossiers d'écriture, ajoute-les à
   `DATACRON_WRITE_PATHS`.
8. **Nouvel ordinateur :** demande à ton assistant une note que tu connais.
9. **Nouvel ordinateur :** configure de nouveau la sauvegarde. Ses réglages ne voyagent pas.
10. **Ancien ordinateur :** arrête sa sauvegarde planifiée.

Le détail suit. Sur l'ancien ordinateur :

1. Arrête tes clients IA, pour que rien ne change après la copie.
2. Exporte vers une clé USB ou un partage :

```powershell
datacron export D:\datacron-move.zip --vault C:\Notes\docs --memory-vault C:\Notes\memory --include-docs
```

Sans vault mémoire séparé, retire `--memory-vault`. `--no-history` laisse de côté les versions
conservées des notes : après l'import, un retour vers l'une d'elles signale un historique absent.
Les dépôts git gardent quand même leur historique.

Sur le nouvel ordinateur, le panneau le fait sans commande : voir
[Retrouver tes notes depuis une copie](#retrouver-tes-notes-depuis-une-copie). En ligne de commande :

3. Installe Datacron. Dans l'installeur Windows, donne-lui un dossier vide temporaire sur la
   première page et laisse décochée la case **Autoriser mes assistants IA à écrire des notes (dans 3
   sous-dossiers dédiés uniquement)**.
4. Contrôle l'archive, puis importe-la dans de nouveaux dossiers vides ou inexistants :

```powershell
datacron import D:\datacron-move.zip --vault C:\Notes\docs --memory-vault C:\Notes\memory --dry-run
datacron import D:\datacron-move.zip --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

   **Choisis de nouveaux dossiers qui restent sur cet ordinateur.** `import` refuse un dossier qui
   semble envoyé sur internet : voir
   [Dossiers envoyés sur internet](#dossiers-envoyés-sur-internet).

   Sous Windows, `import` refuse une cible dont un nom de dossier finit par une espace ou un point,
   que ce dossier existe ou non : les autres programmes le retireraient et ouvriraient le dossier
   voisin.

   **Si le disque de tes anciennes notes est verrouillé ou en panne**, l'import fonctionne quand
   même. Ensuite, donne `--vault` aux autres commandes, et aussi `--memory-vault` si ta mémoire est
   dans un vault séparé. Pour ne plus avoir à les taper, change les variables `DATACRON_` qui
   nomment les anciens dossiers pour qu'elles nomment les nouveaux. Avec `--client`, un vault de
   lecture supplémentaire placé sur ce disque n'est pas repris : ajoute-le de nouveau quand le
   disque est revenu.

   Un import interrompu net (coupure de courant, fenêtre fermée) peut laisser un dossier nommé
   `.dc-import-...` à côté de la cible : tu peux le supprimer.

5. Fais pointer tes clients sur les dossiers restaurés.
   - **Installé avec l'installeur Windows :** relance l'installeur.
     - Sur la première page, choisis le dossier de notes restauré.
     - Avec une mémoire séparée, coche **Garder la mémoire dans un dossier séparé** et choisis le
       dossier de mémoire restauré sur la page suivante.
     - Avec un dossier de runbooks personnalisé, coche **Utiliser un dossier de runbooks dédié** et
       choisis-le sur la page suivante. S'il est dans le dossier de la mémoire, la case de la mémoire
       doit être cochée aussi, sinon la page le refuse.
     - Garde **Garder ma configuration Datacron actuelle (recommandé)**.
     - Coche **Autoriser mes assistants IA à écrire des notes (dans 3 sous-dossiers dédiés
       uniquement)**.
     - Préfère cela à la commande `datacron setup` affichée par l'import : cette commande marche
       aussi, mais les raccourcis du menu Démarrer ouvrent encore le dossier temporaire tant que tu
       n'as pas relancé l'installeur.
   - **Installé sans l'installeur :** lance la commande `datacron setup` affichée par l'import.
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

Une archive ne contient aucun dossier vide, et git refuse un dépôt sans ses dossiers `refs` et
`objects` : l'import crée les deux pour chaque dépôt restauré.

`import` et `import --dry-run` disent combien de dépôts git l'archive contient. **Ne les ouvre que
si tu fais confiance à l'auteur de l'archive** : une configuration git ou un hook peut lancer un
programme. Rien n'est refusé.

### Dossiers envoyés sur internet

Tes notes sont écrites lisibles. Dans un dossier envoyé sur internet, elles pourraient y être lues.
`datacron import` refuse donc une cible qui y ressemble, avec `--dry-run` aussi, pour `--vault` comme
pour `--memory-vault`. Rien n'est créé. **Relance avec un dossier neuf qui reste sur cet
ordinateur.**

La commande refuse :

- un dossier OneDrive ;
- un dossier qui porte le nom d'un autre espace : Google Drive (aussi `My Drive` ou `Mon Drive`),
  Proton Drive, Dropbox, Nextcloud, iCloud Drive, pCloud Drive, kDrive, et sur Mac les dossiers sous
  `Library/CloudStorage` et `Library/Mobile Documents` ;
- un lien qui mène à l'un de ces dossiers ;
- sous Windows, une lettre de lecteur que Datacron ne reconnaît pas comme un disque, comme la lettre
  qu'ajoute Google Drive ou pCloud.

Elle reconnaît ces espaces à leur nom. Elle ne voit pas un dossier renommé, ni, sur Mac, Bureau et
Documents quand iCloud les garde. L'absence de refus ne prouve pas qu'un dossier reste sur cet
ordinateur. Un partage réseau est accepté quand son chemin ne contient aucun de ces noms.

Si tu sais que ce dossier peut recevoir tes notes, ajoute `--allow-online` : l'import restaure quand
même à cet endroit, et tes notes peuvent y être lues. Un script qui importe dans un tel dossier a
maintenant besoin de cette option.

## Sauvegardes régulières

### 1. Choisir où elles vont

Tu peux le faire sans terminal depuis le Companion : voir
[Choisir le dossier dans le Companion](#choisir-le-dossier-dans-le-companion). La commande est :

```powershell
datacron backup configure --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

La destination est toujours ton choix. Dans un terminal, la commande propose les dossiers trouvés
(OneDrive d'entreprise, OneDrive personnel, autres disques fixes). Tape le numéro de l'un d'eux, un
chemin complet (y compris un chemin qui commence par `~`, ou un chemin réseau) ou `onedrive` : tout
autre mot, numéro ou chemin relatif est redemandé. Quand une destination est déjà enregistrée et que
son dossier contient toujours son fichier témoin, la touche Entrée la garde. La destination peut aussi
être donnée directement :

```powershell
datacron backup configure --destination E:\Backups --vault C:\Notes\docs --memory-vault C:\Notes\memory
```

Tout dossier convient : local, autre disque, partage réseau comme `\\serveur\partage\sauvegardes`,
ou dossier synchronisé. `--destination onedrive` est un raccourci qui ne fonctionne que si un seul
compte OneDrive est présent. Un dossier situé dans un vault est refusé, et un dossier sur le même
disque que le vault est accepté avec un avertissement.

Dans un terminal, quand aucun choix n'est enregistré et que des fichiers resteraient dehors,
`configure` demande s'il faut les prendre aussi, avec leur nombre et leur taille ; la réponse
proposée est oui. Sans terminal, ils ne sont pas pris, et la commande dit ce qui reste dehors et
nomme `--include-docs`. Un oui appartient au vault : il est conservé quand tu changes de
destination, jusqu'à `--without-docs`. Un non n'est pas retenu : `configure` redemande à chaque
lancement dans un terminal sans `--include-docs` ni `--without-docs`, même avec `--yes`. Après cette
question, et avant de te demander d'accepter le dossier, `configure` affiche ce que prend un passage
(nombre de fichiers et taille avant compression) et combien d'archives sont gardées. Il nomme aussi
ce qu'il ne peut pas prendre (liens, dossiers qu'il ne peut pas ouvrir) : chaque archive est
incomplète tant qu'ils sont là. Il avertit quand la taille dépasse ce qu'une archive peut contenir,
64 Go, car chaque passage échouerait alors. Une archive contient aussi au plus un million de
fichiers ; `configure` n'avertit pas pour cette limite.

Seul `configure` crée la destination. Il y écrit un petit fichier,
`.datacron-backup-destination`, et une sauvegarde refuse un dossier qui ne l'a pas : un disque non
monté ou une lettre de lecteur réutilisée ne reçoit jamais une sauvegarde par erreur. Pour
utiliser un dossier qui a perdu ce fichier, relance `configure`.

### 2. Dossiers synchronisés

**Si un programme envoie le dossier sur internet, traite-le comme synchronisé.** `configure`
reconnaît :

- les dossiers **OneDrive**, même quand un lien y mène. Ils sont toujours synchronisés ;
- **sur Mac**, les dossiers sous `Library/CloudStorage` et `Library/Mobile Documents` ;
- **les autres espaces, au nom du dossier** ou du lien que tu tapes : Google Drive, Proton Drive,
  Dropbox (aussi `Dropbox (Equipe)` ou `Equipe Dropbox`), Nextcloud, iCloud Drive, pCloud Drive,
  kDrive.

Il ne reconnaît pas un dossier renommé, un partage réseau, la lettre de lecteur qu'ajoute un
programme cloud, un dossier nommé seulement `My Drive`, ni, sur Mac, Bureau et Documents quand
iCloud les garde. Pour ceux-là, et pour tout autre dossier synchronisé, `configure` indique qu'il le
traite comme un dossier ordinaire : ajoute `--synced`.

Pour un espace autre que OneDrive :

| Comment tu lances `configure` | Ce qui se passe |
|---|---|
| Dans un terminal | Il pose les mêmes questions que pour OneDrive. |
| Sans terminal, ou avec `--yes` | Le choix est enregistré comme pour un dossier ordinaire, avec un avertissement : chaque archive y va alors complète et non chiffrée. Relance `configure` avec `--synced`. |
| Avec `--synced` ou `--acknowledge-cleartext` | Le dossier est synchronisé. |
| Avec `--not-synced` | Pour un dossier qui porte seulement ce nom et reste sur cet ordinateur. Datacron le retient pour ce dossier. |

`--not-synced` ne change jamais un dossier OneDrive, ni ces deux dossiers d'un Mac.

**Si tes sauvegardes vont déjà dans un tel dossier** et qu'il n'a jamais été accepté, la sauvegarde
quotidienne continue comme avant. La carte du Companion dit maintenant que rien n'y est envoyé de là
tant que tu ne l'as pas accepté. Fais l'une de ces deux choses :

- le dossier est envoyé sur internet : sur la carte, clique sur **Voir ce qui serait envoyé**, ou
  lance `configure` avec `--synced` ;
- il reste sur cet ordinateur : lance `configure` avec `--not-synced`, avec les mêmes options
  `--vault` et `--memory-vault` qu'avant.

**Si tes sauvegardes vont déjà dans un dossier OneDrive que Datacron prenait pour un dossier ordinaire**,
parce que le OneDrive de cet ordinateur est un lien vers un dossier qui porte un autre nom, la
prochaine sauvegarde fait une copie complète sur cet ordinateur, n'envoie rien, et se termine par
une erreur : le dossier est synchronisé et les archives ne sont pas chiffrées. Sur la carte, clique
sur **Voir ce qui serait envoyé**, ou lance `configure` avec `--acknowledge-cleartext`. Les archives
complètes déjà envoyées y restent, et peuvent y être lues, jusqu'à ce que d'autres sauvegardes les
remplacent. Pour les retirer plus tôt, supprime-les, puis vide la corbeille du compte en ligne.

**Si tu as choisi ton dossier de sauvegarde par un lien qui porte le nom d'un autre espace**, comme
`Dropbox`, avant cette version, Datacron ne peut plus le voir : il n'a gardé que le dossier derrière
le lien. Si ce dossier est envoyé sur internet, relance `configure` avec `--synced`.

Les archives d'une sauvegarde régulière ne sont pas chiffrées, et les personnes qui administrent le compte qui détient le
dossier peuvent les lire. `configure` le dit une fois et demande une confirmation, ou accepte
`--acknowledge-cleartext`. La commande affiche aussi le nombre de secrets possibles que le scan
trouve dans les notes Markdown que l'archive prend. Seules les notes Markdown sont examinées, et les
dépôts git partent avec tout leur historique. Les historiques git se confirment aussi : quand
l'archive prend tous les fichiers ou contient un dépôt git et que le dossier a été accepté sans eux,
`backup run` n'y envoie rien tant que `configure` ne l'a pas redemandé. La copie gardée sur cet
ordinateur est quand même faite, sauf avec `--with-history`, qui n'en garde aucune : une telle
destination ne reçoit rien tant qu'elle n'est pas acceptée.

Dans un dossier synchronisé, Datacron écrit par défaut :

- dans ce dossier, une archive **allégée**, sans les versions conservées des notes (les dépôts git y
  sont quand même avec leur historique) ;
- sur cet ordinateur seulement, une archive **complète**, dans le dossier `backups` voisin de
  `backup.json`.

Avec `--with-history`, l'archive complète va dans le dossier synchronisé : aucune copie locale
n'est alors gardée. Quand il y a une copie locale, elle est écrite en premier : elle existe même
quand la destination est indisponible. Datacron écrit dans le
dossier mais ne peut pas confirmer l'envoi : vérifie ton client de synchronisation.

Sans `--destination`, `configure` garde la destination enregistrée tant que son dossier contient le
fichier témoin. Relancer `configure` sur le même dossier garde `--synced`, `--with-history` et l'intervalle tant que
tu ne donnes pas d'option, et dit ce qui a été repris (`--include-docs` aussi). `--not-synced`,
`--without-history` et `--without-docs` les annulent.

Un ancien vault mémoire n'est tenu pour abandonné que sur une preuve positive : les réglages ou
une entrée de client de ce vault de documentation nomment un autre vault mémoire, aucun ne nomme
l'ancien, et tous sont lisibles. Tant que le vault mémoire utilisé n'a pas sa propre sauvegarde,
`datacron doctor`, le Companion et `session_context` disent que la sauvegarde régulière enregistre
encore l'ancien vault mémoire, et `setup` et `migrate-memory` affichent la commande.

`configure` ne remplace une ancienne sauvegarde qu'après une vraie migration : l'ancienne
enregistrait un vault unique, la nouvelle un vault de documentation et un vault mémoire séparé.
Elle reprend alors ses options, sauf si tu en donnes d'autres, et sa destination seulement tant que
ce dossier est là avec son fichier témoin : sinon elle demande un dossier dans un terminal, ou sort
avec le code `2` sans terminal. Elle dit que les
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
launchd à installer et ne modifie rien. `--remove` supprime la tâche Windows. Windows arrête un
passage qui dure plus de deux heures, sans qu'aucune erreur soit enregistrée : `backup list` montre
alors seulement **EN RETARD**. Fais le premier passage d'un gros vault à la main.

Une fois la tâche enregistrée, ou la ligne affichée, `schedule` oublie le rappel choisi dans le
Companion, pour tous les vaults : une sauvegarde est de nouveau en retard après deux fois
l'intervalle, pour qu'un passage quotidien qui s'arrête se voie. Tu peux à nouveau choisir un rappel
sur la carte.

Seul `schedule` fait cela. Quand la tâche passe déjà chaque jour et que tu choisis ensuite le premier
dossier d'un autre vault dans le Companion, ce vault reçoit les 30 jours d'un premier choix : une
tâche qui s'arrête ne se voit donc pour lui qu'après 30 jours. Prends **2 jours** sur sa carte pour le
voir après deux.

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
et **EN RETARD** quand aucune sauvegarde complète n'a eu lieu depuis deux intervalles, ou depuis le
délai du rappel choisi dans le Companion. Quand une copie d'urgence ou verrouillée complète
compte pour le rappel, il le dit avec la date de la copie au lieu de **EN RETARD**. Il cherche
aussi la dernière archive complète : il dit quand elle est absente ou a échoué à son contrôle, et ce
qui reste, ou que la destination n'est pas branchée ou n'est pas le dossier préparé. Une copie
complète plus récente présente sur cet ordinateur est nommée en premier. La date seule n'est que
celle qui a été enregistrée. Il lit
seulement la table des matières de chaque archive, pour signaler celle qui ne s'ouvre pas, et laisse
de côté les fichiers disponibles uniquement dans le cloud : rien n'est téléchargé. Les dates sont affichées en heure locale. `list` dit aussi si la sauvegarde
quotidienne est planifiée (inconnu hors de Windows) et, pour une sauvegarde en retard, affiche la
commande à lancer. `verify NOM` en ouvre une et montre ce qui manque à une archive incomplète. Teste une restauration de temps en temps : importe une archive
dans un dossier temporaire.

**Une sauvegarde planifiée qui échoue n'affiche rien à l'écran.** Consulte `datacron backup list`
(et `datacron doctor`) de temps en temps.
Un passage que la configuration refuse avant qu'il commence est enregistré aussi. `backup list` est
lui-même refusé tant que le défaut dure, de même que `doctor` quand une valeur `DATACRON_*` est
fausse ; ils montrent l'enregistrement dès que la configuration se charge à nouveau.

### 5. Les voir dans le Companion

La carte **Sauvegarde** de la page Accueil du Companion montre l'état de la sauvegarde du vault.
**Sauvegarder maintenant** en lance une. Pour voir les archives :

1. Clique sur **Voir les sauvegardes**.
2. Lis la liste. Chaque sauvegarde y figure une fois, avec ses copies en dessous.
3. Clique sur **Tout afficher** quand il y en a plus de cinq.
4. Clique sur **Actualiser la liste** pour regarder à nouveau les dossiers.

Pour chaque copie, la liste donne sa date, sa taille et son dossier, puis :

- si elle est complète, et si son fichier est trouvé maintenant ;
- combien de tes autres notes elle contient : un nombre, aucune, ou inconnu. Ce sont les notes hors
  de `_memory`, `_runbooks`, `_drafts` et `_journal`, comptées dans l'archive elle-même. Un nombre
  ne dit pas que toutes tes notes y sont ;
- combien de fichiers ont été laissés de côté, quand le dernier passage l'a enregistré ;
- si elle a échoué à sa dernière vérification.

#### Choisir le dossier dans le Companion

La carte **Sauvegarde** dit toujours où vont les sauvegardes.

1. Clique sur **Choisir où sauvegarder** (ou **Changer de dossier** quand une sauvegarde est déjà
   en place).
2. Clique sur une proposition, ou tape le chemin complet d'un dossier et clique sur **Vérifier ce
   dossier**. Sous Windows, les propositions sont tes comptes OneDrive, tes autres disques et tes
   disques amovibles ; ailleurs, tape le chemin. Une lettre de lecteur qui n'est pas un disque (le
   lecteur d'un client cloud, par exemple) n'est pas proposée.
3. Lis ce qui serait sauvegardé.
4. Pour un dossier qui n'est pas reconnu comme synchronisé, réponds si un programme l'envoie sur
   internet. **Oui** le traite comme un dossier synchronisé. Les noms des autres espaces sont
   reconnus aussi (voir [Dossiers synchronisés](#2-dossiers-synchronisés)). Pour un dossier que tu as
   déclaré comme restant sur cet ordinateur avec `--not-synced`, la question est reposée, avec ta
   réponse.
5. Pour un dossier synchronisé, coche la case qui accepte des archives non chiffrées à cet endroit.
   Elle n'est jamais cochée d'avance, et un accord donné pour un dossier ne vaut pas pour un autre.
6. Clique sur **Utiliser ce dossier**. Rien n'est encore sauvegardé : clique sur **Sauvegarder
   maintenant**.

Seul le dernier dossier du chemin est créé. Quand un dossier synchronisé a été accepté avant que les
sauvegardes prennent les historiques git, la carte affiche **Voir ce qui serait envoyé** à la place
d'un bouton pour réessayer. Choisir un dossier ne supprime aucune archive.

**Un disque branché seulement pour sauvegarder.** Tant que le dossier n'est pas là, la carte ne
donne pas d'alarme : elle dit de brancher le disque, de le déverrouiller si besoin, puis de
sauvegarder. **Sauvegarder maintenant** ne démarre pas quand le disque ou le partage ne peut pas
être atteint, et n'enregistre aucun échec. Après une sauvegarde sur un autre disque, la carte dit
que tu peux l'éjecter.

**Le rappel.** La liste **Me rappeler quand la dernière sauvegarde a plus de**, sur la carte
**Sauvegarde**, propose 7, 30 ou 90 jours sans sauvegarde complète, ou **Ne jamais me le
rappeler**. Le choix est enregistré dès que tu prends une ligne. Avec l'intervalle par défaut, la liste propose aussi **2 jours**, le délai
d'un passage quotidien, et affiche **Aucun délai choisi** tant que rien n'est enregistré. Le premier dossier que tu choisis
dans le Companion règle 30 jours, et la revue le dit. La carte affiche alors **Il est temps de
sauvegarder.** Le rappel s'affiche quand tu ouvres le Companion, dans Diagnostics et dans
`datacron backup list`, et un assistant IA connecté à ce vault peut t'en parler. Rien ne s'ouvre
tout seul : ni fenêtre, ni message. Sans choix dans cette liste, et avant
la première sauvegarde réussie, une sauvegarde est en retard après deux fois l'intervalle des
réglages, deux jours par défaut, ce qui convient à un passage quotidien. Quand toutes les sauvegardes
faites jusque-là sont incomplètes, le délai choisi compte depuis la dernière qui a réussi. Quand tu as réglé ton propre intervalle, la liste montre le
délai qu'il donne.

**Une copie d'urgence ou verrouillée complète compte aussi.** Quand la dernière sauvegarde est plus
vieille que le délai choisi, et qu'une telle copie ne l'est pas, rien ne dit qu'il est temps de
sauvegarder : la carte nomme la copie et sa date, et affiche le badge **Couvert par une copie** quand
le dossier des sauvegardes est là. Une sauvegarde en échec ou incomplète garde son propre message. Une
copie faite pendant qu'un assistant écrivait compte quand même, même si ses tout derniers changements
peuvent manquer. Seules les copies
complètes comptent, seulement quand un délai est choisi (jamais avec l'intervalle seul, pour qu'un
passage quotidien qui s'arrête se voie), et seulement après une première sauvegarde réussie. Les
copies faites avec une version antérieure ne sont pas comptées. Le rappel se fie à ce que Datacron a
noté à la fin de la copie : il ne vérifie pas que la copie existe encore. Une copie ne change ni les
dates ni les erreurs de la sauvegarde régulière, et elle ne compte pas quand un dossier dont la
sauvegarde contient des fichiers n'en a aucun dans la copie.

**Un autre disque à la même place** est traité comme un autre dossier : la revue dit que les archives
inscrites n'y sont pas, et elles restent inscrites pour le disque qui les porte. Un dossier que le
Companion sait synchronisé, par exemple sous `Library/CloudStorage` ou qui porte le nom d'un espace
en ligne, et qui n'a jamais été accepté ne reçoit rien de **Sauvegarder maintenant** tant que tu ne l'as pas accepté sur la carte.

#### Quelle copie restaurer

Pour la ligne de commande, la liste marque une copie **proposée pour une restauration** : elle est complète,
son fichier est trouvé, et sa dernière vérification n'a pas échoué. Quand ce n'est pas la sauvegarde
la plus récente, le panneau donne la date de la plus récente et la raison pour laquelle elle n'est
pas proposée. Proposée ne veut pas dire vérifiée : vérifie-la avant de compter dessus.

Le panneau peut aussi nommer une autre sauvegarde qui contient des notes qui manquent à la plus
récente, ou à la copie proposée. Il donne sa date, son dossier et son nombre de notes, et dit si
elle est incomplète.

#### Vérifier une copie

1. Clique sur **Vérifier la dernière copie**. Quand la copie proposée est plus ancienne que la
   sauvegarde la plus récente, le bouton devient **Vérifier la copie proposée**. Quand aucune copie
   n'est proposée, il peut en nommer une plus ancienne par sa date : **Vérifier la copie (date)**.
2. Attends. Toute l'archive est lue, ce qui peut être long. Tu peux aller sur les autres pages : la
   fin y est annoncée. Fermer le panneau arrête la vérification.
3. Lis le résultat, sous les boutons.

Quand la vérification réussit, le résultat dit quelle copie a été lue. Quand elle échoue, cette
copie est marquée dans la liste comme ayant échoué à sa dernière vérification. Le résultat est l'un
de ceux-ci :

- elle se relit telle qu'elle a été écrite, puis ce qu'elle ne contient pas, quand il manque quelque
  chose, et combien de tes autres notes elle contient ;
- la vérification a échoué : ne restaure pas cette copie. **Détails techniques** peut en dire plus ;
- rien n'a été vérifié : le fichier ou son dossier n'a pas pu être lu.

Une copie qui a échoué à sa vérification garde un bouton **Vérifier cette copie** sur sa ligne. Le
bouton de vérification est indisponible en mode lecture seule. Le panneau ne vérifie pas une archive
pendant qu'il sauvegarde le même vault, et ne sauvegarde pas pendant qu'il en vérifie une. Il ne voit
pas une sauvegarde lancée par la ligne de commande ou par la tâche planifiée.

#### Quand aucune copie ne peut être proposée

Le panneau le dit, en donne la raison, et n'affiche aucune commande.

- Fichier introuvable, dossier inaccessible ou refusé : branche le disque, ou reconnecte le partage
  ou le dossier synchronisé, puis clique sur **Actualiser la liste**.
- Absente de ce dossier : elle a été écrite sur un autre disque à la même place, ou avant que le
  dossier ne soit vidé. Branche le disque qui porte la copie, s'il y en a un.
- Vérification en échec : ne restaure pas cette copie. Tu peux la vérifier à nouveau depuis sa
  ligne.
- Incomplète : **Retrouver mes notes depuis une copie** peut tout de même remettre en place ce
  qu'elle contient. Voir aussi [Quand une archive est incomplète](#quand-une-archive-est-incomplète).

**Sauvegarder maintenant** enregistre ce que le vault contient aujourd'hui. Cela ne fait pas revenir
ce que le vault a perdu.

#### Préparer une restauration

Pour retrouver tes notes, passe par le panneau : voir
[Retrouver tes notes depuis une copie](#retrouver-tes-notes-depuis-une-copie). La commande sous la
liste sert à qui veut contrôler une sauvegarde en ligne de commande :

1. Ouvre **En ligne de commande** sous la liste, puis clique sur **Copier** sous la commande de
   restauration.
2. Colle la ligne dans un terminal (sous Windows : PowerShell, depuis le menu Démarrer).
3. Remplace chaque nom de dossier en majuscules par un dossier vide.
4. Appuie sur Entrée.

La commande se termine par `--dry-run` : rien n'est écrit tant qu'elle se termine ainsi.

## Combien sont conservées

| Dossier | Archives complètes conservées |
|---|---|
| destination | les 7 derniers jours qui en ont une, et 5 semaines (environ quatre semaines en arrière) |
| copies locales sur cet ordinateur | 3 |

Les archives incomplètes, et celles prises pendant qu'une écriture était en attente, sont comptées à
part : les 3 plus récentes sont gardées et elles ne chassent jamais une archive complète. À la
destination, celles qui sont plus récentes que la dernière complète (toutes quand il n'y en a
aucune) suivent les mêmes jours et semaines que les complètes. Une archive gardée pour un dossier
vidé vient en plus. "Plus récente" suit l'ordre d'écriture, une horloge fausse ne les fait donc pas
supprimer. Seules les archives écrites et enregistrées par cet ordinateur sont supprimées, et
uniquement tant que le fichier a le nom et la taille enregistrés. La plus récente complète n'est
jamais supprimée. Après un changement de destination, les archives de l'ancien dossier y restent.

## La place à prévoir

Un passage copie d'abord tous les fichiers qu'il prend dans le dossier temporaire du système, puis y
construit l'archive. Prévois la taille avant compression qu'affiche `configure`, plus une archive. À
la destination, prévois le nombre d'archives gardées, plus celle en cours d'écriture ; jusqu'à deux
fois plus d'archives quand aucune sauvegarde n'est complète pendant des semaines. Chaque archive est
complète à elle seule : rien n'est partagé entre deux. Les fichiers déjà compressés (images,
documents bureautiques, archives, packs git) occupent à peu près leur propre taille. Avec un dossier
synchronisé, prévois aussi sur cet ordinateur les copies du dossier `backups`, qui contiennent les
versions précédentes des notes : 3 complètes, jusqu'à 3 incomplètes, et celle en cours d'écriture.

## Un disque externe comme destination

Un disque réservé aux sauvegardes protège de la panne du disque qui porte le vault. Branche-le et
donne un de ses dossiers à `configure`, par exemple `--destination E:\DatacronBackups`, ou
choisis-le sur la carte **Sauvegarde** du Companion.

**Formater un disque efface tout ce qu'il contient.** Ce n'est pas nécessaire pour un disque qui
fonctionne déjà. Ne formate qu'un disque neuf ou vide, et vérifie avant son nom et sa taille.

- Un passage refuse le dossier s'il ne contient pas le fichier témoin
  `.datacron-backup-destination`. Disque débranché, ou autre disque sous cette lettre : le passage
  échoue et n'y écrit rien.
- Windows peut donner au disque une autre lettre. Le passage échoue alors : redonne au disque son
  ancienne lettre, ou relance `configure --destination` avec le nouveau chemin, ou choisis le
  nouveau chemin sur la carte **Sauvegarde** du Companion. Les archives trouvées dans ce dossier
  sont alors inscrites sous le nouveau chemin et purgées comme avant.
- Les archives ne sont pas chiffrées : chiffre le disque lui-même, avec BitLocker ou un autre
  chiffrement de disque. Garde la clé de récupération ailleurs que sur cet ordinateur.

## Fichier des réglages

`backup.json` se trouve à côté du profil Companion : `%LOCALAPPDATA%\Datacron\` sous Windows,
`~/.config/datacron/` ailleurs. `DATACRON_BACKUP_CONFIG` désigne un autre fichier. Une tâche
planifiée n'hérite pas des variables définies dans ton terminal.

La version 2026.1222.00 ne sait pas lire un `backup.json` qui contient `include_documents`, ce
qu'écrit `--include-docs` ou un oui à la question, ou `git_acknowledged`, ce qu'écrit la
confirmation d'un dossier synchronisé. Pour revenir à cette version :

1. Avec la version actuelle, lance
   `datacron backup configure --remove --vault <dossier> --memory-vault <dossier>` pour chaque vault
   configuré (`--vault` seul pour un vault unique). Cela retire son entrée de `backup.json`. Les
   archives, copies locales comprises, restent où elles sont.
2. Installe l'ancienne version et relance `datacron backup configure`.

L'ancienne version ne connaît pas les archives écrites avant : elle ne les purge ni ne les liste.

## Restaurer après une perte

Dans le panneau : arrête tes clients IA, puis suis
[Retrouver tes notes depuis une copie](#retrouver-tes-notes-depuis-une-copie).

En ligne de commande :

1. Arrête tes clients IA.
2. Importe l'archive complète la plus récente dans de nouveaux dossiers vides.
3. Fais pointer les clients sur eux, comme à l'étape 5 du changement d'ordinateur.
