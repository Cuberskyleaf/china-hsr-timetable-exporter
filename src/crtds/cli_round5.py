# -*- coding: utf-8 -*-
import json
from pathlib import Path
import typer
from .storage import Store
from .evidence import import_batch,rollback_batch,export_review_queue,read_review_table
from .reliability import export_layers


def register(app,emit):
    review=typer.Typer(help='Immutable evidence review batches and research reliability')
    app.add_typer(review,name='review')

    @review.command('queue')
    def queue(ctx:typer.Context,version:str=typer.Option(...),output:Path=typer.Option(...)):
        with Store(ctx.obj.workspace) as store: emit(export_review_queue(store,version,output))

    @review.command('apply')
    def apply(ctx:typer.Context,path:Path=typer.Option(...,exists=True)):
        with Store(ctx.obj.workspace) as store: emit(import_batch(store,ctx.obj.workspace,json.loads(path.read_text(encoding='utf-8'))))

    @review.command('import-table')
    def table(ctx:typer.Context,path:Path=typer.Option(...,exists=True),manifest:Path=typer.Option(...,exists=True)):
        packet=read_review_table(path,json.loads(manifest.read_text(encoding='utf-8')))
        with Store(ctx.obj.workspace) as store:emit(import_batch(store,ctx.obj.workspace,packet))

    @review.command('rollback')
    def rollback(ctx:typer.Context,batch_id:str=typer.Option(...),new_version:str=typer.Option(...),verifier:str=typer.Option(...),reason:str=typer.Option(...)):
        with Store(ctx.obj.workspace) as store: emit(rollback_batch(store,batch_id,new_version,verifier,reason))

    @review.command('export')
    def export(ctx:typer.Context,version:str=typer.Option(...),service_date:str=typer.Option(...),source:str=typer.Option(...),source_version:str=typer.Option(...),output:Path=typer.Option(...)):
        with Store(ctx.obj.workspace) as store:
            metadata,comparison=export_layers(store,version,service_date,source,source_version,output)
        (output/'quality.json').write_text(json.dumps(metadata,ensure_ascii=False,indent=2),encoding='utf-8')
        (output/'network_comparison.json').write_text(json.dumps(comparison,ensure_ascii=False,indent=2),encoding='utf-8')
        emit(metadata)
