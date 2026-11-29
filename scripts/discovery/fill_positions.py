"""Resolve two-minute product IDs missing from MIT's sector pointing tables using TICv8.2."""
from fetch import *
def main():
 # Only resolve published two-minute products absent from the corresponding MIT lists.
 from build import table,products
 sources=json.loads((CACHE/'sources.json').read_text())
 products_by_id,_,_=products('tess',sources)
 have=set()
 for j in sources:
  if j['kind']=='coordinates' and j['mission']=='tess':
   with table(j['key'])as rows:have.update(int(r['TICID']) for r in rows)
 missing=sorted(products_by_id.keys()-have)
 jobs=[]
 for i in range(0,len(missing),100):
  uids=sorted(missing)[i:i+100]
  request={'service':'Mast.Catalogs.Filtered.Tic','params':{'columns':'ID,ra,dec,Tmag','filters':[{'paramName':'ID','values':list(map(str,uids))}]},'format':'json','pagesize':1000}
  url='https://mast.stsci.edu/api/v0/invoke?'+urlencode({'request':json.dumps(request,separators=(',',':'))})
  job=dict(key='mast-tic-'+str(i//100),url=url,mission='tess',kind='tic_positions',segment=None)
  download(job,'--refresh' in sys.argv)
  with gzip.open(CACHE/(job['key']+'.gz'),'rt')as f:
   catalog=json.load(f)
   if catalog.get('status')!='COMPLETE': raise ValueError('Incomplete TIC query')
   print('Resolved',len(catalog['data']),'of',len(uids),flush=True)
  jobs.append(job)
 (CACHE/'tic-positions.json').write_text(json.dumps(jobs))
if __name__=='__main__':main()
