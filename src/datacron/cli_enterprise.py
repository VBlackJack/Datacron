# Copyright 2026 Julien Bombled
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Enterprise, diagnostics, compliance, and CI gate CLI commands."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from datacron.audit_export import (
    audit_records_with_chain_status,
    export_audit_csv,
    export_audit_json,
    parse_audit_timestamp,
)
from datacron.cli_help import MEMORY_VAULT_HELP, VAULT_ROOT_HELP
from datacron.config_contract import ConfigCasConflictError, ConfigValidationError
from datacron.core.operation_log import OperationLogError
from datacron.core.policy import EnterprisePolicy, SystemPolicyError, load_system_policy
from datacron.core.regex_safety import validate_secret_redaction_patterns
from datacron.demo import run_demo
from datacron.doctor import build_support_bundle, run_doctor
from datacron.glossary import GlossaryImportError, import_glossary
from datacron.i18n import t
from datacron.quality_check import run_quality_check
from datacron.secret_scan import scan_vault_secrets
from datacron.stats import compute_vault_stats
from datacron.team_template import TeamTemplate, TeamTemplateError, load_team_template

audit_app = typer.Typer(
    name="audit",
    help=t("cli.audit.help"),
    no_args_is_help=True,
    add_completion=False,
)
glossary_app = typer.Typer(
    name="glossary",
    help=t("cli.glossary.help"),
    no_args_is_help=True,
    add_completion=False,
)
policy_app = typer.Typer(
    name="policy",
    help=t("cli.policy.help"),
    no_args_is_help=True,
    add_completion=False,
)
template_app = typer.Typer(
    name="template",
    help=t("cli.template.help"),
    no_args_is_help=True,
    add_completion=False,
)

VaultOption = Annotated[Path | None, typer.Option("--vault", "-v", help=VAULT_ROOT_HELP)]
MemoryVaultOption = Annotated[Path | None, typer.Option("--memory-vault", help=MEMORY_VAULT_HELP)]
JsonOption = Annotated[bool, typer.Option("--json", help=t("cli.enterprise.opt_json"))]
ExportFormatOption = Annotated[
    str, typer.Option("--format", "-f", help=t("cli.enterprise.opt_export_format"))
]
ScanFormatOption = Annotated[
    str, typer.Option("--format", "-f", help=t("cli.enterprise.opt_scan_format"))
]
AuditSinceOption = Annotated[
    str | None, typer.Option("--since", help=t("cli.enterprise.opt_audit_since"))
]
AuditUntilOption = Annotated[
    str | None, typer.Option("--until", help=t("cli.enterprise.opt_audit_until"))
]
AuditActorOption = Annotated[
    str | None, typer.Option("--actor", help=t("cli.enterprise.opt_audit_actor"))
]
AuditToolOption = Annotated[
    str | None, typer.Option("--tool", help=t("cli.enterprise.opt_audit_tool"))
]
AuditRelPathOption = Annotated[
    str | None, typer.Option("--rel-path", help=t("cli.enterprise.opt_audit_rel_path"))
]
AuditOpOption = Annotated[str | None, typer.Option("--op", help=t("cli.enterprise.opt_audit_op"))]
OutputOption = Annotated[
    Path | None, typer.Option("--output", "-o", help=t("cli.enterprise.opt_output"))
]
SupportBundleOption = Annotated[
    Path | None,
    typer.Option("--support-bundle", help=t("cli.enterprise.opt_support_bundle")),
]
KeepDirOption = Annotated[Path | None, typer.Option("--keep-dir", help=t("cli.demo.keep_dir_help"))]
GlossarySourceArg = Annotated[Path, typer.Argument(help=t("cli.enterprise.opt_glossary_source"))]
GlossaryFormatOption = Annotated[
    str | None, typer.Option("--format", "-f", help=t("cli.enterprise.opt_glossary_format"))
]
GlossaryReplaceOption = Annotated[
    bool, typer.Option("--replace", help=t("cli.enterprise.opt_glossary_replace"))
]
GlossaryDryRunOption = Annotated[
    bool, typer.Option("--dry-run", help=t("cli.enterprise.opt_glossary_dry_run"))
]
FailOnSecretsOption = Annotated[
    bool,
    typer.Option(
        "--fail-on-secrets/--no-fail-on-secrets", help=t("cli.enterprise.opt_fail_secrets")
    ),
]
FailOnStaleOption = Annotated[
    bool, typer.Option("--fail-on-stale", help=t("cli.enterprise.opt_fail_stale"))
]
FailOnBrokenLinksOption = Annotated[
    bool,
    typer.Option("--fail-on-broken-links", help=t("cli.enterprise.opt_fail_broken_links")),
]
StrictOption = Annotated[bool, typer.Option("--strict", help=t("cli.enterprise.opt_strict"))]
PolicyFileArg = Annotated[Path, typer.Argument(help=t("cli.enterprise.arg_policy_file"))]
TemplateFileArg = Annotated[Path, typer.Argument(help=t("cli.enterprise.arg_template_file"))]


