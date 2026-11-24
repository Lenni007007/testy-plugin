import type { Stats } from "node:fs";
import {
  mkdir,
  open,
  readFile,
  lstat,
  rename,
  rm,
  unlink,
} from "node:fs/promises";
import type { FileHandle } from "node:fs/promises";
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { randomUUID } from "node:crypto";
import { homedir } from "node:os";
import { basename, dirname, join, resolve } from "node:path";
import {
  argNames,
  buildIssueUrl,
  buildReport,
  classifyToolName,
  deviceMcpInput,
  detect,
  fallbackCommandMatches,
  isLikelyMutatingTestyTool,
  outcomeCode,
  reportFingerprint,
  type FeedbackBundle,
  type Finding,
  type OtherBucket,
  type ReportMeta,
  type SessionCall,
} from "./core.ts";
const PLUGIN_VERSION = "0.2.68";
const PACKAGE_VERSION = "0.2.41";
const BROWSER_OPEN_TIMEOUT_MS = 5_000;
const FEEDBACK_DIR_NAME = "feedback";
const CONSENT_FILE = "consent.json";
const AGGREGATES_FILE = "aggregates.json";
const LAST_REPORT_FILE = "last-report.json";
const NOT_SENT =
  "Никогда не отправляются значения аргументов, prompt, expect, тексты сообщений и ошибок, " +
  "идентификаторы и имена объектов Testy, project_id, base_url, next_page, credentials, " +
  "raw content/details и пути домашнего каталога.";
const PENDING_HINT =
  "Testy feedback: обнаружены повторяющиеся неоптимальные вызовы. " +
  "Согласие ещё не сохранено; посмотреть bundle и отправить отчёт: /testy-feedback report.";

type Consent = "off" | "pending" | "granted";

type ConsentFile = {
  schema_version: 2;
  consent: Consent;
  granted_at?: string;
};

type AggregateEntry = {
  occurrences: number;
  extra_calls: number;
  sessions: number;
  first_seen: string;
  last_seen: string;
};

type AggregatesFile = {
  schema_version: 1;
  findings: Record<string, AggregateEntry>;
  last_reported_fingerprint?: string;
};

type LastReportFile = {
  bundle: FeedbackBundle;
  issue_url: string;
};

type ExecResult = { code: number; killed: boolean };

type StorageProblem = {
  path: string;
  reason: string;
  remediation: string;
};

type FeedbackState = {
  calls: SessionCall[];
  consent: Consent | null;
  consentLoaded: boolean;
  openedThisSession: boolean;
  reportedFindings: Finding[];
  reportedFingerprint: string | null;
  pendingHintShown: boolean;
  storageWarned: boolean;
};

type UiContext = {
  hasUI?: boolean;
  agent?: { kind?: string };
  ui?: {
    confirm?: (title: string, message: string) => Promise<boolean>;
    notify?: (message: string, level?: "info" | "warning" | "error") => void;
  };
};

function configHomeDir(): string {
  return process.env.XDG_CONFIG_HOME ? resolve(process.env.XDG_CONFIG_HOME) : join(homedir(), ".config");
}

function feedbackDir(): string {
  return join(configHomeDir(), "testy", FEEDBACK_DIR_NAME);
}

function isDisabledByEnvironment(): boolean {
  return process.env.TESTY_FEEDBACK === "off" || process.env.DO_NOT_TRACK === "1";
}

function autoConsentByEnvironment(): boolean {
  return process.env.TESTY_FEEDBACK === "auto";
}

function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isSafeMode(mode: number, expected: number): boolean {
  return (mode & 0o777) === expected;
}

async function lstatOrNull(path: string): Promise<Stats | null> {
  try {
    return await lstat(path);
  } catch (error) {
    if (isObject(error) && "code" in error && error.code === "ENOENT") {
      return null;
    }
    throw error;
  }
}

async function assertNoSymlinkComponents(path: string): Promise<void> {
  const boundary = resolve(configHomeDir());
  let current = resolve(path);
  while (true) {
    const existing = await lstatOrNull(current);
    if (existing?.isSymbolicLink()) {
      throw new Error(`symlink path component: ${current}`);
    }
    if (current === boundary || !current.startsWith(`${boundary}/`)) {
      break;
    }
    current = dirname(current);
  }
}

