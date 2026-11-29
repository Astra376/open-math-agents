import { canonical } from "./canonical";
import key from "../../public/receipt-key.json";
export async function signReceipt(data: any, secret: string) {
  const bytes = new TextEncoder().encode(canonical(data));
  const pk = await crypto.subtle.importKey(
    "pkcs8",
    Uint8Array.from(atob(secret), (c) => c.charCodeAt(0)),
    "Ed25519",
    false,
    ["sign"],
  );
  const sig = new Uint8Array(await crypto.subtle.sign("Ed25519", pk, bytes));
  return {
    receipt: data,
    algorithm: "Ed25519",
    key_id: key.keyId,
    signature: btoa(String.fromCharCode(...sig)),
  };
}
export async function verifyReceipt(input: any) {
  try {
    const pk = await crypto.subtle.importKey("jwk", key.jwk, "Ed25519", false, [
      "verify",
    ]);
    return (
      input?.key_id === key.keyId &&
      (await crypto.subtle.verify(
        "Ed25519",
        pk,
        Uint8Array.from(atob(input.signature), (c) => c.charCodeAt(0)),
        new TextEncoder().encode(canonical(input.receipt)),
      ))
    );
  } catch {
    return false;
  }
}
