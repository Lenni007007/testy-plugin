export type ToolClass = "testy" | "other";

export type OtherBucket =
  | "bash"
  | "eval"
  | "read"
  | "edit"
  | "write"
  | "glob"
  | "grep"
  | "web_search"
  | "browser"
  | "task"
  | "todo"
  | "wait"
  | "other";

export type OutcomeCode = string;

export type Pattern =
  | "repeat_call"
  | "retry_after_error"
  | "validation_loop"
  | "capability_probe_loop"
  | "pagination_excess"
  | "fallback_suspected";

export type FindingClass =
  | "contract_gap"
  | "doc_gap"
  | "context_gap"
  | "cost_gap"
  | "skill_gap";

export const PATTERN_CLASS: Record<Pattern, FindingClass> = {
  repeat_call: "contract_gap",
  retry_after_error: "contract_gap",
  validation_loop: "doc_gap",
  capability_probe_loop: "context_gap",
  pagination_excess: "cost_gap",
  fallback_suspected: "skill_gap",
};

export const OK_CODES = [
  "ok",
  "error",
  "tool_error",
  "validation_error",
  "authentication_error",
  "permission_denied",
  "not_found",
  "method_not_allowed",
  "conflict",
  "rate_limited",
  "upstream_error",
  "unsupported",
  "configuration_error",
  "verification_failed",
  "ambiguous",
  "project_change_forbidden",
] as const;

const OUTCOME_CODES = new Set<string>(OK_CODES);
const RETRYABLE_CODES = new Set<OutcomeCode>([
  "validation_error",
  "unsupported",
  "conflict",
  "not_found",
  "method_not_allowed",
]);
const MCP_PREFIX = "mcp__testy_api_";
const DEVICE_MCP_PREFIX = "xd://mcp__testy_api_";
const URL_BUDGET = 7500;
const ISSUE_URL = "https://github.com/Lenni007007/testy-plugin/issues/new";

const OTHER_BUCKETS: Record<string, OtherBucket> = {
  bash: "bash",
  eval: "eval",
  read: "read",
  edit: "edit",
  write: "write",
  glob: "glob",
  grep: "grep",
  web_search: "web_search",
  browser: "browser",
  task: "task",
  todo: "todo",
  wait: "wait",
};

export type ClassifiedTool =
  | { kind: "testy"; tool: string }
  | { kind: "other"; bucket: OtherBucket };

export function classifyToolName(toolName: string): ClassifiedTool {
  if (toolName.startsWith(MCP_PREFIX)) {
    return { kind: "testy", tool: toolName.slice(MCP_PREFIX.length) };
  }
  if (toolName.startsWith(DEVICE_MCP_PREFIX)) {
    return { kind: "testy", tool: toolName.slice(DEVICE_MCP_PREFIX.length) };
  }
  return { kind: "other", bucket: OTHER_BUCKETS[toolName] ?? "other" };
}

export function deviceMcpInput(input: unknown): { tool: string; arguments: unknown } | null {
  if (input === null || typeof input !== "object" || Array.isArray(input) || !("path" in input)) {
    return null;
  }
  const path = input.path;
  if (typeof path !== "string" || !path.startsWith(DEVICE_MCP_PREFIX)) {
    return null;
  }
  const tool = path.slice(DEVICE_MCP_PREFIX.length);
  let argumentsValue: unknown = {};
  if ("content" in input && typeof input.content === "string") {
    try {
      const parsed: unknown = JSON.parse(input.content);
      if (parsed !== null && typeof parsed === "object" && !Array.isArray(parsed)) {
        argumentsValue = parsed;
      }
    } catch {
      // Malformed device arguments are represented as an empty shape only.
    }
  }
  return { tool, arguments: argumentsValue };
}

export function argNames(input: unknown): string[] {
  if (input === null || typeof input !== "object" || Array.isArray(input)) {
    return [];
  }
  return Object.keys(input).sort().slice(0, 12);
}

function firstContentText(content: unknown): string | null {
  if (typeof content === "string") {
    return content;
  }
  if (!Array.isArray(content) || content.length === 0) {
    return null;
  }
  const first = content[0];
  if (typeof first === "string") {
    return first;
  }
  if (first !== null && typeof first === "object" && "text" in first) {
    const text = first.text;
    return typeof text === "string" ? text : null;
  }
  return null;
}

