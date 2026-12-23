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

[CustomMessages]
ReinstallCaption=Configuration Datacron existante
ReinstallDescription=Choisissez ce que cette installation doit faire avec le vault sélectionné.
ReinstallSubCaption=Garder conserve la configuration et l'index généré. Réinitialiser les supprime avant le setup ; les identités de notes, l'audit, les logs et les fichiers Markdown restent inchangés.
KeepConfig=Garder ma configuration Datacron actuelle (recommandé)
ResetConfig=Réinitialiser la configuration et reconstruire l'index généré
VaultPageCaption=Votre dossier de notes
VaultPageDescription=Choisissez le dossier des notes que Datacron doit servir.
VaultPageSubCaption=Vous pouvez commencer avec un dossier vide et ajouter des notes Markdown plus tard. Les deux cases de dossier ci-dessous sont facultatives. À la première installation, les laisser décochées garde tout dans ce seul dossier.
PrimaryVaultLabel=Dossier du vault de documentation :
MemoryCheck=Garder la mémoire dans un dossier séparé
MemoryPageCaption=Dossier de la mémoire
MemoryPageDescription=Choisissez où Datacron garde sa mémoire.
MemoryPageSubCaption=Datacron y stocke .datacron/ et _memory/ sans toucher à votre dossier de documentation. Choisissez un dossier en dehors du dossier des notes.
MemoryVaultLabel=Dossier du vault mémoire :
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
IndexNow=Indexer ce vault maintenant
WritePageCaption=Autoriser l'écriture de notes
WritePageDescription=Choisissez si vos assistants IA peuvent créer des notes.
WritePageSubCaption=Par défaut, vos assistants IA (Claude, Cursor...) peuvent LIRE vos notes mais jamais les modifier. Cochez la première case pour leur permettre aussi de créer et mettre à jour des notes - uniquement dans trois sous-dossiers dédiés (_memory, _drafts, _journal ; en mode Dual-Vault, _memory est placé dans votre Vault Mémoire). Tout le reste de vos notes reste intouchable. La case montre l'autorisation actuelle quand Datacron peut la lire, sinon le dernier choix fait dans cet installeur ; elle reste décochée si vous gardez des assistants dont les droits diffèrent. La laisser telle quelle conserve l'autorisation actuelle, et décocher une case cochée la retire. Après un changement de dossier de notes, cochez la case pour écrire dans le nouveau.
EnableWriteTools=Autoriser mes assistants IA à écrire des notes (dans 3 sous-dossiers dédiés uniquement)
MachineWideWrite=Retenir cette autorisation pour les assistants IA installés plus tard
VaultRequiredSilent=/VAULT=<chemin> est obligatoire pour une installation silencieuse de Datacron.
VaultQuoteRejected=Le chemin du vault ne doit pas contenir de guillemet double ; un tel chemin ne peut pas être transmis sans risque à une ligne de commande.
SetupFailed=Datacron a été installé, mais la configuration automatique a échoué. Consultez le journal d'installation ci-dessous, corrigez le problème, puis lancez Datacron Setup depuis le menu Démarrer. Le setup retournera un code d'échec.
SetupLogLocation=Journal d'installation : %1
SetupRefused=Rien n'a été installé. Corrigez le problème ci-dessus, puis relancez l'installeur.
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
ResetFailed=Datacron n'a pas pu réinitialiser sa configuration et son index généré. Fermez toutes les applications IA utilisant Datacron, puis relancez l'installeur.
UnregisterFailed=Datacron a signalé une erreur pendant le retrait des entrées des clients MCP. L'opération continue ; vérifiez manuellement les configurations clientes.
UnregisterNotRun=Datacron n'a pas pu être lancé pour retirer ses entrées de vos assistants IA : elles n'ont pas été retirées. L'opération continue ; vérifiez manuellement les configurations clientes.
ProtocolRemoveNotRun=Datacron n'a pas pu être lancé pour retirer ses blocs d'instructions mémoire : ils n'ont pas été retirés. L'opération continue ; vérifiez manuellement les fichiers d'instructions des clients.
ProtocolFailed=Datacron a été enregistré, mais ses instructions mémoire n'ont pas pu être installées dans tous les clients IA détectés. Relancez Datacron Setup ou utilisez "datacron protocol install --client all".
ProtocolRemoveFailed=Datacron a signalé une erreur pendant le retrait des blocs d'instructions mémoire. L'opération continue ; vérifiez manuellement les fichiers d'instructions des clients.
SetupStartFailed=Impossible de lancer datacron.exe.
SetupExitCode=datacron setup a retourné le code de sortie %1.
WriteSwitchConflict=/ENABLEWRITE et /DISABLEWRITE ne peuvent pas être combinés.
SingleVaultConflict=/SINGLEVAULT et /MEMORYVAULT= ne peuvent pas être combinés.
PresetPageCaption=Profil de déploiement (preset optionnel)
PresetPageDescription=Choisissez un preset entreprise optionnel ou gardez une configuration personnalisée.
PresetPageSubCaption=Enterprise Read-Only retire l'écriture et active la durabilité stricte. Team Runbook active la durabilité stricte et les runbooks partagés. Personnalisé permet de régler les droits manuellement.
PresetCustom=Configuration personnalisée (régler les droits à l'étape suivante)
PresetEnterpriseReadOnly=Enterprise Read-Only (lecture seule certifiée, outils essentiels, audit strict)
PresetTeamRunbook=Team Runbook (durabilité stricte, écritures confinées, runbooks partagés)
PresetInvalidSilent=Valeur /PRESET= inconnue. Valeurs attendues : 'enterprise-readonly' ou 'team-runbook'.
PresetWriteConflict=/PRESET=enterprise-readonly ne peut pas être combiné avec /ENABLEWRITE ou /MACHINEWIDEWRITE.
PresetRunbookWriteConflict=/PRESET=team-runbook ne peut pas être combiné avec /DISABLEWRITE.
PresetReadOnlyRunbookDrop=Le dossier des runbooks saisi sera ignoré avec le preset Enterprise Read-Only, qui n'utilise pas de runbooks. Continuer avec ce preset ?
PresetReadOnlyRunbookConflict=/PRESET=enterprise-readonly ne peut pas être combiné avec /RUNBOOKVAULT=. Le preset Enterprise Read-Only n'utilise pas de dossier de runbooks.
