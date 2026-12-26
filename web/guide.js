// The guide's search box and tap-to-enlarge pictures. Shared with the browser extension (form-filler/guide.js is a copy).
const all = (q, el = document) => [...el.querySelectorAll(q)], box = document.getElementById("find"), hits = document.getElementById("hits");
const plain = (s) => s.toLowerCase().normalize("NFKD").replace(/[^a-z0-9@.+ ]+/g, " ");
const SKIP = new Set("a an and are can do does for from how i if in is it my of on or the to what when where which who why with".split(" "));
const parts = all(".g-body section").map((el) => ({ el, text: plain(el.innerText + " " + (el.dataset.words || "")), items: all("details", el).map((d) => ({ d, text: plain(d.textContent) })) }));

function search() {
  const words = plain(box.value).split(" ").filter((w) => w && !SKIP.has(w)), has = (t) => words.every((w) => t.includes(w));
  let n = 0;
  for (const p of parts) {
    const some = p.items.filter((i) => has(i.text)), on = p.items.length ? !words.length || some.length > 0 : has(p.text);
    p.el.hidden = !on;
    n += on;
    for (const i of p.items) { i.d.hidden = words.length > 0 && !some.includes(i); i.d.open = words.length > 0 && some.length < 4 && some.includes(i); }
    const link = document.querySelector(`.g-toc a[href="#${p.el.id}"]`);
    if (link) link.hidden = !on;
  }
  for (const g of all(".g-toc div")) g.hidden = !all("a", g).some((a) => !a.hidden);
  hits.textContent = !words.length ? "" : n ? `${n} ${n === 1 ? "part" : "parts"} of the guide` : "Nothing found. Try one word, such as “password” or “resume”.";
}
box.addEventListener("input", search);
box.addEventListener("keydown", (e) => { if (e.key === "Escape") { box.value = ""; search(); } });
// A link inside the guide must work even when the search has hidden where it leads.
document.addEventListener("click", (e) => { if (e.target.closest?.('a[href^="#"]') && box.value) { box.value = ""; search(); } });
document.addEventListener("keydown", (e) => { if (e.key === "/" && !/INPUT|TEXTAREA/.test(document.activeElement.tagName)) { e.preventDefault(); box.focus(); } });

const big = document.getElementById("big");
for (const pic of all(".pic")) {
  const b = document.createElement("button");
  b.type = "button"; b.className = "zoom"; b.title = "Make the picture bigger"; b.setAttribute("aria-label", "Make the picture bigger: " + pic.querySelector("img").alt);
  pic.replaceWith(b); b.append(pic);
  b.onclick = () => { const copy = pic.cloneNode(true), img = copy.querySelector("img"); img.loading = "eager"; img.style.width = img.getAttribute("width") + "px"; big.querySelector("div").replaceChildren(copy); big.showModal(); big.scrollTo(0, 0); };
}
big.querySelector("button").onclick = () => big.close();