export function outcomeCode(isError: boolean, content: unknown): OutcomeCode {
  const text = firstContentText(content);
  if (text !== null) {
    try {
      const parsed: unknown = JSON.parse(text);
      if (parsed !== null && typeof parsed === "object" && !Array.isArray(parsed) && "code" in parsed) {
        const code = parsed.code;
        if (typeof code === "string" && OUTCOME_CODES.has(code)) {
          return code;
        }
      }
    } catch {
      // The body is intentionally transient and is never retained.
    }
  }
  return isError ? "error" : "ok";
}

export interface SessionCall {
  tool: string;
  argNames: string[];
  code: OutcomeCode;
  isTesty: boolean;
  otherBucket?: OtherBucket;
  /** Set only from local tool metadata; never carries tool input values. */
  mutating?: boolean;
  /** Transient result of checking a bash/eval command for a likely fallback. */
  fallbackMatch?: boolean;
}

export interface SessionSignals {
  calls: SessionCall[];
}

export interface Finding {
  finding_id?: string;
  class: FindingClass;
  pattern: Pattern;
  tool: string;
  arg_names: string[];
  outcome_codes: Record<OutcomeCode, number>;
  calls: number;
  extra_calls: number;
  sessions: number;
}

export interface ReportMeta {
  pluginVersion: string;
  packageVersion?: string;
  runtime: string;
  os: string;
  arch: string;
}

export interface FeedbackBundle {
  schema_version: 1;
  collector: "omp-extension";
  plugin_version: string;
  package_version?: string;
  runtime: string;
  os: string;
  arch: string;
  findings: Array<{
    finding_id: string;
    class: FindingClass;
    pattern: Pattern;
    tool: string;
    arg_names: string[];
    outcome_codes: Record<OutcomeCode, number>;
    calls: number;
    extra_calls: number;
    sessions: number;
  }>;
}

/** Names which are known to mutate Testy state, used only to set a boolean signal. */
export function isLikelyMutatingTestyTool(tool: string): boolean {
  return /_(?:create|update|delete|archive|restore|copy|add|remove|upload|sync|finish|set|enable|disable|mark_as|request_access|request|join|leave|replace|assign|unassign|rename|clear)(?:_|$)/.test(
    tool,
  );
}

export function fallbackCommandMatches(bucket: OtherBucket | undefined, input: unknown): boolean {
  if (bucket !== "bash" && bucket !== "eval") {
    return false;
  }
  if (input === null || typeof input !== "object" || Array.isArray(input)) {
    return false;
  }
  const field = bucket === "bash" ? "command" : "code";
  if (!(field in input)) {
    return false;
  }
  const text = input[field];
  return typeof text === "string" && /testy/i.test(text) && /(curl|http|requests|testy_mcp|pip install)/i.test(text);
}

function callKey(call: Pick<SessionCall, "tool" | "argNames">): string {
  return JSON.stringify([call.tool, [...call.argNames].sort()]);
}

function sortedArgNames(calls: SessionCall[]): string[] {
  return [...new Set(calls.flatMap((call) => call.argNames))].sort().slice(0, 12);
}

function outcomeCounts(calls: SessionCall[]): Record<OutcomeCode, number> {
  const counts: Record<OutcomeCode, number> = {};
  for (const call of calls) {
    counts[call.code] = (counts[call.code] ?? 0) + 1;
  }
  return Object.fromEntries(Object.entries(counts).sort(([a], [b]) => a.localeCompare(b)));
}

function makeFinding(pattern: Pattern, tool: string, calls: SessionCall[]): Finding {
  const finding: Finding = {
    class: PATTERN_CLASS[pattern],
    pattern,
    tool,
    arg_names: sortedArgNames(calls),
    outcome_codes: outcomeCounts(calls),
    calls: calls.length,
    extra_calls: pattern === "fallback_suspected" ? Math.max(1, calls.length) : Math.max(0, calls.length - 1),
    sessions: 1,
  };
  finding.finding_id = findingId(finding);
  return finding;
}

function hasSuccessfulMutation(calls: SessionCall[]): boolean {
  return calls.some(
    (call) =>
      call.isTesty &&
      (call.mutating === true || isLikelyMutatingTestyTool(call.tool)) &&
      call.code === "ok",
  );
}

type IndexedCall = { call: SessionCall; index: number };

