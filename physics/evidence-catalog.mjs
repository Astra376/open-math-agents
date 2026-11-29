// Validation, signing and the reference client consult the same catalogue as the problem registry.
import core from "./catalog.json" with { type: "json" };
import community from "./community.json" with { type: "json" };
export const evidenceCatalog = [...core, ...community];
