# Guide d'adoption en entreprise

**Français** | [English](../en/enterprise-adoption.md)

Ce guide décrit comment les équipes d'ingénierie, de sécurité et de plateforme déploient Datacron dans une organisation sans exposer de notes confidentielles, sans alourdir les postes et sans modifier les dépôts Markdown existants.

## Sécurité locale par défaut et zéro cloud

Datacron s'exécute comme un processus MCP stdio purement local, sans télémétrie sortante, sans base distante et sans service réseau permanent :

- **Listes d'autorisation strictes en lecture et écriture** : `DATACRON_READ_PATHS` et `DATACRON_WRITE_PATHS` confinent chaque outil à des dossiers explicites. `excluded_folders` masque les répertoires sensibles à la recherche, aux listes et à `get_note`.
- **Mode lecture seule certifié (`DATACRON_READ_ONLY=true`)** : retire tous les outils d'écriture dès l'enregistrement au démarrage, adapté aux pilotes d'audit et de consultation documentaire.
- **Rédaction des secrets à la lecture** : les identifiants et secrets détectés par `SecretRedactor` sont remplacés par `[REDACTED]` dans `search_text`, `search_regex`, `get_note` et `recall`, sans modifier les fichiers sur disque.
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

## Évaluation rapide et diagnostic de parc

Valider Datacron sans risque en 90 secondes avant de brancher un dépôt réel, puis contrôler chaque poste en lecture seule :

```powershell
# 1. Exécuter une démonstration autonome en 4 étapes dans un sandbox isolé
datacron demo

# 2. Contrôler en lecture seule la santé du vault, des frontières, de l'index et des clients
datacron doctor --vault C:\chemin\vers\vault --json

# 3. Exporter les journaux d'audit assainis (JSON ou CSV, sans corps des notes)
datacron audit export --vault C:\chemin\vers\vault --format csv --output audit-trail.csv
```

## Gouvernance, fraîcheur et audit temporel

Les équipes gardent une base de connaissances fiable dans la durée grâce à trois mécanismes :

- **Fenêtres de revérification par type (`review_after_days`)** : `search_text`, `recall`, `session_context` et `get_note` joignent un verdict `freshness` (`fresh`, `stale`, `unverified`, `invalid`) afin de revérifier une procédure ancienne avant usage.
- **Lecture temporelle (`get_note(as_of=...)`)** : consulter l'état exact d'une note à une date ou un horodatage UTC donné depuis `.datacron/history/`, avec les mêmes garanties de rédaction, confinement et sandbox que la lecture courante.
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