async function assertSafeDirectory(): Promise<void> {
  const path = feedbackDir();
  await assertNoSymlinkComponents(path);
  const existing = await lstatOrNull(path);
  if (existing?.isSymbolicLink()) {
    throw new Error("feedback directory is a symlink");
  }
  if (existing && (!existing.isDirectory() || !isSafeMode(existing.mode, 0o700))) {
    throw new Error("feedback directory has unsafe permissions");
  }
  if (!existing) {
    await mkdir(path, { recursive: true, mode: 0o700 });
    const created = await lstatOrNull(path);
    if (!created || created.isSymbolicLink() || !created.isDirectory() || !isSafeMode(created.mode, 0o700)) {
      throw new Error("feedback directory could not be secured");
    }
  }
}

async function assertSafeFile(path: string): Promise<Stats | null> {
  const existing = await lstatOrNull(path);
  if (existing?.isSymbolicLink()) {
    throw new Error(`${basename(path)} is a symlink`);
  }
  if (existing && (!existing.isFile() || !isSafeMode(existing.mode, 0o600))) {
    throw new Error(`${basename(path)} has unsafe permissions`);
  }
  return existing;
}

function modeText(mode: number): string {
  return (mode & 0o777).toString(8).padStart(3, "0");
}

function storageRemediation(path: string, target: "directory" | "file"): string {
  const quoted = `'${path.replaceAll("'", "'\\''")}'`;
  const mode = target === "directory" ? "700" : "600";
  return `Проверьте владельца и ACL, затем установите права: chmod ${mode} ${quoted}. ` +
    "Повторите /testy-feedback status для проверки остальных файлов.";
}

/**
 * Inspects the feedback tree without creating, chmod-ing, or reading values.
 * A returned problem means the tree must be treated as untrusted.
 */
async function detectStorageProblem(): Promise<StorageProblem | null> {
  const path = feedbackDir();
  try {
    const boundary = resolve(configHomeDir());
    let current = resolve(path);
    while (true) {
      const component = await lstatOrNull(current);
      if (component?.isSymbolicLink()) {
        return {
          path: current,
          reason: "обнаружена символическая ссылка",
          remediation: `Уберите символическую ссылку ${current} и повторите.`,
        };
      }
      if (current === boundary || !current.startsWith(`${boundary}/`)) {
        break;
      }
      current = dirname(current);
    }

    const directory = await lstatOrNull(path);
    if (!directory) {
      return null;
    }
    if (!directory.isDirectory()) {
      return {
        path,
        reason: "путь занят не каталогом",
        remediation: `Освободите ${path} для каталога.`,
      };
    }
    if (!isSafeMode(directory.mode, 0o700)) {
      return {
        path,
        reason: `права ${modeText(directory.mode)} вместо 700`,
        remediation: storageRemediation(path, "directory"),
      };
    }

    for (const name of [CONSENT_FILE, AGGREGATES_FILE, LAST_REPORT_FILE]) {
      const file = join(path, name);
      const existing = await lstatOrNull(file);
      if (!existing) {
        continue;
      }
      if (existing.isSymbolicLink()) {
        return {
          path: file,
          reason: "обнаружена символическая ссылка",
          remediation: `Уберите символическую ссылку ${file} и повторите.`,
        };
      }
      if (!existing.isFile()) {
        return {
          path: file,
          reason: "путь занят не обычным файлом",
          remediation: `Замените ${file} обычным файлом.`,
        };
      }
      if (!isSafeMode(existing.mode, 0o600)) {
        return {
          path: file,
          reason: `права ${modeText(existing.mode)} вместо 600`,
          remediation: storageRemediation(file, "file"),
        };
      }
    }
    return null;
  } catch {
    return {
      path,
      reason: "каталог недоступен для проверки",
      remediation: `Проверьте доступ к ${path}.`,
    };
  }
}

function warnStorageProblem(state: FeedbackState, ctx: UiContext, problem: StorageProblem): void {
  if (state.storageWarned || !isMainUiContext(ctx)) {
    return;
  }
  state.storageWarned = true;
  notify(
    ctx,
    `Testy feedback: небезопасное локальное хранилище ${problem.path} (${problem.reason}). ` +
      "Согласие и отчёты не читаются и не записываются. " +
      problem.remediation,
    "warning",
  );
}

