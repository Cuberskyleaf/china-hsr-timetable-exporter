# -*- coding: utf-8 -*-
"""One workbook from a dated, licensed GTFS snapshot."""
import argparse,csv,datetime as dt,json,re,sys,tempfile,os,zipfile
from pathlib import Path
import duckdb,pyarrow as pa,xlsxwriter
from gtfs_archiver import archive_tag,discover_latest_tags,collect_local_archives,sha256_file,ARCHIVE_DIR,ROOT as ARCHIVER_ROOT
from gtfs_mapping import station_mapping,build_tables,_asset
from crtds.gtfs import parse_gtfs,tables,calendar_services
from crtds.config import load_config
ROOT=ARCHIVER_ROOT
CN=dt.timezone(dt.timedelta(hours=8))

def choose(day,offline,tag):
    local=dict(collect_local_archives())
    legacy=ROOT/'reports/evidence_pilot/sources/gtfs_data.zip'
    if legacy.exists():
        local.setdefault('gtfs-20261012-065400',legacy)
    idx_file = ARCHIVE_DIR/'archive_index.json'
    index={r['tag']:r for r in json.loads(idx_file.read_bytes())['archives']} if idx_file.exists() else {}
    if not offline and not tag:
        try:
            tags=discover_latest_tags(10)
            if not tags:raise ValueError('未找到发布版本')
            exact=[x for x in tags if x[5:13]==day.strftime('%Y%m%d')]
            for t in (exact[:1] or tags[:1]):
                if t not in local:local[t]=archive_tag(t)[0]
        except Exception as exc:print('在线更新未成功，尝试已校验的本地版本',exc)
    if tag and tag not in local:
        if offline:raise ValueError('本地没有指定版本')
        local[tag]=archive_tag(tag)[0]
    def rank(t):
        delta=(dt.date.fromisoformat(t[5:13])-day).days
        return (-abs(delta),delta<=0,t)
    for t in sorted([tag] if tag else local,key=rank,reverse=True):
        path=local[t]
        receipt=path.parent/'receipt.json' if path.name=='output_gtfs.zip' else Path(str(path)+('.receipt.json' if Path(str(path)+'.receipt.json').exists() else '.json'))
        meta=json.loads(receipt.read_bytes())
        digest=meta.get('hashes',{}).get('output_gtfs.zip',meta.get('sha256'))
        if not digest or sha256_file(path)!=digest or index.get(t,{}).get('sha256',digest)!=digest:
            raise ValueError('归档校验失败 '+t)
        with zipfile.ZipFile(path) as z:
            if day.strftime('%Y%m%d').encode() not in z.read('calendar_dates.txt'):continue
        data=tables(path.read_bytes())
        active=calendar_services(data,day)
        if any(x['service_id'] in active for x in data['trips.txt']):
            return t,path,digest,meta.get('at') or meta['acquired_at'],data,active
    raise ValueError('没有覆盖该始发日的运行日历。请换日期或指定已归档版本。')

def scope_codes(text,cities,admin):
    result=set()
    for key in re.split('[,，、]',text):
        key=key.strip()
        if key=='全国':return set(cities)
        if not key:raise ValueError('地区名称不能为空')
        found={c for c,n in cities.items() if key in (c,n,n.removesuffix('市'),n.removesuffix('县'),n.removesuffix('林区')) or (n.endswith('自治县') and n.startswith(key) and len(key)>=2)}
        if not found:
            found={c for c in cities if key in (admin.get(c[:2]+'0000',''),admin.get(c[:2]+'0000','').removesuffix('省'),c[:2])}
        if not found or not key:raise ValueError('无法识别地区 '+key+'，请用完整名称或城市代码')
        result.update(found)
    return result

