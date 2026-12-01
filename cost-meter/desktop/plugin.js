// cost-meter desktop half: pane above the profile icons + statusbar chip.
// Money comes from the cost-meter backend (exact billed cost), never from an LLM.
import { useState } from "react";
import { jsx } from "react/jsx-runtime";
import { host, useValue, useQuery } from "@hermes/plugin-sdk";

// --- formatting helpers ------------------------------------------------------

// money renders a cost together with its state; it never prints "$0.000" for
// unknown data. A genuinely exact zero still renders "$0.0000".
const money = (v, state, known) => {
  if (v === null || v === undefined) return "—";
  if (state === "subscription") return "подписка";
  if (!known || state === "unknown") return "н/д";
  const n = Number(v) || 0;
  if (state === "exact") return "$" + n.toFixed(n >= 0.01 ? 3 : 4);
  if (state === "estimate") return "≈$" + n.toFixed(3);
  return "н/д";
};
const num = (v) => (Number(v) || 0).toLocaleString("ru-RU");
const compact = (v) => {
  const n = Number(v) || 0;
  if (n >= 1e6) return (n / 1e6).toFixed(1).replace(".0", "") + "M";
  if (n >= 1000) return (n / 1000).toFixed(1).replace(".0", "") + "k";
  return String(n);
};
const shortModel = (id) => {
  if (!id) return "неизвестная";
  const tail = String(id).split("/").pop();
  return tail.length > 22 ? tail.slice(0, 21) + "…" : tail;
};
const hhmm = (ts) => {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
};
// HH:MM pulled from an ISO date string, in UTC so it matches the source text.
const hhmmIso = (iso) => {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "";
  return String(d.getUTCHours()).padStart(2, "0") + ":" + String(d.getUTCMinutes()).padStart(2, "0");
};
const dur = (s) => {
  const n = Math.round(Number(s) || 0);
  if (n >= 60) return Math.floor(n / 60) + "м " + (n % 60) + "с";
  return n + "с";
};
// Russian one-liner explaining what a cost state means.
const stateHint = (state) => {
  if (state === "exact") return "точная сумма списаний OpenRouter";
  if (state === "estimate") return "оценка по тарифам API, OpenRouter ещё не подтвердил";
  if (state === "subscription") return "подписка: стоимость вызова неизвестна";
  return "нет данных о стоимости";
};
// Aggregate several {cost_state, cost_known} parts: subscription outranks an
// exact amount, estimate beats exact, and any unknown part makes the whole
// unknown. An empty list is neutral (exact, known, zero).
const aggState = (parts) => {
  if (!parts.length) return { state: "exact", known: true };
  let hasSub = false;
  let hasEst = false;
  let hasExact = false;
  let allKnown = true;
  for (const p of parts) {
    if (!p) continue;
    if (!p.cost_known) allKnown = false;
    if (p.cost_state === "subscription") hasSub = true;
    else if (p.cost_state === "estimate") hasEst = true;
    else if (p.cost_state === "exact") hasExact = true;
  }
  const state = hasSub ? "subscription" : hasEst ? "estimate" : hasExact ? "exact" : "unknown";
  return { state, known: allKnown };
};
// Combined (own + subagents) cost for the header and the chip.
const combined = (h) => {
  const t = (h && h.totals) || {};
  const subs = Array.isArray(h && h.subagents) ? h.subagents : [];
  const own = { cost_state: t.cost_state, cost_known: t.cost_known };
  const subAgg = aggState(subs.map((s) => ({ cost_state: s && s.cost_state, cost_known: s && s.cost_known })));
  const agg = aggState([own, subAgg]);
  const sum = (Number(t.cost_usd) || 0) + subs.reduce((a, s) => a + (Number(s && s.cost_usd) || 0), 0);
  return { sum, state: agg.state, known: agg.known };
};

// --- data hooks --------------------------------------------------------------

// One poll of /overview drives both the pane and the chip; the backend resolves
// the default profile, so we never substitute a literal name here.
function useOverview(ctx, sid, profile) {
  return useQuery({
    queryKey: ["cost-meter", "overview", sid, profile],
    enabled: Boolean(sid),
    refetchInterval: 5000,
    queryFn: () =>
      ctx.rest(
        "/overview?profile=" + encodeURIComponent(profile || "") +
          "&session_id=" + encodeURIComponent(sid || "") +
          "&oc_days=7",
        { timeoutMs: 25000 }
      ),
  });
}

