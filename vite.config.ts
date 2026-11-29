import { defineConfig } from "vite";
import { physicsWorker } from "./cloudflare.config";
import vinext from "vinext";
import { cloudflare } from "@cloudflare/vite-plugin";
import { sites } from "./scripts/vite/sites-vite-plugin";
import { configureToolEnvironment } from "./scripts/tool-environment.mjs";

configureToolEnvironment(process.cwd());
export default defineConfig({
  server: { host: "0.0.0.0", allowedHosts: ["terminal.local"] },
  build: { assetsInlineLimit: (file: string) => file.endsWith(".woff2") ? false : undefined },
  plugins: [
    vinext(), sites({mockAuth: false}),
    cloudflare({
      inspectorPort: false,
      viteEnvironment: {name:"rsc",childEnvironments:["ssr"]},
      config: physicsWorker,
    })
  ]
});
