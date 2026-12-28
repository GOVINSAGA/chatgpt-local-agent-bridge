// node run.cjs                     run every scenario, side by side
// node run.cjs --project <folder>  build the small sample project in <folder> and keep it
const assert = require("assert/strict");
const fs = require("fs"), path = require("path");
const { open, block, sleep, PYTHON, execFileSync } = require("./harness.cjs");
const { source, testSource } = require("./sample_project.cjs");

const cutOff = (name) => `${block("write_file", { path: `${name}-1.txt` }, "x")}\n@@BRIDGE\ntool: write_file\npath: ${name}-2.txt\n---\nstatic =`;

const scenarios = {
  async "undo takes two clicks and restores the files"(chat) {
    fs.writeFileSync(chat.file("a.txt"), "original\n");
    await chat.load();
    await chat.click("undo");
    await chat.until("empty history", async () => (await chat.text("log")).includes("Nothing to undo"));
    const report = await chat.answer([block("write_file", { path: "a.txt" }, "changed"),
      block("write_file", { path: "sub/new.txt" }, "new"), block("run_python", {}, "print(6 * 7)")].join("\n"));
    assert.match(report, /^\[BRIDGE RESULTS\] 3 action/);
    assert.match(report, /42/);
    await chat.until("the job to end", async () => (await chat.text("st")) === "watching");
    await chat.click("undo");
    await chat.until("the confirmation", async () => (await chat.text("undo")).startsWith("Click again"));
    assert.equal(chat.read("a.txt"), "changed\n");
    assert.match(await chat.text("log"), /also ran commands/);
    await chat.click("undo");
    await chat.until("the undo", async () => (await chat.text("log")).includes("Undone"));
    assert.equal(chat.read("a.txt"), "original\n");
    assert.equal(chat.exists("sub"), false);
    assert.match(await chat.answer(block("list_dir")), /user pressed Undo/);
  },

  async "manual mode waits for approve and reject"(chat) {
    await chat.load();
    await chat.reply(block("write_file", { path: "no.txt" }, "x") + "\n" + block("write_file", { path: "yes.txt" }, "x"));
    for (const [n, button] of [[1, "apNo"], [2, "apYes"]]) {
      await chat.until(`approval ${n}`, async () => (await chat.text("apTitle")).includes(`#${n} of 2`));
      assert.equal(chat.exists("yes.txt"), false);
      await chat.click(button);
    }
    const report = await chat.until("the report", async () => (await chat.sent())[0]);
    assert.match(report, /REJECTED/);
    assert.deepEqual([chat.exists("no.txt"), chat.exists("yes.txt")], [false, true]);
  },

  async "old and unfinished replies never run"(chat) {
    await chat.load(block("write_file", { path: "old.txt" }, "x"));
    await chat.reply(cutOff("slow"), { finished: false });
    await sleep(10000); // longer than the 8 s after which a finished reply counts as cut off
    assert.deepEqual(await chat.sent(), []);
    await chat.finish();
    const request = await chat.until("the request for parts", async () => (await chat.sent())[0]);
    assert.match(request, /append_file/);
    assert.deepEqual(fs.readdirSync(chat.ws), []);
  },

  async "cut-off replies are asked for again, twice at most"(chat) {
    await chat.load();
    for (const n of [1, 2]) assert.match(await chat.answer(cutOff(`c${n}`)), /in parts/);
    await chat.reply(cutOff("c3"));
    await chat.until("the panel to give up", async () => (await chat.text("st")) === "reply was cut off");
    assert.equal((await chat.sent()).length, 2);
    assert.deepEqual(fs.readdirSync(chat.ws), []);
    assert.match(await chat.answer(block("mkdir", { path: "ok" })), /BRIDGE RESULTS/);
  },

  // The scripted LLM behaves like the real one did: it sends one huge file, is cut off, then follows
  // the bridge's request and sends the file in parts, tests it and fixes a bug.
  async "a long file is rebuilt in parts, tested and fixed"(chat) {
    await chat.load();
    const lines = source.trimEnd().split("\n"), parts = [];
    for (let i = 0; i < lines.length; i += 60) parts.push(lines.slice(i, i + 60).join("\n"));
    assert.ok(parts.length >= 3, "the sample must be long enough to need parts");

    const whole = block("write_file", { path: "habits.py" }, lines.join("\n"));
    assert.match(await chat.answer(whole.slice(0, whole.length / 2)), /at most 150 lines/);
    assert.equal(chat.exists("habits.py"), false);
    for (const [i, part] of parts.entries())
      assert.match(await chat.answer(block(i ? "append_file" : "write_file", { path: "habits.py" }, part)), /-> OK/);
    assert.equal(chat.read("habits.py"), lines.join("\n") + "\n");

    const test = block("run", {}, "python -m unittest -v test_habits");
    const failed = await chat.answer(block("write_file", { path: "test_habits.py" }, testSource) + "\n" + test, 60000);
    assert.match(failed, /FAILED/); // the sample ships with one deliberate bug
    const fix = "<<<<<<< FIND\n    while day in days:\n        count += 2\n=======\n    while day in days:\n        count += 1\n>>>>>>> REPLACE";
    const passed = await chat.answer(block("replace_in_file", { path: "habits.py" }, fix) + "\n" + test, 60000);
    assert.match(passed, /Ran 5 tests[\s\S]*OK/);
    await chat.reply("TASK COMPLETE - habits.py works.");
    assert.match(execFileSync(PYTHON, ["habits.py", "--file", "demo.json", "add", "Read"], { cwd: chat.ws, encoding: "utf8" }), /Added/);
  },
};
const manual = "manual mode waits for approve and reject";
const sample = "a long file is rebuilt in parts, tested and fixed";

async function run(name, options) {
  const started = Date.now();
  let chat;
  try {
    chat = await open({ mode: name === manual ? "manual" : "auto", ...options });
    await scenarios[name](chat);
    console.log(`PASS  ${name} (${((Date.now() - started) / 1000).toFixed(0)} s)`);
    return true;
  } catch (e) {
    console.log(`FAIL  ${name}\n${e.stack}`);
    return false;
  } finally {
    if (chat) await chat.close();
  }
}

(async () => {
  const at = process.argv.indexOf("--project");
  let results;
  if (at > 0) {
    if (!process.argv[at + 1]) throw new Error("--project needs a folder");
    const workspace = path.resolve(process.argv[at + 1]);
    if (fs.existsSync(workspace) && fs.readdirSync(workspace).length) throw new Error(`folder is not empty: ${workspace}`);
    results = [await run(sample, { workspace })];
  } else {
    results = await Promise.all(Object.keys(scenarios).map((name) => run(name)));
  }
  process.exit(results.every(Boolean) ? 0 : 1);
})().catch((e) => { console.error(e.message); process.exit(1); });