// --- small presentational pieces --------------------------------------------

function Line({ label, value, strong, muted, title }) {
  return jsx("div", {
    title,
    style: { display: "flex", justifyContent: "space-between", gap: "8px" },
    children: [
      jsx("span", { style: { color: "var(--ui-text-secondary)", fontSize: "11px" }, children: label }),
      jsx("span", {
        style: {
          color: muted ? "var(--ui-text-quaternary)" : strong ? "var(--ui-text-primary)" : "var(--ui-text-secondary)",
          fontSize: "11px",
          fontWeight: strong ? 600 : 400,
          fontVariantNumeric: "tabular-nums",
        },
        children: value,
      }),
    ],
  });
}

// A clickable disclosure header: "модели ▸ N" and friends. A real <button>, not
// a div: the dock wrapper owns pointer events, so plain divs never receive clicks.
function Disc({ text, onClick, hint, expanded }) {
  return jsx("button", {
    type: "button",
    "aria-expanded": Boolean(expanded),
    onClick,
    onPointerDown: (e) => e.stopPropagation(),
    title: hint,
    style: {
      display: "flex", justifyContent: "space-between", alignItems: "center",
      gap: "8px", cursor: "pointer", marginTop: "2px", width: "100%",
      background: "transparent", border: "0", padding: "2px 0", textAlign: "left",
      color: "inherit", font: "inherit", userSelect: "none",
    },
    children: jsx("span", { style: { fontSize: "11px", color: "var(--ui-text-secondary)" }, children: text }),
  });
}

function ModelRow({ m }) {
  const t = (m && m.tokens) || {};
  const unsettled = !m.cost_known || m.cost_state !== "exact";
  const title =
    (m.model || "?") +
    "\nвызовов: " + num(m.calls) +
    "\nвход: " + num(t.in) + ", выход: " + num(t.out) +
    "\n" + stateHint(m.cost_state);
  return jsx("button", {
    type: "button",
    title,
    onPointerDown: (e) => e.stopPropagation(),
    style: {
      display: "flex", alignItems: "baseline", justifyContent: "space-between", gap: "6px",
      padding: "1px 0", width: "100%", background: "transparent", border: "0",
      textAlign: "left", color: "inherit", font: "inherit", cursor: "default",
    },
    children: [
      jsx("span", {
        style: {
          fontSize: "10.5px", color: "var(--ui-text-secondary)", overflow: "hidden",
          textOverflow: "ellipsis", whiteSpace: "nowrap", minWidth: 0, flex: "1 1 auto",
          fontFamily: "var(--ui-font-mono, inherit)",
        },
        children: shortModel(m.model) + (unsettled ? " ·" : ""),
      }),
      jsx("span", {
        style: {
          fontSize: "10.5px", color: "var(--ui-text-quaternary)",
          fontVariantNumeric: "tabular-nums", flex: "0 0 auto",
        },
        children: num(m.calls) + "·" + compact(t.in) + "/" + compact(t.out),
      }),
      jsx("span", {
        style: {
          fontSize: "10.5px", color: "var(--ui-text-primary)", fontVariantNumeric: "tabular-nums",
          flex: "0 0 auto", minWidth: "52px", textAlign: "right",
        },
        children: money(m.cost_usd, m.cost_state, m.cost_known),
      }),
    ],
  });
}

const STATUS_COLOR = {
  done: "#3fb950",
  running: "#4a90d9",
  failed: "#d9534f",
  stopped: "#e0a030",
  stale: "#8a8a8a",
};