def export(args):
    day=dt.date.fromisoformat(args.date)
    print('正在选择始发日及校验归档…',flush=True)
    tag,path,digest,at,data,active=choose(day,args.offline,args.tag)
    print('使用',tag,'清洗全程停站…',flush=True)
    cfg=load_config(_asset(ROOT,'configs/round3_real.yaml'))
    src=cfg.sources['gtfs'].model_copy(update={'source_version':tag})
    if args.mode!='city':
        from station_export import run
        return run(args,day,tag,digest,data,dict(cfg.gtfs,acquired_at=dt.datetime.fromisoformat(at).astimezone(CN).isoformat()),src,ROOT,scope_codes)
    b,issues=parse_gtfs(path.read_bytes(),dict(cfg.gtfs,service_date=str(day),acquired_at=dt.datetime.fromisoformat(at).astimezone(CN).isoformat()),src)
    n=sum(x['service_id'] in active for x in data['trips.txt'])
    if not b.train_services or n!=len(b.train_services)+len(issues):raise ValueError('服务校验失败')
    d=duckdb.connect();d.execute("set timezone='Asia/Shanghai'")
    for name,rows in [('services',b.train_services),('stops',b.train_stops)]:
        a=pa.Table.from_pylist([x.model_dump() for x in rows])
        d.execute('create table '+name+' as select * from a')
    mapping=station_mapping(b.stations,ROOT)
    post=day>=dt.date(2026,12,28)
    build_tables(d,mapping,'post_20261228' if post else 'earlier')
    cities={r['city']:r['city_name'] for r in mapping if r['city']}
    admin=dict(s.split(maxsplit=1) for s in _asset(ROOT,'reports/evidence_pilot/sources/admin2025.txt').read_text(encoding='utf8').splitlines() if s.strip())
    left=scope_codes(args.origin,cities,admin);right=scope_codes(args.dest,cities,admin)
    codes=sorted(left|right)
    kinds=('G','T','K','D','C') if post else ('G','D','C')
    if args.kind=='G':kinds=('G',)
    if args.kind=='ALL':kinds=tuple(x[0] for x in d.sql('select distinct kind from instances order by kind').fetchall())
    print('匹配城市并按运行实体去重…',flush=True)
    d.execute("""create table selected as select * from instances where kind in (select unnest(?))
    and ((orig in (select unnest(?)) and dest in (select unnest(?))) or
         (dest in (select unnest(?)) and orig in (select unnest(?))))""",[list(kinds),list(left),list(right),list(left),list(right)])
    edges=d.sql('select orig,dest,count(*),min(mins),avg(mins) from selected group by all').fetchall()
    if not edges:raise ValueError('所选范围无可纳入记录，请检查日期、范围和映射。未生成零班次表。')
    d.execute("""create table detail as select i.orig,i.dest,s.display_code,i.kind,s.train_no,
    f.station_name as fs,t.station_name as ts,strftime(u.dep,'%Y-%m-%d %H:%M') dep,
    strftime(v.arr,'%Y-%m-%d %H:%M') arr,i.mins,i.service_id
    from selected i join services s using(service_id)
    join links u on u.service_id=i.service_id and u.city=i.orig
    join links v on v.service_id=i.service_id and v.city=i.dest and u.seq<v.seq
    join mapping f on f.station_id=u.station_id join mapping t on t.station_id=v.station_id
    where epoch(v.arr-u.dep)/60=i.mins
    qualify row_number() over(partition by i.orig,i.dest,i.service_id order by u.seq,v.seq)=1""")
    total=sum(x[2] for x in edges)
    if d.sql('select count(*) from detail').fetchone()[0]!=total:raise ValueError('明细与矩阵不一致')
    active_n=d.sql('select count(distinct service_id) from selected').fetchone()[0]
    label=re.sub(r'[^\w一-龥]+','_',args.origin+'-'+args.dest)[:50]
    folder=ROOT/'导出'/'GTFS';folder.mkdir(parents=True,exist_ok=True)
    target=folder/f'{day}_{label}_{args.kind}_{tag}.xlsx'
    if target.exists():target=target.with_stem(target.stem+'_'+dt.datetime.now().strftime('%H%M%S%f'))
    fd,tmp=tempfile.mkstemp(dir=folder,suffix='.xlsx');os.close(fd)
    try:
        with xlsxwriter.Workbook(tmp,{'constant_memory':True,'strings_to_urls':False,'strings_to_formulas':False,'tmpdir':str(folder)}) as wb:
            head=wb.add_format({'bg_color':'#154763','font_color':'white','bold':True,'valign':'vcenter'})
            num=wb.add_format({'num_format':'0.00'})
            def sheet(name,headers,widths):
                s=wb.add_worksheet(name);s.freeze_panes(1,1);s.set_row(0,25);s.write_row(0,0,headers,head)
                for j,w in enumerate(widths):s.set_column(j,j,w)
                return s
            info=sheet('使用说明',['全国铁路计划服务 · 研究样本','统计口径及质量'],[29,106])
            for i,row in enumerate([('始发日期',str(day)),('发布版本',tag),('范围',args.origin+' ↔ '+args.dest+'，双向'),('列车字头',' / '.join(kinds)),('全包目标日服务 / 隔离',f'{n} / {len(issues)}'),('范围内唯一服务',active_n),('有向城市对',len(edges)),('班次矩阵合计',total),('行列及空白','行出发，列到达。班次矩阵无直达班次（含同城）填 0；最短/平均时间矩阵无班次留空。'),('班次与时长','每方向每运行实体一次。多站取最短区间，平均值按服务等权，单位分钟。'),('停站表','仅列命中范围的列车，保留全程及跨日日期。按内部车次关联。'),('行政映射','2025区划与铁路服务城市候选（省直辖县级行政区单列保留），未核验目标日行政归属。未匹配站保留在站表。'),('全包未匹配站',sum(not x['city'] for x in mapping)),('数据限制','GTFS 日历计划服务。发布版本与始发日可不同。未核验实际开行、可售性或全国完整率。'),('版本差异','同日发布' if tag[5:13]==day.strftime('%Y%m%d') else '非同日发布，按所选始发日的日历筛选，可能存在预览或历史覆盖缺失'),('来源','wensimehrp 与贡献者，CC BY 4.0，CRTDS 清洗聚合，https://creativecommons.org/licenses/by/4.0/'),('发布地址','https://github.com/wensimehrp/chinese-railway-gtfs/releases/tag/'+tag),('SHA256',digest)],1):info.write_row(i,0,row)
            names=[cities[c] for c in codes]
            for j,title in enumerate(['班次矩阵','最短时间_分钟','平均时间_分钟'],2):
                s=sheet(title,['出发 ＼ 到达']+names,[25]);s.set_column(1,len(codes),18,num if j==4 else None)
                values={(r[0],r[1]):r[j] for r in edges}
                default=0 if j==2 else None
                for i,u in enumerate(codes,1):s.write_row(i,0,[cities[u]]+[values.get((u,v),default) for v in codes])
            def table(title,headers,widths,sql):
                s=sheet(title,headers.split(),widths);cur=d.execute(sql);i=0
                while batch:=cur.fetchmany(4000):
                    for row in batch:
                        i+=1;s.write_row(i,0,row)
                s.autofilter(0,0,i,len(widths)-1)
            print('写入',total,'条班次明细及全程停站…',flush=True)
            table('车次明细','出发城市 到达城市 车次 字头 内部车次 上车站 下车站 出发日期时间 到达日期时间 历时分钟 出发城市码 到达城市码',[22,22,18,9,20,18,18,23,23,12,15,15],"""select a.city_name,b.city_name,display_code,kind,train_no,fs,ts,dep,arr,mins,orig,dest from detail join (select distinct city,city_name from mapping) a on orig=a.city join (select distinct city,city_name from mapping) b on dest=b.city order by orig,dest,dep,train_no""")
            table('全程停站','车次 内部车次 站序 站名 站码 候选城市 到达日期时间 出发日期时间 映射状态',[18,20,9,20,12,22,23,23,18],"""select display_code,train_no,seq,station_name,code,city_name,strftime(arr,'%Y-%m-%d %H:%M'),strftime(dep,'%Y-%m-%d %H:%M'),status from links join services using(service_id) join mapping using(station_id) where service_id in (select service_id from selected) order by train_no,seq""")
            table('车站映射','站码 站名 服务城市 候选城市 行政代码 状态 依据',[12,22,20,24,14,18,36],'select code,station_name,service_city,city_name,city,status,reason from mapping order by city,code')
            s=sheet('隔离记录',['全包行号','内部车次','原因'],[14,22,100])
            for i,(line,obj,msg) in enumerate(issues,1):s.write_row(i,0,[line,obj['trip']['trip_id'],msg.splitlines()[1][:100]])
        with zipfile.ZipFile(tmp) as z:
            if z.testzip():raise ValueError('Excel 文件损坏')
        os.replace(tmp,target)
    finally:Path(tmp).unlink(missing_ok=True)
    print('已导出',target,flush=True)
    return target

