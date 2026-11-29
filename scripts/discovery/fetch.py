"""Download public archive inventories. Cache keys use upstream relative filenames.
Run with --refresh to re-download and atomically replace cache entries."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urljoin, urlencode
import csv, gzip, hashlib, io, json, re, sys, time
from datetime import date

BASE = Path(__file__).resolve().parent
CACHE = BASE / 'work'
CACHE.mkdir(exist_ok=True)
MAST = 'https://archive.stsci.edu/missions/'
MIT = 'https://tess.mit.edu/public/target_lists/target_lists.html'
NEA = 'https://exoplanetarchive.ipac.caltech.edu/TAP/sync?'
QUERIES = {
 'ps': 'select pl_name,hostname,tic_id,ra,dec,pl_orbper,pl_tranmid,pl_trandur from ps where default_flag=1 order by pl_name',
 'toi':'select toi,tid,tfopwg_disp,ra,dec,pl_orbper,pl_tranmid,pl_trandurh from toi order by toi',
 'koi':'select kepid,kepoi_name,kepler_name,koi_disposition,ra,dec,koi_period,koi_time0bk,koi_duration from cumulative order by kepoi_name',
 'k2':'select pl_name,hostname,epic_hostname,disposition,ra,dec,pl_orbper,pl_tranmid,pl_trandur from k2pandc where default_flag=1 order by pl_name',
}
def open_url(url, timeout=90):
 return urlopen(Request(url,headers={'User-Agent':'Transit-Atlas-public-observation-index/1'}),timeout=timeout)
def html(url):
 for n in range(4):
  try:
   with open_url(url) as r:return r.read().decode()
  except OSError:
   if n==3: raise
   time.sleep(2+n*3)
def links(url):
 return re.findall(r'href=["\']([^"\']+?)["\']',html(url),re.I)
def sources():
 jobs=[]
 def add(key,url,mission,kind,segment=None):
  jobs.append(dict(key=key,url=url,mission=mission,kind=kind,segment=segment))
 tess=MAST+'tess/download_scripts/sector/'
 for f in links(tess):
  m=re.fullmatch(r'tesscurl_sector_(\d+)_lc\.sh',f)
  if m:add('tess-'+m[1],urljoin(tess,f),'tess','products',int(m[1]))
 versions={}
 for f in links(MIT):
  m=re.fullmatch(r'2m/all_targets_S(\d+)_v(\d+)\.csv',f,re.I)
  if m and int(m[2])>versions.get(int(m[1]),(0,None))[0]:versions[int(m[1])]=(int(m[2]),urljoin(MIT,f))
 for s,(_,url) in versions.items():
  if any(j['mission']=='tess' and j['segment']==s for j in jobs): add(f'mit-{s}',url,'tess','coordinates',s)
 for mission,folder,regex in [('kepler','kepler/download_scripts/lightcurves/',r'kepler_lightcurves_Q(\d+)_(long|short)\.sh'),('k2','k2/download_scripts/lightcurves/all/',r'c(\d+)_lc_all_wget.txt')]:
  url=MAST+folder
  for f in links(url):
   m=re.fullmatch(regex,f)
   if m:add(f,urljoin(url,f),mission,'products',int(m[1]))
 add('k2-star',MAST+'k2/catalogs/k2_ktc_epic_science_v.csv.gz','k2','stars')
 add('kepler-star',MAST+'kepler/catalogs/kepler_stellar_17.csv.gz','kepler','stars')
 for k,q in QUERIES.items():add('nea-'+k,NEA+urlencode({'query':q,'format':'csv','maxrec':1000000}),k,'ephemerides')
 return sorted(jobs,key=lambda j:(j['mission'],j['kind'],j['segment'] or 0,j['key']))
def download(job,refresh=False):
 dest=CACHE/(job['key']+'.gz')
 if dest.exists() and not refresh:return
 for n in range(5):
  try:
   digest=hashlib.sha256()
   with open_url(job['url']) as r, dest.with_suffix('.tmp').open('wb') as out:
    total=0
    def chunks():
     nonlocal total
     while (buf:=r.read(1<<17)):
      total+=len(buf);digest.update(buf);yield buf
    if job['url'].endswith('.gz'):
     for b in chunks():out.write(b)
    else:
     with gzip.GzipFile(filename='',mtime=0,fileobj=out,mode='wb',compresslevel=1) as z:
      for b in chunks():z.write(b)
    if r.headers.get('content-length') and int(r.headers['content-length'])!=total:raise ValueError(f'incomplete {total}')
    if total==0:raise ValueError('empty')
   dest.with_suffix('.tmp').replace(dest)
   dest.with_suffix('.sha256').write_text(digest.hexdigest())
   print(job['key'],total,flush=True)
   return
  except Exception as e:
   if n==4: raise
   print('retry',job['key'],str(e),flush=True);time.sleep(2+n*3)
def main():
 jobs=sources();(CACHE/'sources.json').write_text(json.dumps(jobs));(CACHE/'asof.txt').write_text(str(date.today()))
 print('Inventories to fetch',len(jobs),flush=True)
 # Interleave missions so a single long-running archive cannot block the others.
 jobs=sorted(jobs,key=lambda j:(0 if j['kind']=='ephemerides' else 1 if j['kind']=='stars' else 2,j['segment'] or 0,j['mission']))
 with ThreadPoolExecutor(max_workers=10) as pool:
  list(pool.map(lambda j:download(j,'--refresh' in sys.argv),jobs))
if __name__=='__main__': main()
