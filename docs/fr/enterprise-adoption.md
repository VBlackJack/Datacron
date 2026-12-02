# Guide d'adoption en entreprise

**Français** | [English](../en/enterprise-adoption.md)

Ce guide décrit comment les équipes d'ingénierie, de sécurité et de plateforme déploient Datacron dans une organisation sans exposer de notes confidentielles, sans alourdir les postes et sans modifier les dépôts Markdown existants.

## Sécurité locale par défaut et zéro cloud

Datacron s'exécute comme un processus MCP stdio purement local, sans télémétrie sortante, sans base distante et sans service réseau permanent :

- **Listes d'autorisation strictes en lecture et écriture** : `DATACRON_READ_PATHS` et `DATACRON_WRITE_PATHS` confinent chaque outil à des dossiers explicites. `excluded_folders` masque les répertoires sensibles à la recherche, aux listes et à `get_note`.
- **Mode lecture seule certifié (`DATACRON_READ_ONLY=true`)** : retire tous les outils d'écriture dès l'enregistrement au démarrage, adapté aux pilotes d'audit et de consultation documentaire.
- **Politique système verrouillée (`policy.yaml`)** : les administrateurs peuvent déployer un fichier de politique OS en lecture seule (`/etc/datacron/policy.yaml` sous Linux, `/Library/Application Support/Datacron/policy.yaml` sous macOS, `%ProgramData%\Datacron\policy.yaml` résolu via Win32 `GetSystemWindowsDirectoryW` et HKLM `ProgramData` sous Windows en ignorant les variables utilisateur `PROGRAMDATA`/`SYSTEMDRIVE`) et le compléter via `DATACRON_POLICY_FILE` (fusion au plafond le plus strict champ par champ) pour imposer des limites non contournables sur `Settings.model_copy`, MCP, Companion, `setup`, `glossary import`, `compact-memory` et `migrate-memory` (`force_read_only`, `forbid_disable_secret_redaction`, `required_redact_secrets`, `require_strict_durability`, `block_secret_writes`, `allowed_tool_profiles`, `allowed_write_roots` y compris `runbook_capture`, et `extra_secret_redaction_patterns` validées). Tout fichier invalide, regex catastrophique ou composant lien symbolique sur un ancêtre quelconque échoue de façon fermée. Valider ou inspecter les politiques avec `datacron policy validate <fichier>`, `datacron policy show` et `datacron policy schema`.
- **Rédaction des secrets à la lecture et garde d'écriture** : les identifiants et secrets détectés par `SecretRedactor` (jetons AWS/GCP/GitHub/OpenAI/Anthropic/HashiCorp Vault/npm/PyPI, webhooks Slack, clés PEM, clés Azure Storage, libellés Markdown et scalaires de bloc YAML) sont remplacés par `[REDACTED]` dans `search_text`, `search_regex`, `get_note`, `recall`, et les sorties `scan-secrets` / `check`, sans modifier les fichiers sur disque. Activer `DATACRON_BLOCK_SECRET_WRITES=true` ou définir `block_secret_writes: true` dans `policy.yaml` pour refuser les écritures unitaires (journalisées ou non), les lots `apply_organization_manifest` et `runbook_capture` (paramètre `source` inclus) dont la note résultante contient un identifiant à haute confiance qu'elle ne contenait pas déjà (exception : la charge d'un manifeste est vérifiée en entier, tout identifiant qu'elle contient refuse donc le lot ; l'assemblage en plusieurs écritures, suppressions comprises, est refusé ; les secrets déjà présents dans une note ne bloquent pas les écritures suivantes ; les valeurs fictives et les libellés de prose sont ignorés).
- **Durabilité compare-and-swap (`DATACRON_DURABILITY=strict`)** : toute écriture vérifie le hash du fichier avant écriture, journalise l'opération dans `.datacron/oplog/` et conserve l'historique exact dans `.datacron/history/`.

Voir [Frontière de sécurité](security-boundary.md) et [Santé opérationnelle et durabilité](operational-health.md) pour le contrat complet.

## Profils de déploiement recommandés

Choisir la topologie et le preset adaptés à la politique de l'équipe :

| Cas d'usage | Topologie recommandée | Commande d'installation |
|---|---|---|
| Pilote de consultation documentaire (lecture seule) | Single-Vault ou Dual-Vault, zéro modification dans les dépôts partagés | `datacron setup --vault /chemin/vault --preset enterprise-readonly --client all --yes` |
| Équipe d'ingénierie partageant des runbooks sous Git | Dépôt partagé + durabilité stricte + `runbook_capture` | `datacron setup --vault /chemin/vault --preset team-runbook --client all --yes` |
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

## Évaluation rapide et diagnostic de parc

Valider Datacron sans risque en 90 secondes avant de brancher un dépôt réel, puis contrôler chaque poste ou dépôt CI en lecture seule :

```powershell
# 1. Exécuter une démonstration autonome en 4 étapes dans un sandbox isolé
datacron demo

# 2. Contrôler en lecture seule la santé du vault, des frontières, de la politique (signale system_policy en erreur même sur policy.yaml invalide) et des clients
datacron doctor --vault C:\chemin\vers\vault --json

# 3. Générer un bundle de diagnostic anonymisé (nettoie secrets, extra vaults, runbook_folder, chemins policy/ripgrep/locaux et noms d'acteurs, écriture atomique)
datacron doctor --vault C:\chemin\vers\vault --support-bundle support-bundle.json

# 4. Détecter les secrets exposés ou exécuter la porte qualité CI (scan_errors en échec fermé code 1 ; URI SARIF encodées RFC 3986)
datacron scan-secrets --vault C:\chemin\vers\vault --format sarif
datacron check --vault C:\chemin\vers\vault --format sarif --fail-on-secrets --fail-on-stale --fail-on-broken-links

# 5. Mesurer localement l'adoption, vault_config_valid/index_error, les compteurs admis et le vrai chain_verified (zéro télémétrie)
datacron stats --vault C:\chemin\vers\vault --json

# 6. Exporter les journaux d'audit en lecture seule (chemins admis, secrets et request_key_hash expurgés, --until YYYY-MM-DD inclusif UTC, chain_verified v1/v2, CSV sûr, écriture atomique)
datacron audit export --vault C:\chemin\vers\vault --format csv --output audit-trail.csv
```

Datacron Companion (`datacron companion`) intègre aussi un onglet **Diagnostics** (`Doctor`) avec une carte **Statistiques & Gouvernance** (`GET /api/stats`) et des boutons **Exporter l'audit (JSON/CSV)** dans l'onglet **Historique & Audit**.

## Gouvernance, fraîcheur et audit temporel

Les équipes gardent une base de connaissances fiable dans la durée grâce à trois mécanismes :

- **Fenêtres de revérification par type (`review_after_days`)** : `search_text`, `recall`, `session_context` et `get_note` joignent un verdict `freshness` (`fresh`, `stale`, `unverified`, `invalid`) afin de revérifier une procédure ancienne avant usage.
- **Lecture temporelle (`get_note(as_of=...)`)** : consulter l'état exact d'une note à une date ou un horodatage UTC donné depuis `.datacron/history/` (avec isolation par ULID sur chemins réutilisés, lecture de notes supprimées, conservation des `#tags` en ligne et repli sur la note courante pour la dernière version), avec les mêmes garanties de rédaction, confinement et sandbox que la lecture courante.
- **Supervision humaine (`datacron companion`)** : passer en revue les écritures par acteur, inspecter les diffs unifiés ou déclencher une restauration atomique en un clic vers les octets exacts d'origine.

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