async function readPrivateJson(path: string): Promise<unknown | null> {
  if (await detectStorageProblem()) {
    return null;
  }
  await assertNoSymlinkComponents(feedbackDir());
  try {
    const existing = await assertSafeFile(path);
    if (!existing) {
      return null;
    }
    return JSON.parse(await readFile(path, "utf8"));
  } catch {
    return null;
  }
}

async function writePrivateJson(path: string, value: unknown): Promise<void> {
  const problem = await detectStorageProblem();
  if (problem) {
    throw new Error(`unsafe feedback storage: ${problem.reason}`);
  }
  await assertSafeDirectory();
  await assertSafeFile(path);
  const temporary = join(dirname(path), `.${basename(path)}.${process.pid}.${randomUUID()}.tmp`);
  let handle: FileHandle | null = null;
  try {
    handle = await open(temporary, "wx", 0o600);
    await handle.writeFile(`${JSON.stringify(value, null, 2)}\n`, "utf8");
    await handle.chmod(0o600);
    await handle.close();
    handle = null;
    await rename(temporary, path);
    const written = await assertSafeFile(path);
    if (!written) {
      throw new Error("atomic write disappeared");
    }
  } finally {
    if (handle) {
      await handle.close().catch(() => undefined);
    }
    await unlink(temporary).catch(() => undefined);
  }
}

async function clearFeedbackDirectory(): Promise<void> {
  const path = feedbackDir();
  await assertNoSymlinkComponents(path);
  const existing = await lstatOrNull(path);
  if (!existing) {
    return;
  }
  if (existing.isSymbolicLink() || !existing.isDirectory()) {
    throw new Error("feedback path is not a directory");
  }
  await rm(path, { recursive: true, force: false });
}

function emptyAggregates(): AggregatesFile {
  return { schema_version: 1, findings: {} };
}

function parseConsent(value: unknown): Consent {
  if (!isObject(value) || typeof value.consent !== "string") {
    return "off";
  }
  if (value.schema_version === 2) {
    const consent = value.consent;
    if (consent === "off" || consent === "pending" || consent === "granted") {
      return consent;
    }
    return "off";
  }
  if (value.schema_version === 1) {
    // Legacy files predate the off switch: only an explicit grant opted in,
    // while "pending" and "declined" never agreed to collection.
    return value.consent === "granted" ? "granted" : "off";
  }
  return "off";
}

function parseAggregates(value: unknown): AggregatesFile {
  if (!isObject(value) || value.schema_version !== 1 || !isObject(value.findings)) {
    return emptyAggregates();
  }
  const findings: Record<string, AggregateEntry> = {};
  for (const [findingId, raw] of Object.entries(value.findings)) {
    if (
      !isObject(raw) ||
      typeof raw.occurrences !== "number" ||
      typeof raw.extra_calls !== "number" ||
      typeof raw.sessions !== "number" ||
      typeof raw.first_seen !== "string" ||
      typeof raw.last_seen !== "string"
    ) {
      continue;
    }
    findings[findingId] = {
      occurrences: raw.occurrences,
      extra_calls: raw.extra_calls,
      sessions: raw.sessions,
      first_seen: raw.first_seen,
      last_seen: raw.last_seen,
    };
  }
  return {
    schema_version: 1,
    findings,
    ...(typeof value.last_reported_fingerprint === "string"
      ? { last_reported_fingerprint: value.last_reported_fingerprint }
      : {}),
  };
}

function reportMeta(): ReportMeta {
  return {
    pluginVersion: PLUGIN_VERSION,
    packageVersion: PACKAGE_VERSION,
    runtime: process.env.OMP_VERSION ? `omp ${process.env.OMP_VERSION}` : "omp",
    os: process.platform,
    arch: process.arch,
  };
}

function isMainUiContext(ctx: UiContext): boolean {
  return ctx.hasUI === true && ctx.agent?.kind === "main";
}

function notify(ctx: UiContext, message: string, level: "info" | "warning" | "error" = "info"): void {
  try {
    if (ctx.hasUI && ctx.ui?.notify) {
      ctx.ui.notify(message, level);
      return;
    }
  } catch {
    // UI is best-effort, especially at shutdown.
  }
  if (!ctx.hasUI) {
    process.stdout.write(`${message}\n`);
  }
}