@audit_app.command(name="export", help=t("cli.audit.export_help"))
def audit_export(
    vault: VaultOption = None,
    memory_vault: MemoryVaultOption = None,
    output_format: ExportFormatOption = "json",
    since: AuditSinceOption = None,
    until: AuditUntilOption = None,
    actor: AuditActorOption = None,
    tool: AuditToolOption = None,
    rel_path: AuditRelPathOption = None,
    op: AuditOpOption = None,
    output: OutputOption = None,
) -> None:
    """Export sanitized operation-journal records for compliance review."""
    from datacron import cli as root_cli  # noqa: PLC0415

    fmt = output_format.strip().lower()
    if fmt not in {"json", "csv"}:
        root_cli._error(t("cli.enterprise.err_unknown_export_format", fmt=output_format))
    try:
        since_dt = parse_audit_timestamp(since) if since is not None else None
        until_dt = parse_audit_timestamp(until, end_of_day=True) if until is not None else None
    except ValueError as exc:
        root_cli._error(str(exc))

    vault_root, settings = root_cli._bind_cli_vault(vault, memory_vault)
    started = root_cli._log_invocation("audit_export", vault=str(vault_root), format=fmt)
    try:
        records, chain_verified = audit_records_with_chain_status(
            vault_root,
            settings=settings,
            since=since_dt,
            until=until_dt,
            actor=actor,
            tool=tool,
            rel_path=rel_path,
            op=op,
        )
    except (OSError, OperationLogError, ValueError) as exc:
        root_cli._error(str(exc))
    rendered = (
        export_audit_csv(records)
        if fmt == "csv"
        else export_audit_json(vault_root, records, chain_verified=chain_verified)
    )
    if output is not None:
        try:
            resolved_out = root_cli._atomic_write_cli_output(output, rendered)
        except (OSError, ValueError) as exc:
            root_cli._error(str(exc))
        root_cli._print(t("cli.audit.exported", count=len(records), output=resolved_out))
    else:
        root_cli._print(rendered.rstrip("\n") if fmt == "csv" else rendered)
    root_cli._log_completion("audit_export", started)


def doctor(
    vault: VaultOption = None,
    memory_vault: MemoryVaultOption = None,
    as_json: JsonOption = False,
    support_bundle: SupportBundleOption = None,
) -> None:
    """Run read-only diagnostics on the vault, search index, and clients."""
    from datacron import cli as root_cli  # noqa: PLC0415

    vault_root, settings = root_cli._bind_cli_vault(
        vault,
        memory_vault,
        allow_policy_error=True,
        default_empty_write_paths=False,
    )
    started = root_cli._log_invocation("doctor", vault=str(vault_root))
    if support_bundle is not None:
        bundle = build_support_bundle(vault_root, settings=settings)
        try:
            resolved_out = root_cli._atomic_write_cli_output(
                support_bundle, json.dumps(bundle, indent=2)
            )
        except (OSError, ValueError) as exc:
            root_cli._error(str(exc))
        if as_json:
            root_cli._print(json.dumps(bundle, indent=2))
        else:
            root_cli._print(t("cli.doctor.support_bundle_written", output=resolved_out))
        root_cli._log_completion("doctor", started)
        if bundle["doctor"]["overall"] == "error":
            raise typer.Exit(code=1)
        return

    report = run_doctor(vault_root, settings=settings)
    if as_json:
        root_cli._print(json.dumps(report.to_dict(), indent=2))
    else:
        root_cli._print(
            t("cli.doctor.header", version=report.version, vault_root=report.vault_root)
        )
        for item in report.checks:
            status_label = t(f"cli.doctor.status_{item.status}")
            root_cli._print(f"  [{status_label}] {item.name}: {item.summary}")
            if item.remediation:
                root_cli._print(t("cli.doctor.remediation", remediation=item.remediation))
        root_cli._print(t("cli.doctor.overall", status=report.overall))
    root_cli._log_completion("doctor", started)
    if report.overall == "error":
        raise typer.Exit(code=1)


