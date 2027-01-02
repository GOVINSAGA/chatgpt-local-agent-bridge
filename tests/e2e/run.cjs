// node run.cjs                     run every scenario, side by side
// node run.cjs --only <text>       run the scenarios whose name contains <text>
// node run.cjs --project <folder>  build the small sample project in <folder> and keep it
const assert = require("assert/strict");
const fs = require("fs"), os = require("os"), path = require("path");
const { open, block, sleep, PYTHON, execFileSync } = require("./harness.cjs");
const { source, testSource } = require("./sample_project.cjs");

const cutOff = (name) => `${block("write_file", { path: `${name}-1.txt` }, "x")}\n@@BRIDGE\ntool: write_file\npath: ${name}-2.txt\n---\nstatic =`;

// notes that it ran, works for a while, then prints that it finished
const slowStep = (name, seconds = 6) => block("run_python", {}, ["import time", `with open("${name}.txt", "a") as f:`,
  '    f.write("ran")', `time.sleep(${seconds})`, `print("finished ${name}")`].join("\n"));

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

  async "Gemini: results are typed once and sent"(chat) {
    await chat.load();
    await chat.reply(block("write_file", { path: "slow.txt" }, "x"), { finished: false });
    await sleep(5000); // complete block, but Gemini is still writing
    assert.equal(chat.exists("slow.txt"), false);
    await chat.finish();
    const report = await chat.until("the results to be sent", async () => (await chat.sent())[0]);
    assert.equal(report.match(/\[BRIDGE RESULTS\]/g).length, 1);
    assert.match(await chat.answer(block("write_file", { path: "b.txt" }, "x")), /b\.txt/);
    assert.equal((await chat.sent()).length, 2);
  },

  async "opening an old chat never runs its last reply"(chat) {
    await chat.load();
    await chat.page.evaluate((text) => { // from the empty start page, like a click in the chat list
      history.pushState({}, "", "/c/old");
      setTimeout(() => { addReply("READY", true); addReply(text, true); }, 1500);
    }, block("write_file", { path: "old.txt" }, "x"));
    await sleep(9000);
    assert.equal(chat.exists("old.txt"), false);
    assert.match(await chat.answer(block("write_file", { path: "new.txt" }, "x")), /new\.txt/);
  },

  async "a refreshed chat that loads slowly never runs its last reply"(chat) {
    await chat.load(null, "https://chatgpt.com/c/0123456789abcdef"); // the page is there, its messages are not yet
    await chat.reply(block("write_file", { path: "old.txt" }, "x"));
    await sleep(8000);
    assert.equal(chat.exists("old.txt"), false);
    assert.match(await chat.answer(block("write_file", { path: "new.txt" }, "x")), /new\.txt/);
  },

  async "the first reply of a new chat runs"(chat) {
    await chat.load();
    await chat.page.evaluate(() => history.pushState({}, "", "/c/new")); // the site gives the new chat its address
    await sleep(1500);
    assert.match(await chat.answer(block("write_file", { path: "new.txt" }, "x")), /new\.txt/);
  },

  async "an updated content.js reaches open and refreshed pages"(chat) {
    await chat.load();
    await sleep(6000); // the extension notes the current files on its first check
    const script = `${chat.ext}/content.js`;
    fs.writeFileSync(script, fs.readFileSync(script, "utf8").replace("<b>LLM Bridge", "<b>UPDATED"));
    const updated = async () => (await chat.text("hdr")).includes("UPDATED");
    await chat.until("the update in the open page", updated);
    await chat.page.reload();
    await chat.until("the update after a refresh", updated);
    assert.equal(await chat.page.evaluate(() => document.querySelectorAll("[data-llm-bridge-panel]").length), 1);
    await sleep(4000);
    assert.match(await chat.answer(block("mkdir", { path: "once" })), /1 action/);
    assert.equal((await chat.sent()).length, 1);
  },

  async "DeepSeek: a chat that goes silent is asked to continue"(chat) {
    await chat.load();
    const count = async () => (await chat.sent()).length;
    const think = (text, finished) => chat.page.evaluate((t, f) => window.addThinking(t, f), text, finished);
    await chat.answer(block("mkdir", { path: "a" }));
    await think("still thinking", false);
    await sleep(8000);
    assert.equal(await count(), 1, "a slow reply must not be interrupted");
    await chat.finish(); // the outage: thinking stopped, no answer
    assert.match((await chat.until("the first request", async () => (await chat.sent())[1])), /continue/i);
    // still down: no reply at all. A message the user is typing must not be replaced.
    await chat.page.evaluate(() => { document.querySelector("textarea").value = "my own text"; });
    await sleep(8000);
    assert.equal(await count(), 2);
    assert.equal(await chat.page.evaluate(() => document.querySelector("textarea").value), "my own text");
    await chat.page.evaluate(() => { document.querySelector("textarea").value = ""; });
    await chat.until("the second request", async () => (await count()) === 3);
    assert.match(await chat.answer(block("mkdir", { path: "b" })), /-> OK/); // back online: the loop goes on
    await chat.reply("All folders are there. TASK COMPLETE");
    await sleep(8000);
    assert.equal(await count(), 4, "a finished task must be left alone");
  },

  async "DeepSeek: a long outage ends with a clear message"(chat) {
    await chat.load();
    await chat.answer(block("mkdir", { path: "a" }));
    await chat.until("the panel to give up", async () => (await chat.text("log")).includes("Still no reply"), 45000);
    assert.equal((await chat.sent()).length, 3); // the results and two requests
  },

  async "DeepSeek: replies in the wrong format are sent back"(chat) {
    await chat.load();
    await chat.answer(block("mkdir", { path: "a" }));
    const wrong = await chat.answer('<||DSML||calls>\n<||DSML||invoke name="read_file">\n<||DSML||parameter name="path">index.html</||DSML||parameter>');
    assert.match(wrong, /tool-call format[\s\S]*@@BRIDGE/);
    assert.match(await chat.answer("Some primitives lack indices, the renderer handles"), /no @@BRIDGE block/); // stopped mid-sentence
  },

  async "a full chat goes on in a new one, three times at most"(chat) {
    const newChat = async () => { // window.old marks the pages this test has already seen
      const message = await chat.until("the message in the new chat", () =>
        chat.page.evaluate(() => !window.old && window.sent[0]).catch(() => ""), 30000);
      await chat.page.evaluate(() => { window.old = true; });
      return message;
    };
    await chat.load("READY", "https://chatgpt.com/c/0123456789abcdef");
    await chat.choose("one");
    await chat.answer(block("write_file", { path: "PROJECT_NOTES.md" }, "Goal: count to three"));
    await chat.page.evaluate(() => { window.old = true; fill(); });
    await chat.reply(block("run_python", {}, "print(6 * 7)"));
    const first = await newChat();
    for (const part of [/tool: <tool name>/, /Goal: count to three/, /LAST RESULTS[\s\S]*42/, /next step from the notes/]) assert.match(first, part);
    for (const n of [1, 2, 3]) {
      assert.equal(await chat.project(), "one");
      // the reply is complete before the site gives the chat its address
      await chat.page.evaluate((text) => addReply(text, true), block("append_file", { path: "count.txt" }, `step ${n}`));
      await chat.page.evaluate((n) => history.pushState({}, "", `/c/new-chat-number-${n}`), n);
      if (n < 3) {
        await chat.page.evaluate(() => fill());
        assert.match(await newChat(), new RegExp(`LAST RESULTS[\\s\\S]*count.txt`));
      } else assert.match(await chat.until("the results", async () => (await chat.sent())[1]), /-> OK/);
    }
    await sleep(4000);
    assert.equal(fs.readFileSync(path.join(chat.workspaces.one, "count.txt"), "utf8"), "step 1\nstep 2\nstep 3\n"); // each ran once
    await chat.page.evaluate(() => fill());
    await chat.reply(block("mkdir", { path: "last" }));
    await chat.until("the limit", async () => (await chat.text("log")).includes("Already moved 3 times"));
    await chat.click("handover");
    assert.match(await newChat(), /LAST RESULTS[\s\S]*path=last/);
  },

  async "manual mode: a full chat waits for the button"(chat) {
    await chat.load("READY", "https://chatgpt.com/c/0123456789abcdef");
    await chat.page.evaluate(() => fill());
    await chat.reply(block("list_dir"));
    await chat.until("the message", async () => (await chat.text("log")).includes("Mode is manual"));
    assert.equal(await chat.text("st"), "chat is full");
    await sleep(3000);
    assert.match(chat.page.url(), /0123456789abcdef$/);
    await chat.click("handover");
    assert.match(await chat.until("the new chat", async () => (await chat.sent())[0]), /no project notes[\s\S]*READY/);
  },

  async "opening a full chat changes nothing"(chat) {
    await chat.load(block("mkdir", { path: "old" }), "https://chatgpt.com/c/0123456789abcdef");
    await chat.page.evaluate(() => { fill(); document.querySelector("textarea").value = "[BRIDGE RESULTS] left over"; });
    await sleep(6000);
    assert.match(chat.page.url(), /0123456789abcdef$/);
    assert.deepEqual(fs.readdirSync(chat.ws), []);
    await chat.click("handover"); // the left-over results go along
    assert.match(await chat.until("the new chat", async () => (await chat.sent())[0]), /left over/);
  },

  async "the same failing step gets a hint, then a pause"(chat) {
    const bad = block("run_python", {}, "raise SystemExit('no such codec')");
    await chat.load();
    for (let n = 1; n <= 5; n++) assert.equal(/NOTE: this step has now failed/.test(await chat.answer(bad)), n === 3, `failure ${n}`);
    await chat.reply(bad);
    await chat.until("the pause", async () => /Paused. The same step failed 6 times.*no such codec/s.test(await chat.text("log")));
    assert.equal(await chat.checkbox("watch"), false);
    assert.equal((await chat.sent()).length, 5);
    await chat.click("watch"); // sends the held results and starts counting again
    await chat.until("the held results", async () => (await chat.sent())[5]);
    assert.match(await chat.answer(bad), /exit code: 1/);
    assert.equal(await chat.checkbox("watch"), true);
  },

  async "limits: failures in spite of changes, and a message from the user starts again"(chat) {
    const bad = block("run_python", {}, "raise SystemExit(1)");
    await chat.load();
    const hints = [];
    for (let n = 1; n <= 3; n++) hints.push(/NOTE: this step/.test(await chat.answer(block("write_file", { path: "a.txt" }, `try ${n}`) + "\n" + bad)));
    assert.deepEqual(hints, [false, true, false]);
    await chat.reply(block("write_file", { path: "a.txt" }, "try 4") + "\n" + bad);
    await chat.until("the pause", async () => (await chat.text("log")).includes("failed 4 times in spite of changes"));
    await chat.page.click('button[aria-label="Send"]'); // a real click, like the user's
    await chat.until("Watch to be on again", () => chat.checkbox("watch"));
    assert.match(await chat.answer(bad), /exit code: 1/);
  },

  async "limits: rounds are counted across chats"(chat) {
    await chat.load("READY", "https://chatgpt.com/c/0123456789abcdef");
    await chat.answer(block("mkdir", { path: "a1" }));
    await chat.answer(block("mkdir", { path: "a2" }));
    await chat.page.evaluate(() => { window.old = true; fill(); });
    await chat.reply(block("mkdir", { path: "a3" }));
    await chat.until("the new chat", () => chat.page.evaluate(() => !window.old && window.sent[0]).catch(() => ""), 30000);
    await chat.answer(block("mkdir", { path: "a4" }));
    await chat.reply(block("mkdir", { path: "a5" }));
    await chat.until("the pause", async () => (await chat.text("log")).includes("5 automatic rounds without a message"));
    await chat.reply(block("mkdir", { path: "a6" }));
    await sleep(5000);
    assert.equal(chat.exists("a6"), false);
  },

  async "results arrive when the page is refreshed during a step"(chat) {
    await chat.load("READY", "https://chatgpt.com/c/0123456789abcdef");
    await chat.reply(slowStep("refreshed"));
    await chat.until("the step to start", () => chat.exists("refreshed.txt"));
    await chat.page.reload();
    const report = await chat.until("the results", async () => (await chat.sent())[0], 30000);
    assert.match(report, /BRIDGE RESULTS[\s\S]*finished refreshed/);
    await sleep(5000);
    assert.equal((await chat.sent()).length, 1);
    assert.equal(chat.read("refreshed.txt"), "ran");
    assert.match(await chat.answer(block("mkdir", { path: "next" })), /-> OK/);
  },

  async "results arrive when the panel is updated during a step"(chat) {
    await chat.load();
    await sleep(6000); // the extension notes the current files on its first check
    const other = await chat.openTab("chatgpt"); // a busy panel doesn't look for updates, another tab does
    await other.load();
    await chat.reply(slowStep("updated", 12));
    await chat.until("the step to start", () => chat.exists("updated.txt"));
    const script = `${chat.ext}/content.js`;
    fs.writeFileSync(script, fs.readFileSync(script, "utf8").replace("<b>LLM Bridge", "<b>UPDATED"));
    await chat.until("the new panel", async () => (await chat.text("hdr")).includes("UPDATED"));
    assert.deepEqual(await chat.sent(), [], "the update must arrive before the results");
    assert.match(await chat.until("the results", async () => (await chat.sent())[0], 30000), /finished updated/);
    await sleep(5000);
    assert.equal((await chat.sent()).length, 1);
    assert.equal(chat.read("updated.txt"), "ran");
  },

  async "a server restart during a step is reported to the LLM"(chat) {
    await chat.load();
    await chat.reply(slowStep("restarted", 10));
    await chat.until("the step to start", () => chat.exists("restarted.txt"));
    await chat.restartServer();
    const message = await chat.until("the message", async () => (await chat.sent())[0], 30000);
    assert.match(message, /restarted while your last step was running/);
    assert.match(await chat.answer(block("mkdir", { path: "next" })), /-> OK/);
  },

  async "a hidden tab works as fast as a visible one"(chat) {
    await chat.load("READY", "https://chatgpt.com/c/0123456789abcdef");
    await chat.hide();
    for (const n of [1, 2]) assert.match(await chat.answer(block("mkdir", { path: `hidden${n}` }), 12000), /-> OK/);
    await chat.page.evaluate(() => { window.old = true; fill(); });
    await chat.reply(block("mkdir", { path: "hidden3" }));
    await chat.until("the new chat", () => chat.page.evaluate(() => !window.old && window.sent[0]).catch(() => ""), 20000);
    assert.equal(await chat.page.evaluate(() => document.hidden), true);
    assert.match(await chat.answer(block("mkdir", { path: "hidden4" }), 12000), /-> OK/);
  },

  async "three chats work in three projects at once"(chat) {
    const names = ["one", "two", "three"];
    const chats = [chat, await chat.openTab("gemini"), await chat.openTab("deepseek")];
    await Promise.all(chats.map((c) => c.load()));
    for (const [i, c] of chats.entries()) await c.choose(names[i]); // each choice must leave the others alone
    const work = (n) => block("write_file", { path: `${n}.txt` }, n) + "\n" +
      block("run_python", {}, "import os, time\ntime.sleep(1)\nprint('in', os.path.basename(os.getcwd()))");
    const reports = await Promise.all(chats.map((c, i) => c.answer(work(names[i]), 40000)));
    for (const [i, report] of reports.entries()) assert.match(report, new RegExp(`project=${names[i]}\\n[\\s\\S]*in ${names[i]}\\n`));
    for (const n of names) assert.deepEqual(fs.readdirSync(chat.workspaces[n]).filter((f) => !f.startsWith(".")), [`${n}.txt`]);
    assert.deepEqual(fs.readdirSync(chat.ws), []);
    assert.deepEqual(await Promise.all(chats.map((c) => c.project())), names);
  },

  async "a chat keeps its project when it is refreshed or reopened"(chat) {
    const address = "https://chatgpt.com/c/0123456789abcdef";
    await chat.load("READY", address);
    await chat.choose("one");
    await chat.answer(block("mkdir", { path: "a" }));
    const other = await chat.openTab("chatgpt");
    await other.load(); // a new chat starts with the project chosen last
    assert.equal(await other.project(), "one");
    await other.choose("two");
    await chat.load(null, address);
    assert.equal(await chat.project(), "one");
    const reopened = await chat.openTab("chatgpt"); // the last choice was "two", this chat belongs to "one"
    await reopened.load(null, address);
    assert.equal(await reopened.project(), "one");
    await other.page.evaluate((a) => history.pushState({}, "", a), address); // the same tab moves to the old chat
    await other.until("the project of the old chat", async () => (await other.project()) === "one");
  },

  async "a chat whose project is gone does not write elsewhere"(chat) {
    await chat.load();
    await chat.choose("one");
    fs.rmSync(chat.workspaces.one, { recursive: true });
    await chat.reply(block("write_file", { path: "lost.txt" }, "x"));
    await chat.until("the error", async () => (await chat.text("log")).includes("project 'one' is not available"));
    await sleep(6000);
    assert.equal(await chat.project(), "one");
    assert.deepEqual(fs.readdirSync(chat.ws), []);
    await chat.choose("two");
    assert.match(await chat.answer(block("write_file", { path: "found.txt" }, "x")), /project=two/);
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
const constantsFor = (name) => name.startsWith("DeepSeek") ? { QUIET_S: [5, 5] }
  : name.startsWith("limits") ? { MAX_STEP_FAILURES: 4, MAX_ROUNDS: 5 }
  : name.includes("three times") ? { MAX_HANDOVERS: 3 } : {};
const sample = "a long file is rebuilt in parts, tested and fixed";

async function run(name, options) {
  const started = Date.now();
  let chat;
  try {
    chat = await open({ mode: name.startsWith("manual mode") ? "manual" : "auto", site: (/^(Gemini|DeepSeek):/.exec(name) || ["", "ChatGPT"])[1].toLowerCase(),
      projects: ["one", "two", "three"],
      constants: constantsFor(name), throttled: name.startsWith("a hidden tab"), ...options });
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
    const only = process.argv.indexOf("--only");
    const long = (name) => /hidden tab|goes silent|three times|rebuilt|long outage|cut-off/.test(name); // these take 40 s and more
    const names = Object.keys(scenarios).sort((a, b) => long(b) - long(a)) // first, so nothing waits for them at the end
      .filter((name) => only < 0 || name.includes(process.argv[only + 1]));
    if (!names.length) throw new Error("no scenario matches");
    results = [];
    const browsers = Math.min(6, Math.max(2, os.cpus().length - 2)); // side by side: the tests mostly wait
    await Promise.all(Array.from({ length: browsers }, async (_, i) => {
      await sleep(i * 1000); // starting them at the same moment overloads the PC
      while (names.length) results.push(await run(names.shift()));
    }));
  }
  process.exit(results.every(Boolean) ? 0 : 1);
})().catch((e) => { console.error(e.message); process.exit(1); });
