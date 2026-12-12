import json,math,statistics as st
gm=lambda v: math.exp(sum(map(math.log,v))/len(v))
ok=lambda r: r.get('metrics') and r.get('ejected_s') is None
import os
# a selector whose recording is missing (e.g. the rule, live13/14) is skipped
ld=lambda f:[json.loads(l) for l in open(f'results/{f}.jsonl') if l.strip()] if os.path.exists(f'results/{f}.jsonl') else []
def metric(r):
    g=r['goal']; m=r['metrics']
    if 'rt_mean_us' in m: return m['rt_mean_us']
    if g=='tail': return m.get('p99_us') or m.get('req_p99_us')
    if 'rps' in m: return 1/m['rps']
    k=next(iter(m)); return m[k] if r.get('dir','low')=='low' else 1/m[k]
out={}
for name,base,sel in (('held3','live16',{'jev':('live16','agent jev'),'h2o':('live12','agent h2o'),'rule':('live14','agent rule')}),
                      ('pp5','live15',{'jev':('live15','agent jev'),'h2o':('live11','agent h2o'),'rule':('live13','agent rule')})):
    B=ld(base)
    if not B: continue        # this set was not recorded
    D={k:ld(f) for k,(f,_) in sel.items()}
    sel={k:v for k,v in sel.items() if D[k]}
    per={}
    for c in sorted({r['case'] for r in B}):
        b=st.median([metric(r) for r in B if ok(r) and r['case']==c and r['mode']=='fixed start'])
        fb=[metric(r) for r in B if ok(r) and r['case']==c and r['mode']=='fixed best'] or [b]
        row={'best':st.median(fb)/b}
        for k,(f,mode) in sel.items():
            v=[metric(r) for r in D[k] if ok(r) and r['case']==c and r['mode']==mode]
            row[k]=st.median(v)/b
        per[c]=row
    groups={'all':list(per)} if name=='pp5' else {'tail':[c for c in per if c.endswith('@tail')],'runtime':[c for c in per if c.endswith('@runtime')]}
    for g,cs in groups.items():
        s={k:gm([per[c][k] for c in cs]) for k in [*sel,'best']}
        gap={k:(1-s[k])/(1-s['best']) for k in sel}
        print(name,g,len(cs),' '.join(f'{k} {v:.2f}' for k,v in s.items()),'| gap closed',' '.join(f'{k} {100*v:.0f}%' for k,v in gap.items()))
        out[f'{name}_{g}']={'sel':s,'gap':gap,'n':len(cs)}
    out[name+'_per']=per
    for c,r in per.items(): print('   %-28s'%c,' '.join(f'{k} {v:.3f}' for k,v in r.items()))
# phases
P=ld('phases')+ld('phases2')
if P:                         # the changing workload was recorded
    keys=[('p1_rt_mean_us',1),('p2_events_per_s',-1),('p3_rps',-1)]
    M={}
    for r in P:
        if ok(r): M.setdefault(r['mode'],[]).append(r['metrics'])
    med={m:{k:st.median(x[k] for x in v) for k,_ in keys} for m,v in M.items()}
    best={k:(min if d==1 else max)(med[m][k] for m in med if m.startswith('fixed')) for k,d in keys}
    ph={}
    for m in sorted(med):
        c=[(med[m][k]/best[k]) if d==1 else (best[k]/med[m][k]) for k,d in keys]; ph[m]=c+[gm(c)]
        print('phases %-15s'%m,' '.join('%.2f'%x for x in ph[m]))
    for r in P:
        if r['mode'] in ('agent h2o','agent rule'): print(r['mode'],[(x.get('was'),x.get('choice')) for x in r['agent'] if 'switch' in x])
    out['phases']=ph
json.dump(out,open('results/eval2_summary.json','w'),indent=1)
