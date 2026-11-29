#!/usr/bin/env python3
"""Enumerate real FITS links from a published sector inventory, without executing archive scripts.
  python survey_products.py --project tess-ffi --sector 1 --camera 1 --ccd 2 --limit 3
  python survey_products.py --project qlp --sector 84 --tic 12632720
  python survey_products.py --project tess-spoc --sector 84 --limit 5
  python survey_products.py --list
"""
import argparse
import json
import re
from pathlib import Path
from urllib.request import Request,urlopen

FITS=re.compile(r'https://mast\.stsci\.edu/[^\s\'"]+\.fits')
DETECTOR=re.compile(r'-s\d{4}-(\d)-(\d)-\d+-s_ffic\.fits$')
def load_release(input_path):
 if input_path.startswith('https://'):
  with urlopen(input_path,timeout=60)as f:return json.load(f)
 return json.loads(Path(input_path).read_text())
def enumerate_products(item,tic=None,camera=None,ccd=None):
 request=Request(item['manifest_url'],headers={'User-Agent':'Transit-Atlas-sector-products/1'})
 with urlopen(request,timeout=120)as response:
  for line in response:
   match=FITS.search(line.decode())
   if not match:continue
   url=match[0];filename=url.rsplit('/',1)[-1];det=DETECTOR.search(filename)
   if tic is not None and not re.search(r'(?<!\d)'+str(tic).zfill(16)+r'(?!\d)',filename):continue
   if camera and (not det or int(det[1])!=camera):continue
   if ccd and (not det or int(det[2])!=ccd):continue
   row={'project':item['project'],'sector':item['segment'],'url':url,'filename':filename}
   if det:row.update(camera=int(det[1]),ccd=int(det[2]))
   yield row
def main():
 p=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
 p.add_argument('--inventory',default=str(Path(__file__).parent/'public/discovery/sector-inventories.json'))
 p.add_argument('--project',choices=['tess-ffi','tess-spoc','qlp']);p.add_argument('--sector',type=int)
 p.add_argument('--camera',type=int,choices=range(1,5));p.add_argument('--ccd',type=int,choices=range(1,5))
 p.add_argument('--tic',type=int);p.add_argument('--limit',type=int);p.add_argument('--list',action='store_true')
 a=p.parse_args();items=load_release(a.inventory)
 if a.limit is not None and a.limit<1:p.error('--limit must be positive')
 if a.list:
  for row in items:
   if not a.project or row['project']==a.project:print(json.dumps(row))
  return
 if not a.project or not a.sector:p.error('supply --project and --sector, or --list')
 if a.project=='tess-ffi' and a.tic:p.error('Full-frame images are selected by detector and time.')
 if a.project!='tess-ffi' and (a.camera or a.ccd):p.error('Detector selection applies to tess-ffi.')
 item=next((j for j in items if j['project']==a.project and j['segment']==a.sector),None)
 if not item:p.error('No published inventory for this project and sector in this release.')
 for n,row in enumerate(enumerate_products(item,a.tic,a.camera,a.ccd),1):
  print(json.dumps(row),flush=True)
  if a.limit and n==a.limit:break
if __name__=='__main__':main()
