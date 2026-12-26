# -*- coding: utf-8 -*-
"""CLI entry points; no GUI and no online requests."""
from pathlib import Path
import json
import logging
import yaml
import typer
from rich.console import Console
from rich.progress import track
from .config import load_config
from .ingest import ingest as import_file
from .storage import Store
from .quality import quality
from .ingest import now

app = typer.Typer(help="CRTDS offline timetable foundation. See README for implemented scope.", no_args_is_help=True)
sources = typer.Typer(help="Inspect configured local sources.")
jobs = typer.Typer(help="Inspect durable local import jobs.")
report = typer.Typer(help="Research data quality reports.")
app.add_typer(sources, name="sources")
app.add_typer(jobs, name="jobs")
app.add_typer(report, name="report")
console = Console()


@app.callback()
def main(ctx: typer.Context, config: Path = typer.Option(Path("configs/default.yaml"), help="YAML file; relative workspace paths resolve from this file.")):
    try:
        ctx.obj = load_config(config)
        logdir = ctx.obj.workspace / "logs"
        logdir.mkdir(parents=True, exist_ok=True)
        logger = logging.getLogger("crtds")
        for handler in list(logger.handlers):
            handler.close()
            logger.removeHandler(handler)
        handler = logging.FileHandler(logdir / "crtds.log", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.info("command=%s", ctx.invoked_subcommand)
    except Exception as exc:
        console.print(f"Configuration error: {exc}", markup=False)
        raise typer.Exit(2)


def emit(value):
    typer.echo(json.dumps(value, ensure_ascii=False, indent=2, default=str))


@app.command()
def init(ctx: typer.Context):
    """Initialize an independent DuckDB workspace."""
    with Store(ctx.obj.workspace):
        emit({"database": str(ctx.obj.workspace / "crtds.duckdb")})


@sources.command("list")
def source_list(ctx: typer.Context):
    """Show source declarations; online collection is not implemented."""
    emit({key: value.model_dump() for key, value in ctx.obj.sources.items()})


@app.command()
def ingest(ctx: typer.Context, path: Path = typer.Option(..., exists=True, help="JSON/CSV/XLSX/Parquet file or directory."),
           source: str = typer.Option("local", help="Configured source alias."),
           mapping: Path | None = typer.Option(None, help="Field mapping YAML for CSV/XLSX/Parquet.")):
    """Archive and import standard JSON or explicitly mapped stop tables."""
    if source not in ctx.obj.sources:
        console.print("Unknown source alias", markup=False)
        raise typer.Exit(2)
    files = sorted(p for p in path.iterdir() if p.suffix.lower() in (".json", ".csv", ".xlsx", ".parquet")) if path.is_dir() else [path]
    if not files:
        console.print("No supported input files found", markup=False)
        raise typer.Exit(2)
    failed = False
    for file in track(files, description="Importing", console=Console(stderr=True)):
        try:
            fields = yaml.safe_load(mapping.read_text(encoding="utf-8")) if mapping else ctx.obj.mapping
            result = import_file(file, ctx.obj.sources[source], ctx.obj.workspace, mapping=fields)
            emit(result)
            failed |= result["status"] != "COMPLETED"
        except Exception as exc:
            emit({"file": str(file), "error": str(exc)})
            failed = True
    if failed:
        raise typer.Exit(1)


@jobs.command("status")
def jobs_status(ctx: typer.Context):
    """List import status, attempts and retained errors."""
    with Store(ctx.obj.workspace) as store:
        emit(store.jobs())


@app.command()
def validate(ctx: typer.Context, report: bool = typer.Option(False, "--report", help="Write JSON and Markdown report.")):
    """Summarize ingestion checks and recheck raw archive hashes."""
    with Store(ctx.obj.workspace) as store:
        result = quality(store, ctx.obj.workspace)
    if report:
        directory = ctx.obj.workspace / "reports"
        directory.mkdir(parents=True, exist_ok=True)
        text = json.dumps(result, ensure_ascii=False, indent=2)
        (directory / "quality.json").write_text(text + "\n", encoding="utf-8")
        (directory / "quality.md").write_text("# CRTDS quality report\n\nUnknown metrics are null; no national completeness claim.\n\n```json\n" + text + "\n```\n", encoding="utf-8")
    emit(result)
    if result["archive_integrity_failures"]:
        raise typer.Exit(1)


@report.command("quality")
def report_quality(ctx: typer.Context):
    """Write reports to the configured workspace."""
    validate(ctx, report=True)


@jobs.command("resume")
def jobs_resume(ctx: typer.Context, job_id: str | None = None, retry_parse: bool = False):
    """Retry recoverable jobs from archived bytes; parse errors require --retry-parse."""
    from .jobs import resume
    with Store(ctx.obj.workspace) as store:
        results = resume(store, ctx.obj.workspace, job_id, retry_parse)
    emit(results)
    if any(r["status"] != "COMPLETED" for r in results):
        raise typer.Exit(1)


@app.command("import-mappings")
def import_mappings(ctx: typer.Context, path: Path = typer.Option(..., exists=True)):
    """Import explicit station-to-city mapping JSON with version and validity dates."""
    reference_command(ctx, path, "mapping")


@app.command("import-evidence")
def import_evidence(ctx: typer.Context, path: Path = typer.Option(..., exists=True)):
    """Import reviewed saleability evidence JSON; never inferred from stops or fares."""
    reference_command(ctx, path, "evidence")


def reference_command(ctx, path, kind):
    from .stations import import_reference
    try:
        with Store(ctx.obj.workspace) as store:
            emit(import_reference(store, ctx.obj.workspace, path, kind))
    except Exception as exc:
        logging.getLogger("crtds").error("reference import %s failed: %s", path, exc)
        emit({"error": str(exc)})
        raise typer.Exit(1)


def analysis_options(ctx, service_date, source, source_version, train_types, evidence, mapping_version):
    supplied = dict(service_date=service_date, source_id=source, source_version=source_version,
                    train_types=train_types, evidence=evidence, mapping_version=mapping_version)
    options = {key: value if value is not None else ctx.obj.analysis.get(key) for key, value in supplied.items()}
    options["evidence"] = options["evidence"] or "POTENTIAL"
    return options


@app.command("build-od")
def build_od(ctx: typer.Context, level: str = "station", service_date: str | None = None,
             source: str | None = None, source_version: str | None = None, train_types: str | None = None,
             evidence: str | None = None, mapping_version: str | None = None, include_intracity: bool = False,
             summary_only: bool = False):
    """Build potential directed station OD or date/source/evidence-separated city statistics."""
    from .od import select_services, build_station, station_rows, city_rows
    from .stations import mapping_report, annotate_station_od
    try:
        if level not in ("station", "city"):
            raise ValueError("level must be station or city")
        options = analysis_options(ctx, service_date, source, source_version, train_types, evidence, mapping_version)
        with Store(ctx.obj.workspace) as store:
            services = select_services(store, **{k: options[k] for k in ("service_date", "source_id", "source_version", "train_types")})
            count = build_station(store, services)
            if level == "station" and summary_only:
                from .od_sql import selection
                if options["evidence"] not in ("POTENTIAL", "VERIFIED", "NOT_SALEABLE", "ALL"):
                    raise ValueError("Unknown evidence status")
                with selection(store, services):
                    selected = store.conn.execute("SELECT count(*) FROM station_od JOIN selected_services USING(service_id) WHERE ?='ALL' OR evidence_status=?", [options["evidence"],options["evidence"]]).fetchone()[0]
                emit({"built_station_rows": count, "selected_rows": selected, "scope": options, "detail_omitted": True})
                return
            rows = station_rows(store, services, options["evidence"])
            annotate_station_od(store, rows, options["mapping_version"])
            if level == "city":
                rows = city_rows(store, rows, options["mapping_version"], include_intracity)
                folder = ctx.obj.workspace / "data/processed"
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "city_od.json").write_text(json.dumps({"scope": options, "generated_at": now(), "rows": rows,
                    "mappings": mapping_report(store, services, options["mapping_version"])}, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
            emit({"built_station_rows": count, "selected_rows": len(rows), "rows": rows})
    except Exception as exc:
        emit({"error": str(exc)})
        raise typer.Exit(1)


@app.command("export")
def export_command(ctx: typer.Context, metric: str = "all", format: str = "csv", output: Path | None = None,
                   service_date: str | None = None, source: str | None = None, source_version: str | None = None,
                   train_types: str | None = None, evidence: str | None = None, mapping_version: str | None = None,
                   include_intracity: bool = False):
    """Export stops, OD, mappings, matrices and quality with a reproducibility manifest."""
    from .od import select_services
    from .exporters import export_dataset
    try:
        options = analysis_options(ctx, service_date, source, source_version, train_types, evidence, mapping_version)
        with Store(ctx.obj.workspace) as store:
            services = select_services(store, **{k: options[k] for k in ("service_date", "source_id", "source_version", "train_types")})
            target = output or ctx.obj.workspace / "data/exports" / format
            emit(export_dataset(store, ctx.obj.workspace, services, target, format, metric, options["evidence"], options["mapping_version"], include_intracity))
    except Exception as exc:
        emit({"error": str(exc)})
        raise typer.Exit(1)


from .cli_round3 import register
register(app, emit)
from .cli_round4 import register as register_research
register_research(app, emit)
from .cli_round5 import register as register_review
register_review(app, emit)

@app.command('research-network')
def research_network(ctx: typer.Context, rules: Path = typer.Option(...,exists=True), purpose: str = typer.Option(...), output: Path = typer.Option(...)):
    """Export a separately labelled research-use network from prepared admission maps."""
    from .research_use import export_purpose
    import json
    config=json.loads(rules.read_text(encoding='utf-8'))
    with Store(ctx.obj.workspace) as store:
        _,summary=export_purpose(store,config,purpose,output)
    emit(summary)
