import type { Target } from "./types";
export function checkPrior(target:Target,period:number,epoch?:number){
 const ephemerides=(Array.isArray(target.known_ephemerides)?target.known_ephemerides:[]) as any[];
 for(const k of ephemerides){
  if(!(k.period_days>0))continue;
  for(const multiple of [1,0.5,2,1/3,3]){
   const relative=Math.abs(period/(k.period_days*multiple)-1);
   if(relative>0.003)continue;
   const step=Math.min(period,k.period_days);
   const epochs=Number.isFinite(epoch)&&Number.isFinite(k.epoch_bjd_tdb);
   const phase=epochs?(epoch!-k.epoch_bjd_tdb)/step:0;
   const phaseHours=epochs?Math.abs(phase-Math.round(phase))*step*24:null;
   const agrees=phaseHours!==null&&phaseHours<=Math.max(2,Number(k.duration_hours)||3);
   return {classification:multiple===1&&agrees?"Previously reported ephemeris":"Possible period alias",source:k.source,name:k.name,period_days:k.period_days,multiple,offset_hours:phaseHours};
  }
 }
 return {classification:"No indexed period match"};
}
