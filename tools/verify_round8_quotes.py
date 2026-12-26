# -*- coding: utf-8 -*-
"""Independent readback checks for the frozen research artifacts."""
import json,csv,hashlib
from pathlib import Path
from datetime import datetime,timezone
import duckdb
R=Path(__file__).resolve().parents[1];O=R/'reports/round8_quotes';d=duckdb.connect()
def count(name,where=''):
    return d.execute('SELECT count(*) FROM read_parquet(?) '+where,[str(O/(name+'.parquet'))]).fetchone()[0]
checks=[]
for p in O.glob('*.parquet'):
    n=d.execute('SELECT count(*) FROM read_parquet(?)',[str(p)]).fetchone()[0]
    with p.with_suffix('.csv').open(encoding='utf-8-sig',newline='') as f:m=sum(1 for _ in csv.DictReader(f))
    assert n==m;checks.append(dict(path=p.name,rows=n))
assert count('historical_quotes_22538')==22538 and count('matched_subset_5718')==5718
assert count('match_details_5718',"WHERE status!='EXACT_MATCH'")==0
assert count('alias_revalidation_34')==34
assert count('raw_to_quote_lineage')==23023
assert count('raw_to_quote_lineage','WHERE observation_id IS NULL')==451
assert count('historical_quotes_22538',"WHERE price_semantic_status!='QUOTED_FARE_UNKNOWN_TYPE' OR execution_fare IS NOT NULL OR published_fare IS NOT NULL")==0
assert count('historical_quotes_22538','WHERE ticket_saleability IS NOT NULL OR actual_operation IS NOT NULL')==0
assert count('within_response_seat_comparisons',"WHERE seat_a='二等座' AND seat_b='无座' AND amount_a=amount_b")==6786
assert count('city_matrix_all_quotes','WHERE quote_count IS NULL AND mean_quote IS NULL')>0
assert count('city_matrix_all_quotes','WHERE mean_quote=0')==0
assert count('independent_pilot',"WHERE verification_status!='UNVERIFIED'")==0
lineage=O/'raw_to_quote_lineage.parquet';quotes=O/'historical_quotes_22538.parquet'
assert d.execute('SELECT count(*) FROM (SELECT observation_id,count(*) n FROM read_parquet(?) WHERE observation_id IS NOT NULL GROUP BY 1) WHERE n=2',[str(lineage)]).fetchone()[0]==34
assert d.execute('SELECT count(*) FROM (SELECT observation_id FROM read_parquet(?) GROUP BY 1 HAVING count(*)!=1)',[str(quotes)]).fetchone()[0]==0
receipt=json.loads((R/'reports/round7_prices/copy_receipt.json').read_text(encoding='utf8'))
for key,hashkey in [('original','sha256'),('copy','copy_sha256')]:assert hashlib.sha256(Path(receipt[key]).read_bytes()).hexdigest()==receipt[hashkey]
result=dict(data_version='historical-quotes-r8-20261029-v1',generated_at=datetime.now(timezone.utc).isoformat(),audit_date='2026-10-29',source='Actual CSV/Parquet files and immutable original/copy hashes',checks=checks,raw_to_canonical_conservation=True,alias_pairs_34=True,equal_price_distinct_seats_6786_preserved=True,unknown_semantics_and_saleability_preserved=True,missing_matrix_cells_not_zero=True,original_and_copy_unchanged=True)
(O/'final_validation.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
print('PASS:',len(checks),'CSV/Parquet pairs, lineage, aliases, NULL, match predicates and original DB hashes')
