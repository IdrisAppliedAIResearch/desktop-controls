/* dsh-mobile-rail.js — condensed side-nav rails for narrow screens.
 *
 * Mobile-only (max-width: 900px). The DSH web frame is a three-column CSS
 * grid (ui-layout/AppFrame): [ left sidebar | center conversation |
 * right sidebar ], with the template set inline on the frame element.
 * On narrow phones the left sidebar auto-collapses to a 56px icon rail
 * that still steals horizontal space, and an open right sidebar
 * reserves its full grid track.
 *
 * What this does (frame-grid level):
 *   1. LEFT: while the left sidebar is in its collapsed rail state
 *      ([data-sidebar-collapsed] on the frame), its grid track (track 1)
 *      is zeroed so the conversation reclaims the full width, and the
 *      sidebar element becomes a fixed left-edge overlay drawer,
 *      reachable from a slim vertical rail tab pinned to the left edge.
 *      If the user expands the sidebar (rail toggle), the in-flow
 *      expanded column is restored and the left drawer/tab disappear.
 *      Because a fixed drawer leaves the grid flow, the centre column is
 *      pinned to grid column 2 (data-dsh-mob-center) and the rightbar to
 *      column 3 by mobile CSS, so auto-placement cannot collapse the
 *      centre to the zeroed track while the drawer is in play.
 *   2. RIGHT: while the right sidebar reserves a non-zero grid track
 *      (track 3), that track is zeroed and the right column becomes a
 *      fixed right-edge drawer with a matching vertical rail tab.
 *   3. Drawers are non-modal (no dimming scrim: the conversation behind
 *      stays visible and usable). Tapping outside the drawer or pressing
 *      Escape closes it; on wide viewports or page unload everything is
 *      restored (original tracks, no injected UI).
 *
 * Anchors on stable attributes from the app source (ui-layout/AppFrame):
 *   - the frame is the parent of the [data-rightbar-col] element;
 *   - the sidebar column is the frame's first DIV child (DocumentTitle
 *     renders no DOM);
 *   - the collapsed rail state is [data-sidebar-collapsed] on the frame.
 * No-ops if the expected DOM is not present. Never throws.
 */
