// Public counter view.
//
// Polls /api/sites on a short interval and re-renders the site cards.
// SSE would work too but plain polling keeps this client free of any
// backend coupling — if the dashboard restarts the public page just
// transparently picks up on the next poll.

(() => {
  "use strict";

  const grid = document.getElementById("publicSites");
  const empty = document.getElementById("publicEmpty");
  const tsEl = document.getElementById("publicTs");
  const connEl = document.getElementById("publicConn");
  const tpl = document.getElementById("publicSiteTpl");

  const POLL_MS = 3000;
  const cards = new Map();

  function setConn(label, klass) {
    connEl.textContent = label;
    connEl.className = "public-conn " + (klass || "");
  }

  function classifyRate(rate) {
    if (rate == null) return "";
    if (rate >= 1.0) return "over";
    if (rate >= 0.85) return "warn";
    return "";
  }

  function ensureCard(name) {
    let card = cards.get(name);
    if (card) return card;
    card = tpl.content.firstElementChild.cloneNode(true);
    card.dataset.site = name;
    grid.appendChild(card);
    cards.set(name, card);
    return card;
  }

  function renderSites(sites) {
    if (!sites || sites.length === 0) {
      empty.hidden = false;
      // Clear stale cards (e.g. last site was just deleted in admin).
      for (const card of cards.values()) card.remove();
      cards.clear();
      return;
    }
    empty.hidden = true;
    const seen = new Set();
    for (const s of sites) {
      seen.add(s.name);
      const card = ensureCard(s.name);
      card.querySelector(".public-card-name").textContent = s.label || s.name;
      card.querySelector(".public-card-cur").textContent =
        typeof s.occupancy === "number" ? s.occupancy : "—";
      const hasCap = (s.capacity || 0) > 0;
      card.querySelector(".public-card-sep").hidden = !hasCap;
      const capEl = card.querySelector(".public-card-cap");
      capEl.hidden = !hasCap;
      if (hasCap) capEl.textContent = s.capacity;

      const bar = card.querySelector(".public-card-bar");
      const fill = card.querySelector(".public-card-bar-fill");
      const rateEl = card.querySelector(".public-card-rate");
      bar.hidden = !hasCap;
      rateEl.hidden = !hasCap;
      if (hasCap && typeof s.rate === "number") {
        const pct = Math.max(0, Math.min(s.rate, 1.5)) * 100;
        fill.style.width = pct.toFixed(1) + "%";
        rateEl.textContent = (s.rate * 100).toFixed(0) + " %";
      }

      const klass = classifyRate(hasCap ? s.rate : null);
      card.classList.toggle("warn", klass === "warn");
      card.classList.toggle("over", klass === "over");
    }
    // Drop cards for sites that no longer exist.
    for (const [name, card] of cards) {
      if (!seen.has(name)) {
        card.remove();
        cards.delete(name);
      }
    }
  }

  async function poll() {
    try {
      const r = await fetch("/api/sites", { cache: "no-store" });
      if (!r.ok) throw new Error("HTTP " + r.status);
      const data = await r.json();
      renderSites(data.sites || []);
      setConn("connecté", "ok");
      tsEl.textContent = "MAJ " + new Date().toLocaleTimeString();
    } catch (e) {
      setConn("hors-ligne", "err");
    }
  }

  poll();
  setInterval(poll, POLL_MS);
})();
