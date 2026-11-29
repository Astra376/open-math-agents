declare namespace Cloudflare {
  interface Env {
    ATLAS_CURATOR?:string;
    ATLAS_RECEIPT_KEY?: string;
    DB?: D1Database;
    ASSETS?: Fetcher;
    BUCKET?: R2Bucket;
  }
}
