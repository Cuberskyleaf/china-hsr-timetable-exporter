# -*- coding: utf-8 -*-
"""Incremental offline real-source, station registry, review and GIS commands."""
from pathlib import Path
import json
import typer
from .storage import Store
from .ingest import ingest
from .od import select_services,build_station,dictionaries


def register(app,emit):
    stations=typer.Typer(help="Source-qualified station history and administrative reviews")
    reviews=typer.Typer(help="Layered real-field review records")
    app.add_typer(stations,name="stations")
    app.add_typer(reviews,name="reviews")

    @app.command("ingest-gtfs")
    def ingest_gtfs(ctx:typer.Context,path:Path=typer.Option(...,exists=True),source:str="local",service_date:str|None=None):
        """Read licensed local GTFS ZIP/directory; no online query."""
        from .gtfs import pack_directory
        try:
            options=dict(ctx.obj.gtfs)
            if service_date: options["service_date"]=service_date
            if path.is_dir(): path=pack_directory(path,ctx.obj.workspace/"data/staging/gtfs_core.zip")
            result=ingest(path,ctx.obj.sources[source],ctx.obj.workspace,mapping=options)
            emit(result)
            if result["status"]!="COMPLETED": raise typer.Exit(1)
        except typer.Exit: raise
        except Exception as exc: emit({"error":str(exc)});raise typer.Exit(1)

    @stations.command("import")
    @stations.command("update")
    def station_import(ctx:typer.Context,path:Path=typer.Option(...,exists=True),source:str="local"):
        """Append source records; updates require new record_id and supersedes."""
        from .registry import import_registry
        with Store(ctx.obj.workspace) as store: emit(import_registry(store,ctx.obj.workspace,path,ctx.obj.sources[source]))

    @stations.command("verify")
    def station_verify(ctx:typer.Context,path:Path=typer.Option(...,exists=True)):
        """Record explicit evidence/reviewer decisions; does not infer city from station name."""
        from .registry import review_registry
        with Store(ctx.obj.workspace) as store: emit(review_registry(store,ctx.obj.workspace,path))

    @stations.command("publish")
    def station_publish(ctx:typer.Context,service_date:str=typer.Option(...),mapping_version:str=typer.Option(...),allow_provisional:bool=False):
        """Publish verified mappings by default; provisional use requires explicit flag."""
        from .registry import publish_mappings
        with Store(ctx.obj.workspace) as store: emit(publish_mappings(store,service_date,mapping_version,allow_provisional))

    @stations.command("export")
    def station_export(ctx:typer.Context,output:Path=typer.Option(...),service_date:str|None=None,format:str="csv"):
        from .registry import registry_rows
        from .exporters import write_table
        if format not in ("csv","parquet"): raise typer.BadParameter("csv or parquet")
        output.mkdir(parents=True,exist_ok=True)
        with Store(ctx.obj.workspace) as store: rows=registry_rows(store,service_date)
        write_table(output/("station_registry."+format),rows,["record_id","station_id","effective_status"])
        emit({"records":len(rows),"output":str(output)})

    @reviews.command("import")
    def reviews_import(ctx:typer.Context,path:Path=typer.Option(...,exists=True)):
        from .validation import import_reviews
        with Store(ctx.obj.workspace) as store: emit(import_reviews(store,ctx.obj.workspace,path))

    @reviews.command("report")
    def reviews_report(ctx:typer.Context):
        from .validation import review_report
        with Store(ctx.obj.workspace) as store: emit(review_report(store))

    @app.command("import-city-coordinates")
    def city_coordinates(ctx:typer.Context,path:Path=typer.Option(...,exists=True)):
        from .gis import import_coordinates
        with Store(ctx.obj.workspace) as store: emit(import_coordinates(store,ctx.obj.workspace,path))

    @app.command("export-gis")
    def gis_export(ctx:typer.Context,output:Path=typer.Option(...),mapping_version:str=typer.Option(...),service_date:str=typer.Option(...),source:str|None=None,
                   source_version:str|None=None,evidence:str="POTENTIAL",train_types:str|None=None):
        from .od_sql import materialize_city
        from .gis import export_gis
        with Store(ctx.obj.workspace) as store:
            services=select_services(store,service_date,source,source_version,train_types)
            if len({(s["source_id"],s["source_version"]) for s in services})!=1:
                raise typer.BadParameter("Select exactly one source/version")
            build_station(store,services)
            materialize_city(store,services,mapping_version,evidence)
            rows=dictionaries(store.conn.execute("SELECT * FROM city_result"))
            emit(export_gis(store,rows,output,mapping_version,service_date))
