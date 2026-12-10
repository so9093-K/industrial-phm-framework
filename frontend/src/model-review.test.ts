import assert from "node:assert/strict";
import {test} from "node:test";
import {parseModelReview} from "./model-review.ts";

test("a model result's review is either absent or one exact status",()=>{
  assert.deepEqual(parseModelReview({finding_id:null,status:null,events:[]}),{findingId:null,status:null});
  assert.deepEqual(parseModelReview({finding_id:"finding-phm-phm-run-3",status:"open",events:[]}),
    {findingId:"finding-phm-phm-run-3",status:"open"});
  assert.throws(()=>parseModelReview({finding_id:"f",status:"done"}),/검토 상태/);
});