def demo(
    as_json: JsonOption = False,
    keep_dir: KeepDirOption = None,
) -> None:
    """Run a sandboxed 4-step walkthrough of Datacron's core guarantees."""
    from datacron import cli as root_cli  # noqa: PLC0415

    started = root_cli._log_invocation("demo", keep_dir=None if keep_dir is None else str(keep_dir))
    try:
        report = run_demo(keep_dir=keep_dir)
    except (SystemPolicyError, ConfigCasConflictError, ValueError, OSError) as exc:
        root_cli._error(str(exc))
    if as_json:
        root_cli._print(json.dumps(report.to_dict(), indent=2))
    else:
        root_cli._print(t("cli.demo.header", sandbox_path=report.sandbox_path))
        for step in report.steps:
            label = t("cli.demo.step_ok") if step.ok else t("cli.demo.step_fail")
            root_cli._print(f"  [{label}] {step.step}: {step.title}")
        root_cli._print(t("cli.demo.cleaned_up", cleaned_up=report.cleaned_up))
    root_cli._log_completion("demo", started)
    if not all(step.ok for step in report.steps):
        raise typer.Exit(code=1)


def stats(
    vault: VaultOption = None,
    memory_vault: MemoryVaultOption = None,
    as_json: JsonOption = False,
) -> None:
    """Compute local adoption, freshness, and audit activity metrics read-only."""
    from datacron import cli as root_cli  # noqa: PLC0415

    vault_root, settings = root_cli._bind_cli_vault(vault, memory_vault, require_existing=True)
    started = root_cli._log_invocation("stats", vault=str(vault_root))
    report = compute_vault_stats(vault_root, settings=settings)
    if as_json:
        root_cli._print(json.dumps(report.to_dict(), indent=2))
    else:
        root_cli._print(t("cli.stats.header", version=report.version, vault_root=report.vault_root))
        root_cli._print(
            t(
                "cli.stats.notes_line",
                total=report.total_notes,
                docs=report.docs_notes,
                memory=report.memory_notes,
                runbooks=report.runbook_notes,
            )
        )
        root_cli._print(
            t(
                "cli.stats.index_line",
                present=report.index_present,
                notes=report.indexed_notes,
                chunks=report.chunk_count,
            )
        )
        root_cli._print(
            t(
                "cli.stats.freshness_line",
                fresh=report.freshness.fresh,
                stale=report.freshness.stale,
                unverified=report.freshness.unverified,
                invalid=report.freshness.invalid,
            )
        )
        root_cli._print(
            t(
                "cli.stats.audit_line",
                ops=report.audit.total_operations,
                notes=report.audit.unique_notes_modified,
                verified=report.audit.chain_verified,
            )
        )
    root_cli._log_completion("stats", started)


@glossary_app.command(name="import", help=t("cli.glossary.import_help"))
def glossary_import(
    source: GlossarySourceArg,
    vault: VaultOption = None,
    memory_vault: MemoryVaultOption = None,
    output_format: GlossaryFormatOption = None,
    replace: GlossaryReplaceOption = False,
    dry_run: GlossaryDryRunOption = False,
    as_json: JsonOption = False,
) -> None:
    """Import internal acronyms and synonyms into VAULT.yaml query_expansion."""
    from datacron import cli as root_cli  # noqa: PLC0415

    vault_root, settings = root_cli._bind_cli_vault(vault, memory_vault, require_existing=True)
    started = root_cli._log_invocation("glossary.import", vault=str(vault_root), dry_run=dry_run)
    try:
        result = import_glossary(
            vault_root,
            source,
            fmt=output_format,
            replace=replace,
            dry_run=dry_run,
            settings=settings,
        )
    except (GlossaryImportError, ConfigCasConflictError, ConfigValidationError, OSError) as exc:
        root_cli._error(str(exc))

    if as_json:
        root_cli._print(json.dumps(result.to_dict(), indent=2))
    else:
        key = "cli.glossary.dry_run_summary" if result.dry_run else "cli.glossary.imported_summary"
        root_cli._print(
            t(
                key,
                imported=result.imported_terms,
                added=result.added_terms,
                updated=result.updated_terms,
                total=result.total_terms,
            )
        )
    root_cli._log_completion("glossary.import", started)


