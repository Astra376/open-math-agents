import {mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {spawnSync} from 'node:child_process';

function execute(args) {
  const result=spawnSync(process.execPath,[
    'node_modules/wrangler/bin/wrangler.js','d1','execute','DB','--local',
    '--persist-to','.wrangler/state','--config','dist/server/wrangler.json','--json',...args
  ],{encoding:'utf8',maxBuffer:32*1024*1024});
  if(result.error)throw result.error;
  if(result.status!==0)throw Error(result.stderr||result.stdout);
  return JSON.parse(result.stdout);
}
execute(['--command','CREATE TABLE IF NOT EXISTS local_schema_history (name TEXT PRIMARY KEY)']);
const applied=new Set(execute(['--command','SELECT name FROM local_schema_history'])[0].results.map(row=>row.name));
const temp=mkdtempSync(join(tmpdir(),'atlas-migrations-'));
try {
  for(const name of readdirSync('drizzle').filter(s=>/^\d+_[a-z0-9_]+\.sql$/.test(s)).sort()){
    if(applied.has(name))continue;
    const sql=readFileSync(join('drizzle',name),'utf8').replaceAll('--> statement-breakpoint','');
    const path=join(temp,name);
    writeFileSync(path,sql+"; INSERT INTO local_schema_history(name) VALUES ('"+name+"');");
    execute(['--file',path]);
    console.log(name);
  }
} finally {
  rmSync(temp,{recursive:true,force:true});
}