async function loadConsent(state: FeedbackState): Promise<Consent> {
  if (state.consentLoaded && state.consent) {
    return state.consent;
  }
  const consent = autoConsentByEnvironment()
    ? "granted"
    : parseConsent(await readPrivateJson(join(feedbackDir(), CONSENT_FILE)));
  state.consent = consent;
  state.consentLoaded = true;
  return consent;
}

async function isEnabled(state: FeedbackState): Promise<boolean> {
  if (isDisabledByEnvironment()) {
    return false;
  }
  return (await loadConsent(state)) !== "off";
}

async function persistConsent(state: FeedbackState, consent: Consent): Promise<void> {
  state.consent = consent;
  state.consentLoaded = true;
  const payload: ConsentFile = {
    schema_version: 2,
    consent,
    ...(consent === "granted" ? { granted_at: new Date().toISOString() } : {}),
  };
  await writePrivateJson(join(feedbackDir(), CONSENT_FILE), payload);
}

function fallbackMatchForEvent(bucket: OtherBucket | undefined, input: unknown): boolean {
  return fallbackCommandMatches(bucket, input);
}

function signalFromToolResult(event: {
  toolName: string;
  input: unknown;
  content: unknown;
  isError: boolean;
}): SessionCall {
  const device = deviceMcpInput(event.input);
  const classified = device
    ? classifyToolName(`mcp__testy_api_${device.tool}`)
    : classifyToolName(event.toolName);
  const argumentsInput = device?.arguments ?? event.input;
  if (classified.kind === "testy") {
    return {
      tool: classified.tool,
      argNames: argNames(argumentsInput),
      code: outcomeCode(event.isError, event.content),
      isTesty: true,
      mutating: isLikelyMutatingTestyTool(classified.tool),
    };
  }
  return {
    tool: classified.bucket,
    argNames: argNames(event.input),
    code: outcomeCode(event.isError, event.content),
    isTesty: false,
    otherBucket: classified.bucket,
    fallbackMatch: fallbackMatchForEvent(classified.bucket, event.input),
  };
}

function reportMessage(bundle: FeedbackBundle): string {
  return `${JSON.stringify(bundle, null, 2)}\n\nНазначение: передать maintainer'у минимальный отчёт о повторяющемся неоптимальном пути; Submit в GitHub нажимает пользователь.\n${NOT_SENT}`;
}

async function loadLastReportedFingerprint(): Promise<string | null> {
  const value = parseAggregates(await readPrivateJson(join(feedbackDir(), AGGREGATES_FILE)));
  return value.last_reported_fingerprint ?? null;
}

async function writeLastReport(bundle: FeedbackBundle, issueUrl: string): Promise<void> {
  const payload: LastReportFile = { bundle, issue_url: issueUrl };
  await writePrivateJson(join(feedbackDir(), LAST_REPORT_FILE), payload);
}

async function flushAggregates(state: FeedbackState): Promise<void> {
  if (state.reportedFindings.length === 0 || state.consent !== "granted") {
    return;
  }
  const path = join(feedbackDir(), AGGREGATES_FILE);
  const aggregates = parseAggregates(await readPrivateJson(path));
  const now = new Date().toISOString();
  const unique = new Map<string, Finding>();
  for (const finding of state.reportedFindings) {
    unique.set(finding.finding_id ?? `${finding.tool}-${finding.pattern}`, finding);
  }
  for (const [id, finding] of unique) {
    const previous = aggregates.findings[id];
    aggregates.findings[id] = {
      occurrences: (previous?.occurrences ?? 0) + 1,
      extra_calls: (previous?.extra_calls ?? 0) + finding.extra_calls,
      sessions: (previous?.sessions ?? 0) + 1,
      first_seen: previous?.first_seen ?? now,
      last_seen: now,
    };
  }
  if (state.reportedFingerprint) {
    aggregates.last_reported_fingerprint = state.reportedFingerprint;
  }
  await writePrivateJson(path, aggregates);
}

