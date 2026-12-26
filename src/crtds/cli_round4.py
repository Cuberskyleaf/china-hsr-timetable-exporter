# -*- coding: utf-8 -*-
import json
from pathlib import Path
import typer
from .storage import Store
from .research import save_candidates,import_independent_reviews,city_tier
from .exporters import write_table
from .ingest import now


def register(app,emit):
    research=typer.Typer(help='Evidence-tiered research outputs; no online acquisition')
    app.add_typer(research,name='research')

    @research.command('import-mappings')
    def mappings(ctx:typer.Context,path:Path=typer.Option(...,exists=True),version:str=typer.Option(...)):
        with Store(ctx.obj.workspace) as store: emit({'records':save_candidates(store,ctx.obj.workspace,path,version)})

    @research.command('import-reviews')
    def reviews(ctx:typer.Context,path:Path=typer.Option(...,exists=True)):
        with Store(ctx.obj.workspace) as store: emit(import_independent_reviews(store,ctx.obj.workspace,path))

    @research.command('export-city')
    def export(ctx:typer.Context,output:Path=typer.Option(...),version:str=typer.Option(...),tier:str='VERIFIED',
               service_date:str=typer.Option(...),source:str=typer.Option(...),source_version:str=typer.Option(...),format:str='parquet'):
        if format not in ('csv','parquet'): raise typer.BadParameter('CSV or Parquet required')
        output.mkdir(parents=True,exist_ok=True)
        with Store(ctx.obj.workspace) as store:
            rows,coverage=city_tier(store,version,tier,service_date,source,source_version)
            write_table(output/('city_od.'+format),rows,['service_date','origin_city','destination_city','frequency'])
            store.conn.execute('COPY (SELECT * FROM research_links WHERE origin_city IS NULL OR destination_city IS NULL) TO ? (FORMAT PARQUET)',[str(output/'omitted.parquet')])
            metadata=dict(generated_at=now(),service_date=service_date,source=source,source_version=source_version,mapping_version=version,mapping_tier=tier,
                          coverage=coverage,rows=len(rows),network='PLANNED_SUPPLY; POTENTIAL is not saleability',missing_policy='NULL, not confirmed zero')
            (output/'manifest.json').write_text(json.dumps(metadata,indent=2),encoding='utf-8');emit(metadata)
