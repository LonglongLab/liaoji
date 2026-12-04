/* CSP-safe pre-paint theme init (PSU-2.300). */
(function () {
  var D = "xuan-paper";
  var K = "liaoji:theme-preference";
  var S = {
    "xuan-paper": ["light", "#f7f6f3"],
    "clean-im": ["light", "#f4f6f9"],
    "swiss-mono": ["light", "#f4f4f5"],
    "linen-book": ["light", "#f6f3ed"],
    "obsidian-night": ["dark", "#171a21"],
  };
  function resolve() {
    if (/^\/s(\/|$)/i.test(window.location.pathname || "")) return D;
    var raw, p;
    try {
      raw = window.localStorage.getItem(K);
      if (!raw) return D;
      p = JSON.parse(raw);
    } catch {
      return D;
    }
    if (!p || typeof p !== "object") return D;
    var t = typeof p.theme === "string" && Object.hasOwn(S, p.theme) ? p.theme : D;
    var l =
      typeof p.lightTheme === "string" && Object.hasOwn(S, p.lightTheme) && S[p.lightTheme][0] === "light"
        ? p.lightTheme
        : S[t][0] === "light"
          ? t
          : D;
    if (p.followSystem === true) {
      try {
        if (typeof window.matchMedia === "function" && window.matchMedia("(prefers-color-scheme: dark)").matches) {
          return "obsidian-night";
        }
      } catch {
        return l;
      }
      return l;
    }
    return t;
  }
  var id = resolve();
  var m = S[id] || S[D];
  var r = document.documentElement;
  r.dataset.theme = id;
  r.dataset.colorScheme = m[0];
  var c = document.querySelector('meta[name="theme-color"]');
  if (c) c.setAttribute("content", m[1]);
})();
