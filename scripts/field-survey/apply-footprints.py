"""Fill released detector records without archived headers using the official MAST sky polygons."""
import json,hashlib
from pathlib import Path
path=Path('field-index.json'); index=json.loads(path.read_text()); data=Path('footprint-cache.json').read_bytes()
source='https://stpubdata.s3.amazonaws.com/tess/public/footprints/tess_ffi_footprint_cache.json'
foot=json.loads(data);byid={(d['sector'],d['camera'],d['ccd']):d for d in index['detectors']}
for detector,poly in zip(foot['obs_id'],foot['s_region']):
    _,s,c,k=detector.split('-');key=(int(s[1:]),int(c),int(k))
    raw=poly.split()
    if raw[0]!='POLYGON':raise ValueError(poly)
    vertices=[list(map(float,raw[i:i+2])) for i in range(1,len(raw),2)]
    if vertices[-1]==vertices[0]:vertices.pop()
    if len(vertices)!=4:raise ValueError(poly)
    if key not in byid:
        byid[key]=dict(sector=key[0],camera=key[1],ccd=key[2],geometry='mast_polygon',corners=vertices,
                       reference_ffi='https://stpubdata.s3.amazonaws.com/tess/public/mast/'+detector+'-cube.fits')
index['detectors']=[byid[k] for k in sorted(byid)]
index['footprint_source']=source;index['footprint_sha256']=hashlib.sha256(data).hexdigest()
index['mast_polygon_cutout_pixels']=56
index['geometry_counts']={'calibrated_header':sum('sip' in d for d in byid.values()),'official_cube_polygon':sum('corners' in d for d in byid.values())}
path.write_text(json.dumps(index,separators=(',',':'))+'\n')
print(index['geometry_counts'])
