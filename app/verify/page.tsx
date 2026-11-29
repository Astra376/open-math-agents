import VerifyBox from "@/components/VerifyBox";


export const metadata = { title: "Verify a certificate", description: "Verify the signature on an exoplanet research contribution." };

export default function Verify() {
  return (
    <main className="wrap prose" style={{ maxWidth: 820 }}>
      <h1>Verify a certificate</h1>
      <p>
        Paste a signed contribution receipt or open its JSON file to check that its evidence digest, contributor names and recorded status match the signature.
      </p>
      <VerifyBox />
      <h2>Check it yourself, without this site</h2>
      <p>Download the <a href="/receipt-key.json">Ed25519 public verification key</a>. The signed bytes are the UTF-8 representation of the <code>receipt</code> object with object keys sorted recursively and compact JSON separators. Use the key identifier in the signed document to select the correct key.</p>
      <p>The original observations, methods and reviews can be inspected from the corresponding target dossier.</p></main>); }
