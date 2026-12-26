# -*- coding: utf-8 -*-
from pathlib import Path
import csv,io,zipfile,re,datetime as dt,tempfile,os
import duckdb,pyarrow as pa,xlsxwriter
from crtds.gtfs import calendar_services,parse_gtfs
from gtfs_mapping import station_mapping, _asset

def station_scope(text,mapping,cities,admin,scope_codes):
    selected=set()
    for token in re.split('[,，、]',text):
        token=token.strip()
        if not token:raise ValueError('请填写站名或电报码')
        if token=='全国':return {r['station_id'] for r in mapping}
        hits=[r for r in mapping if token.upper()==r['code'] or token==r['station_name']]
        if not hits and token.endswith('站'):
            hits=[r for r in mapping if token[:-1]==r['station_name']]
        if len(hits)>1:raise ValueError('同名站请改用电报码 '+str([r['code'] for r in hits]))
        if hits:selected.add(hits[0]['station_id'])
        else:
            codes=scope_codes(token,cities,admin)
            selected.update(r['station_id'] for r in mapping if r['city'] in codes)
    return selected

def subset(data,ids):
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w') as z:
        for name,rows in data.items():
            if not rows:continue
            f=io.StringIO(newline='')
            w=csv.DictWriter(f,fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(r for r in rows if name not in ('trips.txt','stop_times.txt') or r['trip_id'] in ids)
            z.writestr(name,f.getvalue())
    return buf.getvalue()

def run(args,day,tag,digest,data,options,src,root,scope_codes):
    from types import SimpleNamespace
    stations=[SimpleNamespace(station_id=f"{src.source_id}:{tag}:{r['stop_id']}",station_name=r['stop_name'],
        station_code=r['stop_id'] if re.fullmatch('[A-Z]{3}',r['stop_id']) else None) for r in data['stops.txt']]
    mapping=station_mapping(stations,root)
    cities={r['city']:r['city_name'] for r in mapping if r['city']}
    admin=dict(s.split(maxsplit=1) for s in _asset(root,'reports/evidence_pilot/sources/admin2025.txt').read_text(encoding='utf8').splitlines() if s.strip())
    left=station_scope(args.origin,mapping,cities,admin,scope_codes)
    city=args.mode=='station-city'
    board=args.mode=='board'
    right=scope_codes(args.dest,cities,admin) if city else station_scope('全国' if board else args.dest,mapping,cities,admin,scope_codes)
    names={r['station_id']:r['station_name']+' ['+r['station_id'].split(':')[-1]+']' for r in mapping}
    destnames=cities if city else names
    selected={x.split(':')[-1] for x in left}
    days={}
    for r in data['stop_times.txt']:
        if r['stop_id'] in selected:
            for k in (['departure_time','arrival_time'] if board else ['departure_time']):
                if r[k]:
                    delta=int(r[k].split(':')[0])//24
                    days.setdefault(day-dt.timedelta(days=delta),set()).add(r['trip_id'])
    d=duckdb.connect();d.execute("set timezone='Asia/Shanghai'")
    a=pa.Table.from_pylist(mapping);d.execute('create table mapping as select * from a')
    errors=[];missing=[];started=False
    for start,ids in sorted(days.items()):
        active=calendar_services(data,start)
        if not active:missing.append(str(start));continue
        kinds='GTKDC' if start>=dt.date(2026,12,28) else 'GDC'
        ids={r['trip_id'] for r in data['trips.txt'] if r['trip_id'] in ids and r['service_id'] in active and
             (args.kind=='ALL' or r['trip_short_name'][:1] in ('G' if args.kind=='G' else kinds))}
        if not ids:continue
        print('核对始发日',start,len(ids),'趟',flush=True)
        b,bad=parse_gtfs(subset(data,ids),dict(options,service_date=str(start)),src)
        errors.extend((str(start),r['trip']['trip_id'],str(msg)[:300]) for _,r,msg in bad)
        if not b.train_services:continue
        for table,rows in [('services',b.train_services),('stops',b.train_stops)]:
            a=pa.Table.from_pylist([x.model_dump() for x in rows])
            d.execute(('insert into '+table if started else 'create table '+table+' as')+' select * from a')
        started=True
    if not started:raise ValueError('未找到符合条件的计划服务，请检查日期、站名和车型')
    d.execute("""create table calls as select service_id,train_no,display_code,service_date,station_id,station_name,
      split_part(station_id,':',3) code,city,city_name,stop_sequence::int seq,
      min(seq) over(partition by service_id) as first_seq,max(seq) over(partition by service_id) as last_seq,
      arrival_datetime arr,departure_datetime dep from stops join services using(service_id) join mapping using(station_id)""")
    d.execute("""create table focus as select * from calls where station_id in (select unnest(?))
      and ((seq<last_seq and dep::date=?) or (seq>first_seq and arr::date=?))""",[list(left),day,day])
    target='v.city' if city else 'v.station_id'
    d.execute(f"""create table detail as select u.station_id orig,{target} dest,u.service_id,u.service_date,u.display_code,u.train_no,
      u.station_name fs,u.code fc,v.station_name ts,v.code tc,v.city_name,u.dep,v.arr,epoch(v.arr-u.dep)/60 mins
      from focus u join calls v on u.service_id=v.service_id and u.seq<v.seq
      where u.dep::date=? and u.station_id<>v.station_id and {target} in (select unnest(?))
      {'and u.city is not null and u.city<>v.city' if city else ''}
      qualify row_number() over(partition by u.station_id,{target},u.service_id order by mins,u.seq,v.seq)=1""",[day,list(right)])
    edges=d.sql('select orig,dest,count(*),min(mins),avg(mins) from detail group by all').fetchall()
    if not edges and not (board and d.sql('select count(*) from focus').fetchone()[0]):raise ValueError('该方向没有可纳入的记录，无法判定为零班次')
    d.execute('create table chosen as select distinct service_id from '+('focus' if board else 'detail'))
    total=sum(r[2] for r in edges)
    title={'board':'车站时刻表','station':'站到站','station-city':'站到城市'}[args.mode]
    folder=root/'导出/GTFS';folder.mkdir(parents=True,exist_ok=True)
    label=re.sub(r'[^\w一-龥]+','_',args.origin+('' if board else '-'+args.dest))[:50]
    path=folder/f'{day}_{title}_{label}_{args.kind}_{tag}.xlsx'
    if path.exists():path=path.with_stem(path.stem+'_'+dt.datetime.now().strftime('%H%M%S%f'))
    fd,tmp=tempfile.mkstemp(dir=folder,suffix='.xlsx');os.close(fd)
    try:
        with xlsxwriter.Workbook(tmp,{'constant_memory':True,'strings_to_formulas':False,'strings_to_urls':False,'tmpdir':str(folder)}) as w:
            fmt=w.add_format({'bold':True,'font_color':'white','bg_color':'#14536B'})
            avg=w.add_format({'num_format':'0.00'})
            def sheet(name,headers):
                s=w.add_worksheet(name);s.freeze_panes(1,1);s.set_column(0,len(headers)-1,21)
                s.write_row(0,0,headers,fmt);s.set_row(0,24);return s
            def table(name,headers,sql):
                s=sheet(name,headers.split());i=0;cur=d.execute(sql)
                while batch:=cur.fetchmany(4000):
                    for row in batch:
                        i+=1
                        if i>=1048576:raise ValueError('超过Excel单表行数，请缩小范围')
                        s.write_row(i,0,row)
                s.autofilter(0,0,i,len(headers.split())-1)
                return i
            stopcols="""station_name,code,display_code,train_no,service_date::varchar,seq,
             case when seq>first_seq then strftime(arr,'%Y-%m-%d %H:%M') end,
             case when seq<last_seq then strftime(dep,'%Y-%m-%d %H:%M') end,
             case when seq=first_seq then '始发' when seq=last_seq then '终到' else '经停' end,city_name"""
            hdr='车站 站码 车次 内部车次 始发日期 站序 到达时间 出发时间 类型 候选城市'
            source='focus' if board else 'focus semi join detail on focus.service_id=detail.service_id and focus.station_id=detail.orig and focus.dep=detail.dep'
            count=table('本站时刻表',hdr,'select '+stopcols+' from '+source+' order by code,case when seq=first_seq then dep else arr end,train_no')
            for j,name in enumerate(['班次矩阵','最短时间_分钟','平均时间_分钟'],2):
                cols=sorted(right,key=destnames.get)
                s=sheet(name,['出发站 ＼ 到达']+[destnames[k] for k in cols])
                if j==2:
                    vals={(r[0],r[1]):r[j] for r in edges}
                    for i,u in enumerate(sorted(left,key=names.get),1):
                        s.write_row(i,0,[names[u]]+[vals.get((u,k),0) for k in cols])
                else:
                    pos={k:i+1 for i,k in enumerate(cols)}
                    by={}
                    for r in edges:by.setdefault(r[0],[]).append((pos[r[1]],r[j]))
                    for i,u in enumerate(sorted(left,key=names.get),1):
                        s.write(i,0,names[u])
                        for col,val in sorted(by.get(u,[])):s.write(i,col,val,avg if j==4 else None)
            n=table('车次明细','出发站 站码 到达站 到达站码 到达城市 车次 内部车次 始发日期 出发时间 到达时间 历时分钟 目标代码',"""select fs,fc,ts,tc,city_name,display_code,train_no,service_date::varchar,strftime(dep,'%Y-%m-%d %H:%M'),strftime(arr,'%Y-%m-%d %H:%M'),mins,split_part(dest,':',-1) from detail order by fc,dep,train_no,arr""")
            if n!=total:raise ValueError('明细与矩阵合计不一致')
            table('全程停站',hdr,'select '+stopcols+' from calls join chosen using(service_id) order by train_no,service_date,seq')
            table('车站映射','站名 站码 候选城市 城市代码 状态 匹配依据',"select station_name,split_part(station_id,':',3),city_name,city,status,reason from mapping order by station_name")
            s=sheet('使用说明',['统计项','说明']);s.set_column(1,1,110)
            for i,row in enumerate([('研究范围',title+' '+args.origin+('' if board else ' → '+args.dest)),('日期',str(day)+' 本站自然日，按北京时间。矩阵只统计当日从本站发出的方向。'),('车型',args.kind+'，ALL 为全部字头，EMU 按始发日改号规则，G 仅 G 字头'),('计划服务',d.sql('select count(*) from chosen').fetchone()[0]),('本站停站记录',count),('有向班次合计',total),('时刻表','含当日到达或出发。终到不计发出。站到站和站到城市仅列命中目标的服务。'),('去重','同一始发日、内部车次、出发站和目标只计一次，取最短区间。班次矩阵无记录填 0，时间矩阵无记录留空。'),('映射','候选行政归属。站到城市排除同城与缺映射，站到站保留同城不同站。省份按候选归属筛选。'),('隔离服务',len(errors)),('缺日历的可能始发日',','.join(missing) or '无'),('版本',tag+' 计划日历，非实绩或售票证明'),('SHA256',digest),('来源','wensimehrp 与贡献者，CC BY 4.0，CRTDS 加工 https://github.com/wensimehrp/chinese-railway-gtfs/releases')],1):s.write_row(i,0,row)
            s=sheet('隔离记录',['始发日期','内部车次','原因']);s.set_column(2,2,90)
            for i,row in enumerate(errors,1):s.write_row(i,0,row)
        with zipfile.ZipFile(tmp) as z:
            if z.testzip():raise ValueError('工作簿损坏')
        os.replace(tmp,path)
    finally:Path(tmp).unlink(missing_ok=True)
    print(path,count,total,len(edges),len(errors))
    return path
