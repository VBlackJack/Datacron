# Guide d'adoption en entreprise

**Français** | [English](../en/enterprise-adoption.md)

Ce guide décrit comment les équipes d'ingénierie, de sécurité et de plateforme déploient Datacron dans une organisation sans exposer de notes confidentielles, sans alourdir les postes et sans modifier les dépôts Markdown existants.

## Sécurité locale par défaut et zéro cloud

Datacron s'exécute comme un processus MCP stdio purement local, sans télémétrie sortante, sans base distante et sans service réseau permanent :

- **Listes d'autorisation strictes en lecture et écriture** : `DATACRON_READ_PATHS` et `DATACRON_WRITE_PATHS` confinent chaque outil à des dossiers explicites. `excluded_folders` masque les répertoires sensibles à la recherche, aux listes et à `get_note`.
- **Mode lecture seule certifié (`DATACRON_READ_ONLY=true`)** : retire tous les outils d'écriture dès l'enregistrement au démarrage, adapté aux pilotes d'audit et de consultation documentaire.
- **Politique système verrouillée (`policy.yaml`)** : un administrateur dépose un fichier de politique dans un dossier commun à toute la machine :
  - Windows : `%ProgramData%\Datacron\policy.yaml` (Datacron localise lui-même le vrai dossier ProgramData ; les variables d'environnement de l'utilisateur ne peuvent pas le rediriger)
  - macOS : `/Library/Application Support/Datacron/policy.yaml`
  - Linux : `/etc/datacron/policy.yaml`

  Protège le fichier et son dossier pour que seuls les administrateurs puissent les modifier : Datacron lit le fichier mais ne vérifie pas qui en est propriétaire. `DATACRON_POLICY_FILE` peut désigner un second fichier de politique ; quand les deux existent, la valeur la plus stricte de chaque champ l'emporte.

  La politique fixe des plafonds qu'aucun réglage utilisateur ne peut assouplir : `force_read_only`, `forbid_disable_secret_redaction`, `required_redact_secrets`, `require_strict_durability`, `block_secret_writes`, `allowed_tool_profiles`, `allowed_write_roots` (qui borne aussi `runbook_capture`) et `extra_secret_redaction_patterns`. Ils s'appliquent au serveur MCP, au Companion, à `setup`, `glossary import`, `compact-memory` et `migrate-memory`. Datacron refuse de démarrer avec un fichier de politique mal formé, contenant une expression régulière dangereuse ou placé derrière un lien symbolique, plutôt que de l'ignorer. Vérifie un fichier avant de le déployer avec `datacron policy validate <fichier>` ; `datacron policy show` affiche la politique active et `datacron policy schema` son schéma JSON.
