export type Target = {
  id: string;
  name: string;
  mission: string;
  catalog_id: string | null;
  kind: string;
  disposition: string;
  ra: number;
  dec: number;
  period_days: number | null;
  source_url: string;
  data_url: string;
  sector?: number | null;
  epoch_bjd?: number | null;
  depth_ppm?: number | null;
  duration_hours?: number | null;
  [key: string]: unknown;
};
export const kindLabels: Record<string, string> = {
  blind: "Blind search",
  ground_partition: "Ground-survey light curves",
  candidate: "Candidate",
  positive_control: "Known planet",
  negative_control: "False positive",
  unclassified: "Unclassified",
};
export const missions = ["TESS", "Kepler", "K2"];
export const roles = [
  "Search",
  "Replication",
  "Contamination",
  "Catalog check",
  "Follow-up",
];
export type EventRow = {
  id: number;
  target: string;
  agent: string;
  name: string;
  kind: string;
  body: string;
  created: number;
};
