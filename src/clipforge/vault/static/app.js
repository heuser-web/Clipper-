// ClipForge Vault: the shared clip library's web page. No build step, no dependencies.
// Everything the server sends (titles, captions, names, links) is shown as text, never as HTML,
// and links are only followed when they are http(s).
"use strict";

(() => {
  const $app = document.getElementById("app");
  const $toast = document.getElementById("toast");

  const PLATFORM = { tiktok: "TikTok", instagram: "Instagram", youtube: "YouTube", other: "Other" };
  const TABS = [
    ["ready", "Ready to post", "Ready"],
    ["review", "To review", "Review"],
    ["posted", "Posted", "Posted"],
    ["all", "All", "All"],
  ];
  const PAGE = 48;

  const state = {
    me: null,
    team: null,
    list: { view: "ready", member: "", q: "", sort: "new", items: [], total: 0, counts: {}, loading: false, error: null },
    newKey: null, // shown once, after signing in with an invite link
    invite: null, // the owner just made a key for someone: { name, key }
    scrollY: 0,
  };

  // ------------------------------------------------------------------ helpers

  const safeHref = (u) => {
    if (typeof u !== "string" || !u) return null;
    if ((u.startsWith("/") && !u.startsWith("//")) || u.startsWith("#")) return u;
    try {
      const p = new URL(u);
      return p.protocol === "https:" || p.protocol === "http:" ? p.href : null;
    } catch {
      return null;
    }
  };
  const safeSrc = (u) => (typeof u === "string" && u.startsWith("/") && !u.startsWith("//") ? u : null);

  /** Build an element. Strings become text nodes; nothing is parsed as HTML. */
  function h(tag, props, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v == null || v === false) continue;
      if (k === "class") el.className = v;
      else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
      else if (k === "href") {
        const safe = safeHref(v);
        if (safe) el.setAttribute("href", safe);
      } else if (k === "src" || k === "poster") {
        const safe = safeSrc(v);
        if (safe) el.setAttribute(k, safe);
      } else el.setAttribute(k, v === true ? "" : String(v));
    }
    for (const kid of kids.flat(Infinity)) {
      if (kid == null || kid === false) continue;
      el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
    return el;
  }

  const fmtViews = (v) =>
    v >= 1e6 ? `${(v / 1e6).toFixed(1)}M` : v >= 1e3 ? `${(v / 1e3).toFixed(v >= 1e4 ? 0 : 1)}k` : `${Math.round(v || 0)}`;
  const fmtUsd = (v) => `$${(v || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  const fmtDur = (s) => {
    const t = Math.round(s || 0);
    return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`;
  };
  const fmtBytes = (b) =>
    b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : b >= 1e6 ? `${Math.round(b / 1e6)} MB` : `${Math.max(1, Math.round((b || 0) / 1e3))} KB`;
  const fmtDate = (iso) => {
    if (!iso) return "";
    const d = new Date(iso);
    const sameYear = d.getFullYear() === new Date().getFullYear();
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: sameYear ? undefined : "numeric" });
  };
  const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
  const UNITS = [
    ["year", 31557600],
    ["month", 2629800],
    ["week", 604800],
    ["day", 86400],
    ["hour", 3600],
    ["minute", 60],
  ];
  function ago(iso) {
    if (!iso) return "";
    const s = (Date.parse(iso) - Date.now()) / 1000;
    for (const [unit, secs] of UNITS) if (Math.abs(s) >= secs) return rtf.format(Math.round(s / secs), unit);
    return "just now";
  }
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const slug = (t) => (t || "clip").replace(/[^A-Za-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60) || "clip";
  const platformOf = (url) => {
    try {
      const host = new URL(url).hostname.toLowerCase();
      if (host.includes("tiktok")) return "tiktok";
      if (host.includes("instagram")) return "instagram";
      if (host.includes("youtube") || host === "youtu.be") return "youtube";
    } catch {}
    return null;
  };
  const debounce = (fn, ms) => {
    let t;
    return (...a) => {
      clearTimeout(t);
      t = setTimeout(() => fn(...a), ms);
    };
  };

  let toastTimer;
  function toast(msg, tone = "") {
    $toast.textContent = msg;
    $toast.className = `show ${tone}`;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => ($toast.className = ""), 3500);
  }

  async function copy(text, done = "Copied") {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const ta = h("textarea", { class: "offscreen", "aria-hidden": "true", readonly: true });
      ta.value = text;
      document.body.append(ta);
      ta.select();
      try {
        document.execCommand("copy");
      } finally {
        ta.remove();
      }
    }
    toast(done);
  }
  const copyBtn = (text, label, cls = "btn small") =>
    h("button", { class: cls, type: "button", onclick: () => copy(text, "Copied") }, label);

  async function api(path, opts = {}) {
    const init = { method: opts.method || "GET", headers: { "X-Vault": "1" }, credentials: "same-origin" };
    if (opts.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opts.body);
    }
    let res;
    try {
      res = await fetch(path, init);
    } catch {
      throw new Error("Can't reach the vault. Check your connection and try again.");
    }
    let data = null;
    try {
      data = await res.json();
    } catch {}
    if (res.status === 401 && !opts.quiet401) {
      signedOut("Your sign-in ended. Sign in again.");
      throw new Error("Signed out");
    }
    if (!res.ok) {
      const d = data && data.detail;
      throw new Error(
        typeof d === "string" ? d : Array.isArray(d) ? d.map((x) => x.msg).join("; ") : `Something went wrong (${res.status}).`,
      );
    }
    return data;
  }

  // ------------------------------------------------------------------ routing

  function route() {
    const hash = location.hash.slice(1);
    if (hash.startsWith("clip/")) return { name: "clip", id: hash.slice(5) };
    if (hash === "team") return { name: "team" };
    return { name: "library" };
  }
  let lastRoute = "library";
  window.addEventListener("hashchange", () => showRoute());

  function stopVideos() {
    for (const v of document.querySelectorAll("video")) {
      v.pause();
      v.removeAttribute("src");
      v.load();
    }
  }

  function showRoute() {
    if (!state.me) return;
    const r = route();
    if (lastRoute === "library" && r.name !== "library") state.scrollY = window.scrollY;
    lastRoute = r.name;
    stopVideos();
    for (const [id, on] of [
      ["nav-library", r.name !== "team"],
      ["nav-team", r.name === "team"],
    ]) {
      const a = document.getElementById(id);
      if (a) on ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current");
    }
    if (r.name === "clip") renderClip(r.id);
    else if (r.name === "team") renderTeam();
    else renderLibrary();
  }

  // ------------------------------------------------------------------ sign in / out

  function signedOut(msg) {
    state.me = null;
    state.team = null;
    libraryEl = null;
    renderLogin(msg);
  }

  async function signOut() {
    try {
      await api("/api/logout", { method: "POST", quiet401: true });
    } catch {}
    history.replaceState(null, "", location.pathname);
    signedOut("You're signed out.");
  }

  function renderLogin(msg) {
    stopVideos();
    const key = h("input", {
      id: "key", class: "field", type: "password", autocomplete: "current-password", spellcheck: "false",
      placeholder: "Paste your vault key", required: true,
    });
    const toggle = h("button", { class: "btn ghost", type: "button", "aria-controls": "key" }, "Show");
    toggle.addEventListener("click", () => {
      key.type = key.type === "password" ? "text" : "password";
      toggle.textContent = key.type === "password" ? "Show" : "Hide";
    });
    const err = h("p", { class: "error", role: "alert" }, msg || "");
    const btn = h("button", { class: "btn primary wide", type: "submit" }, "Sign in");
    const form = h(
      "form",
      {
        class: "login-card",
        onsubmit: async (e) => {
          e.preventDefault();
          btn.disabled = true;
          err.textContent = "";
          try {
            state.me = await api("/api/login", { method: "POST", body: { key: key.value.trim() }, quiet401: true });
            renderShell();
            showRoute();
          } catch (e2) {
            err.textContent = e2.message;
            btn.disabled = false;
          }
        },
      },
      h("div", { class: "brand big" }, "Clip", h("span", { class: "accent" }, "Forge"), h("span", { class: "brand-sub" }, " Vault")),
      h("p", { class: "muted" }, "Your team's clips in one place. Sign in with your own vault key."),
      h("label", { class: "label", for: "key" }, "Vault key"),
      h("div", { class: "row" }, key, toggle),
      err,
      btn,
      h("p", { class: "note" }, "No key yet? Ask the vault's owner to add you on the Team page."),
    );
    $app.replaceChildren(h("main", { class: "login" }, form));
    key.focus();
  }

  // ------------------------------------------------------------------ shell

  let $main;
  function renderShell() {
    $main = h("main", { id: "main", tabindex: "-1" });
    $app.replaceChildren(
      h(
        "header",
        { class: "topbar" },
        h("div", { class: "topbar-in" },
          h("a", { class: "brand", href: "#" }, "Clip", h("span", { class: "accent" }, "Forge"), h("span", { class: "brand-sub" }, " Vault")),
          h("nav", { class: "topnav", "aria-label": "Main" },
            h("a", { href: "#", id: "nav-library" }, "Clips"),
            h("a", { href: "#team", id: "nav-team" }, "Team"),
            h("button", { class: "linkish", type: "button", onclick: signOut, title: `Signed in as ${state.me.name}` }, "Sign out"),
          ),
        ),
      ),
      $main,
    );
  }

  // ------------------------------------------------------------------ library

  let libraryEl = null; // kept while you look at a clip, so the list and scroll position survive
  let lastLoad = 0;
  let loadSeq = 0;

  function renderLibrary() {
    if (!libraryEl) {
      libraryEl = buildLibrary();
      loadClips();
    } else if (Date.now() - lastLoad > 20000) loadClips({ refresh: true });
    $main.replaceChildren(...[welcomeBanner(), libraryEl].filter(Boolean));
    const y = state.scrollY;
    requestAnimationFrame(() => window.scrollTo(0, y || 0));
  }

  function welcomeBanner() {
    if (!state.newKey) return null;
    return h(
      "section",
      { class: "box welcome" },
      h("h2", {}, `Welcome, ${state.me.name}`),
      h("p", {}, "Put this key into ClipForge on your computer (Vault page) so the clips you make upload here. Keep it private."),
      h("div", { class: "textblock" },
        h("div", { class: "textblock-head" }, h("span", { class: "label" }, "Your vault key"), copyBtn(state.newKey, "Copy key")),
        h("p", { class: "pre mono" }, state.newKey)),
      h("p", { class: "note" }, `Vault address: ${location.origin}`),
      h("button", { class: "btn", type: "button", onclick: () => { state.newKey = null; renderLibrary(); } }, "Done"),
    );
  }

  function buildLibrary() {
    const L = state.list;
    const tabs = h("div", { class: "tabs", role: "tablist", "aria-label": "Which clips" });
    const member = h("select", { class: "field", "aria-label": "Made by" }, h("option", { value: "" }, "Everyone"));
    member.addEventListener("change", () => {
      L.member = member.value;
      loadClips();
    });
    const search = h("input", { class: "field", type: "search", placeholder: "Search titles or campaigns", "aria-label": "Search clips" });
    search.addEventListener(
      "input",
      debounce(() => {
        L.q = search.value;
        loadClips();
      }, 300),
    );
    const sort = h("select", { class: "field", "aria-label": "Sort" }, h("option", { value: "new" }, "Newest first"), h("option", { value: "score" }, "Best score first"));
    sort.addEventListener("change", () => {
      L.sort = sort.value;
      loadClips();
    });
    const sub = h("p", { class: "muted" });
    const grid = h("div", { class: "grid", "aria-live": "polite" });
    const more = h("div", { class: "more" });
    const el = h("section", { class: "library", "aria-labelledby": "lib-h" },
      h("div", { class: "lib-head" }, h("h1", { id: "lib-h" }, "Clips"), sub),
      tabs, h("div", { class: "filters" }, member, search, sort), grid, more);
    el._p = { tabs, member, grid, more, sub };
    api("/api/team")
      .then((t) => {
        state.team = t;
        member.append(...t.members.map((m) => h("option", { value: m.id }, m.id === state.me.id ? `${m.name} (you)` : m.name)));
        member.value = L.member;
      })
      .catch(() => {});
    return el;
  }

  async function loadClips(opts = {}) {
    const L = state.list;
    const seq = ++loadSeq;
    const append = !!opts.append;
    const limit = opts.refresh ? Math.min(100, Math.max(PAGE, L.items.length)) : PAGE;
    const params = new URLSearchParams({ view: L.view, sort: L.sort, limit: String(limit), offset: String(append ? L.items.length : 0) });
    if (L.member) params.set("member", L.member);
    if (L.q.trim()) params.set("q", L.q.trim());
    L.loading = true;
    if (!opts.refresh) paintLibrary();
    try {
      const data = await api(`/api/clips?${params}`);
      if (seq !== loadSeq) return;
      L.items = append ? L.items.concat(data.items) : data.items;
      L.total = data.total;
      L.counts = data.counts;
      L.error = null;
      lastLoad = Date.now();
    } catch (e) {
      if (seq === loadSeq && e.message !== "Signed out") L.error = e.message;
    } finally {
      if (seq === loadSeq) {
        L.loading = false;
        paintLibrary();
      }
    }
  }

  function paintLibrary() {
    if (!libraryEl) return;
    const L = state.list;
    const { tabs, grid, more, sub } = libraryEl._p;
    tabs.replaceChildren(
      ...TABS.map(([id, label, short]) =>
        h("button", {
          type: "button", role: "tab", "aria-selected": String(L.view === id), "aria-label": label,
          onclick: () => {
            if (L.view === id) return;
            L.view = id;
            state.scrollY = 0;
            loadClips();
          },
        }, h("span", { class: "long" }, label), h("span", { class: "short" }, short),
          L.counts[id] != null ? h("span", { class: "count" }, String(L.counts[id])) : null),
      ),
    );
    const all = L.counts.all;
    sub.textContent = all == null ? "" : `${plural(all, "clip")} from your team`;
    if (L.error) {
      grid.replaceChildren(
        h("div", { class: "empty" }, h("p", {}, `Couldn't load clips. ${L.error}`), h("button", { class: "btn", type: "button", onclick: () => loadClips() }, "Try again")),
      );
      more.replaceChildren();
      return;
    }
    if (!L.items.length) {
      grid.replaceChildren(L.loading ? h("div", { class: "empty" }, "Loading clips…") : emptyState());
      more.replaceChildren();
      return;
    }
    grid.replaceChildren(...L.items.map(card));
    more.replaceChildren(
      L.items.length < L.total
        ? h("button", { class: "btn", type: "button", disabled: L.loading, onclick: () => loadClips({ append: true }) }, L.loading ? "Loading…" : `Show more (${L.total - L.items.length} left)`)
        : null,
    );
  }

  function emptyState() {
    const L = state.list;
    const filtered = L.q.trim() || L.member;
    if (filtered) return h("div", { class: "empty" }, h("p", {}, "No clips match."), h("p", { class: "muted" }, "Try another search, or pick Everyone."));
    if (L.view === "ready" && L.counts.review > 0) {
      return h("div", { class: "empty" },
        h("p", {}, "Nothing is ready to post yet."),
        h("p", { class: "muted" }, `${L.counts.review} clip${L.counts.review === 1 ? " is" : "s are"} waiting for review. Whoever made a clip approves it in their ClipForge, and it moves here.`),
        h("button", { class: "btn", type: "button", onclick: () => { L.view = "review"; loadClips(); } }, "See them"));
    }
    if (L.view === "posted") return h("div", { class: "empty" }, h("p", {}, "Nothing posted yet."), h("p", { class: "muted" }, "Open a clip and press “I posted this” after you post it, so your team doesn't post it twice."));
    if (L.view === "review") return h("div", { class: "empty" }, h("p", {}, "Nothing is waiting for review."));
    return h("div", { class: "empty" },
      h("p", {}, "The vault is empty so far."),
      h("p", { class: "muted" }, "Clips appear here as soon as someone's ClipForge finishes one. To connect yours, see the Team page."),
      h("a", { class: "btn", href: "#team" }, "How to connect"));
  }

  function card(c) {
    const label = c.status === "rejected" ? "Rejected" : c.status === "needs_review" ? "To review" : null;
    return h(
      "a",
      { class: `card${c.status === "rejected" ? " dim" : ""}`, href: `#clip/${c.id}` },
      h("div", { class: "thumb" },
        c.cover_url ? h("img", { src: c.cover_url, alt: "", loading: "lazy", decoding: "async" }) : h("div", { class: "thumb-empty" }, "No preview"),
        c.score != null ? h("span", { class: "badge score", title: "Score out of 100" }, String(Math.round(c.score))) : null,
        h("span", { class: "badge dur" }, fmtDur(c.duration_s)),
        label ? h("span", { class: `badge state ${c.status}` }, label) : null,
        c.posted.count ? h("span", { class: "badge posted", title: `Posted by ${c.posted.by.join(", ")}` }, `Posted ${c.posted.count}×`) : null),
      h("div", { class: "card-body" },
        h("p", { class: "card-title" }, c.title),
        h("p", { class: "card-sub" }, `${c.member.name} · ${ago(c.created_at)}`),
        c.campaign && c.campaign.title ? h("p", { class: "card-camp" }, c.campaign.title) : null),
    );
  }

  // ------------------------------------------------------------------ one clip

  async function renderClip(id) {
    $main.replaceChildren(h("div", { class: "empty" }, "Loading…"));
    let c;
    try {
      c = await api(`/api/clips/${encodeURIComponent(id)}`);
    } catch (e) {
      if (e.message === "Signed out") return;
      $main.replaceChildren(h("div", { class: "empty" }, h("p", {}, e.message), h("a", { class: "btn", href: "#" }, "Back to clips")));
      return;
    }
    const r = route();
    if (r.name !== "clip" || r.id !== id) return; // moved on while it loaded
    $main.replaceChildren(clipView(c));
    window.scrollTo(0, 0);
    $main.focus({ preventScroll: true });
  }

  function clipView(c) {
    const meta = c.meta || {};
    const mine = c.member.id === state.me.id;
    const video = c.video_url
      ? h("video", { src: c.video_url, poster: c.cover_url, controls: true, playsinline: true, preload: "metadata", class: "player-video" })
      : h("div", { class: "thumb-empty tall" }, "The video is still uploading.");
    const facts = [`Made by ${mine ? "you" : c.member.name}`, fmtDate(c.created_at), c.duration_s ? fmtDur(c.duration_s) : null, c.video_bytes ? fmtBytes(c.video_bytes) : null];
    return h(
      "article",
      { class: "detail" },
      h("a", { class: "back", href: "#" }, "← All clips"),
      h("div", { class: "detail-grid" },
        h("div", { class: "player" }, video, actionsRow(c)),
        h("div", { class: "info" },
          h("h1", { class: "detail-title" }, c.title),
          h("p", { class: "muted" }, facts.filter(Boolean).join(" · ")),
          statusLine(c, meta),
          campaignBox(c),
          postTextBox(meta),
          postsBox(c),
          detailsBox(c, meta),
          mine || state.me.role === "owner" ? deleteBox(c) : null)),
    );
  }

  function statusLine(c, meta) {
    const who = c.member.id === state.me.id ? "your" : `${c.member.name}'s`;
    const blocking = Array.isArray(meta.blocking) ? meta.blocking : [];
    return h(
      "div",
      { class: "status" },
      c.status === "ready"
        ? h("span", { class: "chip good" }, "Ready to post")
        : c.status === "rejected"
          ? h("span", { class: "chip bad" }, `Rejected by ${c.member.name}`)
          : h("span", { class: "chip warn" }, `Waiting for ${who} review`),
      c.status === "needs_review" ? h("p", { class: "note" }, "Clips are approved in the ClipForge that made them; the change shows here within a minute.") : null,
      blocking.length ? h("ul", { class: "blocking" }, blocking.map((b) => h("li", {}, b))) : null,
    );
  }

  let shareProbe = null;
  function canShareFiles() {
    if (shareProbe === null) {
      try {
        shareProbe = typeof navigator.canShare === "function" && navigator.canShare({ files: [new File([""], "x.mp4", { type: "video/mp4" })] });
      } catch {
        shareProbe = false;
      }
    }
    return shareProbe;
  }

  async function fetchAsFile(c, onProgress) {
    const res = await fetch(c.video_url, { credentials: "same-origin" });
    if (!res.ok) throw new Error(`Couldn't get the video (${res.status}).`);
    const total = Number(res.headers.get("content-length")) || c.video_bytes || 0;
    const reader = res.body.getReader();
    const chunks = [];
    let got = 0;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      chunks.push(value);
      got += value.length;
      if (total) onProgress(Math.min(99, Math.round((got / total) * 100)));
    }
    return new File(chunks, `${slug(c.title)}.mp4`, { type: "video/mp4" });
  }

  function actionsRow(c) {
    if (!c.video_url) return null;
    const download = h("a", { class: "btn", href: c.download_url, download: `${slug(c.title)}.mp4` }, "Download");
    if (!canShareFiles()) return h("div", { class: "actions" }, download);
    // Two taps: phones only open the share sheet straight after a tap, and fetching takes a moment.
    const share = h("button", { class: "btn primary", type: "button" }, "Save or share video");
    let file = null;
    share.addEventListener("click", async () => {
      if (file) {
        try {
          await navigator.share({ files: [file], title: c.title });
        } catch (e) {
          if (e.name !== "AbortError") toast("Sharing didn't work here. Use Download instead.", "bad");
        }
        return;
      }
      share.disabled = true;
      try {
        file = await fetchAsFile(c, (pct) => (share.textContent = `Getting video… ${pct}%`));
        share.textContent = "Tap again to share or save";
        share.classList.add("ready");
      } catch (e) {
        toast(e.message, "bad");
        share.textContent = "Save or share video";
      }
      share.disabled = false;
    });
    return h("div", { class: "actions" }, share, download);
  }

  function campaignBox(c) {
    if (!c.campaign) return null;
    return h(
      "section",
      { class: "box" },
      h("h2", {}, "Campaign"),
      h("p", {}, c.campaign.title || "A paid campaign"),
      c.campaign.url ? h("a", { class: "btn small", href: c.campaign.url, target: "_blank", rel: "noopener noreferrer" }, "Open campaign") : null,
      h("p", { class: "note" }, "Views only pay if you joined this campaign with your own account before posting."),
    );
  }

  function postTextBox(meta) {
    const posts = meta.posts && typeof meta.posts === "object" ? meta.posts : {};
    const plats = Object.keys(posts).filter((p) => posts[p] && (posts[p].text || posts[p].title));
    const box = h("section", { class: "box" }, h("h2", {}, "Post text"));
    if (!plats.length) {
      box.append(h("p", { class: "muted" }, "No post text was made for this clip."));
      return box;
    }
    let current = plats[0];
    const tabs = h("div", { class: "tabs small", role: "tablist", "aria-label": "Platform" });
    const body = h("div", { class: "posttext" });
    const block = (label, text, btnLabel) =>
      h("div", { class: "textblock" },
        h("div", { class: "textblock-head" }, h("span", { class: "label" }, label), copyBtn(text, btnLabel)),
        h("p", { class: "pre" }, text));
    const paint = () => {
      tabs.replaceChildren(
        ...plats.map((p) =>
          h("button", { type: "button", role: "tab", "aria-selected": String(p === current), onclick: () => { current = p; paint(); } }, PLATFORM[p] || p),
        ),
      );
      const pp = posts[current];
      const desc = current === "youtube";
      const alts = Array.isArray(pp.alternatives) ? pp.alternatives.filter((a) => typeof a === "string" && a.trim()) : [];
      body.replaceChildren(
        ...[
          pp.title ? block("Title", pp.title, "Copy title") : null,
          pp.text ? block(desc ? "Description" : "Caption", pp.text, desc ? "Copy description" : "Copy caption") : null,
          alts.length
            ? h("details", { class: "alts" },
                h("summary", {}, `Other caption ideas (${alts.length})`),
                alts.map((a, i) => block(`Idea ${i + 1}`, a, "Copy")))
            : null,
        ].filter(Boolean),
      );
    };
    paint();
    box.append(tabs, body);
    return box;
  }

  function postsBox(c) {
    const posts = c.posts || [];
    return h(
      "section",
      { class: "box", id: "posts" },
      h("h2", {}, "Where it's posted"),
      posts.length ? h("ul", { class: "posts" }, posts.map((p) => postRow(c, p))) : h("p", { class: "muted" }, "Nobody has posted this yet."),
      postForm(c),
    );
  }

  function postRow(c, p) {
    const canEdit = (p.member.id === state.me.id || state.me.role === "owner") && !p.synced;
    const stats = [p.views != null ? `${fmtViews(p.views)} views` : null, p.payout_usd != null ? `${fmtUsd(p.payout_usd)} earned` : null].filter(Boolean).join(" · ");
    const li = h("li", { class: "post" });
    li.append(
      h("div", { class: "post-main" },
        h("p", {}, h("strong", {}, PLATFORM[p.platform] || p.platform), ` · ${p.member.id === state.me.id ? "you" : p.member.name}`, p.account ? ` (${p.account})` : "", ` · ${fmtDate(p.posted_at)}`),
        stats ? h("p", { class: "muted" }, stats) : null,
        !p.url ? h("p", { class: "note" }, "No link yet") : null,
        p.synced ? h("p", { class: "note" }, `Kept in step with ${p.member.name}'s ClipForge (views and payout are updated there)`) : null),
      h("div", { class: "post-actions" },
        p.url ? h("a", { class: "btn small", href: p.url, target: "_blank", rel: "noopener noreferrer" }, "Open") : null,
        canEdit ? h("button", { class: "btn small", type: "button", onclick: () => editPost(li, c, p) }, "Edit") : null,
        canEdit ? h("button", { class: "btn small ghost", type: "button", onclick: () => removePost(c, p) }, "Remove") : null),
    );
    return li;
  }

  function editPost(li, c, p) {
    const url = h("input", { class: "field", type: "url", inputmode: "url", value: p.url || "", placeholder: "Link to the post", "aria-label": "Link to the post" });
    const views = h("input", { class: "field", type: "number", min: "0", step: "1", inputmode: "numeric", value: p.views ?? "", placeholder: "Views", "aria-label": "Views" });
    const payout = h("input", { class: "field", type: "number", min: "0", step: "0.01", inputmode: "decimal", value: p.payout_usd ?? "", placeholder: "Earned ($)", "aria-label": "Earned in dollars" });
    const save = h("button", { class: "btn primary small", type: "submit" }, "Save");
    const num = (el, int) => (el.value.trim() === "" ? null : int ? Math.round(Number(el.value)) : Number(el.value));
    li.replaceChildren(
      h("form", {
        class: "postedit",
        onsubmit: async (e) => {
          e.preventDefault();
          save.disabled = true;
          try {
            await api(`/api/posts/${p.id}`, { method: "PATCH", body: { url: url.value.trim(), views: num(views, true), payout_usd: num(payout, false) } });
            toast("Saved");
            invalidateLibrary();
            renderClip(c.id);
          } catch (err) {
            toast(err.message, "bad");
            save.disabled = false;
          }
        },
      },
      h("p", {}, h("strong", {}, PLATFORM[p.platform] || p.platform)),
      url, h("div", { class: "row" }, views, payout),
      h("div", { class: "row" }, save, h("button", { class: "btn small ghost", type: "button", onclick: () => renderClip(c.id) }, "Cancel"))),
    );
    url.focus();
  }

  async function removePost(c, p) {
    if (!confirm(`Remove this ${PLATFORM[p.platform] || ""} post from the vault?`)) return;
    try {
      await api(`/api/posts/${p.id}`, { method: "DELETE" });
      toast("Removed");
      invalidateLibrary();
      renderClip(c.id);
    } catch (e) {
      toast(e.message, "bad");
    }
  }

  function postForm(c) {
    const platform = h("select", { class: "field", "aria-label": "Platform" }, ...Object.entries(PLATFORM).map(([v, label]) => h("option", { value: v }, label)));
    const url = h("input", { class: "field", type: "url", inputmode: "url", placeholder: "Link (optional)", "aria-label": "Link to your post (optional)" });
    const warn = h("p", { class: "warn" });
    const others = (c.posts || []).filter((p) => p.member.id !== state.me.id);
    const check = () => {
      const names = [...new Set(others.filter((p) => p.platform === platform.value).map((p) => p.member.name))];
      warn.hidden = !names.length;
      warn.textContent = names.length
        ? `${names.join(" and ")} already posted this on ${PLATFORM[platform.value]}. The same clip from a second account usually gets flagged as a duplicate and may not be paid.`
        : "";
    };
    url.addEventListener("input", () => {
      const p = platformOf(url.value);
      if (p) {
        platform.value = p;
        check();
      }
    });
    platform.addEventListener("change", check);
    const btn = h("button", { class: "btn primary", type: "submit" }, "I posted this");
    const form = h(
      "form",
      {
        class: "postform",
        onsubmit: async (e) => {
          e.preventDefault();
          btn.disabled = true;
          try {
            await api(`/api/clips/${c.id}/posts`, { method: "POST", body: { platform: platform.value, url: url.value.trim() } });
            toast("Saved. Your team can see it now.");
            invalidateLibrary();
            renderClip(c.id);
          } catch (err) {
            toast(err.message, "bad");
            btn.disabled = false;
          }
        },
      },
      h("h3", {}, "Posted it?"),
      h("p", { class: "note" }, "Log it here so nobody posts it twice. Add the link now or later."),
      h("div", { class: "row" }, platform, url),
      warn,
      btn,
    );
    check();
    return form;
  }

  function detailsBox(c, meta) {
    const rows = [];
    const add = (label, value) => {
      if (value == null || value === "" || (Array.isArray(value) && !value.length)) return;
      rows.push(h("div", { class: "kv" }, h("dt", {}, label), h("dd", {}, value)));
    };
    add("Score", c.score != null ? `${Math.round(c.score)} / 100` : null);
    add("Quality", typeof meta.quality === "number" && meta.quality > 0 ? `${meta.quality.toFixed(1)} / 10` : null);
    add("On-screen hook", meta.hook);
    add("Why it was picked", meta.reason);
    add("Search words", Array.isArray(meta.keywords) ? meta.keywords.join(", ") : null);
    add("Niche", c.niche);
    const src = meta.source && typeof meta.source === "object" ? meta.source : null;
    if (src && src.title) {
      add("From", safeHref(src.url) ? h("a", { href: src.url, target: "_blank", rel: "noopener noreferrer" }, src.title) : src.title);
    }
    add("Credit line", meta.credit);
    if (!rows.length) return null;
    return h("details", { class: "box details" }, h("summary", {}, "Details"), h("dl", {}, rows));
  }

  function deleteBox(c) {
    const btn = h("button", { class: "btn danger", type: "button" }, "Delete from vault");
    btn.addEventListener("click", async () => {
      if (!confirm(`Delete “${c.title}” from the vault for everyone?`)) return;
      btn.disabled = true;
      try {
        await api(`/api/clips/${c.id}`, { method: "DELETE" });
        toast("Deleted from the vault");
        invalidateLibrary();
        location.hash = "";
      } catch (e) {
        toast(e.message, "bad");
        btn.disabled = false;
      }
    });
    return h(
      "section",
      { class: "box" },
      h("h2", {}, "Delete"),
      h("p", { class: "muted" }, "Removes the video from the vault for everyone and frees its space. It stays on the computer that made it."),
      btn,
    );
  }

  function invalidateLibrary() {
    lastLoad = 0;
  }

  // ------------------------------------------------------------------ team

  async function renderTeam() {
    $main.replaceChildren(h("div", { class: "empty" }, "Loading…"));
    window.scrollTo(0, 0);
    let t;
    try {
      t = await api("/api/team");
    } catch (e) {
      if (e.message !== "Signed out") $main.replaceChildren(h("div", { class: "empty" }, e.message));
      return;
    }
    if (route().name !== "team") return;
    state.team = t;
    const owner = state.me.role === "owner";
    const s = t.storage;
    $main.replaceChildren(
      h("section", { class: "team" },
        h("h1", {}, "Team"),
        h("p", { class: "muted" }, `${fmtBytes(s.used_bytes)} of clips stored · ${fmtBytes(s.free_bytes)} free on the vault's disk`),
        state.invite ? invitePanel(state.invite) : null,
        h("ul", { class: "members" }, t.members.map((m) => memberRow(m, owner))),
        owner ? addMemberForm() : null,
        connectHelp(),
        renameForm()),
    );
    if (state.invite) window.scrollTo(0, 0);
  }

  function memberRow(m, owner) {
    const you = m.id === state.me.id;
    return h(
      "li",
      { class: "member" },
      h("div", { class: "avatar", "aria-hidden": "true" }, (m.name.trim()[0] || "?").toUpperCase()),
      h("div", { class: "member-main" },
        h("p", {}, h("strong", {}, m.name), m.role === "owner" ? h("span", { class: "chip" }, "owner") : null, you ? h("span", { class: "chip" }, "you") : null),
        h("p", { class: "muted" }, `${plural(m.clips, "clip")} · ${m.ready} ready · ${plural(m.posts, "post")} · ${fmtViews(m.views)} views · ${fmtUsd(m.payout_usd)} earned`),
        h("p", { class: "note" }, m.last_seen_at ? `Last active ${ago(m.last_seen_at)}` : "Hasn't signed in yet")),
      owner && m.role !== "owner"
        ? h("div", { class: "member-actions" },
            h("button", { class: "btn small", type: "button", onclick: () => resetKey(m) }, "New key"),
            h("button", { class: "btn small ghost", type: "button", onclick: () => removeMember(m) }, "Remove"))
        : null,
    );
  }

  function invitePanel(inv) {
    const link = `${location.origin}/#join=${encodeURIComponent(inv.key)}`;
    return h(
      "section",
      { class: "box invite" },
      h("h2", {}, `Send this to ${inv.name}`),
      h("p", {}, "Opening the link signs them in on their phone. The key also goes into ClipForge's Vault page on their computer, so their clips upload here."),
      h("div", { class: "textblock" },
        h("div", { class: "textblock-head" }, h("span", { class: "label" }, "Invite link"), copyBtn(link, "Copy link")),
        h("p", { class: "pre mono" }, link)),
      h("div", { class: "textblock" },
        h("div", { class: "textblock-head" }, h("span", { class: "label" }, `${inv.name}'s vault key`), copyBtn(inv.key, "Copy key")),
        h("p", { class: "pre mono" }, inv.key)),
      h("p", { class: "note" }, "This is the only time the key is shown. Anyone with it can sign in as them, so send it privately. Lost it? Press New key next to their name."),
      h("button", { class: "btn", type: "button", onclick: () => { state.invite = null; renderTeam(); } }, "Done"),
    );
  }

  function addMemberForm() {
    const name = h("input", { class: "field", maxlength: "40", placeholder: "Their name", "aria-label": "Friend's name", required: true, autocomplete: "off" });
    const btn = h("button", { class: "btn primary", type: "submit" }, "Add");
    return h(
      "form",
      {
        class: "box",
        onsubmit: async (e) => {
          e.preventDefault();
          btn.disabled = true;
          try {
            const r = await api("/api/members", { method: "POST", body: { name: name.value } });
            state.invite = { name: r.member.name, key: r.key };
            renderTeam();
          } catch (err) {
            toast(err.message, "bad");
            btn.disabled = false;
          }
        },
      },
      h("h2", {}, "Add a friend"),
      h("p", { class: "muted" }, "Each person gets their own key, so you can remove anyone without changing yours."),
      h("div", { class: "row" }, name, btn),
    );
  }

  async function resetKey(m) {
    if (!confirm(`Make a new key for ${m.name}? Their old key stops working, and they're signed out everywhere.`)) return;
    try {
      const r = await api(`/api/members/${m.id}/key`, { method: "POST" });
      state.invite = { name: r.member.name, key: r.key };
      renderTeam();
    } catch (e) {
      toast(e.message, "bad");
    }
  }

  async function removeMember(m) {
    if (!confirm(`Remove ${m.name} from the vault? Their clips stay, but they can't sign in or upload anymore.`)) return;
    try {
      await api(`/api/members/${m.id}`, { method: "DELETE" });
      toast(`${m.name} was removed`);
      renderTeam();
    } catch (e) {
      toast(e.message, "bad");
    }
  }

  function connectHelp() {
    return h(
      "section",
      { class: "box" },
      h("h2", {}, "Connect ClipForge"),
      h("ol", { class: "steps" },
        h("li", {}, "On your computer, open ClipForge and go to the Vault page."),
        h("li", {}, "Paste this vault's address: ", h("code", {}, location.origin), " ", copyBtn(location.origin, "Copy address", "btn small inline")),
        h("li", {}, state.me.role === "owner"
          ? "Paste your vault key: VAULT_OWNER_KEY from your vault's Environment page on Render. Then press Connect."
          : "Paste your own vault key (it came with your invite link). Then press Connect.")),
      h("p", { class: "note" }, "From then on, every clip you make uploads here by itself. Your AI key stays on your computer."),
    );
  }

  function renameForm() {
    const name = h("input", { class: "field", maxlength: "40", value: state.me.name, "aria-label": "Your name", required: true, autocomplete: "name" });
    const btn = h("button", { class: "btn", type: "submit" }, "Save");
    return h(
      "form",
      {
        class: "box",
        onsubmit: async (e) => {
          e.preventDefault();
          btn.disabled = true;
          try {
            const m = await api(`/api/members/${state.me.id}`, { method: "PATCH", body: { name: name.value } });
            state.me.name = m.name;
            toast("Name saved");
            invalidateLibrary();
            libraryEl = null;
            renderShell();
            showRoute();
          } catch (err) {
            toast(err.message, "bad");
            btn.disabled = false;
          }
        },
      },
      h("h2", {}, "Your name"),
      h("p", { class: "muted" }, "How your team sees you on clips and posts."),
      h("div", { class: "row" }, name, btn),
    );
  }

  // ------------------------------------------------------------------ start

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && state.me && route().name === "library" && libraryEl) loadClips({ refresh: true });
  });
  setInterval(() => {
    if (document.visibilityState === "visible" && state.me && route().name === "library" && libraryEl && !state.list.loading) loadClips({ refresh: true });
  }, 60000);

  async function boot() {
    const join = location.hash.match(/^#join=(.+)$/);
    if (join) {
      history.replaceState(null, "", location.pathname); // the key never stays in the address bar or history
      const key = decodeURIComponent(join[1]);
      try {
        state.me = await api("/api/login", { method: "POST", body: { key }, quiet401: true });
        state.newKey = key;
      } catch (e) {
        renderLogin(e.message);
        return;
      }
    } else {
      try {
        state.me = await api("/api/me", { quiet401: true });
      } catch {
        renderLogin();
        return;
      }
    }
    renderShell();
    showRoute();
  }
  boot();
})();
