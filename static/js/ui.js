/* RestaurantSpy interface layer: notices, help popovers, motion (GSAP when available). No build step. */
(function () {
  "use strict";

  const RS = (window.RestaurantSpy = window.RestaurantSpy || {});
  const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const gsap = !reduceMotion && window.gsap ? window.gsap : null;

  // ------------------------------------------------------------------ floating notices
  const ICONS = {
    success: "bi-check-lg", danger: "bi-exclamation-lg", warning: "bi-exclamation-triangle", info: "bi-bell",
  };

  /** RS.notify("Table 3 is free", "Ready for the next guests", "success") */
  RS.notify = function (title, message, tone) {
    tone = ICONS[tone] ? tone : "info";
    const stack = document.getElementById("noticeStack");
    if (!stack) return null;
    while (stack.children.length >= 4) stack.firstElementChild.remove();

    const el = document.createElement("div");
    el.className = "notice tone-" + tone;
    el.setAttribute("role", tone === "danger" ? "alert" : "status");
    const icon = document.createElement("span");
    icon.className = "notice-icon";
    icon.innerHTML = '<i class="bi ' + ICONS[tone] + '" aria-hidden="true"></i>';
    const body = document.createElement("div");
    const t = document.createElement("div");
    t.className = "notice-title";
    t.textContent = title;
    body.append(t);
    if (message) {
      const m = document.createElement("div");
      m.className = "notice-text";
      m.textContent = message;
      body.append(m);
    }
    const close = document.createElement("button");
    close.type = "button";
    close.className = "notice-close";
    close.setAttribute("aria-label", "Dismiss");
    close.innerHTML = '<i class="bi bi-x-lg" aria-hidden="true"></i>';
    const bar = document.createElement("span");
    bar.className = "notice-bar";
    el.append(icon, body, close, bar);
    stack.append(el);

    const lifetime = tone === "danger" ? 9 : 6;
    let timeline = null;
    function dismiss() {
      if (el.dataset.leaving) return;
      el.dataset.leaving = "1";
      if (timeline) timeline.kill();
      if (gsap) gsap.to(el, { x: 60, opacity: 0, height: 0, marginTop: -10, paddingTop: 0, paddingBottom: 0, duration: 0.35, ease: "power2.in", onComplete: () => el.remove() });
      else el.remove();
    }
    close.addEventListener("click", dismiss);

    if (gsap) {
      gsap.from(el, { x: 70, opacity: 0, scale: 0.94, duration: 0.6, ease: "expo.out" });
      gsap.from(icon, { scale: 0, rotate: -40, duration: 0.6, delay: 0.1, ease: "back.out(2.4)" });
      timeline = gsap.fromTo(bar, { scaleX: 1 }, { scaleX: 0, duration: lifetime, ease: "none", onComplete: dismiss });
      el.addEventListener("mouseenter", () => timeline && timeline.pause());
      el.addEventListener("mouseleave", () => timeline && timeline.resume());
    } else {
      setTimeout(dismiss, lifetime * 1000);
    }
    return el;
  };

  // Server messages ("Booking confirmed.") become notices.
  function showServerMessages() {
    document.querySelectorAll(".flash-messages[data-notices] [data-notice-tone]").forEach(function (item, i) {
      const tone = item.dataset.noticeTone;
      const text = (item.querySelector("[data-notice-text]") || item).textContent.trim();
      const title = { success: "Done", danger: "Something went wrong", warning: "Please check", info: "Note" }[tone] || "Note";
      setTimeout(function () { RS.notify(title, text, tone); }, 250 + i * 180);
    });
  }

  // ------------------------------------------------------------------ help popovers ("?")
  let openHelp = null;
  const pop = document.createElement("div");
  pop.className = "help-pop";
  pop.hidden = true;
  pop.setAttribute("role", "dialog");

  function closeHelp() {
    if (!openHelp) return;
    openHelp.setAttribute("aria-expanded", "false");
    openHelp = null;
    if (gsap) gsap.to(pop, { opacity: 0, y: 6, duration: 0.15, onComplete: () => { pop.hidden = true; } });
    else pop.hidden = true;
  }

  function placeHelp(button) {
    const r = button.getBoundingClientRect();
    const width = pop.offsetWidth, height = pop.offsetHeight, gap = 12;
    let left = r.left + r.width / 2 - 24;
    left = Math.max(12, Math.min(left, window.innerWidth - width - 12));
    let top = r.bottom + gap;
    const above = top + height > window.innerHeight - 12 && r.top - gap - height > 12;
    if (above) top = r.top - gap - height;
    pop.classList.toggle("is-above", above);
    pop.style.left = left + "px";
    pop.style.top = top + "px";
    pop.style.setProperty("--arrow-x", Math.max(12, Math.min(width - 24, r.left + r.width / 2 - left - 6)) + "px");
  }

  function openHelpFor(button) {
    const source = button.parentElement.querySelector(".help-pop");
    if (!source) return;
    if (openHelp === button) { closeHelp(); return; }
    if (!pop.isConnected) document.body.append(pop);
    pop.innerHTML = source.innerHTML;
    pop.setAttribute("aria-label", source.getAttribute("aria-label") || "Help");
    pop.hidden = false;
    if (openHelp) openHelp.setAttribute("aria-expanded", "false");
    openHelp = button;
    button.setAttribute("aria-expanded", "true");
    placeHelp(button);
    if (gsap) {
      gsap.fromTo(pop, { opacity: 0, y: pop.classList.contains("is-above") ? -8 : 8, scale: 0.96 },
        { opacity: 1, y: 0, scale: 1, duration: 0.35, ease: "expo.out" });
      gsap.from(pop.querySelectorAll(".help-row"), { opacity: 0, x: -8, duration: 0.3, stagger: 0.05, delay: 0.05 });
    }
  }

  document.addEventListener("click", function (event) {
    const button = event.target.closest(".help-btn");
    if (button) {
      event.preventDefault();
      event.stopPropagation();
      openHelpFor(button);
      return;
    }
    if (openHelp && !pop.contains(event.target)) closeHelp();
  }, true);
  document.addEventListener("keydown", function (event) { if (event.key === "Escape") closeHelp(); });
  window.addEventListener("resize", closeHelp);
  window.addEventListener("scroll", function () { if (openHelp) placeHelp(openHelp); }, { passive: true });

  // ------------------------------------------------------------------ animated numbers
  const lastCounts = {};
  function animateCounts(root) {
    root.querySelectorAll("[data-count]").forEach(function (el) {
      const target = Number(el.dataset.count);
      if (!isFinite(target)) return;
      const key = el.dataset.countKey;
      const from = key && key in lastCounts ? lastCounts[key] : 0;
      if (key) lastCounts[key] = target;
      if (!gsap || from === target) { el.textContent = target; return; }
      const box = { v: from };
      gsap.to(box, {
        v: target, duration: from === 0 ? 1.1 : 0.6, ease: "power3.out",
        onUpdate: () => { el.textContent = Math.round(box.v); },
      });
      if (from !== 0) gsap.fromTo(el, { scale: 1.25 }, { scale: 1, duration: 0.6, ease: "back.out(3)" });
    });
  }

  // Bars whose width comes from the server: <span data-width="42"></span> (percent).
  function applyWidths(root) {
    root.querySelectorAll("[data-width]").forEach(function (el) {
      const w = Math.max(0, Math.min(100, Number(el.dataset.width) || 0)) + "%";
      if (gsap && !el.style.width) gsap.fromTo(el, { width: "0%" }, { width: w, duration: 1.1, ease: "expo.out", delay: 0.2 });
      else el.style.width = w;
    });
  }

  // ------------------------------------------------------------------ table cards that just changed
  let previousStates = null;
  document.addEventListener("rs:before-update", function (event) {
    previousStates = {};
    event.target.querySelectorAll(".table-tile[href]").forEach(function (tile) {
      previousStates[tile.getAttribute("href")] = tile.dataset.state + "|" + (tile.className.includes("over-limit"));
    });
  });

  document.addEventListener("rs:updated", function (event) {
    const root = event.target;
    animateCounts(root);
    applyWidths(root);
    if (previousStates) {
      root.querySelectorAll(".table-tile[href]").forEach(function (tile) {
        const before = previousStates[tile.getAttribute("href")];
        const now = tile.dataset.state + "|" + (tile.className.includes("over-limit"));
        if (before !== undefined && before !== now) {
          tile.classList.add("just-changed");
          setTimeout(() => tile.classList.remove("just-changed"), 1000);
        }
      });
      previousStates = null;
    }
    if (root.matches && root.matches(".notification-menu")) ringBell();
    bindRipples(root);
  });

  // ------------------------------------------------------------------ bell
  let lastUnread = null;
  function ringBell() {
    const badge = document.querySelector("[data-notification-count]");
    if (!badge) return;
    const n = Number(badge.textContent) || 0;
    if (lastUnread !== null && n > lastUnread) {
      const bell = badge.closest(".bell");
      if (bell) { bell.classList.remove("ring"); void bell.offsetWidth; bell.classList.add("ring"); }
      if (gsap) gsap.fromTo(badge, { scale: 0.4 }, { scale: 1, duration: 0.6, ease: "back.out(3)" });
    }
    lastUnread = n;
  }

  // ------------------------------------------------------------------ button ripple
  function bindRipples(root) {
    (root || document).querySelectorAll(".btn:not([data-ripple])").forEach(function (btn) {
      btn.dataset.ripple = "1";
      btn.addEventListener("pointerdown", function (e) {
        if (reduceMotion) return;
        const r = btn.getBoundingClientRect();
        const size = Math.max(r.width, r.height);
        const dot = document.createElement("span");
        dot.className = "ripple";
        dot.style.width = dot.style.height = size + "px";
        dot.style.left = e.clientX - r.left - size / 2 + "px";
        dot.style.top = e.clientY - r.top - size / 2 + "px";
        btn.append(dot);
        setTimeout(() => dot.remove(), 650);
      });
    });
  }

  // ------------------------------------------------------------------ page entrance
  function entrance() {
    if (!gsap) return;
    const content = document.querySelector(".app-content");
    if (content) {
      const blocks = Array.from(content.children).filter((el) => !el.matches("script, .flash-messages, .offcanvas, .modal"));
      gsap.from(blocks, { y: 18, opacity: 0, duration: 0.7, ease: "expo.out", stagger: 0.06, clearProps: "transform,opacity" });
      const cards = content.querySelectorAll(".state-count, .table-tile, .kpi-tile, .figure-card, .todo-item, .cctv-kpi");
      if (cards.length) {
        gsap.from(cards, { y: 16, opacity: 0, scale: 0.97, duration: 0.6, ease: "expo.out", stagger: { each: 0.025, from: "start" }, delay: 0.1, clearProps: "transform,opacity" });
      }
    }
    const title = document.querySelector(".topbar-title");
    if (title) gsap.from(title, { y: 10, opacity: 0, duration: 0.6, ease: "expo.out", clearProps: "all" });
    const links = document.querySelectorAll(".sidebar-link");
    if (links.length && !sessionStorageGet("rs-nav-shown")) {
      gsap.from(links, { x: -16, opacity: 0, duration: 0.5, ease: "expo.out", stagger: 0.05, clearProps: "all" });
      sessionStorageSet("rs-nav-shown", "1");
    }
  }
  function sessionStorageGet(key) { try { return sessionStorage.getItem(key); } catch (e) { return null; } }
  function sessionStorageSet(key, value) { try { sessionStorage.setItem(key, value); } catch (e) { /* private mode */ } }

  // ------------------------------------------------------------------ small things
  function topbarShadow() {
    const bar = document.getElementById("appTopbar");
    if (!bar) return;
    const update = () => bar.classList.toggle("is-scrolled", window.scrollY > 4);
    update();
    window.addEventListener("scroll", update, { passive: true });
  }

  document.addEventListener("click", function (event) {
    const toggle = event.target.closest(".password-toggle");
    if (!toggle) return;
    const input = toggle.parentElement.querySelector("input");
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    toggle.setAttribute("aria-label", show ? "Hide password" : "Show password");
    toggle.innerHTML = '<i class="bi ' + (show ? "bi-eye-slash" : "bi-eye") + '" aria-hidden="true"></i>';
  });

  // ------------------------------------------------------------------ light / dark glass
  function setTheme(theme) {
    const root = document.documentElement;
    root.setAttribute("data-theme", theme);
    root.setAttribute("data-bs-theme", theme);
    try { localStorage.setItem("rs-theme", theme); } catch (e) { /* private mode */ }
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = theme === "dark" ? "#08090b" : "#e7e8ea";
    document.querySelectorAll("[data-theme-toggle]").forEach(function (b) {
      b.setAttribute("aria-label", theme === "dark" ? "Switch to light theme" : "Switch to dark theme");
    });
    document.dispatchEvent(new CustomEvent("rs:theme", { detail: theme }));
  }
  RS.setTheme = setTheme;
  document.addEventListener("click", function (event) {
    const toggle = event.target.closest("[data-theme-toggle]");
    if (!toggle) return;
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    if (gsap) {
      const flash = document.createElement("div");
      flash.style.cssText = "position:fixed;inset:0;z-index:3000;pointer-events:none;background:" + (next === "dark" ? "#08090b" : "#e7e8ea");
      document.body.append(flash);
      gsap.fromTo(flash, { opacity: 0 }, { opacity: 0.9, duration: 0.18, ease: "power1.in", onComplete: function () {
        setTheme(next);
        gsap.to(flash, { opacity: 0, duration: 0.45, ease: "power2.out", onComplete: () => flash.remove() });
      } });
      gsap.fromTo(toggle, { rotate: -90, scale: 0.6 }, { rotate: 0, scale: 1, duration: 0.6, ease: "back.out(2.5)" });
    } else {
      setTheme(next);
    }
  });

  // ------------------------------------------------------------------ liquid glass: light follows the pointer
  const GLASS = ".card, .state-count, .table-tile, .kpi-tile, .figure-card, .todo-item, .cctv-kpi, .settings-nav, " +
    ".sidebar-inner, .quick-btn, .wtask, .filter-bar, .empty-state, .notice, .next-free, .venue-card, .auth-card";
  let spotTarget = null, spotFrame = 0, spotX = 0, spotY = 0;
  document.addEventListener("pointermove", function (event) {
    if (reduceMotion || event.pointerType === "touch") return;
    const glass = event.target.closest && event.target.closest(GLASS);
    if (spotTarget && spotTarget !== glass) { spotTarget.style.removeProperty("--mx"); spotTarget.style.removeProperty("--my"); }
    spotTarget = glass;
    if (!glass) return;
    spotX = event.clientX; spotY = event.clientY;
    if (spotFrame) return;
    spotFrame = requestAnimationFrame(function () {
      spotFrame = 0;
      if (!spotTarget) return;
      const r = spotTarget.getBoundingClientRect();
      spotTarget.style.setProperty("--mx", (spotX - r.left) + "px");
      spotTarget.style.setProperty("--my", (spotY - r.top) + "px");
    });
  }, { passive: true });

  // ------------------------------------------------------------------ background shapes drift slowly
  function driftOrbs() {
    if (!gsap) return;
    document.querySelectorAll(".bg-orbs span").forEach(function (orb, i) {
      gsap.to(orb, {
        x: (i % 2 ? -1 : 1) * (30 + i * 14), y: (i % 2 ? 1 : -1) * (24 + i * 10), rotate: i % 2 ? -12 : 10,
        duration: 9 + i * 3, ease: "sine.inOut", repeat: -1, yoyo: true,
      });
    });
  }

  function start() {
    driftOrbs();
    topbarShadow();
    bindRipples(document);
    animateCounts(document);
    applyWidths(document);
    ringBell();
    entrance();
    showServerMessages();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
