# Documentation Datacron

**Français** | [English](../en/index.md)

Point d'entrée de toute la documentation. Datacron donne à ton assistant IA une mémoire qui
dure d'une conversation à l'autre : il enregistre les décisions, les personnes et les faits de
tes projets dans de simples notes Markdown sur ton ordinateur, les retrouve quand tu le demandes,
et te laisse voir et annuler tout ce qu'il a écrit. C'est un serveur MCP local qui interroge et
maintient un vault Markdown depuis Claude, sans envoyer le vault complet dans le contexte.

## Démarrer

| Document | Pour quoi |
|---|---|
| [Installer sous Windows (commence ici)](installation-windows.md) | Installeur `Datacron-Setup.exe` : double-clic, sans Python, enregistrement automatique des clients, raccourci `Datacron Companion`, réinstallation, silencieux, désinstallation. |
| [Guide utilisateur](user-guide.md) | Usage quotidien depuis ton assistant : recherche, lecture, écriture, supervision, métadonnées de provenance (`source_vault`, `writable`) et exemples de demandes. |
| [Sauvegarde, export et import](backup-and-transfer.md) | Dans le panneau (**Datacron Companion**) : la copie d'urgence sur une clé USB, la copie verrouillée pour internet ou une clé, retrouver ses notes, choisir où vont les sauvegardes. En ligne de commande : `datacron export`, `import` et `backup`. Aussi le contenu des archives, les destinations, la planification, la rétention et la restauration. |
| [Questions fréquentes](faq.md) | Correctifs par symptôme pour le choix du vault, l'écriture, les clients, la fraîcheur de l'index, reset, la désinstallation et les logs. |
| [README](../../README.fr.md) | Vue d'ensemble, capacités, mesures actuelles. |
| [Guide d'installation et de configuration](setup.md) | Installer, initialiser un vault (Single-Vault, Dual-Vault ou Multi-Vault), brancher les clients MCP, lancer `datacron companion`, exécuter `migrate-memory`, `graph-health`, `compact-memory` et `config get/set`. |
| [Utiliser Datacron avec Ollama](ollama.md) | Relier Ollama au serveur MCP stdio de Datacron avec un pont explicite et des limites de preuve documentées. |
| [Discipline mémoire](memory-discipline.md) | Initialisation commune, fiches personnes, suivi sourcé et diagnostic des clients. |
| [Profil d'outils essentiel](essential-profile.md) | La surface de 5 outils (`remember`, `recall`, `what_changed`, `get_note`, `get_health`), choisie avec `DATACRON_TOOL_PROFILE` ou `datacron setup --tool-profile`. |

## Comprendre le fonctionnement

| Document | Pour quoi |
|---|---|
| [Conventions du vault (SPEC)](spec.md) | Contrat vault : sidecar `.datacron/`, frontmatter, modèle de confiance, wikilinks, chunks, audit, versioning. |
| [Organisation du vault](organization.md) | Bloc `organization` de `VAULT.yaml` : tags, dossiers, gabarits de nom, plafonds de taille, et `datacron reorganize` qui mesure l'écart en lecture seule. |
| [Runbooks](runbooks.md) | Un runbook par projet dans le vault runbooks (`DATACRON_RUNBOOK_VAULT`), créé depuis le gabarit `runbooks` de `VAULT.yaml` et rempli par `runbook_capture`. |
| [Architecture et surface publique](architecture.md) | Architecture technique et surface exposée. |
| [Contrat de fraîcheur v1](freshness-contract-v1.md) | Garanties de fraîcheur de l'index. |

## Sécurité, intégrité, exploitation

| Document | Pour quoi |
|---|---|
| [Frontière de sécurité](security-boundary.md) | Confinement lecture/écriture, plafonds verrouillés `policy.yaml`, `block_secret_writes`, garanties, modèle de menace local. |
| [Scrubber d'intégrité](integrity-scrubber.md) | Détection de corruption silencieuse, sentinelles, passes de scrub. |
| [Santé opérationnelle et durabilité](operational-health.md) | Mode lecture seule certifié, politique de durabilité, `get_health`, `doctor`, `stats`, `scan-secrets`, `check`. |
| [Guide d'adoption en entreprise](enterprise-adoption.md) | Profils de déploiement (`enterprise-readonly`, `team-runbook`), `policy`/`template`, `doctor --support-bundle`, `stats`, `scan-secrets`, `check`, `audit export` et gabarit de gouvernance. |

## Travailler au quotidien

| Document | Pour quoi |
|---|---|
| [Parcours quotidiens et validation mesurée](daily-workflows.md) | Orientation de session, suivi sourcé, progression des écritures et parcours d'archivage, avec la preuve mesurée derrière chacun. |
| [Lire et réorganiser les sections d'une note](note-sections.md) | Sélectionner, déplacer, renommer et supprimer des sections depuis le plan des titres ; configurer les sections lues par une session. |
| [Lire ses notes sans connexion](human-library.md) | Préparer une bibliothèque Markdown navigable du vault pour Obsidian ou un explorateur de fichiers, la réviser, puis appliquer son manifeste. |

## Référence

| Document | Pour quoi |
|---|---|
| [Écritures fiables et qualité de recherche](improvements.md) | Rejeu des écritures ordinaires par `request_id`, contrats d'indexation et mesures de qualité de recherche. |
| [Propositions de contradiction complètes](contradiction-proposals.md) | Comment une proposition de contradiction reste complète dans son budget, avec références sourcées datées et preuves en sandbox. |
| [Stockage et présentation des suivis](follow-up-storage.md) | Ce que `prepare_follow_up` stocke et comment `get_follow_up` le présente. |
| [Champs audités du frontmatter](frontmatter-audit.md) | Les champs de cycle de vie qu'une écriture de frontmatter enregistre dans le journal d'opérations. |
| [Durée de validité des tokens de proposition](proposal-token-lifetime.md) | Un token de proposition `cs2:` porte une date de proposition, pas une durée de vie. |

## Notes de version

| Document | Pour quoi |
|---|---|
| [Datacron 2026.0913.02 : bibliothèque hors ligne](offline-library-release-notes.md) | La version qui a ajouté la bibliothèque Markdown locale. |
| [Datacron 2026.0910.02 : correctifs du test de surface](surface-fixes-release-notes.md) | Les fils de titres aux vrais niveaux Markdown et la réindexation qu'ils imposent. |
