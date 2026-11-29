#!/usr/bin/env python3
"""Losslessly pack WCS numbers for worker bundles; retain complete human-readable index separately."""
import base64, json, struct
from pathlib import Path

index=json.loads(Path('field-index.json').read_text())
templates=[]; rows=[]; numbers=bytearray()
for d in index['detectors']:
    if d.get('geometry')=='mast_polygon':
        rows.append([d['sector'],d['camera'],d['ccd'],d['corners']])
        continue
    powers=[[i,j] for i,j,a,b in d['sip']]
    if powers not in templates: templates.append(powers)
    coords=[*d['crpix'],*d['crval'],*d['matrix'][0],*d['matrix'][1],*d['check_center']]
    for i,j,a,b in d['sip']:coords.extend([a,b])
    offset=len(numbers)//8
    numbers.extend(struct.pack('<'+'d'*len(coords),*coords))
    name=d['reference_ffi'].rsplit('/',1)[1]
    if '/s'+f"{d['sector']:04d}"+'/'+name[4:8]+'/'+name[8:11]+'/'+f"{d['camera']}-{d['ccd']}/"+name not in d['reference_ffi']:
        raise ValueError('Unexpected FFI path')
    rows.append([d['sector'],d['camera'],d['ccd'],name,d['header_sha256'],d.get('reference_quality'),templates.index(powers),offset])
packed={**{k:v for k,v in index.items() if k!='detectors'},'packing':'tess-f64le-v1','templates':templates,'records':rows,
        'numbers':base64.b64encode(numbers).decode()}
Path('field-index-packed.json').write_text(json.dumps(packed,separators=(',',':'))+'\n')
print('Packed',len(rows),'detectors and',len(numbers),'bytes of IEEE-754 calibration data')
