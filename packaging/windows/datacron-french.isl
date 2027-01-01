; Copyright 2026 Julien Bombled
;
; Licensed under the Apache License, Version 2.0 (the "License");
; you may not use this file except in compliance with the License.
; You may obtain a copy of the License at
;
;     http://www.apache.org/licenses/LICENSE-2.0
;
; Unless required by applicable law or agreed to in writing, software
; distributed under the License is distributed on an "AS IS" BASIS,
; WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
; See the License for the specific language governing permissions and
; limitations under the License.

; French messages of the installer. They live here, in UTF-8 without a byte order
; mark, because the .iss stays pure ASCII; a name carries no language prefix.

[Messages]
FinishedLabel=Datacron est prêt. Fermez complètement votre assistant IA, puis rouvrez-le.%n%nLe panneau de contrôle est dans le menu Démarrer : Datacron Companion.
ApplicationsFound=Datacron est en cours d'utilisation : par votre assistant IA, son panneau de contrôle ou une sauvegarde en cours. Il doit être fermé pour être mis à jour. Vos notes ne risquent rien. Rouvrez votre assistant IA après l'installation.
ConfirmUninstall=Retirer %1 de cet ordinateur ? Vos notes, leur historique et vos sauvegardes restent où ils sont. La sauvegarde programmée, si vous en avez créé une, s'arrête.
UninstalledAll=%1 a été retiré. Vos notes sont toujours dans leur dossier.
UninstalledMost=%1 a été retiré, mais certains fichiers n'ont pas pu être supprimés : vous pouvez les supprimer à la main. Vos notes sont toujours dans leur dossier.
FinishedLabelNoIcons=Datacron est prêt. Fermez complètement votre assistant IA, puis rouvrez-le.%n%nLe panneau de contrôle est dans le menu Démarrer : Datacron Companion.
ApplicationsFound2=Datacron est en cours d'utilisation : par votre assistant IA, son panneau de contrôle ou une sauvegarde en cours. Il doit être fermé pour être mis à jour. Vos notes ne risquent rien. Rouvrez votre assistant IA après l'installation.

