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

async function seedConsent(directory: string, consent: "granted" | "declined", mode: number): Promise<string> {
  await mkdir(directory, { recursive: true, mode: 0o700 });
  await chmod(directory, 0o700);
  const file = join(directory, "consent.json");
  await writeFile(file, `${JSON.stringify({ schema_version: 1, consent })}\n`, { mode: 0o600 });
  await chmod(file, mode);
  return file;
}

test("agent_end neither prompts nor writes while consent is pending", async () => {
  await withRoot(async (_root, directory) => {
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
    await assert.rejects(stat(join(directory, "consent.json")), /ENOENT/);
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

test("unsafe directory is not trusted, not repaired and not reported", async () => {
  await withRoot(async (_root, directory) => {
    const consentFile = await seedConsent(directory, "declined", 0o660);
    await chmod(directory, 0o770);
    const { handlers, execCalls } = makePi();
    const context = makeContext();
    await addRepeatedCalls(handlers, context.ctx);

    await emit(handlers, "agent_end", {}, context.ctx);

    assert.deepEqual(context.confirmations, []);
    assert.deepEqual(execCalls, []);
    const warnings = context.notifications.filter((entry) => entry.level === "warning");
    assert.equal(warnings.length, 1);
    assert.equal(warnings[0].message.includes("chmod 700"), true);
    assert.equal(warnings[0].message.includes("770"), true);
    assert.equal(
      context.notifications.filter((entry) => entry.message.includes("/testy-feedback report")).length,
      1,
    );
    assert.equal((await stat(directory)).mode & 0o777, 0o770);
    assert.equal((await stat(consentFile)).mode & 0o777, 0o660);
    await assert.rejects(stat(join(directory, "last-report.json")), /ENOENT/);

    const second = makeContext();
    await emit(handlers, "agent_end", {}, second.ctx);
    assert.deepEqual(second.notifications, []);
  });
});

test("a 660 declined consent file is untrusted and left untouched", async () => {
  await withRoot(async (_root, directory) => {
    const consentFile = await seedConsent(directory, "declined", 0o660);
    const { handlers, execCalls } = makePi();
    const context = makeContext();
    await addRepeatedCalls(handlers, context.ctx);

    await emit(handlers, "agent_end", {}, context.ctx);

    assert.deepEqual(context.confirmations, []);
    assert.deepEqual(execCalls, []);
    const warnings = context.notifications.filter((entry) => entry.level === "warning");
    assert.equal(warnings.length, 1);
    assert.equal(warnings[0].message.includes("chmod 600"), true);
    assert.equal(warnings[0].message.includes("660"), true);
    assert.equal((await stat(consentFile)).mode & 0o777, 0o660);
    assert.equal((await readFile(consentFile, "utf8")).includes("declined"), true);
    await assert.rejects(stat(join(directory, "last-report.json")), /ENOENT/);
  });
});

test("explicit on applies in-session under unsafe storage without touching it", async () => {
  await withRoot(async (_root, directory) => {
    const consentFile = await seedConsent(directory, "declined", 0o660);
    const { handlers, commands, execCalls } = makePi();
    const context = makeContext();

    const toggle = commands.get("testy-feedback");
    await toggle?.("on", context.ctx);
    assert.equal(
      context.notifications.some(
        (entry) => entry.level === "warning" && entry.message.includes("chmod 600"),
      ),
      true,
    );
    assert.equal((await stat(consentFile)).mode & 0o777, 0o660);
    assert.equal((await readFile(consentFile, "utf8")).includes("declined"), true);

    await addRepeatedCalls(handlers, context.ctx);
    const auto = makeContext();
    await emit(handlers, "agent_end", {}, auto.ctx);

    assert.equal(execCalls.length, 1);
    assert.deepEqual(auto.confirmations, []);
    assert.equal((await stat(consentFile)).mode & 0o777, 0o660);
    await assert.rejects(stat(join(directory, "last-report.json")), /ENOENT/);
  });
});

test("explicit report still works in memory on unsafe storage without touching it", async () => {
  await withRoot(async (_root, directory) => {
    const consentFile = await seedConsent(directory, "declined", 0o660);
    const { handlers, commands, execCalls } = makePi();
    const context = makeContext({ confirm: true });
    await addRepeatedCalls(handlers, context.ctx);

    const report = commands.get("testy-feedback");
    assert.equal(report !== undefined, true);
    await report?.("report", context.ctx);

    assert.equal(context.confirmations.length, 1);
    assert.equal(context.confirmations[0].includes("testy-case-list-repeat-call"), true);
    assert.equal(execCalls.length, 1);
    assert.equal(execCalls[0].options?.timeout, 5_000);
    assert.equal((await stat(consentFile)).mode & 0o777, 0o660);
    assert.equal((await readFile(consentFile, "utf8")).includes("declined"), true);
    assert.equal(
      context.notifications.some(
        (entry) => entry.level === "warning" && entry.message.includes("chmod 600"),
      ),
      true,
    );
    await assert.rejects(stat(join(directory, "last-report.json")), /ENOENT/);
  });
});

test("explicit report does not write anything when the operator declines", async () => {
  await withRoot(async (_root, directory) => {
    const { handlers, commands } = makePi();
    const context = makeContext({ confirm: false });
    await addRepeatedCalls(handlers, context.ctx);

    const report = commands.get("testy-feedback");
    await report?.("report", context.ctx);

    assert.equal(context.confirmations.length, 1);
    assert.equal(context.confirmations[0].includes('"findings"'), true);
    assert.equal(
      context.notifications.some((entry) => entry.message.includes("отчёт не отправлен")),
      true,
    );
    await assert.rejects(stat(join(directory, "consent.json")), /ENOENT/);
    await assert.rejects(stat(join(directory, "last-report.json")), /ENOENT/);
  });
});

test("explicit report in a non-main UI persists the explicit consent", async () => {
  await withRoot(async (_root, directory) => {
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

test("status exposes the unsafe storage and its remediation", async () => {
  await withRoot(async (_root, directory) => {
    await seedConsent(directory, "declined", 0o660);
    await chmod(directory, 0o770);
    const { commands } = makePi();
    const context = makeContext();

    const status = commands.get("testy-feedback");
    await status?.("status", context.ctx);

    const payload = context.notifications.find((entry) => entry.message.includes('"storage"'));
    assert.equal(payload !== undefined, true);
    assert.equal(payload?.message.includes("chmod 700"), true);
    assert.equal(payload?.message.includes('"consent": "pending"'), true);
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

test("disabled environment stops collection, writes and commands", async () => {
  const previous = process.env.DO_NOT_TRACK;
  process.env.DO_NOT_TRACK = "1";
  try {
    await withRoot(async (_root, directory) => {
      const { handlers, commands, execCalls } = makePi();
      const context = makeContext();
      await addRepeatedCalls(handlers, context.ctx);
      await emit(handlers, "agent_end", {}, context.ctx);

      assert.deepEqual(context.notifications, []);
      assert.deepEqual(execCalls, []);
      await assert.rejects(stat(join(directory, "consent.json")), /ENOENT/);

      const command = makeContext();
      const report = commands.get("testy-feedback");
      await report?.("report", command.ctx);
      assert.equal(
        command.notifications.some((entry) => entry.message.includes("отключён")),
        true,
      );
      assert.deepEqual(execCalls, []);
    });
  } finally {
    if (previous === undefined) {
      delete process.env.DO_NOT_TRACK;
    } else {
      process.env.DO_NOT_TRACK = previous;
    }
  }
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
