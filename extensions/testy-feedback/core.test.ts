import { strict as assert } from "node:assert";
import {
  argNames,
  buildIssueUrl,
  buildReport,
  classifyToolName,
  detect,
  deviceMcpInput,
  encodeQueryComponent,
  fallbackCommandMatches,
  findingId,
  outcomeCode,
  reportFingerprint,
  type Finding,
  type SessionCall,
} from "./core.ts";

type Test = { name: string; run: () => void };
const tests: Test[] = [];

function test(name: string, run: () => void): void {
  tests.push({ name, run });
}

function testy(
  tool: string,
  args: string[],
  code: string,
  options: Partial<Pick<SessionCall, "mutating" | "fallbackMatch">> = {},
): SessionCall {
  return { tool, argNames: args, code, isTesty: true, ...options };
}

function other(
  bucket: SessionCall["otherBucket"],
  args: string[] = [],
  options: Partial<Pick<SessionCall, "fallbackMatch">> = {},
): SessionCall {
  return { tool: bucket ?? "other", argNames: args, code: "ok", isTesty: false, otherBucket: bucket, ...options };
}

function patterns(calls: SessionCall[]): string[] {
  return detect({ calls }).map((finding) => finding.pattern);
}

test("normalizes Testy and fixed other tool names", () => {
  assert.deepEqual(classifyToolName("mcp__testy_api_testy_case_list"), {
    kind: "testy",
    tool: "testy_case_list",
  });
  assert.deepEqual(classifyToolName("bash"), { kind: "other", bucket: "bash" });
  assert.deepEqual(classifyToolName("unknown-host-tool"), { kind: "other", bucket: "other" });
});

test("normalizes OMP device-form MCP input without retaining raw arguments", () => {
  assert.deepEqual(deviceMcpInput({
    path: "xd://mcp__testy_api_testy_case_list",
    content: JSON.stringify({ page: 3, sentinel: "secret" }),
  }), { tool: "testy_case_list", arguments: { page: 3, sentinel: "secret" } });
  assert.equal(deviceMcpInput({ path: "xd://mcp__testy_api_testy_case_list", content: "not-json" })?.tool, "testy_case_list");
  assert.equal(deviceMcpInput({ path: "other" }), null);
});

test("returns sorted bounded argument names without reading values", () => {
  const input = Object.fromEntries(Array.from({ length: 14 }, (_, index) => [`key_${14 - index}`, `v-${index}`]));
  assert.deepEqual(argNames(input), [
    "key_1",
    "key_10",
    "key_11",
    "key_12",
    "key_13",
    "key_14",
    "key_2",
    "key_3",
    "key_4",
    "key_5",
    "key_6",
    "key_7",
  ]);
  assert.deepEqual(argNames(null), []);
  assert.deepEqual(argNames("not an object"), []);
  assert.deepEqual(argNames(["array"]), []);
});

test("extracts only closed outcome codes and falls back safely", () => {
  assert.equal(outcomeCode(false, [{ type: "text", text: '{"code":"validation_error","details":"sentinel"}' }]), "validation_error");
  assert.equal(outcomeCode(true, [{ type: "text", text: '{"code":"unknown","message":"sentinel"}' }]), "error");
  assert.equal(outcomeCode(false, [{ type: "text", text: "not json" }]), "ok");
});

test("checks fallback command text only transiently", () => {
  assert.equal(fallbackCommandMatches("bash", { command: "curl https://testy.example/api" }), true);
  assert.equal(fallbackCommandMatches("eval", { code: "import requests; requests.get('https://testy')" }), true);
  assert.equal(fallbackCommandMatches("bash", { command: "echo testy" }), false);
  assert.equal(fallbackCommandMatches("read", { path: "testy" }), false);
});

test("detects repeat call only after the threshold", () => {
  assert.deepEqual(patterns([testy("testy_case_list", ["page"], "ok")]), []);
  const findings = detect({
    calls: [
      testy("testy_case_list", ["page"], "ok"),
      testy("testy_case_list", ["page"], "ok"),
    ],
  });
  assert.deepEqual(patterns([testy("testy_case_list", ["page"], "ok")]), []);
  assert.equal(findings.filter((finding) => finding.pattern === "repeat_call").length, 1);
  assert.equal(findings[0]?.extra_calls, 1);
});

test("successful mutation breaks a repeat segment", () => {
  assert.equal(
    detect({
      calls: [
        testy("testy_case_list", ["page"], "ok"),
        testy("testy_case_update", ["case_id"], "ok", { mutating: true }),
        testy("testy_case_list", ["page"], "ok"),
      ],
    }).some((finding) => finding.pattern === "repeat_call"),
    false,
  );
});

test("detects retry after a retryable error and final success", () => {
  assert.equal(
    patterns([
      testy("testy_case_get", ["case_id"], "validation_error"),
      testy("testy_case_get", ["case_id"], "ok"),
    ]).includes("retry_after_error"),
    true,
  );
  assert.equal(
    patterns([
      testy("testy_case_get", ["case_id"], "validation_error"),
      testy("testy_case_get", ["case_id"], "error"),
    ]).includes("retry_after_error"),
    false,
  );
});

test("detects validation loop only for distinct argument shapes", () => {
  assert.deepEqual(
    patterns([
      testy("testy_case_list", ["page"], "validation_error"),
      testy("testy_case_list", ["page_size"], "validation_error"),
    ]),
    ["validation_loop"],
  );
  assert.deepEqual(
    patterns([
      testy("testy_case_list", ["page"], "validation_error"),
      testy("testy_case_list", ["page"], "validation_error"),
    ]),
    ["repeat_call"],
  );
});

