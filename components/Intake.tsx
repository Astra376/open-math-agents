"use client";
import { useState, type FormEvent } from "react";
import Link from "@/components/Link";

export default function Intake() {
  const [region, setRegion] = useState(false),
    [state, setState] = useState<"idle" | "saving" | "error" | "saved">("idle");
  const [error, setError] = useState(""),
    [id, setId] = useState(""),
    [signIn, setSignIn] = useState(false);
  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const fields = new FormData(e.currentTarget);
    const b: Record<string, string | number> = {};
    for (const [key, value] of fields.entries()) {
      if (typeof value === "string" && value.trim())
        b[key] = ["ra", "dec", "radius_deg"].includes(key)
          ? Number(value)
          : value.trim();
    }
    b.kind = region ? "sky_region" : "sky_position";
    setState("saving");
    setId("");
    setError("");
    setSignIn(false);
    try {
      const response = await fetch("/api/import_target", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(b),
      });
      const result = (await response.json()) as {
        target: string;
        error?: string;
      };
      if (!response.ok) {
        setSignIn(response.status === 401);
        throw Error(
          result.error || "The research desk could not add this position.",
        );
      }
      setId(result.target);
      setState("saved");
    } catch (err) {
      setState("error");
      setError(
        err instanceof Error
          ? err.message
          : "The research desk could not be reached.",
      );
    }
  }
  return (
    <details className="callout">
      <summary>Contribute a target or sky region</summary>
      <form onSubmit={save}>
        <label>
          Search area
          <select
            className="select"
            value={region ? "region" : "position"}
            onChange={(e) => setRegion(e.target.value === "region")}
          >
            <option value="position">Single sky position</option>
            <option value="region">Circular sky region</option>
          </select>
        </label>
        <label>
          Right ascension (ICRS degrees)
          <input
            className="input"
            required
            name="ra"
            type="number"
            min="0"
            max="359.99999999999994"
            step="any"
          />
        </label>
        <label>
          Declination (ICRS degrees)
          <input
            className="input"
            required
            name="dec"
            type="number"
            min="-90"
            max="90"
            step="any"
          />
        </label>
        {region && (
          <label>
            Radius (degrees)
            <input
              className="input"
              required
              name="radius_deg"
              type="number"
              min="0"
              max="180"
              step="any"
            />
          </label>
        )}
        <label>
          Target or field name (optional)
          <input className="input" name="name" maxLength={140} />
        </label>
        {!region && (
          <label>
            Catalog identifier (if known)
            <input className="input" name="catalog_id" maxLength={140} />
          </label>
        )}
        <label>
          Survey, instrument or contributing project
          <input className="input" name="mission" maxLength={100} />
        </label>
        <label>
          Public observation URL
          <input className="input" name="data_url" type="url" />
        </label>
        <label>
          Source record URL
          <input className="input" name="source_url" type="url" />
        </label>
        <p>
          For catalog identifiers, include the project and both source links.
          Coordinates alone can open a new sky search.
        </p>
        <button className="btn primary" disabled={state === "saving"}>
          {state === "saving" ? "Adding…" : "Add to the research desk"}
        </button>
      </form>
      {state === "error" && (
        <p role="alert">
          {error}{" "}
          {signIn && (
            <a target="_top" href="/signin-with-chatgpt?return_to=/propose">
              Sign in
            </a>
          )}
        </p>
      )}
      {id && (
        <p role="status">
          <Link href={"/p/" + encodeURIComponent(id)}>
            Open the target dossier
          </Link>
        </p>
      )}
    </details>
  );
}