- **Expurgation des secrets** : les identifiants probables (jetons cloud et d'API, webhooks, clés privées et secrets `clé: valeur`) sont remplacés par `[REDACTED]` dans la sortie de `search_text`, `search_regex`, `get_note`, `recall`, `scan-secrets` et `check`. Les fichiers sur disque ne sont pas modifiés.
- **Garde d'écriture des secrets (optionnelle)** : avec `DATACRON_BLOCK_SECRET_WRITES=true`, ou `block_secret_writes: true` dans `policy.yaml`, une écriture est refusée quand la note qu'elle produit contient un identifiant à haute confiance que la note ne contenait pas avant. Les secrets déjà présents dans une note ne bloquent pas les écritures suivantes et les valeurs fictives sont ignorées. Les cas particuliers (manifestes d'organisation, `runbook_capture`) sont décrits dans la frontière de sécurité.
- **Historique exact et audit** : chaque modification qu'apporte Datacron à une note existante conserve les octets précédents dans `.datacron/history/` (avec le `history_mode: full` par défaut, pendant `history_retention_days`) et est enregistrée dans `.datacron/oplog/`. Une écriture est refusée si la note a changé depuis le `expected_hash` de l'appelant (obligatoire pour les modifications de préambule) ou depuis la dernière écriture enregistrée par Datacron. Les modifications faites hors de Datacron ne sont pas enregistrées. `DATACRON_DURABILITY=strict` ajoute une garantie : les écritures sont refusées quand le système de fichiers ne peut pas confirmer un vidage durable du répertoire.

Voir [Frontière de sécurité](security-boundary.md) pour les règles complètes et [Santé opérationnelle et durabilité](operational-health.md) pour la durabilité et la lecture seule.

## Profils de déploiement recommandés

Choisir la topologie et le preset adaptés à la politique de l'équipe :

| Cas d'usage | Topologie recommandée | Commande d'installation |
|---|---|---|
| Pilote de consultation documentaire (lecture seule) | Dual-Vault avec `--scope user`, pour ne pas modifier le dossier de docs partagé (le Single-Vault y ajoute `.datacron/`, et le `--scope both` par défaut y écrit des fichiers de configuration client) | `datacron setup --vault /chemin/docs --memory-vault /chemin/memoire-datacron --preset enterprise-readonly --client all --scope user --yes` |
| Équipe d'ingénierie partageant des runbooks sous Git | Dépôt partagé + durabilité stricte + `runbook_capture` (en Single-Vault, le setup ajoute `.datacron/`, `_memory/`, `_drafts/`, `_journal/` et `_runbooks/` à ce dépôt) | `datacron setup --vault /chemin/vault --preset team-runbook --client all --yes` |
| Poste développeur avec docs d'équipe + mémoire personnelle | Dual-Vault (`--vault /chemin/docs-equipe --memory-vault /chemin/memoire-perso`) | `datacron setup --vault /chemin/docs-equipe --memory-vault /chemin/memoire-perso --enable-write --durability strict --yes` |

Les vaults sans convention préalable (sans `.datacron/VAULT.yaml`) fonctionnent immédiatement : `datacron status` compte les notes en lecture seule, `datacron reorganize --dry-run --freshness-days 30` contrôle la fraîcheur et `remember` écrit des notes datées directement dans le premier dossier admis de `DATACRON_WRITE_PATHS`.

Sous Windows, l'installeur graphique (`Datacron-Setup.exe`) expose également les presets `enterprise-readonly` et `team-runbook` en mode interactif et silencieux (`/PRESET=enterprise-readonly` ou `/PRESET=team-runbook`).

### Gabarits d'équipe partageables (`--from-template`) et glossaires

Standardiser le déploiement des postes en versionnant un gabarit YAML dans Git (`datacron setup --vault C:\chemin\vault --from-template team-template.yaml --client all --yes`) :

```yaml
template_version: 1
name: Core Operations
preset: team-runbook
excluded_folders:
  - .git
  - _archive
  - _scratch
archive_tags:
  - status/retired
query_expansion:
  slo:
    - service level objective
organization:
  scope: _memory
  tags:
    placement_namespace: kind
  rules:
    - tag: kind/runbook
      folder: _memory/runbooks
      review_after_days: 60
```

Les acronymes internes, expressions multi-mots ou avec trait d'union, variantes accentuées et synonymes métiers s'importent aussi de façon incrémentale depuis un fichier CSV (avec ou sans BOM UTF-8), YAML ou JSON dans `query_expansion` sous validation stricte des chaînes et protection CAS. Les gabarits d'équipe refusent les options contradictoires (`read_only` combiné à `enable_write` ou conflit de preset) et se valident en CI avant déploiement (`datacron template validate <fichier>` et `datacron template schema`), tandis que `datacron setup --single-vault` ramène proprement un Dual-Vault en Single-Vault :

```powershell
datacron glossary import .\glossary.csv --vault C:\chemin\vers\vault --dry-run
datacron glossary import .\glossary.csv --vault C:\chemin\vers\vault
datacron template validate .\team-template.yaml --json
datacron policy validate .\policy.yaml --json
```

Un import de glossaire réécrit `VAULT.yaml` sans ses commentaires. Quand le fichier en contient, il
est d'abord copié à côté sous le nom `VAULT.yaml.datacron-backup` (les copies suivantes portent une
date) et la commande nomme la copie (`previous_copy` avec `--json`). `--dry-run` n'écrit rien, et un
import qui ne change rien laisse le fichier tel quel.

## Évaluation rapide et diagnostic de parc

Essayer Datacron sans risque avant de brancher un dépôt réel, puis contrôler chaque poste ou dépôt CI en lecture seule :

```powershell
# 1. Exécuter une démonstration en 4 étapes dans un vault d'exemple temporaire (écriture, expurgation, audit, restauration), supprimé ensuite
datacron demo

# 2. Contrôler vault, index, frontières d'écriture, politique système et instructions des clients, en lecture seule
#    (un policy.yaml invalide est signalé comme une erreur, sans plantage)
datacron doctor --vault C:\chemin\vers\vault --json

# 3. Produire un bundle de support à joindre à un ticket : secrets expurgés, racines locales et
#    nom d'utilisateur remplacés par des marqueurs, autres chemins et noms d'acteurs remplacés
#    par des hashs courts, aucun contenu de note
datacron doctor --vault C:\chemin\vers\vault --support-bundle support-bundle.json

# 4. Détecter les secrets exposés, ou exécuter tous les contrôles CI (code de sortie 1 si une porte échoue ou si une note est illisible)
datacron scan-secrets --vault C:\chemin\vers\vault --format sarif
datacron check --vault C:\chemin\vers\vault --format sarif --strict

# 5. Mesures locales d'adoption, de fraîcheur et de chaîne d'audit (rien n'est envoyé)
datacron stats --vault C:\chemin\vers\vault --json

# 6. Exporter la piste d'audit pour une revue de conformité (sans contenu de note, secrets expurgés, CSV sûr dans un tableur)
datacron audit export --vault C:\chemin\vers\vault --format csv --output audit-trail.csv
```

Le bundle de support est pseudonymisé plutôt qu'anonyme : ses marqueurs sont pseudonymisés avec
une clé aléatoire générée pour chaque bundle et jamais écrite dedans. Les marqueurs ne sont
comparables qu'à l'intérieur d'un même bundle : un lecteur ne peut pas confirmer un chemin
deviné, et les identifiants de chemin, d'acteur et de vault ne peuvent pas être rapprochés d'un
bundle à l'autre. La version de Datacron, la plateforme, la version de Python et les comptes de
notes restent en clair. Relis-le avant
de le partager hors de ton organisation.

Datacron Companion (`datacron companion`) affiche les mêmes diagnostics dans son onglet **Diagnostics** : un verdict, puis la liste **À faire**, qui nomme la page et le bouton à utiliser quand le panneau peut faire la réparation et donne une commande sinon, et les vérifications réussies dans une liste repliée. L'onglet montre aussi la version installée, un lien vers la plus récente et un panneau **Chiffres de ce vault**. Le Companion propose les boutons **Exporter l'audit (JSON)** et **Exporter l'audit (CSV)** dans l'onglet **Historique & Audit**. Pour Claude Desktop et Cursor, le panneau affiche le contrôle du protocole mémoire comme **À faire à la main**, parce que Datacron ne peut pas vérifier la ligne que tu colles toi-même ; `datacron doctor` peut encore montrer ce contrôle comme réussi.

## Gouvernance, fraîcheur et audit temporel

Les équipes gardent une base de connaissances fiable dans la durée grâce à trois mécanismes :

- **Fenêtres de revérification par type (`review_after_days`)** : `search_text`, `recall`, `session_context` et `get_note` joignent un verdict `freshness` (`fresh`, `stale`, `unverified`, `invalid`) afin de revérifier une procédure ancienne avant usage.
- **Lecture temporelle (`get_note(as_of=...)`)** : consulter l'état exact d'une note à une date ou un horodatage UTC donné depuis `.datacron/history/` (avec isolation par ULID sur chemins réutilisés, lecture de notes supprimées, conservation des `#tags` en ligne et repli sur la note courante pour la dernière version), avec les mêmes garanties de rédaction, confinement et sandbox que la lecture courante.
- **Supervision humaine (`datacron companion`)** : passer en revue les changements non relus par auteur, lire le texte de chaque changement (le diff unifié est sous **Détails techniques**), et utiliser **Restaurer l'état antérieur**, qui demande une confirmation et remet les octets exacts d'avant.

## Gabarit d'instructions réutilisable par équipe

Les équipes déployant des instructions clients MCP peuvent adapter ce bloc générique dans leurs fichiers d'instructions :

```markdown
## Règles du vault de connaissances (Datacron)
- Chercher avant de répondre (`search_text`, `recall` ou `list_notes`), puis lire les sources complètes avec `get_note`.
- Si `freshness` vaut `stale`, `unverified` ou `invalid`, revérifier la source primaire avant de s'y fier et mettre à jour `last_verified`.
- Conserver les faits confirmés et les mises à jour de runbook dans les dossiers approuvés ; ne jamais persister de secret ni d'hypothèse non vérifiée.
- Utiliser `get_note(as_of=...)` pour analyser un incident passé ou comparer un état historique.
```

## Voir aussi

- [Guide d'installation et de configuration](setup.md)
- [Guide utilisateur](user-guide.md)
- [Runbooks](runbooks.md)
- [Frontière de sécurité](security-boundary.md)