function SubagentRow({ s }) {
  const t = (s && s.tokens) || {};
  const depth = Math.min(Number(s && s.depth) || 0, 3);
  const color = STATUS_COLOR[s && s.status] || "#8a8a8a";
  const title =
    ((s && s.id) || "?") +
    "\n" + ((s && s.model) || "?") +
    "\nвызовов: " + num(s && s.calls) +
    "\nвход: " + num(t.in) + ", выход: " + num(t.out) +
    "\n" + stateHint(s && s.cost_state);
  const rawTitle = s && s.title != null ? String(s.title).trim() : "";
  const label = rawTitle.length >= 3
    ? rawTitle
    : "субагент " + String((s && s.id) || "").slice(-6);
  return jsx("button", {
    type: "button",
    title,
    onPointerDown: (e) => e.stopPropagation(),
    style: {
      display: "flex", alignItems: "baseline", gap: "6px",
      padding: "1px 0", paddingLeft: (depth * 8) + "px",
      width: "100%", background: "transparent", border: "0",
      textAlign: "left", color: "inherit", font: "inherit", cursor: "default",
    },
    children: [
      jsx("span", {
        style: {
          flex: "0 0 auto", width: "6px", height: "6px", borderRadius: "3px",
          background: color, alignSelf: "center",
        },
      }),
      jsx("span", {
        style: {
          fontSize: "10.5px", color: "var(--ui-text-secondary)", overflow: "hidden",
          textOverflow: "ellipsis", whiteSpace: "nowrap", minWidth: 0, flex: "1 1 auto",
        },
        children: label,
      }),
      jsx("span", {
        style: {
          fontSize: "10px", color: "var(--ui-text-quaternary)", flex: "0 0 auto",
          fontFamily: "var(--ui-font-mono, inherit)",
        },
        children: shortModel(s && s.model),
      }),
      jsx("span", {
        style: { fontSize: "10px", color: "var(--ui-text-quaternary)", fontVariantNumeric: "tabular-nums", flex: "0 0 auto" },
        children: compact(t.in) + "/" + compact(t.out),
      }),
      jsx("span", {
        style: { fontSize: "10.5px", color: "var(--ui-text-primary)", fontVariantNumeric: "tabular-nums", flex: "0 0 auto", minWidth: "48px", textAlign: "right" },
        children: money(s && s.cost_usd, s && s.cost_state, s && s.cost_known),
      }),
      jsx("span", {
        style: { fontSize: "9.5px", color: "var(--ui-text-quaternary)", flex: "0 0 auto", minWidth: "34px", textAlign: "right" },
        children: dur(s && s.duration_s),
      }),
    ],
  });
}

function OcRow({ s }) {
  const t = (s && s.tokens) || {};
  const models = Array.isArray(s && s.models) ? s.models : [];
  const first = models.length ? (models[0].model || "") : "";
  const modelText = shortModel(first) + (models.length > 1 ? " +" + (models.length - 1) : "");
  const tin = t.input !== undefined ? t.input : t.in;
  const tout = t.output !== undefined ? t.output : t.out;
  const known = s && (s.cost_state === "exact" || s.cost_state === "estimate");
  const rawTitle = (s && (s.title || s.id)) || "—";
  let dispTitle = rawTitle;
  if (typeof rawTitle === "string" && rawTitle.startsWith("New session")) {
    const hm = hhmmIso(rawTitle.slice(rawTitle.indexOf("-") + 1).trim());
    dispTitle = "новая сессия" + (hm ? " " + hm : "");
  }
  const title =
    ((s && (s.title || s.project)) || "?") +
    "\n" + models.map((m) => m.model).join(", ") +
    "\n" + stateHint(s && s.cost_state);
  return jsx("button", {
    type: "button",
    title,
    onPointerDown: (e) => e.stopPropagation(),
    style: {
      display: "flex", alignItems: "baseline", justifyContent: "space-between", gap: "6px",
      padding: "1px 0", width: "100%", background: "transparent", border: "0",
      textAlign: "left", color: "inherit", font: "inherit", cursor: "default",
    },
    children: [
      jsx("span", {
        style: {
          fontSize: "10px", color: "var(--ui-text-quaternary)", flex: "0 0 auto", maxWidth: "72px",
          overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",
        },
        children: (s && s.project) || "—",
      }),
      jsx("span", {
        style: {
          fontSize: "10.5px", color: "var(--ui-text-secondary)", overflow: "hidden",
          textOverflow: "ellipsis", whiteSpace: "nowrap", minWidth: 0, flex: "1 1 auto",
        },
        children: dispTitle,
      }),
      jsx("span", {
        style: {
          fontSize: "10px", color: "var(--ui-text-quaternary)", flex: "0 0 auto",
          fontFamily: "var(--ui-font-mono, inherit)",
        },
        children: modelText,
      }),
      jsx("span", {
        style: { fontSize: "10px", color: "var(--ui-text-quaternary)", fontVariantNumeric: "tabular-nums", flex: "0 0 auto" },
        children: compact(tin) + "/" + compact(tout),
      }),
      jsx("span", {
        style: { fontSize: "10.5px", color: "var(--ui-text-primary)", fontVariantNumeric: "tabular-nums", flex: "0 0 auto", minWidth: "48px", textAlign: "right" },
        children: money(s && s.cost_usd, s && s.cost_state, known),
      }),
    ],
  });
}

