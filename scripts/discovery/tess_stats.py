from fetch import *
from concurrent.futures import ThreadPoolExecutor
def main():
 jobs=[]
 for k in ('tce','cdpp'):
  url=MAST+'tess/catalogs/'+k+'/'
  for f in links(url):
   m=re.match(r'tess\d+-s(\d+)-s(\d+)(?:-\d+)?_(?:dvr-tcestats|rms-cdpp)\.csv$',f)
   if m and (k=='tce' or m[1]==m[2]):
    jobs.append(dict(key=f,url=url+f,mission='tess',kind=k,segment=[int(m[1]),int(m[2])]))
 for k in ('ps','k2'):
  q=QUERIES[k].replace('pl_trandur ','pl_trandur,pl_tsystemref ')
  jobs.append(dict(key='nea-time-'+k,url=NEA+urlencode(dict(query=q,format='csv',maxrec=1000000)),mission=k,kind='ephemerides',segment=None))
 (CACHE/'tess-stat-sources.json').write_text(json.dumps(jobs))
 with ThreadPoolExecutor(10)as p:list(p.map(lambda j:download(j,'--refresh' in sys.argv),jobs))
if __name__=='__main__':main()
