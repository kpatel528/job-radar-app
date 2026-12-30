// Run from the project root with Playwright available. All network traffic is intercepted.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
(async () => {
  const browser = await chromium.launch();
  try {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({ viewport: { width, height: width > 400 ? 1000 : 844 }, hasTouch: width === 390, colorScheme: "dark" });
      const errors = [], sent = [];
      page.on("pageerror", e => errors.push(e.message));
      const people = ["Northstar Labs", "Maple Works", "Orbit Software"].map((company, id) => ({
        id: id + 1, name: ["Jordan Lee", "Morgan Wells", "Sam Park"][id], company, mode: "near", status: "new", kind: "person",
        role: ["Engineering Manager", "Data Lead", "Senior Engineer"][id], email: id === 2 ? "" : "team" + id + "@example.test",
        message: { subject: "A question about your scheduling tools", email: "Hi Jordan,\n\nI saw that Northstar Labs builds scheduling tools for community clinics. How does your team handle a last-minute cancellation when several people are waiting for an appointment?\n\nI built a class scheduling tool that checks for conflicts before it saves a change. I’d love to learn how your team approaches this at a larger scale.\n\nWould you be open to a short conversation next week?\n\nThanks,\nAlex", note: "" }
      }));
      await page.route("**/*", route => {
        const path = new URL(route.request().url()).pathname;
        if (path === "/") return route.fulfill({path:"web/index.html"});
        if (/^\/static\/[\w.-]+$/.test(path)) return route.fulfill({path: "web/" + path.split("/").at(-1)});
        if (path.endsWith("/send")) sent.push(route.request().postDataJSON());
        const json = path === "/api/network" ? {people, gmail:"alex@example.test", address:"Example campus", sends_left:10, limit:10, left_today:8, events:[], companies:{}} :
          path === "/api/status" ? {last_run:{}, reminders_due:[], counts:{}} : {ok:true,sure:true};
        return route.fulfill({json});
      });
      await page.goto("https://fixture.test/#network");
      page.setDefaultTimeout(4000);
      await page.locator(".mail-editor").waitFor().catch(async e => {console.log(errors,(await page.locator("main").innerText()).slice(0,180));throw e;});
      assert.equal(await page.locator(".mail-editor").count(),1);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      await page.waitForTimeout(300);
      if (process.env.SHOTS) await page.screenshot({path: process.env.SHOTS + "/Network-" + width + ".png",fullPage:false});
      const edit = page.getByRole("button",{name:"Edit",exact:true});
      if (width === 390) await edit.tap(); else {await edit.focus(); await page.keyboard.press("Enter");}
      await page.locator("[data-f=subject]").fill("Edited subject");
      await page.getByText("Save draft",{exact:true}).click();
      await page.getByText("Review & send",{exact:true}).click();
      await page.locator("#nsYes").waitFor();
      assert.equal(sent.length,0);
      await page.locator("#nsYes").click();
      await page.waitForTimeout(100);
      assert.equal(sent.length,1);
      assert.equal(sent[0].subject,"Edited subject");
      assert.equal(sent[0].recipient,people[0].email);
      assert.deepEqual(errors,[]);
      console.log(width,"passed");
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
