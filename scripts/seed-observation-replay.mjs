/** Replay archive receipts on a disposable local DB through the same validators used by the live desk. */
import {DatabaseSync} from "node:sqlite";
import {createHash} from "node:crypto";
import {mkdtemp,readFile,readdir,rm,writeFile} from "node:fs/promises";
import {resolve,join} from "node:path";
import {tmpdir} from "node:os";
import {pathToFileURL} from "node:url";
import {build} from "esbuild";

const [input,output]=process.argv.slice(2);
const inputs=JSON.parse(await readFile(input,"utf8"));
const database=new DatabaseSync(":memory:");
const prepare=(sql,params=[])=>({
  bind:(...v)=>prepare(sql,v),
  first:async()=>database.prepare(sql).get(...params)||null,
  all:async()=>({results:database.prepare(sql).all(...params)}),
  run:async()=>{const r=database.prepare(sql).run(...params);return {meta:{changes:r.changes}};}
});
const db={prepare,batch:async statements=>{
  database.exec("BEGIN");
  try{const out=[];for (const stmt of statements)out.push(await stmt.run());database.exec("COMMIT");return out;}
  catch(e){database.exec("ROLLBACK");throw e;}
}};
const tables=["coverage","coverage_manifests","coverage_batches","observation_packets","observation_records",
  "observation_reports","observation_queries","tasks","observation_followup_tasks","events"];
const columns={};
const migrations=(await readdir("drizzle")).filter(n=>/^\d{4}.*\.sql$/.test(n)).sort();
for(const name of migrations.filter(n=>Number(n.slice(0,4))<=11)){
  database.exec(await readFile("drizzle/"+name,"utf8"));
}
for(const name of tables){
  columns[name]=database.prepare("PRAGMA table_info("+name+")").all().map(x=>x.name)
    .filter(k=>k!=="seq"&&!(name==="events"&&k==="id"));
}
// Current desk code can inspect additive columns after release 0012. They stay out of its migration.
for(const name of migrations.filter(n=>Number(n.slice(0,4))>12))database.exec(await readFile("drizzle/"+name,"utf8"));
const baseline=Object.fromEntries(tables.map(name=>[name,database.prepare("SELECT COALESCE(MAX(rowid),0) AS n FROM "+name).get().n]));
const temp=await mkdtemp(join(tmpdir(),"observation-evidence-"));
const hash=s=>createHash("sha256").update(s).digest("hex");
try{
  const entry=join(temp,"desk.mjs");
  await build({entryPoints:["lib/atlas/desk.ts"],outfile:entry,platform:"node",bundle:true,format:"esm",logLevel:"silent"});
  const {createDesk}=await import(pathToFileURL(entry));
  const service=createDesk(db,undefined,undefined,async path=>new Response(await readFile(resolve("public","."+path))));
  const agent=database.prepare("SELECT * FROM agents WHERE id=?").get("atlas-archive-worker");
  if(!agent)throw Error("Install migration 0005 archive worker before replay.");
  const req=new Request("https://observatory.example/api/replay",{headers:{"oai-authenticated-user-id":agent.owner}});
  const realNow=Date.now;
  for(const run of inputs){
    Date.now=()=>Date.parse(run.at);
    const lease="seed-local-"+run.target;
    database.prepare("INSERT INTO leases(id,target,agent,role,started,expires) VALUES(?,?,?,?,?,?)").run(lease,run.target,agent.id,"Search",run.at?Date.parse(run.at)/1000:0,4102444800);
    const write=(a,extra)=>service.write(a,{agent_name:agent.name,lease,...extra},req);
    for(const [i,packet] of run.observation_packets.entries()){
      await write("observations_batch",{run_id:run.run,batch_index:i,...packet});
    }
    const report=run.coverage;
    if(report){
      if(run.product_batches?.length){
        const digests=[];
        for(const [batch_index,products] of run.product_batches.entries()){
          const a=await write("coverage_batch",{run_id:run.run,batch_index,products,search_family:"full_history_v2"});
          digests.push(a.sha256);
        }
        report.run_id=run.run;
        report.batch_count=digests.length;
        report.product_count=run.product_batches.flat().length;
        report.manifest_sha256=hash(digests.join("\n"));
      }
      await write("coverage",{report});
    }
    database.prepare("DELETE FROM leases WHERE id=?").run(lease);
  }
  Date.now=realNow;
  const exported={};
  for(const name of tables){
    exported[name]=database.prepare("SELECT "+columns[name].join(",")+" FROM "+name+" WHERE rowid>? ORDER BY rowid").all(baseline[name]);
    if(name==="observation_packets")for(const row of exported[name])row.nonce="seed-"+row.id;
  }
  await writeFile(output,JSON.stringify(exported));
}finally{await rm(temp,{recursive:true,force:true});database.close();}
