// Run from the project root with Playwright available. Every request is answered here; nothing reaches a real Job Radar.
const { chromium } = require("playwright"), assert = require("node:assert/strict");
(async () => {
  const browser = await chromium.launch();
  try {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 900 } }), errors = [], asked = []; let view = null;
      page.setDefaultTimeout(5000); page.on("pageerror", (e) => errors.push(e.message));
      await page.route("**/*", (route) => {
        const url = new URL(route.request().url()), path = url.pathname;
        if (path === "/") return route.fulfill({ path: "web/index.html" });
        if (/^\/static\/[\w.-]+$/.test(path)) return route.fulfill({ path: "web/" + path.split("/").at(-1) });
        if (path === "/api/view") { view = route.request().postDataJSON(); return route.fulfill({ json: { ok: true } }); }
        if (path === "/api/me") return route.fulfill({ json: { id: 1, owner: true, cloud: false, view } });
        if (path === "/api/jobs") asked.push([url.searchParams.get("posted_hours"), url.searchParams.get("posted_days")].join());
        return route.fulfill({ json: path === "/api/jobs" ? { jobs: [], counts: {} } : path === "/api/status" ? { last_run: {}, reminders_due: [], counts: {} } : { ok: true } });
      });
      const last = async (want) => { for (let i = 0; i < 40 && asked.at(-1) !== want; i++) await page.waitForTimeout(50); assert.equal(asked.at(-1), want); };
      await page.goto("https://fixture.test/#jobs"); await page.locator("#fPosted").waitFor(); await last(",0");
      await page.locator("#fPosted").selectOption("2"); await last(",2"); assert.equal(await page.locator("#fOwnN").count(), 0);
      await page.locator("#fPosted").selectOption("own"); await last("12,"); await page.locator("#fOwnN").waitFor();
      await page.locator("#fOwnN").fill(""); await page.keyboard.type("3"); await last("3,"); // a pause in the middle of typing
      await page.waitForTimeout(100); await page.keyboard.type("6"); await last("36,");
      await page.locator("#fOwnUnit").selectOption("d"); await last("864,");
      const n = asked.length;
      await page.locator("#fOwnN").fill("0"); await page.waitForTimeout(700);
      assert.equal(asked.length, n); assert.equal(await page.locator("#fOwnN").getAttribute("aria-invalid"), "true");
      await page.locator("#fOwnN").fill("5"); await last("120,");
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/radar-${width}.png` });
      await page.reload(); await page.locator("#fOwnN").waitFor(); await last("120,"); assert.equal(await page.locator("#fOwnN").inputValue(), "5");
      // Another browser on the same account opens with the same filters and theme, and a change there comes back here.
      await page.evaluate(() => document.querySelector("#themeBtn").click()); // in the closed menu on a phone
      const theme = await page.evaluate(() => document.documentElement.dataset.theme);
      for (let i = 0; i < 40 && view?.theme !== theme; i++) await page.waitForTimeout(50);
      assert.deepEqual([view.posted, view.onlyNew, view.theme], ["5d", false, theme]);
      await page.evaluate(() => localStorage.clear()); await page.reload(); await page.locator("#fOwnN").waitFor(); await last("120,");
      assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), theme);
      view = { ...view, posted: "7", sort: "newest" };
      await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange"))); await last(",7");
      assert.equal(await page.locator("#fSort").inputValue(), "newest");
      await page.locator("[data-set=clear]").first().click(); await last(",0");
      assert.deepEqual(errors, []); await page.close();
    }
    console.log("posted filter passed");
  } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exitCode = 1; });