// --- pane --------------------------------------------------------------------

function Pane({ ctx }) {
  const [open, setOpen] = useState(false);
  const [showModels, setShowModels] = useState(false);
  const [showSubs, setShowSubs] = useState(false);
  const [showOc, setShowOc] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const sid = useValue(host.state.focusedSessionId);
  const profile = useValue(host.state.focusedSessionProfile);
  const q = useOverview(ctx, sid, profile);
  const d = q.data || {};
  const h = d.hermes || {};
  const totals = h.totals || {};
  const st = h.subagent_totals || {};
  const models = Array.isArray(h.models) ? h.models : [];
  const subs = Array.isArray(h.subagents) ? h.subagents : [];
  const oc = d.opencode || {};
  const ocSessions = Array.isArray(oc.sessions) ? oc.sessions : [];
  const sync = d.sync || {};

  // Manual refresh: top the ledger up now instead of waiting for the next tick.
  const refresh = async (e) => {
    e.stopPropagation();
    setRefreshing(true);
    try {
      await ctx.rest("/sync?limit=60", { timeoutMs: 60000 });
    } catch (_) {
      /* the sync line below reports failure */
    }
    try {
      await q.refetch();
    } catch (_) {}
    setRefreshing(false);
  };

  // Balance is only fetched while the pane is expanded.
  const bal = useQuery({
    queryKey: ["cost-meter", "balance", profile],
    enabled: open,
    refetchInterval: open ? 60000 : false,
    queryFn: () =>
      ctx.rest("/balance?profile=" + encodeURIComponent(profile || ""), { timeoutMs: 12000 }),
  });

  const tk = totals.tokens || {};
  const cacheBase = (Number(tk.in) || 0) + (Number(tk.cache_read) || 0);
  const cachePct = cacheBase ? Math.round(((Number(tk.cache_read) || 0) / cacheBase) * 100) : 0;

  // Live context window: the newest call's input size against the compaction
  // threshold, not the cumulative "вход" counter above.
  const context = h.context || {};
  const ctxUsed = Number(context.used) || 0;
  const ctxLimit = context.limit;
  const ctxThreshold = context.threshold;
  const ctxPct = context.used_pct;
  const ctxCompactions = Number(context.compactions) || 0;
  const ctxNone = (context.source || "none") === "none";
  let ctxValue;
  if (ctxNone) ctxValue = "—";
  else if (ctxThreshold) ctxValue = compact(ctxUsed) + " / " + compact(ctxThreshold) + " · " + ctxPct + "%";
  else ctxValue = compact(ctxUsed);
  if (!ctxNone && ctxCompactions > 0) ctxValue += " · сжатий " + ctxCompactions;
  const ctxHint = ctxNone
    ? "В журнале вызовов пока нет строки для этой сессии — контекст ещё не измерен."
    : "заполнено " + (ctxPct != null ? ctxPct + "%" : "—") +
      " из порога сжатия; сжатий: " + ctxCompactions +
      "; окно модели: " + (ctxLimit ? compact(ctxLimit) : "неизвестно");

  let balText = "…";
  if (bal.isError) balText = "нет ответа";
  else if (bal.data && bal.data.total_credits !== undefined) {
    balText = money((Number(bal.data.total_credits) || 0) - (Number(bal.data.total_usage) || 0), "exact", true);
  } else if (bal.data && bal.data.error) balText = "нет ответа";

  const subAgg = aggState(subs.map((s) => ({ cost_state: s && s.cost_state, cost_known: s && s.cost_known })));
  const comb = combined(h);
  const subCost = money(st.cost_usd, subAgg.state, subAgg.known);

  let syncText;
  let syncColor = "var(--ui-text-quaternary)";
  if (q.isError) {
    syncText = "синк: нет связи";
    syncColor = "var(--ui-accent, #d9534f)";
  } else if (sync.error) {
    syncText = "синк: сбой";
    syncColor = "var(--ui-accent, #d9534f)";
  } else if (sync.running) {
    syncText = "обновляется…";
  } else if (sync.at) {
    syncText = "обновлено " + hhmm(sync.at);
  } else {
    syncText = "нет данных";
  }

  const kids = [];

  // a. header: label + big combined total, subagent part on a second line.
  kids.push(jsx("div", {
    key: "h",
    style: { display: "flex", flexDirection: "column", gap: "1px" },
    children: [
      jsx("div", {
        style: { display: "flex", justifyContent: "space-between", alignItems: "baseline" },
        children: [
          jsx("span", { style: { fontSize: "11px", color: "var(--ui-text-secondary)" }, children: "сессия" }),
          jsx("span", {
            title: stateHint(comb.state),
            style: { fontSize: "15px", fontWeight: 600, fontVariantNumeric: "tabular-nums" },
            children: money(comb.sum, comb.state, comb.known),
          }),
        ],
      }),
      subs.length
        ? jsx("div", {
            style: { fontSize: "10px", color: "var(--ui-text-quaternary)", textAlign: "right" },
            children: "из них субагенты: " + subCost + " · " + subs.length,
          })
        : null,
    ],
  }));

  // b. token lines — or the reason hermes has no data, never a row of zeros.
  if (h.available === false) {
    kids.push(jsx("div", {
      key: "he",
      style: { fontSize: "10.5px", color: "var(--ui-text-quaternary)", padding: "2px 0" },
      children: "hermes: " + (h.error || "нет данных"),
    }));
  } else {
    kids.push(jsx(Line, { key: "c", label: "вызовов", value: num(totals.calls) }));
    kids.push(jsx(Line, {
      key: "i", label: "вход · кэш", value: num(tk.in) + " · " + cachePct + "%",
      title: "вход · кэш — суммарно за сессию, не текущий контекст",
    }));
    kids.push(jsx(Line, { key: "o", label: "выход", value: num(tk.out) }));
    kids.push(jsx(Line, { key: "ctx", label: "контекст", value: ctxValue, title: ctxHint }));
  }

  // c. models disclosure.
  kids.push(jsx(Disc, {
    key: "mt",
    text: "модели " + (showModels ? "▾" : "▸") + " " + models.length,
    hint: "Нажмите, чтобы развернуть/свернуть: модели, которые реально вызывались в этой сессии",
    expanded: showModels,
    onClick: (e) => {
      e.stopPropagation();
      setShowModels(!showModels);
    },
  }));
  if (showModels) {
    if (!models.length) {
      kids.push(jsx("div", {
        key: "mn",
        style: { fontSize: "10.5px", color: "var(--ui-text-quaternary)", padding: "2px 0" },
        children: sid ? "пока нет подтверждённых вызовов" : "сессия не выбрана",
      }));
    } else {
      kids.push(jsx("div", {
        key: "ml",
        style: { display: "flex", flexDirection: "column", gap: "1px", maxHeight: "132px", overflowY: "auto" },
        children: models.map((m, i) => jsx(ModelRow, { key: (m.model || "") + i, m })),
      }));
    }
  }

  // d. subagents disclosure.
  kids.push(jsx(Disc, {
    key: "st",
    text: "субагенты " + (showSubs ? "▾" : "▸") + " " + subs.length,
    hint: "Нажмите, чтобы развернуть/свернуть: дочерние сессии-субагенты этой сессии",
    expanded: showSubs,
    onClick: (e) => {
      e.stopPropagation();
      setShowSubs(!showSubs);
    },
  }));
  if (showSubs) {
    if (!subs.length) {
      kids.push(jsx("div", {
        key: "sn",
        style: { fontSize: "10.5px", color: "var(--ui-text-quaternary)", padding: "2px 0" },
        children: "субагентов не было",
      }));
    } else {
      kids.push(jsx("div", {
        key: "sl",
        style: { display: "flex", flexDirection: "column", gap: "1px", maxHeight: "150px", overflowY: "auto" },
        children: subs.map((s, i) => jsx(SubagentRow, { key: (s.id || "") + i, s })),
      }));
    }
  }

  // e. opencode disclosure.
  kids.push(jsx(Disc, {
    key: "ot",
    text: "opencode " + (showOc ? "▾" : "▸") + " " + ocSessions.length + " сессий",
    hint: "Нажмите, чтобы развернуть/свернуть: сессии OpenCode CLI за последние " + (oc.days || 7) + " дн.",
    expanded: showOc,
    onClick: (e) => {
      e.stopPropagation();
      setShowOc(!showOc);
    },
  }));
  if (showOc) {
    if (!oc.available) {
      kids.push(jsx("div", {
        key: "oe",
        style: { fontSize: "10.5px", color: "var(--ui-text-quaternary)", padding: "2px 0" },
        children: "opencode: " + (oc.error || "нет данных"),
      }));
    } else if (!ocSessions.length) {
      kids.push(jsx("div", {
        key: "on",
        style: { fontSize: "10.5px", color: "var(--ui-text-quaternary)", padding: "2px 0" },
        children: "за " + (oc.days || 7) + " дн. сессий нет",
      }));
    } else {
      const ocShown = ocSessions.slice(0, 12);
      const ocMore = ocSessions.length - ocShown.length;
      const ocKids = ocShown.map((s, i) => jsx(OcRow, { key: (s.id || "") + i, s }));
      if (ocMore > 0) {
        ocKids.push(jsx("div", {
          key: "om",
          style: { fontSize: "10px", color: "var(--ui-text-quaternary)", padding: "1px 0" },
          children: "ещё " + ocMore + " сессий",
        }));
      }
      kids.push(jsx("div", {
        key: "ol",
        style: { display: "flex", flexDirection: "column", gap: "1px", maxHeight: "150px", overflowY: "auto" },
        children: ocKids,
      }));
    }
  }

  // f. expanded: balance + source summary.
  if (open) {
    kids.push(jsx(Line, { key: "b", label: "баланс счёта", value: balText, strong: true }));
    kids.push(jsx("div", {
      key: "src",
      style: { fontSize: "9.5px", color: "var(--ui-text-quaternary)" },
      children: "источников: hermes " + (h.available ? "ok" : "нет") + " · opencode " + (oc.available ? "ok" : "нет"),
    }));
  }

  // g. footer: sync age + manual refresh.
  kids.push(jsx("div", {
    key: "s",
    style: {
      display: "flex", justifyContent: "space-between", alignItems: "center",
      gap: "6px", marginTop: "2px",
    },
    children: [
      jsx("span", {
        style: { fontSize: "9.5px", color: syncColor, lineHeight: "1.2" },
        children: syncText,
      }),
      jsx("span", {
        onClick: refresh,
        title: "Обновить сейчас: перечитать журнал вызовов и спросить OpenRouter про новые",
        style: {
          fontSize: "11px", color: refreshing ? "var(--ui-text-quaternary)" : "var(--ui-text-secondary)",
          cursor: "pointer", padding: "0 3px", userSelect: "none", flex: "0 0 auto",
        },
        children: refreshing ? "…" : "⟳",
      }),
    ],
  }));

  return jsx("div", {
    style: {
      padding: "8px 10px", display: "flex", flexDirection: "column", gap: "2px",
      cursor: "pointer", height: "100%", boxSizing: "border-box", overflowY: "auto",
    },
    onClick: () => setOpen(!open),
    title: "Клик — баланс счёта и источники. Суммы точные, из биллинга OpenRouter.",
    children: kids,
  });
}

