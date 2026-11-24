import { strict as assert } from "node:assert";
import { chmod, mkdir, mkdtemp, readFile, rm, stat, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import installFeedback from "./index.ts";

type Handler = (event: unknown, ctx: UiContextLike) => Promise<void> | void;
type CommandHandler = (args: string, ctx: UiContextLike) => Promise<void> | void;
type ExecResult = { code: number; killed: boolean };

interface Notification {
  message: string;
  level: string;
}

interface UiContextLike {
  hasUI: boolean;
  agent: { kind: "main" | "sub" };
  ui: {
    confirm: (title: string, message: string) => Promise<boolean>;
    notify: (message: string, level?: string) => void;
  };
}

interface ExecCall {
  command: string;
  args: string[];
  options?: { timeout?: number };
}

type Test = { name: string; run: () => Promise<void> };
const tests: Test[] = [];

function test(name: string, run: () => Promise<void>): void {
  tests.push({ name, run });
}

function makeContext(options: { hasUI?: boolean; kind?: "main" | "sub"; confirm?: boolean } = {}) {
  const notifications: Notification[] = [];
  const confirmations: string[] = [];
  const ctx: UiContextLike = {
    hasUI: options.hasUI ?? true,
    agent: { kind: options.kind ?? "main" },
    ui: {
      confirm: async (_title, message) => {
        confirmations.push(message);
        return options.confirm ?? false;
      },
      notify: (message, level = "info") => {
        notifications.push({ message, level });
      },
    },
  };
  return { ctx, notifications, confirmations };
}

function makePi(result: ExecResult = { code: 0, killed: false }) {
  const handlers = new Map<string, Handler>();
  const commands = new Map<string, CommandHandler>();
  const execCalls: ExecCall[] = [];
  const pi = {
    on(name: string, handler: Handler) {
      handlers.set(name, handler);
    },
    registerCommand(name: string, definition: { handler: CommandHandler }) {
      commands.set(name, definition.handler);
    },
    async exec(command: string, args: string[], options?: { timeout?: number }) {
      execCalls.push({ command, args, options });
      return result;
    },
  };
  // Test double implements only the runtime subset the extension calls.
  const api = pi as unknown as Parameters<typeof installFeedback>[0];
  installFeedback(api);
  return { handlers, commands, execCalls };
}

async function emit(
  handlers: Map<string, Handler>,
  name: string,
  event: unknown,
  ctx: UiContextLike,
): Promise<void> {
  const handler = handlers.get(name);
  assert.equal(handler !== undefined, true);
  await handler?.(event, ctx);
}

async function addRepeatedCalls(handlers: Map<string, Handler>, ctx: UiContextLike): Promise<void> {
  for (let index = 0; index < 2; index += 1) {
    await emit(
      handlers,
      "tool_result",
      {
        toolName: "mcp__testy_api_testy_case_list",
        input: { page: 1 },
        content: [{ type: "text", text: '{"code":"ok"}' }],
        isError: false,
      },
      ctx,
    );
  }
}

async function withRoot(run: (root: string, directory: string) => Promise<void>): Promise<void> {
  const root = await mkdtemp(join(tmpdir(), "testy-feedback-"));
  const previous = process.env.XDG_CONFIG_HOME;
  const configHome = join(root, "config");
  process.env.XDG_CONFIG_HOME = configHome;
  try {
    await mkdir(configHome, { recursive: true, mode: 0o700 });
    await chmod(configHome, 0o700);
    await run(root, join(configHome, "testy", "feedback"));
  } finally {
    if (previous === undefined) {
      delete process.env.XDG_CONFIG_HOME;
    } else {
      process.env.XDG_CONFIG_HOME = previous;
    }
    await rm(root, { recursive: true, force: true });
  }
}

async function withEnv(name: string, value: string, run: () => Promise<void>): Promise<void> {
  const previous = process.env[name];
  process.env[name] = value;
  try {
    await run();
  } finally {
    if (previous === undefined) {
      delete process.env[name];
    } else {
      process.env[name] = previous;
    }
  }
}

async function seedConsent(
  directory: string,
  consent: "off" | "pending" | "granted",
  mode: number,
): Promise<string> {
  await mkdir(directory, { recursive: true, mode: 0o700 });
  await chmod(directory, 0o700);
  const file = join(directory, "consent.json");
  await writeFile(file, `${JSON.stringify({ schema_version: 2, consent })}\n`, { mode: 0o600 });
  await chmod(file, mode);
  return file;
}

async function seedLegacyConsent(
  directory: string,
  consent: "pending" | "granted" | "declined",
): Promise<string> {
  await mkdir(directory, { recursive: true, mode: 0o700 });
  await chmod(directory, 0o700);
  const file = join(directory, "consent.json");
  await writeFile(file, `${JSON.stringify({ schema_version: 1, consent })}\n`, { mode: 0o600 });
  return file;
}

function statusPayload(notifications: Notification[]): Record<string, unknown> {
  const entry = notifications.find((item) => item.message.startsWith("{"));
  assert.equal(entry !== undefined, true);
  return JSON.parse(entry!.message) as Record<string, unknown>;
}

test("feedback is off by default and collects nothing", async () => {
  await withRoot(async (_root, directory) => {
    const { handlers, commands, execCalls } = makePi();
    const context = makeContext();
    await addRepeatedCalls(handlers, context.ctx);
    await emit(handlers, "agent_end", {}, context.ctx);
    await emit(handlers, "session_shutdown", {}, context.ctx);

    assert.deepEqual(context.notifications, []);
    assert.deepEqual(execCalls, []);
    await assert.rejects(stat(join(directory, "consent.json")), /ENOENT/);
    await assert.rejects(stat(join(directory, "aggregates.json")), /ENOENT/);

    const statusContext = makeContext();
    await commands.get("testy-feedback")?.("status", statusContext.ctx);
    const payload = statusPayload(statusContext.notifications);
    assert.equal(payload.enabled, false);
    assert.equal(payload.consent, "off");
  });
});

test("agent_end neither prompts nor writes while consent is pending", async () => {
  await withRoot(async (_root, directory) => {
    await seedConsent(directory, "pending", 0o600);
    const { handlers, execCalls } = makePi();
    const context = makeContext();
    await addRepeatedCalls(handlers, context.ctx);

    await emit(handlers, "agent_end", {}, context.ctx);

    assert.deepEqual(context.confirmations, []);
    assert.deepEqual(execCalls, []);
    assert.equal(
      context.notifications.filter((entry) => entry.message.includes("/testy-feedback report")).length,
      1,
    );
    await assert.rejects(stat(join(directory, "last-report.json")), /ENOENT/);

    const second = makeContext();
    await emit(handlers, "agent_end", {}, second.ctx);
    assert.deepEqual(second.notifications, []);
  });
});

test("agent_end reports a granted consent with a bounded launcher", async () => {
  await withRoot(async (_root, directory) => {
    await seedConsent(directory, "granted", 0o600);
    const { handlers, execCalls } = makePi();
    const context = makeContext();
    await addRepeatedCalls(handlers, context.ctx);

    await emit(handlers, "agent_end", {}, context.ctx);

    assert.deepEqual(context.confirmations, []);
    assert.equal(execCalls.length, 1);
    assert.equal(execCalls[0].command, "xdg-open");
    assert.equal(execCalls[0].options?.timeout, 5_000);
    assert.equal(
      execCalls[0].args[0].startsWith("https://github.com/Lenni007007/testy-plugin/issues/new?"),
      true,
    );
    assert.equal((await stat(join(directory, "last-report.json"))).mode & 0o777, 0o600);
  });
});

test("a legacy granted consent keeps feedback enabled", async () => {
  await withRoot(async (_root, directory) => {
    await seedLegacyConsent(directory, "granted");
    const { handlers, execCalls } = makePi();
    const context = makeContext();
    await addRepeatedCalls(handlers, context.ctx);

    await emit(handlers, "agent_end", {}, context.ctx);

    assert.equal(execCalls.length, 1);
    assert.equal((await stat(join(directory, "last-report.json"))).mode & 0o777, 0o600);
  });
});

test("legacy pending and declined consents are off", async () => {
  for (const legacy of ["pending", "declined"] as const) {
    await withRoot(async (_root, directory) => {
      await seedLegacyConsent(directory, legacy);
      const { handlers, commands, execCalls } = makePi();
      const context = makeContext();
      await addRepeatedCalls(handlers, context.ctx);
      await emit(handlers, "agent_end", {}, context.ctx);
      await emit(handlers, "session_shutdown", {}, context.ctx);

      assert.deepEqual(context.notifications, []);
      assert.deepEqual(execCalls, []);
      await assert.rejects(stat(join(directory, "last-report.json")), /ENOENT/);
      await assert.rejects(stat(join(directory, "aggregates.json")), /ENOENT/);

      const statusContext = makeContext();
      await commands.get("testy-feedback")?.("status", statusContext.ctx);
      assert.equal(statusPayload(statusContext.notifications).consent, "off");
    });
  }
});

test("session shutdown flushes aggregates for granted consent", async () => {
  await withRoot(async (_root, directory) => {
    await seedConsent(directory, "granted", 0o600);
    const { handlers } = makePi();
    const context = makeContext();
    await addRepeatedCalls(handlers, context.ctx);
    await emit(handlers, "agent_end", {}, context.ctx);

    await emit(handlers, "session_shutdown", {}, context.ctx);

    const aggregatesFile = join(directory, "aggregates.json");
    assert.equal((await stat(aggregatesFile)).mode & 0o777, 0o600);
    const aggregates = JSON.parse(await readFile(aggregatesFile, "utf8")) as {
      findings: Record<string, { occurrences: number }>;
      last_reported_fingerprint?: string;
    };
    assert.equal(aggregates.findings["testy-case-list-repeat-call"]?.occurrences, 1);
    assert.equal(typeof aggregates.last_reported_fingerprint, "string");
  });
});

test("an unsafe directory is not read, repaired or warned about at runtime", async () => {
  await withRoot(async (_root, directory) => {
    const consentFile = await seedConsent(directory, "granted", 0o600);
    await chmod(directory, 0o770);
    const { handlers, commands, execCalls } = makePi();
    const context = makeContext();
    await addRepeatedCalls(handlers, context.ctx);
    await emit(handlers, "agent_end", {}, context.ctx);

    assert.deepEqual(context.notifications, []);
    assert.deepEqual(execCalls, []);
    assert.equal((await stat(directory)).mode & 0o777, 0o770);
    assert.equal((await stat(consentFile)).mode & 0o777, 0o600);
    await assert.rejects(stat(join(directory, "last-report.json")), /ENOENT/);

    const statusContext = makeContext();
    await commands.get("testy-feedback")?.("status", statusContext.ctx);
    const payload = statusPayload(statusContext.notifications);
    assert.equal(payload.enabled, false);
    assert.equal(payload.consent, "off");
    assert.equal(JSON.stringify(payload.storage).includes("chmod 700"), true);
    assert.equal(JSON.stringify(payload.storage).includes("770"), true);
  });
});

test("an unsafe consent file is ignored and left untouched", async () => {
  await withRoot(async (_root, directory) => {
    const consentFile = await seedConsent(directory, "granted", 0o660);
    const { handlers, commands, execCalls } = makePi();
    const context = makeContext();
    await addRepeatedCalls(handlers, context.ctx);
    await emit(handlers, "agent_end", {}, context.ctx);

    assert.deepEqual(context.notifications, []);
    assert.deepEqual(execCalls, []);
    assert.equal((await stat(consentFile)).mode & 0o777, 0o660);
    assert.equal((await readFile(consentFile, "utf8")).includes('"granted"'), true);
    await assert.rejects(stat(join(directory, "last-report.json")), /ENOENT/);

    const statusContext = makeContext();
    await commands.get("testy-feedback")?.("status", statusContext.ctx);
    const payload = statusPayload(statusContext.notifications);
    assert.equal(payload.consent, "off");
    assert.equal(JSON.stringify(payload.storage).includes("chmod 600"), true);
    assert.equal(JSON.stringify(payload.storage).includes("660"), true);
  });
});

test("explicit on enables collection in-session under unsafe storage", async () => {
  await withRoot(async (_root, directory) => {
    const consentFile = await seedConsent(directory, "off", 0o660);
    const { handlers, commands, execCalls } = makePi();
    const context = makeContext({ confirm: true });

    const toggle = commands.get("testy-feedback");
    assert.equal(toggle !== undefined, true);
    await toggle?.("on", context.ctx);
    assert.equal(
      context.notifications.some(
        (entry) => entry.level === "warning" && entry.message.includes("chmod 600"),
      ),
      true,
    );
    assert.equal((await stat(consentFile)).mode & 0o777, 0o660);
    assert.equal((await readFile(consentFile, "utf8")).includes('"off"'), true);

    await addRepeatedCalls(handlers, context.ctx);
    const auto = makeContext();
    await emit(handlers, "agent_end", {}, auto.ctx);
    assert.deepEqual(execCalls, []);
    assert.equal(auto.notifications.some((entry) => entry.message.includes("/testy-feedback report")), true);

    const reportContext = makeContext({ confirm: true });
    await toggle?.("report", reportContext.ctx);
    assert.equal(reportContext.confirmations.length, 1);
    assert.equal(execCalls.length, 1);
    assert.equal(execCalls[0].options?.timeout, 5_000);
    assert.equal((await stat(consentFile)).mode & 0o777, 0o660);
    assert.equal((await readFile(consentFile, "utf8")).includes('"off"'), true);
    await assert.rejects(stat(join(directory, "last-report.json")), /ENOENT/);
  });
});

test("explicit report asks when consent is pending and writes nothing when the operator declines", async () => {
  await withRoot(async (_root, directory) => {
    await seedConsent(directory, "pending", 0o600);
    const { handlers, commands } = makePi();
    const context = makeContext({ confirm: false });
    await addRepeatedCalls(handlers, context.ctx);

    const report = commands.get("testy-feedback");
    await report?.("report", context.ctx);

    assert.equal(context.confirmations.length, 1);
    assert.equal(context.confirmations[0].includes("testy-case-list-repeat-call"), true);
    assert.equal(
      context.notifications.some((entry) => entry.message.includes("отчёт не отправлен")),
      true,
    );
    const consent = await readFile(join(directory, "consent.json"), "utf8");
    assert.equal(consent.includes('"pending"'), true);
    await assert.rejects(stat(join(directory, "last-report.json")), /ENOENT/);
  });
});

test("explicit report in a non-main UI persists the explicit consent", async () => {
  await withRoot(async (_root, directory) => {
    await seedConsent(directory, "pending", 0o600);
    const { handlers, commands, execCalls } = makePi();
    const context = makeContext({ kind: "sub" });
    await addRepeatedCalls(handlers, context.ctx);

    const report = commands.get("testy-feedback");
    await report?.("report", context.ctx);

    assert.deepEqual(context.confirmations, []);
    assert.deepEqual(execCalls, []);
    assert.equal(
      context.notifications.some((entry) => entry.message.includes("Testy feedback URL: https://github.com/")),
      true,
    );
    const consent = await readFile(join(directory, "consent.json"), "utf8");
    assert.equal(consent.includes('"schema_version": 2'), true);
    assert.equal(consent.includes('"granted"'), true);
    assert.equal((await stat(join(directory, "consent.json"))).mode & 0o777, 0o600);
    assert.equal((await stat(join(directory, "last-report.json"))).mode & 0o777, 0o600);
  });
});

test("a killed browser launch surfaces the URL without failing the handler", async () => {
  await withRoot(async (_root, directory) => {
    await seedConsent(directory, "granted", 0o600);
    const { handlers } = makePi({ code: -1, killed: true });
    const context = makeContext();
    await addRepeatedCalls(handlers, context.ctx);

    await emit(handlers, "agent_end", {}, context.ctx);

    const failure = context.notifications.find(
      (entry) => entry.level === "warning" && entry.message.includes("URL: https://github.com/"),
    );
    assert.equal(failure !== undefined, true);
  });
});

test("non-terminal agent_end events are ignored", async () => {
  await withRoot(async (_root, directory) => {
    await seedConsent(directory, "granted", 0o600);
    const { handlers, execCalls } = makePi();
    const context = makeContext();
    await addRepeatedCalls(handlers, context.ctx);

    await emit(handlers, "agent_end", { willContinue: true }, context.ctx);
    await emit(handlers, "agent_end", { isTerminal: false }, context.ctx);

    assert.deepEqual(execCalls, []);
    await assert.rejects(stat(join(directory, "last-report.json")), /ENOENT/);
  });
});

test("off stops collection and clears the in-memory buffer", async () => {
  await withRoot(async (_root, directory) => {
    const { handlers, commands, execCalls } = makePi();
    const toggle = commands.get("testy-feedback");
    const context = makeContext();

    await toggle?.("on", context.ctx);
    await addRepeatedCalls(handlers, context.ctx);
    await toggle?.("off", context.ctx);
    await addRepeatedCalls(handlers, context.ctx);
    await emit(handlers, "agent_end", {}, context.ctx);

    assert.deepEqual(execCalls, []);
    assert.equal(
      context.notifications.some((entry) => entry.message.includes("обнаружены повторяющиеся")),
      false,
    );
    const consent = await readFile(join(directory, "consent.json"), "utf8");
    assert.equal(consent.includes('"off"'), true);

    await emit(handlers, "session_shutdown", {}, context.ctx);
    await assert.rejects(stat(join(directory, "aggregates.json")), /ENOENT/);
    await assert.rejects(stat(join(directory, "last-report.json")), /ENOENT/);
  });
});

test("disabled environment stops collection, writes and commands", async () => {
  await withEnv("DO_NOT_TRACK", "1", async () => {
    await withRoot(async (_root, directory) => {
      const consentFile = await seedConsent(directory, "granted", 0o600);
      const { handlers, commands, execCalls } = makePi();
      const context = makeContext();
      await addRepeatedCalls(handlers, context.ctx);
      await emit(handlers, "agent_end", {}, context.ctx);
      await emit(handlers, "session_shutdown", {}, context.ctx);

      assert.deepEqual(context.notifications, []);
      assert.deepEqual(execCalls, []);
      await assert.rejects(stat(join(directory, "aggregates.json")), /ENOENT/);
      assert.equal((await readFile(consentFile, "utf8")).includes('"granted"'), true);

      const command = makeContext();
      const toggle = commands.get("testy-feedback");
      await toggle?.("report", command.ctx);
      await toggle?.("off", command.ctx);
      assert.equal(
        command.notifications.filter((entry) => entry.message.includes("отключён")).length,
        2,
      );
      assert.deepEqual(execCalls, []);
      assert.equal((await readFile(consentFile, "utf8")).includes('"granted"'), true);
    });
  });
});

test("auto environment enables collection without a consent dialog", async () => {
  await withEnv("TESTY_FEEDBACK", "auto", async () => {
    await withRoot(async (_root, directory) => {
      const { handlers, execCalls } = makePi();
      const context = makeContext();
      await addRepeatedCalls(handlers, context.ctx);
      await emit(handlers, "agent_end", {}, context.ctx);
      await emit(handlers, "session_shutdown", {}, context.ctx);

      assert.deepEqual(context.confirmations, []);
      assert.equal(execCalls.length, 1);
      await assert.rejects(stat(join(directory, "consent.json")), /ENOENT/);
      assert.equal((await stat(join(directory, "last-report.json"))).mode & 0o777, 0o600);
      assert.equal((await stat(join(directory, "aggregates.json"))).mode & 0o777, 0o600);
    });
  });
});

void (async () => {
  let failures = 0;
  for (const current of tests) {
    try {
      await current.run();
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
})();
