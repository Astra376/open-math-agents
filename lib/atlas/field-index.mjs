// TESS FITS detector coordinates are one-based. Each field owns 32² science pixels.
// A six-pixel cutout margin on each edge supports local aperture/background estimates.
const BASE = 'https://mast.stsci.edu/tesscut/api/v0.1/astrocut';
const radians = Math.PI / 180;

export function fieldCount(index) {
  return index.detectors.length * index.grid ** 2;
}

export function fieldPosition(detector, x, y) {
  if (detector.geometry === 'mast_polygon') {
    const u=(x-44.5)/2048, v=(y-0.5)/2048;
    const weights=[(1-u)*(1-v),u*(1-v),u*v,(1-u)*v];
    let a=0,b=0,c=0;
    for (let i=0;i<4;i++) {
      const lon=detector.corners[i][0]*radians, lat=detector.corners[i][1]*radians, w=weights[i];
      a+=w*Math.cos(lat)*Math.cos(lon); b+=w*Math.cos(lat)*Math.sin(lon); c+=w*Math.sin(lat);
    }
    return [(Math.atan2(b,a)/radians+360)%360,Math.atan2(c,Math.hypot(a,b))/radians];
  }
  const u = x - detector.crpix[0], v = y - detector.crpix[1];
  let distortedX = u, distortedY = v;
  for (const [i,j,a,b] of detector.sip) {
    const term = u ** i * v ** j;
    distortedX += a * term;
    distortedY += b * term;
  }
  const [[a,b],[c,d]] = detector.matrix;
  const xi = (a * distortedX + b * distortedY) * radians;
  const eta = (c * distortedX + d * distortedY) * radians;
  const dec0 = detector.crval[1] * radians;
  const denominator = Math.cos(dec0) - eta * Math.sin(dec0);
  const ra = detector.crval[0] + Math.atan2(xi, denominator) / radians;
  const dec = Math.atan2(Math.sin(dec0) + eta * Math.cos(dec0), Math.hypot(denominator, xi)) / radians;
  return [(ra + 360) % 360, dec];
}

export function fieldAt(index, offset) {
  if (!Number.isSafeInteger(offset) || offset < 0 || offset >= fieldCount(index)) return null;
  const cells = index.grid ** 2;
  const detector = index.detectors[Math.floor(offset / cells)], cell = offset % cells;
  const x = cell % index.grid, y = Math.floor(cell / index.grid);
  const center = (index.core_pixels - 1) / 2;
  const [ra,dec] = fieldPosition(detector, index.columns[0] + x * index.core_pixels + center, index.rows[0] + y * index.core_pixels + center);
  const {sector,camera,ccd} = detector;
  const sectorId = String(sector).padStart(4, '0');
  const id = 'tess-ffi-s' + sectorId + '-' + camera + '-' + ccd + '-' + x + '-' + y;
  const width=detector.geometry==='mast_polygon'?index.mast_polygon_cutout_pixels:index.cutout_pixels;
  const params = new URLSearchParams({ra:ra.toFixed(7),dec:dec.toFixed(7),sector:String(sector),x:String(width),y:String(width),units:'px'});
  const label = 'S' + sector + ' · Camera ' + camera + ' · CCD ' + ccd + ' · (' + x + ', ' + y + ')';
  return {id,name:'TESS field ' + sector + '.' + camera + '.' + ccd + ' / ' + x + ',' + y,
    mission:'TESS',kind:'blind_field',disposition:'FIELD_SEARCH',catalog_id:label,
    geometry:detector.geometry || 'calibrated_header',sector,camera,ccd,field_x:x,field_y:y,ra,dec,data_kind:'tesscut_zip',
    source_url:detector.geometry==='mast_polygon'?index.footprint_source:detector.reference_ffi,data_url:BASE + '?' + params,
    period_days:null, epoch_bjd:null, duration_hours:null,depth_ppm:null,signal_id:null,confirmed_name:null};
}

export function fieldById(index,id) {
  const parts = /^tess-ffi-s(\d{4})-([1-4])-([1-4])-(\d{1,2})-(\d{1,2})$/.exec(id ?? '');
  if (!parts) return null;
  const [sector,camera,ccd,x,y] = parts.slice(1).map(Number);
  if (x >= index.grid || y >= index.grid) return null;
  const detector = index.detectors.findIndex(d => d.sector === sector && d.camera === camera && d.ccd === ccd);
  if (detector < 0) return null;
  const field = fieldAt(index, (detector * index.grid + y) * index.grid + x);
  return field.id === id ? field : null;
}

// Expand compact little-endian float64 calibration numbers once when loading a Worker bundle.
export function unpackFieldIndex(packed) {
  if (packed.detectors) return packed;
  if (packed.packing !== 'tess-f64le-v1') throw new Error('Unsupported TESS field-index format');
  const raw = atob(packed.numbers);
  const bytes = Uint8Array.from(raw,character=>character.charCodeAt(0));
  const view = new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
  const detectors = packed.records.map(([sector,camera,ccd,name,header_sha256,quality,template,offset])=>{
    if (Array.isArray(name)) return {sector,camera,ccd,geometry:'mast_polygon',corners:name,
      reference_ffi:'https://stpubdata.s3.amazonaws.com/tess/public/mast/tess-s'+String(sector).padStart(4,'0')+'-'+camera+'-'+ccd+'-cube.fits'};
    let at = offset * 8;
    function read() { const n=view.getFloat64(at,true); at+=8; return n; }
    const crpix=[read(),read()], crval=[read(),read()], matrix=[[read(),read()],[read(),read()]];
    const check_center=[read(),read()];
    const sip=packed.templates[template].map(([i,j])=>[i,j,read(),read()]);
    const reference_ffi='https://archive.stsci.edu/missions/tess/ffi/s'+String(sector).padStart(4,'0')+'/'+name.slice(4,8)+'/'+name.slice(8,11)+'/'+camera+'-'+ccd+'/'+name;
    const detector={sector,camera,ccd,reference_ffi,header_sha256,crpix,crval,matrix,sip,check_center};
    if (quality!=null) detector.reference_quality=quality;
    return detector;
  });
  const {packing,templates,records,numbers,...index}=packed;
  return {...index,detectors};
}
