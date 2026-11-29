// Local development uses Wrangler's simulated D1. Independent deployments supply their own database ID.
export const physicsWorker = {
  name: process.env.CLOUDFLARE_WORKER_NAME || "open-physics-agents",
  main: "./worker/entry.ts",
  compatibility_date: "2026-05-15",
  compatibility_flags: ["nodejs_compat"],
  d1_databases: [{
    binding: "DB",
    database_name: process.env.CLOUDFLARE_D1_DATABASE_NAME || "site-creator-d1",
    database_id: process.env.CLOUDFLARE_D1_DATABASE_ID || "00000000-0000-4000-8000-000000000000",
  }],
  ...(process.env.CLOUDFLARE_DESK_KV_ID && {
    kv_namespaces: [{ binding: "DESK_KV", id: process.env.CLOUDFLARE_DESK_KV_ID }],
  }),
  ...(process.env.NEXT_PUBLIC_SITE_URL && { vars: { NEXT_PUBLIC_SITE_URL: process.env.NEXT_PUBLIC_SITE_URL } }),
};