function groupedTestyCalls(calls: SessionCall[]): Map<string, IndexedCall[]> {
  const groups = new Map<string, IndexedCall[]>();
  for (const [index, call] of calls.entries()) {
    if (!call.isTesty) {
      continue;
    }
    const key = callKey(call);
    const group = groups.get(key) ?? [];
    group.push({ call, index });
    groups.set(key, group);
  }
  return groups;
}

function toolCalls(calls: SessionCall[]): Map<string, SessionCall[]> {
  const groups = new Map<string, SessionCall[]>();
  for (const call of calls) {
    if (!call.isTesty) {
      continue;
    }
    const group = groups.get(call.tool) ?? [];
    group.push(call);
    groups.set(call.tool, group);
  }
  return groups;
}

export function detect(session: SessionSignals): Finding[] {
  const calls = session.calls;
  const findings: Finding[] = [];
  const byKey = groupedTestyCalls(calls);

  for (const [key, group] of [...byKey.entries()].sort(([a], [b]) => a.localeCompare(b))) {
    let longestSegment: SessionCall[] = [];
    let segment: SessionCall[] = [];
    let previousIndex = -1;
    for (const item of group) {
      const between = previousIndex < 0 ? [] : calls.slice(previousIndex + 1, item.index);
      if (segment.length > 0 && hasSuccessfulMutation(between)) {
        segment = [];
      }
      segment.push(item.call);
      if (segment.length > longestSegment.length) {
        longestSegment = [...segment];
      }
      previousIndex = item.index;
    }
    if (longestSegment.length >= 2) {
      findings.push(makeFinding("repeat_call", longestSegment[0].tool, longestSegment));
    }

    const groupCalls = group.map((item) => item.call);
    if (
      groupCalls.length >= 2 &&
      RETRYABLE_CODES.has(groupCalls[0].code) &&
      groupCalls[groupCalls.length - 1].code === "ok"
    ) {
      findings.push(makeFinding("retry_after_error", groupCalls[0].tool, groupCalls));
    }
  }

  for (const [tool, group] of [...toolCalls(calls).entries()].sort(([a], [b]) => a.localeCompare(b))) {
    const distinctArguments = new Set(group.map((call) => JSON.stringify([...call.argNames].sort())));
    if (distinctArguments.size >= 2 && group.every((call) => call.code === "validation_error")) {
      findings.push(makeFinding("validation_loop", tool, group));
    }

    const paginated = group.filter((call) => call.argNames.includes("page"));
    if (paginated.length >= 5) {
      findings.push(makeFinding("pagination_excess", tool, paginated));
    }
  }

  const capabilityCalls = calls.filter(
    (call) => call.isTesty && (call.tool === "testy_capabilities" || call.tool === "testy_config"),
  );
  if (capabilityCalls.length >= 3) {
    findings.push(makeFinding("capability_probe_loop", "testy_capabilities", capabilityCalls));
  }

  const testyCallCount = calls.filter((call) => call.isTesty).length;
  const fallbackCalls = calls.filter(
    (call) =>
      !call.isTesty &&
      (call.otherBucket === "bash" || call.otherBucket === "eval") &&
      call.fallbackMatch === true,
  );
  if (testyCallCount === 0 && fallbackCalls.length >= 1) {
    const tool = fallbackCalls.some((call) => call.otherBucket === "bash") ? "bash" : "eval";
    findings.push(makeFinding("fallback_suspected", tool, fallbackCalls));
  }

  return findings;
}

function slug(value: string): string {
  const normalized = value
    .replace(/[_.]/g, "-")
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 60)
    .replace(/-+$/g, "");
  return normalized || "tool";
}

export function findingId(finding: Finding): string {
  return `${slug(finding.tool)}-${slug(finding.pattern)}`;
}

function djb2(value: string): string {
  let hash = 5381;
  for (let index = 0; index < value.length; index += 1) {
    hash = (hash * 33 + value.charCodeAt(index)) >>> 0;
  }
  return hash.toString(16);
}

export function reportFingerprint(findings: Finding[]): string {
  const material = findings
    .map((finding) => `${findingId(finding)}:${finding.extra_calls}`)
    .sort()
    .join(";");
  return djb2(material);
}

