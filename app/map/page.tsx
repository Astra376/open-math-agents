import MapCanvas from "@/components/MapCanvas";
import {readDesk} from "@/lib/science";
export const dynamic="force-dynamic";

export const metadata = { title: "Map", description: "Survey observation footprints by sky region." };

export default async function MapPage() {
 const programs: {mission:string;key:string}[]=await readDesk("programs");
  return (
    <main className="wrap prose" style={{ maxWidth: 1180 }}>
      <h1>The map</h1>
      <p>Each four-degree sky cell counts indexed stellar targets or full-frame fields. Observations of the same sky area in different sectors count separately. Select a survey and open a cell to inspect a representative assignment.</p>
      <MapCanvas sources={programs.filter(p=>p.key!=="allsky").map(p=>p.mission)}/>
    </main>
  );
}
