from pathlib import Path
import duckdb,json,hashlib
o=Path('reports/round8_dates')
d=duckdb.connect()
d.read_parquet(str(o/'detail.parquet')).create_view('v')
d.read_parquet('reports/round8_quotes/historical_quotes_22538.parquet').create_view('q')
t=d.sql("""select v.*,q.normalized_seat_name,q.price,q.price_semantic_status from v join q using(observation_id) where local_status='DURATION_ANCHORED' and gtfs12 in ('AGREES','NO_ACTIVE_TRIP') and gtfs24 in ('AGREES','NO_ACTIVE_TRIP')""")
t.write_csv(str(o/'conservative.csv'),header=True)
t.write_parquet(str(o/'conservative.parquet'))
print(d.read_parquet(str(o/'conservative.parquet')).count('*').fetchone(),d.sql('select local_status,count(*),sum(sequence_gap::int) from v group by all').fetchall())
(o/'说明.md').write_text("""# 中途上车日期复核

限定旧库同车、同始发日计划区段。按原站序定位，累加相邻到发钟点差的非负模1440值，得到最短经过时间。每段仍可能增加整数个全天。只有同车同始发日的走廊历时与该段最短时间完全一致，才排除该段额外全天。明确停站分钟可补足到发之间的间隔。始发到上车前全部间隔受约束、站序连续、推导日期与两项请求一致，才进入 anchored。anchor_intervals 为快照ID、站序区间、源历时。仅上车后历时不能反证上车日期。

16611条中7274条有完整本地历时依据，均为始发当日上车。保守表再排除24条存在GTFS时钟或顺序差异的记录，保留7250条。无活跃日历不视为冲突或支持。其余9337条仅保留下界，confirmed_offset 为空。两版GTFS按始发日、内部车次、站数、首末站、区间站码、全程钟点和区间历时比对，未逐一核实其他中间站码，共同上游不能独立背书。跳号记录不升格。

overnight 中12条来自3个报价响应，始发10月20日，查询10月21日，钟点证明至少一次跨夜，两版计划日历均支持次日上车。缺完整上车前历时约束，仍不升格。所有结论限计划匹配，价型、实际开行和可售性未知。数据关联键为 observation_id，快照来自第七轮副本。复现顺序为 tools/round8_dates.py 和 tools/round8_release_dates.py。
""",encoding='utf8')
p=o/'manifest.json'
x=json.loads(p.read_bytes())
for f in [o/'说明.md',o/'conservative.csv',o/'conservative.parquet',Path(__file__)]:x['hashes'][str(f)]=hashlib.sha256(f.read_bytes()).hexdigest()
p.write_text(json.dumps(x,ensure_ascii=False,indent=2),encoding='utf8')
