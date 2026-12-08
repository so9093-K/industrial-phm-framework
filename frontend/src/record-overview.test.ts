import assert from "node:assert/strict";
import {test} from "node:test";
import {overviewKind, parseOverview} from "./record-overview.ts";

const at = (minute: number) => new Date(Date.UTC(2026, 10, 1, 0, minute)).toISOString();

test("the whole-record series is read as it was sent and refuses broken rows", () => {
  assert.deepEqual(parseOverview([[at(0), 2, 1, 3, null, false]]), [{at: at(0), mean: 2, low: 1, high: 3, judged: null, join: false}]);
  assert.deepEqual(parseOverview(undefined), []);
  assert.throws(() => parseOverview([[at(0), 5, 1, 3, null, false]]));
  assert.throws(() => parseOverview([[at(0), 2, 1, 3, null]]));
  assert.equal(overviewKind("level"), "level");
  assert.equal(overviewKind("anything"), "all");
});

