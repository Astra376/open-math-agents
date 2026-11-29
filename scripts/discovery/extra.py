"""Inspect published sector inventories and download K2's per-product checksum files."""
from fetch import *
import concurrent.futures as cf
def checksum_jobs():
 url=MAST+'k2/lightcurves/'
 return [dict(key='k2-c'+m[1],url=urljoin(url,f),mission='k2',kind='checksums',segment=int(m[1])) for f in links(url) if (m:=re.fullmatch(r'ktwo_lightcurves_manifest_c(\d+)\.sha256',f))]
def inventories():
 for project,base,pattern in [
  ('qlp','https://archive.stsci.edu/hlsps/qlp/',r'hlsp_qlp_tess_ffi_s(\d+)_tess_v\d+_llc-fits\.sh'),
  ('tess-spoc','https://archive.stsci.edu/hlsps/tess-spoc/',r'hlsp_tess-spoc_tess_phot_s(\d+)_tess_v\d+_dl-lc\.sh'),
  ('tess-ffi',MAST+'tess/',r'tesscurl_sector_(\d+)_ffic\.sh')]:
  scripts=base+('download_scripts/sector/' if project=='tess-ffi' else 'download_scripts/')
  targets=set(links(base+'target_lists/')) if project!='tess-ffi' else set()
  for f in links(scripts):
   m=re.fullmatch(pattern,f)
   if not m:continue
   seg=int(m[1]);name=f's{seg:04}.csv'
   yield dict(id=f'{project}-s{seg:04}',project=project,segment=seg,manifest_url=urljoin(scripts,f),
    target_list_url=urljoin(base+'target_lists/',name) if name in targets else None)
def inspect(job):
 path=CACHE/(job['id']+'.json')
 if path.exists() and '--refresh' not in sys.argv:return json.loads(path.read_text())
 for n in range(4):
  try:
   with open_url(job['manifest_url']) as r:
    # Read only the first line(s) containing a FITS product; never execute archive scripts.
    for i in range(30):
     line=r.readline().decode().strip()
     if not line:continue
     m=re.search(r'https://mast\.stsci\.edu/[^\s\'"]+\.fits',line)
     if m:break
    else:raise ValueError('no sample light curve in manifest prefix')
   job['sample_product_url']=m[0];path.write_text(json.dumps(job));return job
  except Exception as e:
   if n==3:raise RuntimeError(job['id']) from e
   time.sleep(2+n*2)
def main():
 c=checksum_jobs();(CACHE/'checksum-sources.json').write_text(json.dumps(c))
 with cf.ThreadPoolExecutor(6) as p:list(p.map(lambda j:download(j,'--refresh' in sys.argv),c))
 inventory=sorted(inventories(),key=lambda j:(j['project'],j['segment']))
 with cf.ThreadPoolExecutor(8) as p: output=list(p.map(inspect,inventory))
 (CACHE/'extended-inventories.json').write_text(json.dumps(output))
 print(len(output),'verified sector manifests',flush=True)
if __name__=='__main__':main()