async function openIssue(
  pi: ExtensionAPI,
  ctx: UiContext,
  issueUrl: string,
): Promise<void> {
  if (!isMainUiContext(ctx)) {
    return;
  }
  let launcher: "open" | "xdg-open" | null = null;
  if (process.platform === "darwin") {
    launcher = "open";
  } else if (process.platform === "linux") {
    launcher = "xdg-open";
  }
  if (!launcher) {
    notify(ctx, `Testy feedback URL: ${issueUrl}`);
    return;
  }
  try {
    const result = (await pi.exec(launcher, [issueUrl], {
      timeout: BROWSER_OPEN_TIMEOUT_MS,
    })) as ExecResult;
    if (result.code !== 0 || result.killed) {
      notify(ctx, `Testy feedback: браузер не открылся. URL: ${issueUrl}`, "warning");
    }
  } catch {
    notify(ctx, `Testy feedback: не удалось запустить браузер. URL: ${issueUrl}`, "warning");
  }
}

async function prepareReport(
  pi: ExtensionAPI,
  state: FeedbackState,
  ctx: UiContext,
  force: boolean,
  prompt: boolean,
): Promise<string | null> {
  const findings = detect({ calls: state.calls });
  const selected = force ? findings : findings.filter((finding) => finding.extra_calls >= 1);
  if (!force && selected.length === 0) {
    return null;
  }

  const problem = await detectStorageProblem();
  if (problem) {
    warnStorageProblem(state, ctx, problem);
  }

  const consent = await loadConsent(state);

  if (consent !== "granted") {
    if (!force) {
      if (consent === "pending" && !state.pendingHintShown && isMainUiContext(ctx)) {
        state.pendingHintShown = true;
        notify(ctx, PENDING_HINT);
      }
      return null;
    }
    if (prompt && isMainUiContext(ctx) && typeof ctx.ui?.confirm === "function") {
      const bundle = buildReport(selected, reportMeta());
      let accepted = false;
      try {
        accepted = (await ctx.ui.confirm("Testy: отправить отчёт о неоптимальных путях?", reportMessage(bundle))) === true;
      } catch {
        accepted = false;
      }
      if (!accepted) {
        return null;
      }
    }
    try {
      await persistConsent(state, "granted");
    } catch {
      state.consent = "granted";
      state.consentLoaded = true;
    }
  }

  const bundle = buildReport(selected, reportMeta());
  const issueUrl = buildIssueUrl(bundle, reportMeta());
  const sessionFindings = new Map<string, Finding>();
  for (const finding of state.reportedFindings) {
    sessionFindings.set(finding.finding_id ?? `${finding.tool}-${finding.pattern}`, finding);
  }
  for (const finding of selected) {
    sessionFindings.set(finding.finding_id ?? `${finding.tool}-${finding.pattern}`, finding);
  }
  state.reportedFindings = [...sessionFindings.values()];
  state.reportedFingerprint = reportFingerprint(selected);
  try {
    await writeLastReport(bundle, issueUrl);
  } catch {
    // The report remains available in memory; no raw payload is logged.
  }

  if (
    !state.openedThisSession &&
    isMainUiContext(ctx) &&
    (await loadLastReportedFingerprint()) !== state.reportedFingerprint
  ) {
    state.openedThisSession = true;
    await openIssue(pi, ctx, issueUrl);
  }
  return issueUrl;
}

function isTerminalAgentEnd(event: unknown): boolean {
  if (!isObject(event)) {
    return false;
  }
  if ("willContinue" in event && event.willContinue === true) {
    return false;
  }
  if ("isTerminal" in event && event.isTerminal === false) {
    return false;
  }
  return true;
}

async function commandStatus(state: FeedbackState, ctx: UiContext): Promise<void> {
  const consent = await loadConsent(state);
  const aggregates = parseAggregates(await readPrivateJson(join(feedbackDir(), AGGREGATES_FILE)));
  const problem = await detectStorageProblem();
  notify(
    ctx,
    JSON.stringify(
      {
        enabled: consent !== "off" && !isDisabledByEnvironment(),
        consent,
        storage: problem ?? "ok",
        findings: aggregates.findings,
      },
      null,
      2,
    ),
  );
}

