import {readdirSync, readFileSync} from 'node:fs';
import {spawnSync} from 'node:child_process';
const config='dist/server/wrangler.json';
function execute(sql) {
  const result=spawnSync(process.execPath,['node_modules/wrangler/bin/wrangler.js','d1','execute','DB','--local','--persist-to','.wrangler/state','--config',config,'--json','--command',sql],{encoding:'utf8'});
  if (result.status!==0) throw Error(result.stderr||result.stdout);
  return JSON.parse(result.stdout);
}
execute('CREATE TABLE IF NOT EXISTS local_schema_history (name TEXT PRIMARY KEY)');
const applied=new Set(execute('SELECT name FROM local_schema_history')[0].results.map(row=>row.name));
for(const name of readdirSync('drizzle').filter(s=>/^\d+_[a-z0-9_]+\.sql$/.test(s)).sort()){
  if (applied.has(name)) continue;
  execute(readFileSync('drizzle/'+name,'utf8').replaceAll('--> statement-breakpoint','')+"; INSERT INTO local_schema_history(name) VALUES ('"+name+"')");
  console.log(name);
}
