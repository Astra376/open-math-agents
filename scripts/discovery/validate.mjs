import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { gunzipSync } from 'node:zlib';
import assert from 'node:assert/strict';
import {decodeHost,parseHostId} from './discovery-codec.mjs';
const root = path.join(path.dirname(fileURLToPath(import.meta.url)),'public','discovery');
const read = (name) => {
  const data = fs.readFileSync(path.join(root,name));
  return JSON.parse(name.endsWith('.gz')?gunzipSync(data):data);
};
const manifest=read('manifest.json');
const report={};
for (const [mission,info] of Object.entries(manifest.missions)) {
  const buckets=Array.from({length:256},(_,i)=>read(mission+'/lookup/'+i.toString(16).padStart(2,'0')+'.json.gz'));
  let rank=0,total=0,high=Infinity,match=0;
  for(let page=0;page<info.pages;page++){
    for(const row of read(mission+'/pages/'+String(page).padStart(4,'0')+'.json.gz')){
      const [id,ra,dec,mag,pid,known,quality,score]=row;
      assert.equal(buckets[id%256][id],rank);
      assert((ra===null||ra>=0&&ra<=360)&&(dec===null||dec>=-90&&dec<=90));
      assert(score<=high);high=score;
      assert.equal(new Set(pid).size,pid.length);
      assert(pid.every(i=>i>=0&&i<info.templates.length));
      if(rank%503===0||rank===info.hosts-1){
        const host=decodeHost(mission,row,manifest);
        assert.equal(parseHostId(host.id).uid,id);
        assert.equal(host.observation_count,pid.length);
        for(const p of host.products){assert(p.url.startsWith('https://'));assert(!p.url.includes('{'));assert(p.url.endsWith('.fits'));}
        for(const e of host.known_ephemerides)if(e.epoch_bjd_tdb!==null)assert(e.epoch_bjd_tdb>2000000);
      }
      total+=pid.length;match+=Boolean(known.length);rank++;
    }
  }
  assert.equal(rank,info.hosts);assert.equal(total,info.products);assert.equal(match,info.with_catalog_events);
  assert.equal(read(mission+'/sky.json').reduce((n,t)=>n+t.n,0),info.with_coordinates);
  report[mission]={hosts:rank,products:total,linked_hosts:match};
}
console.log(report);