test("detects capability probes at three calls", () => {
  assert.deepEqual(
    patterns([
      testy("testy_capabilities", [], "ok"),
      testy("testy_config", [], "ok"),
      testy("testy_config", [], "ok"),
    ]),
    ["repeat_call", "capability_probe_loop"],
  );
  assert.equal(patterns([testy("testy_capabilities", [], "ok"), testy("testy_config", [], "ok")]).includes("capability_probe_loop"), false);
});

test("detects pagination excess at five page calls", () => {
  const calls = Array.from({ length: 5 }, (_, index) => testy("testy_case_list", ["page", `page_size_${index}`], "ok"));
  assert.deepEqual(patterns(calls), ["pagination_excess"]);
  assert.equal(patterns(calls.slice(0, 4)).includes("pagination_excess"), false);
});

test("detects fallback suspicion from a boolean-only transient match", () => {
  assert.deepEqual(patterns([other("bash", ["command"], { fallbackMatch: true })]), ["fallback_suspected"]);
  assert.deepEqual(
    patterns([other("bash", ["command"], { fallbackMatch: true }), testy("testy_case_list", [], "ok")]),
    [],
  );
});

test("creates stable ids and order-independent fingerprints", () => {
  const first: Finding = {
    class: "contract_gap",
    pattern: "repeat_call",
    tool: "testy_case.list_v2",
    arg_names: [],
    outcome_codes: { ok: 2 },
    calls: 2,
    extra_calls: 1,
    sessions: 1,
  };
  const second: Finding = { ...first, pattern: "retry_after_error", extra_calls: 2 };
  assert.equal(findingId(first), "testy-case-list-v2-repeat-call");
  assert.equal(reportFingerprint([first, second]), reportFingerprint([second, first]));
});

test("builds a closed report without raw sentinel values", () => {
  const finding: Finding = {
    class: "contract_gap",
    pattern: "repeat_call",
    tool: "testy_case_list",
    arg_names: ["project_id", "search"],
    outcome_codes: { ok: 1, validation_error: 1 },
    calls: 2,
    extra_calls: 1,
    sessions: 1,
  };
  const bundle = buildReport([finding], {
    pluginVersion: "0.2.59",
    packageVersion: "0.2.39",
    runtime: "omp 18.4.3",
    os: "darwin",
    arch: "arm64",
  });
  const text = JSON.stringify(bundle);
  assert.equal(bundle.schema_version, 1);
  assert.equal(bundle.findings[0]?.finding_id, "testy-case-list-repeat-call");
  assert.equal(text.includes("sentinel"), false);
  assert.equal(text.includes("project_id"), true);
});

test("encodes RFC 3986 query components", () => {
  assert.equal(encodeQueryComponent("a&b?c#d=e x"), "a%26b%3Fc%23d%3De%20x");
  assert.equal(encodeQueryComponent("Привет"), "%D0%9F%D1%80%D0%B8%D0%B2%D0%B5%D1%82");
});

test("builds issue URL with exact prefill keys and no private identifiers", () => {
  const bundle = buildReport(
    [
      {
        class: "contract_gap",
        pattern: "repeat_call",
        tool: "testy_case_list",
        arg_names: ["page"],
        outcome_codes: { ok: 2 },
        calls: 2,
        extra_calls: 1,
        sessions: 1,
      },
    ],
    { pluginVersion: "0.2.59", runtime: "omp & ? # =", os: "darwin", arch: "arm64" },
  );
  const url = buildIssueUrl(bundle, {
    pluginVersion: "0.2.59",
    runtime: "omp & ? # =",
    os: "darwin",
    arch: "arm64",
  });
  assert.equal(url.startsWith("https://github.com/Lenni007007/testy-plugin/issues/new?"), true);
  const keys = url
    .slice(url.indexOf("?") + 1)
    .split("&")
    .map((part) => part.slice(0, part.indexOf("=")));
  assert.deepEqual(keys, ["template", "title", "labels", "plugin_version", "runtime", "os", "signals"]);
  assert.equal(url.includes("case_id="), false);
  assert.equal(url.includes("project_id="), false);
  assert.equal(url.includes("http://"), false);
  assert.equal(url.includes("omp%20%26%20%3F%20%23%20%3D"), true);
});

test("truncates long signal payloads within the URL budget", () => {
  const findings: Finding[] = Array.from({ length: 40 }, (_, index) => ({
    class: "contract_gap",
    pattern: "repeat_call",
    tool: `testy_case_list_${index}`,
    arg_names: Array.from({ length: 12 }, (_, argumentIndex) => `argument_${argumentIndex}_${"x".repeat(100)}`),
    outcome_codes: { ok: 8000 },
    calls: 8000,
    extra_calls: 7999,
    sessions: 1,
  }));
  const bundle = buildReport(findings, {
    pluginVersion: "0.2.59",
    runtime: "omp",
    os: "darwin",
    arch: "arm64",
  });
  const url = buildIssueUrl(bundle, {
    pluginVersion: "0.2.59",
    runtime: "omp",
    os: "darwin",
    arch: "arm64",
  });
  assert.equal(url.length <= 7500, true);
  assert.equal(url.includes("truncated"), true);
});

let failures = 0;
for (const current of tests) {
  try {
    current.run();
    console.log(`ok - ${current.name}`);
  } catch (error) {
    failures += 1;
    console.error(`not ok - ${current.name}`);
    console.error(error);
  }
}
if (failures > 0) {
  process.exitCode = 1;
}
