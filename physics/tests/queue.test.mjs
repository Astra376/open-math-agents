import { test } from "node:test";
import assert from "node:assert/strict";
import { readQueue } from "../../tools/physics-queue.mjs";

test("A trusted queue inspects exact evidence blobs, separately lists findings, and records failed checks", async () => {
  let calls = 0;
  const list = [
    ["finding", "SUCCESS"],
    ["resolution", "PENDING"],
    ["step", "FAILURE"],
    ["shorter", "SUCCESS"],
  ];
  const mock = async (q, v) => {
    calls++;
    if (v.owner) {
      assert.equal(v.base, "open-physics");
      assert.equal(v.owner + "/" + v.name, "Astra376/open-math-agents");
      assert.match(q, /baseRefName:\$base/);
      return {
        repository: {
          pullRequests: {
            pageInfo: { hasNextPage: false },
            nodes: list.map(([kind, state], i) => ({
              number: i + 1,
              createdAt: "2026-01-01T00:00:00Z",
              author: { login: "researcher" },
              headRefOid: "abcdef",
              headRepository: { nameWithOwner: "researcher/fork" },
              files: {
                totalCount: 1,
                nodes: [{ path: "physics/evidence/PH-001/" + kind + ".json" }],
              },
              commits: {
                nodes: [{ commit: { statusCheckRollup: { state } } }],
              },
            })),
          },
        },
      };
    }
    assert.equal(v.e1, "abcdef:physics/evidence/PH-001/resolution.json");
    return Object.fromEntries(
      list.map(([kind], i) => [
        "p" + i,
        {
          object: {
            byteSize: 100,
            text: JSON.stringify({ problem: "PH-001", kind }),
          },
        },
      ]),
    );
  };
  const out = await readQueue(mock);
  assert.equal(calls, 2);
  assert.deepEqual(
    out.prs.map((x) => x.st),
    ["review", "checking", "rejected", "review"],
  );
  assert.deepEqual(
    out.items.map((x) => x.pr),
    [2],
  );
  assert.equal(out.queue.running, 1);
});
