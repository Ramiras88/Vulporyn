"""Summarize synthetic runs. Input: paths to measure.py JSONL files."""
import json,sys
from pathlib import Path
from statistics import median

metrics='ready_ms private_mib tree_mib rss_mib idle_cpu idle_gpu idle_vram load_cpu load_gpu rows_ms p50_ms p95_ms'.split()
print('test / tabs | '+' | '.join(metrics))
for src in sys.argv[1:]:
    rows=[json.loads(line) for line in Path(src).read_text().splitlines()]
    for n in (1,10):
        g=[row for row in rows if row['tabs']==n]
        if sorted(row['run'] for row in g)!=list(range(1,6)) or not all(row['inputs'] and row['rows_ms']>0 for row in g):
            sys.exit('Incomplete sample: '+src)
        print(Path(src).stem,n,'|',' | '.join(str(median(r[k] for r in g)) if all(r.get(k)!=None for r in g) else 'n/a' for k in metrics))