(function () {
  "use strict";

  var BREAKPOINT = "(max-width: 900px)";
  var mq = window.matchMedia ? window.matchMedia(BREAKPOINT) : null;
  if (!mq) return;

  var active = false;
  var styleObserver = null;
  var attrObserver = null;
  var rebindTimer = null;
  var buttons = { left: null, right: null };
  var lastFrame = null;
  var zeroed = {}; // trackPos(1|3) -> original track token
  var openSide = null; // "left" | "right" | null

  // ---------- helpers -------------------------------------------------

  function log() {
    try {
      if (window.console && console.debug) {
        console.debug("[dsh-mobile-rail]", Array.prototype.map.call(arguments, String).join(" "));
      }
    } catch (e) { /* ignore */ }
  }

  // The frame element: parent of the rightbar column (stable attribute
  // from AppFrame source; no hashed class names needed).
  function frameEl() {
    var rb = document.querySelector("[data-rightbar-col]");
    var f = rb ? rb.parentElement : null;
    if (!f || !f.getAttribute("style")) return null;
    return f;
  }

  function sidebarEl(frame) {
    // First DIV child of the frame (DocumentTitle renders null; the
    // sidebar column div is the first real child in AppFrame's JSX).
    var kids = frame.children;
    for (var i = 0; i < kids.length; i++) {
      var c = kids[i];
      if (c.tagName !== "DIV") continue;
      if (c.hasAttribute("data-rightbar-col") || c.hasAttribute("data-shell-bottom") ||
          c.hasAttribute("data-shell-overlay") || c.hasAttribute("data-shell-leading")) continue;
      return c;
    }
    return null;
  }

  function rightbarEl(frame) {
    return frame.querySelector(":scope > [data-rightbar-col]") || null;
  }

  // The centre column (the frame's only remaining unmarked DIV child).
  // Carries data-dsh-mob-center so the mobile CSS can pin it to grid
  // column 2: while the sidebar column is an out-of-flow fixed drawer the
  // in-flow columns auto-place from column 1 and the centre (and every
  // main-panel render inside it) collapses to the zeroed track's width.
  function centerEl(frame) {
    var sb = sidebarEl(frame);
    var kids = frame.children;
    for (var i = 0; i < kids.length; i++) {
      var c = kids[i];
      if (c.tagName !== "DIV" || c === sb) continue;
      if (c.hasAttribute("data-rightbar-col") || c.hasAttribute("data-shell-bottom") ||
          c.hasAttribute("data-shell-overlay") || c.hasAttribute("data-shell-leading")) continue;
      return c;
    }
    return null;
  }

  // Parse a grid-template-columns value into track tokens, respecting
  // parentheses (e.g. "56px minmax(400px, 1fr) minmax(0px, 320px)").
  function tokenize(template) {
    var out = [];
    var depth = 0;
    var cur = "";
    for (var i = 0; i < template.length; i++) {
      var ch = template.charAt(i);
      if (ch === "(") depth++;
      else if (ch === ")") depth = Math.max(0, depth - 1);
      if (ch === " " && depth === 0) {
        if (cur) out.push(cur);
        cur = "";
      } else {
        cur += ch;
      }
    }
    if (cur) out.push(cur);
    return out;
  }

  function isZero(token) {
    return token === "0" || token === "0px" || token === "minmax(0px, 0px)" ||
      token === "minmax(0, 0px)" || token === "minmax(0, 0)";
  }

  function currentTemplate(frame) {
    var st = frame.getAttribute("style") || "";
    var m = st.match(/grid-template-columns:\s*([^;]+)(?:;|$)/i);
    if (m) return m[1].trim();
    var inline = frame.style && frame.style.gridTemplateColumns;
    return inline ? inline : null;
  }

  // Zero track `pos` (1-based) of the frame grid, remembering the original.
  function zeroTrack(frame, pos) {
    var t = currentTemplate(frame);
    if (!t) return;
    var tracks = tokenize(t);
    var p = pos - 1;
    if (p < 0 || p >= tracks.length) return;
    if (!isZero(tracks[p])) {
      zeroed[pos] = tracks[p];
      tracks[p] = "0px";
      try {
        frame.style.gridTemplateColumns = tracks.join(" ");
        log("zeroed track", pos, "was:", zeroed[pos]);
      } catch (e) {
        log("failed to zero track:", e && e.message);
      }
    }
  }

  // Restore track `pos` to the remembered original (only while still zero).
  function restoreTrack(frame, pos) {
    if (!zeroed[pos]) return;
    var t = currentTemplate(frame);
    if (!t) { delete zeroed[pos]; return; }
    var tracks = tokenize(t);
    var p = pos - 1;
    if (p >= 0 && p < tracks.length && isZero(tracks[p])) {
      tracks[p] = zeroed[pos];
      try {
        frame.style.gridTemplateColumns = tracks.join(" ");
      } catch (e) { /* ignore */ }
    }
    delete zeroed[pos];
  }

  // Is the left sidebar in its collapsed rail state right now?
  function leftActive() {
    var f = frameEl();
    return !!(f && f.hasAttribute("data-sidebar-collapsed"));
  }

  // Does the right sidebar currently reserve a non-zero grid track?
  function rightActive() {
    var f = frameEl();
    if (!f) return false;
    var t = currentTemplate(f);
    if (!t) return false;
    var tracks = tokenize(t);
    return tracks.length >= 3 && !isZero(tracks[2]);
  }

  // ---------- injected UI -------------------------------------------

  // Drawers are non-modal: no dimming scrim, the conversation behind stays
  // fully visible and usable. Tapping anywhere outside the open drawer (or
  // its rail tab) closes it.
  function onOutsideTap(ev) {
    if (!openSide) return;
    try {
      var t = ev.target;
      if (!t || typeof t.closest !== "function") return;
      if (t.closest(".dsh-mob-drawer") || t.closest(".dsh-mob-rail-btn")) return;
    } catch (e) { /* ignore */ }
    closeDrawers();
  }

  function makeButton(side) {
    if (buttons[side]) return buttons[side];
    var b = document.createElement("button");
    b.type = "button";
    b.className = "dsh-mob-rail-btn dsh-mob-rail-btn-" + side;
    b.setAttribute("aria-label", side === "left" ? "Open left panel" : "Open right panel");
    b.innerHTML = "<i></i><i></i><i></i>";
    b.addEventListener("click", function () {
      var isOpen = b.classList.contains("dsh-mob-rail-btn-open");
      closeDrawers();
      if (!isOpen) openDrawer(side);
    });
    document.body.appendChild(b);
    buttons[side] = b;
    return b;
  }

  function removeButton(side) {
    var b = buttons[side];
    if (b && b.parentNode) b.parentNode.removeChild(b);
    buttons[side] = null;
  }

  function syncButtons() {
    var l = leftActive();
    var r = rightActive();
    if (l) makeButton("left"); else removeButton("left");
    if (r) makeButton("right"); else removeButton("right");
  }

  function openDrawer(side) {
    var f = frameEl();
    if (!f) return;
    var el = side === "left" ? sidebarEl(f) : rightbarEl(f);
    if (!el) return;
    el.classList.add("dsh-mob-drawer", "dsh-mob-drawer-" + side);
    // Drawer width: the collapsed left rail is 56px wide; an expanded
    // sidebar or the right panel get a comfortable capped width.
    var w;
    if (side === "left") {
      w = f.hasAttribute("data-sidebar-collapsed") ? "56px" : "min(88vw, 420px)";
    } else {
      w = "min(88vw, 420px)";
    }
    el.style.setProperty("--dsh-mob-drawer-w", w);
    if (buttons[side]) {
      buttons[side].style[side === "left" ? "left" : "right"] = w;
      buttons[side].style[side === "left" ? "right" : "left"] = "auto";
    }
    // force reflow so the transition starts from the closed state
    void el.offsetWidth;
    el.classList.add("dsh-mob-drawer-open");
    el.removeAttribute("hidden");
    if (buttons[side]) buttons[side].classList.add("dsh-mob-rail-btn-open");
    openSide = side;
  }

  function closeDrawers() {
    var drawers = document.querySelectorAll(".dsh-mob-drawer");
    for (var i = 0; i < drawers.length; i++) {
      drawers[i].classList.remove("dsh-mob-drawer-open");
    }
    if (buttons.left) {
      buttons.left.classList.remove("dsh-mob-rail-btn-open");
      buttons.left.style.left = "auto";
      buttons.left.style.right = "auto";
    }
    if (buttons.right) {
      buttons.right.classList.remove("dsh-mob-rail-btn-open");
      buttons.right.style.left = "auto";
      buttons.right.style.right = "auto";
    }
    openSide = null;
  }

  function onKey(ev) {
    if (ev.key === "Escape") closeDrawers();
  }

  // Clip an in-flow column while its (zeroed) track hides it.
  function markZeroed(frame, side) {
    var el = side === "left" ? sidebarEl(frame) : rightbarEl(frame);
    if (el) el.classList.add("dsh-mob-zeroed");
  }

  function unmarkZeroed(side) {
    var f = frameEl();
    if (!f) return;
    var el = side === "left" ? sidebarEl(f) : rightbarEl(f);
    if (el) el.classList.remove("dsh-mob-zeroed");
    // A closed drawer goes back to flowing; drop the drawer classes too.
    if (el && el.classList.contains("dsh-mob-drawer")) {
      el.classList.remove("dsh-mob-drawer", "dsh-mob-drawer-open", "dsh-mob-drawer-left", "dsh-mob-drawer-right");
      el.style.removeProperty("--dsh-mob-drawer-w");
    }
  }

  // ---------- mode switching ----------------------------------------

  // Pin the in-flow columns to their tracks (mobile CSS: centre -> col 2,
  // rightbar -> col 3) so an out-of-flow drawer column cannot shift the
  // auto-placement and collapse the centre.
  function markCenter(frame) {
    var c = centerEl(frame);
    if (c) c.setAttribute("data-dsh-mob-center", "");
  }

  function syncLayout() {
    var f = frameEl();
    if (!f || !active) return;
    var l = leftActive();
    var r = rightActive();
    if (l) { zeroTrack(f, 1); markZeroed(f, "left"); }
    else { restoreTrack(f, 1); unmarkZeroed("left"); }
    if (r) { zeroTrack(f, 3); markZeroed(f, "right"); }
    else { restoreTrack(f, 3); unmarkZeroed("right"); }
    markCenter(f);
    syncButtons();
    // If a drawer was open on a side that just became inactive, close it.
    if (openSide === "left" && !l) closeDrawers();
    if (openSide === "right" && !r) closeDrawers();
  }

  function enterMobileMode() {
    if (active) return;
    active = true;
    document.documentElement.classList.add("dsh-mob-rail");
    document.addEventListener("keydown", onKey);
    // capture phase + no preventDefault: taps in the app still work; this
    // only notices taps that land outside the open drawer to close it.
    document.addEventListener("pointerdown", onOutsideTap, true);
    syncLayout();
    var f = frameEl();
    if (f) {
      styleObserver = new MutationObserver(function (muts) {
        for (var i = 0; i < muts.length; i++) {
          if (muts[i].type === "attributes" && muts[i].attributeName === "style") {
            // React just set a fresh template: re-zero the active sides.
            var nf = frameEl() || f;
            if (nf && leftActive()) zeroTrack(nf, 1);
            if (nf && rightActive()) zeroTrack(nf, 3);
            break;
          }
        }
      });
      styleObserver.observe(f, { attributes: true, attributeFilter: ["style"] });
      attrObserver = new MutationObserver(function () { syncLayout(); });
      attrObserver.observe(f, { attributes: true, attributeFilter: ["data-sidebar-collapsed"] });
      lastFrame = f;
    }
    // Safety net: if React replaces the frame element, rebind.
    rebindTimer = setInterval(function () {
      try {
        var h = frameEl();
        if (h && h !== lastFrame) {
          if (styleObserver) styleObserver.disconnect();
          if (attrObserver) attrObserver.disconnect();
          lastFrame = h;
          styleObserver = new MutationObserver(function (muts) {
            for (var i = 0; i < muts.length; i++) {
              if (muts[i].type === "attributes" && muts[i].attributeName === "style") {
                var nf = frameEl() || h;
                if (nf && leftActive()) zeroTrack(nf, 1);
                if (nf && rightActive()) zeroTrack(nf, 3);
              }
            }
          });
          styleObserver.observe(h, { attributes: true, attributeFilter: ["style"] });
          attrObserver = new MutationObserver(function () { syncLayout(); });
          attrObserver.observe(h, { attributes: true, attributeFilter: ["data-sidebar-collapsed"] });
        }
        if (active) syncLayout();
      } catch (e) { /* ignore */ }
    }, 2000);
  }

  function exitMobileMode() {
    if (!active) return;
    active = false;
    document.documentElement.classList.remove("dsh-mob-rail");
    document.removeEventListener("keydown", onKey);
    document.removeEventListener("pointerdown", onOutsideTap, true);
    closeDrawers();
    var f = frameEl();
    if (f) {
      restoreTrack(f, 1);
      restoreTrack(f, 3);
    }
    if (styleObserver) {
      styleObserver.disconnect();
      styleObserver = null;
    }
    if (attrObserver) {
      attrObserver.disconnect();
      attrObserver = null;
    }
    if (rebindTimer) {
      clearInterval(rebindTimer);
      rebindTimer = null;
    }
    removeButton("left");
    removeButton("right");
    var els = document.querySelectorAll(".dsh-mob-drawer, .dsh-mob-zeroed");
    for (var i = 0; i < els.length; i++) {
      els[i].classList.remove("dsh-mob-drawer", "dsh-mob-drawer-open",
        "dsh-mob-drawer-left", "dsh-mob-drawer-right", "dsh-mob-zeroed");
      els[i].style.removeProperty("--dsh-mob-drawer-w");
    }
    var cf = frameEl();
    if (cf) {
      var cc = centerEl(cf);
      if (cc) cc.removeAttribute("data-dsh-mob-center");
    }
    zeroed = {};
    lastFrame = null;
    openSide = null;
  }

  function sync() {
    if (mq.matches) enterMobileMode();
    else exitMobileMode();
  }

  // ---------- boot ----------------------------------------------------

  function boot() {
    // Wait for the app to render the frame, then sync.
    var tries = 0;
    (function wait() {
      if (active) return;
      if (frameEl()) {
        sync();
      } else if (tries++ < 30) {
        setTimeout(wait, 500);
      } else {
        // Give up quietly; the interval below picks it up if it appears later.
        sync();
      }
    })();
    // Keep mode correct if the frame appears later or the breakpoint flips.
    setInterval(function () {
      try {
        if (mq.matches && !active && frameEl()) enterMobileMode();
      } catch (e) { /* ignore */ }
    }, 2000);
    if (typeof mq.addEventListener === "function") mq.addEventListener("change", sync);
    else if (typeof mq.addListener === "function") mq.addListener(sync);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();

  window.addEventListener("pagehide", function () {
    if (active) exitMobileMode();
  });
})();