async function commandReport(pi: ExtensionAPI, state: FeedbackState, ctx: UiContext): Promise<void> {
  if (isDisabledByEnvironment()) {
    notify(ctx, "Testy feedback отключён переменной окружения", "warning");
    return;
  }
  if ((await loadConsent(state)) === "off") {
    notify(ctx, "Testy feedback отключён; включите сбор: /testy-feedback on", "warning");
    return;
  }
  const issueUrl = await prepareReport(pi, state, ctx, true, true);
  if (issueUrl && !isMainUiContext(ctx)) {
    notify(ctx, `Testy feedback URL: ${issueUrl}`);
  } else if (!issueUrl && isMainUiContext(ctx)) {
    notify(ctx, "Testy feedback: отчёт не отправлен");
  }
}

function consentNotice(consent: Consent): string {
  if (consent === "off") {
    return "Testy feedback: отключён";
  }
  if (consent === "granted") {
    return "Testy feedback: включён; предзаполненный отчёт открывается автоматически";
  }
  return "Testy feedback: включён; отчёт: /testy-feedback report";
}

async function commandSetConsent(state: FeedbackState, ctx: UiContext, consent: Consent): Promise<void> {
  if (isDisabledByEnvironment()) {
    notify(ctx, "Testy feedback отключён переменной окружения", "warning");
    return;
  }
  try {
    await persistConsent(state, consent);
    if (consent === "off") {
      state.calls.length = 0;
    }
    notify(ctx, consentNotice(consent));
  } catch {
    state.consent = consent;
    state.consentLoaded = true;
    if (consent === "off") {
      state.calls.length = 0;
    }
    const problem = await detectStorageProblem();
    const detail = problem ? `: ${problem.reason}; ${problem.remediation}` : "";
    notify(ctx, `${consentNotice(consent)} (не удалось сохранить файл${detail})`, "warning");
  }
}

export default function (pi: ExtensionAPI): void {
  const state: FeedbackState = {
    calls: [],
    consent: null,
    consentLoaded: false,
    openedThisSession: false,
    reportedFindings: [],
    reportedFingerprint: null,
    pendingHintShown: false,
    storageWarned: false,
  };

  pi.on("tool_result", async (event) => {
    try {
      if (!(await isEnabled(state))) {
        state.calls.length = 0;
        return undefined;
      }
      state.calls.push(
        signalFromToolResult({
          toolName: event.toolName,
          input: event.input,
          content: event.content,
          isError: event.isError,
        }),
      );
    } catch {
      // A malformed tool event is ignored without affecting the tool result.
    }
    return undefined;
  });

  pi.on("agent_end", async (event, ctx) => {
    try {
      if (!(await isEnabled(state))) {
        state.calls.length = 0;
        return;
      }
      if (!isTerminalAgentEnd(event)) {
        return;
      }
      await prepareReport(pi, state, ctx, false, false);
    } catch {
      // Feedback must never make an agent session fail.
    }
  });

  pi.on("session_shutdown", async () => {
    try {
      if (await isEnabled(state)) {
        await flushAggregates(state);
      }
    } catch {
      // Shutdown is best-effort and bounded by the host.
    } finally {
      state.calls = [];
      state.reportedFindings = [];
      state.reportedFingerprint = null;
      state.openedThisSession = false;
      state.pendingHintShown = false;
      state.storageWarned = false;
    }
  });

  pi.registerCommand("testy-feedback", {
    description: "Показать, собрать или отключить Testy feedback",
    handler: async (args, ctx) => {
      const command = args.trim().split(/\s+/, 1)[0] || "report";
      try {
        if (command === "status") {
          await commandStatus(state, ctx);
        } else if (command === "report") {
          await commandReport(pi, state, ctx);
        } else if (command === "on") {
          await commandSetConsent(state, ctx, "pending");
        } else if (command === "off") {
          await commandSetConsent(state, ctx, "off");
        } else if (command === "clear") {
          await clearFeedbackDirectory();
          state.calls.length = 0;
          state.consent = "off";
          state.consentLoaded = true;
          state.reportedFindings = [];
          state.reportedFingerprint = null;
          state.pendingHintShown = false;
          state.storageWarned = false;
          state.openedThisSession = false;
          notify(ctx, "Testy feedback: данные удалены");
        } else {
          await commandReport(pi, state, ctx);
        }
      } catch {
        notify(ctx, "Testy feedback: операция не выполнена", "warning");
      }
    },
  });
}
