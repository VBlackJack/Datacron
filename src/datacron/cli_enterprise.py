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
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer

from datacron.audit_export import (
    audit_export_result,
    export_audit_csv,
    export_audit_json,
    parse_audit_timestamp,
)
from datacron.cli_help import MEMORY_VAULT_HELP, VAULT_ROOT_HELP
from datacron.cli_locale import cli_locale
from datacron.cli_locale import ct as t
from datacron.cli_support import (
    EXIT_USAGE_ERROR,
    assistant_memory,
    atomic_write_cli_output,
    bind_cli_vault,
    command_lines,
    echo_line,
    fail,
    log_completion,
    log_invocation,
)
from datacron.config_contract import (
    ConfigCasConflictError,
    ConfigPendingBatchError,
    ConfigValidationError,
)
from datacron.core.config import SIDECAR_DIR_NAME, VAULT_CONFIG_FILENAME
from datacron.core.operation_log import OperationLogError
from datacron.core.policy import EnterprisePolicy, SystemPolicyError, load_system_policy
from datacron.core.regex_safety import validate_secret_redaction_patterns
from datacron.demo import run_demo
from datacron.doctor import DoctorCheck, build_support_bundle, run_doctor
from datacron.glossary import GlossaryImportError, import_glossary
from datacron.i18n import DEFAULT_LOCALE
from datacron.i18n import t as catalog_t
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
RunbookVaultOption = Annotated[
    Path | None, typer.Option("--runbook-vault", help=t("cli.enterprise.opt_runbook_vault"))
]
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
    fmt = output_format.strip().lower()
    if fmt not in {"json", "csv"}:
        fail(
            t("cli.enterprise.err_unknown_export_format", fmt=output_format),
            exit_code=EXIT_USAGE_ERROR,
        )
    try:
        since_dt = parse_audit_timestamp(since, locale=cli_locale()) if since is not None else None
        until_dt = (
            parse_audit_timestamp(until, end_of_day=True, locale=cli_locale())
            if until is not None
            else None
        )
    except ValueError as exc:
        fail(str(exc), exit_code=EXIT_USAGE_ERROR)

    # The root CLI module imports this one, so the helper is imported when the command runs.
    from datacron.cli import _load_vault_yaml_or_exit  # noqa: PLC0415

    vault_root, settings = bind_cli_vault(vault, memory_vault, error_exit_code=EXIT_USAGE_ERROR)
    _load_vault_yaml_or_exit(vault_root, settings=settings)
    started = log_invocation("audit_export", vault=str(vault_root), format=fmt)
    try:
        result = audit_export_result(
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
        fail(str(exc))
    records = result.records
    rendered = (
        export_audit_csv(records)
        if fmt == "csv"
        else export_audit_json(
            vault_root,
            records,
            chain_verified=result.chain_verified,
            omitted_count=result.omitted_count,
        )
    )
    if result.omitted_count:
        # CSV has no envelope: say on stderr that the admission scope withheld records.
        typer.echo(t("cli.audit.omitted", count=result.omitted_count), err=True)
    if output is not None:
        try:
            resolved_out = atomic_write_cli_output(output, rendered)
        except (OSError, ValueError) as exc:
            fail(str(exc))
        echo_line(t("cli.audit.exported", count=len(records), output=resolved_out))
    else:
        echo_line(rendered.rstrip("\n") if fmt == "csv" else rendered)
    log_completion("audit_export", started)


@contextmanager
def naming_a_refused_note(*, machine: bool = False) -> Iterator[None]:
    """End in one line naming the note when the system refuses to look at it.

    The note is not skipped: a path left out of a sweep reads as a deleted note.
    """
    try:
        yield
    except OSError as exc:
        if not str(exc.filename).casefold().endswith(".md"):
            raise
        locale = DEFAULT_LOCALE if machine else cli_locale()
        detail = exc.strerror or str(exc)
        fail(catalog_t("cli.config.not_loadable", locale=locale, path=exc.filename, detail=detail))


def _doctor_label_key(item: DoctorCheck) -> str:
    """Return the label of one check: a backup nobody configured is not an OK.

    Only the text changes; the status and the exit code stay.
    """
    if item.name == "backup" and item.status == "ok" and item.details.get("state") == "none":
        return "cli.doctor.status_todo"
    return f"cli.doctor.status_{item.status}"


def _would_start_an_empty_vault(vault: Path, dedicated: Path | None) -> bool:
    """Whether a command naming these folders would start a memory vault nobody uses.

    Notes without a configuration of their own may belong to a memory vault the
    report did not borrow: the shell names another vault, or the notes as their
    own memory vault.
    """
    if dedicated is not None:
        return not dedicated.is_dir()
    if (vault / SIDECAR_DIR_NAME / VAULT_CONFIG_FILENAME).is_file():
        return False
    assistants = assistant_memory(vault)
    return bool(assistants.uncertain or assistants.roots)


def _doctor_command(
    remediation: str, vault: Path, memory: Path | None, checks: Sequence[DoctorCheck]
) -> list[str]:
    """Return the complete command behind a short fix, for the terminal only.

    The diagnostic itself keeps the short form: it also goes to the panel and to
    the support bundle, which hold no folder name. No command is printed when a
    folder it would name is missing, or when the assistants do not agree on a
    usable memory vault: pasting it would start an empty one somewhere else.
    """
    if not vault.is_dir():
        return []
    if memory is None:
        # The shell names no memory vault: what doctor found in the client entries decides.
        row = next((check for check in checks if check.name == "memory_root"), None)
        if row is not None:
            if "conflict" in row.details:
                return []
            memory = Path(str(row.details["memory_root"]))
    dedicated = memory if memory is not None and memory != vault else None
    if _would_start_an_empty_vault(vault, dedicated):
        return []
    options: list[tuple[str, Path | str]] = [("--vault", vault)]
    if dedicated is not None:
        options.append(("--memory-vault", dedicated))
    commands = {
        "doctor_check.index_absent_fix": ("datacron", "index"),
        "doctor_check.index_invalid_fix": ("datacron", "reindex"),
        "doctor_check.write_empty_fix": ("datacron", "setup", "--enable-write"),
    }
    for key, command in commands.items():
        if remediation == t(key):
            return command_lines(command, options)
    # init takes no memory vault, so a dual layout gets no init command.
    if dedicated is None and remediation == t("doctor_check.config_absent_fix"):
        return command_lines(("datacron", "init"), [("", vault)])
    return []


def doctor(
    vault: VaultOption = None,
    memory_vault: MemoryVaultOption = None,
    as_json: JsonOption = False,
    support_bundle: SupportBundleOption = None,
    runbook_vault: RunbookVaultOption = None,
) -> None:
    """Run read-only diagnostics on the vault, search index, and clients."""
    vault_root, settings = bind_cli_vault(
        vault,
        memory_vault,
        allow_policy_error=True,
        default_empty_write_paths=False,
        runbook_vault=runbook_vault,
    )
    started = log_invocation("doctor", vault=str(vault_root))
    if support_bundle is not None:
        bundle = build_support_bundle(vault_root, settings=settings)
        try:
            resolved_out = atomic_write_cli_output(support_bundle, json.dumps(bundle, indent=2))
        except (OSError, ValueError) as exc:
            fail(str(exc))
        if as_json:
            echo_line(json.dumps(bundle, indent=2))
        else:
            echo_line(t("cli.doctor.support_bundle_written", output=resolved_out))
        log_completion("doctor", started)
        if bundle["doctor"]["overall"] == "error":
            raise typer.Exit(code=1)
        return

    report = run_doctor(vault_root, settings=settings, locale=None if as_json else cli_locale())
    if as_json:
        echo_line(json.dumps(report.to_dict(), indent=2))
    else:
        echo_line(t("cli.doctor.header", version=report.version, vault_root=report.vault_root))
        for item in report.checks:
            status_label = t(_doctor_label_key(item))
            echo_line(f"  [{status_label}] {item.name}: {item.summary}")
            if item.remediation:
                echo_line(t("cli.doctor.remediation", remediation=item.remediation))
                for line in _doctor_command(
                    item.remediation, vault_root, settings.memory_root, report.checks
                ):
                    echo_line(line)
        echo_line(t("cli.doctor.overall", status=t(f"cli.doctor.status_{report.overall}")))
    log_completion("doctor", started)
    if report.overall == "error":
        raise typer.Exit(code=1)


def demo(
    as_json: JsonOption = False,
    keep_dir: KeepDirOption = None,
) -> None:
    """Run a sandboxed 4-step walkthrough of Datacron's core guarantees."""
    started = log_invocation("demo", keep_dir=None if keep_dir is None else str(keep_dir))
    try:
        report = run_demo(keep_dir=keep_dir, locale=DEFAULT_LOCALE if as_json else cli_locale())
    except (SystemPolicyError, ConfigCasConflictError, ValueError, OSError) as exc:
        fail(str(exc))
    if as_json:
        echo_line(json.dumps(report.to_dict(), indent=2))
    else:
        echo_line(t("cli.demo.header", sandbox_path=report.sandbox_path))
        for step in report.steps:
            label = t("cli.demo.step_ok") if step.ok else t("cli.demo.step_fail")
            echo_line(f"  [{label}] {step.step}: {step.title}")
        echo_line(t("cli.demo.cleaned_up", cleaned_up=report.cleaned_up))
    log_completion("demo", started)
    if not all(step.ok for step in report.steps):
        raise typer.Exit(code=1)


def stats(
    vault: VaultOption = None,
    memory_vault: MemoryVaultOption = None,
    as_json: JsonOption = False,
) -> None:
    """Compute local adoption, freshness, and audit activity metrics read-only."""
    vault_root, settings = bind_cli_vault(vault, memory_vault, require_existing=True)
    started = log_invocation("stats", vault=str(vault_root))
    with naming_a_refused_note(machine=as_json):
        report = compute_vault_stats(vault_root, settings=settings)
    if as_json:
        echo_line(json.dumps(report.to_dict(), indent=2))
    else:
        echo_line(t("cli.stats.header", version=report.version, vault_root=report.vault_root))
        echo_line(
            t(
                "cli.stats.notes_line",
                total=report.total_notes,
                docs=report.docs_notes,
                memory=report.memory_notes,
                runbooks=report.runbook_notes,
            )
        )
        echo_line(
            t(
                "cli.stats.index_line",
                present=report.index_present,
                notes=report.indexed_notes,
                chunks=report.chunk_count,
            )
        )
        echo_line(
            t(
                "cli.stats.freshness_line",
                fresh=report.freshness.fresh,
                stale=report.freshness.stale,
                unverified=report.freshness.unverified,
                invalid=report.freshness.invalid,
            )
        )
        echo_line(
            t(
                "cli.stats.audit_line",
                ops=report.audit.total_operations,
                notes=report.audit.unique_notes_modified,
                verified=report.audit.chain_verified,
            )
        )
    log_completion("stats", started)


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
    vault_root, settings = bind_cli_vault(vault, memory_vault, require_existing=True)
    started = log_invocation("glossary.import", vault=str(vault_root), dry_run=dry_run)
    try:
        result = import_glossary(
            vault_root,
            source,
            fmt=output_format,
            replace=replace,
            dry_run=dry_run,
            settings=settings,
            locale=DEFAULT_LOCALE if as_json else cli_locale(),
        )
    except ConfigPendingBatchError as exc:
        # The writer words it in the default language, which --json keeps.
        fail(str(exc) if as_json else t("config_contract.pending_batch"))
    except (GlossaryImportError, ConfigCasConflictError, ConfigValidationError, OSError) as exc:
        fail(str(exc))

    if as_json:
        echo_line(json.dumps(result.to_dict(), indent=2))
    else:
        key = "cli.glossary.dry_run_summary" if result.dry_run else "cli.glossary.imported_summary"
        echo_line(
            t(
                key,
                imported=result.imported_terms,
                added=result.added_terms,
                updated=result.updated_terms,
                total=result.total_terms,
            )
        )
        if result.previous_copy is not None:
            name = Path(result.previous_copy).name
            echo_line(t("cli.config.previous_copy_comments", name=name))
    log_completion("glossary.import", started)


def scan_secrets(
    vault: VaultOption = None,
    memory_vault: MemoryVaultOption = None,
    output_format: ScanFormatOption = "text",
) -> None:
    """Scan admitted vault notes for exposed secrets without revealing raw values."""
    fmt = output_format.strip().lower()
    if fmt not in {"text", "json", "sarif"}:
        fail(
            t("cli.enterprise.err_unknown_report_format", fmt=output_format),
            exit_code=EXIT_USAGE_ERROR,
        )

    vault_root, settings = bind_cli_vault(
        vault, memory_vault, require_existing=True, error_exit_code=EXIT_USAGE_ERROR
    )
    started = log_invocation("scan_secrets", vault=str(vault_root), format=fmt)
    with naming_a_refused_note(machine=fmt != "text"):
        report = scan_vault_secrets(vault_root, settings=settings)
    if fmt == "json":
        echo_line(json.dumps(report.to_dict(), indent=2))
    elif fmt == "sarif":
        echo_line(json.dumps(report.to_sarif(), indent=2))
    else:
        echo_line(
            t(
                "cli.scan_secrets.summary",
                findings=report.finding_count,
                notes=report.scanned_notes,
            )
        )
        for item in report.findings:
            echo_line(f"  {item.rel_path}:{item.line} [{item.rule}] {item.snippet}")
        for err in report.scan_errors:
            echo_line(t("cli.enterprise.scan_error_item", error=err))
    log_completion("scan_secrets", started)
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
    fmt = output_format.strip().lower()
    if fmt not in {"text", "json", "sarif"}:
        fail(
            t("cli.enterprise.err_unknown_report_format", fmt=output_format),
            exit_code=EXIT_USAGE_ERROR,
        )

    vault_root, settings = bind_cli_vault(
        vault, memory_vault, require_existing=True, error_exit_code=EXIT_USAGE_ERROR
    )
    started = log_invocation("check", vault=str(vault_root), format=fmt, strict=strict)
    with naming_a_refused_note(machine=fmt != "text"):
        report = run_quality_check(
            vault_root,
            settings=settings,
            fail_on_secrets=fail_on_secrets or strict,
            fail_on_stale=fail_on_stale or strict,
            fail_on_broken_links=fail_on_broken_links or strict,
            locale=cli_locale() if fmt == "text" else DEFAULT_LOCALE,
        )
    if fmt == "json":
        echo_line(json.dumps(report.to_dict(), indent=2))
    elif fmt == "sarif":
        echo_line(json.dumps(report.to_sarif(), indent=2))
    else:
        echo_line(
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
            echo_line(f"  [{level_label}] {item.rel_path}:{item.line} {item.message}")
    log_completion("check", started)
    if not report.passed:
        raise typer.Exit(code=1)


@policy_app.command(name="validate", help=t("cli.policy.validate_help"))
def policy_validate(
    file_path: PolicyFileArg,
    as_json: JsonOption = False,
) -> None:
    """Validate an enterprise policy.yaml file fail-closed before deployment."""
    started = log_invocation("policy.validate", path=str(file_path))
    try:
        resolved_path, loaded = load_system_policy(file_path)
        if loaded is None:
            raise SystemPolicyError(t("cli.enterprise.err_policy_not_found", path=file_path))
        if loaded.extra_secret_redaction_patterns:
            validate_secret_redaction_patterns(list(loaded.extra_secret_redaction_patterns))
    except (SystemPolicyError, ValueError, TypeError) as exc:
        if as_json:
            echo_line(json.dumps({"valid": False, "error": str(exc)}, indent=2))
            raise typer.Exit(code=1) from None
        fail(str(exc))

    payload = {
        "valid": True,
        "policy_path": str(resolved_path),
        "enforced": loaded.enforced_summary(),
    }
    if as_json:
        echo_line(json.dumps(payload, indent=2))
    else:
        echo_line(t("cli.policy.valid", path=resolved_path))
    log_completion("policy.validate", started)


@policy_app.command(name="show", help=t("cli.policy.show_help"))
def policy_show(
    as_json: JsonOption = False,
) -> None:
    """Show the currently active locked enterprise policy, if present."""
    started = log_invocation("policy.show")
    try:
        policy_path, loaded = load_system_policy()
    except SystemPolicyError as exc:
        fail(str(exc))
    payload = {
        "active": loaded is not None,
        "policy_path": str(policy_path),
        "enforced": {} if loaded is None else loaded.enforced_summary(),
    }
    if as_json:
        echo_line(json.dumps(payload, indent=2))
    elif loaded is None:
        echo_line(t("cli.policy.inactive", path=policy_path))
    else:
        echo_line(t("cli.policy.active", path=policy_path))
        for key, value in loaded.enforced_summary().items():
            echo_line(f"  {key}: {value}")
    log_completion("policy.show", started)


@policy_app.command(name="schema", help=t("cli.policy.schema_help"))
def policy_schema() -> None:
    """Emit the JSON Schema for enterprise policy.yaml files."""
    echo_line(json.dumps(EnterprisePolicy.model_json_schema(), indent=2))


@template_app.command(name="validate", help=t("cli.template.validate_help"))
def template_validate(
    file_path: TemplateFileArg,
    as_json: JsonOption = False,
) -> None:
    """Validate a shareable team onboarding template before versioning it."""
    started = log_invocation("template.validate", path=str(file_path))
    try:
        loaded = load_team_template(file_path, locale=DEFAULT_LOCALE if as_json else cli_locale())
    except TeamTemplateError as exc:
        if as_json:
            echo_line(json.dumps({"valid": False, "error": str(exc)}, indent=2))
            raise typer.Exit(code=1) from None
        fail(str(exc))

    payload = {
        "valid": True,
        "template_path": str(file_path.expanduser().resolve()),
        "name": loaded.name,
        "preset": loaded.preset,
        "vault_config_keys": sorted(loaded.vault_config_values()),
    }
    if as_json:
        echo_line(json.dumps(payload, indent=2))
    else:
        echo_line(t("cli.template.valid", path=payload["template_path"]))
    log_completion("template.validate", started)


@template_app.command(name="schema", help=t("cli.template.schema_help"))
def template_schema() -> None:
    """Emit the JSON Schema for team setup template YAML files."""
    echo_line(json.dumps(TeamTemplate.model_json_schema(), indent=2))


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