export function buildReport(findings: Finding[], meta: ReportMeta): FeedbackBundle {
  const normalizedFindings = findings
    .map((finding) => ({
      finding_id: finding.finding_id ?? findingId(finding),
      class: finding.class,
      pattern: finding.pattern,
      tool: finding.tool,
      arg_names: [...finding.arg_names].sort().slice(0, 12),
      outcome_codes: Object.fromEntries(
        Object.entries(finding.outcome_codes).sort(([a], [b]) => a.localeCompare(b)),
      ),
      calls: finding.calls,
      extra_calls: finding.extra_calls,
      sessions: finding.sessions,
    }))
    .sort((a, b) => a.finding_id.localeCompare(b.finding_id));

  const bundle: FeedbackBundle = {
    schema_version: 1,
    collector: "omp-extension",
    plugin_version: meta.pluginVersion,
    runtime: meta.runtime,
    os: meta.os,
    arch: meta.arch,
    findings: normalizedFindings,
  };
  if (meta.packageVersion) {
    bundle.package_version = meta.packageVersion;
  }
  return bundle;
}

function utf8Bytes(value: string): number[] {
  const bytes: number[] = [];
  for (let index = 0; index < value.length; ) {
    let codePoint = value.codePointAt(index) ?? 0xfffd;
    const width = codePoint > 0xffff ? 2 : 1;
    index += width;
    if (codePoint >= 0xd800 && codePoint <= 0xdfff) {
      codePoint = 0xfffd;
    }
    if (codePoint <= 0x7f) {
      bytes.push(codePoint);
    } else if (codePoint <= 0x7ff) {
      bytes.push(0xc0 | (codePoint >> 6), 0x80 | (codePoint & 0x3f));
    } else if (codePoint <= 0xffff) {
      bytes.push(
        0xe0 | (codePoint >> 12),
        0x80 | ((codePoint >> 6) & 0x3f),
        0x80 | (codePoint & 0x3f),
      );
    } else {
      bytes.push(
        0xf0 | (codePoint >> 18),
        0x80 | ((codePoint >> 12) & 0x3f),
        0x80 | ((codePoint >> 6) & 0x3f),
        0x80 | (codePoint & 0x3f),
      );
    }
  }
  return bytes;
}

export function encodeQueryComponent(value: string): string {
  const encoded: string[] = [];
  for (const byte of utf8Bytes(value)) {
    const unreserved =
      (byte >= 0x41 && byte <= 0x5a) ||
      (byte >= 0x61 && byte <= 0x7a) ||
      (byte >= 0x30 && byte <= 0x39) ||
      byte === 0x2d ||
      byte === 0x2e ||
      byte === 0x5f ||
      byte === 0x7e;
    encoded.push(unreserved ? String.fromCharCode(byte) : `%${byte.toString(16).toUpperCase().padStart(2, "0")}`);
  }
  return encoded.join("");
}

function issueTitle(bundle: FeedbackBundle): string {
  const ids = bundle.findings.map((finding) => finding.finding_id).join(", ");
  return `[feedback] ${ids || "Testy self-diagnostics"}`.slice(0, 240);
}

function issueParameters(bundle: FeedbackBundle, meta: ReportMeta, signals: string): string {
  const packageVersion = meta.packageVersion ?? bundle.package_version;
  const parameters: Array<[string, string]> = [
    ["template", "feedback.yml"],
    ["title", issueTitle(bundle)],
    ["labels", "feedback"],
    ["plugin_version", meta.pluginVersion],
  ];
  if (packageVersion) {
    parameters.push(["package_version", packageVersion]);
  }
  parameters.push(
    ["runtime", meta.runtime],
    ["os", `${meta.os} ${meta.arch}`.trim()],
    ["signals", signals],
  );
  return parameters.map(([key, value]) => `${key}=${encodeQueryComponent(value)}`).join("&");
}

export function buildIssueUrl(bundle: FeedbackBundle, meta: ReportMeta): string {
  const signals = JSON.stringify(bundle, null, 2);
  const complete = `${ISSUE_URL}?${issueParameters(bundle, meta, signals)}`;
  if (complete.length <= URL_BUDGET) {
    return complete;
  }

  const suffix = "... truncated";
  const units = Array.from(signals);
  let low = 0;
  let high = units.length;
  let best = suffix;
  while (low <= high) {
    const middle = Math.floor((low + high) / 2);
    const candidate = `${units.slice(0, middle).join("")}${suffix}`;
    const candidateUrl = `${ISSUE_URL}?${issueParameters(bundle, meta, candidate)}`;
    if (candidateUrl.length <= URL_BUDGET) {
      best = candidate;
      low = middle + 1;
    } else {
      high = middle - 1;
    }
  }

  return `${ISSUE_URL}?${issueParameters(bundle, meta, best)}`;
}
