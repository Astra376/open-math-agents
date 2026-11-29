"""Build deterministic ranked, paged catalogs from cached official product manifests."""
import argparse, csv, gzip, hashlib, json, math, re, statistics
from pathlib import Path
from datetime import datetime
from collections import Counter, defaultdict
from contextlib import contextmanager
import numpy as np
from scipy.spatial import cKDTree
from fetch import BASE,CACHE,MAST
OUT=BASE/'public'/'discovery'
PAGE=256
PREFIX={'tess':'TIC','kepler':'KIC','k2':'EPIC'}
def packed(x):
 return json.dumps(x,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
def write(path,x):
 path.parent.mkdir(parents=True,exist_ok=True)
 b=packed(x)
 path.write_bytes(gzip.compress(b,mtime=0,compresslevel=6) if path.suffix=='.gz' else b)
def read(name):return json.loads((CACHE/name).read_text())
@contextmanager
def table(key):
 with gzip.open(CACHE/(key+'.gz'),'rt',encoding='utf-8-sig',newline='') as f:
  yield csv.DictReader(l for l in f if l.strip() and not l.startswith('#'))
def number(x,n=None,positive=False):
 try:
  y=float(x)
  return (round(y,n) if n is not None else y) if math.isfinite(y) and (not positive or y>0) else None
 except (TypeError,ValueError):return None
def refid(s):
 m=re.search(r'\d+',s or '')
 return int(m[0]) if m else None
def xyz(ra,dec):
 ra,dec=np.radians(ra),np.radians(dec)
 return np.column_stack([np.cos(ra)*np.cos(dec),np.sin(ra)*np.cos(dec),np.sin(dec)])
def signals(jobs):
 by_id=defaultdict(list);points=[];records=[];total={}
 # Every catalog row represents an event hypothesis, including false positives and TCEs.
 for source in ('ps','toi','koi','k2','tce'):
  key='nea-'+('time-' if source in ('ps','k2') else '')+source
  with table(key)as rows:
   count=0
   for r in rows:
    count+=1
    if source=='ps':
     mid='tess';uid=refid(r['tic_id']);name=r['pl_name'];disp='CONFIRMED';p,t,d='pl_orbper','pl_tranmid','pl_trandur';std=r.get('pl_tsystemref') or 'archive time standard unspecified'
    elif source=='toi':
     mid='tess';uid=refid(r['tid']);name='TOI-'+r['toi'];disp=r['tfopwg_disp'] or 'TOI';p,t,d='pl_orbper','pl_tranmid','pl_trandurh';std='BJD'
    elif source=='koi':
     mid='kepler';uid=int(r['kepid']);name=r['kepoi_name']+(' / '+r['kepler_name'] if r['kepler_name'] else '');disp=r['koi_disposition'];p,t,d='koi_period','koi_time0bk','koi_duration';std='BKJD'
    elif source=='k2':
     mid='k2';uid=refid(r['epic_hostname']);name=r['pl_name'];disp=r['disposition'];p,t,d='pl_orbper','pl_tranmid','pl_trandur';std=r.get('pl_tsystemref') or 'archive time standard unspecified'
    else:
     mid='kepler';uid=int(r['kepid']);name=f'KIC {uid} TCE {r["tce_plnt_num"]}';disp='TCE';p,t,d='tce_period','tce_time0bk','tce_duration';std='BKJD'
    epoch=number(r[t],8)
    if std=='BKJD':
     epoch=round(2454833+epoch,8) if epoch is not None else None;std='BJD_TDB'
    rec=[source,name,disp,number(r[p],10,True),epoch,number(r[d],7,True),std]
    if uid is not None:by_id[mid,uid].append(rec)
    ra,dec=number(r['ra']),number(r['dec'])
    if ra is not None and dec is not None:
     points.append((ra,dec));records.append(rec)
   if count==0 or count>=1000000:raise ValueError('catalog truncated '+key)
   total[source]=count
 for j in jobs:
  if j['kind']!='tce':continue
  count=0
  with table(j['key'])as rows:
   for r in rows:
    count+=1
    uid=int(r['ticid']);name='TIC '+str(uid)+' TCE '+r['tce_plnt_num']+' '+r['sectors']
    rec=['tess_tce',name,'TCE',number(r['tce_period'],9,True),number(r['tce_time0'],7,True),number(r['tce_duration'],6,True),'BJD_TDB']
    by_id['tess',uid].append(rec)
  total['tess_tce']=total.get('tess_tce',0)+count
 coords=np.array(points);tree=cKDTree(xyz(coords[:,0],coords[:,1]));return by_id,tree,records,total

PAT={
 'tess':re.compile(r'uri=(mast:TESS/product/(tess\d+-s(\d+)-(\d{16})-\d+-s_lc\.fits))'),
 'kepler':re.compile(r'uri=(mast:Kepler/url/missions/kepler/lightcurves/(\d{4})/(\d{9})/+kplr(\d{9})-(\d+)_(llc|slc)\.fits)'),
 'k2':re.compile(r'\s(c(\d+)/(\d{9})/(\d{5})/ktwo(\d{9})-c(\d+)_(llc|slc)\.fits)\s*$')
}
def products(mission,jobs):
 ids={};templates=[];temp_ids={};input_counts={};base='https://mast.stsci.edu/api/v0.1/Download/file/?uri='
 for j in jobs:
  if j['mission']!=mission or j['kind']!=('checksums' if mission=='k2' else 'products'):continue
  segment=j['segment'];n=0
  with gzip.open(CACHE/(j['key']+'.gz'),'rt')as f:
   for line in f:
    if line.startswith('#') or not line.strip():continue
    m=PAT[mission].search(line)
    if m is None:raise ValueError(j['key']+' unparsed line '+line[:175])
    if mission=='tess':
     uid=int(m[4]);assert segment==int(m[3]);uri=m[1];form=uri.replace(m[4],'{p16}');cadence='2 min'
    elif mission=='kepler':
     uid=int(m[4]);assert m[3]==m[4] and m[2]==m[4][:4]
     uri=m[1];form=uri.replace('/'+m[2]+'/','/{p4}/').replace(m[4],'{p9}');cadence='long' if m[6]=='llc' else 'short'
    else:
     uid=int(m[5]);assert m[3]==m[5][:4]+'00000' and m[4]==m[5][4:6]+'000' and int(m[2])==segment
     uri=MAST+'k2/lightcurves/'+m[1]
     form=uri.replace('/'+m[3]+'/'+m[4]+'/','/{k2a}/{k2b}/').replace('ktwo'+m[5],'ktwo{p9}');cadence='long' if m[7]=='llc' else 'short'
    identity=(segment,cadence,form)
    if identity not in temp_ids:
     temp_ids[identity]=len(templates);templates.append([segment,cadence,form])
    ids.setdefault(uid,[]).append(temp_ids[identity]);n+=1
  if not n:raise ValueError('No products '+j['key'])
  input_counts[j['key']]=n
 print(mission,'identified',len(ids),'hosts',sum(input_counts.values()),'products',flush=True)
 return ids,templates,input_counts

def attributes(mission,ids,jobs):
 coords={};noise=defaultdict(list);quality={};excluded=set()
 if mission=='tess':
  for j in jobs:
   if j['kind']=='coordinates' and j['mission']=='tess':
    with table(j['key'])as rows:
     for r in rows:
      uid=int(r['TICID'])
      if uid in ids:coords[uid]=[number(r['RA'],6),number(r['Dec'],6),number(r['Tmag'],2)]
   if j['kind']=='tic_positions':
    with gzip.open(CACHE/(j['key']+'.gz'),'rt')as f:
     for r in json.load(f)['data']:
      uid=int(r['ID'])
      if uid in ids:coords[uid]=[number(r['ra'],6),number(r['dec'],6),number(r['Tmag'],2)]
   if j['kind']=='cdpp':
    with table(j['key'])as rows:
     normalized={h.lower().strip():h for h in rows.fieldnames}
     kid=next(h for h in normalized if 'tic' in h and ('id'in h or h=='tic'))
     kcd=next(h for h in normalized if re.search(r'06p0|6[._]0(?:_?h|$)|6hr|6.0 hour',h))
     for r in rows:
      uid=refid(r[normalized[kid]])
      if uid in ids and (val:=number(r[normalized[kcd]],1,True)) is not None:noise[uid].append(val)
  for uid,vals in noise.items():quality[uid]=[round(statistics.median(vals),1)]
 elif mission=='kepler':
  with table('kepler-coordinate') as rows:
   for r in rows:
    uid=refid(r['target_name'])
    if uid in ids:coords[uid]=[number(r['s_ra'],6),number(r['s_dec'],6),None]
  with table('kepler-star') as rows:
   for r in rows:
    uid=int(r['kepid'])
    if uid in ids:
     coords[uid]=[number(r['degree_ra'],6),number(r['degree_dec'],6),number(r['kepmag'],2)]
     quality[uid]=[number(r['rrmscdpp06p0'],1,True),number(r['dutycycle'],4,True),number(r['st_radius'],3,True)]
 else:
  with table('k2-star') as rows:
   for r in rows:
    uid=int(r['ktc_k2_id'])
    if uid not in ids:continue
    kind=r['objtype'].split('.')[0]
    if kind not in ('null','Bright Stars','Special Stars',''):excluded.add(uid);continue
    coords[uid]=[number(r['sci_ra'],6),number(r['sci_dec'],6),number(r['kp'],2)]
    val=number(r['sci_Cdpp6_0'],1,True)
    if val and r['sci_archive_class']=='KLC':noise[uid].append(val)
  for uid,v in noise.items():quality[uid]=[round(statistics.median(v),1)]
 return coords,quality,excluded

def emit(mission,manifest,jobs,catalogs,aliases):
 by_id,tree,recs,_=catalogs
 ids,templates,cnt=products(mission,jobs);coord,quality,excluded=attributes(mission,ids,jobs)
 print(mission,'joined positions and noise',len(coord),len(quality),flush=True)
 for uid in excluded:ids.pop(uid,None)
 valid=[(uid,v[0],v[1]) for uid,v in coord.items() if uid in ids and v[0] is not None and v[1] is not None]
 near={}
 for off in range(0,len(valid),30000):
  chunk=valid[off:off+30000];u,ra,dec=zip(*chunk)
  for key,ix in zip(u,tree.query_ball_point(xyz(ra,dec),2*math.sin(math.radians(2/3600)/2))):
   if ix:near[key]=ix
 ranked=[];signal_count=0;full_count=0;source_counts=Counter();product_counts=Counter()
 for uid,pids in ids.items():
  pid=sorted(set(pids));segments={templates[p][0] for p in pid};visits=len(segments);full_count+=len(pid)
  for i in segments:product_counts[i]+=1
  ra,dec,mag=coord.get(uid,(None,None,None))
  q=quality.get(uid,[]);cdpp=q[0] if q else None
  # More independent observing intervals plus lower measured 6-hour noise.
  # A bounded brightness term applies only to targets without measured CDPP.
  sensitivity=max(0,min(7,math.log2(1600/cdpp))) if cdpp else (max(0,min(2,(15-mag)/4)) if mag is not None else 0)
  score=round(4*math.log2(1+visits)+sensitivity,3)
  known=[[*x,'id'] for x in by_id.get((mission,uid),[])]
  seen={(x[0],x[1]) for x in known}
  for ix in near.get(uid,[]):
   event=recs[ix];key=(event[0],event[1])
   if key not in seen:known.append([*event,'within_2_arcsec']);seen.add(key)
  if known: signal_count+=1
  known.sort(key=lambda x:(x[0],x[1]))
  for s in {k[0] for k in known}:source_counts[s]+=1
  for k in known:
   if k[0] not in ('tess_tce','tce'):
    for name in k[1].split(' / '):aliases.setdefault(name.lower(),set()).add(PREFIX[mission].lower()+'-'+str(uid))
  ranked.append(([uid,ra,dec,mag,pid,known,q,score],visits))
 ranked.sort(key=lambda it:(-it[0][7],-it[1],it[0][0]))
 sky={}
 for row,_ in ranked:
  uid,ra,dec=row[:3]
  if ra is None or dec is None:continue
  x,y=int((ra%360)//4),min(44,int((dec+90)//4))
  tile=sky.setdefault((x,y),dict(ra=x*4+2,dec=y*4-88,n=0,target=PREFIX[mission].lower()+'-'+str(uid)))
  tile['n']+=1
 write(OUT/mission/'sky.json',list(sky.values()))
 buckets=[{} for _ in range(256)]
 for start in range(0,len(ranked),PAGE):
  rows=[]
  for rank,(r,visits) in enumerate(ranked[start:start+PAGE],start):
   buckets[r[0]%256][r[0]]=rank;rows.append(r)
  write(OUT/mission/'pages'/f'{start//PAGE:04}.json.gz',rows)
 for i,d in enumerate(buckets):write(OUT/mission/'lookup'/f'{i:02x}.json.gz',d)
 manifest['missions'][mission]={'hosts':len(ids),'products':full_count,'pages':math.ceil(len(ids)/PAGE),'templates':templates,'segments':sorted(product_counts),'hosts_by_segment':dict(sorted(product_counts.items())),'with_catalog_events':signal_count,'with_six_hour_cdpp':sum(1 for u in quality if u in ids and quality[u][0]),'without_catalog_match':len(ids)-signal_count,'with_coordinates':len(valid),'excluded_documented_nonstellar_apertures':len(excluded),'input_product_rows':sum(cnt.values()),'hosts_with_matches_by_source':dict(source_counts)}
 print(mission,'written',len(ids),'hosts',full_count,'unique products',flush=True)
def main():
 sources=read('sources.json')+read('checksum-sources.json')+read('supplementary.json')+read('tess-stat-sources.json')
 # Fails on missing source files. An explicitly selected partial source list is recorded.
 if (CACHE/'tic-positions.json').exists():sources+=read('tic-positions.json')
 source_docs=[];included=[]
 for j in sources:
  if j['mission']=='k2' and j['kind']=='products' or j['key'] in ('nea-ps','nea-k2'):continue
  if j['kind'] in ('tce','cdpp') and not (CACHE/(j['key']+'.gz')).exists():
   source_docs.append({**j,'status':'unavailable'});continue
  source_docs.append({**j,'status':'ingested','sha256':(CACHE/(j['key']+'.sha256')).read_text()});included.append(j)
 manifest={'version':1,'as_of':(CACHE/'asof.txt').read_text(),'page_size':PAGE,'missions':{},'sources_url':'/discovery/sources.json.gz','sector_inventories_url':'/discovery/sector-inventories.json','catalog_match_radius_arcsec':2,'ranking':'Within each mission: 4 × log2(1 + distinct observed segments) plus clamp(log2(1600 / measured six-hour CDPP in ppm), 0, 7). Without CDPP, use clamp((15 − magnitude) / 4, 0, 2), or zero when magnitude is missing. Ties use more segments then smaller catalog ID. This is a search-efficiency heuristic, not a discovery probability.'}
 catalogs=signals(included);manifest['catalog_rows']=catalogs[3];aliases={}
 for k in ('tess','kepler','k2'):emit(k,manifest,included,catalogs,aliases)
 inventory=read('extended-inventories.json')
 manifest['sector_inventories']=dict(Counter(j['project'] for j in inventory))
 write(OUT/'sector-inventories.json',inventory);write(OUT/'sources.json.gz',source_docs)
 write(OUT/'aliases.json.gz',{k:sorted(v)for k,v in sorted(aliases.items())});write(OUT/'manifest.json',manifest)
if __name__=='__main__': main()