def scan_secrets(
    vault: VaultOption = None,
    memory_vault: MemoryVaultOption = None,
    output_format: ScanFormatOption = "text",
) -> None:
    """Scan admitted vault notes for exposed secrets without revealing raw values."""
    from datacron import cli as root_cli  # noqa: PLC0415

    fmt = output_format.strip().lower()
    if fmt not in {"text", "json", "sarif"}:
        root_cli._error(t("cli.enterprise.err_unknown_report_format", fmt=output_format))

    vault_root, settings = root_cli._bind_cli_vault(vault, memory_vault, require_existing=True)
    started = root_cli._log_invocation("scan_secrets", vault=str(vault_root), format=fmt)
    report = scan_vault_secrets(vault_root, settings=settings)
    if fmt == "json":
        root_cli._print(json.dumps(report.to_dict(), indent=2))
    elif fmt == "sarif":
        root_cli._print(json.dumps(report.to_sarif(), indent=2))
    else:
        root_cli._print(
            t(
                "cli.scan_secrets.summary",
                findings=report.finding_count,
                notes=report.scanned_notes,
            )
        )
        for item in report.findings:
            root_cli._print(f"  {item.rel_path}:{item.line} [{item.rule}] {item.snippet}")
        for err in report.scan_errors:
            root_cli._print(t("cli.enterprise.scan_error_item", error=err))
    root_cli._log_completion("scan_secrets", started)
    if report.finding_count > 0 or report.scan_errors:
        raise typer.Exit(code=1)


def check(
    vault: VaultOption = None,
    memory_vault: MemoryVaultOption = None,
    output_format: ScanFormatOption = "text",
    fail_on_secrets: FailOnSecretsOption = True,
    fail_on_stale: FailOnStaleOption = False,
    fail_on_broken_links: FailOnBrokenLinksOption = False,
    strict: StrictOption = False,
) -> None:
    """Run unified read-only CI quality checks (secrets, broken links, freshness)."""
    from datacron import cli as root_cli  # noqa: PLC0415

    fmt = output_format.strip().lower()
    if fmt not in {"text", "json", "sarif"}:
        root_cli._error(t("cli.enterprise.err_unknown_report_format", fmt=output_format))

    vault_root, settings = root_cli._bind_cli_vault(vault, memory_vault, require_existing=True)
    started = root_cli._log_invocation("check", vault=str(vault_root), format=fmt, strict=strict)
    report = run_quality_check(
        vault_root,
        settings=settings,
        fail_on_secrets=fail_on_secrets or strict,
        fail_on_stale=fail_on_stale or strict,
        fail_on_broken_links=fail_on_broken_links or strict,
    )
    if fmt == "json":
        root_cli._print(json.dumps(report.to_dict(), indent=2))
    elif fmt == "sarif":
        root_cli._print(json.dumps(report.to_sarif(), indent=2))
    else:
        root_cli._print(
            t(
                "cli.check.summary",
                passed=report.passed,
                secrets=report.secret_count,
                broken=report.broken_link_count,
                stale=report.stale_count,
                invalid=report.invalid_freshness_count,
            )
        )
        for item in report.findings:
            level_label = t(f"cli.check.level_{item.level}")
            root_cli._print(f"  [{level_label}] {item.rel_path}:{item.line} {item.message}")
    root_cli._log_completion("check", started)
    if not report.passed:
        raise typer.Exit(code=1)