// --- statusbar chip ----------------------------------------------------------

function Chip({ ctx }) {
  const sid = useValue(host.state.focusedSessionId);
  const profile = useValue(host.state.focusedSessionProfile);
  const q = useOverview(ctx, sid, profile);
  const d = q.data || {};
  const h = d.hermes || {};
  const totals = h.totals || {};
  const subs = Array.isArray(h.subagents) ? h.subagents : [];
  const comb = combined(h);
  const tk = totals.tokens || {};
  const tokTotal = (Number(tk.in) || 0) + (Number(tk.out) || 0) + (Number(tk.cache_read) || 0);

  const parts = [];
  if (comb.known) {
    parts.push(money(comb.sum, comb.state, comb.known));
  } else if (comb.state === "subscription") {
    parts.push("подписка");
  } else {
    parts.push("н/д");
    if (tokTotal) parts.push(compact(tokTotal));
  }
  if (subs.length) parts.push(subs.length + " аг");

  return jsx("span", {
    style: { fontSize: "11px", fontVariantNumeric: "tabular-nums", color: "var(--ui-text-secondary)" },
    title: stateHint(comb.state) + (subs.length ? "; субагентов: " + subs.length : ""),
    children: parts.join(" · ") || "—",
  });
}

export default {
  id: "cost-meter",
  name: "Cost Meter",
  register(ctx) {
    ctx.register({
      id: "cost-meter-pane",
      area: "panes",
      title: "Расходы",
      order: 20,
      data: { placement: "left", dock: { pane: "sessions", pos: "bottom" }, height: "320px" },
      render: () => jsx(Pane, { ctx }),
    });
    ctx.register({
      id: "cost-meter-chip",
      area: "statusBar.right",
      order: 10,
      render: () => jsx(Chip, { ctx }),
    });
  },
};