if __name__=='__main__':
    parser=argparse.ArgumentParser(description='免费 GTFS 计划班次一键导出')
    parser.add_argument('--date');parser.add_argument('--origin',default='全国');parser.add_argument('--dest',default='全国')
    parser.add_argument('--mode',choices=['city','station','station-city','board'],default='city')
    parser.add_argument('--kind',choices=['EMU','G','ALL']);parser.add_argument('--offline',action='store_true');parser.add_argument('--tag')
    args=parser.parse_args()
    if not args.date:
        print('本地发布日：',' '.join(t[5:13] for t,_ in collect_local_archives()))
        args.mode={'1':'city','2':'station','3':'station-city','4':'board'}.get(input('1 城市双向  2 站到站  3 站到城市  4 本站全天时刻表 [1]：').strip() or '1')
        if not args.mode:sys.exit('无效模式')
        args.date=input(('计划始发日' if args.mode=='city' else '本站自然日')+' YYYY-MM-DD：').strip()
        args.origin=input('出发范围（多项用顿号，站点模式可填广州南、IZQ、广东省，回车全国）：').strip() or '全国'
        if args.mode!='board':args.dest=input('到达范围（回车全国）：').strip() or '全国'
        args.kind=input('车型 EMU / G / ALL（时刻表默认ALL，其他默认EMU）：').strip().upper()
        args.offline=input('回车使用本地归档，输入 Y 联网检查免费更新：').strip().upper()!='Y'
    args.kind=args.kind or ('ALL' if args.mode=='board' else 'EMU')
    if args.kind not in ('G','EMU','ALL'):sys.exit('无效车型')
    try:export(args)
    except Exception as exc:sys.exit('导出失败：'+str(exc))