@policy_app.command(name="validate", help=t("cli.policy.validate_help"))
def policy_validate(
    file_path: PolicyFileArg,
    as_json: JsonOption = False,
) -> None:
    """Validate an enterprise policy.yaml file fail-closed before deployment."""
    from datacron import cli as root_cli  # noqa: PLC0415

    started = root_cli._log_invocation("policy.validate", path=str(file_path))
    try:
        resolved_path, loaded = load_system_policy(file_path)
        if loaded is None:
            raise SystemPolicyError(t("cli.enterprise.err_policy_not_found", path=file_path))
        if loaded.extra_secret_redaction_patterns:
            validate_secret_redaction_patterns(list(loaded.extra_secret_redaction_patterns))
    except (SystemPolicyError, ValueError, TypeError) as exc:
        if as_json:
            root_cli._print(json.dumps({"valid": False, "error": str(exc)}, indent=2))
            raise typer.Exit(code=1) from None
        root_cli._error(str(exc))

    payload = {
        "valid": True,
        "policy_path": str(resolved_path),
        "enforced": loaded.enforced_summary(),
    }
    if as_json:
        root_cli._print(json.dumps(payload, indent=2))
    else:
        root_cli._print(t("cli.policy.valid", path=resolved_path))
    root_cli._log_completion("policy.validate", started)


@policy_app.command(name="show", help=t("cli.policy.show_help"))
def policy_show(
    as_json: JsonOption = False,
) -> None:
    """Show the currently active locked enterprise policy, if present."""
    from datacron import cli as root_cli  # noqa: PLC0415

    started = root_cli._log_invocation("policy.show")
    try:
        policy_path, loaded = load_system_policy()
    except SystemPolicyError as exc:
        root_cli._error(str(exc))
    payload = {
        "active": loaded is not None,
        "policy_path": str(policy_path),
        "enforced": {} if loaded is None else loaded.enforced_summary(),
    }
    if as_json:
        root_cli._print(json.dumps(payload, indent=2))
    elif loaded is None:
        root_cli._print(t("cli.policy.inactive", path=policy_path))
    else:
        root_cli._print(t("cli.policy.active", path=policy_path))
        for key, value in loaded.enforced_summary().items():
            root_cli._print(f"  {key}: {value}")
    root_cli._log_completion("policy.show", started)


@policy_app.command(name="schema", help=t("cli.policy.schema_help"))
def policy_schema() -> None:
    """Emit the JSON Schema for enterprise policy.yaml files."""
    from datacron import cli as root_cli  # noqa: PLC0415

    root_cli._print(json.dumps(EnterprisePolicy.model_json_schema(), indent=2))


@template_app.command(name="validate", help=t("cli.template.validate_help"))
def template_validate(
    file_path: TemplateFileArg,
    as_json: JsonOption = False,
) -> None:
    """Validate a shareable team onboarding template before versioning it."""
    from datacron import cli as root_cli  # noqa: PLC0415

    started = root_cli._log_invocation("template.validate", path=str(file_path))
    try:
        loaded = load_team_template(file_path)
    except TeamTemplateError as exc:
        if as_json:
            root_cli._print(json.dumps({"valid": False, "error": str(exc)}, indent=2))
            raise typer.Exit(code=1) from None
        root_cli._error(str(exc))

    payload = {
        "valid": True,
        "template_path": str(file_path.expanduser().resolve()),
        "name": loaded.name,
        "preset": loaded.preset,
        "vault_config_keys": sorted(loaded.vault_config_values()),
    }
    if as_json:
        root_cli._print(json.dumps(payload, indent=2))
    else:
        root_cli._print(t("cli.template.valid", path=payload["template_path"]))
    root_cli._log_completion("template.validate", started)


@template_app.command(name="schema", help=t("cli.template.schema_help"))
def template_schema() -> None:
    """Emit the JSON Schema for team setup template YAML files."""
    from datacron import cli as root_cli  # noqa: PLC0415

    root_cli._print(json.dumps(TeamTemplate.model_json_schema(), indent=2))


def register_enterprise_commands(root_app: typer.Typer) -> None:
    """Mount enterprise sub-apps and top-level diagnostics/CI commands."""
    root_app.add_typer(audit_app, name="audit")
    root_app.add_typer(glossary_app, name="glossary")
    root_app.add_typer(policy_app, name="policy")
    root_app.add_typer(template_app, name="template")
    root_app.command(help=t("cli.doctor.help"))(doctor)
    root_app.command(help=t("cli.demo.help"))(demo)
    root_app.command(help=t("cli.stats.help"))(stats)
    root_app.command(name="scan-secrets", help=t("cli.scan_secrets.help"))(scan_secrets)
    root_app.command(help=t("cli.check.help"))(check)