[CustomMessages]
ReinstallCaption=Configuration Datacron existante
ReinstallDescription=Choisissez ce que cette installation doit faire des réglages que Datacron a déjà.
ReinstallSubCaption=Garder n'efface aucun des réglages que Datacron conserve pour vos notes. Réinitialiser les efface, y compris vos synonymes et vos règles de dossiers, et repart des réglages par défaut. Vos notes restent inchangées dans les deux cas.
KeepConfig=Garder ma configuration Datacron actuelle (recommandé)
ResetConfig=Réinitialiser ces réglages (valeurs par défaut)
VaultPageCaption=Où sont vos notes ?
VaultPageDescription=Choisissez le dossier de vos notes.
VaultPageSubCaption=Vous avez déjà des notes (Obsidian, fichiers .md) ? Choisissez leur dossier : Datacron ne les modifie pas, mais peut y ajouter ses propres dossiers (.datacron, et _memory, _drafts, _journal si vous autorisez l'écriture). Pas encore de notes ? Gardez le dossier proposé. Les deux cases de dossier ci-dessous sont facultatives. À la première installation, les laisser décochées garde tout dans ce seul dossier.
PrimaryVaultLabel=Dossier de vos notes :
MemoryCheck=Garder la mémoire dans un dossier séparé
MemoryPageCaption=Dossier de la mémoire
MemoryPageDescription=Choisissez où Datacron garde sa mémoire.
MemoryPageSubCaption=Datacron y garde sa mémoire (_memory). Vos notes restent dans leur propre dossier. Choisissez un dossier en dehors du dossier des notes.
MemoryVaultLabel=Dossier de la mémoire :
RunbookCheck=Utiliser un dossier de runbooks dédié
RunbookPageCaption=Dossier des runbooks
RunbookPageDescription=Choisissez où vivent vos runbooks.
RunbookPageSubCaption=Choisissez un dossier dans le dossier des notes, ou _runbooks dans le dossier de la mémoire. Sans dossier dédié, les runbooks vont dans _runbooks à côté de _memory.
RunbookVaultLabel=Dossier des runbooks :
FolderProfileRoot=Choisissez un dossier précis, pas tout votre dossier utilisateur.
MemoryOverlap=Le dossier de la mémoire doit être en dehors du dossier des notes.%n%nNotes : %1%nMémoire : %2
RunbookOutside=Le dossier des runbooks doit être dans le dossier des notes, ou être _runbooks dans le dossier de la mémoire ou un dossier en dessous.%n%nRunbooks : %1%nNotes : %2%nMémoire : %3
RunbookOutsideNotes=Le dossier des runbooks doit être dans le dossier des notes. Pour le placer dans un dossier de mémoire séparé, cochez la case de la mémoire sur la première page.%n%nRunbooks : %1%nNotes : %2
RunbookReserved=Datacron ne peut pas servir des runbooks depuis ce dossier. Choisissez-en un autre : ni .git ni un dossier d'export Confluence et, avec une mémoire séparée, ni _memory ni _runbooks dans le dossier des notes.%n%nRunbooks : %1
IndexNow=Indexer mes notes maintenant (recommandé)
WritePageCaption=Autoriser l'écriture de notes
WritePageDescription=Choisissez si vos assistants IA peuvent créer des notes.
WriteIntro=Vos assistants IA peuvent lire vos notes. Cochez la première case pour qu'ils puissent aussi en créer et les mettre à jour, uniquement dans _memory, _drafts et _journal (et le dossier des runbooks, si vous en utilisez un).
WriteBoxCurrent=La case montre l'autorisation actuelle quand Datacron peut la lire, sinon votre dernier choix ici. La laisser telle quelle conserve l'autorisation ; la décocher la retire.
WriteFolderChanging=Vous changez de dossier de notes : cochez la case pour autoriser l'écriture dans le nouveau.
WriteFolderKeepTicked=Vous changez de dossier de notes : laissez la case cochée pour autoriser l'écriture dans le nouveau.
WritePolicyMayRefuse=Une règle de cet ordinateur peut le refuser.
WritePermissionsDiffer=Vos assistants IA n'ont pas tous la même autorisation aujourd'hui.
WritePermissionsKept=Laisser la case telle quelle n'en change aucune ; la modifier s'applique à tous.
EnableWriteTools=Autoriser mes assistants IA à écrire des notes (dans 3 sous-dossiers dédiés uniquement)
MachineWideWrite=Retenir cette autorisation pour les assistants IA installés plus tard
VaultRequiredSilent=/VAULT=<chemin> est obligatoire pour une installation silencieuse de Datacron.
VaultQuoteRejected=Le chemin du vault ne doit pas contenir de guillemet double ; un tel chemin ne peut pas être transmis sans risque à une ligne de commande.
SetupFailed=Datacron a été installé, mais la configuration automatique n'est pas allée au bout. Fermez complètement vos assistants IA, puis relancez cet installeur.
SetupLogLocation=Journal d'installation : %1
SetupRefused=Rien n'a été installé. Corrigez le problème ci-dessus, puis relancez l'installeur.
ProgramRejected=Le nouveau programme Datacron n'a pas été installé en entier, ou ne démarre pas. L'installation n'est pas allée au bout.
ProgramRejectedNext=Fermez complètement vos assistants IA, puis relancez cet installeur sans ignorer aucun fichier. Un antivirus en bloque peut-être un.
SetupOutputTail=Dernières lignes rapportées par datacron :
OpenCompanion=Ouvrir Datacron Companion
PathFailed=Datacron n'a pas pu ajouter son dossier d'application au PATH utilisateur.
DirectoryFailed=Datacron n'a pas pu créer le dossier de vault sélectionné :
RegistryFailed=Datacron n'a pas pu mémoriser le vault pour la réinstallation et la désinstallation.
ProbeCaption=Vérification du dossier utilisé par vos assistants IA
ProbeDescription=Datacron ne fait que lire leur configuration.
ProbeQuestion=Vos assistants IA utilisent %1, et non %2.%n%nGarder %1 ?
ProbeMemoryQuestion=Vos assistants IA gardent leur mémoire dans %1, et non dans %2.%n%nGarder %1 ?
ReadOnlyQuestion=Vos assistants sont en lecture seule. Les autoriser à écrire des notes ?
ReadOnlyKept=Vos assistants sont toujours en lecture seule : l'enregistrement de notes reste bloqué.
ReadyNotes=Vos notes :
ReadyMemory=Dossier de la mémoire :
ReadyRunbooks=Dossier des runbooks :
ReadyWriteYes=Les assistants IA peuvent écrire : oui
ReadyWriteNewFolder=Les assistants IA peuvent écrire : oui, dans le nouveau dossier
ReadyWriteNo=Les assistants IA peuvent écrire : non
ReadyWriteUnchanged=Les assistants IA peuvent écrire : inchangé
ReadyWriteNotAllowedYet=Les assistants IA peuvent écrire : non, sauf si vous l'aviez déjà autorisé dans ce dossier
ReadyWriteReadOnly=Les assistants IA peuvent écrire : non (mode lecture seule)
ReadyReset=Vos synonymes et vos règles de dossiers seront effacés. Vos notes restent.
WriteEnvRemoved=L'autorisation d'écriture retenue pour les assistants IA installés plus tard désignait l'ancien dossier de notes : elle a été retirée.
ResetFailed=La réinitialisation ou la configuration n'est pas allée au bout. La raison est ci-dessous. Si un fichier est utilisé, fermez vos assistants IA et relancez l'installeur.
UnregisterFailed=Datacron a signalé une erreur pendant le retrait de ses entrées de vos assistants IA. L'opération continue ; vérifiez les réglages de vos assistants IA.
UnregisterNotRun=Datacron n'a pas pu être lancé pour retirer ses entrées de vos assistants IA : elles n'ont pas été retirées. L'opération continue ; vérifiez les réglages de vos assistants IA.
OldFilesNotRemoved=Datacron n'a pas pu être lancé pour nettoyer l'ancien dossier de notes : d'anciens fichiers de Datacron peuvent y rester : %1
OldFilesCleanupFailed=Datacron a signalé une erreur pendant le nettoyage de l'ancien dossier de notes : d'anciens fichiers de Datacron peuvent y rester : %1
ProtocolRemoveNotRun=Datacron n'a pas pu être lancé pour retirer ses blocs d'instructions mémoire : ils n'ont pas été retirés. L'opération continue ; vérifiez les réglages de vos assistants IA.
ProtocolFailed=Datacron est configuré, mais ses instructions mémoire n'ont pas pu être écrites pour tous les assistants IA. Pour les ajouter plus tard, lancez "datacron protocol install --client all".
ProtocolRemoveFailed=Datacron a signalé une erreur pendant le retrait des blocs d'instructions mémoire. L'opération continue ; vérifiez les réglages de vos assistants IA.
SetupStartFailed=Impossible de lancer datacron.exe.
SetupExitCode=datacron setup a retourné le code de sortie %1.
WriteSwitchConflict=/ENABLEWRITE et /DISABLEWRITE ne peuvent pas être combinés.
SingleVaultConflict=/SINGLEVAULT et /MEMORYVAULT= ne peuvent pas être combinés.
PresetPageCaption=Type d'utilisation
PresetPageDescription=La plupart des personnes gardent le premier choix.
PresetPageSubCaption=Si vous installez pour vous-même, gardez le premier choix : la page suivante demande si vos assistants IA peuvent écrire. Les deux autres sont destinés aux entreprises et aux équipes ; ils enregistrent les modifications de façon plus durable.
PresetCustom=Standard (recommandé pour la plupart des personnes)
PresetEnterpriseReadOnly=Entreprise, lecture seule (Enterprise Read-Only) : les assistants n'écrivent jamais
PresetTeamRunbook=Équipe (Team Runbook) : runbooks partagés, écriture autorisée
PresetInvalidSilent=Valeur /PRESET= inconnue. Valeurs attendues : 'enterprise-readonly' ou 'team-runbook'.
PresetWriteConflict=/PRESET=enterprise-readonly ne peut pas être combiné avec /ENABLEWRITE ou /MACHINEWIDEWRITE.
PresetRunbookWriteConflict=/PRESET=team-runbook ne peut pas être combiné avec /DISABLEWRITE.
PresetReadOnlyRunbookDrop=Le dossier des runbooks saisi sera ignoré : une installation d'entreprise en lecture seule n'utilise pas de runbooks. Continuer avec ce type d'utilisation ?
PresetReadOnlyRunbookConflict=/PRESET=enterprise-readonly ne peut pas être combiné avec /RUNBOOKVAULT=. Le preset Enterprise Read-Only n'utilise pas de dossier de runbooks.
WriteStillWaiting=Vous l'avez demandé avant qu'un assistant IA soit installé : laissez la case cochée pour l'autoriser maintenant.
FirstInstallNoMemory=Tant que l'écriture n'est pas autorisée, Datacron ne retient rien d'une conversation à l'autre.
ProgressNotes=Connexion de vos assistants IA et lecture de vos notes. Cela peut prendre plusieurs minutes.
ProgressConnect=Connexion de vos assistants IA.
ProgressInstructions=Écriture des instructions mémoire pour vos assistants IA.
MemoryHidden=Vos assistants IA ne voient pas certaines notes mémoire écrites auparavant : elles ne sont pas dans le dossier de mémoire qu'ils utilisent. Rien n'a été supprimé. Le journal d'installation nomme les dossiers : %1
FinishedFailed=Datacron est installé, mais sa configuration n'est pas allée au bout. Fermez complètement vos assistants IA, puis relancez cet installeur.
FinishedProgramRejected=Le nouveau programme Datacron n'a pas pu être installé. Fermez complètement vos assistants IA, puis relancez cet installeur sans ignorer aucun fichier.
FinishedNoAssistant=Datacron est installé, mais aucun assistant IA n'a été trouvé sur cet ordinateur. Installez-en un, puis reliez-le dans Datacron Companion, sur la page Clients MCP.
FinishedNoInstructions=Fermez complètement votre assistant IA, puis rouvrez-le.%n%nLes instructions mémoire n'ont pas pu être écrites pour tous les assistants. Pour les ajouter, lancez "datacron protocol install --client all".
CloseBeforeRemoval=Datacron est encore en cours d'exécution. Fermez vos assistants IA et le panneau de contrôle de Datacron, puis cliquez sur OK. S'ils restent ouverts, certains fichiers peuvent rester sur cet ordinateur.
