import {
  MEMORY_STATES,
  contentText,
  memoryListQuery,
  memoryWhyPath,
  trustFraction,
  trustLabel,
} from "../src/milyonus/web/static/chat.mjs";

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

assert(MEMORY_STATES.length === 8, "eight states");
assert(MEMORY_STATES[0][0] === "pending", "quarantine is pending");
assert(MEMORY_STATES[0][1].includes("quarantine"), "label");
assert(memoryListQuery("pending", 2) === "/v1/memory?state=pending&page=2", memoryListQuery("pending", 2));
assert(memoryListQuery("active") === "/v1/memory?state=active&page=1", "default page");
assert(!memoryListQuery("active", 1).includes("revoke"), "list path");

for (const bad of ["quarantine", "active pending", "", "erased ", "T0"]) {
  let threw = false;
  try {
    memoryListQuery(bad, 1);
  } catch {
    threw = true;
  }
  assert(threw, bad);
}

assert(memoryWhyPath("mem_0123456789ab") === "/v1/memory/mem_0123456789ab/why", "why path");
for (const bad of ["../etc/passwd", "mem_0123456789ab/why", "mem_0123456789AG", "mem_", "s_0123456789ab"]) {
  let threw = false;
  try {
    memoryWhyPath(bad);
  } catch {
    threw = true;
  }
  assert(threw, bad);
}

assert(trustFraction(0) === 0, "zero");
assert(trustFraction(0.5) === 0.5, "half");
assert(trustFraction(1) === 1, "full");
assert(trustFraction(1.0001) === null, "above");
assert(trustFraction(-0.01) === null, "below");
assert(trustFraction(Number.NaN) === null, "nan");
assert(trustFraction("0.5") === null, "string");
assert(trustLabel(0.5) === "0.500", trustLabel(0.5));
assert(trustLabel(1) === "1.000", trustLabel(1));
assert(contentText("") === "(empty)", "erased display");
assert(contentText("<img src=x>") === "<img src=x>", "text stays text");

console.log("ok");
